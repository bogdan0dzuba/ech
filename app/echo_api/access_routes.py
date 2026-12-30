"""Ссылка на подключение аналитики одного сайта. Вход в кабинет здесь не выполняется."""
import logging
import secrets
import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy import select

from echo_api import (
    access_github,
    access_page,
    access_providers,
    access_site,
    access_social,
    access_telegram,
    account_switch,
    connections,
    first_collect,
    google_oauth,
    google_site,
    projects,
    service_hold,
    site_check,
    site_setup,
)
from echo_api import access_invites as invites
from echo_api import yandex_oauth as y
from echo_api.api_routes import Current, _site, owner, still_owner
from echo_api.auth_routes import nonce_cookie
from echo_api.config import get_settings
from echo_api.database import get_db
from echo_api.domain_names import shown_host
from echo_api.models import AppUser, AuditLog, Client, Membership, Site
from echo_api.support import ADMIN_ROLES

log = logging.getLogger("echo_api.access")
ASKER_NAME = 80  # длинное название не вытесняет с экрана телефона слова о том, кто просит доступ
router = APIRouter()
router.add_api_route("/access-link", access_page.page, methods=["GET"])
router.include_router(access_telegram.subrouter)
router.include_router(access_social.subrouter)
router.include_router(access_site.subrouter)
router.include_router(access_github.subrouter)


class Target(BaseModel):
    model_config = ConfigDict(extra="forbid")
    domain: str = Field(min_length=1, max_length=255)


class Setup(BaseModel):
    """Согласие сотрудника на показанный у кнопки список действий настройки сайта (`site_setup.CONSENT`)."""
    model_config = ConfigDict(extra="forbid")
    version: str = Field(max_length=20)
    actions: list[str] = Field(max_length=len(site_setup.CONSENT))


class Seen(Target):
    # номер действующей ссылки с экрана, null: ее не было. Нет поля: вкладка с прежней версией кабинета, не сверяем
    link: uuid.UUID | None = None

    def seen(self):
        return self.link if "link" in self.model_fields_set else invites.ANY


class Issue(Seen):
    # настройка начнется сама, как только клиент подтвердит доступ (Issue #1206). null: только ссылка
    setup: Setup | None = None
    # прежний доступ к Яндексу потерян насовсем: снять выбранные счетчик и сайт Вебмастера (`access_providers.forget`)
    forget: StrictBool = False
    # блог, имя которого показали у кнопки (`access_site.blog_offer`): запись домена клиент увидит по этой же ссылке
    blog: str | None = Field(default=None, max_length=300)
    # рядом с блогом сказано, что на нем будет счетчик сайта (`site_setup.allow_blog`)
    blog_counter: StrictBool = False


class Blog(Target):
    blog: str = Field(min_length=1, max_length=300)
    blog_counter: StrictBool = False


