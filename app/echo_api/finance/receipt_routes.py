"""«Поступления без клиента» для менеджера (Issue #1671): чей это платеж и какой период оплачен. Раздел «receipts» или
«finance»; отменяет только super_admin.

Прежние «Операции» и «Оплаты» сюда не открываем: в них остатки, расходы, все счета и выгрузка. Здесь только приходы без
клиента на одном счете, который выбрал владелец (тот же, что в «Движении по счету»). Привязка клиента и отметка об
оплате одной транзакцией: либо обе, либо ни одной.
"""
import re
import uuid
from collections import defaultdict
from datetime import date, timedelta
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, StrictBool, StrictStr
from sqlalchemy import String, cast, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from echo_api import access, client_overview, domain_moves
from echo_api.admin_routes import Admin, fresh_until, require_admin, require_section, require_super, require_super_fresh
from echo_api.blog import OWN_DOMAIN
from echo_api.database import get_db
from echo_api.domain_names import ascii_domain, find_mention_at, is_social, lowered, name_forms
from echo_api.finance import categories, commerce
from echo_api.finance import payments as pay
from echo_api.finance.models import ClientPayment, FinAccount, FinCategory, FinTransaction
from echo_api.finance.payment_routes import MAX_PERIOD_DAYS, _date, _similar_receipt, _uuid
from echo_api.finance.view_routes import chosen_account
from echo_api.models import BankFeed, Client, PlatformAuditLog, ServicePackage, Site, now

router = APIRouter(prefix="/api/admin/finance/receipts", dependencies=[Depends(require_admin)])
require_receipts = require_section("finance", "receipts")

MAX_ROWS = 200
RECENT = 20
MAX_LINKED = 1000
CLIENT_INCOME = categories.STARTER[0][0]  # «Оплата от клиента»: статья уже есть, а чей платеж, еще не сказано
UNDO_REASON = "Отменена привязка поступления"
ENTERED_NEAR = timedelta(days=14)  # оплату внесли руками раньше или позже, чем пришли деньги
# адрес сайта, а не «т.ч.НДС», «г.Москва», «Счет.pdf», дата, номер договора или почта: латинская зона или известная
# кириллическая
_ADDRESS = re.compile(r"(?<![\w@.-])(?!г(?:ор)?\.москва)[^\W_][\w-]*(?:\.[\w-]+)*"
                      r"\.(?!(?:pdf|docx?|xlsx?|odt|rtf|txt|csv|xml|html?|php|jpe?g|png|zip|rar)\b)"
                      r"(?:xn--[a-z0-9-]+|[a-z]{2,}|рф|рус|дети|сайт|онлайн|орг|москва)(?![\w@-])")
# почта не сайт, а свой адрес в оплате наших услуг не говорит, чей платеж
_NOISE = re.compile(r"[\w.+-]+@[\w.-]+|(?<![\w.-])(?:[\w-]+\.)*" + re.escape(OWN_DOMAIN) + r"(?![\w-]|\.\w)")


def require_receipts_fresh(admin: Admin = Depends(require_receipts)) -> Admin:
    if fresh_until(admin.session) is None:
        raise HTTPException(403, "reauth_required")
    return admin


class AssignIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_id: StrictStr
    period_from: StrictStr
    period_to: StrictStr
    confirm_other_payment: StrictBool = False  # такую же сумму вносили руками, но это другие деньги
    confirm_other_project: StrictBool = False
    terms: StrictStr | None = None  # с какими условиями тарифа человек выбирал период
    payment_id: StrictStr | None = None  # «это та же оплата»: связать именно с этой записью, новую не заводить


class UndoIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    payment_id: StrictStr  # какую привязку человек видел: приход могли уже отдать другому клиенту


def _open(account: FinAccount):
    """Приход без клиента, о котором владелец еще ничего не решил. Проценты, взнос владельца и переводы между своими
    счетами размечены другой статьей и сюда не попадают."""
    paid = select(FinCategory.id).where(FinCategory.name == CLIENT_INCOME, FinCategory.direction == "in")
    return (FinTransaction.account_id == account.id, FinTransaction.direction == "in",
            FinTransaction.deleted_at.is_(None), FinTransaction.client_id.is_(None),
            or_(FinTransaction.category_id.is_(None), FinTransaction.category_id.in_(paid)))


