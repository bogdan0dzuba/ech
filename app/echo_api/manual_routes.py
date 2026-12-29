"""Ручная публикация статьи и список вышедших материалов (Issue #317, пункт карты B7.5, решение 94).

Запасной путь, когда автоматическая публикация под движок клиента не готова: кабинет отдает согласованный текст,
человек публикует его сам и вставляет адрес. Условия те же, что у публикатора (статья согласована этой версией, не
снята, клиент не на паузе), но проверяет их код (`publishing/content.py`), а не скрытие кнопки. Меняет и копирует
только владелец клиента, остальные участники читают. В режиме поддержки доступны только чтения состояния и списка
(текст отдает POST). Позиций, трафика и показателей здесь нет."""
import uuid
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, StrictStr
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from echo_api import site_baseline
from echo_api.api_routes import Current, current, owner
from echo_api.database import get_db
from echo_api.models import Article, AuditLog, Publication, Site, now
from echo_api.publishing import content as c
from echo_api.publishing import crosspost
from echo_api.publishing.marker import MarkerSecretMissing, marker_secret_from_env

router = APIRouter()

PUBLISHED_LIMIT = 200
_STATUS = {"not_found": 404, "forbidden": 403}  # прочие отказы: 409 (состояние не позволяет), неверный адрес 400


def _error(code: str, status: int) -> JSONResponse:
    return JSONResponse({"error": code}, status_code=status)


def _fail(e: c.ManualError) -> JSONResponse:
    if e.code in ("invalid_url", "foreign_host", "not_material"):
        return _error(e.code, 400)
    return _error(e.code, _STATUS.get(e.code, 409))


def _secret() -> bytes | None:
    """Секрет меток нужен только вариантам каналов (токен в ссылке). Нет секрета: канал недоступен, сайт работает."""
    try:
        return marker_secret_from_env()
    except MarkerSecretMissing:
        return None


def _article(db: Session, client_id, raw_id: str) -> Article | None:
    try:
        aid = uuid.UUID(raw_id)
    except ValueError:
        return None
    return db.scalar(select(Article).where(Article.id == aid, Article.client_id == client_id))


def _pub(db: Session, client_id, art: Article, channel: str) -> Publication | None:
    if channel not in c.MANUAL_ROW_CHANNELS:
        return None
    return db.scalar(select(Publication).where(Publication.article_id == art.id, Publication.client_id == client_id,
                                               Publication.channel == channel))


def _refuse(db: Session, client_id, e: c.ManualError) -> JSONResponse:
    db.rollback()
    if e.code == "baseline_wait":  # откат стер начало ожидания чисел: записываем его отдельно
        site_baseline.note_wait(db, client_id, now())
        db.commit()
    return _fail(e)


def _row(db: Session, client_id, art: Article, pub: Publication, secret: bytes | None) -> dict:
    reason, ready = None, False
    if pub.mode == "manual":
        waits_site = pub.channel == "site" and pub.status == "pending"
        baseline = site_baseline.manual_state(db, client_id, now()) if waits_site else None
        try:
            c.manual_material(db, client_id, pub.id, secret=secret, sealing=baseline in ("seal", "start", "wait"))
            ready = baseline != "wait"
            reason = None if ready else "baseline_wait"
        except c.ManualError as e:
            reason = e.code if pub.status == "pending" else None
    takeable = (pub.channel == "site" and pub.mode == "auto" and pub.status == "pending"
                and not pub.maybe_posted and not pub.restore_check and not pub.reconcile_first)
    can_take = False
    if takeable:
        try:
            c.article_ready(art)
            baseline = site_baseline.manual_state(db, client_id, now())
            c.site_ready(db, client_id, art, sealing=baseline in ("seal", "start", "wait"))
            c.require_serving(db, client_id)
            can_take = not c.client_paused(db, client_id)
            if can_take and baseline == "wait":
                can_take, reason = False, "baseline_wait"
        except c.ManualError as e:
            reason = e.code
        if not can_take and reason is None:
            reason = "paused"
    can_release = False
    if pub.channel == "site" and pub.mode == "manual" and pub.status == "pending":
        can_release = not db.scalar(select(func.count()).select_from(AuditLog).where(
            AuditLog.client_id == client_id, AuditLog.action.in_(c.HANDED),
            AuditLog.object_id == str(pub.id)))
    return {"channel": pub.channel, "mode": pub.mode, "status": pub.status, "url": pub.url,
            "published_at": pub.published_at.isoformat() if pub.published_at else None,
            "ready": ready, "can_take": can_take, "can_release": can_release, "reason": reason}


