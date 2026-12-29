"""«Ждет решения» в админке (Issue #621; находки A7-01, A9-07 аудита 16.12.2026; решение 150). Раздел «clients».
Файлы блога echo-ai.tech, которые держит выкладка (решение 895, часть 5в): список `files` и решение по файлу.
Форматы статей, которые клиент ждет от команды (Issue #1020): список `formats`, решение в карточке клиента.

Список публикаций `unknown`, `failed`, `awaiting` с `needs_human` и статей на правках и с отказом по всем клиентам;
решения человека по публикациям поверх publishing/content (через publishing/attention); выгрузка правок клиента для
автора статей (POST, только super_admin, как выгрузка брифа: комментарий клиента уходит модели вне
России; находки ПДн отсекает attention.revisions_text, но отсутствие находки не доказывает отсутствие ПДн; журнала
копий brief_export у выгрузки нет, отличие записано в решении 150). Решения меняют
очередь публикатора клиента. Журнал клиента: publication_resolved и publication_retry (пишет content); журнал платформы:
publication.decision, publication.retry, publication.undo_published, publication.prices_checked,
publication.revisions_export, без адресов и текстов. Ответы не кэшируются.
"""
import uuid

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from echo_api import access, client_stall, format_requests, site_blog
from echo_api.admin_routes import Admin, fresh_until, require_admin, require_section, require_super_fresh
from echo_api.database import get_db
from echo_api.models import Article, Client, Publication, now
from echo_api.publishing import attention, content, old_prices
from echo_api.route_tools import NO_STORE, reply

router = APIRouter(prefix="/api/admin/publications", dependencies=[Depends(require_admin)])
require_clients = require_section("clients")
MANUAL_LIMIT = 100


def require_clients_fresh(admin: Admin = Depends(require_clients)) -> Admin:
    if fresh_until(admin.session) is None:
        raise HTTPException(403, "reauth_required")
    return admin


def _uuid(raw: str):
    try:
        return uuid.UUID(raw)
    except (ValueError, AttributeError, TypeError):
        return None


@router.get("/attention")
def attention_list(admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    formats = format_requests.queue(db, attention.MAX_ROWS)
    old = old_prices.outdated(db, now())  # вышли с прежней ценой (Issue #388)
    counts = {**attention.counts(db), "old_prices": len(old),
              "blog_files": site_blog.pending_count(db), "formats": len(formats)}
    return reply({"publications": attention.publications(db), "articles": attention.articles(db),
                  "exhausted": attention.exhausted(db),
                  "old_prices": old_prices.rows(db, old),
                  "formats": formats,  # формат статей ждет команду (Issue #1020)
                  "queue": client_stall.queue(db, now()),  # очередь оператора с возрастом (Issue #626)
                  "files": site_blog.pending_files(db), "counts": counts, "limit": attention.MAX_ROWS})


class DecisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    outcome: StrictStr = Field(max_length=20)
    url: StrictStr = Field("", max_length=1000)
    confirmed: StrictBool = False


class RetryIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmed: StrictBool = False


class UndoIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: StrictStr = Field(max_length=500)


class PricesIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    prices: StrictStr = Field(max_length=64)  # отпечаток цен из списка; пусто: цен в брифе нет


class FileDecisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    outcome: StrictStr = Field(max_length=20)
    confirmed: StrictBool = False


# Объявлен до /{client_id}/{publication_id}/decision: та же форма пути, иначе «files» читалось бы номером клиента.
@router.post("/files/{file_id}/decision")
def file_decision(file_id: str, body: FileDecisionIn, admin: Admin = Depends(require_clients_fresh),
                  db: Session = Depends(get_db)):
    """Решение по файлу, который держит выкладка блога (решение 895, часть 5в): approve выпускает файл или удаление
    со следующей сборкой блога (до 15 минут), reject держит его и больше не спрашивает. Одобрение только с
    подтверждением, что текст прочитан в репозитории. Журнал платформы: repo_blob.decision, без пути и текста."""
    fid = _uuid(file_id)
    try:
        if fid is None:
            raise site_blog.FileDecisionError("not_found", 404)
        row = site_blog.decide_file(db, fid, body.outcome, user_id=admin.user.id, at=now(),
                                    confirmed=body.confirmed)
    except site_blog.FileDecisionError as e:
        db.rollback()
        return reply({"error": e.code}, e.status)
    access.audit(db, admin.user, "repo_blob.decision", row.id, client=str(row.client_id), outcome=body.outcome,
                 kind=site_blog._kind(row.base_sha, row.blob_sha))
    db.commit()
    return reply({"status": row.state})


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


@router.get("/{client_id}/manual")
def manual_marks(client_id: str, admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    """Отметки «вышло», которые поставил человек: сотрудник может отменить ошибочную (Issue #426)."""
    cid = _uuid(client_id)
    if cid is None or db.get(Client, cid) is None:
        return reply({"error": "not_found"}, 404)
    rows = db.execute(
        select(Publication, Article.title).join(Article, Article.id == Publication.article_id)
        .where(Publication.client_id == cid, Publication.status == "published",
               or_(Publication.mode == "manual", Publication.last_reason == content.DECIDED_PUBLISHED))
        .order_by(Publication.published_at.desc(), Publication.id).limit(MANUAL_LIMIT)).all()
    return reply({"limit": MANUAL_LIMIT, "items": [
        {"id": str(p.id), "title": title, "channel": p.channel, "url": p.url,
         "published_at": p.published_at.isoformat() if p.published_at else None} for p, title in rows]})


@router.post("/{client_id}/{publication_id}/undo-published")
def undo_published(client_id: str, publication_id: str, body: UndoIn, admin: Admin = Depends(require_clients_fresh),
                   db: Session = Depends(get_db)):
    """Отменить ошибочную отметку «вышло»: материал снова ждет ручной публикации (`pending`), а решенный в «Ждет
    решения» снова там (`unknown`). Причина обязательна."""
    try:
        cid, pid = _ids(client_id, publication_id)
        sent = content.undo_manual_published(db, cid, pid, reason=body.reason, user_id=admin.user.id, now=now())
    except attention.DecisionError as e:
        return reply({"error": e.code}, e.status)
    except content.ManualError as e:
        db.rollback()
        return reply({"error": e.code}, {"not_found": 404, "reason_required": 400}.get(e.code, 409))
    status = db.get_one(Publication, pid).status
    access.audit(db, admin.user, "publication.undo_published", pid, client=str(cid))
    db.commit()
    return reply({"status": status, "sent_channels": sent})


@router.post("/{client_id}/{publication_id}/prices-checked")
def prices_checked(client_id: str, publication_id: str, body: PricesIn, admin: Admin = Depends(require_clients_fresh),
                   db: Session = Depends(get_db)):
    """Цены на странице вышедшей статьи верны (Issue #388): до следующей смены цен в брифе она не в списке."""
    try:
        cid, pid = _ids(client_id, publication_id)
        old_prices.checked(db, cid, pid, body.prices, user_id=admin.user.id, now=now())
    except attention.DecisionError as e:
        db.rollback()
        return reply({"error": e.code}, e.status)
    access.audit(db, admin.user, "publication.prices_checked", pid, client=str(cid))
    db.commit()
    return reply({"status": "checked"})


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
