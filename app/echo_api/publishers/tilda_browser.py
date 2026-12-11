"""Драйвер Playwright для редактора потока Тильды. Playwright импортируется лениво: основному приложению он не нужен.

ВНИМАНИЕ: подписи кнопок и порядок шагов взяты из help.tilda.cc/cms-feeds, вживую НЕ проверены (тестового проекта еще нет).
Все подписи лежат в LABELS, чтобы после проверки на тестовом проекте поправить их в одном месте.
Сессия соавтора хранится ЗАШИФРОВАННОЙ отдельным ключом TILDA_SESSION_KEY в файле ВНЕ репозитория (путь из TILDA_STORAGE_STATE, права 0600, tilda_session.py).
Каждый шаг ограничен остатком общего предела вызова (Budget, 2 минуты): таймаут шага = min(шаг, остаток).
Открытого storage_state на диске нет: Playwright получает словарь из памяти. Блокировку учетки держит вызывающий (TildaPublisher).
Логин и пароль в скрипте не используются: вход делает человек командой `login` (почта, код, капча), робот их не проходит.
"""
import re
import select
import sys
import time
from pathlib import Path

from .tilda import Budget, BudgetExceeded, DriverError, InterfaceChanged, PostRef, SessionExpired, SetupError
from .tilda_session import SessionFileError, read_state, write_state

LABELS = {
    "more": re.compile(r"^(Ещ[её]|More)$", re.I),
    "import_csv": re.compile(r"(Импорт.*CSV|Import posts as CSV)", re.I),
    "import_button": re.compile(r"^(Импортировать|Import)$", re.I),
    "start_write": re.compile(r"(Начать запись данных|Start writing data)", re.I),
    "done": re.compile(r"(Импорт завершен|Import (is )?(complete|finished))", re.I),
}
# колонка файла -> подпись поля потока в окне сопоставления
FIELD_MAP = {"Title": "Title", "Descr": "Descr", "Text": "Text", "Date": "Date", "Slug": "Slug"}
LOGIN_URL_PART = re.compile(r"/(login|signin)", re.I)
STEP_TIMEOUT_MS = 20_000
DONE_TIMEOUT_MS = 60_000  # ожидание итога импорта; всегда урезается остатком общего предела вызова (Budget)
LAUNCH_TIMEOUT_MS = 30_000
SCROLL_MAX_S = 15.0  # прокрутка списка не дольше (и не дольше остатка предела)
LOGIN_TIMEOUT_S = 15 * 60  # login не держит учетку дольше: публикации не должны стоять молча (Issue 243, п. 3)


