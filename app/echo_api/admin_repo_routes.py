"""Формат статьи канала «репозиторий сайта» в админке (решение 131, docs/SITE-REPO.md, разделы 3 и 9). Раздел «clients».

Формат (каталог, имя файла, адрес статьи, поля frontmatter) подтверждает админ Echo AI: Astro `.md` или свой сборщик
(`custom`, тело markdown; docs/SITE-REPO.md, раздел 3).
Без подтвержденного формата публикатор адаптер не создает (строки ждут). Предложение формата (этап 4а, Issue #754)
читает репозиторий ключом клиента и сохраняет только само предложение (`repo_access.format_proposal`, решение 895 (4));
сохраненное предложение отдает `GET .../repo-access` (`proposal`), в том числе составленное из кабинета клиента (#1020);
формат сохраняет админ тем же `PUT` (источник `admin`) или владелец клиента подтверждает предложение
высокой уверенности.
Токен и маска в ответах админки не показываются: только состояние, репозиторий и формат.
Журнал платформы: repo.format и repo.format_suggest (id клиента), журнал клиента: repo.format (каталог и имя файла) и
repo.format_propose (предложение сохранено, роль admin; решение 1018).
Ответы не кэшируются.
"""
from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from echo_api import access, repo_access, repo_reach, repo_suggest
from echo_api.admin_routes import Admin, require_admin, require_section
from echo_api.database import get_db
from echo_api.publishing.repo_format import FormatError
from echo_api.route_tools import client_id_or_none, reply

router = APIRouter(prefix="/api/admin/clients", dependencies=[Depends(require_admin)])
require_clients = require_section("clients")


class FormatIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    format: dict
    repo: str | None = Field(default=None, max_length=140)  # репозиторий, по которому составлен формат (этап 4а)


def _view(db: Session, cid) -> dict:
    row = repo_access.get(db, cid)
    body = repo_access.view(row, repo_access.state(db, cid), repo_access.consent_version(db, cid))
    body.pop("token_mask", None)
    body.pop("expires_at", None)
    # предложение целиком, в том же виде, что ответ suggest: сотрудник берет его в форму (Issue #1020). Только пока
    # формат не подтвержден; предложение, по которому клиент подтвердил сам, для неподходящего формата не годится
    seen, body["proposal"] = body.get("proposal"), None
    prop, at = (row.format_proposal, row.format_proposed_at) if row is not None else (None, None)
    if (row is not None and seen and prop and at and body["status"] == "no_format"
            and (row.format_confirmed_at is None or at > row.format_confirmed_at)):
        body["proposal"] = {**{k: prop.get(k) for k in ("repo", "format", "warnings", "evidence")},
                            "proposed_at": seen["proposed_at"], "stale": seen["stale"]}
    return body


@router.get("/{client_id}/repo-access")
def repo_access_get(client_id: str, admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    cid = client_id_or_none(db, client_id)
    if cid is None:
        return reply({"error": "not_found"}, 404)
    return reply(_view(db, cid))


@router.put("/{client_id}/repo-access/format")
def repo_access_format(client_id: str, body: FormatIn, admin: Admin = Depends(require_clients),
                       db: Session = Depends(get_db)):
    cid = client_id_or_none(db, client_id)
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
    repo_reach.check_later(cid)
    return reply(_view(db, cid))


@router.post("/{client_id}/repo-access/format/suggest")
def repo_access_format_suggest(client_id: str, admin: Admin = Depends(require_clients), db: Session = Depends(get_db),
                               detector: repo_suggest.Detector = Depends(repo_suggest.get_detector)):
    """Предложение формата по репозиторию клиента (только чтение). Ответ: format (или null), warnings (коды),
    evidence (пути, число статей, имена работ сборки), repo. Токен и текст файлов в ответ не попадают."""
    cid = client_id_or_none(db, client_id)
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
