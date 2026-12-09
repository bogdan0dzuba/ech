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
    conn.reason = None if full else "scopes_missing"
    conn.revoked_at = None
    conn.updated_at = conn.refreshed_at = now()
    # новое подключение: прежние итоги проверки и отметка оповещения к нему не относятся (новый сбой должен прийти нам)
    conn.check_failures, conn.checked_at, conn.check_result, conn.alert_kind = 0, None, None, None
    db.commit()
    return conn


def _dt(ts):
    from datetime import UTC, datetime

    return datetime.fromtimestamp(ts, UTC)


def _aware(value):
    return value if value.tzinfo else value.replace(tzinfo=now().tzinfo)


class TemporaryError(RuntimeError):
    """Яндекс временно недоступен (сеть, 5xx) или отказал нашему приложению (app=True: секрет, модерация):
    статус подключения не меняется, клиента переподключать не просим."""

    def __init__(self, app: bool = False):
        super().__init__("app_rejected" if app else "unavailable")
        self.app = app


def access_token(db: Session, conn: Connection, gateway) -> str:
    return access(db, conn, gateway)[0]


def access(db: Session, conn: Connection, gateway) -> tuple[str, bytes]:
    """Действующий access-токен и его шифртекст; просроченный обновляется refresh-токеном под блокировкой строки.

    Шифртекст нужен, чтобы при отказе Яндекса пометить мертвым именно этот токен (mark_needs_action(used=...)):
    после rollback объект перечитывается из базы и уже может держать новый токен другого процесса.
    Отказ по существу (invalid_grant) переводит подключение в needs_action и бросает OAuthRejected.
    Временный сбой Яндекса или отказ нашему приложению бросает TemporaryError без смены статуса.
    """
    blob = conn.access_token_enc
    if conn.status == "revoked" or blob is None:
        raise y.OAuthError("Подключение отозвано")
    if not _expiring(conn):
        return crypto.decrypt(blob, conn.client_id, PROVIDER, "access"), blob
    return refresh(db, conn, gateway, lambda c: _expiring(c))


def refresh(db: Session, conn: Connection, gateway, needed, mark_rejected: bool = True) -> tuple[str, bytes]:
    """Обновить токены, если needed(строка) истинно для строки, перечитанной под блокировкой.
    Вернуть (токен, шифртекст).

    Блокировка: параллельный вызов не использует уже обновленный (ротированный) refresh-токен второй раз, а условие
    проверяется по свежей строке: если другой процесс уже обновил токен, второй берет его, а не тратит refresh.
    mark_rejected=False: отказ в обновлении только бросает OAuthRejected, статус решает вызывающий (плановое
    обновление еще рабочего токена: прошлый ответ Яндекса мог потеряться, а access-токен жив).
    """
    cid = conn.client_id
    db.refresh(conn, with_for_update=True)
    if conn.status == "revoked" or conn.access_token_enc is None:
        db.rollback()
        raise y.OAuthError("Подключение отозвано")
    try:
        current = conn.access_token_enc
        if not needed(conn):
            token = crypto.decrypt(current, cid, PROVIDER, "access")
            db.rollback()
            return token, current
        if conn.refresh_token_enc is None:
            if mark_rejected:
                mark_needs_action(db, conn, "no_refresh_token", used=current)
            else:
                db.rollback()
            raise y.OAuthRejected("Нет refresh-токена")
        old_refresh = crypto.decrypt(conn.refresh_token_enc, cid, PROVIDER, "refresh")
    except crypto.CryptoError:
        db.rollback()
        raise
    try:
        tokens = gateway.refresh(old_refresh)
    except y.OAuthRejected as e:
        if not mark_rejected:
            db.rollback()
        elif isinstance(e, y.ScopesMissing):
            mark_needs_action(db, conn, "scopes_missing", used=current)
        else:
            mark_needs_action(db, conn, "refresh_rejected", used=current)
        raise
    except y.AppRejected:
        db.rollback()
        raise TemporaryError(app=True) from None
    except y.OAuthError:
        db.rollback()
        raise TemporaryError from None
    blob = crypto.encrypt(tokens.access_token, cid, PROVIDER, "access")
    conn.access_token_enc = blob
    if tokens.refresh_token:
        conn.refresh_token_enc = crypto.encrypt(tokens.refresh_token, cid, PROVIDER, "refresh")
    conn.expires_at = _dt(tokens.expires_at)
    conn.updated_at = conn.refreshed_at = now()
    if tokens.scope is not None and not set(y.SCOPES) <= set(tokens.scope.split()) and conn.status == "active":
        # права урезаны: новые токены сохраняем (старый refresh-токен мог стать недействительным), клиента просим
        # подключиться заново; строка под блокировкой и перечитана, поэтому запись по объекту здесь безопасна
        conn.status, conn.reason = "needs_action", "scopes_missing"
        conn.scopes = " ".join(sorted(set(tokens.scope.split())))
    db.commit()
    return tokens.access_token, blob


def _expiring(conn: Connection, margin: float = REFRESH_MARGIN) -> bool:
    return conn.expires_at is None or _aware(conn.expires_at).timestamp() - time.time() <= margin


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


REASONS = ("scopes_missing", "refresh_rejected", "no_refresh_token", "api_rejected")


def mark_needs_action(db: Session, conn: Connection, reason: str = "api_rejected", *, used: bytes):
    """Условный UPDATE по состоянию в базе, а не по объекту в памяти. Возвращает True, если статус изменен.

    - только активная строка: отозванное подключение (клиент нажал «Отключить», пока шел запрос к Яндексу) не оживает;
    - только если в строке все еще тот access-токен, который отверг Яндекс (used, шифртекст из access() или refresh(),
      а не из объекта: объект после rollback перечитывается): если за это время клиент подключился заново или другой
      процесс обновил токен, свежий токен не помечается мертвым.
    """
    if reason not in REASONS or not isinstance(used, bytes):
        raise ValueError(reason)
    result = db.execute(
        update(Connection)
        .where(Connection.id == conn.id, Connection.status == "active", Connection.access_token_enc == used)
        .values(status="needs_action", reason=reason, updated_at=now())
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
    """Стереть токены у нас. У Яндекса клиент отзывает доступ в настройках Яндекс ID (инструкция в кабинете).

    Один UPDATE по строке в базе, а не запись устаревшего объекта: если строку держит обновление токена, отзыв ждет
    блокировку и стирает уже новые токены (поле, совпавшее со старым значением в памяти, не пропускается)."""
    result = db.execute(
        update(Connection)
        .where(Connection.client_id == client_id, Connection.provider == PROVIDER, Connection.status != "revoked")
        .values(
            access_token_enc=None, refresh_token_enc=None, expires_at=None, status="revoked", reason=None,
            revoked_at=now(), updated_at=now(), alert_kind=None, check_failures=0,
        )
    )
    db.commit()
    return result.rowcount == 1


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
            "reason": conn.reason if conn.status == "needs_action" else None,  # null = нет данных или не нужно
            "checked_at": _aware(conn.checked_at).isoformat() if conn.checked_at else None,
        }
    ]
