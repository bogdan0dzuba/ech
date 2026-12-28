"""Видно ли команде, что фоновая работа перестала получаться (Issue #1635, находка 2).

Работы прогона `echo-notify` и обходы внутри API ловят свои исключения, чтобы сбой одной не останавливал остальные,
поэтому раньше о нем знал только журнал сервера. Теперь каждая работа после прохода пишет сюда итог (`job_health`,
строка на работу), а прогон `echo-notify` раз в 5 минут шлет команде одно сообщение (`report`), если работа не
удается дольше своего срока.

Правила:
- итогов три: получилось (`ok`), не получилось (`failed`) и нечего было делать (`idle`: не подошел час, нет бота, идет
  запрет после восстановления базы). `idle` счет ошибок не трогает: работа раз в час не должна казаться починенной
  оттого, что следующие одиннадцать прогонов до нее не дошли;
- «дольше срока» считается от первой ошибки подряд, и последняя ошибка при этом свежая (`RECENT`): одна вечерняя
  ошибка работы, которая ночью не запускается, сообщения не дает;
- обход внутри API отмечается на каждом проходе. Отметок нет дольше срока: поток завис или не запущен, это тоже сбой;
- сообщение одно на сбой, все работы одной таблицей; снова, только когда работа успела получиться. В нем же работы,
  которые падают не первый раз, но срока еще не прошли: причина обычно общая. Не доставлено: повтор раз в `RETRY`;
- запись итога никогда не роняет саму работу. База недоступна: итог не записан, об этом сообщает `ops/echo-watch`.

В таблице и сообщении только название работы, время, счетчик и имя класса ошибки: текста ошибок и данных клиентов нет.
"""
import logging
import sys
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Callable, Optional, TypeVar
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert

from echo_api import alerts, tg_format
from echo_api.models import JobHealth

log = logging.getLogger("echo_api.job_health")

MSK = ZoneInfo("Europe/Moscow")
RECENT = timedelta(minutes=90)  # самая редкая работа идет раз в час
RETRY = timedelta(hours=1)
_T = TypeVar("_T")
ALL = "all:"  # проход прошел, но не получилось ни у одного проекта


@dataclass(frozen=True)
class Job:
    title: str
    limit: timedelta = timedelta(hours=3)
    sweep: bool = False  # обход внутри API: отмечается на каждом проходе, поэтому и молчание это сбой


JOBS = {
    "tariff": Job("Начало срока тарифов"),
    "weekly_report": Job("Сборка недельных отчетов"),
    "monthly_report": Job("Сборка месячных отчетов"),
    "digest": Job("Сводки и отчеты клиентам в Telegram", timedelta(hours=1)),
    "stall": Job("Поиск застрявших клиентов"),
    "queue": Job("Сводка команде, кому напомнить"),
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
    "page_edit": Job("Правка страниц", sweep=True),
    "page_improve": Job("Улучшение страниц", timedelta(hours=6), sweep=True),
    "page_merge": Job("Объединение страниц", sweep=True),
}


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
    _upsert(job, values | {"errors": 1, "failing_since": moment},
            values | {"errors": JobHealth.errors + 1, "failing_since": func.coalesce(JobHealth.failing_since, moment)})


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


def sweep(job: str, once: Callable[[], _T]) -> _T:
    """Один проход обхода: записать итог, исключение отдать дальше. Проход без проектов доказывает, что работает сам
    обход, но не то, что починился проект, на котором он спотыкался: такую ошибку он не снимает."""
    try:
        result = once()
    except Exception as e:
        failed(job, _code(e))
        raise
    if not (any(result.values()) if isinstance(result, dict) else result) and _project_error(job):
        idle(job)
    else:
        ok(job)
    return result


def _project_error(job: str) -> bool:
    found = []
    _quietly(lambda db: found.append(db.scalar(select(JobHealth.error).where(JobHealth.job == job))))
    return bool(found and found[0] and found[0].startswith(ALL))


# ---------- сообщение команде ----------

def _state(row: JobHealth, moment: datetime) -> Optional[str]:
    """late: пора сообщить, failing: падает не первый раз, но срок не вышел, silent: обход перестал отмечаться."""
    job = JOBS[row.job]
    if job.sweep and moment - row.last_run_at >= job.limit:
        return "silent"
    if row.failing_since is None or row.last_error_at is None or moment - row.last_error_at > RECENT:
        return None
    if moment - row.failing_since >= job.limit:
        return "late"
    return "failing" if row.errors > 1 else None


