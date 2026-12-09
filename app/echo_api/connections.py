"""Подключения клиента к Яндексу: сохранение, чтение и отзыв токенов. Все запросы с client_id из сессии."""
import time

from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from echo_api import crypto
from echo_api import yandex_oauth as y
from echo_api.models import Connection, Site, now

PROVIDER = "yandex"
REFRESH_MARGIN = 120  # секунд до конца срока, когда токен обновляем


def get(db: Session, client_id, lock: bool = False) -> Connection | None:
    """lock=True: строка блокируется до конца транзакции и перечитывается из базы (не из устаревшего объекта сессии)."""
    query = select(Connection).where(Connection.client_id == client_id, Connection.provider == PROVIDER)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return db.scalar(query)


def save_tokens(db: Session, client_id, user_id, provider_uid: str, tokens) -> Connection:
    """Создать или заменить подключение. Права аналитики не выданы полностью: статус needs_action, токены хранятся."""
    granted = set((tokens.scope or "").split())
    full = set(y.SCOPES) <= granted if tokens.scope is not None else True
    conn = get(db, client_id, lock=True)
    if conn is None:
        conn = Connection(client_id=client_id, provider=PROVIDER, created_by=user_id)
        db.add(conn)
    if conn.provider_uid is not None and conn.provider_uid != provider_uid:
        conn.refresh_token_enc = None  # другой Яндекс-аккаунт: прежний refresh-токен чужой
        # и сайт Вебмастера прежнего аккаунта: «подтвержден» относился к нему, в списке нового его может не быть
        db.execute(
            update(Site)
            .where(Site.client_id == client_id)
            .values(webmaster_host_id=None, wm_state=None, wm_method=None, wm_uin=None, wm_fail_reason=None,
                    wm_checked_at=None)
        )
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


class TemporaryError(RuntimeError):
    """Яндекс временно недоступен (сеть, 5xx): статус подключения не меняется, клиента переподключать не просим."""


def access_token(db: Session, conn: Connection, gateway) -> str:
    """Действующий access-токен; просроченный обновляется refresh-токеном под блокировкой строки.

    Отказ по существу (HTTP 400, 401) переводит подключение в needs_action и бросает OAuthError.
    Временный сбой Яндекса бросает TemporaryError без смены статуса.
    """
    if conn.status == "revoked" or conn.access_token_enc is None:
        raise y.OAuthError("Подключение отозвано")
    cid = conn.client_id
    if not _expiring(conn):
        return crypto.decrypt(conn.access_token_enc, cid, PROVIDER, "access")
    # блокировка: параллельный вызов не использует уже обновленный (ротированный) refresh-токен второй раз
    db.refresh(conn, with_for_update=True)
    if conn.status == "revoked" or conn.access_token_enc is None:
        db.rollback()
        raise y.OAuthError("Подключение отозвано")
    if not _expiring(conn):
        token = crypto.decrypt(conn.access_token_enc, cid, PROVIDER, "access")
        db.rollback()
        return token
    if conn.refresh_token_enc is None:
        mark_needs_action(db, conn)
        raise y.OAuthError("Нет refresh-токена")
    try:
        tokens = gateway.refresh(crypto.decrypt(conn.refresh_token_enc, cid, PROVIDER, "refresh"))
    except y.OAuthRejected:
        mark_needs_action(db, conn)
        raise
    except y.OAuthError:
        db.rollback()
        raise TemporaryError from None
    conn.access_token_enc = crypto.encrypt(tokens.access_token, cid, PROVIDER, "access")
    if tokens.refresh_token:
        conn.refresh_token_enc = crypto.encrypt(tokens.refresh_token, cid, PROVIDER, "refresh")
    conn.expires_at = _dt(tokens.expires_at)
    conn.updated_at = now()
    db.commit()
    return tokens.access_token


def _expiring(conn: Connection) -> bool:
    return conn.expires_at is None or _aware(conn.expires_at).timestamp() - time.time() <= REFRESH_MARGIN


def rewrap_all(db: Session) -> tuple[int, int]:
    """После смены ключа (старый в TOKEN_ENC_KEY_PREV): перешифровать токены новым ключом.

    Возвращает (перешифровано полей, нечитаемых полей). Нечитаемые пропускаются и не мешают остальным:
    пока они есть, TOKEN_ENC_KEY_PREV убирать нельзя.
    """
    done = unreadable = 0
    for conn in db.scalars(select(Connection).where(Connection.access_token_enc.is_not(None)).with_for_update()):
        for field, attr in (("access", "access_token_enc"), ("refresh", "refresh_token_enc")):
            blob = getattr(conn, attr)
            if blob is None:
                continue
            try:
                if crypto.needs_rewrap(blob, conn.client_id, PROVIDER, field):
                    plain = crypto.decrypt(blob, conn.client_id, PROVIDER, field)
                    setattr(conn, attr, crypto.encrypt(plain, conn.client_id, PROVIDER, field))
                    done += 1
            except crypto.KeyUnavailable:
                db.rollback()
                raise
            except crypto.CryptoError:
                unreadable += 1
    db.commit()
    return done, unreadable


def mark_needs_action(db: Session, conn: Connection):
    """Условный UPDATE по состоянию в базе, а не по объекту в памяти: отозванное подключение (клиент нажал «Отключить»,
    пока шел запрос к Яндексу) не оживает. Возвращает True, если статус изменен."""
    result = db.execute(
        update(Connection)
        .where(Connection.id == conn.id, Connection.status == "active")
        .values(status="needs_action", updated_at=now())
    )
    db.commit()
    db.refresh(conn)
    return result.rowcount == 1


DISCOVER_INTERVAL = 15  # секунд между поисками счетчиков у одного клиента (квоты Яндекса общие для приложения)


def allow_discover(db: Session, client_id) -> bool:
    """Один поиск в 15 секунд на клиента, счетчик в базе (работает при нескольких процессах)."""
    result = db.execute(
        update(Connection)
        .where(
            Connection.client_id == client_id,
            Connection.provider == PROVIDER,
            (Connection.last_discover_at.is_(None))
            | (Connection.last_discover_at < func.now() - text("interval '%d seconds'" % DISCOVER_INTERVAL)),
        )
        .values(last_discover_at=func.now())
    )
    db.commit()
    return result.rowcount == 1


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
