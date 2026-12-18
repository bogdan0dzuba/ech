"""«О компании» с автозаполнением с сайта: маршруты кабинета (docs/COMPANY-PROFILE.md, раздел 8.3, решение 935).

Пакет П0 (каркас): контракт маршрутов, права и выключатель; логики нет. Ответы чтения это пустое состояние «еще не
запускали», запись отвечает 501 `not_implemented`: извлечение (П1) и черновик со службой (П2) заменят заглушки, не меняя
пути, права и форму ответа. Прежняя анкета (`GET` и `PUT /api/brief`) работает как раньше при любом значении
выключателя.

Выключатель ECHO_COMPANY_PROFILE (config.enabled_for): для клиента вне значения все маршруты отвечают 404
`feature_off`, как будто их нет. Клиент определяется по id проекта запроса (решение 107), не по slug.
Права (docs/TEAM.md, раздел 2.1): чтение GET любая роль проекта и админ в режиме «поддержка» (только чтение, чисел
Google в ответе нет, решение 110 не затронуто); запись только `editor` (владелец или редактор); поддержка не пишет
(`support.restrict` отвечает 403 `support_read_only` раньше обработчика). Роли: по решению 890 `member` это наблюдатель,
а `editor` появится с кодом ролей. Пока его нет в схеме, пишет любой член проекта (`owner` и `member`), как
`PUT /api/brief`; PR ролей 890 заменяет `EDITOR_ROLES` на `owner` и `editor`
(тест test_editor_roles_follow_membership_roles напомнит).
Выключатель проверяется раньше роли: вне значения и запись отвечает 404 `feature_off`.
"""
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr

from echo_api.api_routes import Current, current
from echo_api.config import Settings, enabled_for, get_settings

router = APIRouter(prefix="/api/company-profile")

NO_STORE = {"Cache-Control": "no-store"}
MAX_OPS = 200  # правок в одном запросе; больше значит ошибку кабинета, а не работу человека
MAX_IDS = 200  # предложений в одном решении
MAX_FIELDS = 40  # полей анкеты в `seen` (их 17)
# временно: пока нет роли editor (решение 890) пишет любой член проекта; PR ролей 890 заменит на ("owner", "editor")
EDITOR_ROLES = ("owner", "member")


def _switch(cur: Current, settings: Settings) -> None:
    if not enabled_for(cur.client.id, settings):
        raise HTTPException(404, "feature_off")


def reader(cur: Current = Depends(current), settings: Settings = Depends(get_settings)) -> Current:
    _switch(cur, settings)
    return cur


def writer(cur: Current = Depends(current), settings: Settings = Depends(get_settings)) -> Current:
    """Запись «О компании»: выключатель, затем роль (владелец и редактор). Поддержка не пишет (отказ раньше, в
    support.restrict)."""
    _switch(cur, settings)
    if cur.support is not None or cur.role not in EDITOR_ROLES:
        raise HTTPException(403, "editor_only")
    return cur


Short = Annotated[StrictStr, Field(max_length=64)]  # идентификаторы, имена полей и операций


class Op(BaseModel):
    model_config = ConfigDict(extra="forbid")
    op: Short
    field: Short
    item_id: Short | None = None
    value: Annotated[StrictStr, Field(max_length=6000)] | None = None  # предел брифа 5000 знаков и запас на пробелы
    keep: Short | None = None  # у rebase: draft или brief


class DraftIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: StrictInt
    ops: list[Op]


class ConfirmIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: StrictInt
    seen_version: StrictInt
    ops: list[Op] = []
    seen: list[Short] = Field(default=[], max_length=MAX_FIELDS)


class DecideIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: StrictInt
    ids: list[Short]
    accept: StrictBool


def _not_implemented() -> JSONResponse:
    return JSONResponse({"error": "not_implemented"}, status_code=501, headers=NO_STORE)


def _too_many(items: list, limit: int) -> None:
    if len(items) > limit:
        raise HTTPException(422, "too_many")


@router.get("")
def get_profile(cur: Current = Depends(reader)):
    """Состояние экрана. Без побочных действий: ничего не запускает и не пишет (раздел 8.3)."""
    return JSONResponse({
        "enabled": True,
        "analysis": {"status": "not_started", "pages_read": 0, "facts": 0, "finished_at": None, "reason_text": None},
        "fields": [], "questions": [], "changes_pending": 0, "version": 0, "saved_at": None, "confirmed_at": None,
        "needs_confirm": False, "unseen": [], "required_missing": [],
    }, headers=NO_STORE)


@router.post("/start")
def start(cur: Current = Depends(writer)):
    return _not_implemented()


@router.patch("/draft")
def patch_draft(body: DraftIn, cur: Current = Depends(writer)):
    _too_many(body.ops, MAX_OPS)
    return _not_implemented()


@router.post("/confirm")
def confirm(body: ConfirmIn, cur: Current = Depends(writer)):
    _too_many(body.ops, MAX_OPS)
    return _not_implemented()


@router.post("/refresh")
def refresh(cur: Current = Depends(writer)):
    return _not_implemented()


@router.get("/changes")
def get_changes(cur: Current = Depends(reader)):
    return JSONResponse({"changes": []}, headers=NO_STORE)


@router.post("/changes/decide")
def decide(body: DecideIn, cur: Current = Depends(writer)):
    _too_many(body.ids, MAX_IDS)
    return _not_implemented()


@router.get("/sources")
def get_sources(item: str = Query(min_length=1, max_length=64), cur: Current = Depends(reader)):
    """Источник элемента черновика из его снимка (раздел 5.3). Пока элементов нет, любой item это 404."""
    raise HTTPException(404, "item_not_found")
