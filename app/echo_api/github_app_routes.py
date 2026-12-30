"""Подключение сайта из репозитория через GitHub App Echo AI (Issue #757, docs/GITHUB-APP.md, раздел 3).

1. `POST /api/repo-access/github-app/start` (владелец клиента, согласие с текстом приложения): адрес установки
   приложения (`mode=install`) или подтверждения уже установленного (`mode=authorize`), state подписан, привязан к
   сессии, проекту, версии текста согласия, номеру попытки и сайту (Issue #1206),
   nonce в HttpOnly cookie на путь /auth/github (как у Яндекса и Google).
2. `GET /auth/github/callback`: state проверяется; код меняется на ключ пользователя; установка и репозиторий берутся
   только из того, что этот человек видит и куда может писать (`github_app.Gateway.candidates`), номер установки
   из адреса лишь сужает выбор; ключ пользователя сразу отзывается. Один репозиторий: доступ проверяется ключом
   установки и сохраняется. Несколько: подписанный список на 10 минут в HttpOnly cookie на путь
   /api/repo-access/github-app, кабинет показывает выбор.
3. `GET .../choices` и `POST .../choose`: выбор из того самого списка (подпись, сессия, проект, срок).

Ответы GitHub в коды не копируются, ключи не попадают в ответы и журналы.
"""
import hmac
import json
import time
from typing import NamedTuple
from urllib.parse import urlencode

from fastapi import APIRouter, BackgroundTasks, Depends, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import attempts, repo_notice, repo_suggest, service_hold, session_cookie
from echo_api import auth_service as svc
from echo_api import github_app as app_gh
from echo_api import repo_access as ra
from echo_api import yandex_oauth as y
from echo_api.api_routes import Current, owner
from echo_api.auth_routes import _peek_ref, nonce_cookie, put_cookie
from echo_api.config import Settings, get_settings
from echo_api.database import get_db
from echo_api.models import Site
from echo_api.publishing.live import place_conflict
from echo_api.route_tools import reply

router = APIRouter()
NONCE_COOKIE = "echo_github_nonce"
OAUTH_PATH = "/auth/github"
CHOICE_COOKIE = "echo_github_choice"
CHOICE_PATH = "/api/repo-access/github-app"
CHOICE_TTL = 600
CHOICE_MAX = 3800  # подпись выбора в cookie: браузер не примет cookie больше ~4096 знаков вместе с именем и атрибутами
REF_PREFIX = "ghapp|"


def get_app_gateway() -> app_gh.Gateway:
    return app_gh.get_gateway()


def _error(code: str, status: int = 422) -> JSONResponse:
    return reply({"error": code}, status)


def client_ref(client_id, consent_version: str, attempt: int, host: str) -> str:
    return "%s%s|%s|%d|%s" % (REF_PREFIX, client_id, consent_version, attempt, host)


def _blocked(db: Session, client_id) -> tuple[str, int] | None:
    """Почему подключать нельзя сейчас: остановка обслуживания, ответ «блог на поддомене», нет сайта. None: можно."""
    if service_hold.is_held(db, client_id, service_hold.FULL):
        return "service_hold", 409
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    if site is None or not site.url:
        return "no_site", 422
    if place_conflict(site.blog_place, "repo"):
        return "place_blog", 409
    return None


class StartBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    consent: StrictBool
    consent_version: StrictStr = Field(max_length=32)
    mode: StrictStr = Field(default="install", max_length=16)


@router.post("/api/repo-access/github-app/start")
def start(body: StartBody, cur: Current = Depends(owner), db: Session = Depends(get_db),
          gateway: app_gh.Gateway = Depends(get_app_gateway)):
    """Ссылка на установку приложения (или на подтверждение уже установленного). Ответ: {url}."""
    if not app_gh.configured():
        return _error("not_configured", 503)
    if body.mode not in ("install", "authorize"):
        return _error("mode")
    if not body.consent:
        return _error("consent_required")
    if body.consent_version != ra.APP_CONSENT_VERSION:
        return _error("consent_outdated", 409)
    blocked = _blocked(db, cur.client.id)
    host = ra.site_host(db, cur.client.id)
    db.rollback()
    if blocked is not None:
        return _error(*blocked)
    attempt = ra.begin_attempt(db, cur.client.id)
    try:
        state, nonce = y.make_state(y.state_key(), client_ref(cur.client.id, body.consent_version, attempt, host),
                                    str(cur.session.id), svc.NoNonceStore())
        if body.mode == "install":
            url = app_gh.install_url(state)
        else:
            url = "%s/login/oauth/authorize?%s" % (app_gh.WEB, urlencode({"client_id": gateway.client_id(),
                                                                           "state": state}))
    except (y.OAuthError, app_gh.AppError):
        return _error("oauth_failed", 503)
    response = reply({"url": url})
    name = nonce_cookie(NONCE_COOKIE, str(cur.client.id))
    put_cookie(response, name, nonce, get_settings(), OAUTH_PATH, y.STATE_TTL)
    return response