def _payers(db: Session) -> dict[uuid.UUID, tuple[str, str | None]]:
    """Клиенты, за которых бывает поступление: (название, адрес сайта). Без тестовых, внутренних, удаленных, убранных
    в архив, пустых проектов сотрудников и отмененной смены домена."""
    skip = client_overview.not_client_ids(db) | {
        cid for cid, state in domain_moves.unissued_ids(db).items() if state == "cancelled"}
    rows = db.execute(select(Client.id, Client.name, Site.url).outerjoin(Site, Site.client_id == Client.id).where(
        Client.internal.is_(False), Client.status.is_distinct_from("deleted")))
    return {cid: (name, url) for cid, name, url in rows if cid not in skip}


def _contract(pkg: ServicePackage | None) -> str:
    """Отпечаток условий, от которых зависит период: сменили тариф, его начало или вышла первая статья. До нее
    started_on это сегодняшний день, поэтому берем записанный."""
    return f"{pkg.id}:{pkg.start_day}:{pkg.awaits_first_article}" if pkg else "none"


def _terms(db: Session, ids: list, on: date) -> dict[uuid.UUID, dict]:
    """Первый неоплаченный день, ждет ли тариф первой статьи и цена. Считаем по самому тарифу: у закрытого клиента и у
    нового проекта при смене домена «Клиенты» следующий платеж не называют, а деньги за них приходят. Тарифа нет или он
    оплачен весь: день после последней оплаты."""
    if not ids:
        return {}
    packages = {p.client_id: p for p in db.scalars(select(ServicePackage).where(
        ServicePackage.closed_at.is_(None), ServicePackage.client_id.in_(ids)))}
    periods = pay.live_periods(db, ids, paid_by=on)
    ends = dict(db.execute(select(ClientPayment.client_id, func.max(ClientPayment.period_to)).where(
        ClientPayment.voided_at.is_(None), ClientPayment.client_id.in_(ids))
        .group_by(ClientPayment.client_id)).all())
    out = {}
    for cid in ids:
        pkg, last = packages.get(cid), ends.get(cid)
        fields = commerce.row(pkg, False, None, periods.get(cid, []), on)
        following = last + pay.ONE_DAY if last and last >= on else on
        out[cid] = {"next_from": fields["next_payment_on"] or following.isoformat(),
                    "awaits_first_article": bool(fields.get("awaits_first_article")),
                    "terms": _contract(pkg), "price_minor": pkg.price_minor if pkg else None}
    return out


def _suggest(rows: list[FinTransaction], payers: dict, known: list) -> dict[uuid.UUID, dict]:
    """Подсказка, чей платеж: адрес сайта в назначении, иначе прежние платежи того же плательщика. Только когда клиент
    один. В назначении есть и чужой адрес: платить могли за другой сайт, поэтому не угадываем. Одного ИНН
    мало: у переводов от людей там бывает ИНН банка. Одного имени тоже: однофамильцев много. Страница в соцсети не
    адрес клиента: домен у нее общий."""
    hosts = {}
    for cid, (_, url) in payers.items():
        try:
            host = ascii_domain((urlsplit(url or "").hostname or "").removeprefix("www."))
        except ValueError:
            continue
        if not is_social(host):
            hosts[cid] = (host, name_forms(host))
    by_payer = defaultdict(set)
    for cid, inn, name in known:
        by_payer[inn, name.casefold()].add(cid)
    out = {}
    for tx in rows:
        text = _NOISE.sub(" ", lowered(tx.purpose))
        # сначала дешевая проверка: разбор кириллического имени на каждую пару «клиент, платеж» занимал секунды
        named = {cid for cid, (host, forms) in hosts.items()
                 if any(form in text for form in forms) and find_mention_at(text, host)[0]}
        by = "site"
        ours = tuple(form for cid in named for form in hosts[cid][1])
        if any(site not in ours and not site.endswith(tuple("." + form for form in ours))
               for site in _ADDRESS.findall(text)):
            continue
        if not named and tx.counterparty_inn:
            named, by = by_payer.get((tx.counterparty_inn, tx.counterparty_name.casefold()), set()), "payer"
        if len(named) == 1:
            out[tx.id] = {"client_id": str(next(iter(named))), "by": by}
    return out


