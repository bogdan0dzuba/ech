"""Одна форма нового клиента (Issue #1671): сайт, кто ведет, кто привел, контакт, вход клиента, тариф и предоплата.

Форму открывают из «Клиентов», из заявки в «Продажах» и из «Поступлений». Все записывается одной транзакцией: либо
клиент заведен целиком, либо не изменилось ничего, и форму можно отправить снова. Письмо уходит после записи.

Право на форму дает раздел «Клиенты», на ее части те же разделы, что и на отдельных экранах: тариф
`service_packages`, поступление `receipts`, заявка `leads`. Файл лежит в finance: таблицы денег знает только этот пакет.
"""
from datetime import timedelta
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from echo_api import (
    access,
    client_contacts,
    client_invite_mail,
    client_seat,
    domain_moves,
    projects,
    sales,
    site_plan_service,
)
from echo_api import client_invites as ci
from echo_api import service_package as sp
from echo_api.admin_routes import Admin, fresh_until, require_admin, require_section
from echo_api.api_routes import bad_url, normalize_site_url
from echo_api.audit_leads import LeadError
from echo_api.client_invite_routes import send
from echo_api.config import Settings, get_settings
from echo_api.database import get_db
from echo_api.domain_names import display_domain
from echo_api.finance import categories
from echo_api.finance import receipt_routes as receipts
from echo_api.finance.models import FinTransaction
from echo_api.finance.view_routes import chosen_account
from echo_api.models import AppUser, Client, Site
from echo_api.route_tools import reply
from echo_api.work_access import enforcing, paid_access

router = APIRouter(prefix="/api/admin/client-add", dependencies=[Depends(require_admin)])
require_clients = require_section("clients")
PLANS = ("finance", "service_packages")
RECEIPTS = ("finance", "receipts")
MAX_MONTHS = 36
MAX_TRIAL = 366


class PlanPart(BaseModel):
    model_config = ConfigDict(extra="forbid")
    plan_id: UUID
    kind: Literal["paid", "trial", "free"] = "paid"
    price_minor: StrictInt | None = None  # своя цена за месяц; не передана: из тарифа
    trial_days: StrictInt | None = Field(default=None, ge=1, le=MAX_TRIAL)
    seen: sp.SeenTerms | None = None  # условия с экрана; другие в справочнике: 409 plan_changed


