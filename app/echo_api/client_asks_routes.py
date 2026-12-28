"""«Что отправить клиенту» в разделе «Клиенты» (client_asks). Смотреть и скачивать может тот, кому открыт раздел;
отправлять в Telegram и видеть группы только владелец проекта, как и отчет (решение 1601)."""
import re
from typing import Annotated
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StrictStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import client_asks, client_asks_send
from echo_api.admin_routes import Admin, get_notify_transport, require_admin, require_section
from echo_api.database import get_db
from echo_api.models import Client, Membership, now
from echo_api.notify import bot as bot_mod
from echo_api.site_report import SendError

router = APIRouter(prefix="/api/admin/clients/{client_id}/asks", dependencies=[Depends(require_admin)])
require_clients = require_section("clients")
NO_STORE = {"Cache-Control": "no-store"}
MAX_CODES = len(client_asks.ORDER)
Code = Annotated[StrictStr, Field(max_length=32)]


def _client(db: Session, client_id: UUID) -> Client:
    client = db.get(Client, client_id)
    if client is None or client.status == "deleted":
        raise HTTPException(404, "not_found")
    return client


def _owns(db: Session, user, client_id) -> bool:
    return db.scalar(select(Membership.user_id).where(
        Membership.user_id == user.id, Membership.client_id == client_id, Membership.role == "owner")) is not None


@router.get("")
def get_asks(client_id: UUID, admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    client = _client(db, client_id)
    owner = _owns(db, admin.user, client.id)
    return JSONResponse({**client_asks.view(db, client.id), "can_send": owner,
                         "bot": owner and bot_mod.bot_username(db) is not None,
                         "groups": client_asks_send.groups(db, client.id) if owner else []}, headers=NO_STORE)


@router.get(".pdf")
def get_asks_pdf(client_id: UUID, version: str = Query(max_length=32), codes: list[str] = Query(max_length=MAX_CODES),
                 _: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    client = _client(db, client_id)
    try:
        site, asks = client_asks.pick(db, client.id, codes, version, now())
    except client_asks.Changed:
        raise HTTPException(409, "asks_changed") from None
    name = quote("Что нужно от вас, %s.pdf" % re.sub(r"[^\w.-]", "", site))
    return Response(client_asks.pdf(site, asks), media_type="application/pdf", headers={
        **NO_STORE, "Content-Disposition": "attachment; filename=\"echo-ai.pdf\"; filename*=UTF-8''" + name})


class SendAsks(BaseModel):
    chat_id: UUID
    codes: list[Code] = Field(min_length=1, max_length=MAX_CODES)
    version: StrictStr = Field(max_length=32)


@router.post("/telegram")
def send_asks(client_id: UUID, body: SendAsks, admin: Admin = Depends(require_clients), db: Session = Depends(get_db),
              transport=Depends(get_notify_transport)):
    client = _client(db, client_id)
    if not _owns(db, admin.user, client.id):
        raise HTTPException(403, "owner_only")
    try:
        done = client_asks_send.send(db, client.id, admin.user, body.chat_id, body.codes, body.version, now(),
                                     transport)
    except SendError as e:
        db.rollback()
        raise HTTPException({"not_found": 404, "telegram_unavailable": 503}.get(e.code, 409), e.code) from None
    return JSONResponse(done, headers=NO_STORE)
