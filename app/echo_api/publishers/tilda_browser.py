"""Драйвер Playwright для редактора потока Тильды. Playwright импортируется лениво: основному приложению он не нужен.

ВНИМАНИЕ: подписи кнопок и порядок шагов взяты из help.tilda.cc/cms-feeds, вживую НЕ проверены (тестового проекта еще нет).
Все подписи лежат в LABELS, чтобы после проверки на тестовом проекте поправить их в одном месте.
Сессия соавтора хранится ЗАШИФРОВАННОЙ отдельным ключом TILDA_SESSION_KEY в файле ВНЕ репозитория (путь из TILDA_STORAGE_STATE, права 0600, tilda_session.py).
Каждый шаг ограничен остатком общего предела вызова (Budget, 2 минуты): таймаут шага = min(шаг, остаток).
Открытого storage_state на диске нет: Playwright получает словарь из памяти. Блокировку учетки держит вызывающий (TildaPublisher).
Логин и пароль в скрипте не используются: вход делает человек командой `login` (почта, код, капча), робот их не проходит.
"""
import os
import re
import select
import signal
import sys
import threading
import time
from pathlib import Path

from .tilda import (
    Budget,
    BudgetExceeded,
    DriverError,
    FeedIncomplete,
    InterfaceChanged,
    PostRef,
    SessionExpired,
    SetupError,
)
from .tilda_config import single_projectid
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
SCROLL_MAX_S = 30.0  # прокрутка списка не дольше (и не дольше остатка предела)
CLOSE_TIMEOUT_S = 10.0  # закрытие (запись сессии, браузер, Playwright) не входит в предел вызова, но ограничено отдельно
LOGIN_SETTLE_MS = 1500  # пауза перед повторной проверкой адреса при входе
LOGIN_TIMEOUT_S = 15 * 60  # login не держит учетку дольше: публикации не должны стоять молча (Issue 243, п. 3)


def _verify_list_url(resp, page_url: str, feed_url: str, project_id: str) -> None:
    """Страница после перехода это список НАШЕГО потока: код 200, не страница входа, тот же сайт, projectid равен ожидаемому.
    Общая проверка драйвера и входа человеком (login): запись сессии только с подтвержденного списка."""
    from urllib.parse import urlsplit

    now, want = urlsplit(page_url), urlsplit(feed_url)
    if resp is None or not resp.ok:
        raise InterfaceChanged(f"http_{resp.status if resp else 'none'}")
    if LOGIN_URL_PART.search(now.path) or now.netloc != want.netloc:
        raise SessionExpired("страница входа или другой сайт")
    if single_projectid(now.query) != project_id:
        raise InterfaceChanged("wrong_project")  # учетка соавтора одна на всех клиентов: чужой блог не трогаем


def _bounded(seconds: float, fn):
    """Вызывает fn не дольше seconds (SIGALRM, только в главном потоке; иначе без ограничения). Превышение: TimeoutError."""
    if threading.current_thread() is not threading.main_thread() or not hasattr(signal, "setitimer"):
        return fn()

    def on_alarm(signum, frame):
        raise TimeoutError("close_timeout")

    old = signal.signal(signal.SIGALRM, on_alarm)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        return fn()
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)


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
        from playwright.sync_api import TimeoutError as PwTimeout

        ms = self._step_ms()
        try:
            resp = self._page.goto(self._feed_url, wait_until="domcontentloaded", timeout=ms)
        except PwTimeout:
            if ms < STEP_TIMEOUT_MS:  # остановил общий предел, а не сайт
                raise BudgetExceeded("open_feed") from None
            raise
        _verify_list_url(resp, self._page.url, self._feed_url, self._project_id)
        self._need(self._page.get_by_text(LABELS["more"]), "feed_marker")
        _verify_list_url(resp, self._page.url, self._feed_url, self._project_id)  # страницу могли увести после проверки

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

    def _scroll_to_end(self, max_rounds: int = 60) -> None:
        count = -1
        started = time.monotonic()
        for _ in range(max_rounds):
            self._budget.check()
            now = self._page.locator("a[href*='/tpost/']").count()
            if now == count:
                return
            if time.monotonic() - started > SCROLL_MAX_S:
                # список мог не догрузиться: «записи нет» отсюда делать нельзя (путь к дублю)
                raise FeedIncomplete("scroll_not_finished")
            count = now
            self._page.mouse.wheel(0, 100_000)
            self._page.wait_for_timeout(min(500, self._step_ms()))
        raise FeedIncomplete("scroll_not_finished")  # раунды кончились, а список все растет: не считаем его полным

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

    def _save_state(self) -> None:
        try:  # обновленные куки сессии сохраняем (зашифрованно), иначе вход слетает раньше срока
            write_state(self._storage_state, self._ctx.storage_state())
        except Exception as e:  # содержимое исключения не берем: в нем может быть путь или часть сессии
            self.session_save_error = type(e).__name__

    def close(self) -> None:
        """Закрытие не входит в общий предел вызова, но КАЖДОЕ из трех действий (запись сессии, закрытие браузера, остановка
        Playwright) ограничено своим сроком CLOSE_TIMEOUT_S: зависший браузер не держит учетку бесконечно, а сбой одного шага
        не лишает срока следующий. Сбой закрытия итог вызова не меняет."""
        for step in (self._save_state, self._browser.close, self._pw.stop):
            try:
                _bounded(CLOSE_TIMEOUT_S, step)
            except Exception as e:
                self.session_save_error = self.session_save_error or type(e).__name__