class ReceiptPart(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    months: StrictInt = Field(ge=1, le=MAX_MONTHS)
    confirm_other_project: StrictBool = False


class SalePart(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    expected_lead_at: StrictStr = Field(min_length=1, max_length=64)
    revision: StrictStr | None = Field(max_length=22)


class ClientIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    site: StrictStr = Field(max_length=300)
    company: StrictStr | None = Field(default=None, max_length=400)  # пусто: название по адресу сайта
    lead_id: UUID
    referred_by: UUID | None = None
    contact_name: StrictStr | None = Field(default=None, max_length=400)
    contact_email: StrictStr | None = Field(default=None, max_length=320)
    contact_phone: StrictStr | None = Field(default=None, max_length=64)
    invite: StrictBool = False
    plan: PlanPart | None = None
    receipt: ReceiptPart | None = None
    sale: SalePart | None = None


def _receipts(db: Session) -> list[dict]:
    """Приходы без клиента. Счет не выбран: выбирать не из чего, об этом говорит экран «Поступления»."""
    try:
        account = chosen_account(db)
    except HTTPException:
        return []
    rows = db.scalars(select(FinTransaction).where(*receipts._open(account))
                      .order_by(FinTransaction.occurred_on.desc(), FinTransaction.id).limit(receipts.MAX_ROWS))
    return [{"id": str(t.id), "day": t.occurred_on.isoformat(), "amount_minor": t.amount_minor,
             "currency": t.currency, "payer": t.counterparty_name, "purpose": t.purpose} for t in rows]


def _sale(db: Session, admin: Admin, raw: str) -> dict:
    if not access.may(db, admin.user, "leads"):
        return {"error": "section_closed"}
    try:
        return sales.brief(db, UUID(raw))
    except LeadError as e:
        return {"error": e.code}
    except ValueError:
        return {"error": "not_found"}


@router.get("")
def client_form(sale: str | None = Query(default=None, max_length=64), admin: Admin = Depends(require_clients),
                db: Session = Depends(get_db), settings: Settings = Depends(get_settings)):
    """Из чего выбирать. Поля нет: раздел сотруднику закрыт. sale: форму открыли из заявки, переносим ее сайт и
    ответственного; контакта в ответе нет."""
    plans = access.may(db, admin.user, *PLANS)
    out = {"me": str(admin.user.id), "signup_closed": ci.closed_for(db, admin.user, settings),
           "staff": [{"id": str(u.id), "name": access.staff_name(u)}
                     for u in db.scalars(access.client_staff().order_by(AppUser.created_at, AppUser.id))]}
    if plans:
        out["plans"] = [p for p in sp.plans(db) if p["active"]]
        if access.may(db, admin.user, *RECEIPTS):  # предоплату считают по тарифу, без права на него ее не отметить
            out["receipts"] = _receipts(db)
    if sale is not None:
        out["sale"] = _sale(db, admin, sale)
    return reply(out)


def _existing(db: Session, url: str, *, lock: bool = True) -> UUID | None:
    """Этот сайт уже есть у кого-то из клиентов. Скрытого проекта сотрудник здесь не найдет и о нем не узнает."""
    host = projects._host(url)
    if lock:
        db.execute(select(func.pg_advisory_xact_lock(1671, func.hashtext(host))))  # два сотрудника сразу
    gone = {cid for cid, state in domain_moves.unissued_ids(db).items() if state == "cancelled"}
    rows = db.execute(select(Site.client_id, Site.url).join(Client, Client.id == Site.client_id)
                      .where(Client.status.is_distinct_from("deleted")).order_by(Client.created_at, Client.id))
    return next((cid for cid, other in rows if cid not in gone and projects._host(other) == host), None)


@router.get("/exists", dependencies=[Depends(require_clients)])
def client_exists(site: str = Query(max_length=300), db: Session = Depends(get_db)):
    """Подсказка до отправки формы: чья карточка уже с этим сайтом. Адрес с ошибкой назовет сама отправка."""
    try:
        found = _existing(db, normalize_site_url(site), lock=False)
    except ValueError:
        found = None
    return reply({"client_id": str(found) if found else None})


def _guests(db: Session, body: ClientIn) -> set[UUID]:
    """Аккаунты того, кого приглашаем. Адрес с ошибкой здесь не отказ: его назовет само приглашение. Сотрудника не
    берем: приглашение ему откажет, а FOR UPDATE на нем столкнулся бы с его работой по заявке или платежу."""
    try:
        _, identity = ci.clean_email(body.contact_email) if body.invite else (None, None)
    except ci.InviteError:
        identity = None
    return {u.id for u in access.users_by_identity(db, identity) if u.platform_role == "client"} if identity else set()


def _lock_people(db: Session, admin: Admin, body: ClientIn) -> set[UUID]:
    """Люди формы по порядку номеров и раньше прочих строк (порядок блокировок, Issue #1514). Приглашенного сразу
    FOR UPDATE, как потом client_seat: иначе он, забирая свой отчет, ждал бы заявку, а форма ждала бы его."""
    ids = {admin.user.id, body.lead_id} | ({body.referred_by} if body.referred_by else set())
    guests = _guests(db, body)
    for uid in sorted(ids | guests):
        db.scalar(select(AppUser).where(AppUser.id == uid).with_for_update(key_share=uid not in guests)
                  .execution_options(populate_existing=True))
    return ids


def _people(db: Session, admin: Admin, body: ClientIn) -> AppUser:
    """Ведущий и тот, кто привел, под блокировкой: роль и раздел могут снять прямо сейчас."""
    ids = _lock_people(db, admin, body)
    staff = {u.id: u for u in db.scalars(access.client_staff().where(AppUser.id.in_(ids)))}
    if body.lead_id not in staff:
        raise HTTPException(409, "staff_unavailable")
    if body.referred_by and body.referred_by not in staff:
        raise HTTPException(409, "referrer_unavailable")
    return staff[body.lead_id]


def _add(db: Session, admin: Admin, body: ClientIn, name: str, url: str, settings: Settings):
    """Все записи формы одной транзакцией. Вернуть (клиент, приглашение)."""
    lead = _people(db, admin, body)
    client = projects.add(db, lead, name, url, by=admin.user)
    client.referred_by = body.referred_by
    client_contacts.set_contacts(db, client, name=body.contact_name, email=body.contact_email,
                                 phone=body.contact_phone, by=admin.user.id)
    today = sp.today()
    if body.plan:
        plan = body.plan
        ends = today + timedelta(days=(plan.trial_days or 0) - 1) if plan.kind == "trial" else None
        price = plan.price_minor if "price_minor" in plan.model_fields_set else sp._FROM_PLAN
        pkg, _ = sp.assign(db, client.id, admin.user, plan.plan_id, today, kind=plan.kind, price_minor=price,
                           ends_on=ends, seen=plan.seen)
        access.audit(db, admin.user, "package.assign", object_id=client.id, package=str(pkg.id),
                     plan=str(pkg.plan_id), started_on=pkg.started_on.isoformat(), carried=0, kind=pkg.kind)
    if body.receipt:
        account = chosen_account(db)
        categories.lock(db)
        tx = receipts.take(db, account, body.receipt.id)
        receipts.link(db, admin.user, client.id, tx, today, sp.add_months(today, body.receipt.months)
                      - timedelta(days=1), other_project=body.receipt.confirm_other_project)
    if body.sale:
        sales.won(db, admin.user, body.sale.id, body.sale.expected_lead_at, body.sale.revision, client.id)
    access.audit(db, admin.user, "client.add", client.id, lead_id=str(lead.id),
                 referred_by=str(body.referred_by) if body.referred_by else None, plan=body.plan is not None,
                 receipt=body.receipt is not None, sale=body.sale is not None, invite=body.invite)
    grant = None
    if body.invite:
        db.flush()
        grant = client_seat.invite(db, admin.user, client.id, body.contact_email,
                                   closed=ci.closed_for(db, admin.user, settings))
    return client, grant


@router.post("")
def client_add(body: ClientIn, admin: Admin = Depends(require_clients), db: Session = Depends(get_db),
               settings: Settings = Depends(get_settings), sender=Depends(client_invite_mail.get_mailer),
               tools=Depends(site_plan_service.get_tools), runner=Depends(site_plan_service.get_runner)):
    """Завести клиента. Отказ ничего не записывает. Такой сайт уже есть у клиента: 409 client_exists с номером
    карточки. login: invited (письмо, его судьба в mail_status), opened (у адреса уже есть аккаунт) или null."""
    for part, sections in ((body.plan, PLANS), (body.receipt, RECEIPTS), (body.sale, ("leads",))):
        if part and not access.may(db, admin.user, *sections):
            raise HTTPException(403, "section_closed")
    if (body.plan or body.receipt) and fresh_until(admin.session) is None:
        raise HTTPException(403, "reauth_required")
    if body.receipt and (body.plan is None or body.plan.kind != "paid"):
        raise HTTPException(422, "receipt_needs_paid_plan")
    if body.plan and (body.plan.kind == "trial") != (body.plan.trial_days is not None):
        raise HTTPException(422, "trial_needs_days")
    if body.invite and not (body.contact_email or "").strip():
        raise HTTPException(422, "invalid_email")
    strict = enforcing()
    if strict:
        _lock_people(db, admin, body)  # до строк оплат, как в «Добавить сайт»
    if strict and not body.receipt and not any(role == "owner" and paid_access(db, c.id)
                                               for c, role in projects.memberships(db, admin.user)):
        raise HTTPException(403, "paid_project_required")  # как у «Добавить сайт»
    try:
        url = normalize_site_url(body.site)
    except ValueError as e:
        raise bad_url(e) from None
    try:
        name = projects.clean_name((body.company or "").strip() or display_domain(projects._host(url)))
        if (found := _existing(db, url)) is not None:
            db.rollback()
            return reply({"error": "client_exists", "client_id": str(found)}, 409)
        client, grant = _add(db, admin, body, name, url, settings)
        cid = client.id
        mail = None
        if grant is not None:
            mail = send(db, grant, settings, sender)["mail_status"]
        else:
            db.commit()
    except (projects.ProjectError, client_contacts.ContactError) as e:
        db.rollback()
        return reply({"error": e.code}, 409 if e.code in ("project_limit", "project_exists") else 422)
    except (sp.PackageError, ci.InviteError, LeadError) as e:
        db.rollback()
        return reply({"error": e.code}, e.status)
    except IntegrityError:  # совпал случайный адрес папки или запись изменили одновременно
        db.rollback()
        return reply({"error": "try_again"}, 409)
    if not strict:
        site_plan_service.after_save(db, cid, tools, runner, settings)
    return reply({"id": str(cid), "name": name, "mail_status": mail,
                  "login": "invited" if grant is not None else "opened" if body.invite else None}, 201)
