"""Формат статьи канала «репозиторий сайта» в админке (решение 131, docs/SITE-REPO.md, разделы 3 и 9). Раздел «clients».

Формат (каталог, имя файла, адрес статьи, поля frontmatter) подтверждает админ Echo AI: Astro `.md` или свой сборщик
(`custom`, тело markdown; docs/SITE-REPO.md, раздел 3).
Без подтвержденного формата публикатор адаптер не создает (строки ждут). Предложение формата (этап 4а, Issue #754)
читает репозиторий ключом клиента и сохраняет только само предложение (`repo_access.format_proposal`, решение 895 (4));
формат сохраняет админ тем же `PUT` (источник `admin`) или владелец клиента подтверждает предложение
высокой уверенности.
Токен и маска в ответах админки не показываются: только состояние, репозиторий и формат.
Журнал платформы: repo.format и repo.format_suggest (id клиента), журнал клиента: repo.format (каталог и имя файла) и
repo.format_propose (предложение сохранено, роль admin; решение 1018).
Ответы не кэшируются.
"""
import uuid

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import access, repo_access, repo_suggest
from echo_api.admin_routes import Admin, require_admin, require_section
from echo_api.database import get_db
from echo_api.models import Client
from echo_api.publishing.repo_format import FormatError

router = APIRouter(prefix="/api/admin/clients", dependencies=[Depends(require_admin)])
require_clients = require_section("clients")
NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


class FormatIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    format: dict
    repo: str | None = Field(default=None, max_length=140)  # репозиторий, по которому составлен формат (этап 4а)


def reply(body, status: int = 200) -> JSONResponse:
    return JSONResponse(body, status_code=status, headers=NO_STORE)


def _client(db: Session, raw: str):
    try:
        cid = uuid.UUID(raw)
    except (ValueError, AttributeError, TypeError):
        return None
    return cid if db.scalar(select(Client.id).where(Client.id == cid)) is not None else None


def _view(db: Session, cid) -> dict:
    row = repo_access.get(db, cid)
    body = repo_access.view(row, repo_access.state(db, cid), repo_access.consent_version(db, cid))
    body.pop("token_mask", None)
    body.pop("expires_at", None)
    return body


@router.get("/{client_id}/repo-access")
def repo_access_get(client_id: str, admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    cid = _client(db, client_id)
    if cid is None:
        return reply({"error": "not_found"}, 404)
    return reply(_view(db, cid))


@router.put("/{client_id}/repo-access/format")
def repo_access_format(client_id: str, body: FormatIn, admin: Admin = Depends(require_clients),
                       db: Session = Depends(get_db)):
    cid = _client(db, client_id)
    if cid is None:
        return reply({"error": "not_found"}, 404)
    access.audit(db, admin.user, "repo.format", object_id=cid)  # фиксируется одной транзакцией с форматом
    try:
        repo_access.set_format(db, cid, body.format, admin.user.id, expected_repo=body.repo)
    except FormatError as exc:
        db.rollback()
        return reply({"error": "format", "code": exc.code}, 422)
    except repo_access.ConnectError as exc:
        db.rollback()
        return reply({"error": exc.code}, exc.status)
    return reply(_view(db, cid))


@router.post("/{client_id}/repo-access/format/suggest")
def repo_access_format_suggest(client_id: str, admin: Admin = Depends(require_clients), db: Session = Depends(get_db),
                               detector: repo_suggest.Detector = Depends(repo_suggest.get_detector)):
    """Предложение формата по репозиторию клиента (только чтение). Ответ: format (или null), warnings (коды),
    evidence (пути, число статей, имена работ сборки), repo. Токен и текст файлов в ответ не попадают."""
    cid = _client(db, client_id)
    if cid is None:
        return reply({"error": "not_found"}, 404)
    try:
        body = repo_suggest.suggest_format(db, detector, cid)
    except repo_access.ConnectError as exc:
        db.rollback()
        if exc.code not in ("rate_limited", "busy"):  # отказ до чтения репозитория не журналируем
            access.audit(db, admin.user, "repo.format_suggest", object_id=cid, ok=False, error=exc.code)
            db.commit()
        return reply({"error": exc.code}, exc.status)
    access.audit(db, admin.user, "repo.format_suggest", object_id=cid, ok=body["format"] is not None,
                 warnings=body["warnings"][:20])
    db.commit()
    # предложение сохраняется и для админки (решение 895 (4)): клиент видит его на экране, формат не меняется
    repo_access.store_proposal(db, cid, admin.user.id, body, "admin")
    return reply(body)
