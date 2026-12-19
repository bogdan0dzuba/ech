"""Прибыльность по учтенным затратам. Только чтение, без запроса к поставщикам.

Первичный факт расхода — запись по документу или подтвержденная попытка замера. Банковская
операция служит для сверки. Подписку распределяем только в явно выбранном сценарии.
"""
from collections import Counter
from datetime import date, datetime, time

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from echo_api import service_package as sp
from echo_api.finance import business, payments
from echo_api.finance.cost_models import MODEL_KINDS, SiteCost
from echo_api.finance.models import ClientPayment, FinCategory, FinTransaction
from echo_api.models import AiProbeRun, AiProbeSpend, Article, Client, ServicePackage, ServicePackageEvent


def split_articles(amount: int, counts: dict) -> dict:
    """Наибольшие остатки. Равные остатки разрешаем по постоянному идентификатору проекта."""
    total = sum(counts.values())
    if not total:
        return {}
    shares = {cid: amount * n // total for cid, n in counts.items()}
    ranked = sorted(counts, key=lambda cid: (-(amount * counts[cid] % total), str(cid)))
    for cid in ranked[:amount - sum(shares.values())]:
        shares[cid] += 1
    return shares


def matches(cost: SiteCost, tx: FinTransaction, category: FinCategory | None) -> bool:
    """Сверка повторяется при чтении, так как импорт могут отменить или сменить разметку."""
    return (tx is not None and tx.deleted_at is None and not tx.is_manual and tx.direction == "out"
            and tx.currency == "RUB" and tx.amount_minor == cost.amount_minor and tx.occurred_on == cost.occurred_on
            and (tx.client_id is None or tx.client_id == cost.client_id)
            and (category is None or category.direction != "transfer"))


def _journal(db, start, end, ids):
    tx = FinTransaction
    bank = {t.id: (t, cat) for t, cat in db.execute(
        select(tx, FinCategory).outerjoin(FinCategory, FinCategory.id == tx.category_id)
        .where(tx.occurred_on.between(start, end), tx.currency == "RUB", tx.direction == "out",
               tx.deleted_at.is_(None), tx.is_manual.is_(False), FinCategory.direction.is_distinct_from("transfer"))
        .order_by(tx.occurred_on.desc(), tx.id))}
    entries, linked = [], set()
    for c in db.scalars(select(SiteCost).where(SiteCost.occurred_on.between(start, end))
                        .order_by(SiteCost.occurred_on.desc(), SiteCost.id)):
        if c.client_id is not None and c.client_id not in ids:
            continue
        state = "document"
        if c.voided_at:
            state = "void"
        elif c.fin_transaction_id:
            linked.add(c.fin_transaction_id)
            pair = bank.get(c.fin_transaction_id)
            state = "matched" if pair and matches(c, *pair) else "conflict"
        entries.append({
            "id": str(c.id), "client_id": str(c.client_id) if c.client_id else None,
            "occurred_on": c.occurred_on.isoformat(), "kind": c.kind, "amount_minor": c.amount_minor,
            "state": state, "model_name": c.model_name, "tokens_in": c.tokens_in, "tokens_out": c.tokens_out,
        })
    available = [{"id": str(t.id), "client_id": str(t.client_id) if t.client_id else None,
                  "occurred_on": t.occurred_on.isoformat(), "amount_minor": t.amount_minor}
                 for t, _ in bank.values() if t.id not in linked and (t.client_id is None or t.client_id in ids)]
    return entries, available


def _probes(db, start, end, ids):
    """Только попытки настоящих замеров. Ответы и итоги запусков повторно не прибавляем."""
    s = AiProbeSpend
    query = (select(s.client_id, s.day, s.outcome, s.estimated, s.actual_kop, s.system, AiProbeRun.model)
             .join(AiProbeRun, AiProbeRun.id == s.run_id)
             .where(AiProbeRun.mode == "live", s.day.between(start, end), s.outcome != "not_sent")
             .order_by(s.day.desc(), s.run_id, s.question_key, s.attempt))
    entries, unknown = [], Counter()
    for cid, day, outcome, estimated, amount, system, model in db.execute(query):
        if cid not in ids:
            continue
        if outcome != "answered" or estimated or amount is None:
            unknown[str(cid)] += 1
            continue
        entries.append({"id": None, "client_id": str(cid), "occurred_on": day.isoformat(), "kind": "probe",
                        "amount_minor": amount, "state": "probe", "model_name": model or system,
                        "tokens_in": None, "tokens_out": None})
    return entries, unknown


def _accrual(client, pkg, periods, start, end, changed):
    if changed:
        return None, None, "changed"
    if client.status in ("suspended", "closed") or client.site_off_at is not None:
        return None, None, "paused"
    if client.internal:
        return 0, 0, "internal"
    if not pkg or pkg.started_on > end or sp.last_day(pkg) < start:
        return None, None, "no_package"
    if pkg.kind != "paid":
        return 0, 0, "free"
    if pkg.price_minor is None:
        return None, None, "price_missing"
    # business.accrued возвращает начисление месяца и непокрытую сумму с начала договора.
    accrued, unpaid = business.accrued(pkg, periods, end)
    _, previous = business.accrued(pkg, periods, start - payments.ONE_DAY)
    return accrued, accrued - (unpaid - previous), "estimated"


def profitability(db: Session, start: date, end: date, today: date, by_articles: bool) -> dict:
    """Период с начала месяца по end включительно по Москве. Исторические данные не фиксируются заново."""
    since = datetime.combine(start, time.min, tzinfo=payments.MSK)
    until = datetime.combine(end + payments.ONE_DAY, time.min, tzinfo=payments.MSK)
    clients = db.execute(select(Client, payments.site_sq()).where(Client.status.is_distinct_from("deleted"))
                         .order_by(Client.name, Client.id)).all()
    ids = {c.id for c, _ in clients}
    rows, available = _journal(db, start, end, ids)
    probes, unknown = _probes(db, start, end, ids)
    rows.extend(probes)
    rows.sort(key=lambda r: r["occurred_on"], reverse=True)
    direct, models, conflicts = Counter(), Counter(), set()
    pool = None
    for row in rows:
        key = row["client_id"]
        if row["state"] == "void":
            continue
        if row["state"] == "conflict":
            conflicts.add(key)
            continue
        if key is None:
            pool = (pool or 0) + row["amount_minor"]
        else:
            direct[key] += row["amount_minor"]
            if row["kind"] in (*MODEL_KINDS, "probe"):
                models[key] += row["amount_minor"]
    counts = dict(db.execute(select(Article.client_id, func.count()).where(
        Article.created_at >= since, Article.created_at < until, Article.withdrawn_at.is_(None),
        Article.status != "rejected", Article.client_id.in_(ids)).group_by(Article.client_id)).all())
    shares = split_articles(pool, counts) if by_articles and pool is not None and None not in conflicts else {}
    packages = {p.client_id: p for p in db.scalars(select(ServicePackage).where(ServicePackage.closed_at.is_(None)))}
    changed = set(db.scalars(select(ServicePackage.client_id).where(
        ServicePackage.closed_at >= since, ServicePackage.started_on <= end)))
    changed.update(db.scalars(select(ServicePackageEvent.client_id).where(
        ServicePackageEvent.created_at >= since, ServicePackageEvent.created_at < until,
        ServicePackageEvent.action.in_(("suspend", "resume", "close", "internal_on", "internal_off")))))
    periods = payments.live_periods(db, ids, paid_by=end)
    marked = dict(db.execute(select(ClientPayment.client_id, func.sum(ClientPayment.amount_minor)).where(
        ClientPayment.paid_on.between(start, end), ClientPayment.currency == "RUB",
        ClientPayment.voided_at.is_(None)).group_by(ClientPayment.client_id)).all())
    sites = []
    for c, site in clients:
        key = str(c.id)
        revenue, covered, reason = _accrual(c, packages.get(c.id), periods.get(c.id, []), start, end, c.id in changed)
        cost = direct.get(key)
        margin = result = None
        if revenue is not None and cost is not None and key not in conflicts and not unknown[key]:
            margin = revenue - cost
            if by_articles and shares:
                result = margin - shares.get(c.id, 0)
        sites.append({
            "id": key, "name": c.name, "site_url": site, "articles": counts.get(c.id, 0),
            "accrued_minor": revenue, "covered_minor": covered, "accrual_state": reason,
            "marked_minor": int(marked[c.id]) if c.id in marked else None,
            "direct_minor": cost, "models_minor": models.get(key), "unknown_probes": unknown[key],
            "conflict": key in conflicts, "margin_minor": margin,
            "share_minor": shares.get(c.id, 0) if shares else None, "result_minor": result,
        })
    return {
        "month": start.strftime("%Y-%m"), "through": end.isoformat(), "today": today.isoformat(),
        "by_articles": by_articles, "sites": sites, "entries": rows, "transactions": available,
        "subscription_minor": pool, "allocated_minor": sum(shares.values()) if shares else None,
        "direct_minor": sum(direct.values()) if direct else None,
    }