def _back(settings: Settings, error: str | None = None, choose: bool = False) -> RedirectResponse:
    if error:
        params = {"connect_error": error, "provider": "github"}
    else:
        params = {"connected": "github", **({"choose": "1"} if choose else {})}
    response = RedirectResponse(settings.app_origin + "/?" + urlencode(params), status_code=302)
    response.headers["Cache-Control"] = "no-store"
    return response


def _peek(state: str) -> tuple[str, str, int, str] | None:
    """(проект, версия согласия, номер попытки, хост сайта) до проверки подписи: ее делает check_state."""
    ref = _peek_ref(state)
    if ref is None or not ref.startswith(REF_PREFIX):
        return None
    parts = ref[len(REF_PREFIX):].split("|")
    if len(parts) != 4:
        return None
    attempt = attempts.number(parts[2])
    return None if attempt is None else (parts[0], parts[1], attempt, parts[3])


def _hint(raw) -> int | None:
    return int(raw) if isinstance(raw, str) and raw.isdigit() and 0 < len(raw) <= 12 else None


def cabinet_started(cookies) -> bool:
    """В этом браузере есть начатое в кабинете подключение репозитория (любого проекта)."""
    return any(name.startswith(NONCE_COOKIE + "_") for name in cookies)


@router.get("/auth/github/callback")
def callback(request: Request, tasks: BackgroundTasks, db: Session = Depends(get_db),
             settings: Settings = Depends(get_settings), post: repo_notice.Post = Depends(repo_notice.get_post),
             gateway: app_gh.Gateway = Depends(get_app_gateway), checker: ra.Checker = Depends(ra.get_checker),
             detector: repo_suggest.Detector = Depends(repo_suggest.get_detector)):
    from echo_api import access_github  # подключение по ссылке клиента; импорт на месте, без цикла

    if access_github.owns(request):
        return access_github.callback(request, tasks, db, settings, gateway, checker, detector, post)
    wanted = _peek(request.query_params.get("state", ""))
    name = nonce_cookie(NONCE_COOKIE, wanted[0] if wanted else None)
    result = _finish(request, dict(request.query_params), request.cookies.get(name, ""), db, settings, gateway, checker,
                     tasks, post)
    result.delete_cookie(name, path=OAUTH_PATH)
    return result


def find_repos(gateway: app_gh.Gateway, query: dict, site_host: str) -> tuple[list[app_gh.Candidate], bool, bool]:
    """Репозитории, которые этот человек может подключить (код возврата -> ключ пользователя, он сразу отзывается),
    есть ли среди установок «All repositories» и убрала ли что-то охрана. Общее для кабинета и ссылки клиента
    (`access_github`). ConnectError: oauth_failed, network, no_repo, причина охраны репозиториев Echo AI."""
    try:
        user_token = gateway.exchange_code(query["code"])
    except app_gh.AppError as e:
        raise ra.ConnectError("oauth_failed" if e.code != "network" else "network") from None
    try:
        found = gateway.candidates(user_token, _hint(query.get("installation_id")), site_host)
    except app_gh.AppError as e:
        raise ra.ConnectError("network" if e.code in ("network", "rate_limited") else "oauth_failed") from None
    finally:
        gateway.revoke_user_token(user_token)  # ключ пользователя больше не нужен; сбой отзыва не ошибка
    # репозитории продукта Echo AI (решение 895, (1)) не предлагаются; если других нет, клиент видит причину
    # «All repositories» считается до фильтра охраны: установка на весь аккаунт владельца, где из разрешенных один
    # репозиторий статей, иначе подключалась бы молча, а приложение на GitHub сохраняло бы запись во все репозитории
    # аккаунта (приемка «сломай» PR 944, п. 2). Тогда клиент проходит через выбор с советом «Only select repositories».
    whole = any(c.whole_account for c in found)
    allowed = [c for c in found if c.guard is None]
    if not allowed:
        raise ra.ConnectError((found[0].guard if found else None) or "no_repo")
    return allowed, whole, len(allowed) < len(found)


