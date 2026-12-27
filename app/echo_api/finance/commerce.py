"""Финансовый статус клиента и показатели выручки по договорам (решение 945, п. 4 и 6). Внутри пакета finance:
оплаты читаются только здесь (тест test_only_finance_package_touches_finance_tables), пакет и отметка внутреннего
проекта берутся из публичной схемы.

Финансовый статус:
- free: действующий пробный или бесплатный пакет, внутренний проект;
- no_tariff: открытого пакета нет;
- unissued: новый проект при смене домена еще не выдан или подготовка отменена;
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
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from fractions import Fraction

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from echo_api import domain_moves
from echo_api import service_package as sp
from echo_api.finance import business
from echo_api.finance import payments as pay
from echo_api.finance.models import ClientPayment
from echo_api.finance.org_models import OrganizationLink
from echo_api.models import AuditLog, Client, ServicePackage, ServicePackageEvent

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
    out["awaits_first_article"] = pkg.awaits_first_article
    if pkg.awaits_first_article and until is not None:  # срок не идет: дат конца и следующего платежа еще нет
        out.update(finance_status="paid", paid_until=None, days_paid_left=None)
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


def upgrades(db: Session, packages: dict, on: date) -> dict:
    """Кому заменили тариф на дороже или больше по объему, а оплаченный период внесен еще по прежнему (Issue #1671).
    Оплата сверяется по датам, без суммы, поэтому публикации идут по новому тарифу, а деньгами его никто не подтвердил.
    Сравнивается тариф, который действовал при вводе последней оплаты этого дня (внесли до назначения или в пробный
    период: первый платный после нее). Молчит, когда внесли доплату за этот же день, когда более высокую цену уже внесли
    целиком и когда оплаченный по-старому период кончился. Возвращает прежние условия и день замены."""
    if not packages:
        return {}
    paid = defaultdict(list)
    for p in db.scalars(select(ClientPayment).where(
            ClientPayment.client_id.in_(packages), ClientPayment.voided_at.is_(None), ClientPayment.paid_on <= on)):
        paid[p.client_id].append(p)
    terms = defaultdict(list)
    for old in db.scalars(select(ServicePackage).where(
            ServicePackage.client_id.in_(paid), ServicePackage.kind == "paid")
            .order_by(ServicePackage.created_at, ServicePackage.id)):
        terms[old.client_id].append(old)
    out = {}
    for cid, rows in paid.items():
        pkg = packages[cid]
        if pkg.awaits_first_article:  # оплаченные дни еще не идут: смотрим первый оплаченный период
            rows = [p for p in rows if p.period_to >= pkg.start_day]
            first, last = min(((p.period_from, p.period_to) for p in rows), default=(on, on))
        else:
            first = last = max(on, pkg.started_on)
        rows = [p for p in rows if p.period_from <= last and p.period_to >= first]
        if not rows:
            continue
        entered = max(p.created_at for p in rows)
        old = next(t for t in terms[cid] if t.closed_at is None or t.closed_at > entered)
        priced = None not in (old.price_minor, pkg.price_minor)
        dearer = priced and pkg.price_minor > old.price_minor
        if not (dearer or pkg.articles_per_month > old.articles_per_month):  # в том числе тот же самый тариф
            continue
        # месяцы округляем: 28.02-30.03 после переноса срока и 01.12-01.01 это один месяц, а не два
        month = sum(Fraction(p.amount_minor, max(1, round(((p.period_to - p.period_from).days + 1) * 12 / 365.25)))
                    for p in rows if p.currency == "RUB")
        if dearer and month >= pkg.price_minor:
            continue
        out[cid] = {"title": old.plan_title, "price_minor": old.price_minor,
                    "articles_per_month": old.articles_per_month, "new_articles_per_month": pkg.articles_per_month,
                    "changed_on": pkg.created_at.astimezone(pay.MSK).date().isoformat()}
    return out


def live_contract(pkg, status, internal, site_off_at, on: date) -> bool:
    """Условия включения в сумму договоров одинаковы в общей сводке и по компаниям."""
    return (pkg is not None and pkg.kind == "paid" and not internal and status not in STOPPED
            and site_off_at is None and not pkg.awaits_first_article and pkg.started_on <= on <= sp.last_day(pkg))


def _organization_counts(db: Session, covered_ids: set) -> dict:
    """Проекты без подтверждения не приравниваем к отдельным компаниям. Связь с компанией у проекта одна."""
    linked = list(db.scalars(select(OrganizationLink.organization_id).where(
        OrganizationLink.ended_at.is_(None), OrganizationLink.client_id.in_(covered_ids)))) if covered_ids else []
    return {"paid_organizations": len(set(linked)), "covered_without_organization": len(covered_ids) - len(linked)}


def changed_contracts(db, ids, on):
    """Месяц нельзя оценить по одному открытому пакету, если другой тоже затрагивал этот месяц."""
    if not ids:
        return set()
    start = on.replace(day=1)
    since = datetime.combine(start, time.min, tzinfo=pay.MSK)
    prior = select(ServicePackage).where(ServicePackage.client_id.in_(ids), ServicePackage.closed_at >= since,
                                         ServicePackage.awaits_first_article.is_(False),
                                         ServicePackage.started_on <= on)
    return {pkg.client_id for pkg in db.scalars(prior) if sp.last_day(pkg) >= start}


def pause_history(db, ids, on):
    """Два независимых источника остановок. Дни считаются по Москве, без чтения причин и содержимого журнала."""
    stops = defaultdict(list)
    if ids:
        # Закрытие и приостановка останавливают один и тот же период обслуживания.
        for model, stop, actions in (
                (ServicePackageEvent, "suspend", ("suspend", "close", "resume")),
                (AuditLog, "site.off", ("site.off", "site.on"))):
            query = (select(model.client_id, model.action, model.created_at)
                     .where(model.client_id.in_(ids), model.action.in_(actions))
                     .order_by(model.created_at, model.id))
            for cid, action, at in db.execute(query):
                if sp.local_day(at) <= on:
                    stops[cid, stop].append((at, action))
    return stops


def _pauses(events, stopped, stopped_at, on, first_day):
    """День остановки пропускаем, день возобновления учитываем. None означает неизвестное начало паузы."""
    result = []
    start = None
    for at, action in events:
        day = sp.local_day(at)
        is_stop = action not in ("resume", "site.on")
        if day > on:
            # При сверке прошлого месяца следующая запись о возобновлении
            # подтверждает паузу до конца месяца. Будущие дни не начисляем.
            if not start:
                break
            if is_stop:
                continue  # переход с паузы на закрытие не прерывает остановку
            return [*result, (start, on)]
        if is_stop:
            start = start or day
        elif start:
            if day > start:
                result.append((start, day - pay.ONE_DAY))
            start = None
        elif day > first_day:
            return None  # возобновление без даты остановки в пределах оцениваемого периода
    if stopped:
        first = sp.local_day(stopped_at) or start
        if first is None or (start is not None and first != start):
            return None
        if first <= on:
            result.append((first, on))
    elif start:
        return None  # в истории есть остановка без подтвержденной даты возобновления
    return result


def project_pauses(history, client, first_day, on):
    """Паузы обслуживания и отключения сайта могут пересекаться. Неизвестные даты не заменяем нулями."""
    events = history[client.id, "suspend"]
    closed = client.status == "closed"
    if closed and (not events or events[-1] != (client.status_changed_at, "close")):
        return None
    # При переходе с паузы на закрытие дата статуса перезаписана. Начало паузы берем только из журнала.
    service = _pauses(events, closed or client.status == "suspended",
                      None if closed else client.status_changed_at, on, first_day)
    site = _pauses(history[client.id, "site.off"], client.site_off_at is not None,
                   client.site_off_at, on, first_day)
    return None if service is None or site is None else service + site


def estimate(pkg, periods, on, pauses):
    """Паузы исключаются только из оценки стоимости дней. Статус оплаты по-прежнему зависит только от платежей."""
    if not pauses:
        return business.accrued(pkg, periods, on)
    # Второй результат accrued — стоимость дней вне объединения переданных отрезков с начала пакета.
    # Так пересечение двух пауз и уже оплаченных дней вычитается один раз с прежним округлением.
    _, debt = business.accrued(pkg, [*periods, *pauses], on)
    _, earned = business.accrued(pkg, pauses, on)
    _, previous = business.accrued(pkg, pauses, on.replace(day=1) - pay.ONE_DAY)
    return earned - previous, debt


def build(db: Session, on: date | None = None, client_ids=None) -> tuple[dict, dict]:
    """(сводка, {client_id: финансовые поля}) по всем клиентам или по client_ids (тогда сводка только по ним).
    Без commit."""
    on = on or pay.today()
    who = select(Client.id, Client.status, Client.internal, Client.site_off_at, Client.status_changed_at)
    open_pkg = select(ServicePackage).where(ServicePackage.closed_at.is_(None))
    if client_ids is not None:
        who = who.where(Client.id.in_(client_ids))
        open_pkg = open_pkg.where(ServicePackage.client_id.in_(client_ids))
    clients = db.execute(who).all()
    ids = [c.id for c in clients]
    if len(ids) == 1:
        state = domain_moves.unissued(db, ids[0])
        unissued = {ids[0]: state} if state else {}
    else:
        unissued = domain_moves.unissued_ids(db) if ids else {}
    periods = pay.live_periods(db, ids, paid_by=on)
    # Будущий период можно покрыть авансом, но дата самого поступления должна уже наступить.
    last = dict(db.execute(select(ClientPayment.client_id, func.max(ClientPayment.paid_on))
                           .where(ClientPayment.client_id.in_(ids), ClientPayment.voided_at.is_(None),
                                  ClientPayment.paid_on <= on)
                           .group_by(ClientPayment.client_id)).all()) if ids else {}
    packages = {p.client_id: p for p in db.scalars(open_pkg)}
    per, mrr, paying, priced, missing, expected, internal_n = {}, 0, 0, 0, 0, 0, 0
    covered_ids = set()
    accrued = debt = missing_due = missing_estimate = estimated = 0
    debt_known = pause_missing = 0
    history = pause_history(db, list(packages), on) if client_ids is None else {}
    eligible = [c.id for c in clients if not c.internal and c.status not in CLOSED and c.id not in unissued]
    changed = changed_contracts(db, eligible, on) if client_ids is None else set()
    horizon = on + timedelta(days=EXPECT_DAYS)
    for client in clients:
        cid, status, internal, site_off_at = client.id, client.status, client.internal, client.site_off_at
        pkg = packages.get(cid)
        if cid in unissued:
            # Поступление остается фактом. До выдачи карточки владелец не получает услугу по этому договору.
            fields = row(None, False, None, [], on)
            fields.update(finance_status="unissued", domain_move=unissued[cid])
        else:
            fields = row(pkg, internal, status, periods.get(cid, []), on)
        per[cid] = {**fields, "price_minor": pkg.price_minor if pkg is not None else None,
                    "last_paid_on": last[cid].isoformat() if cid in last else None}
        internal_n += bool(internal)
        if cid in unissued or pkg is None or pkg.kind != "paid" or internal or status in CLOSED:
            continue
        paused = status == "suspended" or site_off_at is not None
        if client_ids is None and pkg.started_on <= on and not pkg.awaits_first_article:
            pauses = project_pauses(history, client, pkg.started_on, on)
            if pkg.price_minor is None:
                missing_estimate += 1
            elif pauses is None:
                pause_missing += 1
            else:
                current, unpaid = estimate(pkg, periods.get(cid, []), on, pauses)
                debt += unpaid
                debt_known += 1
                # Остановка не отменяет начисление за уже отработанные дни. Дни паузы исключены в estimate.
                if cid not in changed and sp.last_day(pkg) >= on.replace(day=1):
                    accrued += current
                    estimated += 1
        if paused or fields["finance_status"] == "ended":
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
    covered = {cid: packages[cid] for cid, fields in per.items() if fields["finance_status"] in ("paid", "expiring")}
    for cid, was in upgrades(db, covered, on).items():
        per[cid]["upgrade"] = was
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
            "estimated_debt_minor": debt if debt_known else None, "pause_missing": pause_missing,
            "estimate_missing": missing_estimate, "history_missing": len(changed), **business.receipts(db, on),
        }
    return summary, per
