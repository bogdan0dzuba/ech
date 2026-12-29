"""Клиентский API кабинета (/api/*). Клиент берется из членства пользователя в сессии, не из запроса."""
import re
from datetime import timedelta
from ipaddress import ip_address
from typing import Annotated, Literal
from urllib.parse import quote, unquote, urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr
from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from echo_api import (
    access,
    account_switch,
    client_seat,
    client_slug,
    connections,
    crypto,
    domain_names,
    first_collect,
    google_oauth,
    lead_goals,
    mfa,
    owner_guard,
    page_watch_gate,
    projects,
    repo_access,
    resource_match,
    service_activation,
    service_hold,
    session_cookie,
    shown_version,
    site_check,
    site_edit,
    site_health,
    site_off,
    site_plan_service,
    site_setup,
    team_project,
    tg_channel,
    wp_credentials,
)
from echo_api import auth_service as svc
from echo_api import blog as client_blog
from echo_api import brief as brief_svc
from echo_api import support as support_mod
from echo_api import webmaster as wm
from echo_api import yandex_oauth as y
from echo_api.auth_routes import NONCE_COOKIE, OAUTH_PATH, nonce_cookie, put_cookie
from echo_api.config import Settings, get_settings
from echo_api.database import get_db
from echo_api.db_locks import client_first, person_first
from echo_api.gateway import YandexGateway, get_gateway
from echo_api.google_api import gsc_matches
from echo_api.models import AppUser, AuditLog, Client, ClientBlog, Membership, Site, now
from echo_api.site_check import Prober, get_prober
from echo_api.yandex_api import MAX_ITEMS as YANDEX_MAX_ITEMS
from echo_api.yandex_api import ApiError, YandexApi, get_api, host_of

router = APIRouter(prefix="/api")


class Current:
    support = None  # SupportSession, если админ смотрит кабинет в режиме «поддержка»

    def __init__(self, user, session, client, role):
        self.user, self.session, self.client, self.role = user, session, client, role

    @property
    def outsider(self) -> bool:
        """Чужой кабинет на чтение: режим «поддержка» или просмотр сотрудником (решение 1666). Числа Google скрыты."""
        return self.support is not None or self.role == "viewer"


def _login(request: Request, db: Session, settings: Settings):
    """Человек и серверная сессия из cookie или 401. Роль и отключение читаются из базы на каждый запрос."""
    raw = session_cookie.token(request.scope, settings)
    found = svc.user_for_session(db, raw, settings)
    if found is None:
        raise HTTPException(401, "unauthorized")
    user, sess, touched = found
    account_switch.check_header(request, user)  # вкладка под прежним аккаунтом после смены аккаунта: 409
    return raw, user, sess, touched


class Account:
    """Человек без выбранного проекта: маршруты аккаунта (список и создание проектов, Issue #436)."""

    def __init__(self, user, session):
        self.user, self.session = user, session


