"""Приглашения клиентов в разделе «Клиенты» админки (/api/admin/client-invites, миграция 0083).

Доступ: раздел «clients» (super_admin и admin с открытым разделом). Тариф в приглашении: только тот,
кто может назначать тарифы (раздел «service_packages» или «finance»). Каждое действие в журнале платформы без адресов.
"""
import re
from datetime import UTC, date

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field, StrictInt, StrictStr
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from echo_api import access, client_invite_mail, client_seat, client_stage, publish_connection
from echo_api import client_invites as ci
from echo_api import service_package as sp
from echo_api.admin_routes import Admin, fresh_until, require_admin, require_section
from echo_api.config import Settings, get_settings
from echo_api.database import get_db
from echo_api.models import AppUser, Client, Membership, ServicePlan
from echo_api.work_access import enforcing

router = APIRouter(prefix="/api/admin", dependencies=[Depends(require_admin)])
require_clients = require_section("clients")


class PrepareIn(BaseModel):
    email: StrictStr = Field(max_length=320)
    company: StrictStr = Field(max_length=400)
    plan_id: StrictStr = Field(max_length=64)
    seen: sp.SeenTerms | None = None  # условия тарифа с экрана; другие в справочнике: 409 plan_changed
    price_minor: StrictInt | None = None
    months: StrictInt | None = None
    start_on: StrictStr = Field(max_length=10)


class InviteIn(BaseModel):
    prepared_client_id: StrictStr | None = Field(None, max_length=64)
    email: StrictStr = Field(max_length=320)
    company: StrictStr | None = Field(None, max_length=400)
    site_url: StrictStr | None = Field(None, max_length=300)
    plan_id: StrictStr | None = Field(None, max_length=64)
    seen: sp.SeenTerms | None = None
    # решение 945, п. 7: контакт и внутренний комментарий (раздел «Клиенты»); условия пакета и начало обслуживания
    # (только тот, кто назначает тарифы)
    contact_name: StrictStr | None = Field(None, max_length=400)
    contact_phone: StrictStr | None = Field(None, max_length=64)
    note: StrictStr | None = Field(None, max_length=1000)
    kind: StrictStr | None = Field(None, max_length=8)
    price_minor: StrictInt | None = None
    months: StrictInt | None = None
    trial_days: StrictInt | None = None
    start_mode: StrictStr | None = Field(None, max_length=8)
    start_on: StrictStr | None = Field(None, max_length=10)

    def terms_given(self) -> bool:
        return any(v is not None for v in (self.kind, self.price_minor, self.months, self.trial_days, self.start_mode,
                                           self.start_on))


def _iso(value):
    return value.astimezone(UTC).isoformat() if value else None


def _can_plan(db: Session, admin: Admin) -> bool:
    return access.may(db, admin.user, "finance", "service_packages")


_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def _day(raw: str | None) -> date | None:
    if raw is None:
        return None
    try:
        if not _DATE.fullmatch(raw):
            raise ValueError
        return date.fromisoformat(raw)
    except ValueError:
        raise ci.InviteError("bad_start") from None


def _fail(response: Response, e: ci.InviteError) -> dict:
    response.status_code = e.status
    return {"error": e.code}


def _projects(db: Session, grants) -> dict:
    """Проект, в который человек вошел по приглашению: свой новый или готовый кабинет, который ведет сотрудник."""
    used = {g.id: g.invited_client_id for g in grants if g.used_by and g.invited_client_id}
    rows = db.execute(select(Client.id, Client.name).join(Membership, Membership.client_id == Client.id).where(
        Client.id.in_(set(used.values())), Membership.role == "owner")).all() if used else []
    names = {cid: name for cid, name in rows}
    return {gid: (cid, names[cid]) for gid, cid in used.items() if cid in names}


