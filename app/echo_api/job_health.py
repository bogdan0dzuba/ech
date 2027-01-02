"""Видно ли команде, что фоновая работа перестала получаться (Issue #1635, находка 2).

Работы прогона `echo-notify` и обходы внутри API ловят свои исключения, чтобы сбой одной не останавливал остальные,
поэтому раньше о нем знал только журнал сервера. Теперь каждая работа после прохода пишет сюда итог (`job_health`,
строка на работу), а прогон `echo-notify` раз в 5 минут шлет команде одно сообщение (`report`), если работа не
удается дольше своего срока.

Правила:
- итогов три: получилось (`ok`), не получилось (`failed`) и нечего было делать (`idle`: не подошел час, нет бота, идет
  запрет после восстановления базы). `idle` счет ошибок не трогает: работа раз в час не должна казаться починенной
  оттого, что следующие одиннадцать прогонов до нее не дошли;
- «дольше срока» считается от первой ошибки подряд, ошибок не меньше `ENOUGH`, и последняя свежая (`RECENT`): одна
  вечерняя ошибка работы, которая ночью не запускается, сообщения не дает;
- после ошибки в проекте повтор часто не сразу, и проходы между повторами пустые. Пустой проход такую ошибку не
  снимает (`empty`), но через `GAP` без новых ошибок счет начинается заново;
- обход внутри API отмечается на каждом проходе. Отметок нет дольше срока: поток завис или не запущен, это тоже сбой.
  Ни один обход не отмечался `DOWN`: не работает само API, об этом сообщает сторож сервера, здесь молчим. Отметки
  перед простоем стоят не одновременно, поэтому ждать, пока срок выйдет у всех, нельзя (Issue #1811);
- потеря (`lost`: отчет собран, но в очередь Telegram не встал) сама не повторяется и не чинится следующим проходом,
  поэтому у нее своя строка `report_queue`: сообщаем сразу, удачные проходы и сбои сборки отчетов ее не трогают;
- выводы выключились сами (`off`: у дней Яндекса пропал общий порог окончательности, Issue #2147): строка
  `yandex`, сообщаем сразу и один раз, суточный сбор подтверждает или снимает;
- сообщение одно на сбой, все работы одной таблицей; снова, только когда работа успела получиться. В нем же работы,
  которые падают не первый раз, но срока еще не прошли: причина обычно общая. Не доставлено: повтор раз в `RETRY`;
- запись итога никогда не роняет саму работу. База недоступна: итог не записан, об этом сообщает `ops/echo-watch`.

В таблице и сообщении только название работы, время, счетчик и имя класса ошибки: текста ошибок и данных клиентов нет.
"""
import logging
import sys
import threading
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Callable, Optional, TypeVar
from zoneinfo import ZoneInfo

from sqlalchemy import case, delete, or_, select, update
from sqlalchemy.dialects.postgresql import insert

from echo_api import alerts, tg_format
from echo_api.models import JobHealth

log = logging.getLogger("echo_api.job_health")

MSK = ZoneInfo("Europe/Moscow")
RECENT = timedelta(minutes=90)  # самая редкая работа идет раз в час
RETRY = timedelta(hours=1)
GAP = timedelta(hours=26)  # ошибки реже этого не один сбой, а разные: проекты повторяются не реже раза в сутки
ENOUGH = 3  # столько ошибок подряд нужно для сообщения: две могли разделить ночь
_T = TypeVar("_T")
ALL = "all:"  # проход прошел, но удачного результата в нем нет ни одного
LOST = "lost:"  # результат потерян насовсем: повтора не будет
OFF = "off:"  # работа идет, но часть выводов выключилась сама: сообщаем сразу
DOWN = timedelta(minutes=15)  # обходы отмечаются раз в 1-10 минут: все молчат дольше, значит стоит API


@dataclass(frozen=True)
class Job:
    title: str
    limit: timedelta = timedelta(hours=3)
    sweep: bool = False  # обход внутри API: отмечается на каждом проходе, поэтому и молчание это сбой
    event: bool = False  # не работа, а событие: отмечается только при беде, в «отчитались N из M» не входит


