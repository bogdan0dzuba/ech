"""VK ID: разовый код и чтение прав. Транспорт никогда не публикует записи."""

import base64
import hashlib
import hmac
import os
import re
import secrets
from datetime import timedelta
from urllib.parse import urlencode, urlsplit

import httpx
from sqlalchemy import select

from echo_api import connections, crypto
from echo_api.models import AuditLog, Client, Connection, DeletionRequest, Membership, now

CALLBACK = "/api/connections/vk/callback"
PROVIDER = "vk_wall"
COOKIE = "echo_vk_flow"


class VkError(Exception):
    """Ответ сервиса и реквизиты не входят в ошибку."""


def configuration(settings):
    app_id = os.getenv("ECHO_VK_APP_ID", "")
    parsed = urlsplit(settings.api_origin)
    if (
        not re.fullmatch(r"[1-9][0-9]{0,18}", app_id)
        or parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.path
        or parsed.query
        or parsed.fragment
    ):
        return None
    return app_id, settings.api_origin + CALLBACK


def verifier():
    return secrets.token_urlsafe(48)


def challenge(value):
    digest = hashlib.sha256(value.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def start_url(config, state, proof):
    app_id, uri = config
    return "https://id.vk.com/authorize?" + urlencode(
        {
            "client_id": app_id,
            "redirect_uri": uri,
            "response_type": "code",
            "state": state,
            "scope": "groups wall",
            "code_challenge": challenge(proof),
            "code_challenge_method": "S256",
        }
    )


def _post(url, data):
    try:
        with httpx.Client(timeout=8, follow_redirects=False, trust_env=False) as client:
            response = client.post(url, data=data)
            if response.status_code == 200:
                result = response.json()
                if isinstance(result, dict):
                    return result
    except (ValueError, httpx.HTTPError):
        pass
    raise VkError()


def exchange(config, state, code, device, proof):
    app_id, uri = config
    data = _post(
        "https://id.vk.com/oauth2/auth",
        {
            "client_id": app_id,
            "redirect_uri": uri,
            "grant_type": "authorization_code",
            "state": state,
            "code": code,
            "device_id": device,
            "code_verifier": proof,
        },
    )
    token, uid, ttl = data.get("access_token"), str(data.get("user_id")), data.get("expires_in")
    reply_state = data.get("state")
    if (
        "error" in data
        or not isinstance(reply_state, str)
        or not hmac.compare_digest(reply_state.encode(), state.encode())
        or not re.fullmatch(r"[1-9][0-9]{0,18}", uid)
        or not isinstance(token, str)
        or not token.strip()
        or type(ttl) is not int
        or not 0 < ttl <= 366 * 86400
    ):
        raise VkError()
    return token, uid, ttl


def reader(token):
    def call(method, params):
        if method not in ("groups.get", "groups.getById", "account.getAppPermissions"):
            raise VkError()
        return _post("https://api.vk.com/method/" + method, {**params, "access_token": token, "v": "5.199"})

    return call


def lookup(db, cid, lock=False):
    return connections.get(db, cid, lock=lock, provider=PROVIDER)


def view(row, enabled):
    group_id, status = None, "disconnected"
    if row is not None and row.status != "revoked":
        if (
            not enabled
            or row.status != "active"
            or not row.access_token_enc
            or not row.expires_at
            or row.expires_at <= now()
        ):
            status = "needs_action"
        elif row.provider_uid:
            status, group_id = "connected", int(row.provider_uid)
        else:
            status = "choose_group"
    return {"available": enabled, "status": status, "group_id": group_id, "can_publish": False}


def audit(db, cid, user_id, action):
    db.add(AuditLog(client_id=cid, actor_user_id=user_id, actor_role="client", action=action, detail={}))


def version(row):
    return "none" if row is None else challenge(f"{row.id}|{row.updated_at.isoformat()}")


def owned_row(db, cid, user_id, *, disconnect=False):
    # Блокировка клиента сериализует также первый вход с отключением без существующей строки.
    db.execute(select(Client.id).where(Client.id == cid).with_for_update())
    role = db.scalar(select(Membership.role).where(
        Membership.client_id == cid, Membership.user_id == user_id
    ).with_for_update())
    deleting = db.scalar(select(DeletionRequest.id).where(
        DeletionRequest.client_id == cid, DeletionRequest.status.in_(("new", "approved"))
    ).limit(1))
    if role != "owner" or (deleting and not disconnect):
        raise VkError()
    return lookup(db, cid, lock=True)


def save(db, cid, user_id, token, ttl, expected):
    row = owned_row(db, cid, user_id)
    if version(row) != expected:
        raise VkError()
    if row is None:
        row = Connection(client_id=cid, provider=PROVIDER)
        db.add(row)
    # provider_uid — выбранная стена. Новое разрешение не наследует прежний выбор.
    row.provider_uid, row.scopes = "", ""
    row.access_token_enc = crypto.encrypt(token, cid, PROVIDER, "access")
    row.refresh_token_enc = row.revoked_at = row.reason = None
    row.status, row.created_by = "active", user_id
    row.expires_at, row.updated_at = now() + timedelta(seconds=ttl), now()
    audit(db, cid, user_id, "vk.authorized")
    db.commit()
