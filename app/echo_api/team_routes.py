"""Админы и допуск регистрации (решение 52, docs/ADMIN.md раздел 2б). Только super_admin.

Инварианты (тесты в test_admin_team.py):
- super_admin один, этим API не создается, не снимается и не меняется (передача только на сервере);
- себе роль не меняют; admin не может ничего здесь, даже читать;
- раздел «Команда» не выдается: admin не управляет доступами; снятие роли удаляет все его разделы;
- снятие прав удаляет все сессии человека: он выходит сразу везде;
- все изменения доступны, пока действует сессия: повторного входа или кода через 10 минут нет;
- каждое изменение пишется в platform_audit_log без логинов и адресов.
"""
import uuid
from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field, StrictStr
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from echo_api import access, admin_invite_mail, alerts, client_overview, mail, mfa
from echo_api import auth_service as svc
from echo_api import support as support_mod
from echo_api.admin_routes import (
    Admin,
    fresh_until,
    require_super,
)
from echo_api.config import Settings, get_settings
from echo_api.database import get_db
from echo_api.models import (
    AccessGrant,
    AdminAccess,
    AppUser,
    Brief,
    Client,
    Membership,
    PlatformSetting,
    Site,
    UserSession,
    UserTotp,
    now,
)
from echo_api.source_limit import sessions as known_sessions
from echo_api.work_access import enforcing

router = APIRouter(prefix="/api/admin", dependencies=[Depends(require_super)])

OLD_LOGIN = timedelta(minutes=10)  # только для слов в оповещении, действия по нему не закрываются


class LoginIn(BaseModel):
    login: StrictStr = Field(max_length=320)  # логин Яндекса или e-mail


class SectionsIn(BaseModel):
    sections: list[StrictStr] = Field(max_length=32)


class ModeIn(BaseModel):
    mode: StrictStr = Field(max_length=16)


def _iso(value):
    return value.isoformat() if value else None


def _fresh(admin: Admin):
    return _iso(fresh_until(admin.session))


def _old_login(admin: Admin) -> bool:
    """Для оповещения владельцу: вход (у админа с приложением ввод кода) старше 10 минут. Действие это не запрещает."""
    sess = admin.session
    return svc._aware(sess.mfa_at or sess.created_at) + OLD_LOGIN <= now()


def _yes_no(value: bool) -> str:
    return "да" if value else "нет"


def _error(response: Response, code: str, status: int) -> dict:
    response.status_code = status
    return {"error": code}


