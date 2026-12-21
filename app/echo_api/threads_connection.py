"""Подключение Threads проекта. Токены хранятся отдельно от аналитики."""
import http.client
import json
import os
import re
from datetime import UTC
from urllib.parse import urlencode

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import crypto
from echo_api.models import AuditLog, Client, Connection, DeletionRequest, Membership, now
from echo_api.threads_oauth import ThreadsOAuthError

PROVIDER = "threads"
SCOPES = frozenset(("threads_basic", "threads_content_publish"))


def configuration(settings):
    """Неполная или неверная настройка оставляет подключение выключенным."""
    app_id = os.getenv("THREADS_APP_ID", "")
    secret = os.getenv("THREADS_APP_SECRET", "")
    uri = settings.api_origin + "/api/connections/threads/callback"
    from echo_api.threads_oauth import _redirect

    try:
        _redirect(uri)
        crypto.derive("threads-oauth")
        from echo_api.yandex_oauth import state_key

        state_key()
    except (ValueError, RuntimeError):
        return None
    if not re.fullmatch(r"[0-9]+", app_id) or not secret:
        return None
    return app_id, secret, uri


def graph_get(path, params):
    """Только фиксированный хост. URL с секретами не передается журналу HTTP-клиента."""
    conn = http.client.HTTPSConnection("graph.threads.com", timeout=20)
    try:
        conn.request("GET", path + "?" + urlencode(params))
        response = conn.getresponse()
        raw = response.read(65537)
        if len(raw) > 65536:
            raise ValueError()
        return response.status, json.loads(raw)
    except Exception:  # noqa: BLE001 - исключение может содержать URL
        raise ThreadsOAuthError("запрос Threads не подтвержден") from None
    finally:
        conn.close()


def long_token(short, secret):
    status, data = graph_get("/access_token", {
        "grant_type": "th_exchange_token", "client_secret": secret, "access_token": short,
    })
    token, ttl = data.get("access_token"), data.get("expires_in")
    if status != 200 or not isinstance(token, str) or not token or type(ttl) is not int or not 0 < ttl <= 315360000:
        raise ThreadsOAuthError("обмен токена Threads не подтвержден")
    return token, ttl


def verify_token(token, app_id, secret, uid):
    status, data = graph_get("/v1.0/debug_token", {
        "access_token": f"TH|{app_id}|{secret}", "input_token": token,
    })
    info = data.get("data", {})
    scopes = info.get("scopes")
    if (status != 200 or info.get("is_valid") is not True or info.get("type") != "USER"
            or str(info.get("user_id", "")) != uid or not isinstance(scopes, list)
            or not SCOPES.issubset(scopes)):
        raise ThreadsOAuthError("права Threads не подтверждены")
    return info


def get(db: Session, client_id, lock=False):
    stmt = select(Connection).where(Connection.client_id == client_id, Connection.provider == PROVIDER)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    return db.scalar(stmt)


def view(db, client_id, available):
    row = get(db, client_id)
    status = "disconnected"
    if row and row.status != "revoked":
        expiry = row.expires_at
        if expiry and expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=UTC)
        status = ("connected" if row.status == "active" and row.access_token_enc and expiry
                  and expiry > now() else "needs_action")
    return {"available": available, "connected": status == "connected", "status": status, "username": None}


def _audit(db, client_id, user_id, action):
    db.add(AuditLog(client_id=client_id, actor_user_id=user_id, actor_role="client", action=action, detail={}))


def version(db, client_id):
    row = get(db, client_id)
    return row.updated_at.isoformat() if row else "none"


def guard(db, client_id, user_id, allow_deleting=False):
    client = db.scalar(select(Client).where(Client.id == client_id).with_for_update()
                       .execution_options(populate_existing=True))
    role = db.scalar(select(Membership.role).where(
        Membership.client_id == client_id, Membership.user_id == user_id
    ).with_for_update())
    if client is None or client.status == "deleted" or role != "owner":
        raise ThreadsOAuthError("права владельца изменились")
    if not allow_deleting and db.scalar(select(DeletionRequest.id).where(
        DeletionRequest.client_id == client_id, DeletionRequest.status.in_(("new", "approved"))
    ).limit(1)) is not None:
        raise ThreadsOAuthError("удаление клиента начато")


def save(db, client_id, user_id, uid, token, ttl, expected_version=None):
    # Блокировка клиента защищает также первое создание строки от гонки.
    guard(db, client_id, user_id)
    row = get(db, client_id, lock=True)
    if expected_version is not None and version(db, client_id) != expected_version:
        raise ThreadsOAuthError("подключение изменилось")
    if row is None:
        row = Connection(client_id=client_id, provider=PROVIDER, created_by=user_id)
        db.add(row)
    row.provider_uid = uid
    row.scopes = " ".join(sorted(SCOPES))
    row.access_token_enc = crypto.encrypt(token, client_id, PROVIDER, "access")
    row.refresh_token_enc = None
    from datetime import timedelta

    row.expires_at = now() + timedelta(seconds=ttl)
    row.status, row.reason, row.revoked_at = "active", None, None
    row.updated_at = row.refreshed_at = now()
    row.checked_at = row.check_result = row.alert_kind = None
    row.check_failures = 0
    _audit(db, client_id, user_id, "threads.connect")
    db.commit()


def disconnect(db, client_id, user_id):
    guard(db, client_id, user_id, allow_deleting=True)
    row = get(db, client_id, lock=True)
    if row is None:
        row = Connection(client_id=client_id, provider=PROVIDER, provider_uid="", scopes="", created_by=user_id)
        db.add(row)
    row.access_token_enc = row.refresh_token_enc = row.expires_at = None
    row.status, row.reason, row.revoked_at, row.updated_at = "revoked", None, now(), now()
    row.check_result = row.alert_kind = None
    row.check_failures = 0
    _audit(db, client_id, user_id, "threads.disconnect")
    db.commit()