def _finish(request, query, nonce, db, settings, gateway, checker, tasks, post) -> Response:
    if query.get("setup_action") == "request":
        return _back(settings, "install_requested")  # участник организации попросил ее владельца установить приложение
    if query.get("error") == "access_denied":
        return _back(settings, "denied")
    if query.get("setup_action") == "update" and not query.get("state"):
        # клиент поменял установку в настройках GitHub («Configure»): нашего state нет, подключать нечего
        return _back(settings, "install_updated")
    found = svc.user_for_session(db, session_cookie.token(request.scope, settings), settings)
    if found is None:
        return _back(settings, "session_expired")
    user, sess, _ = found
    wanted = _peek(query.get("state", ""))
    membership = None if wanted is None else svc.client_for_user(db, user, wanted[0])
    if wanted is None or membership is None or membership[1] != "owner":
        return _back(settings, "oauth_failed")
    client = membership[0]
    try:
        ref = y.check_state(y.state_key(), query.get("state", ""), nonce, str(sess.id), svc.DbNonceStore(db))
    except y.OAuthError:
        return _back(settings, "oauth_failed")
    _, _, attempt, site_host = wanted
    if ref != client_ref(client.id, ra.APP_CONSENT_VERSION, attempt, site_host):
        # подпись верна, но кабинет открыт с прежним текстом согласия или state чужого проекта
        return _back(settings, "consent_outdated" if wanted[0] == str(client.id) else "oauth_failed")
    if query.get("error") or not query.get("code"):
        return _back(settings, "oauth_failed")
    blocked = _blocked(db, client.id)
    late = ra.outdated(db, client.id, attempt, site_host)  # пока человек был на GitHub
    db.rollback()
    if blocked is not None:
        return _back(settings, blocked[0])
    if late is not None:
        return _back(settings, late)
    try:
        found_repos, whole, hidden = find_repos(gateway, query, site_host)
    except ra.ConnectError as e:
        return _back(settings, e.code)
    # hidden: человек мог отметить как раз убранный репозиторий, оставшийся сами не выбираем (#1206)
    if len(found_repos) == 1 and not whole and not hidden:
        try:
            ra.connect_app(db, checker, client.id, user.id, found_repos[0],
                           consent_version=ra.APP_CONSENT_VERSION, attempt=attempt, host=site_host)
        except ra.ConnectError as e:
            return _back(settings, e.code)
        repo_notice.tell(db, post, tasks, client.id, repo_notice.CONNECTED)
        return _back(settings)
    response = _back(settings, choose=True)
    put_cookie(response, nonce_cookie(CHOICE_COOKIE, str(client.id)),
               _fit_choice(client.id, str(sess.id), found_repos, whole, attempt, site_host, hidden=hidden),
               settings, CHOICE_PATH, CHOICE_TTL)
    return response


def _fit_choice(client_id, session_id: str, items: list[app_gh.Candidate], whole: bool = False,
                attempt: int = 0, host: str = "", version: str = ra.APP_CONSENT_VERSION,
                hidden: bool = False) -> str:
    """Подпись выбора не длиннее CHOICE_MAX (браузер не примет cookie больше ~4 КБ): лишние варианты с конца
    отбрасываются, похожие на адрес сайта стоят первыми (candidates). Отметка «список неполный» в самой подписи."""
    total = len(items)
    items = items[:app_gh.MAX_CANDIDATES]
    while True:
        raw = _sign_choice(client_id, session_id, items, more=len(items) < total, whole=whole, attempt=attempt,
                           host=host, version=version, hidden=hidden)
        if len(raw) <= CHOICE_MAX or len(items) <= 1:
            return raw
        items = items[:-1]


def _sign_choice(client_id, session_id: str, items: list[app_gh.Candidate], now: float | None = None,
                 more: bool = False, whole: bool = False, attempt: int = 0, host: str = "",
                 version: str = ra.APP_CONSENT_VERSION, hidden: bool = False) -> str:
    """whole: среди найденных до фильтра охраны и обрезки была установка «All repositories».
    hidden: охрана что-то убрала."""
    key = y.state_key()
    body = y._b64(json.dumps({  # noqa: SLF001 - общая подпись state
        "c": str(client_id), "s": y._session_hash(key, session_id),  # noqa: SLF001
        "e": int(now if now is not None else time.time()) + CHOICE_TTL, "v": version,
        "n": attempt, "h": host, "m": 1 if more else 0, "g": 1 if hidden else 0,
        "w": 1 if whole or any(c.whole_account for c in items) else 0,
        "o": [[c.installation_id, c.repository_id, c.repo, c.account, int(c.names_site)]
              for c in items]}, separators=(",", ":")).encode())
    return body + "." + y._sign(key, body)  # noqa: SLF001


