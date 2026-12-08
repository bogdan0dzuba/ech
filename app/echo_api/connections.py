"""Подключения клиента к Яндексу: сохранение, чтение и отзыв токенов. Все запросы с client_id из сессии."""
import time

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import crypto
from echo_api import yandex_oauth as y
from echo_api.models import Connection, now

PROVIDER = "yandex"
REFRESH_MARGIN = 120  # секунд до конца срока, когда токен обновляем


def get(db: Session, client_id) -> Connection | None:
    return db.scalar(
        select(Connection).where(Connection.client_id == client_id, Connection.provider == PROVIDER)
    )


def save_tokens(db: Session, client_id, user_id, provider_uid: str, tokens) -> Connection:
    """Создать или заменить подключение. Права аналитики не выданы полностью: статус needs_action, токены хранятся."""
    granted = set((tokens.scope or "").split())
    full = set(y.SCOPES) <= granted if tokens.scope is not None else True
    conn = get(db, client_id)
    if conn is None:
        conn = Connection(client_id=client_id, provider=PROVIDER, created_by=user_id)
        db.add(conn)
    conn.provider_uid = provider_uid
    conn.scopes = " ".join(sorted(granted)) if tokens.scope is not None else " ".join(y.SCOPES)
    conn.access_token_enc = crypto.encrypt(tokens.access_token, client_id, PROVIDER, "access")
    if tokens.refresh_token:
        conn.refresh_token_enc = crypto.encrypt(tokens.refresh_token, client_id, PROVIDER, "refresh")
    conn.expires_at = _dt(tokens.expires_at)
    conn.status = "active" if full else "needs_action"
    conn.revoked_at = None
    conn.updated_at = now()
    db.commit()
    return conn


def _dt(ts):
    from datetime import UTC, datetime

    return datetime.fromtimestamp(ts, UTC)


def _aware(value):
    return value if value.tzinfo else value.replace(tzinfo=now().tzinfo)


def access_token(db: Session, conn: Connection, gateway) -> str:
    """Действующий access-токен; просроченный обновляется refresh-токеном. Отказ Яндекса переводит в needs_action."""
    if conn.status == "revoked" or conn.access_token_enc is None:
        raise y.OAuthError("Подключение отозвано")
    cid = conn.client_id
    if conn.expires_at is None or _aware(conn.expires_at).timestamp() - time.time() > REFRESH_MARGIN:
        return crypto.decrypt(conn.access_token_enc, cid, PROVIDER, "access")
    if conn.refresh_token_enc is None:
        mark_needs_action(db, conn)
        raise y.OAuthError("Нет refresh-токена")
    try:
        tokens = gateway.refresh(crypto.decrypt(conn.refresh_token_enc, cid, PROVIDER, "refresh"))
    except y.OAuthError:
        mark_needs_action(db, conn)
        raise
    conn.access_token_enc = crypto.encrypt(tokens.access_token, cid, PROVIDER, "access")
    if tokens.refresh_token:
        conn.refresh_token_enc = crypto.encrypt(tokens.refresh_token, cid, PROVIDER, "refresh")
    conn.expires_at = _dt(tokens.expires_at)
    conn.updated_at = now()
    db.commit()
    return tokens.access_token


def mark_needs_action(db: Session, conn: Connection):
    conn.status = "needs_action"
    conn.updated_at = now()
    db.commit()


def revoke(db: Session, client_id) -> bool:
    """Стереть токены у нас. У Яндекса клиент отзывает доступ в настройках Яндекс ID (инструкция в кабинете)."""
    conn = get(db, client_id)
    if conn is None or conn.status == "revoked":
        return False
    conn.access_token_enc = conn.refresh_token_enc = conn.expires_at = None
    conn.status, conn.revoked_at, conn.updated_at = "revoked", now(), now()
    db.commit()
    return True


# имена статусов кабинета (web/src/api/types.ts)
STATUS_VIEW = {"active": "connected", "needs_action": "action_required", "revoked": "revoked"}


def summary(conn: Connection | None):
    if conn is None:
        return []
    return [
        {
            "provider": conn.provider,
            "status": STATUS_VIEW[conn.status],
            "scopes": conn.scopes.split(),
            "updated_at": _aware(conn.updated_at).isoformat(),
        }
    ]
