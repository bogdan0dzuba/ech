"""Финансовый статус клиента и показатели выручки по договорам (решение 945, п. 4 и 6). Внутри пакета finance:
оплаты читаются только здесь (тест test_only_finance_package_touches_finance_tables), пакет и отметка внутреннего
проекта берутся из публичной схемы.

Финансовый статус:
- free: действующий пробный или бесплатный пакет, внутренний проект;
- no_tariff: открытого пакета нет;
- ended: обслуживание завершено (статус closed или deleted) или срок пакета прошел, а долга нет (платный оплачен до
  последнего дня; у пробного, бесплатного и внутреннего долга не бывает); следующего платежа нет;
- «оплачено до» считается только по оплатам внутри дат пакета: непрерывно с его первого дня (оплаты прошлого
  договора не считаются, предоплата будущего пакета считается);
- paid, expiring (14 дней и меньше до конца): оплачено до сегодня или позже;
- overdue: оплаченный с начала пакета отрезок кончился раньше сегодняшнего дня, а пакет продолжается (или кончился,
  но оплачен не до последнего дня);
- awaiting_payment: тариф назначен, первый день пакета не оплачен. Назначение тарифа оплату не подтверждает.
Следующий платеж: день после оплаченного отрезка, а без оплат день начала пакета, если он не позже последнего дня.
Показатели: ежемесячная выручка по договорам (сумма цены действующих сегодня платных пакетов внешних клиентов, не
приостановленных и не завершенных), средний платеж (она же на число таких клиентов с заданной ценой), ожидаемые
поступления за 30 дней (цена месяца один раз на клиента, у которого следующий платеж не позже чем через 30 дней или
уже прошел; так строка и сводка не расходятся). Пакет без цены в суммы не входит и считается отдельно. Это обещанные
деньги, не поступившие: поступившие считает ДДС по выпискам (решение 77).
"""
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import service_package as sp
from echo_api.finance import business
from echo_api.finance import payments as pay
from echo_api.finance.org_models import OrganizationLink
from echo_api.models import Client, ServicePackage

EXPECT_DAYS = 30
STOPPED = ("suspended", "closed", "deleted")
CLOSED = ("closed", "deleted")


def covered_until(pkg: ServicePackage, periods) -> date | None:
    """Последний день непрерывной оплаты с даты начала пакета, без обрезки его сроком (сверх срока тоже). Оплаты
    прошлого договора (до started_on) не считаются (приемка PR 955, С7); предоплата первого дня будущего пакета
    считается. Нет оплаты первого дня: None."""
    cur = pkg.started_on
    for start, end in pay.merged(periods):
        if end < cur:
            continue
        if start > cur:
            break
        cur = end + timedelta(days=1)
    return None if cur == pkg.started_on else cur - timedelta(days=1)


def row(pkg: ServicePackage | None, internal: bool, status: str | None, periods, on: date) -> dict:
    """Финансовые поля одной строки: статус, оплачено до (covered_until, не дальше последнего дня пакета), дней
    осталось, следующий платеж."""
    covered = covered_until(pkg, periods) if pkg is not None else None
    last = sp.last_day(pkg) if pkg is not None else None
    until = min(covered, last) if covered is not None else None
    # оплачено сверх срока пакета (оплата на 3 месяца при пакете на 1): строка «Договор» говорит об этом, а не молчит
    beyond = covered if covered is not None and covered > last else None
    out = {"finance_status": None, "paid_until": until.isoformat() if until else None,
           "days_paid_left": (until - on).days if until and until >= on else None, "next_payment_on": None,
           "paid_beyond_term_until": beyond.isoformat() if beyond else None}
    gift = internal or (pkg is not None and pkg.kind in ("trial", "free"))
    # одно правило завершения для всех видов пакета: обслуживание закрыто, или срок прошел и долга нет (у пробного,
    # бесплатного и внутреннего долга не бывает); ни просрочки, ни следующего платежа
    settled = gift or (until is not None and last is not None and until >= last)
    if status in CLOSED or (last is not None and on > last and settled):
        out["finance_status"] = "ended"
        return out
    if gift:
        out["finance_status"] = "free"
        return out
    if pkg is None:
        out["finance_status"] = "no_tariff"
        return out
    nxt = (until + timedelta(days=1)) if until else pkg.started_on  # не раньше начала пакета
    out["next_payment_on"] = nxt.isoformat() if nxt <= last else None
    if until is not None and until >= on:
        out["finance_status"] = "expiring" if (until - on).days <= pay.EXPIRING_DAYS else "paid"
    elif until is not None:
        out["finance_status"] = "overdue"
    else:
        out["finance_status"] = "awaiting_payment"  # оплат этого договора нет: назначение тарифа не оплата
    return out