def _view(grant, plans: dict, clients: dict, names: dict, stages: dict, money: bool = False) -> dict:
    status = ci.status_of(grant)
    owned = clients.get(grant.used_by) if grant.used_by else None
    after = client_invite_mail.resend_after(grant)
    out = {
        "id": str(grant.id),
        "email": grant.label,
        "company": grant.company,
        "site_url": grant.site_url,
        "contact_name": grant.contact_name,
        "contact_phone": grant.contact_phone,
        "note": grant.note,
        "plan_title": plans.get(grant.plan_id),
        # условия без цены видны разделу «Клиенты»; цена тому, кто назначает тарифы (решение 945, п. 7)
        "kind": (grant.package_kind or "paid") if grant.plan_id else None,
        "term_months": grant.term_months,
        "trial_days": grant.trial_days,
        "start_mode": (grant.start_mode or "signup") if grant.plan_id else None,
        "start_on": grant.start_on.isoformat() if grant.start_on else None,
        "package_applied_at": _iso(grant.package_applied_at),
        "status": status,  # invited | expired | registered
        "created_at": _iso(grant.created_at),
        "created_by": names.get(grant.created_by),
        "expires_at": _iso(grant.expires_at),
        "registered_at": _iso(grant.used_at),
        # зарегистрирован, но аккаунта уже нет (удален или объединен): клиента не показываем
        "client_id": str(owned[0]) if owned else None,
        "client_name": owned[1] if owned else None,
        # где клиент сейчас: этап подключения или ready, правило одно со списком клиентов (Issue #915)
        "stage": stages[owned[0]]["status"] if owned else None,
        "mail_status": grant.mail_status,
        "mail_sent_at": _iso(grant.mail_sent_at),
        "mail_count": grant.mail_count or 0,
        "needs_payment_link": enforcing() and not grant.invited_client_id and not grant.used_at,
        "can_resend": status != "registered" and (grant.mail_count or 0) < client_invite_mail.MAX_PER_INVITE,
        "resend_after": _iso(after),
    }
    if money:
        out["price_minor"] = grant.price_minor
    return out


def _views(db: Session, grants, money: bool = False) -> list[dict]:
    plan_ids = {g.plan_id for g in grants if g.plan_id}
    plans = dict(db.execute(select(ServicePlan.id, ServicePlan.title).where(ServicePlan.id.in_(plan_ids)))
                 .all()) if plan_ids else {}
    users = {g.created_by for g in grants if g.created_by}
    names = dict(db.execute(select(AppUser.id, AppUser.display_name).where(AppUser.id.in_(users))).all()) \
        if users else {}
    clients = ci.owner_clients(db, {g.used_by for g in grants if g.used_by})
    entered = _projects(db, grants)
    came = {g.id: {g.used_by: entered[g.id]} if g.id in entered else clients for g in grants}
    shown = {came[g.id][g.used_by][0] for g in grants if g.used_by in came[g.id]}
    stages = client_stage.stages(db, shown, publish_connection.states)
    return [_view(g, plans, came[g.id], names, stages, money) for g in grants]


@router.get("/client-invites")
def list_invites(limit: int = Query(200, ge=1, le=500), admin: Admin = Depends(require_clients),
                 db: Session = Depends(get_db), settings: Settings = Depends(get_settings)):
    can_plan = _can_plan(db, admin)
    plans = []
    if can_plan:
        plans = [{"id": str(p.id), "title": p.title, "articles_per_month": p.articles_per_month,
                  "term_months": p.term_months, "price_minor": p.price_minor}
                 for p in db.scalars(select(ServicePlan).where(ServicePlan.active.is_(True))
                                     .order_by(ServicePlan.title))]
    return {"items": _views(db, ci.listing(db, limit), can_plan), "can_set_plan": can_plan, "plans": plans,
            "paid_only": enforcing(), "prepared": ci.prepared_clients(db) if can_plan and enforcing() else [],
            "ttl_days": ci.TTL.days, "fresh_until": _iso(fresh_until(admin.session)),
            "signup_closed": ci.closed_for(db, admin.user, settings)}


def send(db: Session, grant, settings: Settings, sender, renew=None, money: bool = False) -> dict:
    """Резерв попытки, commit, затем одно письмо. Вид строки собирается до commit: отмена между commit и письмом
    удалит строку, а ответ все равно опишет, что произошло (письмо не ушло, статус inactive)."""
    status, attempt = client_invite_mail.reserve(db, grant, settings.admin_invite_mail, renew)
    db.flush()
    view = _views(db, [grant], money)[0]
    gid, email, company = grant.id, grant.label, grant.company
    db.commit()
    if attempt:
        status = client_invite_mail.complete(db, gid, email, sender, settings.app_origin, company)
    view["mail_status"] = status
    return view


def _require_paid_admin(db, admin, settings):
    if not _can_plan(db, admin):
        raise HTTPException(403, "section_closed")
    if ci.closed_for(db, admin.user, settings):
        raise HTTPException(403, "signup_closed")


@router.post("/client-invites/prepare", status_code=201)
def prepare(body: PrepareIn, response: Response, admin: Admin = Depends(require_clients),
            db: Session = Depends(get_db), settings: Settings = Depends(get_settings)):
    """Карточка для учета оплаты. Имя, тариф и начало задает администратор, который назначает тарифы."""
    if not enforcing():
        raise HTTPException(409, "mode_changed")
    _require_paid_admin(db, admin, settings)
    try:
        _, identity = ci.clean_email(body.email)
        if access.users_by_identity(db, identity, lock=True):
            raise ci.InviteError("already_registered", 409)
        plan = ci.clean_plan(db, body.plan_id, body.seen)
        if plan is None:
            raise ci.InviteError("paid_plan_required")
        terms = ci.clean_terms(plan, kind="paid", price_minor=body.price_minor, months=body.months,
                               start_mode="date", start_on=_day(body.start_on))
        client = ci.prepare_client(db, admin.user, ci.clean_company(body.company), plan, terms)
        data = {"id": str(client.id), "name": client.name, "slug": client.slug}
        db.commit()
        return data
    except ci.InviteError as e:
        db.rollback()
        return _fail(response, e)
    except SQLAlchemyError:
        db.rollback()
        response.status_code = 503
        return {"error": "invite_save_failed"}


