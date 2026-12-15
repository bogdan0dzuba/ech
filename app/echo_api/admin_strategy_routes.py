"""Стратегия продвижения в админке (Issue #452, docs/STRATEGY.md): набор тем сайта клиента и потолок статей в месяц.
Раздел «clients». Журнал платформы: strategy.topics_import, strategy.month; только id, число тем и хеш, без текста тем.

Набор тем загружает только админ: клиент не может положить в свой план непроверенный текст. Набор проверяется целиком
(strategy.validate_topic_set), неверное поле отклоняет весь набор с кодом, номером темы и полем.
"""
import json

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, StrictInt
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import access
from echo_api import site_baseline as sb
from echo_api import strategy as st
from echo_api import strategy_service as svc
from echo_api.admin_routes import Admin, require_admin, require_section
from echo_api.database import get_db
from echo_api.models import Client

router = APIRouter(prefix="/api/admin/clients", dependencies=[Depends(require_admin)])
require_clients = require_section("clients")
NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


class MonthIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    month_articles: StrictInt | None = None


def _reply(body, status: int = 200) -> JSONResponse:
    return JSONResponse(body, status_code=status, headers=NO_STORE)


def _client_id(db: Session, raw: str):
    try:
        cid = sb.parse_id(raw)
    except sb.BaselineError:
        return None
    return cid if db.scalar(select(Client.id).where(Client.id == cid)) is not None else None


def _view(db: Session, cid) -> dict:
    out = svc.topic_set_view(db, cid)
    out["month_articles"] = db.scalar(select(Client.strategy_month_articles).where(Client.id == cid))
    out["brief_sha"] = svc.cloud_brief_sha(db, cid)
    return out


@router.get("/{client_id}/strategy-topics")
def topics_get(client_id: str, admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    cid = _client_id(db, client_id)
    if cid is None:
        return _reply({"error": "not_found"}, 404)
    return _reply(_view(db, cid))


@router.post("/{client_id}/strategy-topics")
async def topics_import(client_id: str, request: Request, admin: Admin = Depends(require_clients),
                        db: Session = Depends(get_db)):
    raw = await request.body()
    if len(raw) > st.MAX_BYTES * 2:
        return _reply({"error": "too_large"}, 413)
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):  # глубокая вложенность [[[...]]]: 422, а не 500 (приемка PR 465, З2)
        return _reply({"error": "bad_body"}, 422)
    cid = _client_id(db, client_id)
    if cid is None:
        return _reply({"error": "not_found"}, 404)
    try:
        ts = svc.import_topic_set(db, cid, admin.user, body)
        access.audit(db, admin.user, "strategy.topics_import", object_id=cid, topics=len(ts.topics), sha256=ts.sha256)
        db.commit()
    except svc.StrategyError as exc:
        db.rollback()
        return _reply({"error": exc.code, **{k: v for k, v in exc.extra.items() if v is not None}}, exc.status)
    return _reply(_view(db, cid), 201)


@router.put("/{client_id}/strategy-month")
def month_set(client_id: str, body: MonthIn, admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    cid = _client_id(db, client_id)
    if cid is None:
        return _reply({"error": "not_found"}, 404)
    try:
        svc.set_month(db, cid, body.month_articles)
        access.audit(db, admin.user, "strategy.month", object_id=cid, value=body.month_articles)
        db.commit()
    except svc.StrategyError as exc:
        db.rollback()
        return _reply({"error": exc.code}, exc.status)
    return _reply(_view(db, cid))
