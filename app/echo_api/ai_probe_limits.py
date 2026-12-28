"""Лимиты расходов на контрольные замеры нейросетей и атомарный резерв попытки (Issue #661, docs/AI-VISIBILITY.md, 3.3;
docs/AI-PROBE-PROVIDERS.md).

Четыре лимита в копейках, по умолчанию ноль, а ноль это «запрос запрещен»:
- `total_month`: общий в месяц по всем клиентам и системам (бюджет владельца по B14.16);
- `client_month`: на одного клиента в месяц;
- `system_month`: на систему в месяц по всем клиентам (свое значение у каждой системы);
- `day_total`: общий в сутки (день и месяц по Москве, как `ai_probe_spend.day`).

Предел от владельца. Владелец 16.12.2026 выбрал вариант «Сразу всем клиентам: пять систем, около 330-454 руб. на
клиента в месяц» (карточка B14.16). Следствия, которые вывел архитектор (docs/AI-VISIBILITY.md, 6.4, это не слова
владельца): предел на клиента в месяц `CLIENT_MONTH_CAP_KOP` 455 руб.; общий месячный лимит не больше 455 руб. на
каждого клиента с утвержденной панелью. Значение вшито в код, а не в поле админки: поднять его можно только PR
с решением.
Лимиты, заданные выше предела, не действуют: проверка берет меньшее из заданного и предела.

Лимиты и флаг `live` меняет только суперадмин (не admin и не клиент), каждое изменение пишется в журнал платформы
(`ai_probe.limit`, `ai_probe.live`: имя лимита, система, направление изменения `up`, `down` или `same`, ссылка
B14.16; сумм нет, журнал видит и admin без раздела finance).

Атомарность. `reserve_attempt` берет блокировку `pg_advisory_xact_lock` на всю проверку и запись строки расхода: две
одновременные попытки не пройдут обе, если остатка хватает только на одну. Блокировка держится до COMMIT, поэтому
вызывающий фиксирует транзакцию сразу после резерва, до запроса к системе (запрос под блокировкой недопустим).

Выключатель `ECHO_AI_PROBE_MODE`: `off` (по умолчанию и при любом неизвестном значении), `fake` (только тесты с
поддельным адаптером) и `live` (платный замер возможен, но идет только при флаге `ai_probe.live`, который ставит
суперадмин вместе с лимитами: `launch`). Лимиты fake-замеров
считаются отдельно от live: тесты лимитов идут с поддельным адаптером и не расходуют настоящий бюджет.
"""
import math
import os
from calendar import monthrange
from dataclasses import dataclass, field
from datetime import date, datetime

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from echo_api import ai_probe_store as st
from echo_api import service_hold
from echo_api.ai_providers import SYSTEM_RE, LiveDisabled
from echo_api.models import AiPanel, AiProbeRun, AiProbeSpend, AppUser, PlatformAuditLog, PlatformSetting, now

MODE_ENV = "ECHO_AI_PROBE_MODE"
MODES = ("off", "fake", "live")
CLIENT_MONTH_CAP_KOP = 45_500  # 455 руб. на клиента в месяц: вывод архитектора из карточки владельца (docs 6.4)
ALERT_SHARE = 0.8  # оповещение нам при 80% месячного лимита
MAX_LIMIT_KOP = 1_000_000_000
LOCK_KEY = (661, 1)  # pg_advisory_xact_lock(int, int): замок резервов и лимитов
PREFIX = "ai_probe.limit."
LIVE_KEY = "ai_probe.live"
SYSTEMS_KEY = "ai_probe.systems"  # какие нейросети спрашиваем: имена через запятую
PER_MONTH_KEY = "ai_probe.per_month"  # замеров в месяц
GAP_DAYS = {1: 31, 2: 16}  # замеров в месяц -> дней между замерами: в календарном месяце их не больше обещанного
QUESTIONS = 20  # вопросов в панели не больше
RESERVE = 1.15  # запас на повторы вопросов
ALERT_PREFIX = "ai_probe.alert80."
WAIT_PREFIX = "ai_probe.wait."  # с какого времени поставщик не отдает список моделей
WAIT_TOLD = "|sent"  # хвост значения отметки: о начале ожидания уже сообщили
DECISION = "B14.16"  # ссылка в журнале платформы: решение владельца о бюджете
PLAIN_LIMITS = ("total_month", "client_month", "day_total")
LIMIT_WORDS = {"total_month": "общий в месяц", "client_month": "на клиента в месяц",
               "system_month": "на систему в месяц", "day_total": "общий в сутки"}