@router.get("")
def queue(admin: Admin = Depends(require_receipts), db: Session = Depends(get_db)):
    """Очередь и клиенты для выбора. Цена тарифа только тем, кто видит цены; последние привязки только владельцу."""
    account, on = chosen_account(db), pay.today()
    where = _open(account)
    total = db.scalar(select(func.count()).select_from(FinTransaction).where(*where))
    rows = list(db.scalars(select(FinTransaction).where(*where)
                           .order_by(FinTransaction.occurred_on.desc(), FinTransaction.id).limit(MAX_ROWS)))
    payers = _payers(db) if rows else {}
    ids = list(payers)
    known = db.execute(select(FinTransaction.client_id, FinTransaction.counterparty_inn,
                              FinTransaction.counterparty_name).distinct().where(
        FinTransaction.account_id == account.id, FinTransaction.direction == "in",
        FinTransaction.deleted_at.is_(None), FinTransaction.client_id.in_(ids),
        FinTransaction.counterparty_name != "")).all() if ids else []
    hints = _suggest(rows, payers, [tuple(k) for k in known])
    terms = _terms(db, ids, on)
    prices = access.may(db, admin.user, "finance", "service_packages", "tariffs")
    clients = [{"id": str(cid), "name": name, "site_url": url,
                **{k: v for k, v in terms[cid].items() if prices or k != "price_minor"}}
               for cid, (name, url) in payers.items()]
    clients.sort(key=lambda c: (str(c["name"]).casefold(), str(c["id"])))
    linked = _linked(db, account, RECENT) if admin.user.platform_role == "super_admin" else None
    return {"account": account.name, "today": on.isoformat(), "total": total,
            # пустая очередь при непрочитанной выписке не значит, что поступлений нет
            "read_at": account.bank_read_at.isoformat() if account.bank_read_at else None,
            "read_failed": _read_failed(db, account),
            "items": [{"id": str(t.id), "day": t.occurred_on.isoformat(), "amount_minor": t.amount_minor,
                       "currency": t.currency, "payer": t.counterparty_name, "purpose": t.purpose,
                       "suggestion": hints.get(t.id)} for t in rows],
            "clients": clients,
            **({"recent": linked["items"], "recent_more": linked["more"]} if linked else {})}


def _read_failed(db: Session, account: FinAccount) -> bool:
    """Отказ по одному из счетов (account) сюда не относится, если это не наш: у нашего есть своя пометка."""
    feed = db.get(BankFeed, "bank")
    return bool(account.bank_error or feed and feed.ledger_error not in (None, "account"))


@router.get("/waiting", dependencies=[Depends(require_receipts)])
def waiting(db: Session = Depends(get_db)):
    """Для строки «Ждет решения» в «Клиентах»: сколько приходов ждут и прочиталась ли выписка, без самой очереди."""
    account = chosen_account(db)
    return {"total": db.scalar(select(func.count()).select_from(FinTransaction).where(*_open(account))),
            "read_failed": _read_failed(db, account)}


@router.get("/linked", dependencies=[Depends(require_super)])
def linked(limit: int = Query(RECENT, ge=1, le=MAX_LINKED), db: Session = Depends(get_db)):
    """Привязки, которые можно отменить: первые limit, последние по времени привязки."""
    return _linked(db, chosen_account(db), limit)