class Choice(NamedTuple):
    items: list[app_gh.Candidate]
    more: bool  # список неполный
    whole: bool  # есть установка на все репозитории аккаунта
    attempt: int  # номер попытки и сайт из начала подключения
    host: str
    hidden: bool = False  # охрана (gh_guard) убрала из списка репозитории аккаунта Echo AI: человеку говорим об этом


def _read_choice(raw: str | None, client_id, session_id: str, now: float | None = None,
                 version: str = ra.APP_CONSENT_VERSION) -> Choice | None:
    """Список из cookie, если подпись, проект, сессия, срок и версия текста согласия сходятся. Иначе None."""
    if not raw or len(raw) > CHOICE_MAX:
        return None
    try:
        key = y.state_key()
        body, sig = raw.split(".", 1)
        if not hmac.compare_digest(sig, y._sign(key, body)):  # noqa: SLF001
            return None
        data = json.loads(y._unb64(body))  # noqa: SLF001
        if data.get("c") != str(client_id) or not hmac.compare_digest(str(data.get("s")),
                                                                      y._session_hash(key, session_id)):  # noqa: SLF001
            return None
        moment = int(now if now is not None else time.time())
        if int(data.get("e", 0)) < moment or data.get("v") != version:
            return None
        items = []
        for iid, rid, repo, account, *named in data.get("o", []):  # до #1206 пометки не было
            if isinstance(iid, int) and isinstance(rid, int) and isinstance(repo, str) and isinstance(account, str):
                items.append(app_gh.Candidate(iid, rid, repo, account, names_site=named[:1] == [1]))
        return Choice(items, data.get("m") == 1, data.get("w") == 1, int(data["n"]), str(data["h"]),
                      data.get("g") == 1)
    except (ValueError, TypeError, KeyError, AttributeError, y.OAuthError):
        return None


@router.get("/api/repo-access/github-app/choices")
def choices(request: Request, cur: Current = Depends(owner)):
    got = _read_choice(request.cookies.get(nonce_cookie(CHOICE_COOKIE, str(cur.client.id))), cur.client.id,
                       str(cur.session.id))
    if got is None or not got.items:
        return _error("no_choice", 404)
    # more: показаны не все (сначала похожие на адрес сайта); whole_account: приложению отдан весь аккаунт, кабинет
    # советует на GitHub выбрать «Only select repositories» и один репозиторий сайта
    return reply({"items": [c.to_json() for c in got.items], "more": got.more, "whole_account": got.whole,
                  "hidden": got.hidden})


class ChooseBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    installation_id: StrictInt
    repository_id: StrictInt


@router.post("/api/repo-access/github-app/choose")
def choose(body: ChooseBody, request: Request, tasks: BackgroundTasks, cur: Current = Depends(owner),
           db: Session = Depends(get_db), checker: ra.Checker = Depends(ra.get_checker),
           post: repo_notice.Post = Depends(repo_notice.get_post)):
    """Подключить репозиторий из списка, который GitHub показал этому человеку при возврате (подпись в cookie)."""
    got = _read_choice(request.cookies.get(nonce_cookie(CHOICE_COOKIE, str(cur.client.id))), cur.client.id,
                       str(cur.session.id))
    if got is None or not got.items:
        return _error("no_choice", 404)
    picked = next((c for c in got.items if c.installation_id == body.installation_id
                   and c.repository_id == body.repository_id), None)
    if picked is None:
        return _error("no_choice", 404)
    blocked = _blocked(db, cur.client.id)
    db.rollback()
    if blocked is not None:
        return _error(*blocked)
    late = ra.outdated(db, cur.client.id, got.attempt, got.host)
    # свой номер: два выбора из одного списка в двух окнах тоже не затирают друг друга
    attempt = 0 if late else ra.begin_attempt(db, cur.client.id, after=got.attempt)
    if not attempt:
        return _error(late or "superseded", 409)
    try:
        ra.connect_app(db, checker, cur.client.id, cur.user.id, picked,
                       consent_version=ra.APP_CONSENT_VERSION, attempt=attempt, host=got.host)
    except ra.ConnectError as e:
        return _error(e.code, e.status)
    response = reply(ra.view(ra.get(db, cur.client.id), ra.state(db, cur.client.id),
                             ra.consent_version(db, cur.client.id)))
    response.delete_cookie(nonce_cookie(CHOICE_COOKIE, str(cur.client.id)), path=CHOICE_PATH)
    repo_notice.tell(db, post, tasks, cur.client.id, repo_notice.CONNECTED)
    return response