class LimitError(Exception):
    """Ошибка изменения лимитов: code латиницей (для API), status HTTP."""

    def __init__(self, code: str, status: int = 422):
        super().__init__(code)
        self.code, self.status = code, status


class LimitExceeded(Exception):
    """Лимит не позволяет попытку: which (имя лимита), need (нужно копеек), left (осталось копеек, не меньше нуля)."""

    def __init__(self, which: str, need: int, left: int, system: str | None = None):
        super().__init__(which)
        self.which, self.need, self.left, self.system = which, need, left, system


@dataclass
class Limits:
    total_month: int = 0
    client_month: int = 0
    day_total: int = 0
    system_month: dict = field(default_factory=dict)  # система -> копейки; нет ключа = 0 = запрещено


def mode(value=None) -> str:
    """Режим из окружения (`ECHO_AI_PROBE_MODE`) или из аргумента: off, fake или live; любое другое значение, пустое
    и неизвестное, это off (аварийный выключатель, docs/AI-VISIBILITY.md, 3.3)."""
    raw = os.getenv(MODE_ENV, "") if value is None else value
    raw = raw.strip().lower() if isinstance(raw, str) else ""
    return raw if raw in MODES else "off"


def month_bounds(day: date) -> tuple[date, date]:
    return day.replace(day=1), day.replace(day=monthrange(day.year, day.month)[1])


def _int(raw) -> int:
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return 0
    return value if 0 <= value <= MAX_LIMIT_KOP else 0


def clients_with_panel(db: Session) -> int:
    """Клиенты с утвержденной панелью, кроме остановленных: по ним считается общий предел месяца."""
    return int(db.scalar(select(func.count(func.distinct(AiPanel.client_id))).where(
        AiPanel.status == "approved", service_hold.not_held(AiPanel.client_id, service_hold.FULL))))


def total_cap(db: Session) -> int:
    return CLIENT_MONTH_CAP_KOP * clients_with_panel(db)


def load(db: Session) -> Limits:
    """Заданные лимиты (без предела владельца). Нет строки или неверное значение: ноль, то есть запрещено."""
    rows = db.execute(select(PlatformSetting.key, PlatformSetting.value)
                      .where(PlatformSetting.key.like(PREFIX + "%"))).all()
    limits = Limits()
    for key, value in rows:
        name = key[len(PREFIX):]
        if name in PLAIN_LIMITS:
            setattr(limits, name, _int(value))
        elif name.startswith("system_month.") and SYSTEM_RE.fullmatch(name.split(".", 1)[1]):
            limits.system_month[name.split(".", 1)[1]] = _int(value)
    return limits


def effective(db: Session) -> Limits:
    """Лимиты, которые действуют: заданное не выше предела владельца (`CLIENT_MONTH_CAP_KOP` на клиента, общий не
    выше 455 руб. на каждого клиента с панелью)."""
    limits = load(db)
    limits.client_month = min(limits.client_month, CLIENT_MONTH_CAP_KOP)
    limits.total_month = min(limits.total_month, total_cap(db))
    return limits


def live_flag(db: Session) -> bool:
    row = db.get(PlatformSetting, LIVE_KEY)
    return row is not None and row.value == "on"


def chosen(db: Session) -> tuple[list[str], int]:
    """(выбранные системы, замеров в месяц). Ничего не выбрано: пустой список, замеров нет."""
    rows = {key: value for key, value in db.execute(select(PlatformSetting.key, PlatformSetting.value).where(
        PlatformSetting.key.in_((SYSTEMS_KEY, PER_MONTH_KEY))))}
    systems = [s for s in rows.get(SYSTEMS_KEY, "").split(",") if SYSTEM_RE.fullmatch(s)]
    per_month = _int(rows.get(PER_MONTH_KEY))
    return systems, per_month if per_month in GAP_DAYS else 1


def month_plan(quotes: dict, per_month: int, clients: int) -> dict:
    """Сколько денег просит выбор (копейки): на систему по всем клиентам, на клиента, всего. quotes: система -> оценка
    одного вопроса."""
    one = {name: math.ceil(quote * QUESTIONS * RESERVE) * per_month for name, quote in quotes.items()}
    return {"system": {name: kop * clients for name, kop in one.items()}, "client": sum(one.values()),
            "total": sum(one.values()) * clients}