JOBS = {
    "tariff": Job("Начало срока тарифов"),
    "weekly_report": Job("Сборка недельных отчетов"),
    "monthly_report": Job("Сборка месячных отчетов"),
    "digest": Job("Сводки и отчеты клиентам в Telegram", timedelta(hours=1)),
    "report_queue": Job("Отчеты клиентам в очередь Telegram", event=True),  # пишет только `lost`
    "yandex": Job("Выводы о статьях по Яндексу", event=True),  # пишет суточный сбор Вебмастера
    "stall": Job("Поиск застрявших клиентов"),
    "queue": Job("Таблица команде «Ждет вас»"),
    "format_requests": Job("Сообщения о формате статей"),
    "google_check": Job("Просьба проверить санкции Google"),
    "client_mail": Job("Письма клиентам"),
    "bank_income": Job("Приходы на счет в Telegram"),
    "site_bot": Job("Аудиты сайтов сотрудникам в Telegram"),
    "bank_ledger": Job("Операции банка в «Финансах»", timedelta(hours=6)),
    "bot_profile": Job("Описание бота в Telegram", timedelta(hours=6)),
    "alert_channel": Job("Запасной канал оповещений"),
    "site_plan": Job("Первая диагностика сайтов", sweep=True),
    "site_setup": Job("Настройка сайтов", sweep=True),
    "google_site": Job("Добавление сайтов в Google", sweep=True),
    "blog": Job("Проверка адресов блогов", sweep=True),
    "dzen": Job("Проверка подключений Дзена", sweep=True),
    "page_edit": Job("Правка страниц", sweep=True),
    "page_improve": Job("Улучшение страниц", timedelta(hours=6), sweep=True),
    "page_merge": Job("Объединение страниц", sweep=True),
}


TOTAL = sum(not job.event for job in JOBS.values())


class AllFailed(Exception):
    """Проход обошел проекты, и ни у одного не получилось. Аргумент: класс последней ошибки, если он известен."""


def _code(e: BaseException) -> str:
    return (ALL + str(e) if isinstance(e, AllFailed) else type(e).__name__)[:64]


# ---------- итог прохода ----------

def _quietly(write) -> None:
    from echo_api.database import session_factory

    try:
        with session_factory()() as db, db.begin():
            write(db)
    except Exception as e:  # noqa: BLE001 - отметка не должна ронять работу
        log.warning("итог фоновой работы не записан (%s)", type(e).__name__)


def _upsert(job: str, values: dict, changes: dict) -> None:
    if job not in JOBS:
        raise KeyError(job)
    _quietly(lambda db: db.execute(insert(JobHealth).values(job=job, **values).on_conflict_do_update(
        index_elements=[JobHealth.job], set_=changes)))


def ok(job: str, now: Optional[datetime] = None) -> None:
    moment = now or datetime.now(UTC)
    values = {"last_run_at": moment, "last_ok_at": moment, "errors": 0, "failing_since": None, "last_error_at": None,
              "error": None, "alerted_at": None, "alert_tried_at": None}
    _upsert(job, values, values)


def failed(job: str, error: str, now: Optional[datetime] = None) -> None:
    moment = now or datetime.now(UTC)
    values = {"last_run_at": moment, "last_error_at": moment, "error": error[:64]}
    # выключенные выводы снимает только `ok`: суточный сбор мог пропустить ночь или прийти позже
    same = JobHealth.error.startswith(OFF) if error.startswith(OFF) else JobHealth.last_error_at >= moment - GAP
    _upsert(job, values | {"errors": 1, "failing_since": moment}, values | {
        "errors": case((same, JobHealth.errors + 1), else_=1),
        "failing_since": case((same, JobHealth.failing_since), else_=moment),
        "alerted_at": case((same, JobHealth.alerted_at), else_=None),
        "alert_tried_at": case((same, JobHealth.alert_tried_at), else_=None)})


def lost(what: str, now: Optional[datetime] = None) -> None:
    """Отчет клиента потерян по дороге в очередь Telegram: повтора не будет."""
    failed("report_queue", LOST + what, now)


def off(job: str, why: str, now: Optional[datetime] = None) -> None:
    """Выводы выключились сами: работа исправна, но результата по ним нет."""
    failed(job, OFF + why, now)


def idle(job: str, now: Optional[datetime] = None) -> None:
    values = {"last_run_at": now or datetime.now(UTC)}
    _upsert(job, values | {"errors": 0}, values)