class PlaywrightTildaDriver:
    def __init__(self, feed_url: str, project_id: str, storage_state: Path, headless: bool = True,
                 executable_path: str | None = None):
        from playwright.sync_api import sync_playwright  # лениво

        try:
            state = read_state(storage_state)
        except SessionFileError as e:
            raise (SessionExpired(str(e)) if e.needs_login else SetupError(str(e))) from None
        self._pw = sync_playwright().start()
        try:
            self._browser = self._pw.chromium.launch(headless=headless, executable_path=executable_path,
                                                     timeout=LAUNCH_TIMEOUT_MS)
            self._ctx = ctx = self._browser.new_context(storage_state=state)
            ctx.set_default_timeout(STEP_TIMEOUT_MS)
            self._page = ctx.new_page()
        except Exception as e:
            self._pw.stop()
            raise DriverError(f"запуск браузера: {type(e).__name__}") from None
        self._feed_url = feed_url
        self._project_id = project_id
        self._storage_state = storage_state
        self._budget = Budget()  # публикатор заменит общим пределом вызова (set_budget); сам по себе драйвер тоже ограничен

    def set_budget(self, budget: Budget) -> None:
        self._budget = budget

    # --- помощники --------------------------------------------------------------------------------------------
    def _step_ms(self, cap_ms: int = STEP_TIMEOUT_MS) -> int:
        """Таймаут следующего шага; он же становится таймаутом по умолчанию для действий страницы (клик, ввод)."""
        ms = self._budget.ms(cap_ms)
        self._page.set_default_timeout(ms)
        return ms

    def _need(self, locator, step: str):
        from playwright.sync_api import TimeoutError as PwTimeout

        ms = self._step_ms()
        try:
            locator.first.wait_for(state="visible", timeout=ms)
        except PwTimeout:
            if ms < STEP_TIMEOUT_MS:  # остановил общий предел, а не интерфейс: это не «элемент не найден»
                raise BudgetExceeded(step) from None
            raise InterfaceChanged(step) from None
        return locator.first

    def _open_list(self) -> None:
        """Открывает список потока и ПОЛОЖИТЕЛЬНО подтверждает, что это он: код 200, тот же сайт, наш проект, кнопка «Ещё».
        Любая другая страница (вход по другому адресу, 503, чужой проект) не дает пустой список, а останавливает работу."""
        from urllib.parse import parse_qs, urlsplit

        from playwright.sync_api import TimeoutError as PwTimeout

        ms = self._step_ms()
        try:
            resp = self._page.goto(self._feed_url, wait_until="domcontentloaded", timeout=ms)
        except PwTimeout:
            if ms < STEP_TIMEOUT_MS:  # остановил общий предел, а не сайт
                raise BudgetExceeded("open_feed") from None
            raise
        now, want = urlsplit(self._page.url), urlsplit(self._feed_url)
        if resp is None or not resp.ok:
            raise InterfaceChanged(f"http_{resp.status if resp else 'none'}")
        if LOGIN_URL_PART.search(now.path) or now.netloc != want.netloc:
            raise SessionExpired("страница входа или другой сайт")
        if parse_qs(now.query).get("projectid", [None])[0] != self._project_id:
            raise InterfaceChanged("wrong_project")  # учетка соавтора одна на всех клиентов: чужой блог не трогаем
        self._need(self._page.get_by_text(LABELS["more"]), "feed_marker")

    def open_feed(self) -> None:
        self._open_list()

    def list_posts(self) -> list[PostRef]:
        # ссылки вида /tpost/<id>-<slug>; пустой список допустим только на подтвержденной странице потока
        self._open_list()
        self._scroll_to_end()  # ленивая подгрузка: без этого старые записи не видны и дубль не заметим (проверить на тесте)
        seen: dict[str, PostRef] = {}
        for a in self._page.locator("a[href*='/tpost/']").all():
            href = a.get_attribute("href") or ""
            seen.setdefault(href, PostRef(url=href, title=(a.inner_text() or "").strip()))
        return list(seen.values())

    def _scroll_to_end(self, max_rounds: int = 30) -> None:
        count = -1
        started = time.monotonic()
        for _ in range(max_rounds):
            self._budget.check()
            now = self._page.locator("a[href*='/tpost/']").count()
            if now == count:
                return
            if time.monotonic() - started > SCROLL_MAX_S:
                # список мог не догрузиться: «записи нет» отсюда делать нельзя (путь к дублю)
                raise InterfaceChanged("scroll_not_finished")
            count = now
            self._page.mouse.wheel(0, 100_000)
            self._page.wait_for_timeout(min(500, self._step_ms()))
        raise InterfaceChanged("scroll_not_finished")  # раунды кончились, а список все растет: не считаем его полным

    def import_csv(self, path: Path, commit_callback) -> None:
        p = self._page
        self._need(p.get_by_text(LABELS["more"]), "more_menu").click()
        self._need(p.get_by_text(LABELS["import_csv"]), "import_csv_item").click()
        self._need(p.locator("input[type=file]"), "file_input").set_input_files(str(path))
        self._need(p.get_by_role("button", name=LABELS["import_button"]), "import_button").click()
        # окно сопоставления: у каждой колонки файла выпадающий список полей потока
        for col, field in FIELD_MAP.items():
            sel = self._need(p.locator(f"select[data-column='{col}']"), f"map_{col}")
            if field not in [o.strip() for o in sel.locator("option").all_inner_texts()]:
                raise InterfaceChanged(f"field_missing_{col}")  # поле потока не создано заранее
            sel.select_option(label=field)
        start = self._need(p.get_by_role("button", name=LABELS["start_write"]), "start_write")
        commit_callback()  # дальше возврата нет
        self._step_ms()
        start.click()
        self._wait_done()

    def _wait_done(self) -> None:
        from playwright.sync_api import TimeoutError as PwTimeout

        ms = self._step_ms(DONE_TIMEOUT_MS)
        try:
            self._page.get_by_text(LABELS["done"]).first.wait_for(state="visible", timeout=ms)
        except PwTimeout:
            raise (BudgetExceeded("import_done") if ms < DONE_TIMEOUT_MS else InterfaceChanged("import_done")) from None

    session_save_error: str | None = None  # тип ошибки сохранения сессии, без текста

    def close(self) -> None:
        try:
            try:  # обновленные куки сессии сохраняем (зашифрованно), иначе вход слетает раньше срока
                write_state(self._storage_state, self._ctx.storage_state())
            except Exception as e:  # содержимое исключения не берем: в нем может быть путь или часть сессии
                self.session_save_error = type(e).__name__
            self._browser.close()
        except Exception:
            pass
        finally:
            self._pw.stop()


class LoginError(Exception):
    """Вход не завершен: сессия не записана. Текст без доступов."""


def wait_for_enter(prompt: str, timeout_s: float) -> bool:
    """Ждет Enter не дольше timeout_s. True: человек подтвердил; False: время вышло или ввод закрыт."""
    print(prompt, end="", flush=True)
    try:
        ready, _, _ = select.select([sys.stdin], [], [], timeout_s)
    except (OSError, ValueError):
        return False
    return bool(ready) and sys.stdin.readline() != ""  # пустая строка без перевода: конец ввода, не подтверждение


def interactive_login(login_url: str, storage_state: Path, lock, executable_path: str | None = None, *,
                      wait=wait_for_enter, timeout_s: float = LOGIN_TIMEOUT_S, headless: bool = False) -> None:
    """Открывает окно браузера: человек сам входит (почта, код, капча), затем нажимает Enter в консоли. Пароль скрипт не видит.

    Пока человек входит, учетка занята (публикации стоят): ждем не дольше timeout_s (15 минут), потом закрываем окно и
    отпускаем учетку БЕЗ записи сессии. Без куки записывать нечего: тоже отказ. lock: вызов, дающий AccountLock(wait_s=...)."""
    from playwright.sync_api import sync_playwright

    with lock(), sync_playwright() as pw:
        browser = pw.chromium.launch(headless=headless, executable_path=executable_path, timeout=LAUNCH_TIMEOUT_MS)
        try:
            ctx = browser.new_context()
            ctx.new_page().goto(login_url)
            if not wait("Войдите в Тильду учеткой Echo AI, затем нажмите Enter здесь (ждем до %d мин): " % (timeout_s // 60),
                        timeout_s):
                raise LoginError("вход не подтвержден за %d мин: окно закрыто, сессия не записана" % (timeout_s // 60))
            state = ctx.storage_state()
            if not state.get("cookies"):
                raise LoginError("в браузере нет куки: вход не выполнен, сессия не записана")
            write_state(storage_state, state)
        finally:
            browser.close()