def launch(db: Session, actor, quotes: dict, per_month: int, total_kop: int) -> dict:
    """Включить платный замер одним шагом: системы, частота, лимиты ровно под этот выбор и флаг. total_kop это сумма,
    которую человек видел на экране: разошлась с расчетом (появился клиент, сменилась цена): `changed`, ничего не
    записано. Вызывать под `lock`, изменение до COMMIT вызывающего."""
    _super(actor)
    if not quotes or per_month not in GAP_DAYS:
        raise LimitError("bad_value")
    clients = clients_with_panel(db)
    if clients == 0:
        raise LimitError("no_panels", 409)
    plan = month_plan(quotes, per_month, clients)
    if plan["client"] > CLIENT_MONTH_CAP_KOP:
        raise LimitError("over_owner_cap")
    if plan["total"] != total_kop:
        raise LimitError("changed", 409)
    for name in set(load(db).system_month) - set(quotes):
        set_limit(db, actor, "system_month", 0, name)
    for name, kop in plan["system"].items():
        set_limit(db, actor, "system_month", kop, name)
    set_limit(db, actor, "client_month", plan["client"])
    set_limit(db, actor, "total_month", plan["total"])
    set_limit(db, actor, "day_total", plan["total"])
    _put(db, actor, SYSTEMS_KEY, ",".join(sorted(quotes)))
    _put(db, actor, PER_MONTH_KEY, str(per_month))
    set_live(db, actor, True)
    return plan


def _super(actor) -> None:
    if not isinstance(actor, AppUser) or actor.platform_role != "super_admin":
        raise LimitError("super_admin_only", 403)


def _put(db: Session, actor: AppUser, key: str, value: str) -> None:
    stmt = insert(PlatformSetting).values(key=key, value=value, updated_by=actor.id, updated_at=now())
    db.execute(stmt.on_conflict_do_update(index_elements=["key"], set_={
        "value": stmt.excluded.value, "updated_by": actor.id, "updated_at": stmt.excluded.updated_at}))


def set_limit(db: Session, actor, name: str, kop, system: str | None = None) -> dict:
    """Задать лимит (копейки). Только суперадмин; запись в журнал платформы. Клиентский лимит не больше предела
    455 руб., общий месячный не больше 455 руб. на каждого клиента с утвержденной панелью. Изменение до COMMIT
    вызывающего."""
    _super(actor)
    if name not in PLAIN_LIMITS + ("system_month",):
        raise LimitError("bad_limit")
    if name == "system_month":
        if not isinstance(system, str) or not SYSTEM_RE.fullmatch(system):
            raise LimitError("bad_system")
    elif system is not None:
        raise LimitError("bad_system")
    if not isinstance(kop, int) or isinstance(kop, bool) or not 0 <= kop <= MAX_LIMIT_KOP:
        raise LimitError("bad_amount")
    if name == "client_month" and kop > CLIENT_MONTH_CAP_KOP:
        raise LimitError("over_owner_cap")
    if name == "total_month" and kop > total_cap(db):
        raise LimitError("over_owner_cap")
    key = PREFIX + (name if name != "system_month" else "system_month." + system)
    old = db.get(PlatformSetting, key)
    before = _int(old.value) if old else 0
    _put(db, actor, key, str(kop))
    # суммы в журнал не пишутся: его видит admin с разделом «Журнал действий» без раздела finance (docs/ADMIN.md);
    # только имя лимита, система и направление изменения
    db.add(PlatformAuditLog(actor_user_id=actor.id, actor_role=actor.platform_role, action="ai_probe.limit",
                            object_id=name, detail={"system": system, "direction": (
                                "up" if kop > before else "down" if kop < before else "same"),
                                "decision": DECISION}))
    db.flush()
    return {"name": name, "system": system, "kop": kop}


def set_live(db: Session, actor, enabled) -> bool:
    """Флаг `live`. Только суперадмин; без ненулевого общего месячного лимита не включается. Выключатель сервера
    `ECHO_AI_PROBE_MODE` решает отдельно: пока там не `live`, флаг ничего не запускает."""
    _super(actor)
    if not isinstance(enabled, bool):
        raise LimitError("bad_value")
    if enabled and (effective(db).total_month <= 0 or effective(db).client_month <= 0):
        raise LimitError("no_budget", 409)
    _put(db, actor, LIVE_KEY, "on" if enabled else "off")
    db.add(PlatformAuditLog(actor_user_id=actor.id, actor_role=actor.platform_role, action="ai_probe.live",
                            object_id="live", detail={"enabled": enabled, "decision": DECISION}))
    db.flush()
    return enabled