def watch(job: str, on: bool) -> None:
    """При запуске службы. Обход включен: молчание считаем с этой минуты, а не с последнего прохода до простоя.
    Выключен: отметки убираем, иначе выключатель выглядел бы сбоем."""
    if on:
        idle(job)
    else:
        _quietly(lambda db: db.execute(delete(JobHealth).where(JobHealth.job == job)))


def empty(job: str) -> None:
    """Проход без дел. Он доказывает, что работает сама работа, но не то, что починился проект, на котором она
    спотыкалась: свежую ошибку проекта он не снимает."""
    found = []
    _quietly(lambda db: found.append(db.scalar(select(JobHealth.error).where(
        JobHealth.job == job, JobHealth.last_error_at >= datetime.now(UTC) - GAP))))
    if found and (found[0] or "").startswith(ALL):
        idle(job)
    else:
        ok(job)


class Passes:
    """Итоги проходов, которые обход ставит в пул потоков: сам он их не дожидается и забирает в следующий раз."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._fine, self._failed, self._last = 0, 0, ""

    def fine(self) -> None:
        with self._lock:
            self._fine += 1

    def failed(self, e: BaseException) -> None:
        with self._lock:
            self._failed, self._last = self._failed + 1, type(e).__name__

    def take(self) -> int:
        """Сколько проходов получилось с прошлого раза. Были только неудачи: AllFailed."""
        with self._lock:
            fine, failures, last = self._fine, self._failed, self._last
            self._fine, self._failed = 0, 0
        if failures and not fine:
            raise AllFailed(last)
        return fine


def sweep(job: str, once: Callable[[], _T]) -> _T:
    """Один проход обхода: записать итог, исключение отдать дальше."""
    try:
        result = once()
    except Exception as e:
        failed(job, _code(e))
        raise
    if any(result.values()) if isinstance(result, dict) else result:
        ok(job)
    else:
        empty(job)
    return result


# ---------- сообщение команде ----------

def _state(row: JobHealth, moment: datetime) -> Optional[str]:
    """late: пора сообщить, failing: падает не первый раз, но срок не вышел, silent: обход перестал отмечаться."""
    job = JOBS[row.job]
    if job.sweep and moment - row.last_run_at >= job.limit:
        return "silent"
    if (row.error or "").startswith(OFF):
        return "late"
    if (row.error or "").startswith(LOST):
        return "late" if row.last_error_at and moment - row.last_error_at <= GAP else None
    if row.failing_since is None or row.last_error_at is None or moment - row.last_error_at > RECENT:
        return None
    if moment - row.failing_since >= job.limit and row.errors >= ENOUGH:
        return "late"
    return "failing" if row.errors > 1 else None


def _at(value: Optional[datetime]) -> str:
    return value.astimezone(MSK).strftime("%d.%m %H:%M") if value else "не было"


def _reason(row: JobHealth, state: str) -> str:
    if state == "silent":
        return "нет отметок, работа зависла или не запущена"
    error, why = row.error or "", ""
    if error.startswith(LOST):
        return "отчет клиента собран, но в очередь Telegram не поставлен, повтора не будет"
    if error.startswith(OFF):
        return ("Яндекс менял числа почти двухнедельной давности сразу у нескольких сайтов, выводы о статьях по "
                "Яндексу у всех клиентов остановлены")
    if error.startswith(ALL):
        error, why = error[len(ALL):], "проход идет, но удачных результатов нет, "
    return "%sошибок подряд: %d%s" % (why, row.errors, " (%s)" % error if error else "")


HEAD = "Фоновые работы не удаются"
RETRIES = "Сервер продолжает пробовать сам. "  # не про потерю: ее сервер не повторит
FOOT = ("Что сделать: переслать это сообщение в проект Echo AI, агенты найдут "
        "причину. Время московское, об одном сбое пишем один раз.")


def message(rows: list[tuple[JobHealth, str]]) -> str:
    cells = [[JOBS[r.job].title, _at(r.last_run_at if state == "silent" else r.failing_since), _at(r.last_ok_at),
              _reason(r, state)] for r, state in rows]
    plain = [HEAD, ""] + ["- %s: не удается с %s, последний удачный проход: %s, %s." % tuple(c) for c in cells]
    foot = FOOT if any((r.error or "").startswith((LOST, OFF)) for r, _ in rows) else RETRIES + FOOT
    return tg_format.Alert("\n".join(plain + ["", foot]), "<h3>%s</h3>%s<footer>%s</footer>" % (
        HEAD, tg_format.table(["Работа", "Не удается с", "Последний удачный проход", "Что происходит"], cells),
        tg_format.esc(foot)))


SUMMARY_MAX = 300  # предел строки в ops/echo-ctl


def current(db, moment: datetime) -> tuple[list[JobHealth], list[JobHealth], list[JobHealth]]:
    """Отметившиеся работы, молчащие и падающие сейчас. Общее для строки `jobs` и «Состояния движка»."""
    rows = [row for row in db.scalars(select(JobHealth).order_by(JobHealth.job)) if row.job in JOBS]
    silent = [row for row in rows if _state(row, moment) == "silent"]
    failing = [row for row in rows if row.errors and row not in silent
               and not ((row.error or "").startswith(LOST) and _state(row, moment) is None)]  # давняя потеря
    return [row for row in rows if not JOBS[row.job].event], silent, failing


def summary(db, moment: datetime) -> str:
    """Строка `jobs` для `echo-ctl numbers`: журнал запуска публичный, поэтому только коды работ и классы ошибок. Сбоев
    столько, что строка не помещается: остаются одни коды работ, их хватает (проверено на всех сразу)."""
    rows, silent_rows, failing = current(db, moment)
    silent = [row.job for row in silent_rows]
    full, short = ["jobs: known=%d/%d succeeded=%d failing=%s silent=%s" % (
        len(rows), TOTAL, sum(row.last_ok_at is not None for row in rows), ",".join(names) or "-",
        ",".join(silent) or "-") for names in (["%s/%d/%s" % (row.job, row.errors, row.error) for row in failing],
                                              [row.job for row in failing])]
    return full if len(full) <= SUMMARY_MAX else short


def overdue(row: JobHealth, moment: datetime) -> bool:
    """Команде об этом сбое уже сказано, или он длится дольше срока работы. Свежесть ошибки, в отличие от `_state`,
    не нужна: без удачного прохода работа не починена."""
    return row.alerted_at is not None or (row.failing_since is not None and row.errors >= ENOUGH
                                          and moment - row.failing_since >= JOBS[row.job].limit)


def report(factory, notify=None, now: Optional[datetime] = None, ready=None) -> int:
    """Сообщить команде о работах, у которых вышел срок. Возвращает, сколько работ сейчас не удается."""
    moment = now or datetime.now(UTC)
    with factory() as db:
        rows = [row for row in db.scalars(select(JobHealth).order_by(JobHealth.job)) if row.job in JOBS]
        db.expunge_all()
    states = [(row, _state(row, moment)) for row in rows]
    seen = [moment - row.last_run_at for row in rows if JOBS[row.job].sweep]
    api_down = len(seen) > 1 and min(seen) >= DOWN
    found = [(row, state) for row, state in states if state and not (state == "silent" and api_down)]
    bad = sum(state != "failing" for _, state in found)
    fresh = [(row, state) for row, state in found if row.alerted_at is None]
    due = [row.job for row, state in fresh if state != "failing"]
    if not due or not (ready or alerts.resolve_chat)():
        return bad
    names = [row.job for row, _ in fresh]
    with factory() as db, db.begin():
        # до отправки: ответ потерялся, сообщение могло дойти, сразу не повторяем. Условие отсекает и прогон рядом
        if not db.execute(update(JobHealth).where(JobHealth.job.in_(due), JobHealth.alerted_at.is_(None), or_(
                JobHealth.alert_tried_at.is_(None), JobHealth.alert_tried_at <= moment - RETRY))
                .values(alert_tried_at=moment)).rowcount:
            return bad
        db.execute(update(JobHealth).where(JobHealth.job.in_(names)).values(alert_tried_at=moment))
    if (notify or alerts.send)(message(fresh)):
        with factory() as db, db.begin():
            # работа могла получиться, пока шла отправка: тогда отметка о сообщении ей не нужна
            db.execute(update(JobHealth).where(JobHealth.job.in_(names), JobHealth.alert_tried_at == moment)
                       .values(alerted_at=moment))
    else:
        print("сообщение о сбое фоновых работ не доставлено", file=sys.stderr)
    return bad