def _uuid(value: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except ValueError:
        raise HTTPException(404, "not_found") from None


def _totp_on(db: Session, ids) -> set:
    """Кто из людей подключил приложение TOTP (Issue #64): одним запросом."""
    return set(db.scalars(select(UserTotp.user_id).where(UserTotp.user_id.in_(list(ids)),
                                                         UserTotp.confirmed_at.is_not(None))))


def _projects(db: Session, ids) -> dict:
    """{id человека: [проекты клиентов, которые за ним числятся]}. Нет адреса сайта: url пустой. Проект, который
    создался сотруднику при входе и остался пустым (без сайта, контакта, тарифа и брифа), не показываем."""
    empty = client_overview.empty_staff_ids(db)
    out: dict = {}
    for uid, cid, name, url, brief in db.execute(
            select(Membership.user_id, Client.id, Client.name, Site.url, Brief.data)
            .join(Client, Client.id == Membership.client_id).outerjoin(Site, Site.client_id == Client.id)
            .outerjoin(Brief, Brief.client_id == Client.id)
            .where(Membership.user_id.in_(list(ids)))
            .order_by(Site.url, Client.id)):
        if brief or cid not in empty:
            out.setdefault(uid, []).append({"id": str(cid), "name": name, "url": url or ""})
    return out


def _admin_view(db: Session, user: AppUser, me: AppUser, sections=None, totp_on=None, projects=None) -> dict:
    login = getattr(user, "yandex_login", None) or getattr(user, "email", None) or ""
    return {"id": str(user.id), "login": login,
            "display_name": user.display_name, "platform_role": user.platform_role,
            "last_login_at": _iso(user.last_login_at), "is_me": user.id == me.id,
            "disabled": user.disabled_at is not None,
            "totp": user.id in (_totp_on(db, [user.id]) if totp_on is None else totp_on),
            "sections": access.sections_of(db, user) if sections is None else sections,
            "projects": (_projects(db, [user.id]) if projects is None else projects).get(user.id, [])}


def _grant_view(grant: AccessGrant) -> dict:
    return {"id": str(grant.id), "login": grant.label or access.shown(grant.identity),
            "created_at": _iso(grant.created_at), "expires_at": _iso(grant.expires_at), "used_at": _iso(grant.used_at)}


# ---- админы -----------------------------------------------------------------------------------------

@router.get("/admins")
def list_admins(admin: Admin = Depends(require_super), db: Session = Depends(get_db)):
    users = db.scalars(select(AppUser).where(AppUser.platform_role.in_(("admin", "super_admin")))
                       .order_by(AppUser.platform_role.desc(), AppUser.created_at))
    invites = db.scalars(access._active(select(AccessGrant).where(AccessGrant.kind == "admin_invite"))
                         .order_by(AccessGrant.created_at))
    users = list(users)
    invites = list(invites)
    mail_statuses = admin_invite_mail.statuses(db, [str(g.id) for g in invites])
    granted: dict = {}
    for uid, key in db.execute(select(AdminAccess.user_id, AdminAccess.section)
                               .where(AdminAccess.user_id.in_([u.id for u in users]))):
        granted.setdefault(uid, set()).add(key)

    def sections(u):  # одним запросом на всех, порядок и фильтр как в access.sections_of
        if u.platform_role == "super_admin":
            return list(access.SECTION_KEYS)
        return [k for k in access.SECTION_KEYS if k in granted.get(u.id, ()) and k in access.GRANTABLE]

    totp_on = _totp_on(db, [u.id for u in users])
    projects = _projects(db, [u.id for u in users])
    return {"items": [_admin_view(db, u, admin.user, sections(u), totp_on, projects) for u in users],
            "invites": [dict(_grant_view(g), mail_status=mail_statuses.get(str(g.id), "not_recorded"))
                        for g in invites], "catalog": list(access.SECTIONS),
            "fresh_until": _fresh(admin)}


@router.post("/admins")
def add_admin(body: LoginIn, response: Response, tasks: BackgroundTasks, admin: Admin = Depends(require_super),
              db: Session = Depends(get_db), sender=Depends(admin_invite_mail.get_invite_mailer),
              settings: Settings = Depends(get_settings)):
    """Есть такой человек: роль admin сразу. Нет: приглашение на 7 дней, роль при первом входе."""
    raw = body.login.strip()
    identity = access.identity_of(raw)
    email = raw.lower() if "@" in raw else None
    if identity is None or (email is not None and not mail.valid_address(email)):
        return _error(response, "invalid_login", 400)
    users = access.users_by_identity(db, identity, lock=True)
    if len(users) > 1:
        return _error(response, "ambiguous_login", 409)  # два аккаунта с одним логином: решать на сервере
    if users:
        user = users[0]
        if user.platform_role == "super_admin":
            return _error(response, "cannot_change_super_admin", 409)
        if user.disabled_at is not None:
            return _error(response, "user_disabled", 409)
        if user.platform_role == "admin":
            return _error(response, "already_admin", 409)
        user.platform_role = "admin"
        access.drop_invites(db, user, admin.user)
        access.set_sections(db, user, access.ADMIN_DEFAULT, admin.user)
        # сеанс, открытый до выдачи роли (чужое устройство, старая вкладка), админским не становится (Issue #629, A1-03)
        ended = svc.end_user_sessions(db, user.id)
        access.audit(db, admin.user, "admin.grant", user.id, sections=sorted(access.ADMIN_DEFAULT),
                     sessions_ended=ended)
        db.commit()
        stale = _old_login(admin)
        tasks.add_task(alerts.send, alerts.ADMIN_GRANTED_TEXT % _yes_no(stale))
        return {"result": "granted", "item": _admin_view(db, user, admin.user)}
    old = db.scalar(select(AccessGrant).where(AccessGrant.kind == "admin_invite", AccessGrant.identity == identity)
                    .with_for_update())
    try:
        if old is not None:
            if old.used_at is None and (old.expires_at is None or old.expires_at > now()):
                return _error(response, "already_invited", 409)
            db.delete(old)  # прошлое приглашение истекло или использовано
            db.flush()
        invite = AccessGrant(kind="admin_invite", identity=identity, label=raw, created_by=admin.user.id,
                             expires_at=now() + access.INVITE_TTL)
        db.add(invite)
        db.flush()
    except IntegrityError:
        db.rollback()
        return _error(response, "already_invited", 409)
    except SQLAlchemyError:
        db.rollback()
        return _error(response, "invite_save_failed", 503)
    try:
        status, attempt = admin_invite_mail.reserve(db, email, settings.admin_invite_mail)
        access.audit(db, admin.user, "admin.invite", invite.id, mail_status=status, mail_attempted=attempt)
        invite_id = invite.id
        view = _grant_view(invite)
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        return _error(response, "invite_save_failed", 503)
    if attempt:
        status = admin_invite_mail.complete(db, invite_id, email, sender, settings.app_origin)
    response.status_code = 201
    return {"result": "invited", "invite": dict(view, mail_status=status)}


@router.delete("/admins/{user_id}", status_code=204)
def remove_admin(user_id: str, response: Response, admin: Admin = Depends(require_super),
                 db: Session = Depends(get_db), keep: Annotated[list[uuid.UUID], Query(max_length=100)] = []):  # noqa: B006
    """Снять роль admin. Все сессии человека удаляются: права и вход пропадают сразу.

    Сайты, которые за ним числятся, остались бы его: он войдет как клиент и увидит данные чужого бизнеса
    (docs/ADMIN.md, раздел 2б). Поэтому без явного согласия отказ 409 `has_projects` со списком: сначала их передают
    другому сотруднику. keep: id сайтов с экрана, которые человеку оставляют (его собственный бизнес)."""
    uid = _uuid(user_id)
    if uid == admin.user.id:
        return _error(response, "cannot_change_self", 409)
    user = db.scalar(select(AppUser).where(AppUser.id == uid).with_for_update())
    if user is None:
        raise HTTPException(404, "not_found")
    if user.platform_role == "super_admin":
        return _error(response, "cannot_change_super_admin", 409)
    if user.platform_role != "admin":
        return _error(response, "not_admin", 409)
    projects = _projects(db, [uid]).get(uid, [])
    if {p["id"] for p in projects} - {str(k) for k in keep}:
        return {**_error(response, "has_projects", 409), "projects": projects}
    user.platform_role = "client"
    was_disabled = user.disabled_at is not None
    user.disabled_at = None  # отключение относилось к роли админа; иначе человек не войдет и как клиент
    access.drop_invites(db, user, admin.user)  # иначе висящее приглашение вернет роль при следующем входе
    db.execute(delete(AdminAccess).where(AdminAccess.user_id == uid))  # повторная выдача начнется с умолчаний
    support_mod.end_open(db, uid)
    totp_removed = mfa.reset(db, uid)  # приложение TOTP относилось к роли; при новой выдаче подключат заново
    ended = db.execute(delete(UserSession).where(UserSession.user_id == uid)).rowcount
    access.audit(db, admin.user, "admin.revoke", uid, sessions_ended=ended, login_restored=was_disabled,
                 totp_removed=totp_removed, **({"kept_projects": [p["id"] for p in projects]} if projects else {}))
    db.commit()
    known_sessions.forget_user(uid)  # приоритет в ограничителях снимается сразу (Issue #715)
    return None


def _set_disabled(user_id: str, off: bool, response: Response, admin: Admin, db: Session, tasks: BackgroundTasks):
    """Отключить или включить вход админа (Issue #196). Роль и доступы остаются, сессии при отключении закрываются."""
    uid = _uuid(user_id)
    if uid == admin.user.id:
        return _error(response, "cannot_change_self", 409)
    user = db.scalar(select(AppUser).where(AppUser.id == uid).with_for_update())
    if user is None:
        raise HTTPException(404, "not_found")
    if user.platform_role == "super_admin":
        return _error(response, "cannot_change_super_admin", 409)
    if user.platform_role != "admin":
        return _error(response, "not_admin", 409)
    if off == (user.disabled_at is not None):
        return _error(response, "already_disabled" if off else "not_disabled", 409)
    extra = set(access.sections_of(db, user)) & access.SENSITIVE_SECTIONS
    user.disabled_at = now() if off else None
    if off:
        support_mod.end_open(db, uid)
    ended = db.execute(delete(UserSession).where(UserSession.user_id == uid)).rowcount if off else 0
    access.audit(db, admin.user, "admin.disable" if off else "admin.enable", uid, sessions_ended=ended)
    db.commit()
    if off:
        known_sessions.forget_user(uid)  # приоритет в ограничителях снимается сразу (Issue #715)
    if not off:
        stale = _old_login(admin)
        tasks.add_task(alerts.send, alerts.ADMIN_ENABLED_TEXT % (len(extra), _yes_no(stale)))
    return _admin_view(db, user, admin.user)


@router.post("/admins/{user_id}/disable")
def disable_admin(user_id: str, response: Response, tasks: BackgroundTasks,
                  admin: Admin = Depends(require_super), db: Session = Depends(get_db)):
    """Отключить вход админа: все его сессии закрываются, войти он не сможет, пока вход не включат."""
    return _set_disabled(user_id, True, response, admin, db, tasks)


@router.post("/admins/{user_id}/enable")
def enable_admin(user_id: str, response: Response, tasks: BackgroundTasks,
                 admin: Admin = Depends(require_super), db: Session = Depends(get_db)):
    return _set_disabled(user_id, False, response, admin, db, tasks)


@router.post("/admins/{user_id}/totp/reset")
def reset_totp(user_id: str, response: Response, admin: Admin = Depends(require_super),
               db: Session = Depends(get_db)):
    """Сбросить приложение TOTP админа (потерял телефон и коды восстановления, Issue #64). Все его сессии
    закрываются: он входит заново без кода (второй фактор добровольный, решение 93) и может подключить новое
    приложение в первые 10 минут после входа. Себя и super_admin так не сбросить: свое приложение меняют на экране
    «Вход и защита» со свежим кодом, суперадмин без кодов восстанавливается только на сервере (docs/ADMIN.md)."""
    uid = _uuid(user_id)
    if uid == admin.user.id:
        return _error(response, "cannot_change_self", 409)
    user = db.scalar(select(AppUser).where(AppUser.id == uid).with_for_update())
    if user is None:
        raise HTTPException(404, "not_found")
    if user.platform_role == "super_admin":
        return _error(response, "cannot_change_super_admin", 409)
    if user.platform_role != "admin":
        return _error(response, "not_admin", 409)
    # черновик подключения без первого кода приложением не был: о его удалении не пишем
    had_app = db.scalar(select(UserTotp.confirmed_at).where(UserTotp.user_id == uid)) is not None
    if not mfa.reset(db, uid):
        db.rollback()
        return _error(response, "totp_not_enrolled", 409)
    support_mod.end_open(db, uid)
    ended = db.execute(delete(UserSession).where(UserSession.user_id == uid)).rowcount
    access.audit(db, admin.user, "admin.totp_reset", uid, sessions_ended=ended)
    db.commit()
    if had_app:
        alerts.send_async(alerts.TOTP_RESET_TEXT)
    known_sessions.forget_user(uid)  # приоритет в ограничителях снимается сразу (Issue #715)
    return _admin_view(db, user, admin.user)


@router.put("/admins/{user_id}/sections")
def set_sections(user_id: str, body: SectionsIn, response: Response, admin: Admin = Depends(require_super),
                 db: Session = Depends(get_db)):
    """Набор открытых админу разделов целиком. «Команда» не выдается (grantable=False)."""
    uid = _uuid(user_id)
    if any(key not in access.GRANTABLE for key in body.sections):
        return _error(response, "unknown_section", 400)
    if uid == admin.user.id:
        return _error(response, "cannot_change_self", 409)
    user = db.scalar(select(AppUser).where(AppUser.id == uid).with_for_update())
    if user is None:
        raise HTTPException(404, "not_found")
    if user.platform_role == "super_admin":
        return _error(response, "cannot_change_super_admin", 409)
    if user.platform_role != "admin":
        return _error(response, "not_admin", 409)
    added, removed = access.set_sections(db, user, body.sections, admin.user)
    if added or removed:
        access.audit(db, admin.user, "admin.sections", uid, added=added, removed=removed)
    db.commit()
    opened = [str(x["label"]) for x in access.SECTIONS if x["key"] in added and x["key"] in access.SENSITIVE_SECTIONS]
    if opened:
        alerts.send_async(alerts.ADMIN_SECTIONS_TEXT % ", ".join(opened))
    return _admin_view(db, user, admin.user)


@router.delete("/admin-invites/{invite_id}", status_code=204)
def cancel_invite(invite_id: str, admin: Admin = Depends(require_super), db: Session = Depends(get_db)):
    grant = db.scalar(access._active(select(AccessGrant).where(
        AccessGrant.id == _uuid(invite_id), AccessGrant.kind == "admin_invite")).with_for_update())
    if grant is None:
        raise HTTPException(404, "not_found")
    db.delete(grant)
    access.audit(db, admin.user, "admin.invite_cancel", grant.id)
    db.commit()
    return None


# ---- регистрация ------------------------------------------------------------------------------------

def _signup_view(db: Session, settings: Settings, admin: Admin) -> dict:
    mode, source = access.signup_mode(db, settings)
    rows = db.scalars(select(AccessGrant).where(AccessGrant.kind == "signup").order_by(AccessGrant.created_at))
    return {"mode": mode, "mode_source": source, "paid_only": enforcing(),
            "server_allowlist_count": len(access.server_allowlist(settings)),
            "allowlist": [_grant_view(g) for g in rows], "fresh_until": _fresh(admin)}


@router.get("/signup")
def get_signup(admin: Admin = Depends(require_super), db: Session = Depends(get_db),
               settings: Settings = Depends(get_settings)):
    return _signup_view(db, settings, admin)


@router.put("/signup")
def set_signup(body: ModeIn, response: Response, admin: Admin = Depends(require_super),
               db: Session = Depends(get_db), settings: Settings = Depends(get_settings)):
    if body.mode not in access.MODES:
        return _error(response, "invalid_mode", 400)
    if enforcing() and body.mode == "open":
        return _error(response, "signup_closed", 403)
    # замены режима по очереди: иначе «закрыта» и сразу «открыта всем» читают прежнее «open», и открытие пройдет молча
    db.execute(select(func.pg_advisory_xact_lock(func.hashtext(access.SIGNUP_MODE))))
    before, source = access.signup_mode(db, settings)
    stmt = insert(PlatformSetting).values(key=access.SIGNUP_MODE, value=body.mode, updated_by=admin.user.id,
                                          updated_at=now())
    db.execute(stmt.on_conflict_do_update(index_elements=["key"], set_={
        "value": stmt.excluded.value, "updated_by": stmt.excluded.updated_by, "updated_at": stmt.excluded.updated_at}))
    access.audit(db, admin.user, "signup.mode", access.SIGNUP_MODE, before=before, after=body.mode, source=source)
    db.commit()
    if body.mode == "open" and before != "open":
        alerts.send_async(alerts.SIGNUP_OPEN_TEXT)
    return _signup_view(db, settings, admin)


@router.post("/signup/allowlist", status_code=201)
def allow_login(body: LoginIn, response: Response, admin: Admin = Depends(require_super),
                db: Session = Depends(get_db)):
    if enforcing():
        return _error(response, "signup_closed", 403)
    identity = access.identity_of(body.login)
    if identity is None:
        return _error(response, "invalid_login", 400)
    grant = AccessGrant(kind="signup", identity=identity, label=body.login.strip(), created_by=admin.user.id)
    db.add(grant)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        return _error(response, "already_listed", 409)
    access.audit(db, admin.user, "signup.allow_add", grant.id)
    db.commit()
    return _grant_view(grant)


@router.delete("/signup/allowlist/{grant_id}", status_code=204)
def disallow_login(grant_id: str, admin: Admin = Depends(require_super), db: Session = Depends(get_db)):
    """Убрать из списка. Уже зарегистрированного человека это не отключает: только закрывает новую регистрацию."""
    grant = db.scalar(select(AccessGrant).where(AccessGrant.id == _uuid(grant_id), AccessGrant.kind == "signup")
                      .with_for_update())
    if grant is None:
        raise HTTPException(404, "not_found")
    db.delete(grant)
    access.audit(db, admin.user, "signup.allow_remove", grant.id)
    db.commit()
    return None