def lock(db: Session) -> None:
    """Замок резервов до конца транзакции (COMMIT или ROLLBACK)."""
    db.execute(select(func.pg_advisory_xact_lock(*LOCK_KEY)))


def _left(limit: int, spent: int) -> int:
    return max(0, limit - spent)


def check(db: Session, *, run_mode: str, client_id, system: str, need_kop: int, day: date) -> None:
    """Проверить все четыре лимита для расхода need_kop; нарушенный: LimitExceeded. Ноль (по умолчанию) запрещает
    даже нулевой расход. Вызывать под замком `lock`, иначе параллельные проверки обе пройдут."""
    limits = effective(db)
    first, last = month_bounds(day)
    total_spent = st.spent_kop(db, since=first, until=last, mode=run_mode)
    client_spent = st.spent_kop(db, client_id=client_id, since=first, until=last, mode=run_mode)
    system_spent = st.spent_kop(db, system=system, since=first, until=last, mode=run_mode)
    day_spent = st.spent_kop(db, since=day, until=day, mode=run_mode)
    sys_limit = limits.system_month.get(system, 0)
    for which, limit, spent in (("total_month", limits.total_month, total_spent),
                                ("client_month", limits.client_month, client_spent),
                                ("system_month", sys_limit, system_spent),
                                ("day_total", limits.day_total, day_spent)):
        if limit <= 0 or spent + need_kop > limit:
            raise LimitExceeded(which, need_kop, _left(limit, spent), system if which == "system_month" else None)


def reserve_attempt(db: Session, run: AiProbeRun, key: str, attempt: int, quote_kop: int,
                    day: date | None = None) -> AiProbeSpend:
    """Резерв попытки: проверка лимитов и строка расхода одним шагом под замком. Не прошел: LimitExceeded, строки
    нет. Прошел: строка `reserved` во flush; вызывающий обязан сразу сделать COMMIT (замок держится до него). Замер
    выключили на ходу: LiveDisabled, следующий вопрос не уходит."""
    when = day or st.moscow_day()
    lock(db)
    if run.mode == "live" and not live_flag(db):
        raise LiveDisabled("замер выключили")
    check(db, run_mode=run.mode, client_id=run.client_id, system=run.system, need_kop=quote_kop, day=when)
    return st.reserve(db, run, key, attempt, quote_kop, day=when)


def precheck(db: Session, run: AiProbeRun, total_quote_kop: int, day: date | None = None) -> None:
    """Перед замером: хватает ли остатков на все вопросы хотя бы по одной попытке. Не хватает: LimitExceeded, замер не
    начинается (частичного замера нет). Строк не пишет."""
    lock(db)
    check(db, run_mode=run.mode, client_id=run.client_id, system=run.system, need_kop=total_quote_kop,
          day=day or st.moscow_day())


def month_usage(db: Session, run_mode: str, day: date) -> tuple[int, int]:
    """(потрачено копеек за месяц, действующий общий месячный лимит)."""
    first, last = month_bounds(day)
    return st.spent_kop(db, since=first, until=last, mode=run_mode), effective(db).total_month


def alert_key(run_mode: str, day: date) -> str:
    """Отметка своя у каждого режима: расходы fake и live считаются отдельно, оповещение о настоящих деньгах не должно
    гаситься тестовым (приемка PR 675, О1)."""
    return "%s%s.%s" % (ALERT_PREFIX, run_mode, day.strftime("%Y-%m"))


def claim_alert(db: Session, run_mode: str, day: date) -> bool:
    """Отметка «оповещение о 80% за месяц отправлено»: True один раз за месяц и режим (INSERT ... ON CONFLICT DO
    NOTHING)."""
    key = alert_key(run_mode, day)
    stmt = insert(PlatformSetting).values(key=key, value="sent", updated_by=None, updated_at=now()) \
        .on_conflict_do_nothing(index_elements=["key"]).returning(PlatformSetting.key)
    return db.execute(stmt).scalar() is not None


def release_alert(db: Session, run_mode: str, day: date) -> None:
    row = db.get(PlatformSetting, alert_key(run_mode, day))
    if row is not None:
        db.delete(row)


