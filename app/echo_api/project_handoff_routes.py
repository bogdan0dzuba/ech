"""Передача проекта клиента от одного сотрудника другому. Данные, тариф, статьи и доступы клиента не меняются:
меняется только владелец проекта. Доступно суперадминистратору."""
import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, StrictStr
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.orm import Session

from echo_api import access, access_invites, connections, domain_moves, projects, site_setup, team_project, tg_channel
from echo_api import support as support_mod
from echo_api.admin_routes import Admin, require_super, require_super_fresh
from echo_api.database import get_db
from echo_api.models import (
    AppUser,
    AuditLog,
    Client,
    Connection,
    DeletionRequest,
    Membership,
    NotifyChat,
    NotifyLinkCode,
    PlatformAuditLog,
    Site,
)
from echo_api.notify import link

router = APIRouter(prefix="/api/admin/clients/{client_id}/handoff")
STAFF = ("admin", "super_admin")
ACTION = "project.handoff"


class Handoff(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_url: StrictStr = Field(max_length=300)
    from_user_id: uuid.UUID
    to_user_id: uuid.UUID
    disconnect: list[Literal["google", "yandex"]] = Field(default=[], max_length=2)


def _get(db, query, lock):
    return db.scalar(query.with_for_update(key_share=True).execution_options(populate_existing=True) if lock else query)


def _was_staff(user):
    """Сотрудник сейчас или до снятия роли. Свой кабинет клиента сотруднику не передаем."""
    revoked = select(PlatformAuditLog.id).where(PlatformAuditLog.action == "admin.revoke",
                                                PlatformAuditLog.object_id == str(user.id)).exists()
    return or_(select(AppUser.id).where(AppUser.id == user.id, AppUser.platform_role.in_(STAFF)).exists(), revoked)


def _owner(db, client_id, lock=False):
    """Единственный владелец проекта или None. Под блокировкой строк членства состав не меняется."""
    query = select(Membership).where(Membership.client_id == client_id).order_by(Membership.user_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    owners = [m for m in db.scalars(query) if m.role == "owner"]
    return owners[0] if len(owners) == 1 else None


def _owned(db, user_id):
    return db.scalar(select(func.count()).select_from(Membership).where(
        Membership.user_id == user_id, Membership.role == "owner"))


def _personal(db, client_id):
    """Сервисы, подключенные через вход самого сотрудника, а не по ссылке клиента (решение 1241)."""
    return list(db.scalars(select(Connection.provider).where(
        Connection.client_id == client_id, Connection.status != "revoked", Connection.delegated_domain.is_(None))
        .order_by(Connection.provider)))


def _left(owner):
    """Человек отключен или снят с роли: кабинет ему не нужен, и отключить свои сервисы сам он уже не может."""
    return owner.platform_role not in STAFF or owner.disabled_at is not None


def _blocked(db, client, site, owner):
    """Почему проект нельзя передать никому. None: можно выбирать сотрудника."""
    if client.internal or client.status == "deleted" or site is None:
        return "project_unavailable"
    if db.scalar(select(DeletionRequest.id).where(DeletionRequest.client_id == client.id,
                                                  DeletionRequest.status.in_(("new", "approved"))).limit(1)):
        return "project_unavailable"
    if owner is None or not db.scalar(select(_was_staff(owner))):
        return "owner_unavailable"
    if team_project.configured_id(db) == client.id:
        return "team_project"  # иначе назначение общего сайта молча перестанет действовать (решение 1240)
    pending = PlatformAuditLog.detail["client_id"].as_string() == str(client.id)
    if db.scalar(domain_moves.open_preparations().where(pending).limit(1)):
        return "domain_move_pending"
    if _left(owner):
        return None  # его личные сервисы отключит сама передача (Handoff.disconnect)
    # Доступ сотрудника к его личному аккаунту не должен перейти к другому человеку вместе с проектом
    if _personal(db, client.id):
        return "personal_connection"
    # Без единого проекта кабинет не открывается
    if db.scalar(select(func.count()).select_from(Membership).where(Membership.user_id == owner.id)) <= 1:
        return "last_project"
    return None


def _target_error(db, user, site, client_id):
    if user is None or user.platform_role not in STAFF or user.disabled_at is not None:
        return "staff_unavailable"
    if _owned(db, user.id) + len(domain_moves.reservations(db, user.id)) >= projects.MAX_OWNED:
        return "project_limit"
    # `projects.site_taken` считает проект уже своим и не смотрит на резерв перехода и общий сайт команды
    taken = (projects.existing_site(db, user, site.url, client_id) or projects.reserved(db, user, site.url)
             or projects.team_site(db, user, site.url))
    return "project_exists" if taken else None


def _person(user):
    login = user.yandex_login or user.email or ""
    return {"id": str(user.id), "name": user.display_name or login or "без имени", "login": login}


@router.get("")
def state(client_id: uuid.UUID, response: Response, admin: Admin = Depends(require_super),
          db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    client = db.get(Client, client_id)
    if client is None:
        raise HTTPException(404, "not_found")
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    member = _owner(db, client_id)
    owner = db.get(AppUser, member.user_id) if member else None
    reason = _blocked(db, client, site, owner)
    staff = db.scalars(select(AppUser).where(AppUser.platform_role.in_(STAFF), AppUser.disabled_at.is_(None))
                       .order_by(AppUser.created_at, AppUser.id))
    shown = owner is not None and reason != "owner_unavailable"
    return {
        "reason": reason,
        "owner": _person(owner) if shown else None,
        "personal": _personal(db, client_id) if reason in (None, "personal_connection") else [],
        "staff": [{**_person(u), "problem": _target_error(db, u, site, client_id)}
                  for u in staff if u.id != owner.id] if shown and site else [],
    }


def _locked(db, client_id, body, actor_id):
    """Порядок блокировок: люди (и тот, кто передает: на него ссылается журнал), клиент, привязка Telegram и чаты,
    подключения, сайт. Чаты после клиента, как у отчета в чат и просьбы клиенту (`auth_service.lock_owner`, потом чат):
    наоборот они ждали бы друг друга (Issue #2134). Ссылку меняют только под блокировкой клиента. key_share: вставка
    со ссылкой на клиента или человека (чат и код привязки, сборщик под блокировкой подключения, журнал) не ждет
    передачу."""
    ids = (body.from_user_id, body.to_user_id, actor_id)
    users = {u.id: u for u in db.scalars(select(AppUser).where(AppUser.id.in_(ids)).order_by(AppUser.id)
                                         .with_for_update(key_share=True).execution_options(populate_existing=True))}
    client = _get(db, select(Client).where(Client.id == client_id), True)
    if client is None:
        raise HTTPException(404, "not_found")
    link.lock_client(db, client_id)
    db.execute(select(NotifyChat.id).where(NotifyChat.client_id == client_id).order_by(NotifyChat.id)
               .with_for_update())
    db.scalars(select(Connection).where(Connection.client_id == client_id).order_by(Connection.id)
               .with_for_update().execution_options(populate_existing=True)).all()
    site = _get(db, select(Site).where(Site.client_id == client_id), True)
    member = _owner(db, client_id, lock=True)
    if site is None or site.url != body.expected_url:
        raise HTTPException(409, "site_changed")
    if member is None or member.user_id != body.from_user_id or body.from_user_id == body.to_user_id:
        raise HTTPException(409, "owner_changed")
    error = (_blocked(db, client, site, users[body.from_user_id])
             or _target_error(db, users.get(body.to_user_id), site, client_id))
    # отключаем только то, что человек видел на экране; у действующего сотрудника сюда не доходит
    personal = _personal(db, client_id)
    if error is None and personal != sorted(set(body.disconnect)):
        error = "personal_connection"
    if error:
        raise HTTPException(409, error)
    return member, personal


def _unlink_chats(db, client_id, user_id):
    """Личный Telegram прежнего сотрудника больше не получает сводки. Группы и каналы остаются: их видит новый."""
    db.execute(delete(NotifyLinkCode).where(NotifyLinkCode.client_id == client_id, NotifyLinkCode.used_at.is_(None)))
    chats = list(db.scalars(update(NotifyChat).where(
        NotifyChat.client_id == client_id, NotifyChat.linked_by == user_id, NotifyChat.chat_type == "private",
        NotifyChat.status != "unlinked").values(status="unlinked", status_reason="unlinked").returning(NotifyChat.id)))
    link.cancel_pending(db, chats, "unlinked")
    return len(chats)


@router.post("")
def handoff(client_id: uuid.UUID, body: Handoff, response: Response, admin: Admin = Depends(require_super_fresh),
            db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    member, personal = _locked(db, client_id, body, admin.user.id)
    for provider in personal:
        # Стираем у себя. Разрешение у Google не отзываем: оно одно на аккаунт, а на нем могут работать другие проекты
        connections.revoke(db, client_id, provider=provider, commit=False)
    setup_stopped = site_setup.on_owner_changed(db, client_id)  # после строк подключения и сайта, как у прохода
    db.delete(member)
    existing = db.get(Membership, (body.to_user_id, client_id))  # участник без прав владельца становится владельцем
    if existing is not None:
        existing.role = "owner"
    else:
        db.add(Membership(client_id=client_id, user_id=body.to_user_id, role="owner"))
    # строка канала раньше ссылок: событие Telegram берет их в том же порядке, иначе передача и событие ждут друг друга
    tg_channel.drop_code(db, client_id)  # подключенный канал анонсов остается, начатое прежним подключение нет
    access_invites.revoke(db, client_id)  # ссылка прежнего сотрудника больше не действует, новую выпустит новый
    chats = _unlink_chats(db, client_id, body.from_user_id)
    support_mod.end_open(db, body.from_user_id, "project_handoff", client_id)
    detail = {"from_user_id": str(body.from_user_id), "to_user_id": str(body.to_user_id), "chats_unlinked": chats,
              "disconnected": personal, "site_setup_stopped": setup_stopped}
    access.audit(db, admin.user, ACTION, client_id, **detail)
    db.add(AuditLog(client_id=client_id, actor_user_id=admin.user.id, actor_role="admin", action=ACTION,
                    object_id=str(client_id), detail=detail))
    db.commit()
    return {"id": str(client_id), "owner_id": str(body.to_user_id)}