def _at(value: Optional[datetime]) -> str:
    return value.astimezone(MSK).strftime("%d.%m %H:%M") if value else "не было"


def _reason(row: JobHealth, state: str) -> str:
    if state == "silent":
        return "нет отметок, работа зависла или не запущена"
    error, why = row.error or "", ""
    if error.startswith(ALL):
        error, why = error[len(ALL):], "не получается ни у одного проекта, "
    return "%sошибок подряд: %d%s" % (why, row.errors, " (%s)" % error if error else "")


HEAD = "Фоновые работы не удаются"
FOOT = ("Сервер продолжает пробовать сам. Что сделать: переслать это сообщение в проект Echo AI, агенты найдут "
        "причину. Время московское, об одном сбое пишем один раз.")


def message(rows: list[tuple[JobHealth, str]]) -> str:
    cells = [[JOBS[r.job].title, _at(r.last_run_at if state == "silent" else r.failing_since), _at(r.last_ok_at),
              _reason(r, state)] for r, state in rows]
    plain = [HEAD, ""] + ["- %s: не удается с %s, последний удачный проход: %s, %s." % tuple(c) for c in cells]
    return tg_format.Alert("\n".join(plain + ["", FOOT]), "<h3>%s</h3>%s<footer>%s</footer>" % (
        HEAD, tg_format.table(["Работа", "Не удается с", "Последний удачный проход", "Что происходит"], cells),
        tg_format.esc(FOOT)))


SUMMARY_MAX = 300  # предел строки в ops/echo-ctl


def summary(db, moment: datetime) -> str:
    """Строка `jobs` для `echo-ctl numbers`: журнал запуска публичный, поэтому только коды работ и классы ошибок. Сбоев
    столько, что строка не помещается: остаются одни коды работ, их хватает (проверено на всех сразу)."""
    rows = [row for row in db.scalars(select(JobHealth).order_by(JobHealth.job)) if row.job in JOBS]
    silent = [row.job for row in rows if _state(row, moment) == "silent"]
    failing = [row for row in rows if row.errors and row.job not in silent]
    full, short = ["jobs: known=%d/%d succeeded=%d failing=%s silent=%s" % (
        len(rows), len(JOBS), sum(row.last_ok_at is not None for row in rows), ",".join(names) or "-",
        ",".join(silent) or "-") for names in (["%s/%d/%s" % (row.job, row.errors, row.error) for row in failing],
                                              [row.job for row in failing])]
    return full if len(full) <= SUMMARY_MAX else short


def report(factory, notify=None, now: Optional[datetime] = None, ready=None) -> int:
    """Сообщить команде о работах, у которых вышел срок. Возвращает, сколько работ сейчас не удается."""
    moment = now or datetime.now(UTC)
    with factory() as db:
        found = [(row, state) for row in db.scalars(select(JobHealth).order_by(JobHealth.job)) if row.job in JOBS
                 and (state := _state(row, moment)) is not None]
        db.expunge_all()
    bad = sum(state != "failing" for _, state in found)
    fresh = [(row, state) for row, state in found if row.alerted_at is None]
    due = [row for row, state in fresh if state != "failing"
           and (row.alert_tried_at is None or moment - row.alert_tried_at >= RETRY)]
    if not due or not (ready or alerts.resolve_chat)():
        return bad
    names = [row.job for row, _ in fresh]
    with factory() as db, db.begin():  # до отправки: ответ потерялся, сообщение могло дойти, сразу не повторяем
        db.execute(update(JobHealth).where(JobHealth.job.in_(names)).values(alert_tried_at=moment))
    if (notify or alerts.send)(message(fresh)):
        with factory() as db, db.begin():
            # работа могла получиться, пока шла отправка: тогда отметка о сообщении ей не нужна
            db.execute(update(JobHealth).where(JobHealth.job.in_(names), JobHealth.alert_tried_at == moment)
                       .values(alerted_at=moment))
    else:
        print("сообщение о сбое фоновых работ не доставлено", file=sys.stderr)
    return bad