def _wait_key(run_mode: str, system: str, kind: str) -> str:
    return "%s%s.%s.%s" % (WAIT_PREFIX, run_mode, system, kind)


def models_wait(db: Session, run_mode: str, system: str, kind: str, waiting: bool, moment: datetime) -> datetime | None:
    """Отметка «список моделей не получен» по системе и виду: с какого времени ждем. Список получен: отметка снимается.
    Испорченное значение отсчет начинает заново. Изменение до COMMIT вызывающего."""
    key = _wait_key(run_mode, system, kind)
    if not waiting:
        db.execute(delete(PlatformSetting).where(PlatformSetting.key == key))
        return None
    # замок строки до COMMIT: две копии службы видят одно начало ожидания
    db.execute(insert(PlatformSetting).values(key=key, value=moment.isoformat(), updated_by=None, updated_at=moment)
               .on_conflict_do_nothing(index_elements=["key"]))
    row = db.scalars(select(PlatformSetting).where(PlatformSetting.key == key).with_for_update()
                     .execution_options(populate_existing=True)).one_or_none()
    if row is None:  # другая копия службы список получила и отметку сняла
        return moment
    try:
        since = datetime.fromisoformat(row.value.removesuffix(WAIT_TOLD))
    except ValueError:
        since = None
    if since is None or since.tzinfo is None or since > moment:
        since, row.value, row.updated_at = moment, moment.isoformat(), moment
        db.flush()
    return since


def claim_wait_alert(db: Session, run_mode: str, system: str, kind: str) -> bool:
    """Отметка «о начале ожидания сообщили»: True один раз за ожидание, в том числе у двух копий службы."""
    key = db.scalar(update(PlatformSetting).where(
        PlatformSetting.key == _wait_key(run_mode, system, kind), ~PlatformSetting.value.endswith(WAIT_TOLD))
        .values(value=PlatformSetting.value + WAIT_TOLD).returning(PlatformSetting.key)
        .execution_options(synchronize_session=False))
    return key is not None


def release_wait_alert(db: Session, run_mode: str, system: str, kind: str) -> None:
    """Оповещение не принято: сообщим при следующем запуске, начало ожидания прежнее."""
    db.execute(update(PlatformSetting).where(PlatformSetting.key == _wait_key(run_mode, system, kind)).values(
        value=func.replace(PlatformSetting.value, WAIT_TOLD, "")).execution_options(synchronize_session=False))


def forget_waits(db: Session, run_mode: str, waiting: set) -> None:
    """Снять отметки систем, у которых ждать некому (`waiting`: пары (система, вид) с назначенными замерами): список
    без замеров не проверяется, и отметка прошлого сбоя выдала бы новый за старый."""
    db.execute(delete(PlatformSetting).where(
        PlatformSetting.key.startswith("%s%s." % (WAIT_PREFIX, run_mode), autoescape=True),
        PlatformSetting.key.not_in([_wait_key(run_mode, system, kind) for system, kind in waiting])))


def status(db: Session, day: date | None = None) -> dict:
    """Состояние для админки: режим, флаг live, заданные и действующие лимиты, потрачено, предел владельца. Только
    числа и имена систем."""
    today = day or st.moscow_day()
    first, last = month_bounds(today)
    set_, eff = load(db), effective(db)
    out = {"mode": mode(), "live": live_flag(db), "decision": DECISION, "client_month_cap_kop": CLIENT_MONTH_CAP_KOP,
           "total_month_cap_kop": total_cap(db), "clients": clients_with_panel(db),
           "limits": {n: getattr(set_, n) for n in PLAIN_LIMITS} | {"system_month": dict(set_.system_month)},
           "effective": {n: getattr(eff, n) for n in PLAIN_LIMITS} | {"system_month": dict(eff.system_month)},
           "spent": {}}
    for run_mode in ("live", "fake"):
        out["spent"][run_mode] = {"month_kop": st.spent_kop(db, since=first, until=last, mode=run_mode),
                                  "day_kop": st.spent_kop(db, since=today, until=today, mode=run_mode)}
    return out


__all__ = ["CLIENT_MONTH_CAP_KOP", "LimitError", "LimitExceeded", "Limits", "check", "chosen",
           "claim_alert", "claim_wait_alert", "effective", "forget_waits", "launch", "load", "mode", "models_wait",
           "month_plan", "precheck", "release_wait_alert", "reserve_attempt", "set_limit", "set_live", "status"]