@router.post("/client-invites", status_code=201)
def create_invite(body: InviteIn, response: Response, admin: Admin = Depends(require_clients),
                  db: Session = Depends(get_db), settings: Settings = Depends(get_settings),
                  sender=Depends(client_invite_mail.get_mailer)):
    try:
        email, identity = ci.clean_email(body.email)
        company = ci.clean_company(body.company)
        site_url = ci.clean_site(body.site_url)
        contact_name, contact_phone = ci.clean_contact(body.contact_name, body.contact_phone)
        note = ci.clean_note(body.note)
        can_plan = _can_plan(db, admin)
        client = None
        if enforcing() or body.prepared_client_id is not None:
            _require_paid_admin(db, admin, settings)
            if body.plan_id or body.terms_given() or company:
                raise ci.InviteError("prepared_client_required")
            # адрес сверяем до карточки, как prepare: занять строку сотрудника, держа карточку, значит встретить его же
            # вход в кабинет этой карточки (Issue #1514)
            if access.users_by_identity(db, identity, lock=True):
                raise ci.InviteError("already_registered", 409)
            client = ci.paid_client(db, body.prepared_client_id)
            company = ci.clean_company(client.name)
        if body.plan_id or body.terms_given():
            if not can_plan:
                raise HTTPException(403, "section_closed")  # тариф, цену и срок задает тот, кто назначает тарифы
        plan = ci.clean_plan(db, body.plan_id, body.seen)
        terms = ci.clean_terms(plan, kind=body.kind, price_minor=body.price_minor, months=body.months,
                               trial_days=body.trial_days, start_mode=body.start_mode, start_on=_day(body.start_on))
        grant = ci.create(db, admin.user, email=email, identity=identity, company=company, site_url=site_url,
                          plan=plan, contact_name=contact_name, contact_phone=contact_phone, note=note, terms=terms)
        if client is not None:
            package = sp.open_package(db, client.id)
            if not package or package.kind != "paid":
                raise ci.InviteError("paid_plan_required", 409)
            grant.invited_client_id = client.id
            grant.plan_id, grant.package_kind, grant.price_minor = package.plan_id, "paid", package.price_minor
            grant.term_months, grant.package_applied_at = package.term_months, package.created_at
            grant.start_mode, grant.start_on = "date", package.start_day
            access.audit(db, admin.user, "client.invite_link", grant.id, client_id=str(client.id))
        view = send(db, grant, settings, sender, money=can_plan)
    except ci.InviteError as e:
        db.rollback()
        return _fail(response, e)
    except SQLAlchemyError:
        db.rollback()
        response.status_code = 503
        return {"error": "invite_save_failed"}
    return {"item": view}


@router.post("/client-invites/{invite_id}/resend")
def resend_invite(invite_id: str, response: Response, admin: Admin = Depends(require_clients),
                  db: Session = Depends(get_db), settings: Settings = Depends(get_settings),
                  sender=Depends(client_invite_mail.get_mailer)):
    try:
        grant = ci.prepare_resend(db, admin.user, invite_id)
        if client_seat.is_seat(db, grant):
            client_seat.check_resend(db, grant, closed=ci.closed_for(db, db.get(AppUser, grant.created_by), settings))
        elif enforcing() or grant.invited_client_id is not None:
            _require_paid_admin(db, admin, settings)
            ci.paid_client(db, grant.invited_client_id, grant.id)
            if access.signup_mode(db, settings)[0] == "closed" and grant.created_by != admin.user.id:
                raise ci.InviteError("signup_closed", 403)
        view = send(db, grant, settings, sender, renew=ci.TTL, money=_can_plan(db, admin))
    except ci.InviteError as e:
        db.rollback()
        return _fail(response, e)
    except SQLAlchemyError:
        db.rollback()
        response.status_code = 503
        return {"error": "invite_save_failed"}
    return {"item": view}


@router.delete("/client-invites/{invite_id}", status_code=204)
def cancel_invite(invite_id: str, response: Response, admin: Admin = Depends(require_clients),
                  db: Session = Depends(get_db)):
    try:
        ci.cancel(db, admin.user, invite_id)
        db.commit()
    except ci.InviteError as e:
        db.rollback()
        return _fail(response, e)
    return None