class Secret(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(min_length=32, max_length=80)


class Step(Secret):
    provider: Literal["yandex", "google"]


class Start(Step):
    # человек на странице разрешил создать в своем аккаунте недостающее для этого сайта
    create: StrictBool = False
    # страница показала слова про счетчик Метрики: без них право на него не просим, даже если выключатель уже включен
    counter: StrictBool = False
    # страница сказала, что сайт добавим в Search Console сами: без этих слов прав на запись у Google не просим
    add: StrictBool = False


def _project(request: Request, cur: Current = Depends(owner), db=Depends(get_db)):
    # Выбор вкладки обязателен. Cookie могли изменить в другой вкладке.
    if projects.parse_id(request.headers.get(projects.HEADER)) != cur.client.id:
        raise HTTPException(409, "select_project")
    return cur


def _target(db, cur, domain=None):
    site = _site(db, cur.client.id)
    try:
        own = invites.domain_of(site.url) if site else None
        same = own is not None and (domain is None or invites.domain_of(domain) == own)
    except ValueError:  # не имя хоста: UnicodeError из idna тоже ValueError
        same = False
    if not same:
        raise HTTPException(409, "site_changed")
    return own


def _status(db, cur, domain):
    """Состояние для сотрудника. `lost`: по ссылке подключали, а доступ больше не работает: клиент отозвал права
    (вернуть можно и по той же ссылке) или сервис отключили в кабинете (причина `disconnected`, нужна новая ссылка).
    Ссылка кончилась (`ended`): незавершенные шаги это «не подключено», клиента по ним никто не ждет."""
    last, site = invites.statuses(db, cur.client.id), _site(db, cur.client.id)
    if last is None or last["domain"] != domain:
        last = {"id": None, "active": False, "ended": None, "created_at": None, "expires_at": None, "steps": {},
                "repo": None}
    out = {"id": str(last["id"]) if last["active"] else None, "active": last["active"],
           "ended": last["ended"], "domain": domain, "expires_at": last["expires_at"],
           "reasons": {}, "google_available": google_oauth.configured()}
    for provider in invites.PROVIDERS:
        step = last["steps"].get(provider, {"status": "missing" if not last["active"] else "pending", "reason": None})
        conn = connections.get(db, cur.client.id, provider=provider)
        state = step["status"]
        off = _disconnected(conn, last["created_at"])
        busy = ("waiting", "failed", "missing") if last["active"] else ("failed", "missing")
        if conn is not None and conn.status == "active":
            state = "connected"
        elif state == "connected" or (
                conn is not None and conn.status == "needs_action" and conn.delegated_domain and state not in busy):
            state = "lost"
        elif not last["active"] and state in ("pending", "waiting"):
            state = "missing"
        known = "unproven" if step["reason"] == "unproven_kept" else step["reason"]
        reason = known if state == step["status"] or (state == "connected" and known == "unproven") else None
        if off:
            state, reason = "lost", "disconnected"
        if provider == "yandex" and state == "connected":
            reason = "unproven" if access_providers.unproven(db, conn, site) else None  # сайт могли уже добавить
        elif state == "connected" and not conn.delegated_domain:
            reason = None  # сотрудник подключил сервис сам, предупреждение о ссылке устарело
        out[provider], out["reasons"][provider] = state, reason
        if provider == "google":
            out["google_gap"] = access_providers.google_gap(conn)
            out["google_gap_skipped"] = bool(out["google_gap"]) and step["status"] == "skipped"
            notes = access_providers.google_notes(conn, site, site_check.last(db, cur.client.id))
            checked, adding = google_site.progress(db, conn, site)
            if reason == "unproven" and checked:
                out["reasons"][provider] = reason = None  # сотрудник уже подтвердил, что это аккаунт клиента
            if adding and notes["gsc"] == "none":
                notes["gsc"] = None  # шаг называет карточка «Сайт в Google», вторая просьба с ней спорит
            out["google_notes"] = notes
            # клиент вошел, а сайта в его аккаунте нет; «missing» без шага значит, что его еще не спрашивали
            asked = provider in last["steps"] and step["status"] == "missing"
            out["google_missing"] = asked and state == "missing" and reason is None
    out.update(access_telegram.staff_state(db, cur.client.id, last["active"]))
    out.update(access_social.staff_state(db, cur.client.id))
    out.update(access_site.staff_state(db, cur.client.id, last["active"]))
    out.update(access_github.staff_state(db, cur.client.id, last if last["created_at"] is not None else None))
    return out


@router.get("/api/access-link")
def status(cur: Current = Depends(_project), db=Depends(get_db)):
    return _status(db, cur, _target(db, cur))


def _begin_setup(db, cur, consent):
    """Запустить настройку сайта в той же транзакции, что и ссылка (решение 1322). Идущую или законченную не трогаем.
    Возвращает, запущена ли."""
    try:
        return site_setup.start(db, cur.client.id, user_id=cur.user.id, actions=consent.actions,
                                version=consent.version, with_link=True) is not None
    except site_setup.Refused as e:
        db.rollback()
        raise HTTPException(e.status, e.code) from None


@router.post("/api/access-link")
def issue(body: Issue, cur: Current = Depends(_project), db=Depends(get_db),
          runner=Depends(site_setup.get_runner), deps=Depends(site_setup.get_deps)):
    domain = _target(db, cur, body.domain)
    if service_hold.is_held(db, cur.client.id):
        raise HTTPException(409, "service_hold")
    if body.setup is not None and set(body.setup.actions) & set(site_setup.SEPARATE):
        raise HTTPException(422, "bad_action")  # эти действия спрашивают отдельной кнопкой
    still_owner(db, cur)
    try:
        ident, token = invites.issue(db, cur.client.id, domain, cur.user.id,
                                     ask=("yandex",) if access_site.extendable(db, cur.client.id) else (),
                                     seen=body.seen())
    except invites.Changed:
        raise HTTPException(409, "link_changed") from None
    except ValueError:
        raise HTTPException(409, "site_changed") from None
    if body.forget:
        conn = connections.get(db, cur.client.id, lock=True)
        site = db.scalar(select(Site).where(Site.client_id == cur.client.id).with_for_update()
                         .execution_options(populate_existing=True))
        if not access_providers.forget(db, site, conn):
            raise HTTPException(409, "still_connected")
        invites.restart(db, ident)  # это отключение сделано ради новой ссылки, она действует после него
    started = body.setup is not None and _begin_setup(db, cur, body.setup)
    if body.blog:  # не вышло: ссылка все равно нужна, а карточка покажет, что блога нет
        access_site.begin_blog(db, cur.client, cur.user.id, body.blog, body.blog_counter)
    db.add(AuditLog(client_id=cur.client.id, actor_user_id=cur.user.id, actor_role="client",
                    action="access.issue", object_id=str(ident), detail={"forget": body.forget}))
    db.commit()
    if started:
        site_setup.submit(cur.client.id, runner, deps)
    return {**_status(db, cur, domain), "url": get_settings().api_origin + "/access-link#" + token}


@router.post("/api/access-link/blog")
def add_blog(body: Blog, cur: Current = Depends(_project), db=Depends(get_db)):
    """Завести предложенный блог, когда ссылка уже выдана: клиент увидит запись домена по ней же."""
    domain = _target(db, cur, body.domain)
    still_owner(db, cur)  # клиент до сайта, как в `put_site`: журнал и блог ссылаются на клиента
    if service_hold.is_held(db, cur.client.id):  # под блокировкой: остановка могла прийти, пока ждали
        db.rollback()
        raise HTTPException(409, "service_hold")
    last = invites.statuses(db, cur.client.id)  # ссылку отозвали в другом окне: записи по ней клиент не увидит
    if (last is None or not last["active"] or last["domain"] != domain
            or not access_site.begin_blog(db, cur.client, cur.user.id, body.blog,
                                              body.blog_counter)):
        db.rollback()
        raise HTTPException(409, "blog_offer_changed")
    db.commit()
    return _status(db, cur, domain)


@router.post("/api/access-link/revoke")
def revoke(body: Seen, cur: Current = Depends(_project), db=Depends(get_db)):
    domain = _target(db, cur, body.domain)
    still_owner(db, cur)
    try:
        invites.revoke(db, cur.client.id, body.seen())
    except invites.Changed:
        raise HTTPException(409, "link_changed") from None
    db.add(AuditLog(client_id=cur.client.id, actor_user_id=cur.user.id, actor_role="client",
                    action="access.revoke"))
    db.commit()
    return _status(db, cur, domain)


def _disconnected(conn, created_at):
    """Сервис отключили в кабинете уже после выпуска ссылки: сама ссылка такое подключение не возобновляет."""
    return (conn is not None and conn.status == "revoked" and conn.revoked_at is not None
            and created_at is not None and conn.revoked_at > created_at)


def _gap(db, client_id):
    return access_providers.google_gap(connections.get(db, client_id, provider="google"))


def _step(db, data, provider):
    """Шаг для страницы клиента по настоящему состоянию доступа, а не по отметке ссылки. connected: доступ работает,
    кто бы его ни дал (`tried`: почему не удалась последняя попытка его изменить; `gap`: каких прав Google не хватает;
    `ask`: Яндекс работает на чтение, и ссылка просит разрешить добавить недостающее);
    lost: права пропали, клиент может вернуть их здесь же; off: сервис отключили в кабинете, нужна новая ссылка."""
    step, conn = data["steps"][provider], connections.get(db, data["client_id"], provider=provider)
    if conn is not None and conn.status == "active":
        if gap := _gap(db, data["client_id"]) if provider == "google" else []:
            return {"status": "connected", "reason": step["reason"], "gap": gap,
                    "gap_skipped": step["status"] == "skipped"}
        more = provider == "yandex" and access_site.extendable(db, data["client_id"])
        ask = provider == "yandex" and access_site.yandex_asks(db, data)
        # «попробуйте еще раз» говорим, только когда на странице есть кнопка; о чужом аккаунте всегда
        failed = step["reason"] not in (None, "unproven")
        tried = step["reason"] if failed and (more or step["reason"] == "other_account") else None
        doubt = step["reason"] in ("unproven", "unproven_kept")
        return {"status": "connected", "reason": "unproven" if doubt else None,
                **({"tried": tried} if tried else {}), **({"ask": True} if ask else {})}
    if _disconnected(conn, data["created_at"]):
        return {"status": "off", "reason": None}
    if step["status"] == "connected":
        return {"status": "lost", "reason": None}
    return step


def _opened(db, token):
    data = invites.lookup(db, token)
    if not data:
        raise HTTPException(410, "invalid_link")
    return data


def _plain(value):
    """Яндекс считает точку, дефис и подчеркивание в логине одним знаком."""
    return value.strip().lower().replace(".", "-").replace("_", "-")


def _asker(db, data):
    """Кто выпустил ссылку, для страницы клиента. Ссылку выпускает владелец любого проекта, поэтому от имени сотрудника
    страница говорит, только если он сотрудник и сейчас (`staff`). Иначе название проекта, которое человек пишет сам, и
    его почта или логин с маской. Аккаунта нет или он отключен: `hint` пуст, кто просит,
    подтвердить нельзя; без аккаунта название и сверить не с чем, его тоже нет."""
    user = db.get(AppUser, data["created_by"]) if data["created_by"] else None
    if user is None:
        return {"staff": False, "project": None, "hint": None}
    live = user.disabled_at is None
    if live and user.platform_role in ADMIN_ROLES:
        return {"staff": True}
    project = db.scalar(select(Client.name).where(Client.id == data["client_id"]))
    # первый проект назван именем, адресом или логином человека: рядом с маской такое название бы ее раскрыло
    own = (user.display_name, user.yandex_login, user.email, user.yandex_email)
    if "@" in project or _plain(project) in {_plain(value.partition("@")[0]) for value in own if value}:
        project = None
    return {"staff": False, "project": project and project[:ASKER_NAME],
            "hint": account_switch.account_hint(user) if live else None}


def _view(db, token):
    data = _opened(db, token)
    held = service_hold.is_held(db, data["client_id"])  # доступ не сохранится (`_save`): страница ничего не просит
    steps = {p: _step(db, data, p) for p in data["steps"]}
    return {"domain": data["domain"], "name": shown_host(data["domain"]), "held": held,
            "asker": _asker(db, data), **steps,
            "yandex_extend": access_site.extendable(db, data["client_id"]) and (
                "ask" in steps["yandex"] or "tried" in steps["yandex"]
                or access_site.login_helps(db, data["client_id"])),
            "google_available": google_oauth.configured(),
            "google_ga4": google_oauth.GA4_SCOPE in (google_oauth.requested_scopes() or ()),
            "counter_offered": y.write_enabled(), "google_add": google_site.wanted(db, data["client_id"]),
            "telegram": access_telegram.page_state(db, data["client_id"]),
            "social": access_social.page_state(db, data["client_id"]),
            "site": access_site.page_state(db, data["client_id"], data),
            "github": access_github.page_state(db, data["client_id"], data)}


@router.post("/access-link/status")
def public_status(body: Secret, db=Depends(get_db)):
    return _view(db, body.token)


def _late(db, body):
    """Шаг не изменился: пока шел запрос, его завершили в другом браузере или кончилась ссылка. Называем, что именно."""
    db.rollback()
    data = _opened(db, body.token)
    _refuse_done(_step(db, data, body.provider))
    raise HTTPException(410, "invalid_link")


def _refuse_done(step):
    """Шаг завершили раньше, например в другом браузере: ссылка при этом действует, страница перечитает шаги."""
    if step["status"] == "connected":
        raise HTTPException(409, "step_done")
    if step["status"] == "off":
        raise HTTPException(409, "disconnected")


@router.post("/access-link/skip")
def skip(body: Step, db=Depends(get_db)):
    data = _opened(db, body.token)
    step = _step(db, data, body.provider)
    if not (step.get("gap") or step.get("ask")):  # от недостающего разрешения можно отказаться, доступ останется
        _refuse_done(step)
    if not invites.skip(db, body.token, body.provider, again=step["status"] in ("connected", "lost")):
        _late(db, body)
    if service_hold.is_held(db, data["client_id"]):  # под блокировкой клиента: остановка могла прийти только что
        db.rollback()
        raise HTTPException(409, "service_hold")
    db.commit()
    return _view(db, body.token)


def _cookie(provider, invite_id):
    """Своя у каждой ссылки: клиент с двумя сайтами входит в двух вкладках, и второй вход не сбивает первый."""
    return nonce_cookie("__Host-echo-access-" + provider, None if invite_id is None else str(invite_id))


@router.post("/access-link/start")
def start(body: Start, db=Depends(get_db)):
    browser = secrets.token_urlsafe(32)
    data = _opened(db, body.token)
    add = body.provider == "google" and body.create and body.add and google_site.wanted(db, data["client_id"])
    create = add or (body.create and body.provider == "yandex")
    counter = create and body.provider == "yandex" and body.counter and y.write_enabled()
    if service_hold.is_held(db, data["client_id"]):
        raise HTTPException(409, "service_hold")
    step = _step(db, data, body.provider)
    more = (create and body.provider == "yandex" and step["status"] == "connected"
            and access_site.extendable(db, data["client_id"]))
    if not (step.get("gap") or more):
        _refuse_done(step)
    state = invites.begin(db, body.token, body.provider, browser, create, counter,
                          again=step["status"] in ("connected", "lost"), live=bool(step.get("gap")))
    if not state:
        _late(db, body)
    try:
        url = access_providers.start(body.provider, state, counter=counter, add=add)
    except (RuntimeError, ValueError):
        raise HTTPException(503, "not_configured") from None
    db.commit()
    response = JSONResponse({"url": url})
    response.set_cookie(_cookie(body.provider, data["id"]), browser, max_age=invites.STATE_TTL,
                        path="/", secure=True, httponly=True, samesite="lax")
    return response


def _save(db, data, provider, found):
    """Сохранение после ответа сервиса. Пока он отвечал, могли отозвать ссылку, сменить домен, снять сотрудника с
    проекта или остановить работу: все проверяется заново под блокировками. Возвращает (состояние, причина) или None."""
    cid = data["client_id"]
    # порядок блокировок: человек, клиент, ссылка (как в put_site), подключение, сайт (как в connections.revoke)
    user = db.scalar(select(AppUser).where(AppUser.id == data["actor_id"]).with_for_update(key_share=True))
    if not invites.confirm(db, data["id"], cid):
        return None
    if not invites.current(db, data["id"], provider, data["attempt"]):
        raise access_providers.AccessError("superseded")
    member = db.scalar(select(Membership.user_id).where(
        Membership.client_id == cid, Membership.user_id == data["actor_id"], Membership.role == "owner")
        .with_for_update())
    if user is None or user.disabled_at is not None or member is None or service_hold.is_held(db, cid):
        return None
    conn = connections.get(db, cid, lock=True, provider=provider)
    if _disconnected(conn, data["created_at"]):  # отключили, пока клиент входил: сами не возобновляем
        raise access_providers.AccessError("disconnected")
    site = db.scalar(select(Site).where(Site.client_id == cid).with_for_update()
                     .execution_options(populate_existing=True))
    # доступ потерян и дан заново по другой ссылке: сомнение относилось к нему же
    doubt = data["doubt"] or (provider == "google" and conn is not None and bool(conn.delegated_domain)
                              and invites.doubted(db, cid, provider))
    return access_providers.save(db, provider, found, cid, user, conn, site, data["create_allowed"], doubt)


def callback(request, db, provider, gateway, api, collector, deps, resume=None, prober=None,
             added=None):
    """Возврат из сервиса по ссылке. Сеансы кабинета этого браузера не читаются и не меняются.
    added(client_id, user_id): после Google добавить сайт в Search Console, если его там нет (google_site).
    resume(client_id): продолжить настройку сайта после Яндекса. prober: проверка сайта перед выбором ресурса GA4."""
    response = RedirectResponse("/access-link", status_code=303, headers={"Referrer-Policy": "no-referrer"})
    query = request.query_params
    name = _cookie(provider, invites.of_state(db, query.get("state", ""), provider))
    data = invites.claim(db, query.get("state", ""), provider, request.cookies.get(name, ""))
    db.commit()  # state погашен насовсем; дальше вызовы сервиса, строки базы не держим
    if not data:  # вход устарел или начат в другом браузере: страница объяснит, что ссылка действует и вход повторяют
        response.headers["location"] = "/access-link?login=" + provider
        return response
    response.delete_cookie(name, secure=True, httponly=True, samesite="lax")
    result, reason, code = "failed", None, query.get("code")
    try:
        if "error" in query or not code:
            raise access_providers.AccessError("denied")
        found = access_providers.fetch(provider, code, gateway, api, data["counter"])
        if prober is not None:
            found = access_providers.look_at_site(db, data["client_id"], found, prober)
        result, reason = _save(db, data, provider, found) or ("failed", None)
    except access_providers.AccessError as e:
        reason = e.reason
    except Exception as e:  # noqa: BLE001 - в тексте может быть токен или адрес, в журнал идет только вид сбоя
        log.warning("подключение по ссылке не сохранено (%s)", type(e).__name__)
        reason = "unavailable"
    if result == "failed":
        db.rollback()  # частично записанные токены не остаются
    cid = data["client_id"]
    # доступ работает и после неудачи: это был дозапрос недостающего права, прежний остался
    live = connections.get(db, cid, provider=provider)
    again = result == "connected" or (live is not None and live.status == "active")
    if reason != "superseded" and not invites.finish(db, data["id"], cid, provider, result, reason,
                                                     again=again, attempt=data["attempt"]) and result == "failed":
        reason = "superseded"  # клиент тем временем начал вход заново: ответ прежнего ничего не меняет
    if reason == "superseded":
        response.headers["location"] = "/access-link?login=" + provider
    db.add(AuditLog(client_id=cid, actor_role="system", action="access.callback", object_id=str(data["id"]),
                    detail={"provider": provider, "result": result, "reason": reason,
                            "create_allowed": data["create_allowed"], "counter": data["counter"]}))
    db.commit()
    if result == "connected":
        sources = first_collect.YANDEX if provider == "yandex" else first_collect.GOOGLE
        first_collect.safely(cid, sources, collector, deps)
        if resume is not None:
            resume(cid)
        if added is not None:
            added(cid, data["actor_id"])
    return response