@router.get("/api/articles/{article_id}/manual")
def manual_state(article_id: str, cur: Current = Depends(current), db: Session = Depends(get_db)):
    art = _article(db, cur.client.id, article_id)
    if art is None:
        return _error("not_found", 404)
    secret = _secret()
    pubs = db.scalars(select(Publication).where(
        Publication.article_id == art.id, Publication.client_id == cur.client.id,
        Publication.channel.in_(c.MANUAL_ROW_CHANNELS)).execution_options(populate_existing=True)).all()
    pubs = sorted(pubs, key=lambda p: c.MANUAL_ROW_CHANNELS.index(p.channel))
    # анонс уйдет сам: рядом с ним строка «публикуете вы» звала бы выложить его второй раз
    planned = {a["channel"] for a in crosspost.for_article(db, art, now())
               if a["state"] == "planned" and not a["waits_channel"]}
    return {"paused": c.client_paused(db, cur.client.id),
            "rows": [_row(db, cur.client.id, art, p, secret) for p in pubs if p.channel not in planned]}


class UrlIn(BaseModel):
    url: StrictStr


def _locate(db: Session, cur: Current, article_id: str, channel: str):
    art = _article(db, cur.client.id, article_id)
    pub = None if art is None else _pub(db, cur.client.id, art, channel)
    return art, pub


@router.post("/api/articles/{article_id}/manual/{channel}/take")
def take(article_id: str, channel: str, cur: Current = Depends(owner), db: Session = Depends(get_db)):
    art, pub = _locate(db, cur, article_id, channel)
    if pub is None:
        return _error("not_found", 404)
    try:
        done = c.take_manual(db, cur.client.id, pub.id, user_id=cur.user.id, role="client", now=now())
    except c.ManualError as e:
        return _refuse(db, cur.client.id, e)
    db.commit()
    return {"taken": done}


@router.post("/api/articles/{article_id}/manual/{channel}/release")
def release(article_id: str, channel: str, cur: Current = Depends(owner), db: Session = Depends(get_db)):
    art, pub = _locate(db, cur, article_id, channel)
    if pub is None:
        return _error("not_found", 404)
    try:
        done = c.release_manual(db, cur.client.id, pub.id, user_id=cur.user.id, role="client", now=now())
    except c.ManualError as e:
        db.rollback()
        return _fail(e)
    if not done:
        db.rollback()
        return _error("not_manual", 409)
    db.commit()
    return {"released": True}


@router.post("/api/articles/{article_id}/manual/{channel}/text")
def text(article_id: str, channel: str, cur: Current = Depends(owner), db: Session = Depends(get_db)):
    """Текст для вставки. POST, потому что выдача пишется в журнал и закрывает возврат строки автоматике."""
    art, pub = _locate(db, cur, article_id, channel)
    if pub is None:
        return _error("not_found", 404)
    try:
        m = c.show_manual_text(db, cur.client.id, pub.id, user_id=cur.user.id, role="client", now=now(),
                               secret=_secret())
    except c.ManualError as e:
        return _refuse(db, cur.client.id, e)
    db.commit()
    return {"channel": m.channel, "title": m.title, "meta_description": m.meta_description, "body": m.body,
            "format": "html" if m.channel == "site" else "text"}


@router.post("/api/articles/{article_id}/manual/{channel}/published")
def published(article_id: str, channel: str, body: UrlIn, cur: Current = Depends(owner),
              db: Session = Depends(get_db)):
    art, pub = _locate(db, cur, article_id, channel)
    if pub is None:
        return _error("not_found", 404)
    try:
        done = c.mark_manual_published(db, cur.client.id, pub.id, url=body.url, user_id=cur.user.id, role="client",
                                       now=now(), secret=_secret())
    except c.ManualError as e:
        return _refuse(db, cur.client.id, e)
    if not done:
        db.rollback()
        return _error("not_pending", 409)
    db.commit()
    return {"published": True}


def _host(url: str | None) -> str | None:
    try:
        return (urlsplit(url).hostname or None) if url else None
    except ValueError:
        return None


@router.get("/api/published")
def published_list(cur: Current = Depends(current), db: Session = Depends(get_db)):
    """Вышедшие материалы клиента: дата, площадка, ссылка. Без позиций, трафика и показателей.

    `blog`: строка записана в блог на поддомене (назначение `blog:...`, решение 120). В список она попадает только после
    живой проверки страницы публикатором (Issue #620): до нее строка в состоянии awaiting и не «вышла»."""
    site_host = _host(db.scalar(select(Site.url).where(Site.client_id == cur.client.id)))
    rows = db.execute(
        select(Publication, Article)
        .join(Article, Article.id == Publication.article_id)
        .where(Publication.client_id == cur.client.id, Publication.status == "published")
        .order_by(Publication.published_at.desc().nulls_last(), Publication.id).limit(PUBLISHED_LIMIT)
    ).all()
    return {"site_host": site_host, "items": [
        {"article_id": str(a.id), "title": a.title, "channel": p.channel, "manual": p.mode == "manual",
         "published_at": p.published_at.isoformat() if p.published_at else None, "url": p.url,
         "host": _host(p.url), "withdrawn": a.withdrawn_at is not None,
         "blog": p.mode == "auto" and (p.target or "").startswith("blog:")}
        for p, a in rows]}
