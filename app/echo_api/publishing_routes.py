"""Публикации клиента в кабинете (Issue #193): куда уходят статьи, пауза и предел в сутки.

Клиент берется из сессии. Читают все участники клиента, паузу ставит и снимает только владелец. Пауза админа
клиентом не снимается (content.clear_pause). Данных, которых нет, не выдумываем: канал без публикаций не показываем."""
import re

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, StrictStr
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from echo_api import publish_pace
from echo_api.api_routes import Current, current, owner
from echo_api.database import get_db
from echo_api.models import Client, Publication, Site, now
from echo_api.publishing import content

router = APIRouter(prefix="/api/publishing")

MAX_REASON = 500
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _error(code: str, status: int) -> JSONResponse:
    return JSONResponse({"error": code}, status_code=status)


def _view(db: Session, client_id) -> dict:
    client = db.get(Client, client_id, populate_existing=True)
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    rows = db.execute(
        select(Publication.channel, Publication.status, func.count())
        .where(Publication.client_id == client_id).group_by(Publication.channel, Publication.status)
    ).all()
    channels: dict[str, dict] = {}
    for channel, status, n in rows:
        channels.setdefault(channel, {})[status] = n
    paused = None
    if client.publishing_paused_at is not None:
        paused = {
            "at": client.publishing_paused_at.isoformat(),
            "reason": client.publishing_paused_reason or "",
            "by": client.publishing_paused_role,  # client или admin: паузу админа клиент не снимает
        }
    site_cap = publish_pace.site_limit(db, client, now())  # с темпом тарифа (решение 959)
    return {
        "site": None if site is None else {"url": site.url, "engine": site.engine},
        "paused": paused,
        "limits": {"site_per_day": site_cap, "channel_per_day": publish_pace.channel_limit(client, site_cap)},
        "channels": [{"channel": c, "counts": channels[c]} for c in sorted(channels)],
    }


@router.get("")
def get_publishing(cur: Current = Depends(current), db: Session = Depends(get_db)):
    return _view(db, cur.client.id)


class PauseIn(BaseModel):
    reason: StrictStr


@router.post("/pause")
def pause(body: PauseIn, cur: Current = Depends(owner), db: Session = Depends(get_db)):
    reason = " ".join(body.reason.split())
    if not reason:
        return _error("reason_required", 400)
    if len(reason) > MAX_REASON:
        return _error("reason_too_long", 400)
    try:
        reason.encode("utf-8")  # одиночный суррогат дал бы 500 в psycopg
    except UnicodeEncodeError:
        return _error("invalid_reason", 400)
    if _CONTROL.search(reason):
        return _error("invalid_reason", 400)
    if not content.set_pause(db, cur.client.id, user_id=cur.user.id, role="client", reason=reason, now=now()):
        db.rollback()
        return _error("already_paused", 409)
    db.commit()
    return _view(db, cur.client.id)


@router.post("/resume")
def resume(cur: Current = Depends(owner), db: Session = Depends(get_db)):
    try:
        done = content.clear_pause(db, cur.client.id, user_id=cur.user.id, role="client", now=now())
    except content.ContentError:
        by = db.scalar(select(Client.publishing_paused_role).where(Client.id == cur.client.id))
        db.rollback()
        # паузу админа снимает админ; паузу другого владельца клиента снимает тот, кто ее поставил
        return _error("paused_by_other" if by == "client" else "paused_by_admin", 409)
    if not done:
        db.rollback()
        return _error("not_paused", 409)
    db.commit()
    return _view(db, cur.client.id)