def _linked(db: Session, account: FinAccount, limit: int) -> dict:
    """Сначала то, что привязали последним, а не то, что позже пришло: ошибку замечают сразу после привязки. Когда с
    выпиской связали запись, внесенную раньше, знает только журнал."""
    log = (select(PlatformAuditLog.object_id, func.max(PlatformAuditLog.created_at).label("at"))
           .where(PlatformAuditLog.action.in_(("receipt.assign", "payment.link")))
           .group_by(PlatformAuditLog.object_id).subquery())
    rows = db.execute(select(ClientPayment, FinTransaction, Client.name)
                      .join(FinTransaction, FinTransaction.id == ClientPayment.fin_transaction_id)
                      .join(Client, Client.id == ClientPayment.client_id)
                      .outerjoin(log, log.c.object_id == cast(ClientPayment.id, String))
                      .where(ClientPayment.voided_at.is_(None), FinTransaction.account_id == account.id,
                             FinTransaction.deleted_at.is_(None))
                      .order_by(func.coalesce(log.c.at, ClientPayment.created_at).desc(), ClientPayment.id)
                      .limit(limit + 1)).all()
    return {"more": len(rows) > limit, "items": [
        {"id": str(tx.id), "payment_id": str(p.id), "day": tx.occurred_on.isoformat(), "amount_minor": tx.amount_minor,
         "currency": tx.currency, "client_name": name, "period_from": p.period_from.isoformat(),
         "period_to": p.period_to.isoformat()} for p, tx, name in rows[:limit]]}


def take(db: Session, account: FinAccount, tid: uuid.UUID) -> FinTransaction:
    """Приход из очереди под блокировкой. 409: уже привязали, разметили другой статьей, банк отозвал, счет другой."""
    tx = db.scalar(select(FinTransaction).where(FinTransaction.id == tid, *_open(account)).with_for_update()
                   .execution_options(populate_existing=True))
    if tx is None:
        raise HTTPException(409, "receipt_not_open")
    return tx


def link(db: Session, actor, cid: uuid.UUID, tx: FinTransaction, start: date, end: date, *,
         payment: ClientPayment | None = None, other_project: bool = False) -> ClientPayment:
    """Отдать приход клиенту и отметить период оплаченным, без commit. payment: запись, внесенная руками раньше."""
    entered = payment is not None
    similar = payment is None and _similar_receipt(db, cid, tx.occurred_on, tx.amount_minor, tx.currency)
    if similar and not other_project:
        raise HTTPException(409, "similar_project_payment")
    if payment is None:
        payment = ClientPayment(client_id=cid, amount_minor=tx.amount_minor, currency=tx.currency,
                                paid_on=tx.occurred_on, period_from=start, period_to=end, entered_by=actor.id)
        db.add(payment)
    payment.fin_transaction_id = tx.id
    tx.client_id = cid
    if tx.category_id is None:
        income = db.scalar(select(FinCategory).where(
            FinCategory.name == CLIENT_INCOME, FinCategory.direction == "in", FinCategory.is_active)
            .order_by(FinCategory.sort, FinCategory.id).limit(1).execution_options(populate_existing=True))
        if income is not None:
            tx.category_id, tx.status = income.id, "categorized"
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "receipt_not_open") from None
    # только id и флаги: журнал видит и admin без денег
    access.audit(db, actor, "receipt.assign", payment.id, client_id=str(cid), transaction_id=str(tx.id),
                 entered_before=entered, **({"other_project_confirmed": True} if similar else {}))
    return payment


