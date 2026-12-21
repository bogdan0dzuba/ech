"""Настройка автопубликации социальных каналов владельцем проекта."""
from typing import Literal

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr
from sqlalchemy.orm import Session

from echo_api import social_autopost as social
from echo_api.api_routes import Current, owner
from echo_api.database import get_db
from echo_api.models import now

router = APIRouter(prefix="/api/connections")
HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
Channel = Literal["vk", "threads"]


class ConsentBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool
    consent_version: StrictStr = Field(max_length=100)
    target: StrictStr = Field(min_length=1, max_length=64)


@router.get("/{channel}/autopost")
def get_autopost(channel: Channel, cur: Current = Depends(owner), db: Session = Depends(get_db)):
    return JSONResponse(social.view(db, cur.client.id, channel, now()), headers=HEADERS)


@router.put("/{channel}/autopost")
def put_autopost(channel: Channel, body: ConsentBody, cur: Current = Depends(owner),
                 db: Session = Depends(get_db)):
    try:
        result = social.set_consent(db, cur.client.id, cur.user.id, channel, body.enabled,
                                    body.consent_version, body.target, now())
    except social.ConsentError as exc:
        db.rollback()
        return JSONResponse({"error": exc.code}, status_code=409, headers=HEADERS)
    return JSONResponse(result, headers=HEADERS)
