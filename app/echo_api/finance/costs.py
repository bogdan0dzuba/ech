"""Прибыльность по учтенным затратам. Только чтение, без запроса к поставщикам.

Первичный факт расхода — запись по документу или подтвержденная попытка замера. Банковская
операция служит для сверки. Подписку распределяем только в явно выбранном сценарии.
"""
from collections import Counter, defaultdict
from datetime import date, datetime, time

from sqlalchemy import func, select
from sqlalchemy.orm import Session, load_only

from echo_api import domain_moves, hidden_projects
from echo_api import service_package as sp
from echo_api.finance import business, commerce, payments
from echo_api.finance.cost_models import MODEL_KINDS, SiteCost
from echo_api.finance.models import ClientPayment, FinAccount, FinCategory, FinTransaction
from echo_api.finance.org_models import Organization, OrganizationLink
from echo_api.models import AiProbeRun, AiProbeSpend, Article, Client, ServicePackage, ServicePackageEvent, now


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


def hidden_operations(db: Session) -> frozenset:
    """Операции банка проектов, скрытых от этого сотрудника (решение 1687). Списание бывает связано с проектом только
    через действующий расход: в самой операции клиента тогда нет."""
    hidden = hidden_projects.of(db)
    if not hidden:
        return frozenset()
    marked = select(FinTransaction.id).where(FinTransaction.client_id.in_(hidden))
    spent = select(SiteCost.fin_transaction_id).where(
        SiteCost.client_id.in_(hidden), SiteCost.voided_at.is_(None), SiteCost.fin_transaction_id.is_not(None))
    return frozenset(db.scalars(marked.union(spent), execution_options=hidden_projects.SEE))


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
        .options(load_only(tx.id, tx.account_id, tx.client_id, tx.amount_minor, tx.occurred_on, tx.currency,
                           tx.deleted_at, tx.is_manual, tx.direction), load_only(FinCategory.direction))
        .where(tx.occurred_on.between(start, end), tx.currency == "RUB", tx.direction == "out",
               tx.deleted_at.is_(None), tx.is_manual.is_(False), FinCategory.direction.is_distinct_from("transfer"))
        .order_by(tx.occurred_on.desc(), tx.id))}
    # операция скрытого проекта занята его расходом: среди свободных она показала бы, что такой расход есть
    entries, linked = [], set(hidden_operations(db))
    # счет скрыли из отчетов: расход остается подтвержден его операцией, но новых к ней не предлагаем
    off = set(db.scalars(select(FinAccount.id).where(FinAccount.hidden_at.is_not(None))))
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
                 for t, _ in bank.values()
                 if t.id not in linked and t.account_id not in off and (t.client_id is None or t.client_id in ids)]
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


def _accrual(client, pkg, periods, start, end, changed, history):
    if changed:
        return None, None, "changed"
    suspended = client.status == "suspended" and (
        client.status_changed_at is None or sp.local_day(client.status_changed_at) <= end)
    closed = client.status == "closed"
    if closed and (client.status_changed_at is None or sp.local_day(client.status_changed_at) <= end):
        return None, None, "paused"
    paused = closed or suspended or (client.site_off_at is not None and sp.local_day(client.site_off_at) <= end)
    if paused and (client.internal or not pkg or pkg.kind != "paid"):
        return None, None, "paused"
    if client.internal:
        return 0, 0, "internal"
    if not pkg or pkg.awaits_first_article or pkg.started_on > end or sp.last_day(pkg) < start:
        return None, None, "no_package"
    if pkg.kind != "paid":
        return 0, 0, "free"
    if pkg.price_minor is None:
        return None, None, "price_missing"
    pauses = commerce.project_pauses(history, client, pkg.started_on, end)
    if pauses is None:
        return None, None, "paused" if paused else "changed"
    paused = paused or any(first <= end <= last for first, last in pauses)
    # Изменение долга внутри месяца считаем на тех же днях работы, что и начисление в обзоре.
    accrued, unpaid = commerce.estimate(pkg, periods, end, pauses)
    _, previous = business.accrued(pkg, [*periods, *pauses], start - payments.ONE_DAY)
    return accrued, accrued - (unpaid - previous), "paused" if paused else "estimated"


def _group_total(members: list[dict], field: str) -> int | None:
    """Каждый показатель проверяем отдельно. Частично известная стоимость не становится итогом."""
    if field in ("direct_minor", "models_minor", "margin_minor", "result_minor") and any(
            row["unknown_probes"] or row["conflict"] for row in members):
        return None
    values = [row[field] for row in members]
    return None if any(v is None for v in values) else sum(values)


