"""Остановка фоновых процессов клиента (Issue #627, PR 1 плана удаления данных; docs/DATA-DELETION.md, раздел 4).

Одно состояние обслуживания `service_hold(db, client_id)`: None (клиент обслуживается) или причина остановки. Его читают
все фоновые процессы в месте захвата работы, а не ручная пауза публикаций (`client.publishing_paused_*`): паузу админ
снимает кнопкой («Снять паузу»), `service_hold` она не затрагивает, снять его можно только изменением самой причины
(раздел 4.2: отзыв и отказ по заявке, возврат одобренной заявки суперадмином, смена статуса клиента).

Причины (порядок = старшинство, первая найденная возвращается):
  deleted             статус клиента `deleted` (ставит исполнение удаления, echo_api.client_delete, миграция 0064)
  deletion_approved   заявка на удаление одобрена, исполнение еще не прошло
  closed              статус клиента `closed`
  deletion_overdue    заявка `new` без решения дольше 10 рабочих дней от подачи (RESPONSE_WORKING_DAYS)
  site_off            сайт отключен владельцем проекта в кабинете (client.site_off_at, echo_api.site_off): обратимая
                      пауза, данные и доступы сохраняются; стоит выше легких причин, чтобы ступень была полной
  deletion_request    заявка `new`
  suspended           статус клиента `suspended`

Две ступени (матрица раздела 4.1):
  light  `deletion_request`, `suspended`: стоят публикатор, правки сайта, IndexNow, генерация, импорт статей; сборщики
         чисел, проверка токенов и сводки работают (заявку можно отозвать, сбор наружу ничего
         не выпускает; отправка карты сайта в Вебмастер стоит);
  full   остальные причины (и `site_off`): дополнительно стоят сборщики Метрики, Вебмастера, Google и результатов
         статей, проверка и обновление токенов, сводки и отправка Telegram, замеры нейросетей.
Выгрузка блога (`blog.export_all`) уже вышедший блог не снимает: в карту попадают только вышедшие через публикатор
статьи, новых вышедших при остановке публикатора и импорта нет.

Для массовых выборок есть SQL-условие (`hold_clause`, `not_held`): функцию не нужно звать на каждого клиента.
Рабочие дни считаются без праздников, с запасом не в пользу оператора (решение 79); дата по UTC.
"""
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import and_, exists, or_, select
from sqlalchemy.orm import Session

from echo_api.models import Client, DeletionRequest

RESPONSE_WORKING_DAYS = 10  # срок ответа на обращение о персональных данных, рабочих дней (152-ФЗ, ст. 21, ч. 5.1; В7)
DECISION_DAY = 18  # решение суперадмина по заявке не позже 18-го дня от подачи (docs/DATA-DELETION.md, раздел 5.1)
REMINDER_DAY = 14  # на 14-й день без решения оператору уходит оповещение (раздел 4.3)
DEADLINE_DAYS = 30  # срок исполнения от подачи (ст. 21, ч. 5)
DEADLINE_WARNING_WORKING_DAYS = 5  # оповещение за столько рабочих дней до 30 дней от подачи

DELETED = "deleted"
DELETION_APPROVED = "deletion_approved"
CLOSED = "closed"
DELETION_OVERDUE = "deletion_overdue"
SITE_OFF = "site_off"
DELETION_REQUEST = "deletion_request"
SUSPENDED = "suspended"
# старшинство; полные причины раньше легких: при нескольких причинах ступень берется у первой
REASONS = (DELETED, DELETION_APPROVED, CLOSED, DELETION_OVERDUE, SITE_OFF, DELETION_REQUEST, SUSPENDED)

LIGHT = "light"
FULL = "full"
LEVEL_OF = {DELETION_REQUEST: LIGHT, SUSPENDED: LIGHT, DELETION_OVERDUE: FULL, DELETION_APPROVED: FULL, CLOSED: FULL,
            DELETED: FULL, SITE_OFF: FULL}
STATUSES = {LIGHT: ("suspended", "closed", "deleted"), FULL: ("closed", "deleted")}  # статусы клиента по ступени

# процессы и ступень, с которой они стоят (матрица 4.1); порядок = порядок показа на экране заявки
PROCESSES = (
    ("publisher", LIGHT), ("site_edit", LIGHT), ("indexnow", LIGHT), ("generation", LIGHT), ("import", LIGHT),
    ("metrika", FULL), ("webmaster", FULL), ("google", FULL), ("article_results", FULL), ("token_health", FULL),
    ("notify", FULL), ("reports", FULL),
)


def level_of(reason: str | None) -> str | None:
    return LEVEL_OF.get(reason) if reason else None