class LoginError(Exception):
    """Вход не завершен: сессия не записана. Текст без доступов."""


def wait_for_enter(prompt: str, timeout_s: float) -> bool:
    """Ждет Enter не дольше timeout_s (общий срок, а не на строку). True: человек подтвердил полной строкой; False: время вышло,
    ввод закрыт или не файл. Читает порциями os.read: неполная строка без перевода не держит чтение дольше срока."""
    print(prompt, end="", flush=True)
    try:
        fd = sys.stdin.fileno()
    except (AttributeError, OSError, ValueError):
        return False
    end = time.monotonic() + timeout_s
    buf = b""
    while True:
        left = end - time.monotonic()
        if left <= 0:
            return False
        try:
            ready, _, _ = select.select([fd], [], [], left)
            if not ready:
                return False
            chunk = os.read(fd, 1024)
        except (OSError, ValueError):
            return False
        if not chunk:
            return False  # конец ввода без Enter не подтверждение
        buf = (buf + chunk)[-4096:]
        if b"\n" in buf:
            return True


def interactive_login(login_url: str, storage_state: Path, lock, executable_path: str | None = None, *,
                      feed_url: str, project_id: str, wait=wait_for_enter, timeout_s: float = LOGIN_TIMEOUT_S,
                      headless: bool = False) -> None:
    """Открывает окно браузера: человек сам входит (почта, код, капча), затем нажимает Enter в консоли. Пароль скрипт не видит.

    Пока человек входит, учетка занята (публикации стоят): ждем не дольше timeout_s (15 минут), потом закрываем окно и
    отпускаем учетку БЕЗ записи сессии. Перед записью окно открывает список потока тестового проекта (feed_url, project_id):
    не список (страница входа, чужой сайт, чужой проект, нет кнопки «Ещё») или нет куки это отказ, рабочий файл сессии не
    меняется (иначе Enter без входа заменил бы рабочую сессию гостевой). lock: вызов, дающий AccountLock(wait_s=...)."""
    from playwright.sync_api import TimeoutError as PwTimeout
    from playwright.sync_api import sync_playwright

    with lock(), sync_playwright() as pw:
        browser = pw.chromium.launch(headless=headless, executable_path=executable_path, timeout=LAUNCH_TIMEOUT_MS)
        try:
            ctx = browser.new_context()
            page = ctx.new_page()
            page.goto(login_url)
            if not wait("Войдите в Тильду учеткой Echo AI, затем нажмите Enter здесь (ждем до %d мин): " % (timeout_s // 60),
                        timeout_s):
                raise LoginError("вход не подтвержден за %d мин: окно закрыто, сессия не записана" % (timeout_s // 60))
            try:
                resp = page.goto(feed_url, wait_until="domcontentloaded", timeout=STEP_TIMEOUT_MS)
                _verify_list_url(resp, page.url, feed_url, project_id)
                page.get_by_text(LABELS["more"]).first.wait_for(state="visible", timeout=STEP_TIMEOUT_MS)
                page.wait_for_load_state("load", timeout=STEP_TIMEOUT_MS)
                page.wait_for_timeout(LOGIN_SETTLE_MS)  # поздний переход скриптом (на вход) успевает случиться до проверки
                _verify_list_url(resp, page.url, feed_url, project_id)  # после ожидания страницу могли увести (вход, чужой проект)
            except (DriverError, PwTimeout) as e:
                raise LoginError("вход не подтвержден: открыт не список потока (%s); окно закрыто, сессия не записана"
                                 % type(e).__name__) from None
            state = ctx.storage_state()
            if not state.get("cookies"):
                raise LoginError("в браузере нет куки: вход не выполнен, сессия не записана")
            write_state(storage_state, state)
        finally:
            browser.close()
