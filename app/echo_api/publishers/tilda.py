"""Публикатор Тильды: жесткий скрипт без нейросети. Вся логика решений здесь, браузер за интерфейсом TildaDriver.

Правила (ARCHITECTURE.md, «Публикация без дублей»; у Тильды нет ключа идемпотентности и записи по API):
1. Перед импортом смотрим список записей потока. Запись с нашим slug уже есть: не импортируем, это `unknown` для человека.
2. Импорт необратим с момента `driver.commit()` (кнопка «Начать запись данных»). Сбой до нее: `failed`, на Тильде ничего нет.
   Сбой после нее: `unknown`, автоповтора нет.
3. После импорта сверяем список. Ровно одна запись: `published`. Нет записи или две: `unknown`.
4. Учетка соавтора одна на всех клиентов: на время вызова ее держит flock (AccountLock). Занято: публикация возвращает `retry`
   (запрос не ушел, браузер не запускался), сверка бросает AccountBusy. Два вызова не пишут одну сессию и не импортируют вместе.
5. Смена интерфейса (не нашли элемент, вход слетел): флаг остановки на диске, все следующие вызовы сразу `failed` без браузера,
   пока человек не снимет флаг. Одно оповещение на сбой.
6. Общий предел на вызов `publish` и `reconcile`: 2 минуты (Budget, ARCHITECTURE.md, правило 3). Каждый шаг драйвера ограничен остатком
   предела. До кнопки записи нужен запас времени на итог (COMMIT_RESERVE_S): нет запаса, `failed`, на Тильде ничего нет. Предел
   вышел после кнопки: `unknown`.
7. Вторая защита после echo-publisher: sha256(html) обязан совпасть с согласованным content_sha256 статьи, иначе `failed` без браузера.
"""
import hashlib
import os
import re
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from .base import Article, Match, Notifier, PublishResult, Reconciliation, Status
from .tilda_csv import build_csv
from .tilda_session import AccountBusy, SessionFileError


class DriverError(Exception):
    """Базовая ошибка драйвера. Текст без доступов и без содержимого статьи."""


class SetupError(DriverError):
    """Ошибка настройки сервера (права, владелец, формат файла сессии): чинит человек, остановка до исправления."""


class SessionExpired(DriverError):
    """Сессия соавтора слетела: нужен ручной вход (почта, код, капча), робот их не проходит."""


class Halted(DriverError):
    """Стоит флаг остановки: сверку и публикацию делает только человек после проверки."""


class InterfaceChanged(DriverError):
    """Не нашли элемент интерфейса Тильды, который ждали: интерфейс изменился или страница другая."""


class FeedIncomplete(DriverError):
    """Список потока не удалось прочитать до конца (большой блог, подгрузка не закончилась в срок). Интерфейс не менялся, поэтому
    общий флаг остановки не ставится: `failed` этой статьи и оповещение, остальные клиенты публикуются. «Записи нет» отсюда
    делать нельзя (путь к дублю)."""


CALL_BUDGET_S = 120.0  # общий предел одного вызова (ARCHITECTURE.md, правило 3 публикации без дублей)
COMMIT_RESERVE_S = 40.0  # до необратимой кнопки должно остаться время на ожидание итога и сверку списка


class BudgetExceeded(DriverError):
    """Вышел общий предел времени вызова. До кнопки записи это failed, после нее unknown."""


class Budget:
    """Остаток общего предела вызова. Монотонные часы; clock подменяется в тестах."""

    def __init__(self, seconds: float = CALL_BUDGET_S, clock=time.monotonic):
        self._clock = clock
        self._end = clock() + seconds

    def remaining(self) -> float:
        return self._end - self._clock()

    def check(self, need: float = 0.0) -> None:
        if self.remaining() <= need:
            raise BudgetExceeded("предел времени вызова")

    def ms(self, cap_ms: int) -> int:
        """Таймаут шага в мс: не больше cap_ms и не больше остатка предела. Остатка нет: BudgetExceeded."""
        left = self.remaining() * 1000
        if left < 1:
            raise BudgetExceeded("предел времени вызова")
        return int(min(cap_ms, left))


@dataclass(frozen=True)
class PostRef:
    url: str
    title: str = ""


