"""Канал клиента в Дзене (Issue #1131, docs/research/dzen-sync-check.md): /api/connections/dzen.

Дзен забирает посты из Telegram-канала сам, через своего бота. Echo AI хранит только адрес канала, который назвал
владелец проекта: в Дзен не обращается, работает ли перенос, не знает и в ответе этого не утверждает.
"""
import re
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import auth_service as svc
from echo_api import service_hold, tg_channel
from echo_api.api_routes import Current, current, owner
from echo_api.database import get_db
from echo_api.models import AuditLog, Client
from echo_api.route_tools import reply

router = APIRouter(prefix="/api/connections/dzen")

HOSTS = ("dzen.ru", "www.dzen.ru", "m.dzen.ru")
# Канал: /id/<24 знака> или короткое имя. Остальные короткие пути это разделы Дзена и сами публикации.
_BY_ID = re.compile(r"/id/[0-9a-f]{24}/?", re.ASCII)
_BY_NAME = re.compile(r"/[A-Za-z0-9][A-Za-z0-9_.-]{2,63}/?", re.ASCII)
SECTIONS = frozenset({"about", "articles", "away", "editor", "help", "legal", "live", "media", "news", "profile",
                      "search", "share", "shorts", "studio", "subscriptions", "suite", "topic", "user", "video"})


def channel_url(raw: str) -> str | None:
    """Адрес канала в едином виде или None, если это не адрес канала (публикация, раздел, другой сайт)."""
    value = raw.strip()
    try:
        parts = urlsplit(value if "://" in value else "https://" + value)
        if parts.scheme not in ("http", "https") or parts.netloc.lower() not in HOSTS:
            return None
    except ValueError:
        return None
    path = parts.path
    if not (_BY_ID.fullmatch(path) or _BY_NAME.fullmatch(path) and path.strip("/").lower() not in SECTIONS):
        return None
    return "https://dzen.ru" + path.rstrip("/")


def _view(db: Session, client_id) -> dict:
    """telegram: публичное имя канала Telegram, даже если наш бот потерял доступ: бот Дзена от нашего не зависит."""
    row = tg_channel.get(db, client_id)
    return {"url": db.scalar(select(Client.dzen_url).where(Client.id == client_id)),
            "telegram": row.chat_username if row is not None and row.status in ("active", "needs_action") else None}


class DzenBody(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    url: StrictStr = Field(max_length=500)


@router.get("")
def get_dzen(cur: Current = Depends(current), db: Session = Depends(get_db)):
    return reply(_view(db, cur.client.id))


def _save(db: Session, cur: Current, url: str | None) -> None:
    if not svc.lock_owner(db, cur.user.id, cur.client.id):  # проект передали другому, пока шел запрос (решение 1263)
        db.rollback()
        raise HTTPException(403, "owner_only")
    client = db.get_one(Client, cur.client.id, populate_existing=True)
    if client.dzen_url != url:
        client.dzen_url = url
        db.add(AuditLog(client_id=client.id, actor_user_id=cur.user.id, actor_role="client",
                        action="dzen_saved" if url else "dzen_removed", detail={}))
    db.commit()


@router.put("")
def save_dzen(body: DzenBody, cur: Current = Depends(owner), db: Session = Depends(get_db)):
    if service_hold.is_held(db, cur.client.id, service_hold.FULL):
        return reply({"error": "service_hold"}, 409)
    url = channel_url(body.url)
    if url is None:
        return reply({"error": "bad_url"}, 422)
    _save(db, cur, url)
    return reply(_view(db, cur.client.id))


@router.delete("")
def remove_dzen(cur: Current = Depends(owner), db: Session = Depends(get_db)):
    """Забыть адрес можно и под остановкой. Связь каналов в самом Дзене это не меняет."""
    _save(db, cur, None)
    return reply(_view(db, cur.client.id))
