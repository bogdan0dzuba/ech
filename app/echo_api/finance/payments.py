"""Оплаты клиентов за период и статус аккаунта (docs/ADMIN.md, раздел 4а; Issue #93). Только расчеты и чтение.

Оплата описывает, за какой период клиент заплатил. В ДДС и «Приходы по клиентам» она не входит: деньги считаются
только по операциям выписок (fin_transaction). Нет оплат: состояние «нет данных», а не ноль и не «просрочен».
"""
import calendar
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from echo_api.finance.models import ClientPayment, FinTransaction
from echo_api.models import AppUser, Client, Membership, ServicePackage, Site

MSK = ZoneInfo("Europe/Moscow")
STATUSES = ("trial", "active", "suspended", "closed")
EXPIRING_DAYS = 14  # «истекает через N дней»: 14 и меньше (раздел 4а)
ONE_DAY = timedelta(days=1)


def today() -> date:
    """Сегодня по Москве: оплаты и периоды вводятся датами без времени."""
    return datetime.now(MSK).date()


def add_months(day: date, months: int) -> date:
    """Тот же день через N месяцев; 31 января + 1 месяц = 28 (29) февраля."""
    y, m = divmod(day.month - 1 + months, 12)
    year, month = day.year + y, m + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def monthly(period_from: date, period_to: date, amount_minor: int) -> list[dict]:
    """Справочная помесячная раскладка: месяцы от даты начала периода, сумма поровну, остаток копеек в последний
    месяц (сумма сходится до копейки). Неполный последний месяц считается месяцем. В ДДС не участвует."""
    starts = []
    while (start := add_months(period_from, len(starts))) <= period_to:
        starts.append(start)
    n = len(starts)
    base, rest = divmod(amount_minor, n)
    out = []
    for i, start in enumerate(starts):
        end = starts[i + 1] - ONE_DAY if i + 1 < n else period_to
        out.append({"from": start.isoformat(), "to": end.isoformat(),
                    "amount_minor": base + (rest if i == n - 1 else 0)})
    return out


def merged(periods, *, touching: bool = True) -> list[tuple[date, date]]:
    """Непрерывные отрезки оплаченного времени: смежные и пересекающиеся периоды сливаются. touching=False:
    смежные остаются отдельными."""
    out: list[list[date]] = []
    for start, end in sorted(periods):
        if out and start <= out[-1][1] + (ONE_DAY if touching else timedelta(0)):
            out[-1][1] = max(out[-1][1], end)
        else:
            out.append([start, end])
    return [(a, b) for a, b in out]


def state_of(periods, on: date) -> dict:
    """Состояние оплаты на дату по действующим (не аннулированным) периодам.

    paid: сегодня внутри оплаченного отрезка, больше 14 дней до конца; expiring: 14 дней и меньше; expired: сегодня
    не оплачено, а прошлый оплаченный отрезок был (дни просрочки от его конца; будущая оплата, если есть, в next_*);
    upcoming: прошлых оплат нет, оплачен только будущий период; no_data: действующих оплат нет."""
    spans = merged(periods)
    out = {"state": "no_data", "period_from": None, "period_to": None, "days_left": None, "days_overdue": None,
           "next_from": None, "next_to": None}
    if not spans:
        return out
    future = [s for s in spans if s[0] > on]
    if future:
        out["next_from"], out["next_to"] = future[0][0].isoformat(), future[0][1].isoformat()
    for start, end in spans:
        if start <= on <= end:
            left = (end - on).days
            return {**out, "state": "expiring" if left <= EXPIRING_DAYS else "paid", "period_from": start.isoformat(),
                    "period_to": end.isoformat(), "days_left": left}
    past = [s for s in spans if s[1] < on]
    if past:
        start, end = past[-1]
        return {**out, "state": "expired", "period_from": start.isoformat(), "period_to": end.isoformat(),
                "days_overdue": (on - end).days}
    start, end = future[0]
    return {**out, "state": "upcoming", "period_from": start.isoformat(), "period_to": end.isoformat()}


def counted_from(start: date, periods, since: date) -> list[tuple[date, date]]:
    """Оплаченные периоды, отсчитанные от дня start вместо первого оплаченного дня: целые месяцы остаются целыми
    месяцами, остаток днями. Две оплаты по месяцу дают столько же, сколько одна за два: месяцы складываем и
    откладываем от start, а не от конца прошлой оплаты (31 января, 28 февраля, 28 марта теряли три дня).
    Промежутки между оплатами убираются: до первой статьи дни не шли, пропустить их клиент не
    мог. Пересечения остаются (две части оплаты одного месяца не дают двух месяцев). Закончившиеся до дня since
    (дата, записанная в тарифе) относятся к прежнему договору и не двигаются, как и в commerce.covered_until."""
    blocks: list[tuple[date, date, tuple]] = []  # первый день, день после последнего, отсчет
    for first, last in merged([p for p in periods if p[1] >= since], touching=False):
        end = last + ONE_DAY
        if not blocks:
            count = (first, start, 0)  # прежний день first встает на start плюс столько месяцев
        else:
            prev = blocks[-1][1]
            origin, to, done = count
            n = _months(origin, prev)
            whole = add_months(origin, n) == prev
            # оплачены целые месяцы от своего первого дня: 28 февраля - 27 марта после 31 января
            if first != prev or whole and add_months(first, _months(first, end)) == end:
                count = (first, to, done + n) if whole else (first, _shift(prev, *count), 0)
        blocks.append((first, end, count))

    def move(a: date, b: date) -> tuple[date, date]:
        count = next(c for first, end, c in blocks if first <= a < end)
        # в коротком месяце последние дни сливаются: период не короче одного дня
        return _shift(a, *count), max(_shift(a, *count), _shift(b + ONE_DAY, *count) - ONE_DAY)

    return [move(a, b) if b >= since else (a, b) for a, b in periods]


