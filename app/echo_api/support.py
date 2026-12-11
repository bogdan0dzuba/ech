"""Режим «поддержка» (Issue #90, docs/ADMIN.md раздел 3а): админ смотрит кабинет клиента только на чтение.

Сессия поддержки живет в своей cookie `echo_support` рядом с обычной сессией админа, в базе только sha256 токена.
Проверки в одном месте: `current` (клиентские маршруты) вызывает `restrict`, `require_admin` отвечает 403
`support_mode`. Записей в режиме нет, список разрешенных GET явный, каждый запрос идет в журнал (метод, шаблон
маршрута; код ответа до записи неизвестен), содержимое ответов не пишется."""
import secrets
from datetime import timedelta

from fastapi import HTTPException, Request
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from echo_api import auth_service as svc
from echo_api.models import AppUser, AuditLog, Client, PlatformAuditLog, SupportSession, now

COOKIE = "echo_support"
TTL = timedelta(minutes=30)
ADMIN_ROLES = ("admin", "super_admin")
# Разрешенные GET клиентского кабинета. Подключения, способы входа, Telegram и Вебмастер (токены клиента) не входят.
ALLOWED_GET = ("/api/me", "/api/site/probe", "/api/brief", "/api/articles", "/api/publishing")


def start_session(db: Session, admin: AppUser, client: Client) -> str:
    """Закрывает прежнюю сессию админа, создает новую. Возвращает токен для cookie; commit делает вызывающий."""
    moment = now()
    db.execute(update(SupportSession).where(SupportSession.admin_user_id == admin.id,
                                            SupportSession.ended_at.is_(None)).values(ended_at=moment))
    raw = secrets.token_urlsafe(32)
    sess = SupportSession(admin_user_id=admin.id, client_id=client.id, token_hash=svc.hash_token(raw),
                          created_at=moment, expires_at=moment + TTL)
    db.add(sess)
    db.flush()
    db.add(PlatformAuditLog(actor_user_id=admin.id, actor_role=admin.platform_role, action="support.start",
                            object_id=str(client.id), detail={"support_session_id": str(sess.id)}))
    # клиент видит, что поддержка смотрела кабинет (доступ к данным не должен быть тайным)
    db.add(AuditLog(client_id=client.id, actor_user_id=admin.id, actor_role="admin", action="support.view",
                    object_id=str(sess.id), detail={}, created_at=moment))
    return raw


def active(db: Session, request: Request, user: AppUser | None) -> SupportSession | None:
    """Действующая сессия поддержки этого админа: токен из cookie, не завершена, не истекла, роль еще админская."""
    raw = request.cookies.get(COOKIE)
    if not raw or user is None or user.platform_role not in ADMIN_ROLES:
        return None
    sess = db.scalar(select(SupportSession).where(SupportSession.token_hash == svc.hash_token(raw)))
    if sess is None or sess.admin_user_id != user.id or sess.ended_at is not None:
        return None
    if svc._aware(sess.expires_at) <= now():
        return None
    return sess


def end_session(db: Session, sess: SupportSession, admin: AppUser) -> None:
    sess.ended_at = now()
    db.add(PlatformAuditLog(actor_user_id=admin.id, actor_role=admin.platform_role, action="support.end",
                            object_id=str(sess.client_id), detail={"support_session_id": str(sess.id)}))


def restrict(db: Session, request: Request, sess: SupportSession, admin: AppUser) -> None:
    """Только чтение и только разрешенные маршруты; каждый пропущенный запрос пишется в журнал."""
    if request.method not in ("GET", "HEAD"):
        raise HTTPException(403, "support_read_only")
    path = request.url.path.rstrip("/") or "/"
    if not any(path == p or path.startswith(p + "/") for p in ALLOWED_GET):
        raise HTTPException(403, "support_forbidden")
    route = request.scope.get("route")
    template = getattr(route, "path", path)  # шаблон маршрута: идентификаторы статей в журнал не попадают
    db.add(PlatformAuditLog(actor_user_id=admin.id, actor_role=admin.platform_role, action="support.request",
                            object_id=str(sess.client_id),
                            detail={"support_session_id": str(sess.id), "method": request.method, "route": template}))
    db.commit()
