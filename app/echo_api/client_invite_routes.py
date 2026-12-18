"""Приглашения клиентов в разделе «Клиенты» админки (/api/admin/client-invites, миграция 0083).

Доступ: раздел «clients» (super_admin и admin с открытым разделом). Создание, повторная отправка и отмена: вход
(или код TOTP) не старше 12 часов, как у прежнего пути через «Команда -> Регистрация» (решение 112), который это
приглашение заменяет. Тариф в приглашении: только тот, кто может назначать тарифы (раздел «finance»), и окно 10 минут,
как у назначения пакета (package_routes.require_finance_fresh). Каждое действие в журнале платформы без адресов.
"""
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field, StrictStr
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from echo_api import access, client_invite_mail
from echo_api import client_invites as ci
from echo_api.admin_routes import FRESH_LOGIN, TEAM_FRESH_LOGIN, Admin, fresh_until, require_admin, require_section
from echo_api.config import Settings, get_settings
from echo_api.database import get_db
from echo_api.models import AppUser, ServicePlan

router = APIRouter(prefix="/api/admin", dependencies=[Depends(require_admin)])
require_clients = require_section("clients")


class InviteIn(BaseModel):
    email: StrictStr = Field(max_length=320)
    company: StrictStr | None = Field(None, max_length=400)
    site_url: StrictStr | None = Field(None, max_length=300)
    plan_id: StrictStr | None = Field(None, max_length=64)


def _iso(value):
    return value.isoformat() if value else None


def _can_plan(db: Session, admin: Admin) -> bool:
    return admin.user.platform_role == "super_admin" or "finance" in access.sections_of(db, admin.user)


def _require_fresh(admin: Admin, window) -> None:
    if fresh_until(admin.session, window) is None:
        raise HTTPException(403, "reauth_required")


def _fail(response: Response, e: ci.InviteError) -> dict:
    response.status_code = e.status
    return {"error": e.code}


def _view(grant, plans: dict, clients: dict, names: dict) -> dict:
    status = ci.status_of(grant)
    owned = clients.get(grant.used_by) if grant.used_by else None
    after = client_invite_mail.resend_after(grant)
    return {
        "id": str(grant.id),
        "email": grant.label,
        "company": grant.company,
        "site_url": grant.site_url,
        "plan_title": plans.get(grant.plan_id),
        "status": status,  # invited | expired | registered
        "created_at": _iso(grant.created_at),
        "created_by": names.get(grant.created_by),
        "expires_at": _iso(grant.expires_at),
        "registered_at": _iso(grant.used_at),
        # зарегистрирован, но аккаунта уже нет (удален или объединен): клиента не показываем
        "client_id": str(owned[0]) if owned else None,
        "client_name": owned[1] if owned else None,
        "mail_status": grant.mail_status,
        "mail_sent_at": _iso(grant.mail_sent_at),
        "mail_count": grant.mail_count or 0,
        "can_resend": status != "registered" and (grant.mail_count or 0) < client_invite_mail.MAX_PER_INVITE,
        "resend_after": _iso(after),
    }


def _views(db: Session, grants) -> list[dict]:
    plan_ids = {g.plan_id for g in grants if g.plan_id}
    plans = dict(db.execute(select(ServicePlan.id, ServicePlan.title).where(ServicePlan.id.in_(plan_ids)))
                 .all()) if plan_ids else {}
    users = {g.created_by for g in grants if g.created_by}
    names = dict(db.execute(select(AppUser.id, AppUser.display_name).where(AppUser.id.in_(users))).all()) \
        if users else {}
    clients = ci.owner_clients(db, {g.used_by for g in grants if g.used_by})
    return [_view(g, plans, clients, names) for g in grants]


@router.get("/client-invites")
def list_invites(limit: int = Query(200, ge=1, le=500), admin: Admin = Depends(require_clients),
                 db: Session = Depends(get_db), settings: Settings = Depends(get_settings)):
    can_plan = _can_plan(db, admin)
    plans = []
    if can_plan:
        plans = [{"id": str(p.id), "title": p.title, "articles_per_month": p.articles_per_month,
                  "term_months": p.term_months}
                 for p in db.scalars(select(ServicePlan).where(ServicePlan.active.is_(True))
                                     .order_by(ServicePlan.title))]
    return {"items": _views(db, ci.listing(db, limit)), "can_set_plan": can_plan, "plans": plans,
            "ttl_days": ci.TTL.days, "fresh_until": _iso(fresh_until(admin.session, TEAM_FRESH_LOGIN)),
            "strict_fresh_until": _iso(fresh_until(admin.session, FRESH_LOGIN)),
            # режим «закрыта»: приглашение этого админа регистрацию не откроет, пока режим не сменят (решение 894)
            "signup_closed": access.signup_mode(db, settings)[0] == "closed"
            and admin.user.platform_role != "super_admin"}


def _send(db: Session, grant, settings: Settings, sender, renew=None) -> dict:
    """Резерв попытки, commit, затем одно письмо. Вид строки собирается до commit: отмена между commit и письмом
    удалит строку, а ответ все равно опишет, что произошло (письмо не ушло, статус inactive)."""
    status, attempt = client_invite_mail.reserve(db, grant, settings.admin_invite_mail, renew)
    db.flush()
    view = _views(db, [grant])[0]
    gid, email, company = grant.id, grant.label, grant.company
    db.commit()
    if attempt:
        status = client_invite_mail.complete(db, gid, email, sender, settings.app_origin, company)
    view["mail_status"] = status
    return view


@router.post("/client-invites", status_code=201)
def create_invite(body: InviteIn, response: Response, admin: Admin = Depends(require_clients),
                  db: Session = Depends(get_db), settings: Settings = Depends(get_settings),
                  sender=Depends(client_invite_mail.get_mailer)):
    _require_fresh(admin, TEAM_FRESH_LOGIN)
    try:
        email, identity = ci.clean_email(body.email)
        company = ci.clean_company(body.company)
        site_url = ci.clean_site(body.site_url)
        if body.plan_id:
            if not _can_plan(db, admin):
                raise HTTPException(403, "section_closed")  # тариф назначает раздел «finance»
            _require_fresh(admin, FRESH_LOGIN)
        plan = ci.clean_plan(db, body.plan_id)
        grant = ci.create(db, admin.user, email=email, identity=identity, company=company, site_url=site_url,
                          plan=plan)
        view = _send(db, grant, settings, sender)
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
    _require_fresh(admin, TEAM_FRESH_LOGIN)
    try:
        grant = ci.prepare_resend(db, admin.user, invite_id)
        view = _send(db, grant, settings, sender, renew=ci.TTL)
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
    _require_fresh(admin, TEAM_FRESH_LOGIN)
    try:
        ci.cancel(db, admin.user, invite_id)
        db.commit()
    except ci.InviteError as e:
        db.rollback()
        return _fail(response, e)
    return None