def _months(first: date, day: date) -> int:
    """Сколько полных месяцев прошло от дня first до дня day."""
    n = 0
    while add_months(first, n + 1) <= day:
        n += 1
    return n


def _shift(day: date, first: date, to: date, done: int) -> date:
    """Куда встанет день, если день first встал на «to плюс done месяцев»."""
    n = _months(first, day)
    return min(add_months(to, done + n) + (day - add_months(first, n)), add_months(to, done + n + 1))


def waiting_packages(db: Session, client_ids=None) -> list[ServicePackage]:
    """Тарифы, срок которых начнет первая статья."""
    query = select(ServicePackage).where(ServicePackage.closed_at.is_(None),
                                         ServicePackage.awaits_first_article.is_(True))
    if client_ids is not None:
        query = query.where(ServicePackage.client_id.in_(client_ids))
    return list(db.scalars(query))


def live_periods(db: Session, client_ids=None, *,
                 paid_by: date | None = None) -> dict[uuid.UUID, list[tuple[date, date]]]:
    """Действующие периоды. Для проверки покрытия на дату исключаем будущие отметки оплаты. Пока тариф ждет первой
    статьи, оплаченные дни не идут: периоды отсчитаны от его условного начала."""
    query = select(ClientPayment.client_id, ClientPayment.period_from, ClientPayment.period_to).where(
        ClientPayment.voided_at.is_(None))
    if paid_by is not None:
        query = query.where(ClientPayment.paid_on <= paid_by)
    if client_ids is not None:
        query = query.where(ClientPayment.client_id.in_(client_ids))
    out: dict[uuid.UUID, list[tuple[date, date]]] = {}
    for cid, start, end in db.execute(query):
        out.setdefault(cid, []).append((start, end))
    for pkg in waiting_packages(db, client_ids):
        if pkg.client_id in out:
            out[pkg.client_id] = counted_from(pkg.started_on, out[pkg.client_id], pkg.start_day)
    return out


def last_payments(db: Session, client_ids) -> dict[uuid.UUID, ClientPayment]:
    """Последняя действующая оплата клиента: по дате оплаты, затем по времени ввода."""
    ranked = select(
        ClientPayment.id,
        func.row_number().over(partition_by=ClientPayment.client_id,
                               order_by=(ClientPayment.paid_on.desc(), ClientPayment.created_at.desc(),
                                         ClientPayment.id.desc())).label("n"),
    ).where(ClientPayment.voided_at.is_(None), ClientPayment.client_id.in_(client_ids)).subquery()
    rows = db.scalars(select(ClientPayment).join(ranked, ranked.c.id == ClientPayment.id).where(ranked.c.n == 1))
    return {p.client_id: p for p in rows}


def last_login_sq():
    return (select(func.max(AppUser.last_login_at)).join(Membership, Membership.user_id == AppUser.id)
            .where(Membership.client_id == Client.id).scalar_subquery())


def site_sq():
    return select(func.min(Site.url)).where(Site.client_id == Client.id).scalar_subquery()


@dataclass
class Link:
    """Связь оплаты с операцией выписки: none (нет), ok, mismatch (сумма или валюта не совпали), deleted (операция
    удалена отменой импорта: оплата снова ждет подтверждения выпиской)."""
    state: str
    transaction: FinTransaction | None


def link_of(payment: ClientPayment, tx: FinTransaction | None) -> Link:
    if payment.fin_transaction_id is None or tx is None:
        return Link("none", None)
    if tx.deleted_at is not None:
        return Link("deleted", tx)
    same = tx.amount_minor == payment.amount_minor and tx.currency == payment.currency
    return Link("ok" if same else "mismatch", tx)


def linked_transaction_ids(db: Session):
    """Операции, к которым привязана действующая оплата."""
    return select(ClientPayment.fin_transaction_id).where(
        ClientPayment.voided_at.is_(None), ClientPayment.fin_transaction_id.is_not(None))


def candidate_transactions(db: Session, client_id: uuid.UUID, limit: int = 50) -> list[FinTransaction]:
    """Приходы с меткой этого клиента без действующей записи оплаты: их можно привязать."""
    return list(db.scalars(
        select(FinTransaction)
        .where(FinTransaction.client_id == client_id, FinTransaction.direction == "in",
               FinTransaction.deleted_at.is_(None), FinTransaction.id.not_in(linked_transaction_ids(db)))
        .order_by(FinTransaction.occurred_on.desc(), FinTransaction.id)
        .limit(limit)))
