"""Канал клиента в Дзене (Issue #1131, docs/research/dzen-sync-check.md): /api/connections/dzen.

Дзен забирает посты из Telegram-канала сам, через своего бота, или полные статьи лентой с сайта (`dzen_feed`). Echo AI в
Дзен не обращается: адрес канала, число подписчиков и ответ Дзена о ленте называет владелец проекта. Метатег
подтверждения сайта ставим и проверяем мы (`dzen_setup`). Файл ленты в репозиторий сайта кладет `dzen_repo`, здесь
только разрешение того, кто решает: владельца проекта или вошедшего клиента.
"""
import re
import threading
from typing import Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import auth_service as svc
from echo_api import client_seat, dzen_feed, dzen_repo, dzen_setup, service_hold, tg_channel
from echo_api.api_routes import Current, current, owner, permits
from echo_api.database import get_db
from echo_api.models import AuditLog, Client, now
from echo_api.publishing import restore_guard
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
    host, via = dzen_setup.site_of(db, client_id)
    news = dzen_setup.news(db, client_id, now())
    return {"url": db.scalar(select(Client.dzen_url).where(Client.id == client_id)),
            "setup": {"site": host, "via": via, **dzen_setup.view(dzen_setup.current(db, client_id, host)),
                      "ask": news and news[0]},
            "repo": dzen_repo.view(db, client_id),
            "telegram": row.chat_username if row is not None and row.status in ("active", "needs_action") else None}