def due_on(created: datetime, days: int = RESPONSE_WORKING_DAYS) -> date:
    """Срок ответа: created + days рабочих дней (пн-пт, праздники не учитываются: срок с запасом не в пользу оператора,
    окончательный срок сверяют вручную). Дата по UTC."""
    cur = created.astimezone(UTC).date()
    left = days
    while left:
        cur += timedelta(days=1)
        if cur.weekday() < 5:
            left -= 1
    return cur


def working_days_before(day: date, days: int) -> date:
    """Дата за `days` рабочих дней до `day` (пн-пт)."""
    cur = day
    left = days
    while left:
        cur -= timedelta(days=1)
        if cur.weekday() < 5:
            left -= 1
    return cur


def overdue_cutoff(today: date) -> datetime:
    """Граница `deletion_overdue`: заявка `new`, поданная раньше этого момента, просрочена (`due_on(created) < today`).
    `due_on` не убывает с подачей, поэтому достаточно найти последний день подачи, у которого срок уже прошел."""
    day = today - timedelta(days=1)
    for _ in range(60):
        if due_on(datetime(day.year, day.month, day.day, tzinfo=UTC)) < today:
            nxt = day + timedelta(days=1)
            return datetime(nxt.year, nxt.month, nxt.day, tzinfo=UTC)
        day -= timedelta(days=1)
    raise RuntimeError("граница просрочки не найдена")  # недостижимо при RESPONSE_WORKING_DAYS = 10


def _today(now: datetime | None) -> date:
    return (now or datetime.now(UTC)).astimezone(UTC).date()


def reason_for(client_status: str | None, requests, now: datetime | None = None, site_off: bool = False) -> str | None:
    """Причина остановки по статусу клиента, его заявкам (строкам (status, created_at)) и отключению сайта
    владельцем; чистая функция."""
    today = _today(now)
    found = {SITE_OFF} if site_off else set()
    if client_status in ("deleted", "closed", "suspended"):
        found.add(client_status)
    for status, created in requests:
        if status == "approved":
            found.add(DELETION_APPROVED)
        elif status == "new":
            found.add(DELETION_OVERDUE if due_on(created) < today else DELETION_REQUEST)
    for reason in REASONS:
        if reason in found:
            return reason
    return None


def service_hold(db: Session, client_id, now: datetime | None = None) -> str | None:
    """None или причина остановки клиента. Нет клиента: None (вызывающий сам решает, что делать с отсутствующим)."""
    row = db.execute(select(Client.status, Client.site_off_at).where(Client.id == client_id)).first()
    if row is None:
        return None
    requests = db.execute(select(DeletionRequest.status, DeletionRequest.created_at).where(
        DeletionRequest.client_id == client_id, DeletionRequest.status.in_(("new", "approved")))).all()
    return reason_for(row[0], [(s, c) for s, c in requests], now, site_off=row[1] is not None)


def is_held(db: Session, client_id, level: str = LIGHT, now: datetime | None = None) -> bool:
    """Остановлен ли процесс этой ступени: light-процесс стоит при любой причине, full-процесс только при полной."""
    reason = service_hold(db, client_id, now)
    return reason is not None and (level == LIGHT or LEVEL_OF[reason] == FULL)


def held_in(factory, client_id, level: str = LIGHT, now: datetime | None = None) -> bool:
    """То же по фабрике сессий (для сборщиков, у которых нет открытой сессии)."""
    with factory() as db:
        held = is_held(db, client_id, level, now)
        db.rollback()
        return held


def hold_clause(level: str = LIGHT, now: datetime | None = None):
    """SQL-условие «клиент остановлен» для запроса, где есть `Client` (столбцы Client.status и Client.id)."""
    today = _today(now)
    new = DeletionRequest.status == "new"
    if level == FULL:
        overdue = and_(new, DeletionRequest.created_at < overdue_cutoff(today))
        request = or_(DeletionRequest.status == "approved", overdue)
    else:
        request = DeletionRequest.status.in_(("new", "approved"))
    return or_(Client.status.in_(STATUSES[LIGHT if level == LIGHT else FULL]), Client.site_off_at.is_not(None),
               exists().where(DeletionRequest.client_id == Client.id, request))


def held_ids(level: str = LIGHT, now: datetime | None = None):
    """Подзапрос: id остановленных клиентов этой ступени."""
    return select(Client.id).where(hold_clause(level, now))


def not_held(column, level: str = LIGHT, now: datetime | None = None):
    """Условие «клиент в `column` не остановлен» для запроса по таблице с client_id (без соединения с Client)."""
    return column.not_in(held_ids(level, now))


def processes(reason: str | None) -> dict:
    """Что стоит и что еще работает при этой причине (для экрана заявки админки)."""
    level = level_of(reason)
    stopped = [name for name, lvl in PROCESSES if level is not None and (lvl == LIGHT or level == FULL)]
    return {"reason": reason, "level": level, "stopped": stopped,
            "running": [name for name, _ in PROCESSES if name not in stopped]}