def _organizations(db, sites, external_ids, since, until, by_articles):
    """Только одна неизменная связь на всем интервале [since, until). Без ретроактивной группировки.

    Не соединяем платежи и расходы с историей связей: суммируем один раз рассчитанные показатели сайтов.
    """
    links = defaultdict(list)
    if external_ids and since < until:
        link = OrganizationLink
        query = (select(link, Organization.label)
                 .join(Organization, Organization.id == link.organization_id)
                 .where(link.client_id.in_(external_ids), link.started_at < until,
                        link.ended_at.is_(None) | (link.ended_at > since)))
        for item, name in db.execute(query):
            links[str(item.client_id)].append((item, name))
    selected = defaultdict(list)
    external = {str(cid) for cid in external_ids}
    for row in sites:
        cid = row["id"]
        row["organization_id"] = None
        row["organization_state"] = "missing" if cid in external else "internal"
        history = links.get(cid)
        if not history:
            continue
        item, name = history[0]
        if len(history) != 1 or item.started_at > since or (item.ended_at is not None and item.ended_at < until):
            row["organization_state"] = "changed"
            continue
        oid = str(item.organization_id)
        row.update(organization_id=oid, organization_state="linked")
        selected[(oid, name)].append(row)

    groups = []
    fields = ("marked_minor", "direct_minor", "models_minor", "accrued_minor", "covered_minor", "margin_minor")
    for (oid, label), members in selected.items():
        groups.append({
            "id": oid, "label": label, "site_ids": [m["id"] for m in members],
            "articles": sum(m["articles"] for m in members), "conflict": any(m["conflict"] for m in members),
            "unknown_probes": sum(m["unknown_probes"] for m in members),
            **{field: _group_total(members, field) for field in fields},
            # Доли уже распределены с точностью до копейки по всем сайтам. Повторно не распределяем.
            "share_minor": _group_total(members, "share_minor") if by_articles else None,
            "result_minor": _group_total(members, "result_minor") if by_articles else None,
        })
    return sorted(groups, key=lambda group: (group["label"].casefold(), group["id"]))


def profitability(db: Session, start: date, end: date, today: date, by_articles: bool) -> dict:
    """Период с начала месяца по end включительно по Москве. Исторические данные не фиксируются заново."""
    since = datetime.combine(start, time.min, tzinfo=payments.MSK)
    until = datetime.combine(end + payments.ONE_DAY, time.min, tzinfo=payments.MSK)
    grouping_until = min(until, now())
    clients = db.execute(
        select(Client, payments.site_sq())
        .options(load_only(Client.id, Client.name, Client.status, Client.internal, Client.site_off_at,
                           Client.status_changed_at))
        .where(Client.status.is_distinct_from("deleted")).order_by(Client.name, Client.id)).all()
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
    changed = commerce.changed_contracts(db, ids, end)
    history = commerce.pause_history(db, ids, today)
    unissued = domain_moves.unissued_ids(db)
    # Даты закрытия и возврата учтены в истории пауз. Вид проекта может меняться независимо от этого.
    events = db.execute(select(ServicePackageEvent.client_id, ServicePackageEvent.action,
                               ServicePackageEvent.created_at)
                        .where(ServicePackageEvent.created_at < until,
                               ServicePackageEvent.action.in_(("internal_on", "internal_off")))
                        .order_by(ServicePackageEvent.created_at.desc(), ServicePackageEvent.id))
    internal_now = {c.id for c, _ in clients if c.internal}
    seen = set()
    for cid, action, moment in events:
        if cid not in seen and (moment >= since or (action == "internal_on") != (cid in internal_now)):
            changed.add(cid)
        seen.add(cid)
    periods = payments.live_periods(db, ids, paid_by=end)
    marked = dict(db.execute(select(ClientPayment.client_id, func.sum(ClientPayment.amount_minor)).where(
        ClientPayment.paid_on.between(start, end), ClientPayment.currency == "RUB",
        ClientPayment.voided_at.is_(None)).group_by(ClientPayment.client_id)).all())
    sites = []
    for c, site in clients:
        key = str(c.id)
        if c.id in unissued:
            revenue, covered, reason = None, None, "unissued"
        else:
            revenue, covered, reason = _accrual(c, packages.get(c.id), periods.get(c.id, []),
                                                 start, end, c.id in changed, history)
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
    groups = _organizations(db, sites, ids - internal_now, since, grouping_until, by_articles)
    return {
        "organizations": groups, "grouping_until": grouping_until.isoformat(),
        "month": start.strftime("%Y-%m"), "through": end.isoformat(), "today": today.isoformat(),
        "by_articles": by_articles, "sites": sites, "entries": rows, "transactions": available,
        "subscription_minor": pool, "allocated_minor": sum(shares.values()) if shares else None,
        "direct_minor": sum(direct.values()) if direct else None,
    }