@router.post("/{transaction_id}/assign")
def assign(transaction_id: str, body: AssignIn, admin: Admin = Depends(require_receipts_fresh),
           db: Session = Depends(get_db)):
    """Чей платеж и за какой период. Период пересекся с прежней оплатой: 409 со списком, подтвердить пересечение здесь
    нельзя. Такую же сумму около этого дня уже внесли руками: 409 same_money_entered, пока человек не скажет, та же это
    оплата (повтор с ее payment_id и датами связывает ее с выпиской) или другая (confirm_other_payment). Записи с этим
    payment_id уже нет или она другая: 409 payment_changed, новую вместо нее не заводим. Тариф сменили, пока выбирали
    период: 409 terms_changed, иначе деньги записались бы мимо его первого дня."""
    tid = _uuid(transaction_id, "transaction_not_found")
    cid = _uuid(body.client_id, "client_not_found")
    start, end = _date(body.period_from, "invalid_period"), _date(body.period_to, "invalid_period")
    if end < start or (end - start).days > MAX_PERIOD_DAYS:
        raise HTTPException(400, "invalid_period")
    account = chosen_account(db)
    categories.lock(db)  # статью могут выключить прямо сейчас; порядок как у разметки
    # порядок блокировок как у ввода оплаты: клиент, операция, оплата (Issue #1514)
    client = db.scalar(select(Client).where(Client.id == cid).with_for_update()
                       .execution_options(populate_existing=True))
    if client is None or cid not in _payers(db):
        raise HTTPException(404, "client_not_found")
    tx = take(db, account, tid)
    if body.terms is not None and body.terms != _contract(db.scalar(select(ServicePackage).where(
            ServicePackage.closed_at.is_(None), ServicePackage.client_id == cid)
            .execution_options(populate_existing=True))):
        raise HTTPException(409, "terms_changed")
    live = list(db.scalars(select(ClientPayment).where(
        ClientPayment.client_id == cid, ClientPayment.voided_at.is_(None))
        .order_by(ClientPayment.period_from, ClientPayment.id).with_for_update()))
    # операцию, с которой оплату связали, банк мог отозвать и прислать заново: такая оплата снова ждет выписку
    linked = set(db.scalars(select(FinTransaction.id).where(
        FinTransaction.id.in_([p.fin_transaction_id for p in live if p.fin_transaction_id]),
        FinTransaction.deleted_at.is_(None))))
    same = {p.id for p in live if p.fin_transaction_id not in linked
            and (p.amount_minor, p.currency) == (tx.amount_minor, tx.currency)}
    payment = next((p for p in live if p.id in same and (p.period_from, p.period_to) == (start, end)
                    and body.payment_id in (None, str(p.id))), None)
    if body.payment_id is not None and payment is None:
        raise HTTPException(409, "payment_changed")
    if payment is None:
        error = "period_overlap"
        found = [p for p in live if p.period_from <= end and p.period_to >= start]
        if not found and not body.confirm_other_payment:
            error = "same_money_entered"
            found = [p for p in live if p.id in same and abs(p.paid_on - tx.occurred_on) <= ENTERED_NEAR]
        if found:
            db.rollback()
            return JSONResponse({"error": error, "overlaps": [
                {"period_from": p.period_from.isoformat(), "period_to": p.period_to.isoformat(),
                 "same_money": p.id in same, **({"payment_id": str(p.id)} if p.id in same else {})}
                for p in found]}, status_code=409)
    payment = link(db, admin.user, cid, tx, start, end, payment=payment, other_project=body.confirm_other_project)
    db.commit()
    return {"id": str(tx.id), "client_name": client.name, "period_from": payment.period_from.isoformat(),
            "period_to": payment.period_to.isoformat()}


@router.post("/{transaction_id}/undo")
def undo(transaction_id: str, body: UndoIn, admin: Admin = Depends(require_super_fresh),
         db: Session = Depends(get_db)):
    """Отменить привязку, которую человек видел: отметка об оплате аннулируется, поступление возвращается в
    очередь. Приход уже привязали заново: 409, новую привязку не трогаем."""
    tid = _uuid(transaction_id, "transaction_not_found")
    account = chosen_account(db)
    linked = select(ClientPayment).where(ClientPayment.fin_transaction_id == tid, ClientPayment.voided_at.is_(None))
    seen = db.scalar(linked)
    if seen is None:
        raise HTTPException(409, "receipt_not_linked")
    cid = seen.client_id
    db.execute(select(Client.id).where(Client.id == cid).with_for_update(key_share=True))
    tx = db.scalar(select(FinTransaction).where(FinTransaction.id == tid).with_for_update()
                   .execution_options(populate_existing=True))
    payment = db.scalar(linked.with_for_update().execution_options(populate_existing=True))
    if (tx is None or tx.account_id != account.id or tx.deleted_at is not None or payment is None
            or payment.client_id != cid or str(payment.id) != body.payment_id):
        raise HTTPException(409, "receipt_not_linked")
    payment.voided_at, payment.voided_by, payment.void_reason = now(), admin.user.id, UNDO_REASON
    tx.client_id = None
    db.flush()
    if db.scalar(select(FinTransaction.id).where(FinTransaction.id == tid, *_open(account))) is None:
        tx.category_id, tx.status = None, "new"  # с другой статьей приход в очередь не попал бы и потерялся
    access.audit(db, admin.user, "receipt.undo", payment.id, client_id=str(cid), transaction_id=str(tx.id))
    db.commit()
    return {"id": str(tx.id)}
