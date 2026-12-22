"""Telegram-канал клиента по ссылке сотрудника: блок страницы /access-link и ее маршруты (решение 1317).

Сотрудник ведет проект клиента, а бота в канал добавляет и код публикует администратор канала. Здесь он делает это по
той же ссылке, что и доступ к аналитике, без входа в кабинет, и сам разрешает анонсы. Правила канала те же
(`tg_channel`): подключается только канал, в котором опубликован код, и только после подтверждения. Работающий канал
ссылка не меняет: для смены есть кабинет. Автор ссылки должен оставаться владельцем проекта; в журнале
подключение помечено `by_link`.
"""
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr
from sqlalchemy.orm import Session

from echo_api import access_invites as invites
from echo_api import service_hold
from echo_api import tg_channel as tg
from echo_api.database import get_db

subrouter = APIRouter(prefix="/access-link/telegram")
# тот же текст, что в кабинете (web/src/tgChannel.ts), версия у них одна: tg_channel.CONSENT_VERSION
CONSENT_TEXT = ("Вы разрешаете Echo AI публиковать в этом канале анонсы новых статей после их выхода на сайте. "
                "Отключить можно в любой момент.")


class Secret(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(min_length=32, max_length=80)


class Confirm(Secret):
    found_at: StrictStr = Field(max_length=64)
    consent: StrictBool
    consent_version: StrictStr = Field(max_length=32)


def page_state(db: Session, client_id) -> dict:
    """Для страницы клиента. off: бот не настроен или работа по проекту остановлена, блок не показываем."""
    data = tg.view(db, tg.get(db, client_id))
    if data["status"] == "active":
        return {"status": "connected", "channel": data["channel"], "channel_title": data["channel_title"],
                "autopost": data["autopost"]}  # выключены в кабинете: страница анонсов не обещает
    if data["bot"] is None or service_hold.is_held(db, client_id):
        return {"status": "off"}
    pending = data["pending"] or {}
    return {"status": pending.get("state", "none"), "bot": data["bot"], "add_url": data["add_url"],
            "expires_at": pending.get("expires_at"), "found_at": pending.get("found_at"),
            "channel": pending.get("channel"), "channel_title": pending.get("channel_title")}


def staff_state(db: Session, client_id, active: bool) -> dict:
    """Поля карточки сотрудника. Название подключенного канала: по нему видно, что клиент подключил чужой."""
    data = tg.view(db, tg.get(db, client_id))
    name = data["channel_title"] or data["channel"] if data["status"] == "active" else None
    return {"telegram": _staff_status(db, client_id, data, active), "telegram_channel": name}


def _staff_status(db: Session, client_id, data: dict, active: bool) -> str | None:
    """Для карточки сотрудника, слова те же, что у сервисов. None: у клиента блока нет, строки тоже."""
    if data["status"] == "active":
        return "connected"
    if data["bot"] is None or service_hold.is_held(db, client_id):
        return None
    if data["pending"] is not None:
        return "waiting"
    if data["status"] == "needs_action":
        return "lost"
    return "pending" if active else "missing"


def _error(code: str, status: int) -> JSONResponse:
    return JSONResponse({"error": code}, status_code=status)


def _open(db: Session, token: str) -> tuple[dict | None, JSONResponse | None]:
    """Действующая ссылка на проект, где канал еще можно подключить, или готовый отказ."""
    link = invites.lookup(db, token)
    if link is None or link["created_by"] is None:
        return None, _error("invalid_link", 410)
    if service_hold.is_held(db, link["client_id"]):
        return None, _error("service_hold", 409)
    row = tg.get(db, link["client_id"])
    if row is not None and row.status == "active":
        return None, _error("already_connected", 409)
    return link, None


def _guard(link: dict):
    """Ссылку могли отозвать, а работу по проекту остановить, пока отвечал Telegram: проверяется еще раз под
    блокировкой клиента, до записи. Работающий канал под своей блокировкой проверяет сам `tg_channel`."""
    def valid(db: Session) -> bool:
        if not invites.confirm(db, link["id"], link["client_id"]):
            return False
        if service_hold.is_held(db, link["client_id"]):
            db.rollback()
            raise tg.ConnectError("service_hold", 409)
        return True
    return valid


def _refused(e: tg.ConnectError) -> JSONResponse:
    # проект передали другому сотруднику: для клиента это недействующая ссылка
    return _error("invalid_link", 410) if e.code == "owner_only" else _error(e.code, e.status)


@subrouter.post("/code")
def code(body: Secret, db: Session = Depends(get_db)):
    link, refusal = _open(db, body.token)
    if refusal is not None:
        return refusal
    try:
        value = tg.issue_code(db, link["client_id"], link["created_by"], link_valid=_guard(link))
    except tg.ConnectError as e:
        return _refused(e)
    return {**page_state(db, link["client_id"]), "code": value}


@subrouter.post("/confirm")
def confirm(body: Confirm, db: Session = Depends(get_db), checker: tg.Checker = Depends(tg.get_checker)):
    link, refusal = _open(db, body.token)
    if refusal is not None:
        return refusal
    try:
        tg.confirm(db, checker, link["client_id"], link["created_by"], body.found_at, consent=body.consent,
                   consent_version=body.consent_version, link_valid=_guard(link))
    except tg.ConnectError as e:
        return _refused(e)
    return page_state(db, link["client_id"])
