"""Панель контрольных вопросов к нейросетям в админке (Issue #658, docs/AI-VISIBILITY.md, 3.1). Раздел «clients».

Черновик по шаблонам брифа или копия утвержденной панели, правка вопросов, варианты названия, домены и конкуренты,
утверждение. Журнал платформы: ai_panel.draft, ai_panel.question, ai_panel.aliases, ai_panel.approve,
ai_panel.discard; только id клиента, версия, ключ вопроса и числа, без текстов вопросов и названий. Моделей и
платных запросов здесь нет: замеры запускает служба замеров (#661, #662), выключенная по умолчанию.
"""
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, StrictBool, StrictStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import access
from echo_api import ai_panel_service as svc
from echo_api import site_baseline as sb
from echo_api.admin_routes import Admin, require_admin, require_section
from echo_api.database import get_db
from echo_api.models import Client

router = APIRouter(prefix="/api/admin/clients", dependencies=[Depends(require_admin)])
require_clients = require_section("clients")
NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


class QuestionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: StrictStr
    kind: StrictStr
    topic: StrictStr | None = None


class QuestionPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: StrictStr | None = None
    kind: StrictStr | None = None
    topic: StrictStr | None = None


class CompetitorIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: StrictStr
    names: list[StrictStr] = []
    domains: list[StrictStr] = []


class AliasesIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    brands: list[StrictStr]
    domains: list[StrictStr]
    competitors: list[CompetitorIn] = []
    transfer_ack: StrictBool | None = None


def _reply(body, status: int = 200) -> JSONResponse:
    return JSONResponse(body, status_code=status, headers=NO_STORE)


def _fail(db: Session, exc: svc.PanelError) -> JSONResponse:
    db.rollback()
    return _reply({"error": exc.code, **{k: v for k, v in exc.extra.items() if v is not None}}, exc.status)


def _client_id(db: Session, raw: str):
    try:
        cid = sb.parse_id(raw)
    except sb.BaselineError:
        return None
    return cid if db.scalar(select(Client.id).where(Client.id == cid)) is not None else None


@router.get("/{client_id}/ai-panel")
def panel_get(client_id: str, admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    cid = _client_id(db, client_id)
    if cid is None:
        return _reply({"error": "not_found"}, 404)
    return _reply(svc.admin_view(db, cid))


@router.post("/{client_id}/ai-panel/draft")
def draft_start(client_id: str, admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    cid = _client_id(db, client_id)
    if cid is None:
        return _reply({"error": "not_found"}, 404)
    try:
        panel = svc.start_draft(db, cid, admin.user.id)
        access.audit(db, admin.user, "ai_panel.draft", object_id=cid, version=panel.version)
        db.commit()
    except svc.PanelError as exc:
        return _fail(db, exc)
    return _reply(svc.admin_view(db, cid), 201)


@router.delete("/{client_id}/ai-panel/draft")
def draft_discard(client_id: str, admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    cid = _client_id(db, client_id)
    if cid is None:
        return _reply({"error": "not_found"}, 404)
    try:
        svc.discard_draft(db, cid)
        access.audit(db, admin.user, "ai_panel.discard", object_id=cid)
        db.commit()
    except svc.PanelError as exc:
        return _fail(db, exc)
    return _reply(svc.admin_view(db, cid))


@router.post("/{client_id}/ai-panel/draft/questions")
def question_add(client_id: str, body: QuestionIn, admin: Admin = Depends(require_clients),
                 db: Session = Depends(get_db)):
    cid = _client_id(db, client_id)
    if cid is None:
        return _reply({"error": "not_found"}, 404)
    try:
        row = svc.add_question(db, cid, body.text, body.kind, body.topic)
        access.audit(db, admin.user, "ai_panel.question", object_id=cid, key=row.question_key, op="add")
        db.commit()
    except svc.PanelError as exc:
        return _fail(db, exc)
    return _reply(svc.admin_view(db, cid), 201)


@router.put("/{client_id}/ai-panel/draft/questions/{key}")
def question_edit(client_id: str, key: str, body: QuestionPatch, admin: Admin = Depends(require_clients),
                  db: Session = Depends(get_db)):
    cid = _client_id(db, client_id)
    if cid is None:
        return _reply({"error": "not_found"}, 404)
    patch = {"topic": body.topic} if "topic" in body.model_fields_set else {}
    try:
        svc.edit_question(db, cid, key, text=body.text, kind=body.kind, **patch)
        access.audit(db, admin.user, "ai_panel.question", object_id=cid, key=key, op="edit")
        db.commit()
    except svc.PanelError as exc:
        return _fail(db, exc)
    return _reply(svc.admin_view(db, cid))


@router.delete("/{client_id}/ai-panel/draft/questions/{key}")
def question_remove(client_id: str, key: str, admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    cid = _client_id(db, client_id)
    if cid is None:
        return _reply({"error": "not_found"}, 404)
    try:
        svc.remove_question(db, cid, key)
        access.audit(db, admin.user, "ai_panel.question", object_id=cid, key=key, op="remove")
        db.commit()
    except svc.PanelError as exc:
        return _fail(db, exc)
    return _reply(svc.admin_view(db, cid))


@router.put("/{client_id}/ai-panel/draft/aliases")
def aliases_set(client_id: str, body: AliasesIn, admin: Admin = Depends(require_clients),
                db: Session = Depends(get_db)):
    if body.transfer_ack is not None and admin.user.platform_role != "super_admin":
        # отметка открывает вопросы с именем человека во внешние системы (#16): только суперадмин
        return _reply({"error": "super_admin_only"}, 403)
    cid = _client_id(db, client_id)
    if cid is None:
        return _reply({"error": "not_found"}, 404)
    try:
        svc.set_aliases(db, cid, list(body.brands), list(body.domains),
                        [c.model_dump() for c in body.competitors], body.transfer_ack)
        access.audit(db, admin.user, "ai_panel.aliases", object_id=cid, brands=len(body.brands),
                     domains=len(body.domains), competitors=len(body.competitors), transfer_ack=body.transfer_ack)
        db.commit()
    except svc.PanelError as exc:
        return _fail(db, exc)
    return _reply(svc.admin_view(db, cid))


@router.post("/{client_id}/ai-panel/draft/approve")
def draft_approve(client_id: str, admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    cid = _client_id(db, client_id)
    if cid is None:
        return _reply({"error": "not_found"}, 404)
    try:
        panel = svc.approve(db, cid, admin.user.id)
        access.audit(db, admin.user, "ai_panel.approve", object_id=cid, version=panel.version)
        db.commit()
    except svc.PanelError as exc:
        return _fail(db, exc)
    return _reply(svc.admin_view(db, cid))