def account(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> Account:
    """Вход без проекта. Режим «поддержка» эти маршруты не открывает: проекты админа и чужой кабинет не смешиваются."""
    raw, user, sess, touched = _login(request, db, settings)
    support = support_mod.active(db, request, user)
    if support is not None and mfa.session_ok(db, user, sess):
        raise HTTPException(403, "support_forbidden")
    mfa.check_session(db, user, sess)
    if touched or session_cookie.outdated(request.scope, settings):
        session_cookie.put_session(response, raw, settings, svc.seconds_left(sess))
    return Account(user, sess)


# Ответ каждого маршрута с `current` называет клиента, по которому он выполнен, и признак поддержки (A10-01, Issue
# #623): кабинет сверяет их с проектом вкладки и при расхождении отбрасывает ответ и перечитывает /api/me. Заголовки
# ставит `guard` в main.py, в том числе на ответы с ошибкой.
CLIENT_HEADER = "X-Echo-Client"
SUPPORT_HEADER = "X-Echo-Support"
_READ = ("GET", "HEAD")


def _asked(request: Request) -> str:
    raw = request.headers.get(projects.HEADER)
    return raw.strip() if raw is not None else ""


def _served(request: Request, client, support: bool) -> None:
    request.state.echo_served = (str(client.id), support)


def _project_of(request: Request, db: Session, user, verified: bool = True) -> tuple:
    """Проект запроса из членств человека (решение 107) или открытый сотруднику (`team_project.role_in`): заголовок
    вкладки, иначе cookie «по умолчанию», иначе самый старый. Проект из заголовка, где человека нет, и несуществующий
    неразличимы: 404 project_not_found. Устаревший id в cookie молча заменяется самым старым проектом: так
    бывает после выхода человека из проекта.

    Изменяющий запрос без заголовка (A10-01, Issue #623) у человека с несколькими проектами и у админа платформы
    (у него бывает режим «поддержка» в другой вкладке и его конец) получает 400 project_required: проект по cookie или
    самый старый мог бы оказаться не тем, что показан на экране. У человека с одним проектом выбора нет.

    verified=False: приложение подключено, а код в этой сессии не введен. Открыты только свои проекты (решение 1666)."""
    role_in = team_project.role_in if verified else lambda *_: None
    items = projects.memberships(db, user)
    asked = _asked(request)
    hint = projects.parse_id(request.cookies.get(projects.COOKIE))
    if not items and not asked:
        # сотрудник без своих проектов: новая вкладка открывает сайт, выбранный в прежней
        found = role_in(db, user, hint) if request.method in _READ else None
        if found is None:
            raise HTTPException(403, "no_client")
        return found
    if asked:
        # непонятный id не равен «без заголовка»
        found = projects.find(items, asked) or role_in(db, user, projects.parse_id(asked))
        if found is None and not items:
            raise HTTPException(403, "no_client")
        if found is None:
            raise HTTPException(404, "project_not_found")
        return found
    if request.method not in _READ and (len(items) > 1 or user.platform_role in support_mod.ADMIN_ROLES):
        raise HTTPException(400, "project_required")
    return projects.pick(items, hint) or role_in(db, user, hint) or items[0]


ACTIVE_EVERY = timedelta(minutes=10)


def mark_active(db: Session, user_id, client_id) -> None:
    """Последняя активность человека в кабинете этого клиента (решение 945): только его собственный запрос к кабинету
    (режим поддержки сюда не доходит, админка и фоновые процессы не зовут `current`). Запись не чаще раза в
    ACTIVE_EVERY, коротким commit, чтобы не держать строку membership до конца запроса. commit и когда обновлено 0
    строк: дождавшись соседнего запроса, UPDATE ничего не меняет, но строку держит, и передача проекта встает с ним
    накрест (Issue #1750). Зовется в зависимости `current` до тела маршрута: этот commit фиксирует и то, что сессия
    базы накопила раньше в зависимостях (сейчас только продление сессии входа); маршрут свои изменения коммитит сам."""
    at = now()
    db.execute(update(Membership).where(
        Membership.user_id == user_id, Membership.client_id == client_id,
        or_(Membership.last_active_at.is_(None), Membership.last_active_at < at - ACTIVE_EVERY))
        .values(last_active_at=at))
    db.commit()


def current(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> Current:
    raw, user, sess, touched = _login(request, db, settings)
    support = support_mod.active(db, request, user)
    if support is not None and not mfa.session_ok(db, user, sess):
        support = None  # с подключенным приложением чужой кабинет только из сессии с кодом (Issue #64): иначе свой
    if support is not None:  # режим «поддержка»: кабинет выбранного клиента, только чтение (Issue #90)
        client = db.get(Client, support.client_id)
        if client is None:
            raise HTTPException(403, "no_client")
        _served(request, client, True)
        # Вкладка своего проекта при поддержке в другой вкладке (A10-01, Issue #623): заголовок другого проекта не
        # подменяется клиентом поддержки, а дает 409, и вкладка перечитывает /api/me. /api/me отвечает всегда: он
        # и показывает вкладке, что браузер в режиме поддержки.
        asked = _asked(request)
        if asked and request.url.path != "/api/me" and projects.parse_id(asked) != support.client_id:
            raise HTTPException(409, "project_mismatch")
        support_mod.restrict(db, request, support, user)
        cur = Current(user, sess, client, "support")
        cur.support = support
        return cur
    if request.url.path != "/api/me":
        # свой кабинет админа с подключенным приложением тоже только с кодом TOTP (приемка PR 325, решения 82 и 93): у
        # super_admin это клиент «Echo AI». /api/me отвечает всегда: по admin_mfa кабинет покажет ввод кода
        mfa.check_session(db, user, sess)
    client, role = _project_of(request, db, user, mfa.session_ok(db, user, sess))
    _served(request, client, False)
    if role == "viewer":
        support_mod.restrict_viewer(request)
        if not support_mod.outside_cabinet(request):  # /api/me грузит и управление: это еще не просмотр
            team_project.note_view(db, user, client)
    if request.url.path != "/api/me":  # /api/me грузит и админка (SessionProvider): это не активность в кабинете
        mark_active(db, user.id, client.id)
    if role == "owner" and request.method not in _READ:
        owner_guard.watch(db, user.id, client.id)  # после фиксаций выше: сверяется первая фиксация самого маршрута
    if touched or session_cookie.outdated(request.scope, settings):  # новый срок или прежнее имя cookie
        session_cookie.put_session(response, raw, settings, svc.seconds_left(sess))
    return Current(user, sess, client, role)


def owner(cur: Current = Depends(current)) -> Current:
    """Подключение, отключение и сайт меняет только владелец клиента."""
    if cur.role != "owner":
        raise HTTPException(403, "owner_only")
    return cur


def still_owner(db: Session, cur: Current) -> None:
    """Проект передали другому сотруднику, пока запрос ждал: прежний владелец ничего не меняет. Человек и клиент под
    блокировкой до конца транзакции. Вызывать до блокировки остальных строк (порядок в db_locks)."""
    if not svc.lock_owner(db, cur.user.id, cur.client.id):
        db.rollback()
        raise HTTPException(403, "owner_only")


def decider(cur: Current = Depends(current), db: Session = Depends(get_db)) -> Current:
    """Согласие клиента: статьи и разрешение менять его сайт. Пока клиент не вошел в кабинет, который завел сотрудник,
    решает сотрудник, после входа только клиент (client_seat)."""
    if not client_seat.decides(db, cur.user, cur.role, cur.client.id):
        raise HTTPException(403, "client_decides" if cur.role == "owner" else "owner_only")
    return cur


def permits(on: bool, cur: Current, db: Session) -> None:
    """Разрешение менять сайт: включает тот, кто решает (decider), выключить может и ведущий сотрудник."""
    if on or cur.role != "owner":
        decider(cur, db)


def _site_view(site, db=None):
    if site is None:
        return None
    return {
        "url": site.url,
        "engine": site.engine,
        "metrika_counter_id": None if site.metrika_counter_id is None else str(site.metrika_counter_id),
        "webmaster_host_id": site.webmaster_host_id,
        "gsc_site_url": site.gsc_site_url,  # Google (Issue #332): null = не выбрано
        "ga4_property_id": site.ga4_property_id,
        # человек сам отказался от GA4 (#1046): кабинет не подставляет ресурс заранее. Поле есть только после отказа
        **({"ga4_declined": True} if db is not None and site.ga4_property_id is None
           and resource_match.ga4_declined(db, site.client_id) else {}),
        # цели Метрики, которые клиент считает заявками (Issue #603): только для текущего счетчика; [] = не выбраны
        "lead_goal_ids": [str(i) for i in lead_goals.chosen(site)],
        # кто их выбрал (human, auto) или почему их нет (declined, no_goals, unclear); null = еще не смотрели (#2005)
        "lead_goals_state": lead_goals.state(site),
        # где выходят статьи по ответу клиента (решение 768): path, subdomain, none; null = клиент еще не ответил
        "blog_place": site.blog_place,
        "blog_url": site.blog_url,  # только у path: адрес раздела на основном сайте
        # блог на Тильде подключен админом (#807): при ответе path статьи ставим мы; проект и адрес не отдаем
        "tilda_connected": site.tilda_project_id is not None,
        # права на сайт Вебмастера по последней проверке и последнему сбору: ok, needs_confirm, host_missing, checking,
        # unavailable; null = нет данных (Issue #454). Без db поле не передается.
        # webmaster_by_setup: права подтвердит наша настройка, когда на сайте появится код
        **({"webmaster_rights": site_health.webmaster_rights(db, site),
            "webmaster_by_setup": site_setup.confirms_webmaster(db, site)} if db is not None else {}),
        # доступ к репозиторию сайта сохранен (любое состояние, кроме отключенного): публикатор выбирает его раньше
        # блога и ручной публикации и при смене движка, поэтому кабинет ведет по нему, а не по движку (решение 768)
        **({"repo_kept": repo_access.state(db, site.client_id) != "none"} if db is not None else {}),
    }


def _site(db, client_id):
    return db.scalar(select(Site).where(Site.client_id == client_id))


@router.get("/me")
def me(cur: Current = Depends(current), db: Session = Depends(get_db)):
    """Форма ответа совпадает с типом Me в web/src/api/types.ts."""
    google = connections.get(db, cur.client.id, provider=connections.GOOGLE)
    mfa_state = mfa.status(db, cur.user, cur.session)
    return {
        "user": {
            "id": str(cur.user.id),
            "display_name": cur.user.display_name,
            "yandex_login": cur.user.yandex_login,  # null у вошедших только по почте (решение 50)
            "email": cur.user.email,
            "yandex_linked": cur.user.yandex_uid is not None,
            # адрес из Яндекс ID (решение 949): подсказка в «Привязать почту», не способ входа; в поддержке не отдается
            "yandex_email": None if cur.support is not None else cur.user.yandex_email,
        },
        "client": {"id": str(cur.client.id), "name": cur.client.name, "slug": cur.client.slug,
                   # сайт отключен владельцем проекта (решение 917): null, пока работает
                   "site_off": site_off.view(cur.client)},
        # проекты человека для переключателя (решение 107); в режиме «поддержка» не показываются: это кабинет клиента
        "projects": [] if cur.support is not None or mfa_state == "verify"
        else projects.listing(db, cur.user, cur.client.id),
        "platform_role": cur.user.platform_role,
        "admin_sections": access.sections_of(db, cur.user),  # разделы админки (решение 52); клиенту []
        # выбор стартовой страницы (Issue #1671): прав не дает, закрытый раздел кабинет по нему не откроет
        "start_page": None if cur.support is not None or cur.user.platform_role == "client" else cur.user.start_page,
        # второй фактор админа (Issue #64, решение 93): null у клиента, off (не подключен, вход без кода), verify, ok
        "admin_mfa": mfa_state,
        "membership_role": "member" if cur.outsider else cur.role,
        # согласует ли человек статьи и дает ли разрешение менять сайт: false у сотрудника, когда клиент уже вошел
        "decides": client_seat.decides(db, cur.user, cur.role, cur.client.id),
        "view_only": cur.role == "viewer",  # кабинет клиента открыт сотруднику на чтение (решение 1666)
        "support": None if cur.support is None else {"expires_at": cur.support.expires_at.isoformat()},
        "connections": connections.summary(connections.get(db, cur.client.id), google),
        "google_available": google_oauth.configured(),  # ключи приложения Google на сервере (Issue #332)
        # добавляем ли сайт клиента в Search Console сами (Issue #357): кнопка подключения говорит об этом
        "google_site_add": google_oauth.add_enabled(),
        # какие сервисы Google предлагаем сейчас (настройка ECHO_GOOGLE_SCOPES, Issue #354): ["gsc"] или ["gsc", "ga4"]
        "google_offered": list(google_oauth.offered() or ()) if google_oauth.configured() else [],
        # возможности по фактически выданным правам; нет подключения или оно отключено: все false
        "google_capabilities": google_oauth.capabilities(
            google.scopes if google is not None and google.status != "revoked" else None
        ),
        "site": _site_view(_site(db, cur.client.id), db),
    }


class YandexConnectBody(BaseModel):
    webmaster_access: Literal["statistics"]
    model_config = {"extra": "forbid"}


@router.post("/connections/yandex/start")
def connect_start(cur: Current = Depends(owner), body: YandexConnectBody | None = None):
    """Подключить Метрику и Вебмастер (в том числе другим Яндекс-аккаунтом, не меняя вход). Ответ: {url}."""
    # Вход, подключение и кнопка статистики просят один набор прав (решение владельца 19.12.2026); тело отличает только
    # режим кнопки статистики: подписанный state, по которому выданным считается весь набор (решение 838).
    scopes = y.STATISTICS_SCOPES if body is not None else y.SCOPES
    ref = (y.STATISTICS_REF if body is not None else "") + str(cur.client.id)
    try:
        url, nonce = y.start(
            y.state_key(), ref, str(cur.session.id), svc.NoNonceStore(), scopes=scopes,
            optional_scopes=y.write_scopes(),
        )
    except y.OAuthError:
        return JSONResponse({"error": "oauth_failed"}, status_code=503)
    response = JSONResponse({"url": url})
    put_cookie(response, nonce_cookie(NONCE_COOKIE, str(cur.client.id)), nonce, get_settings(), OAUTH_PATH, y.STATE_TTL)
    return response


def _discover_part(fn, token, convert):
    """Форма источника как SourceResult в web/src/api/types.ts: ok, none (пусто), error."""
    try:
        items = [convert(x) for x in fn(token)]
    except ApiError as e:
        return {"status": "error", "error": e.code, "items": []}
    return {"status": "ok" if items else "none", "items": items}


def _counter(c):
    return {"id": str(c["id"]), "name": c["name"], "site": c["site"], "mirrors": c.get("mirrors") or []}


def _host(h):
    return {"id": h["host_id"], "url": h["url"], "verified": h["verified"]}


def _rejected(*parts):
    return any(p.get("error") == "token_rejected" for p in parts)


def _by_visits(db, cur, conn, api, token, items):
    """(адрес сайта, {номер счетчика: да, нет, None нет данных}): чьи визиты начинаются на сайте клиента
    (resource_match.visits_here). Спрашиваем про выбранный, если он не подходит, а про остальные, только если не
    подходит ни один. Доступ дан к одному домену: чужие адреса не предлагаем."""
    site = _site(db, cur.client.id)
    if site is None or conn.delegated_domain:
        return None, {}
    url, saved = site.url, str(site.metrika_counter_id)
    probe_ids = resource_match.probe_counter_ids(db, cur.client.id, url)
    ids = [c["id"] for c in items if not resource_match.counter_fits(c, url, probe_ids)]
    if len(ids) < len(items):
        ids = [i for i in ids if i == saved]
    db.rollback()  # на время запросов к Метрике соединение с базой не держим
    return url, resource_match.by_visits(api, token, sorted(ids, key=lambda i: i != saved), url)


@router.post("/connections/yandex/discover")
def discover(
    cur: Current = Depends(owner),
    db: Session = Depends(get_db),
    gateway: YandexGateway = Depends(get_gateway),
    api: YandexApi = Depends(get_api),
):
    """Найти счетчики Метрики и сайты Вебмастера на токене клиента. Сбой одного источника не прячет другой."""
    conn = connections.get(db, cur.client.id)
    if conn is None or conn.status == "revoked":
        return JSONResponse({"error": "not_connected"}, status_code=409)
    try:
        token, used = connections.access(db, conn, gateway)
    except connections.TemporaryError:
        return JSONResponse({"error": "yandex_unavailable"}, status_code=503)
    except crypto.KeyUnavailable:
        raise
    except (y.OAuthError, crypto.CryptoError):
        return JSONResponse({"error": "reconnect_needed"}, status_code=409)
    before = wm.snapshot(_site(db, cur.client.id))
    if not connections.allow_discover(db, cur.client.id):  # слот занимает только запрос, дошедший до Яндекса
        return JSONResponse(
            {"error": "rate_limited"}, status_code=429, headers={"Retry-After": str(connections.DISCOVER_INTERVAL)}
        )
    metrika = _discover_part(api.metrika_counters, token, _counter)
    webmaster = _discover_part(api.webmaster_hosts, token, _host)
    if _rejected(metrika, webmaster):
        # как ежедневная проверка (решение 45): одно обновление и повтор, только потом «нужно действие»
        try:
            token, used = connections.refresh(db, conn, gateway, lambda c, r=used: c.access_token_enc == r)
        except crypto.KeyUnavailable:
            raise
        except (connections.TemporaryError, y.OAuthError, crypto.CryptoError):
            token = None  # временный сбой: статус не меняем; отказ refresh: статус уже выставлен; отозвано: ниже
        if token is not None:
            metrika = _discover_part(api.metrika_counters, token, _counter)
            webmaster = _discover_part(api.webmaster_hosts, token, _host)
            if _rejected(metrika, webmaster):
                connections.mark_needs_action(db, conn, "api_rejected", used=used)
    asked_url, visits = _by_visits(db, cur, conn, api, token, metrika["items"]) if metrika["items"] else (None, {})
    db.refresh(conn)
    if conn.status == "revoked":  # «Отключить» нажато, пока шел запрос: результат по отозванному токену не отдаем
        return JSONResponse({"error": "not_connected"}, status_code=409)
    site = _site(db, cur.client.id)
    if site is not None and before is not None and conn.access_token_enc == used:  # список того же доступа
        wm.note_unverified(db, site, webmaster["items"], before)
    wanted = host_of(site.url) if site else ""
    url = site.url if site else None
    # fits: единое правило resource_match (домен или зеркало счетчика, номер в коде главной по последней пробе);
    # in_other_project: только проекты этого же аккаунта. suggested остается прежним (совместимость)
    probe_ids = resource_match.probe_counter_ids(db, cur.client.id, url)
    others = resource_match.other_projects(db, cur.user, cur.client.id)
    for c in metrika["items"]:
        c["suggested"] = bool(wanted) and host_of(c["site"]) == wanted
        c["fits"] = resource_match.counter_fits(c, url, probe_ids)
        # адрес другой, а визиты здешние: кабинет спрашивает человека; null: Метрика о визитах не ответила
        c["by_data"] = (visits.get(c["id"], False) if not c["fits"] and host_of(asked_url) == wanted else False)
        # занят, только если подходит к сайту того проекта (решение 814); зеркала нужны и для этой сверки
        c["in_other_project"] = resource_match.counter_holder(db, others, c)
        c.pop("mirrors", None)  # зеркала нужны только для сверки, наружу не отдаются
        c["selected"] = site is not None and str(site.metrika_counter_id) == c["id"]
    for h in webmaster["items"]:
        h["suggested"] = bool(wanted) and host_of(h["url"]) == wanted
        h["fits"] = resource_match.webmaster_fits(h, url)
        h["selected"] = site is not None and site.webmaster_host_id == h["id"]
    from echo_api.access_providers import restrict_discovery

    restrict_discovery(conn, url, metrika=metrika, webmaster=webmaster)
    return {"metrika": metrika, "webmaster": webmaster}


def _verify_counter(db, cur, gateway, api, counter, url):
    """Счетчик подходит к сайту url, иначе HTTPException. Счетчики берутся с токена клиента (как в discover, права
    не добавляются). 409 not_connected: Яндекс не подключен; 409 resource_unverifiable: списка нет (Яндекс недоступен,
    токен отвергнут, счетчиков больше предела списка) или Метрика не ответила о визитах: нет данных для сверки не
    считается ни «подходит», ни «не подходит», сохраненное значение не трогается; 422 resource_mismatch: счетчика нет
    у клиента или он другого сайта. Возвращает элемент списка счетчиков (с зеркалами; by_data, если подошел только по
    визитам): по нему же сверяется занятость другим проектом."""
    conn = connections.get(db, cur.client.id)
    if conn is None or conn.status == "revoked":
        raise HTTPException(409, "not_connected")
    try:
        token, _ = connections.access(db, conn, gateway)
        items = api.metrika_counters(token)
    except crypto.KeyUnavailable:
        raise
    except (connections.TemporaryError, y.OAuthError, crypto.CryptoError, ApiError):
        raise HTTPException(409, "resource_unverifiable") from None
    found = next((c for c in items if c["id"] == counter), None)
    if found is None:
        # список обрезан пределом: счетчик мог остаться за ним, это «нет данных», а не «чужой»
        raise HTTPException(409 if len(items) >= YANDEX_MAX_ITEMS else 422,
                            "resource_unverifiable" if len(items) >= YANDEX_MAX_ITEMS else "resource_mismatch")
    if conn.delegated_domain and not (host_of(found.get("site")) == host_of(url) == conn.delegated_domain):
        raise HTTPException(422, "resource_mismatch")
    if resource_match.counter_fits(found, url, resource_match.probe_counter_ids(db, cur.client.id, url)):
        return found
    db.rollback()  # на время запроса к Метрике соединение с базой не держим
    try:
        ours = resource_match.visits_here(api, token, counter, url)
    except ApiError:
        raise HTTPException(409, "resource_unverifiable") from None
    if not ours:
        raise HTTPException(422, "resource_mismatch")
    return {**found, "by_data": True}


@router.delete("/connections/yandex", status_code=204)
def disconnect(cur: Current = Depends(owner), db: Session = Depends(get_db),
               expected: shown_version.Expected = None):
    """expected: версия подключения с экрана; оно уже другое: 409 connection_changed, ничего не стерто.
    Проект передали другому, пока запрос ждал: 403 owner_only."""
    still_owner(db, cur)
    connections.revoke(db, cur.client.id, expected=expected)
    return Response(status_code=204)


_HOST = re.compile(r"^(?=.{1,253}$)([a-z0-9-]{1,63}\.)+[a-z0-9-]{2,63}$")


class SocialUrl(ValueError):
    """Страница в соцсети или мессенджере: своего сайта за этим адресом нет."""

    def __init__(self, host: str):
        super().__init__(host)
        self.host = host_of("https://" + host)


def bad_url(error: ValueError) -> HTTPException:
    return HTTPException(422, "social_url" if isinstance(error, SocialUrl) else "bad_url")


def normalize_site_url(raw: str) -> str:
    """https://хост без пути. Кириллические домены в punycode. IP-адреса, localhost и внутренние имена отклоняются."""
    value = raw.strip()
    if "//" not in value:
        value = "https://" + value
    parts = urlsplit(value)
    host = (parts.hostname or "").lower().rstrip(".")
    if parts.scheme not in ("http", "https") or parts.username or parts.password or not host:
        raise ValueError
    try:
        ip_address(host)
    except ValueError:
        pass
    else:
        raise ValueError  # IP-адрес не принимаем
    try:
        host = host.encode("idna").decode()
    except UnicodeError:
        raise ValueError from None
    if not _HOST.match(host) or host.endswith((".local", ".internal", ".localhost")):
        raise ValueError
    if domain_names.is_social(host):
        raise SocialUrl(host)
    return "https://" + host


def _counter_id(value):
    """Номер счетчика: только цифры (число или строка), не больше 2**53. Пусто или None: без счетчика."""
    if value is None or value == "":
        return None
    if isinstance(value, bool) or not (isinstance(value, int) or re.fullmatch(r"[0-9]{1,16}", value)):
        raise HTTPException(422, "bad_counter")
    number = int(value)
    if not 0 < number < 2**53:
        raise HTTPException(422, "bad_counter")
    return number


class SiteExpected(BaseModel):
    """Что экран показывал, когда человек нажал кнопку. Сверяются только переданные поля."""
    url: str | None = Field(default=None, max_length=300)
    engine: str | None = Field(default=None, max_length=20)
    metrika_counter_id: str | None = Field(default=None, max_length=20)
    webmaster_host_id: str | None = Field(default=None, max_length=300)
    gsc_site_url: str | None = Field(default=None, max_length=300)
    ga4_property_id: str | None = Field(default=None, max_length=20)

    def outdated(self, site: Site | None) -> bool:
        """Сайт с тех пор изменили (другое окно, наша настройка): действие относилось к прежним данным."""
        for name in self.model_fields_set:
            value = getattr(site, name, None)
            if (None if value is None else str(value)) != getattr(self, name):
                return True
        return False


class SiteBody(BaseModel):
    url: str = Field(max_length=300)
    engine: str = "unknown"
    metrika_counter_id: StrictInt | Annotated[StrictStr, Field(max_length=20)] | None = None
    webmaster_host_id: str | None = Field(default=None, max_length=300, pattern=r"^[A-Za-z0-9:._-]*$")
    expected: SiteExpected | None = None


def _check_site_domain(db: Session, client: Client, site: Site | None, url: str) -> None:
    """После оформления платной услуги сохраняем домен. Путь и www можно менять."""
    from echo_api.work_access import domain_locked

    if site is not None and host_of(site.url) != host_of(url):
        from echo_api.models import Connection

        if db.scalar(select(Connection.id).where(
            Connection.client_id == client.id, Connection.delegated_domain.is_not(None),
            Connection.status != "revoked").limit(1)):
            raise HTTPException(409, "access_domain_locked")
    if site is not None and host_of(site.url) != host_of(url) and domain_locked(db, client):
        raise HTTPException(409, "site_domain_locked")


@router.put("/site")
def put_site(
    body: SiteBody,
    cur: Current = Depends(owner),
    db: Session = Depends(get_db),
    gateway: YandexGateway = Depends(get_gateway),
    api: YandexApi = Depends(get_api),
    settings: Settings = Depends(get_settings),
    tools=Depends(site_plan_service.get_tools),
    runner=Depends(site_plan_service.get_runner),
    collector=Depends(first_collect.get_runner),
    collect_deps=Depends(first_collect.get_deps),
):
    """Сохранить сайт клиента. Новый или другой счетчик Метрики должен подходить к сайту (resource_match, Issue #494):
    422 resource_mismatch, 409 resource_in_other_project (счетчик уже в другом проекте этого аккаунта),
    409 not_connected и resource_unverifiable (сверить не с чем). Тот же счетчик, что уже сохранен, не сверяется:
    повторная правка сайта (Вебмастер, движок) не ломается и прежний выбор молча не снимается.
    Новый адрес сам ставит первую диагностику (Issue #439, site_plan_service.after_save), тот же адрес повторно нет.
    Новый или другой счетчик Метрики или сайт Вебмастера сам ставит первый сбор их чисел (first_collect).
    expected: что показывал экран; сайт с тех пор изменили: 409 site_changed, ничего не записано.
    Другой домен при работающем блоге на поддомене с вышедшими статьями: 409 blog_has_pages (сначала выключить блог)."""
    if body.engine not in ("wordpress", "tilda", "bitrix", "other", "unknown", "static"):
        raise HTTPException(422, "bad_engine")
    try:
        url = normalize_site_url(body.url)
    except ValueError as e:
        stored = _site(db, cur.client.id)
        # проект завели на странице соцсети до этой проверки: остальное у него сохранять можно
        if not isinstance(e, SocialUrl) or stored is None or host_of(stored.url) != e.host:
            raise bad_url(e) from None
        url = stored.url
    stored = _site(db, cur.client.id)
    # счетчик не передан, а сайт тот же: запрос его не меняет (движок выбирают, пока наша настройка записывает счетчик);
    # у другого сайта прежнего счетчика нет
    kept = (stored if stored is not None and "metrika_counter_id" not in body.model_fields_set
            and host_of(stored.url) == host_of(url) else None)
    counter = _counter_id(body.metrika_counter_id) if kept is None else kept.metrika_counter_id
    if body.expected is not None and body.expected.outdated(stored):
        raise HTTPException(409, "site_changed")
    _check_site_domain(db, cur.client, stored, url)
    snapshot = None if stored is None else (stored.url, stored.metrika_counter_id)  # по нему считается сверка
    counter_changed = counter is not None and (stored is None or stored.metrika_counter_id != counter)
    # смена домена сайта с тем же сохраненным счетчиком: счетчик относился к прежнему сайту (кабинет шлет сохраненный
    # счетчик при каждом сохранении), поэтому он сверяется заново, как новый
    site_moved = stored is not None and host_of(stored.url) != host_of(url)
    verified = counter is not None and (counter_changed or site_moved)
    found = None
    if verified:
        # до блокировок: вызов Яндекса не держит строки в базе
        found = _verify_counter(db, cur, gateway, api, counter, url)
    # тот же сайт дважды в одном аккаунте нельзя и при смене адреса (как при создании проекта); строка человека
    # блокируется первой (тот же порядок, что в projects.create), чтобы две правки в разных проектах не обошли правило.
    # key_share: чужая запись в журнал со ссылкой на человека не ждет, пока мы ждем клиента (db_locks)
    db.execute(select(AppUser.id).where(AppUser.id == cur.user.id).with_for_update(key_share=True))
    # Смена сайта и утверждение брифа используют общую блокировку клиента, в том числе при первом подключении.
    db.execute(select(Client.id).where(Client.id == cur.client.id).with_for_update())
    still_owner(db, cur)
    # строка сайта блокируется до конца транзакции: вызовы Вебмастера пишут в нее же и не должны затереть эту правку
    site = db.scalar(
        select(Site).where(Site.client_id == cur.client.id).with_for_update().execution_options(populate_existing=True)
    )
    if body.expected is not None and body.expected.outdated(site):  # изменили, пока ждали Яндекс или блокировку
        db.rollback()
        raise HTTPException(409, "site_changed")
    if projects.site_taken(db, cur.user, url, cur.client.id):
        db.rollback()
        raise HTTPException(409, "project_exists")
    # Повторная проверка под блокировкой закрывает гонку двух первых подключений.
    _check_site_domain(db, cur.client, site, url)
    moved = site is not None and host_of(site.url) != host_of(url)
    if moved:
        # порядок блокировок как у PUT /api/site/blog-place: сайт, затем блог
        live = db.scalar(select(ClientBlog).where(ClientBlog.client_id == cur.client.id).with_for_update()
                         .execution_options(populate_existing=True))
        try:
            client_blog.guard_pages(db, live, site_url=url)
        except client_blog.BlogError as e:
            db.rollback()
            raise HTTPException(409, e.code) from None
    # снимок сверен и без сверки: запрос, который оставляет счетчик как был, не должен молча вернуть старое значение,
    # если за время ожидания блокировки его изменили (адрес или счетчик); явная смена или снятие счетчика пишет как есть
    if snapshot is not None and kept is not None:
        if site is None or site.url != snapshot[0]:
            db.rollback()
            raise HTTPException(409, "site_changed")
        counter = site.metrika_counter_id  # записали, пока ждали: берем новое, а не отказываем
        snapshot = (site.url, counter)
    keeps = counter is not None and snapshot is not None and counter == snapshot[1]  # без счетчика беречь нечего
    if (verified or keeps) and snapshot != (None if site is None else (site.url, site.metrika_counter_id)):
        db.rollback()
        raise HTTPException(409, "site_changed")  # сверка и снимок устарели (как в put_site_google)
    if verified:
        # под блокировкой человека: два проекта не обгонят друг друга; занимает только проект, к сайту которого
        # счетчик подходит (решение 814)
        if resource_match.counter_holder(db, resource_match.other_projects(db, cur.user, cur.client.id), found):
            db.rollback()
            raise HTTPException(409, "resource_in_other_project")
    if site is None:
        site = Site(client_id=cur.client.id, url=url)
        db.add(site)
    # поле не передано: сохраненный сайт Вебмастера остается (старая форма не стирает добавленное в /api/site/webmaster)
    new_host = site.webmaster_host_id
    if "webmaster_host_id" in body.model_fields_set:
        new_host = body.webmaster_host_id or None
    if new_host:
        target = wm.origin_of(new_host)
        if target is None or host_of(target) != host_of(url):
            if new_host != site.webmaster_host_id:
                raise HTTPException(422, "host_mismatch")  # сайт Вебмастера = сайт клиента (имя без www то же)
            new_host = None  # адрес сменили, старое значение пришло из формы: прежний сайт Вебмастера не подходит
    # доступ WordPress относится к прежнему сайту: другой хост стирает его в той же транзакции (решение 76),
    # иначе пароль приложения ушел бы на новый адрес
    wp_credentials.on_site_changed(db, cur.client.id, url, cur.user.id)
    # «Не знаю» при действующем доступе WordPress: движок известен (№1206), иначе статьи снова встали бы
    engine = "wordpress" if body.engine == "unknown" and wp_credentials.works(db, cur.client.id) else body.engine
    # доступ к репозиторию сайта и формат статьи тоже относились к прежнему сайту (решение 131)
    repo_access.on_site_changed(db, cur.client.id, url, cur.user.id)
    # разрешение на безопасную правку (Issue #365) тоже относилось к прежнему сайту: новому нужно новое согласие
    site_edit.on_site_changed(db, cur.client.id, site, url, engine, cur.user.id)
    # согласие на настройку сайта (Issue #1207) тоже дано для прежнего адреса; тот же адрес: ближайший проход сразу
    site_setup.on_site_changed(db, cur.client.id, url)
    site_setup.nudge(db, cur.client.id, counter_changed=site.metrika_counter_id != counter)
    if site.url != url:
        # начатое подключение канала показывало прежний сайт: согласие на анонсы нового дают заново (решение 1418)
        tg_channel.drop_code(db, cur.client.id)
        service_activation.on_site_changed(db, cur.client.id, cur.user.id, "admin" if cur.support else "client")
        if moved:  # без адресов: кто и когда увел проект на другой домен (Issue #629)
            db.add(AuditLog(client_id=cur.client.id, actor_user_id=cur.user.id, actor_role="client",
                            action="site.moved", object_id=str(site.id), detail={}))
        # выбор Google относился к прежнему сайту: сайт Search Console другого домена не подходит, ресурс GA4 тоже
        if site.gsc_site_url and not gsc_matches(site.gsc_site_url, url):
            site.gsc_site_url = None
        if host_of(site.url) != host_of(url):
            site.ga4_property_id = None
            # доля страниц прежнего сайта не открывает и не держит выпуск (решение 1344)
            page_watch_gate.forget(db, cur.client.id, auto_state=None, recent_state=None)
    if site.url != url or site.webmaster_host_id != new_host:
        wm.reset(site)  # состояние подтверждения относилось к прежнему сайту (счетчик wm_last_call_at не сбрасывается)
    if host_of(site.url or "") != host_of(url):
        # ответ «где выходят статьи» относился к прежнему сайту (адрес раздела там другой): спросим заново
        site.blog_place, site.blog_url = None, None
        # подключение Тильды (Issue #807) тоже относилось к прежнему сайту: проект и поток другого сайта не подойдут
        site.tilda_project_id, site.tilda_feed_url = None, None
    # первый сбор (first_collect): объект источника стал другим (номер счетчика, сайт Вебмастера); тот же объект нет
    fresh = [name for name, before, after in (("metrika", site.metrika_counter_id, counter),
                                              ("webmaster", site.webmaster_host_id, new_host))
             if after is not None and after != before]
    site.url, site.engine = url, engine
    lead_goals.reset_on_counter_change(site, counter)  # выбор целей-заявок относился к прежнему счетчику (Issue #603)
    site.metrika_counter_id, site.webmaster_host_id = counter, new_host
    site.updated_at = now()
    # случайный slug клиента (папка статей) сразу заменяется читаемым из адреса сайта (решение 825); не вышло: остается
    client_slug.auto_assign(db, cur.client.id, url)
    db.commit()
    view = _site_view(site, db)
    site_plan_service.after_save(db, cur.client.id, tools, runner, settings)
    if fresh:
        first_collect.safely(cur.client.id, fresh, collector, collect_deps)
    return view


class BlogPlaceBody(BaseModel):
    place: Literal["path", "subdomain", "none"] | None  # null: убрать ответ, снова «не отвечали»
    url: str | None = Field(default=None, max_length=300)


_BLOG_PATH = re.compile(r"^(/[A-Za-z0-9._~%-]+)+/?$")


def blog_path_url(site_url: str, raw: str) -> str:
    """Адрес раздела блога на основном сайте: https://хост-сайта/путь/. Принимает «lida-ai.ru/blog»,
    «https://www.lida-ai.ru/blog/» и «/blog». Хост должен быть хостом сайта (www не важен), путь не пустой, без запроса,
    якоря и «..». ValueError: не подходит, первым аргументом код ошибки (bad_blog_url или blog_url_other_site)."""
    value = raw.strip()
    if not value:
        raise ValueError("bad_blog_url")
    if value.startswith("/") and not value.startswith("//"):
        path = value
    else:
        if "//" not in value:
            value = "https://" + value
        try:
            parts = urlsplit(value)
            port = parts.port
        except ValueError:
            raise ValueError("bad_blog_url") from None
        if parts.scheme not in ("http", "https") or parts.username or parts.password or port is not None:
            raise ValueError("bad_blog_url")
        if parts.query or parts.fragment or value.endswith(("?", "#")):
            raise ValueError("bad_blog_url")
        if host_of(value) != host_of(site_url):
            raise ValueError("blog_url_other_site")
        path = parts.path
    # путь кириллицей, набранный руками («/блог/»), кодируем сами, как браузер; остальные знаки проверяет выражение
    path = "".join(quote(c, safe="") if ord(c) > 127 else c for c in path)
    plain = unquote(path)  # «%2e%2e», «%2f» и «%00» проверяем в раскрытом виде
    if (not _BLOG_PATH.match(path) or any(seg in (".", "..") for seg in plain.split("/"))
            or any(ord(c) < 32 or c in "\\\x7f" for c in plain) or "%" in plain or len(path) > 200):
        raise ValueError("bad_blog_url")  # «%» после раскрытия: двойное кодирование (%252e), его не принимаем
    full = site_url.rstrip("/") + path.rstrip("/") + "/"
    if len(full) > 300:  # столбец site.blog_url: длинный адрес сайта и длинный путь вместе дали бы 500
        raise ValueError("bad_blog_url")
    return full


@router.put("/site/blog-place")
def put_blog_place(body: BlogPlaceBody, cur: Current = Depends(owner), db: Session = Depends(get_db)):
    """Ответ клиента «где выходят статьи» (решение 768): раздел основного сайта (place=path, url обязателен), блог
    на поддомене, который ведем мы (subdomain), или блога нет (none). Сеть не вызывается. 409 no_site: сначала адрес
    сайта; 409 blog_active (раздел сайта при включенном подтвержденном блоге на поддомене: сначала выключить блог),
    409 repo_active (поддомен или «блога нет» при подключенном доступе к репозиторию: сначала отключить доступ);
    правило, какой канал действует при каком ответе, одно: publishing/live.py, place_conflict. place=null убирает ответ
    (№1206) и начатый неподтвержденный блог, кроме работающего блога на поддомене (409 blog_active);
    422 bad_blog_url, blog_url_other_site (адрес раздела на другом сайте), blog_url_needed."""
    repo_access.hold_place(db, cur.client.id, cur.user.id)
    site = db.scalar(
        select(Site).where(Site.client_id == cur.client.id).with_for_update().execution_options(populate_existing=True)
    )
    if site is None:
        raise HTTPException(409, "no_site")
    blog_url = None
    if body.place == "path" and not body.url:
        raise HTTPException(422, "blog_url_needed")
    if body.place in ("path", None):
        # работающий блог на поддомене публикатор выбирает раньше ответа (site_target, LiveSource): пока он включен и
        # подтвержден, статьи продолжат уходить в него, а кабинет писал бы «ставите вы». Сначала выключить блог.
        # строка блога берется под блокировкой и свежей (populate_existing): проверка DNS (`run_check`) подтверждает под
        # той же блокировкой, поэтому подтверждение не проскочит между этой проверкой и выключением ниже
        live = db.scalar(select(ClientBlog).where(ClientBlog.client_id == cur.client.id).with_for_update()
                         .execution_options(populate_existing=True))
        if live is not None and live.enabled and live.verified_at is not None:
            raise HTTPException(409, "blog_active")
    if body.place == "path" and body.url:  # пустой адрес отклонен выше
        try:
            blog_url = blog_path_url(site.url, body.url)
        except ValueError as e:
            raise HTTPException(422, str(e)) from None
    if body.place in ("path", None):
        # Начатый, но не подтвержденный блог (остаток прежнего выбора по умолчанию) никогда не работал: ответ
        # «раздел сайта» и отмена ответа его выключают сами (после проверки адреса), иначе он висит в кабинете
        # с заданием про записи домена, которые клиенту не нужны. Строка остается (выключение обратимо: «Подключить
        # блог» заводит заявку заново), в журнале blog_disabled.
        # False: строку вставила и подтвердила другая транзакция между двумя чтениями (защита на всякий случай)
        if client_blog.disable_unverified(db, cur.client, cur.user.id) is False:
            raise HTTPException(409, "blog_active")  # подтвердили между чтением и блокировкой
    elif repo_access.state(db, cur.client.id) != "none":
        # доступ к репозиторию сайта публикатор выбирает раньше блога: статьи продолжат уходить PR в репозиторий
        raise HTTPException(409, "repo_active")
    site.blog_place, site.blog_url = body.place, blog_url
    site.updated_at = now()
    db.commit()
    return _site_view(site, db)


class ProbeBody(BaseModel):
    url: str = Field(max_length=300)


@router.post("/site/probe")
def probe_site(
    body: ProbeBody,
    cur: Current = Depends(owner),
    db: Session = Depends(get_db),
    prober: Prober = Depends(get_prober),
):
    """Проба сайта клиента без его участия: движок и счетчики Метрики на главной (docs/CABINET.md, раздел 4).
    Адрес не обязан быть сохранен: мастер проверяет сайт до сохранения. Лимит: раз в 30 секунд на клиента и на домен
    (429 rate_limited, Retry-After); свежий результат другого клиента по тому же домену отдается без нового обхода
    сайта; все пробы процесса ограничены общим потолком (503 busy). Недоступный сайт это не ошибка запроса: ответ 200 со
    status no_data и причиной."""
    try:
        url = normalize_site_url(body.url)
    except ValueError as e:
        raise bad_url(e) from None
    if not site_check.try_acquire():  # слот проб занят до запроса к базе: у клиента лимит не тратится
        return JSONResponse({"error": "busy"}, status_code=503, headers={"Retry-After": "10"})
    try:
        claim = site_check.claim(db, cur.client.id, host_of(url), url)
        if claim.kind == "limited":
            return JSONResponse(
                {"error": "rate_limited"}, status_code=429, headers={"Retry-After": str(site_check.PROBE_INTERVAL)}
            )
        if claim.kind == "cached":
            return claim.view
        try:
            view = site_check.view_of(prober(url), url)
        except Exception:  # noqa: BLE001 - проба не должна ронять запрос; причину в ответ не отдаем
            view = site_check.view_of({"status": "unavailable", "reason": "Внутренняя ошибка пробы"}, url)
        site_check.store(db, cur.client.id, claim.slot, view)
        return view
    finally:
        site_check.release()


@router.get("/site/probe")
def get_site_probe(cur: Current = Depends(current), db: Session = Depends(get_db)):
    """Последняя проба клиента (краткий вид) или null, если сайт еще не проверялся."""
    return site_check.last(db, cur.client.id)


class BriefBody(BaseModel):
    data: dict[str, str]


@router.get("/brief")
def get_brief(cur: Current = Depends(current), db: Session = Depends(get_db)):
    return brief_svc.view(brief_svc.get(db, cur.client.id))


@router.put("/brief")
def put_brief(body: BriefBody, cur: Current = Depends(current), db: Session = Depends(get_db)):
    """Сохранение частями: переданные поля заменяются, пустая строка очищает поле.

    «О компании» (решение 935, docs/COMPANY-PROFILE.md, раздел 8.3): порядок блокировок «черновик, затем анкета», как у
    подтверждения черновика; при включенном выключателе правка полей «О компании» пишется в журнал подтверждений (прямое
    осознанное изменение). Черновик не меняется: его подтверждение увидит field_changed."""
    from echo_api import company_profile_service as cps
    from echo_api.config import enabled_for

    try:
        person_first(db, cur.user.id)
        client_first(db, cur.client.id)  # выгрузки для статей и тем берут клиента, потом анкету (Issue #1514)
        cps.lock_for_brief(db, cur.client.id)
        locked = brief_svc.locked(db, cur.client.id)
        journal = enabled_for(cur.client.id)
        old = dict(locked.data or {})
        before = cps.cloud_sha(db, cur.client.id) if journal else None
        row = brief_svc.apply(db, cur.client.id, cur.user.id, body.data, row=locked)
        if journal:
            changed = [k for k in brief_svc.FIELDS if (old.get(k) or "") != ((row.data or {}).get(k) or "")]
            cps.journal_brief_put(db, cur.client.id, cur.user.id, changed, before, cps.cloud_sha(db, cur.client.id))
        db.commit()
    except brief_svc.BriefError as e:
        db.rollback()
        # Кроме кода сообщаем поле и предел: кабинет пишет «в поле такое-то не больше N знаков».
        body = {"error": e.code}
        if e.field:
            body["field"] = e.field
        if e.limit:
            body["limit"] = e.limit
        return JSONResponse(body, status_code=422)
    return brief_svc.view(row)


@router.get("/brief/public")
def get_brief_public(cur: Current = Depends(current), db: Session = Depends(get_db)):
    """Бриф для ИИ-автора статей: текст облачного брифа, его хеш (brief_sha карточки статьи), находки автопроверки
    ПДн по полям и чего не хватает. Контакты сюда не входят никогда (белый список полей)."""
    return brief_svc.public_state(db, cur.client.id)


class BriefApproveBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sha: StrictStr


@router.post("/brief/public/approve")
def approve_brief_public(body: BriefApproveBody, cur: Current = Depends(owner), db: Session = Depends(get_db)):
    """Владелец утверждает сохраненную анкету по полному хешу просмотренной версии."""
    person_first(db, cur.user.id)
    db.execute(select(Client.id).where(Client.id == cur.client.id).with_for_update(read=True))
    # Повторная проверка под блокировкой защищает от одновременного отзыва членства.
    role = db.scalar(select(Membership.role).where(Membership.client_id == cur.client.id,
                                                   Membership.user_id == cur.user.id).with_for_update(read=True))
    if cur.support is not None or role != "owner":
        raise HTTPException(403, "owner_only")
    try:
        if (not brief_svc.deletion_pending(db, cur.client.id)
                and service_hold.service_hold(db, cur.client.id) is not None):
            raise brief_svc.BriefError("service_hold")
        state = brief_svc.approve_public(db, cur.client.id, cur.user.id, body.sha)
        db.add(AuditLog(client_id=cur.client.id, actor_user_id=cur.user.id, actor_role="client",
                        action="brief.approve", detail={"sha": body.sha}))
        db.commit()
    except brief_svc.BriefError as e:
        db.rollback()
        return JSONResponse({"error": e.code}, status_code=404 if e.code == "no_brief" else 409)
    return state
