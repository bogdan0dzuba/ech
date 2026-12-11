"""Драйвер Playwright для редактора потока Тильды. Playwright импортируется лениво: основному приложению он не нужен.

ВНИМАНИЕ: подписи кнопок и порядок шагов взяты из help.tilda.cc/cms-feeds, вживую НЕ проверены (тестового проекта еще нет).
Все подписи лежат в LABELS, чтобы после проверки на тестовом проекте поправить их в одном месте.
Сессия соавтора хранится ЗАШИФРОВАННОЙ в файле ВНЕ репозитория (путь из TILDA_STORAGE_STATE, права 0600, tilda_session.py).
Открытого storage_state на диске нет: Playwright получает словарь из памяти. Блокировку учетки держит вызывающий (TildaPublisher).
Логин и пароль в скрипте не используются: вход делает человек командой `login` (почта, код, капча), робот их не проходит.
"""
import re
from pathlib import Path

from .tilda import DriverError, InterfaceChanged, PostRef, SessionExpired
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
ACTION_TIMEOUT_MS = 120_000  # не больше 2 минут на вызов (ARCHITECTURE.md, правило 3)


class PlaywrightTildaDriver:
    def __init__(self, feed_url: str, project_id: str, storage_state: Path, headless: bool = True,
                 executable_path: str | None = None):
        from playwright.sync_api import sync_playwright  # лениво

        try:
            state = read_state(storage_state, project_id)
        except SessionFileError as e:
            raise (SessionExpired(str(e)) if e.needs_login else DriverError(str(e))) from None
        self._pw = sync_playwright().start()
        try:
            self._browser = self._pw.chromium.launch(headless=headless, executable_path=executable_path)
            self._ctx = ctx = self._browser.new_context(storage_state=state)
            ctx.set_default_timeout(STEP_TIMEOUT_MS)
            self._page = ctx.new_page()
        except Exception as e:
            self._pw.stop()
            raise DriverError(f"запуск браузера: {type(e).__name__}") from None
        self._feed_url = feed_url
        self._project_id = project_id
        self._storage_state = storage_state

    # --- помощники --------------------------------------------------------------------------------------------
    def _need(self, locator, step: str):
        from playwright.sync_api import TimeoutError as PwTimeout

        try:
            locator.first.wait_for(state="visible")
        except PwTimeout:
            raise InterfaceChanged(step) from None
        return locator.first

    def _open_list(self) -> None:
        """Открывает список потока и ПОЛОЖИТЕЛЬНО подтверждает, что это он: код 200, тот же сайт, наш проект, кнопка «Ещё».
        Любая другая страница (вход по другому адресу, 503, чужой проект) не дает пустой список, а останавливает работу."""
        from urllib.parse import parse_qs, urlsplit

        resp = self._page.goto(self._feed_url, wait_until="domcontentloaded")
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
        for _ in range(max_rounds):
            now = self._page.locator("a[href*='/tpost/']").count()
            if now == count:
                return
            count = now
            self._page.mouse.wheel(0, 100_000)
            self._page.wait_for_timeout(500)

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
        start.click()
        p.set_default_timeout(ACTION_TIMEOUT_MS)
        self._need(p.get_by_text(LABELS["done"]), "import_done")

    session_save_error: str | None = None  # тип ошибки сохранения сессии, без текста

    def close(self) -> None:
        try:
            try:  # обновленные куки сессии сохраняем (зашифрованно), иначе вход слетает раньше срока
                write_state(self._storage_state, self._ctx.storage_state(), self._project_id)
            except Exception as e:  # содержимое исключения не берем: в нем может быть путь или часть сессии
                self.session_save_error = type(e).__name__
            self._browser.close()
        except Exception:
            pass
        finally:
            self._pw.stop()


def interactive_login(login_url: str, storage_state: Path, project_id: str, lock, executable_path: str | None = None) -> None:
    """Открывает окно браузера: человек сам входит (почта, код, капча), затем нажимает Enter в консоли. Пароль скрипт не видит."""
    from playwright.sync_api import sync_playwright

    with lock(), sync_playwright() as pw:  # пока человек входит, публикации не идут: учетка занята
        browser = pw.chromium.launch(headless=False, executable_path=executable_path)
        ctx = browser.new_context()
        ctx.new_page().goto(login_url)
        input("Войдите в Тильду учеткой Echo AI, затем нажмите Enter здесь: ")
        write_state(storage_state, ctx.storage_state(), project_id)
        browser.close()