def live_contract(pkg, status, internal, site_off_at, on: date) -> bool:
    """Условия включения в сумму договоров одинаковы в общей сводке и по компаниям."""
    return (pkg is not None and pkg.kind == "paid" and not internal and status not in STOPPED
            and site_off_at is None and pkg.started_on <= on <= sp.last_day(pkg))


def _organization_counts(db: Session, covered_ids: set) -> dict:
    """Проекты без подтверждения не приравниваем к отдельным компаниям. Связь с компанией у проекта одна."""
    linked = list(db.scalars(select(OrganizationLink.organization_id).where(
        OrganizationLink.ended_at.is_(None), OrganizationLink.client_id.in_(covered_ids)))) if covered_ids else []
    return {"paid_organizations": len(set(linked)), "covered_without_organization": len(covered_ids) - len(linked)}


def build(db: Session, on: date | None = None, client_ids=None) -> tuple[dict, dict]:
    """(сводка, {client_id: финансовые поля}) по всем клиентам или по client_ids (тогда сводка только по ним).
    Без commit."""
    on = on or pay.today()
    who = select(Client.id, Client.status, Client.internal, Client.site_off_at)
    open_pkg = select(ServicePackage).where(ServicePackage.closed_at.is_(None))
    if client_ids is not None:
        who = who.where(Client.id.in_(client_ids))
        open_pkg = open_pkg.where(ServicePackage.client_id.in_(client_ids))
    clients = db.execute(who).all()
    ids = [cid for cid, _, _, _ in clients]
    periods = pay.live_periods(db, ids, paid_by=on)
    # Сохраняем показ предоплаты будущего пакета в карточке (решение 945).
    # Она не входит в число оплаченных сегодня сайтов.
    last = pay.last_payments(db, ids) if ids else {}
    packages = {p.client_id: p for p in db.scalars(open_pkg)}
    future = [cid for cid, pkg in packages.items() if pkg.started_on > on]
    if future:
        periods.update(pay.live_periods(db, future))
    per, mrr, paying, priced, missing, expected, internal_n = {}, 0, 0, 0, 0, 0, 0
    covered_ids = set()
    accrued = debt = missing_due = missing_estimate = estimated = 0
    horizon = on + timedelta(days=EXPECT_DAYS)
    for cid, status, internal, site_off_at in clients:
        pkg = packages.get(cid)
        fields = row(pkg, internal, status, periods.get(cid, []), on)
        lp = last.get(cid)
        per[cid] = {**fields, "price_minor": pkg.price_minor if pkg is not None else None,
                    "last_paid_on": lp.paid_on.isoformat() if lp is not None else None}
        internal_n += bool(internal)
        external_paid = pkg is not None and pkg.kind == "paid" and not internal and status not in STOPPED
        if not external_paid or site_off_at is not None:
            continue
        if client_ids is None and pkg.started_on <= on:
            if pkg.price_minor is None:
                missing_estimate += 1
            else:
                current, unpaid = business.accrued(pkg, periods.get(cid, []), on)
                accrued += current
                debt += unpaid
                estimated += 1
        if fields["finance_status"] == "ended":
            continue
        nxt = fields["next_payment_on"]
        if nxt is not None and date.fromisoformat(nxt) <= horizon:
            if pkg.price_minor is None:
                missing_due += 1
            else:
                expected += pkg.price_minor  # и договор, который еще не начался: платеж к его началу
        if not live_contract(pkg, status, internal, site_off_at, on):
            continue
        paying += 1
        if fields["finance_status"] in ("paid", "expiring"):
            covered_ids.add(cid)
        if pkg.price_minor is None:
            missing += 1
            continue
        priced += 1
        mrr += pkg.price_minor
    summary = {"paying": paying, "mrr_minor": mrr, "avg_minor": (mrr // priced) if priced else None,
               "expected_30d_minor": expected, "price_missing": missing, "internal": internal_n,
               "today": on.isoformat()}
    # Общие суммы и выписки только для полного списка. В карточку одного клиента они не попадают.
    if client_ids is None:
        summary["business"] = {
            "covered_today": len(covered_ids), "expected_missing": missing_due,
            **_organization_counts(db, covered_ids),
            "annual_minor": mrr * 12 if priced else None,
            "estimated_month_minor": accrued if estimated else None,
            "estimated_debt_minor": debt if estimated else None,
            "estimate_missing": missing_estimate, **business.receipts(db, on),
        }
    return summary, per
