"""Соцсети клиента по ссылке сотрудника: выбор площадок, ВКонтакте и Дзен на странице /access-link (Issue #1131).

Клиент отмечает, что у него есть, и видит шаги только для отмеченного. Telegram подключает `access_telegram`. Сообщество
ВКонтакте подключается ключом по правилам кабинета (`vk_access`), для Дзена сохраняется адрес канала (`dzen_routes`):
посты туда берет из Telegram бот самого Дзена. Работающее подключение ссылка не меняет, для смены есть кабинет.
"""
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import access_invites as invites
from echo_api import dzen_routes, service_hold, vk_page
from echo_api import tg_channel as tg
from echo_api import vk_access as vk
from echo_api.database import get_db
from echo_api.models import AuditLog, Client
from echo_api.publishing import crosspost

subrouter = APIRouter(prefix="/access-link/social")
CHANNELS = ("tg", "vk", "dzen")
# тот же текст, что в кабинете (web/src/vkChannel.ts), версия у них одна: vk_access.CONSENT_VERSION
VK_CONSENT_TEXT = ("Подключая, вы разрешаете Echo AI публиковать на стене этого сообщества анонсы новых статей после "
                   "их выхода на сайте. Отключить можно в любой момент.")


class Secret(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    token: str = Field(min_length=32, max_length=80)


class Choice(Secret):
    channels: list[StrictStr] = Field(max_length=len(CHANNELS))


class VkKey(Secret):
    key: StrictStr = Field(max_length=2000, repr=False)
    consent: StrictBool
    consent_version: StrictStr = Field(max_length=32)


class VkAddress(Secret):
    address: StrictStr = Field(max_length=200)


class DzenUrl(Secret):
    url: StrictStr = Field(max_length=500)


def _chosen(client: Client) -> list[str] | None:
    """None: клиента еще не спрашивали. Пустой список: ответил, что соцсетей нет."""
    if client.social_chosen is None:
        return None
    return [c for c in CHANNELS if c in client.social_chosen.split(",")]


def _client(db: Session, client_id) -> Client:
    return db.scalars(select(Client).where(Client.id == client_id).execution_options(populate_existing=True)).one()


def _vk(db: Session, client_id) -> dict:
    row = vk.get(db, client_id)
    if row is None or row.status == "revoked":
        return {"status": "none"}
    return {"status": "connected" if row.status == "active" else "lost", "group": row.group_name,
            "autopost": crosspost.enabled(db, client_id, vk.CHANNEL)}


def _offer(db: Session, client: Client) -> list[str]:
    """Что можно подключить сейчас. Дзен берет посты из Telegram, поэтому без бота Telegram не предлагаем и его."""
    has_bot = tg.view(db, tg.get(db, client.id))["bot"] is not None
    return [c for c in CHANNELS if (vk.OPEN or client.internal if c == "vk" else has_bot)]


def page_state(db: Session, client_id) -> dict | None:
    """Для страницы клиента. None: предложить нечего. Остановку работы показывает сама страница (held)."""
    client = _client(db, client_id)
    offer = _offer(db, client)
    if not offer:
        return None
    return {"offer": offer, "chosen": _chosen(client), "vk": _vk(db, client_id), "dzen": client.dzen_url}


def staff_state(db: Session, client_id) -> dict:
    """Для карточки сотрудника: ответ клиента и что из него сделано. Название сообщества: по нему видно чужое."""
    client, group = _client(db, client_id), _vk(db, client_id)
    return {"social": {"chosen": _chosen(client), "vk": group["status"], "vk_group": group.get("group"),
                       "dzen": client.dzen_url}}


def _error(code: str, status: int) -> JSONResponse:
    return JSONResponse({"error": code}, status_code=status)


def _open(db: Session, token: str) -> dict | JSONResponse:
    link = invites.lookup(db, token)
    if link is None or link["created_by"] is None:
        return _error("invalid_link", 410)
    if service_hold.is_held(db, link["client_id"]):
        return _error("service_hold", 409)
    return link


def _state(db: Session, client_id) -> dict:
    return {"social": page_state(db, client_id)}


def _change(db: Session, link: dict, action: str, change) -> JSONResponse | dict:
    """Записать ответ клиента. Ссылку могли отозвать, а проект передать, пока шел запрос: все проверяется под
    блокировкой. change(client): код отказа или None."""
    client_id = link["client_id"]
    if not vk.svc.lock_owner(db, link["created_by"], client_id) or not invites.confirm(db, link["id"], client_id):
        db.rollback()
        return _error("invalid_link", 410)
    client = _client(db, client_id)
    refusal = "service_hold" if service_hold.is_held(db, client_id) else change(client)
    if refusal is not None:
        db.rollback()
        return _error(refusal, 409)
    if db.is_modified(client):
        db.add(AuditLog(client_id=client_id, actor_user_id=None, actor_role="client", action=action,
                        detail={"by_link": True}))
    db.commit()
    return _state(db, client_id)


@subrouter.post("/choose")
def choose(body: Choice, db: Session = Depends(get_db)):
    link = _open(db, body.token)
    if isinstance(link, JSONResponse):
        return link
    picked = set(body.channels)
    if not picked <= set(CHANNELS):
        return _error("bad_channel", 422)
    if "dzen" in picked:
        picked.add("tg")  # Дзен берет посты из Telegram-канала

    def change(client: Client) -> None:
        value = ",".join(c for c in CHANNELS if c in picked)
        if client.social_chosen != value:
            client.social_chosen = value

    return _change(db, link, "social.chosen", change)


@subrouter.post("/vk")
def connect_vk(body: VkKey, db: Session = Depends(get_db), checker: vk.Checker = Depends(vk.get_checker)):
    link = _open(db, body.token)
    if isinstance(link, JSONResponse):
        return link
    client_id = link["client_id"]
    if not (vk.OPEN or _client(db, client_id).internal):
        return _error("not_open", 403)

    def valid(session: Session) -> bool:
        if not invites.confirm(session, link["id"], client_id):
            return False
        if service_hold.is_held(session, client_id):
            session.rollback()
            raise vk.ConnectError("service_hold", 409)
        return True

    try:
        vk.connect(db, checker, client_id, link["created_by"], body.key, consent=body.consent,
                   consent_version=body.consent_version, link_valid=valid)
    except vk.ConnectError as e:
        return _error("invalid_link", 410) if e.code == "owner_only" else _error(e.code, e.status)
    return _state(db, client_id)


@subrouter.post("/vk-page")
def vk_key_page(body: VkAddress, db: Session = Depends(get_db)):
    """Ссылка на страницу ключей сообщества по его адресу (vk_page). Ничего не сохраняет."""
    link = _open(db, body.token)
    if isinstance(link, JSONResponse):
        return link
    who = str(link["client_id"])
    db.rollback()  # ответа ВКонтакте ждем без открытой транзакции
    return vk_page.find(body.address, who)


@subrouter.post("/dzen")
def save_dzen(body: DzenUrl, db: Session = Depends(get_db)):
    link = _open(db, body.token)
    if isinstance(link, JSONResponse):
        return link
    url = dzen_routes.channel_url(body.url)
    if url is None:
        return _error("bad_url", 422)

    def change(client: Client) -> str | None:
        if client.dzen_url not in (None, url):
            return "already_connected"
        client.dzen_url = url
        return None

    return _change(db, link, "dzen_saved", change)