class DzenBody(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    url: StrictStr = Field(max_length=500)


@router.get("")
def get_dzen(cur: Current = Depends(current), db: Session = Depends(get_db)):
    return reply(_view(db, cur.client.id))


_slots = threading.BoundedSemaphore(4)  # чтений чужих сайтов сразу: сайт может отвечать долго


def get_reader():
    return dzen_feed.check


class Site:
    """Сайт клиента: тесты подменяют."""
    look = staticmethod(dzen_setup.look)
    wordpress = staticmethod(dzen_setup.wordpress)


def get_site():
    return Site


@router.get("/feed")
def get_feed(cur: Current = Depends(current), db: Session = Depends(get_db), reader=Depends(get_reader)):
    """Лента полных статей: где лежит и выполнены ли условия Дзена. Читает сайт клиента, поэтому отдельно от адреса."""
    where = dzen_feed.address(db, cur.client.id)
    need = {"items": dzen_feed.NEED_ITEMS, "recent": dzen_feed.NEED_RECENT, "subscribers": dzen_feed.NEED_SUBSCRIBERS}
    out = {"feed": where["feed"], "managed": where["managed"], "plugin": where["plugin"] is not None, "need": need}
    if where["wait"]:
        return reply({**out, "state": dzen_feed.BLOG_WAIT, **dzen_feed.NOTHING, "ready": False})
    if not _slots.acquire(blocking=False):
        return JSONResponse({"error": "busy"}, status_code=503, headers={"Retry-After": "10"})
    try:
        db.rollback()  # соединение с базой не держим, пока отвечает чужой сайт
        out["feed"], found = dzen_feed.fetch(where, reader)
    finally:
        _slots.release()
    return reply({**out, **found, "ready": dzen_feed.ready(found)})


def _lock(db: Session, cur: Current) -> Client:
    if not svc.lock_owner(db, cur.user.id, cur.client.id):  # проект передали другому, пока шел запрос (решение 1263)
        db.rollback()
        raise HTTPException(403, "owner_only")
    return db.get_one(Client, cur.client.id, populate_existing=True)


def _lock_giver(db: Session, cur: Current, on: bool) -> None:
    """Разрешение писать на сайт дает тот, кто решает (решение 1688), выключить может и ведущий сотрудник. Проверка
    повторяется под блокировкой: пока запрос шел, клиент мог войти в кабинет или потерять вход."""
    held = svc.lock_owner(db, cur.user.id, cur.client.id)
    if cur.role != "owner":
        held = client_seat.may_consent(db, cur.client.id, cur.user.id)
    if not held or on and not client_seat.decides(db, cur.user, cur.role, cur.client.id):
        db.rollback()
        raise HTTPException(403, "client_decides" if held else "owner_only")


def _log(db: Session, cur: Current, action: str, **detail) -> None:
    db.add(AuditLog(client_id=cur.client.id, actor_user_id=cur.user.id, actor_role="client", action=action,
                    detail=detail))


def _save(db: Session, cur: Current, url: str | None) -> None:
    client = _lock(db, cur)
    if client.dzen_url != url:
        client.dzen_url = url
        dzen_setup.forget(db, client.id)  # метатег и ответы Дзена были о прежнем канале
        _log(db, cur, "dzen_saved" if url else "dzen_removed")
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


class TagBody(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    tag: StrictStr = Field(max_length=1000)
    site: StrictStr | None = Field(default=None, max_length=300)


def _setup_host(db: Session, cur: Current, shown: str | None = None, lock=_lock) -> str:
    """Имя сайта, к которому относятся шаги. Вызывают под блокировкой проекта. shown: сайт на экране клиента. Сайт
    сменили, а вкладка открыта с прежним: отметка легла бы не на тот сайт."""
    lock(db, cur)
    client = db.get_one(Client, cur.client.id, populate_existing=True)
    host = dzen_setup.host_of(db, client.id)
    if service_hold.is_held(db, client.id, service_hold.FULL):
        raise _Refusal("service_hold", 409)
    if client.dzen_url is None:
        raise _Refusal("no_channel", 409)
    if host is None:
        raise _Refusal("no_site", 409)
    if shown is not None and shown != host:
        raise _Refusal("site_changed", 409)
    return host


class _Refusal(Exception):
    def __init__(self, code: str, status: int):
        super().__init__(code)
        self.code, self.status = code, status


def _refuse(db: Session, e: _Refusal):
    db.rollback()
    return reply({"error": e.code}, e.status)


def _writer(db: Session, cur: Current, host: str, code: str) -> tuple:
    """(доступ к WordPress, почему писать нечем). Пока сайт отвечал, проект могли остановить или передать, а канал, сайт
    и метатег сменить: сверяем под блокировкой прямо перед записью."""
    if _setup_host(db, cur) != host or dzen_setup.tag_code(db, cur.client.id, host) != code:
        return None, "busy"
    if dzen_setup.site_of(db, cur.client.id)[1] != "plugin":
        return None, None
    # не пишем: проект приостановлен, есть заявка на удаление (DATA-DELETION 4.1) или база восстановлена из копии
    if service_hold.is_held(db, cur.client.id) or restore_guard.outbound_block(db) is not None:
        return None, "paused"
    creds = dzen_setup.plugin_access(db, cur.client.id, host)
    return creds, None if creds is not None else "no_access"


def _place_tag(db: Session, cur: Current, host: str, code: str, site) -> dict:
    """Проверить метатег на сайте, а если его там нет и сайт на WordPress, поставить и проверить снова. found: что
    видно на главной; problem: почему не поставили сами. На блог на поддомене метатег кладет доставка."""
    client_id = cur.client.id
    db.rollback()  # соединение с базой не держим, пока отвечает чужой сайт
    found, problem, wrote = site.look(host, code), None, False
    if found != dzen_setup.SEEN:
        creds, problem = _writer(db, cur, host, code)
        db.rollback()
        if creds is not None:
            wrote, problem = True, dzen_setup.install(site.wordpress(creds), code)
            if problem is None:
                found = site.look(host, code)
    _lock(db, cur)
    if not dzen_setup.mark_seen(db, client_id, host, code, found, wrote):
        problem = "busy"
    db.commit()
    return {"found": found, "problem": problem}


def _checked(db: Session, cur: Current, host: str, code: str, site):
    if not _slots.acquire(blocking=False):  # метатег уже сохранен, поэтому это не отказ
        return reply({**_view(db, cur.client.id), "check": {"found": dzen_setup.NO_DATA, "problem": "busy"}})
    try:
        result = _place_tag(db, cur, host, code, site)
    except _Refusal as e:
        return _refuse(db, e)
    finally:
        _slots.release()
    return reply({**_view(db, cur.client.id), "check": result})


@router.put("/tag")
def save_tag(body: TagBody, cur: Current = Depends(owner), db: Session = Depends(get_db), site=Depends(get_site)):
    """Клиент вставил метатег из Студии: сохраняем, ставим на сайт, где есть доступ, и проверяем главную."""
    code = dzen_setup.parse(body.tag)
    if code is None:
        return reply({"error": "bad_tag"}, 422)
    try:
        host = _setup_host(db, cur, body.site)
    except _Refusal as e:
        return _refuse(db, e)
    dzen_setup.change(db, cur.client.id, host, cur.user.id, tag_code=code)
    _log(db, cur, "dzen_tag_saved")
    db.commit()
    return _checked(db, cur, host, code, site)


@router.post("/tag/check")
def check_tag(cur: Current = Depends(owner), db: Session = Depends(get_db), site=Depends(get_site)):
    try:
        host = _setup_host(db, cur)
    except _Refusal as e:
        return _refuse(db, e)
    code = dzen_setup.tag_code(db, cur.client.id, host)
    if not code:
        return _refuse(db, _Refusal("no_tag", 409))
    return _checked(db, cur, host, code, site)


class StepsBody(BaseModel):
    """Что клиент видит в Студии. Присылают только то, что изменилось."""
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    site: StrictStr | None = Field(default=None, max_length=300)
    site_confirmed: StrictBool | None = None
    subscribers: StrictInt | None = Field(default=None, ge=0, le=100_000_000)
    status: Literal["none", "sent", "accepted", "rejected"] | None = None


@router.put("/steps")
def save_steps(body: StepsBody, cur: Current = Depends(owner), db: Session = Depends(get_db)):
    try:
        host = _setup_host(db, cur, body.site)
    except _Refusal as e:
        return _refuse(db, e)
    values: dict = {}
    if body.site_confirmed is not None:
        values["site_confirmed_at"] = now() if body.site_confirmed else None
    if body.subscribers is not None:
        values["subscribers"] = body.subscribers
    if body.status is not None:
        values["feed_status"] = None if body.status == "none" else body.status
        _log(db, cur, "dzen_feed_status", status=body.status)
    if values:
        dzen_setup.change(db, cur.client.id, host, cur.user.id, **values)
    db.commit()
    return reply(_view(db, cur.client.id))


class RepoBody(BaseModel):
    """Разрешение поставить ленту файлом в репозиторий. version: какой текст человек видел, site: о каком сайте."""
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    version: StrictStr = Field(max_length=32)
    site: StrictStr = Field(max_length=300)


@router.put("/repo")
def allow_repo(body: RepoBody, cur: Current = Depends(current), db: Session = Depends(get_db)):
    permits(True, cur, db)
    try:
        _setup_host(db, cur, body.site, lambda db, cur: _lock_giver(db, cur, True))
        if service_hold.is_held(db, cur.client.id):  # на сайт клиента не пишем уже на легкой ступени
            raise _Refusal("service_hold", 409)
        if body.version != dzen_repo.VERSION:
            raise _Refusal("consent_outdated", 409)
        where = dzen_repo.place(db, cur.client.id)
        if where is None:
            raise _Refusal("no_access", 409)
    except _Refusal as e:
        return _refuse(db, e)
    dzen_repo.allow(db, cur.client.id, cur.user.id, where)
    db.commit()
    return reply(_view(db, cur.client.id))


@router.delete("/repo")
def forbid_repo(cur: Current = Depends(current), db: Session = Depends(get_db)):
    """Выключить можно и под остановкой."""
    permits(False, cur, db)
    _lock_giver(db, cur, False)
    dzen_repo.forbid(db, cur.client.id, cur.user.id)
    db.commit()
    return reply(_view(db, cur.client.id))
