"""«Ждет решения» в админке (Issue #621; находки A7-01, A9-07 аудита 16.12.2026; решение 150). Раздел «clients».

Список публикаций `unknown`, `failed`, `awaiting` с `needs_human` и статей на правках и с отказом по всем клиентам;
решения человека по публикациям поверх publishing/content (через publishing/attention); выгрузка правок клиента для
автора статей (POST, только super_admin со свежим входом, как выгрузка брифа: комментарий клиента уходит модели вне
России; находки ПДн отсекает attention.revisions_text, но отсутствие находки не доказывает отсутствие ПДн; журнала
копий brief_export у выгрузки нет, отличие записано в решении 150). Решения меняют
очередь публикатора клиента, поэтому только со свежим входом (10 минут, как изменения остальных разделов, ADMIN.md,
правило 5). Журнал клиента: publication_resolved и publication_retry (пишет content); журнал платформы:
publication.decision, publication.retry, publication.revisions_export, без адресов и текстов. Ответы не кэшируются.
"""
import uuid

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import access
from echo_api.admin_routes import Admin, fresh_until, require_admin, require_section, require_super_fresh
from echo_api.database import get_db
from echo_api.models import Client, now
from echo_api.publishing import attention

router = APIRouter(prefix="/api/admin/publications", dependencies=[Depends(require_admin)])
require_clients = require_section("clients")
NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


def require_clients_fresh(admin: Admin = Depends(require_clients)) -> Admin:
    if fresh_until(admin.session) is None:
        raise HTTPException(403, "reauth_required")
    return admin


def reply(body, status: int = 200) -> JSONResponse:
    return JSONResponse(body, status_code=status, headers=NO_STORE)


def _uuid(raw: str):
    try:
        return uuid.UUID(raw)
    except (ValueError, AttributeError, TypeError):
        return None


@router.get("/attention")
def attention_list(admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    return reply({"publications": attention.publications(db), "articles": attention.articles(db),
                  "counts": attention.counts(db), "limit": attention.MAX_ROWS})


class DecisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    outcome: StrictStr = Field(max_length=20)
    url: StrictStr = Field("", max_length=1000)
    confirmed: StrictBool = False


class RetryIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmed: StrictBool = False


def _ids(client_id: str, publication_id: str):
    cid, pid = _uuid(client_id), _uuid(publication_id)
    if cid is None or pid is None:
        raise attention.DecisionError("not_found", 404)
    return cid, pid


@router.post("/{client_id}/{publication_id}/decision")
def decision(client_id: str, publication_id: str, body: DecisionIn, admin: Admin = Depends(require_clients_fresh),
             db: Session = Depends(get_db)):
    try:
        cid, pid = _ids(client_id, publication_id)
        status = attention.decide(db, cid, pid, body.outcome, user_id=admin.user.id, role="admin", now=now(),
                                  url=body.url, confirmed=body.confirmed)
    except attention.DecisionError as e:
        db.rollback()
        return reply({"error": e.code}, e.status)
    access.audit(db, admin.user, "publication.decision", pid, client=str(cid), outcome=body.outcome)
    db.commit()
    return reply({"status": status})


@router.post("/{client_id}/{publication_id}/retry")
def retry(client_id: str, publication_id: str, body: RetryIn, admin: Admin = Depends(require_clients_fresh),
          db: Session = Depends(get_db)):
    try:
        cid, pid = _ids(client_id, publication_id)
        status = attention.retry(db, cid, pid, user_id=admin.user.id, role="admin", now=now(),
                                 confirmed=body.confirmed)
    except attention.DecisionError as e:
        db.rollback()
        return reply({"error": e.code}, e.status)
    access.audit(db, admin.user, "publication.retry", pid, client=str(cid))
    db.commit()
    return reply({"status": status})


@router.post("/{client_id}/revisions.md")
def revisions(client_id: str, admin: Admin = Depends(require_super_fresh), db: Session = Depends(get_db)):
    cid = _uuid(client_id)
    client = db.scalar(select(Client).where(Client.id == cid)) if cid is not None else None
    if client is None:
        return reply({"error": "not_found"}, 404)
    try:
        out = attention.revisions_text(db, client, now())
    except attention.DecisionError as e:
        return reply({"error": e.code}, e.status)
    access.audit(db, admin.user, "publication.revisions_export", client.id, articles=out.articles,
                 withheld=out.withheld)
    db.commit()
    name = "revisions-%s.md" % client.slug
    return Response(out.text.encode("utf-8"), media_type="text/markdown; charset=utf-8",
                    headers={**NO_STORE, "Content-Disposition": 'attachment; filename="%s"' % name})