class TildaDriver(Protocol):
    def set_budget(self, budget: Budget) -> None:
        """Необязательно (getattr): драйвер ограничивает каждый шаг остатком общего предела вызова."""

    def open_feed(self) -> None: ...

    def list_posts(self) -> list[PostRef]: ...

    def import_csv(self, path: Path, commit_callback) -> None:
        """Загружает файл, сопоставляет колонки, вызывает commit_callback() прямо перед необратимой кнопкой, нажимает ее."""

    def close(self) -> None: ...


class HaltFlag:
    """Файл-признак остановки. Создает публикатор при смене интерфейса, снимает человек (удалить файл)."""

    def __init__(self, path: Path):
        self.path = path

    def is_set(self) -> bool:
        return self.path.exists()

    def set(self, reason: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(reason + "\n", encoding="utf-8")


_TPOST = re.compile(r"/tpost/([a-z0-9]+)-([^/?#]+)")


def slug_matches(url: str, slug: str) -> str:
    """Адрес записи Тильды: /tpost/<id>-<slug>. exact: slug совпал; similar: <slug>-<число> (суффикс при коллизии); no."""
    m = _TPOST.search(url)
    if not m:
        return "no"
    tail = m.group(2)
    if tail == slug:
        return "exact"
    if re.fullmatch(re.escape(slug) + r"-\d+", tail):
        return "similar"
    return "no"


class TildaPublisher:
    name = "tilda"

    def __init__(self, driver_factory, halt: HaltFlag, notify: Notifier, lock, budget_s: float = CALL_BUDGET_S,
                 clock=time.monotonic, commit_reserve_s: float = COMMIT_RESERVE_S):
        """lock: вызов без аргументов, возвращает контекст блокировки учетки (AccountLock) или бросает AccountBusy.
        budget_s, clock, commit_reserve_s: общий предел вызова (по умолчанию 2 минуты) и запас до кнопки записи; подменяются только в тестах."""
        self._driver_factory = driver_factory
        self._halt = halt
        self._notify = notify
        self._lock = lock
        self._budget_s = budget_s
        self._clock = clock
        self._reserve_s = commit_reserve_s

    def _new_budget(self) -> Budget:
        return Budget(self._budget_s, self._clock)

    @staticmethod
    def _give_budget(driver, budget: Budget) -> None:
        setter = getattr(driver, "set_budget", None)
        if setter is not None:
            setter(budget)

    # --- сверка -----------------------------------------------------------------------------------------------
    def _classify(self, article: Article, posts: list[PostRef], pre_import: bool = False) -> Reconciliation:
        """pre_import: похожий slug (<slug>-2024) до импорта не мешает, коллизию суффикса создает только наш импорт."""
        exact = [p for p in posts if slug_matches(p.url, article.slug) == "exact"]
        similar = [] if pre_import else [p.url for p in posts if slug_matches(p.url, article.slug) == "similar"]
        titled = [p.url for p in posts if p.title and p.title.strip().lower() == article.title.strip().lower()]
        if len(exact) == 1:
            return Reconciliation(Match.FOUND, external_id=_TPOST.search(exact[0].url).group(1), url=exact[0].url)
        if not pre_import and not exact:
            similar = similar + [u for u in titled if u not in similar]  # Тильда могла не взять наш slug: смотрим заголовок
        if not exact and not similar:
            return Reconciliation(Match.ABSENT)
        return Reconciliation(Match.AMBIGUOUS, candidates=tuple(p.url for p in exact) + tuple(similar))

    def reconcile(self, article: Article) -> Reconciliation:
        if self._halt.is_set():
            raise Halted("остановлено флагом")
        with self._lock():
            if self._halt.is_set():  # флаг мог встать, пока ждали учетку
                raise Halted("остановлено флагом")
            budget = self._new_budget()
            driver = self._driver_factory()
            try:
                self._give_budget(driver, budget)
                driver.open_feed()
                return self._classify(article, driver.list_posts())
            finally:
                self._close(driver)

    @staticmethod
    def _close(driver) -> None:
        try:
            driver.close()
        except Exception:  # сбой закрытия браузера не должен терять уже известный итог
            pass
        err = getattr(driver, "session_save_error", None)
        if err:  # итог не меняем; только сигнал в stderr без текста исключения
            print(f"Тильда: сессия не сохранена ({err}); возможен повторный вход (login)", file=sys.stderr)

    # --- публикация -------------------------------------------------------------------------------------------
    def _fail(self, article: Article, reason: str, status: Status = Status.FAILED, halt: bool = False) -> PublishResult:
        if halt:
            try:
                self._halt.set(reason)
            except OSError:
                reason += ":halt_flag_write_failed"  # флаг не записался: хотя бы скажем об этом в оповещении
        self._notify(f"Тильда: {status.value}, причина {reason}, статья {article.key}")
        return PublishResult(status, reason=reason, needs_human=True)

    def publish(self, article: Article) -> PublishResult:
        if self._halt.is_set():
            return PublishResult(Status.FAILED, reason="halted", needs_human=True)  # браузер не запускаем, оповещения уже было
        approved = article.content_sha256
        if not re.fullmatch(r"[0-9a-f]{64}", approved or ""):
            return self._fail(article, "content_hash_missing", Status.FAILED)  # без согласованного хеша не публикуем
        if hashlib.sha256(article.html.encode("utf-8")).hexdigest() != approved:
            return self._fail(article, "content_hash_mismatch", Status.FAILED)  # текст не тот, что согласован: браузер не запускаем
        budget = self._new_budget()  # предел считается от начала вызова
        try:
            with self._lock():
                if self._halt.is_set():  # флаг мог встать, пока ждали учетку: браузер не запускаем
                    return PublishResult(Status.FAILED, reason="halted", needs_human=True)
                fd, name = tempfile.mkstemp(suffix=".csv", prefix="echo-tilda-")
                path = Path(name)
                try:
                    with os.fdopen(fd, "wb") as f:
                        f.write(build_csv([article]))
                    return self._publish(article, path, budget)
                finally:
                    path.unlink(missing_ok=True)
        except AccountBusy:  # браузер не запускали, запрос не ушел: публикатор повторит позже
            return PublishResult(Status.RETRY, reason="account_busy")
        except SessionFileError:  # небезопасный каталог или файл блокировки: браузер не запускали, чинит человек
            return self._fail(article, "lock_unsafe", Status.FAILED, halt=True)  # стоп и одно оповещение, статьи не сгорают

    def _publish(self, article: Article, path: Path, budget: Budget) -> PublishResult:
        committed = False

        def commit() -> None:
            nonlocal committed
            budget.check(need=self._reserve_s)  # нет запаса на итог: не нажимаем необратимую кнопку (failed, а не unknown)
            committed = True

        try:
            driver = self._driver_factory()
        except Exception as e:  # нет playwright, нет файла сессии, браузер не запустился: запрос не ушел
            return self._fail(article, f"driver_start:{type(e).__name__}", Status.FAILED, halt=isinstance(e, (SessionExpired, SetupError)))
        try:
            try:
                self._give_budget(driver, budget)
                driver.open_feed()
                before = self._classify(article, driver.list_posts(), pre_import=True)
                if before.match is not Match.ABSENT:
                    # статус pending, а запись уже есть: состояние расходится, повторный импорт дал бы дубль
                    return self._fail(article, "post_already_exists", Status.UNKNOWN)
                driver.import_csv(path, commit)
                after = self._classify(article, driver.list_posts())
            except FeedIncomplete:
                if committed:
                    return self._fail(article, "feed_incomplete_after_commit", Status.UNKNOWN)
                return self._fail(article, "feed_incomplete", Status.FAILED)
            except (SessionExpired, InterfaceChanged) as e:
                reason = "session_expired" if isinstance(e, SessionExpired) else "interface_changed"
                if committed:
                    return self._fail(article, reason + "_after_commit", Status.UNKNOWN, halt=True)
                return self._fail(article, reason, Status.FAILED, halt=True)
            except Exception as e:  # таймаут, обрыв, падение браузера
                reason = "error_after_commit" if committed else "error_before_commit"
                status = Status.UNKNOWN if committed else Status.FAILED
                return self._fail(article, f"{reason}:{type(e).__name__}", status)
        finally:
            self._close(driver)
        if after.match is Match.FOUND:
            return PublishResult(Status.PUBLISHED, external_id=after.external_id, url=after.url)
        # импорт прошел, а записи не видно: список читается неверно, проверка «запись уже есть» слепа, дальше стоп
        return self._fail(article, "not_found_after_import" if after.match is Match.ABSENT else "ambiguous_after_import",
                          Status.UNKNOWN, halt=True)
