"""Выбор сообщества для конкретного проекта. Подключение не дает согласия на выпуск."""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from echo_api import auth_service as auth
from echo_api import crypto, support
from echo_api import vk_access as vk
from echo_api import yandex_oauth as oauth
from echo_api.api_routes import Account, Current, account, owner
from echo_api.auth_routes import put_cookie
from echo_api.config import Settings, get_settings
from echo_api.database import get_db
from echo_api.models import Connection, now
from echo_api.publishing import vk_connection as permissions

router = APIRouter(prefix="/api/connections/vk")


@router.get("")
def status(cur: Current = Depends(owner), db: Session = Depends(get_db), settings: Settings = Depends(get_settings)):
    return vk.view(vk.lookup(db, cur.client.id), bool(vk.configuration(settings)))


@router.post("/start")
def start(
    response: Response,
    cur: Current = Depends(owner),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    config = vk.configuration(settings)
    if not config:
        raise HTTPException(503, "vk_not_configured")
    proof = vk.verifier()
    version = vk.version(vk.lookup(db, cur.client.id))
    ref = f"vk|{cur.client.id}|{vk.challenge(proof)}|{version}"
    state, nonce = oauth.make_state(oauth.state_key(), ref, str(cur.session.id), auth.DbNonceStore(db))
    put_cookie(response, vk.COOKIE, nonce + "." + proof, settings, vk.CALLBACK, oauth.STATE_TTL)
    return {"url": vk.start_url(config, state, proof)}


def _finish(request, db, settings, identity):
    user, session = identity.user, identity.session
    config = vk.configuration(settings)
    if not config:
        return False
    if support.active(db, request, user) is not None:
        return False
    query = request.query_params
    nonce, _, proof = request.cookies.get(vk.COOKIE, "").partition(".")
    state = query.get("state", "")
    ref = oauth.check_state(oauth.state_key(), state, nonce, str(session.id), auth.DbNonceStore(db))
    provider, project, expected, version = ref.split("|")
    if (
        provider != "vk"
        or not proof
        or expected != vk.challenge(proof)
        or "error" in query
        or any(len(query.getlist(k)) != 1 or not query[k] for k in ("state", "code", "device_id"))
    ):
        return False
    cid = UUID(project)
    membership = auth.client_for_user(db, user, cid)
    if not membership or membership[1] != "owner":
        return False
    if vk.version(vk.lookup(db, cid)) != version:
        return False
    token, _, ttl = vk.exchange(config, state, query["code"], query["device_id"], proof)
    vk.save(db, cid, user.id, token, ttl, version)
    return True


@router.get("/callback")
def callback(request: Request, identity: Account = Depends(account),
             db: Session = Depends(get_db), settings: Settings = Depends(get_settings)):
    try:
        ok = _finish(request, db, settings, identity)
    except (vk.VkError, oauth.OAuthError, ValueError, IntegrityError, crypto.CryptoError, HTTPException):
        db.rollback()
        ok = False
    response = RedirectResponse(
        settings.app_origin + "/settings?vk=" + ("connected" if ok else "error"),
        status_code=303,
        headers={"Referrer-Policy": "no-referrer"},
    )
    response.delete_cookie(vk.COOKIE, path=vk.CALLBACK)
    return response


def _access(db, cid, settings):
    row = vk.lookup(db, cid)
    if vk.view(row, bool(vk.configuration(settings)))["status"] not in ("choose_group", "connected"):
        raise HTTPException(409, "vk_reconnect")
    try:
        token = crypto.decrypt(row.access_token_enc, cid, vk.PROVIDER, "access")
    except crypto.CryptoError:
        raise HTTPException(503, "vk_unavailable") from None
    return row.access_token_enc, vk.reader(token)


@router.post("/groups")
def groups(cur: Current = Depends(owner), db: Session = Depends(get_db), settings: Settings = Depends(get_settings)):
    _, call = _access(db, cur.client.id, settings)
    report = permissions.list_admin_communities(call)
    if report.state != "ok":
        raise HTTPException(403 if report.state == "access_denied" else 503, "vk_groups_unavailable")
    return {"groups": [{"id": g.id, "name": g.name} for g in report.groups]}


class Selection(BaseModel):
    group_id: int = Field(strict=True, gt=0, lt=2**53)


@router.put("/group")
def select_group(
    body: Selection,
    cur: Current = Depends(owner),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    cid = cur.client.id
    encrypted, call = _access(db, cid, settings)
    role = permissions.check_community(body.group_id, call)
    if role.state != "app_permission_unverified":
        raise HTTPException(503 if role.state == "unavailable" else 403, "vk_admin_required")
    wall = permissions.check_user_wall_permission(call)
    if wall != "granted":
        raise HTTPException(503 if wall == "unavailable" else 403, "vk_wall_required")
    try:
        row = vk.owned_row(db, cid, cur.user.id)
    except vk.VkError:
        raise HTTPException(403, "owner_only") from None
    if not row or row.access_token_enc != encrypted or row.status != "active" or row.expires_at <= now():
        raise HTTPException(409, "vk_reconnect")
    row.provider_uid, row.scopes, row.updated_at = str(body.group_id), "wall", now()
    vk.audit(db, cid, cur.user.id, "vk.selected")
    result = vk.view(row, True)
    db.commit()
    return result


@router.delete("", status_code=204)
def disconnect(cur: Current = Depends(owner), db: Session = Depends(get_db)):
    try:
        row = vk.owned_row(db, cur.client.id, cur.user.id, disconnect=True)
    except vk.VkError:
        raise HTTPException(403, "owner_only") from None
    if row is None:
        row = Connection(client_id=cur.client.id, provider=vk.PROVIDER, created_by=cur.user.id)
        db.add(row)
    if row.status != "revoked":
        row.access_token_enc = row.refresh_token_enc = row.expires_at = None
        row.status, row.provider_uid, row.scopes = "revoked", "", ""
        vk.audit(db, cur.client.id, cur.user.id, "vk.disconnected")
    row.revoked_at = row.updated_at = now()
    db.commit()
    response = Response(status_code=204)
    response.delete_cookie(vk.COOKIE, path=vk.CALLBACK)
    return response
