"""Подключение Тильды у клиента в админке (Issue #807, docs/TILDA-PUBLISHER.md). Раздел «clients».

Админ Echo AI задает номер проекта Тильды и адрес потока в ее админке после проверки, что наша учетка соавтора
видит проект клиента (вход на сервере, docs/TILDA-LOGIN.md). Клиент их не видит и не меняет. Статьи уходят в поток,
только когда клиент ответил «В разделе моего сайта» (публичный адрес блога) и на сервере настроена учетка Тильды.
Ответ о «готово» не обещает публикацию: он говорит, чего не хватает у клиента, а настройку сервера (учетка, сессия,
Chromium) эти маршруты не видят. Журнал платформы: tilda.connect и tilda.disconnect (id клиента и флаги, без адреса).
Ответы не кэшируются.
"""
import uuid
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from echo_api import access, repo_access
from echo_api.admin_routes import Admin, require_admin, require_section
from echo_api.database import get_db
from echo_api.models import Site, now
from echo_api.publishers.tilda_config import TildaConfigError, check_project
from echo_api.publishing.content import lock_client
from echo_api.publishing.live import tilda_reason

router = APIRouter(prefix="/api/admin/clients", dependencies=[Depends(require_admin)])
require_clients = require_section("clients")
NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


class TildaIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: str = Field(max_length=12)
    feed_url: str = Field(max_length=300)


def reply(body, status: int = 200) -> JSONResponse:
    return JSONResponse(body, status_code=status, headers=NO_STORE)


def _site(db: Session, raw: str):
    try:
        cid = uuid.UUID(raw)
    except (ValueError, AttributeError, TypeError):
        return None, None
    site = db.scalar(select(Site).where(Site.client_id == cid))
    return cid, site


_MISSING = {"engine_changed": "engine", "place_unknown": "place", "place_conflict": "place",
            "needs_attention": "repo", "server_pending": "server"}


def view(db: Session, cid, site: Site) -> dict:
    """Что известно о подключении и чего не хватает. `blocker`: та же причина, что видит кабинет клиента
    (`live.tilda_reason`: engine_changed, place_unknown, place_conflict, needs_attention, server_pending или null).
    `missing`: engine (движок сайта не Тильда), place (клиент не ответил «В разделе моего сайта»), repo (подключен
    доступ к репозиторию сайта), server (не
    включен ECHO_TILDA_SERVER, учетка Тильды на сервере не объявлена)."""
    connected = site.tilda_project_id is not None
    blocker = tilda_reason(site, repo_access.state(db, cid)) if connected else None
    missing = [_MISSING[blocker]] if blocker in _MISSING else []
    return {"connected": connected, "project_id": site.tilda_project_id, "feed_url": site.tilda_feed_url,
            "engine": site.engine, "blog_place": site.blog_place, "blog_url": site.blog_url,
            "blocker": blocker, "missing": missing}


@router.get("/{client_id}/tilda")
def tilda_get(client_id: str, admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    cid, site = _site(db, client_id)
    if site is None:
        return reply({"error": "not_found"}, 404)
    return reply(view(db, cid, site))


@router.put("/{client_id}/tilda")
def tilda_put(client_id: str, body: TildaIn, admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    cid, site = _site(db, client_id)
    if site is None:
        return reply({"error": "not_found"}, 404)
    try:
        check_project(body.project_id, body.feed_url)
        if urlsplit(body.feed_url).scheme != "https":  # 127.0.0.1 нужен макету браузерных тестов, не боевому адресу
            raise TildaConfigError("только https")
    except (TildaConfigError, ValueError):  # ValueError: порт вне диапазона и скобки в адресе (находка Н1 Issue 280)
        return reply({"error": "bad_tilda"}, 422)
    lock_client(db, cid)
    db.refresh(site)
    other = db.scalar(select(Site.client_id).where(Site.tilda_project_id == body.project_id, Site.client_id != cid))
    if other is not None:  # один проект Тильды у одного клиента: иначе статьи клиента Б ушли бы в блог клиента А
        db.rollback()
        return reply({"error": "project_taken"}, 409)
    site.tilda_project_id, site.tilda_feed_url, site.updated_at = body.project_id, body.feed_url, now()
    access.audit(db, admin.user, "tilda.connect", object_id=cid, missing=view(db, cid, site)["missing"])
    try:
        db.commit()
    except IntegrityError:  # гонка с другим клиентом: уникальный индекс проекта
        db.rollback()
        return reply({"error": "project_taken"}, 409)
    return reply(view(db, cid, site))


@router.delete("/{client_id}/tilda")
def tilda_delete(client_id: str, admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    cid, site = _site(db, client_id)
    if site is None:
        return reply({"error": "not_found"}, 404)
    lock_client(db, cid)
    db.refresh(site)
    had = site.tilda_project_id is not None
    site.tilda_project_id, site.tilda_feed_url, site.updated_at = None, None, now()
    access.audit(db, admin.user, "tilda.disconnect", object_id=cid, had=had)
    db.commit()
    return reply(view(db, cid, site))
