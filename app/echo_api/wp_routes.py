"""Доступ к сайту клиента на WordPress в кабинете (решение 76): /api/connections/wordpress.

Клиент берется из сессии (api_routes.current), менять доступ может только владелец клиента; режим «поддержка»
только читает. Пароль приложения приходит в теле запроса, проверяется на сайте и сохраняется зашифрованным;
в ответы, журналы и сообщения об ошибках он не попадает.
"""
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from echo_api import crypto
from echo_api import wp_credentials as wpc
from echo_api.api_routes import Current, current, owner
from echo_api.database import get_db
from echo_api.publishing.wordpress import WordPressCredentials

router = APIRouter(prefix="/api/connections/wordpress")


def _error(code: str, status: int = 422):
    headers = {"Retry-After": str(wpc.CHECK_INTERVAL)} if code in ("rate_limited", "busy") else None
    return JSONResponse({"error": code}, status_code=status, headers=headers)


class AccessBody(BaseModel):
    # repr=False: тело запроса с паролем не печатается в отладочных выводах pydantic
    username: str = Field(max_length=60)
    app_password: str = Field(max_length=64, repr=False)
    path: str = Field(default="", max_length=100)


@router.get("")
def get_access(cur: Current = Depends(current), db: Session = Depends(get_db)):
    return wpc.view(wpc.get(db, cur.client.id))


@router.put("")
def put_access(body: AccessBody, cur: Current = Depends(owner), db: Session = Depends(get_db),
               checker: wpc.Checker = Depends(wpc.get_checker)):
    """Проверить доступ на сайте и сохранить. Непроверенный доступ не сохраняется, прежний остается как был."""
    try:
        username = wpc.normalize_username(body.username)
        password = wpc.normalize_password(body.app_password)  # основной пароль никуда не отправляется
    except wpc.InputError as e:
        return _error(e.code)
    site = wpc.site_of(db, cur.client.id)
    if site is None:
        return _error("no_site", 409)
    try:
        url = wpc.wp_url(site.url, body.path)
    except wpc.InputError as e:
        return _error(e.code)
    if not wpc.allow_call(db, cur.client.id):
        return _error("rate_limited", 429)
    try:
        result = checker.check(WordPressCredentials(url, username, password))
    except wpc.Busy:
        return _error("busy", 503)
    if result.problem is not None:
        return _error(result.problem)
    try:  # сайт могли сменить, пока шла проверка: сохраняется только доступ к текущему сайту (сверка под блокировкой)
        row = wpc.save(db, cur.client.id, cur.user.id, url, username, password, result)
    except wpc.SiteChanged:
        return _error("site_changed", 409)
    return wpc.view(row)


@router.post("/check")
def check_access(cur: Current = Depends(owner), db: Session = Depends(get_db),
                 checker: wpc.Checker = Depends(wpc.get_checker)):
    """Проверить сохраненный доступ заново (клиент поменял роль, включил пароли приложений и т.п.)."""
    row = wpc.get(db, cur.client.id)
    if row is None or row.status == "revoked":
        return _error("not_connected", 409)
    if not wpc.allow_call(db, cur.client.id):
        return _error("rate_limited", 429)
    db.refresh(row)
    if row.status == "revoked":
        return _error("not_connected", 409)
    used = row.app_password_enc
    try:
        creds = wpc.credentials(row)
    except crypto.KeyUnavailable:
        raise
    except crypto.CryptoError:
        return _error("reconnect_needed", 409)
    try:
        result = checker.check(creds)
    except wpc.Busy:
        return _error("busy", 503)
    return wpc.view(wpc.record_check(db, row, used, result, cur.user.id))


@router.delete("")
def delete_access(cur: Current = Depends(owner), db: Session = Depends(get_db),
                  checker: wpc.Checker = Depends(wpc.get_checker)):
    """Отключить: стереть пароль у нас (всегда), затем попытаться удалить пароль приложения на сайте.
    Отзыв на сайте не ограничивается частотой проверок: отключение не должно ждать."""
    erased = wpc.revoke(db, cur.client.id, cur.user.id)
    if erased is None:
        return _error("not_connected", 409)
    creds, uuid = erased
    remote = False
    if creds is not None:
        try:
            remote = checker.revoke(creds, uuid)
        except Exception:  # noqa: BLE001 - у нас доступ уже стерт; сбой отзыва на сайте значит «отзовите сами»
            remote = False
    return {"remote_revoked": remote}
