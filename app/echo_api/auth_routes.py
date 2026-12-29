"""Маршруты входа через Яндекс ID. Это переходы браузера: ошибки возвращаются редиректом с ?auth_error=<код>."""
import secrets
import uuid
from urllib.parse import urlencode

from fastapi import APIRouter, BackgroundTasks, Depends, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, StrictBool
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from echo_api import account_switch, connections, crypto, first_collect, session_cookie, site_setup
from echo_api import auth_service as svc
from echo_api import email_auth as ea
from echo_api import support as support_mod
from echo_api import yandex_oauth as y
from echo_api.config import Settings, get_settings
from echo_api.database import get_db
from echo_api.gateway import YandexGateway, get_gateway
from echo_api.models import UserSession
from echo_api.source_limit import sessions as known_sessions
from echo_api.yandex_api import get_api

router = APIRouter()
FLOW_COOKIE = "echo_oauth_flow"  # на сервере с __Host-: вход начал и завершил один браузер (session_cookie)
NONCE_COOKIE = "echo_oauth_nonce"
OFFER_COOKIE = "echo_offer"  # отметка об оферте на время перехода в Яндекс
OAUTH_PATH = "/auth/yandex"
LINK_REF = "link|"  # привязка Яндекс ID к вошедшему аккаунту (решение 50): state несет id человека


def client_ref(settings: Settings) -> str:
    return "login|" + settings.consent_version


def _back(settings: Settings, error: str | None = None) -> RedirectResponse:
    url = settings.app_origin + "/"
    if error:
        url += "?" + urlencode({"auth_error": error})
    response = RedirectResponse(url, status_code=302)
    response.headers["Cache-Control"] = "no-store"
    return response


def _clear_flow(response: Response, settings: Settings):
    session_cookie.drop(response, session_cookie.host_name(FLOW_COOKIE, settings), settings)
    response.delete_cookie(NONCE_COOKIE, path=OAUTH_PATH)
    response.delete_cookie(OFFER_COOKIE, path=OAUTH_PATH)


def put_cookie(response: Response, name, value, settings: Settings, path="/", max_age=None):
    response.set_cookie(
        name, value, max_age=max_age, path=path, httponly=True, secure=settings.cookie_secure, samesite="lax"
    )


def nonce_cookie(base: str, project: str | None) -> str:
    """Имя cookie для подключения из проекта или по ссылке клиента (тогда project это id приглашения): свое у каждого,
    поэтому «Подключить» в другой вкладке не сбивает первую (Issue #478). project приходит и из непроверенного state:
    это только имя, сам nonce сверяет check_state."""
    try:
        return f"{base}_{uuid.UUID(project or '').hex}"
    except ValueError:
        return base


class StartBody(BaseModel):
    consent: StrictBool = False
    offer: StrictBool = False  # принятие оферты: нужно только новому клиенту (auth_service._need_offer)


@router.post("/auth/yandex/start")
def start(body: StartBody, request: Request, settings: Settings = Depends(get_settings)):
    """Кабинет вызывает после галочки согласия (fetch с credentials, Origin проверяется) и переходит по `url`."""
    if body.consent is not True:
        return JSONResponse({"error": "consent_required"}, status_code=400)
    flow_id = secrets.token_urlsafe(24)
    try:
        url, nonce = y.start(
            y.state_key(), client_ref(settings), flow_id, svc.NoNonceStore(),
            optional_scopes=(y.EMAIL_SCOPE,) if settings.yandex_email else ()
        )
    except y.OAuthError:
        return JSONResponse({"error": "oauth_failed"}, status_code=503)  # ключи приложения не заданы
    response = JSONResponse({"url": url})
    put_cookie(response, session_cookie.host_name(FLOW_COOKIE, settings), flow_id, settings, "/", y.STATE_TTL)
    put_cookie(response, NONCE_COOKIE, nonce, settings, OAUTH_PATH, y.STATE_TTL)
    if body.offer:
        put_cookie(response, OFFER_COOKIE, "1", settings, OAUTH_PATH, y.STATE_TTL)
    elif OFFER_COOKIE in request.cookies:  # отметку сняли и начали вход заново
        response.delete_cookie(OFFER_COOKIE, path=OAUTH_PATH)
    return response


def _peek_ref(state: str):
    """client_ref из state до проверки подписи: только чтобы выбрать ветку. Проверку делает check_state."""
    try:
        return str(y.read_state(state)["c"])
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


def _back_connect(settings: Settings, error: str | None = None) -> RedirectResponse:
    url = settings.app_origin + "/?" + urlencode({"connect_error": error} if error else {"connected": "1"})
    response = RedirectResponse(url, status_code=302)
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/auth/yandex/callback")
def callback(
    request: Request,
    tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    gateway: YandexGateway = Depends(get_gateway),
    api=Depends(get_api),
    collector=Depends(first_collect.get_runner),
    collect_deps=Depends(first_collect.get_deps),
    setup_runner=Depends(site_setup.get_runner),
    setup_deps=Depends(site_setup.get_deps),
    sender=Depends(ea.get_mailer),
):
    def resume(client_id):
        site_setup.resume(db, client_id, setup_runner, setup_deps)

    if request.query_params.get("state", "").startswith("access_"):
        from echo_api import access_routes

        return access_routes.callback(request, db, "yandex", gateway, api, collector, collect_deps, resume)
    query = dict(request.query_params)
    nonce = request.cookies.get(NONCE_COOKIE, "")
    ref = _peek_ref(query.get("state", ""))
    if ref is not None and ref.startswith(LINK_REF):
        result = _finish_link(request, query, nonce, db, settings, gateway, tasks, sender)
    elif ref is not None and not ref.startswith("login|"):
        def connected(client_id):
            first_collect.safely(client_id, first_collect.YANDEX, collector, collect_deps)
            resume(client_id)

        name = nonce_cookie(NONCE_COOKIE, ref.removeprefix(y.STATISTICS_REF))
        result = _finish_connect(request, query, request.cookies.get(name, ""), db, settings, gateway, connected)
        result.delete_cookie(name, path=OAUTH_PATH)  # вход и подключения других проектов идут своим чередом
        return result
    else:
        flow_id = session_cookie.single(request.scope, session_cookie.host_name(FLOW_COOKIE, settings)) or ""
        result = _finish_login(query, flow_id, nonce, db, settings, gateway,
                               svc.device_label(request.headers.get("user-agent")), request,
                               request.cookies.get(OFFER_COOKIE) == "1")
    _clear_flow(result, settings)
    return result


def _finish_login(query, flow_id, nonce, db, settings, gateway, device=None, request=None, offer=False) -> Response:
    if query.get("error") == "access_denied":
        return _back(settings, "denied")
    try:
        # проверка state, одноразовости и потока; код меняется на токены только после нее
        ref = y.check_state(y.state_key(), query.get("state", ""), nonce, flow_id, svc.DbNonceStore(db))
        if query.get("error") or not query.get("code"):
            raise y.OAuthError("нет кода")
        if ref != client_ref(settings):
            raise y.OAuthError("версия согласия изменилась")
        tokens = gateway.exchange_code(query["code"])
        info = gateway.user_info(tokens.access_token)
        user = svc.sign_in(db, info, settings, offer)
    except svc.AuthError as e:
        return _back(settings, e.code)
    except y.OAuthError:
        return _back(settings, "oauth_failed")
    raw = svc.create_session(db, user, settings, method="yandex", device=device)
    stored = _store_login_tokens(db, user, info, tokens, y.started_at(query["state"]))
    response = _back(settings) if stored else _back_connect(settings, "storage")
    session_cookie.put_session(response, raw, settings, settings.session_days * 86400)
    if request is not None:  # прежний аккаунт этого браузера остается доступен сменой аккаунта (account_switch)
        account_switch.after_login(request, response, db, user, raw, settings)
    return response


def _store_login_tokens(db, user, info, tokens, started=None) -> bool:
    """Токены аналитики, выданные при входе, сохраняются в подключение клиента только если подключения еще нет.

    Вход не перезаписывает существующее подключение: иначе «Отключить» отменялось бы следующим входом,
    а подключение другого Яндекс-аккаунта заменялось бы аккаунтом входа. Токены владельца пишет только
    владелец клиента. Вход от сбоя хранилища не зависит. started: начало входа, более новое подключение он не меняет.
    """
    granted = set((tokens.scope or "").split())
    if tokens.scope is not None and not granted & {"metrika:read", "webmaster:hostinfo"}:
        return True  # аналитика не выдана: хранить нечего
    try:
        found = svc.client_for_user(db, user)
        if found is None:
            return False
        client, role = found
        if role != "owner" or not svc.lock_owner(db, user.id, client.id):
            db.rollback()
            return True
        # строка блокируется и перечитывается: «Отключить» между проверкой и записью не должно оживать
        existing = connections.get(db, client.id, lock=True)
        healing = existing is not None and existing.status == "needs_action" and existing.provider_uid == info.uid
        if existing is not None and not healing:
            db.rollback()
            return True  # отозванное и чужого аккаунта подключение вход не трогает
        connections.save_tokens(db, client.id, user.id, info.uid, tokens, started=started)
        return True
    except connections.Superseded:
        return True
    except IntegrityError:  # параллельный вход мог уже создать подключение
        db.rollback()
        return connections.get(db, client.id) is not None
    except crypto.CryptoError:
        db.rollback()
        return False


def _finish_connect(request, query, nonce, db, settings, gateway, connected=None) -> Response:
    """Подключение аналитики вошедшим клиентом (может быть другой Яндекс-аккаунт, чем при входе). connected(client_id):
    после сохранения токенов, первый сбор того, что уже выбрано (first_collect)."""
    if query.get("error") == "access_denied":
        return _back_connect(settings, "denied")
    found = svc.user_for_session(db, session_cookie.token(request.scope, settings), settings)
    if found is None:
        return _back_connect(settings, "session_expired")
    user, sess, _ = found
    # проект берется из state (его подписал /connections/yandex/start для проекта вкладки), а не «первый клиент»
    # (решение 107): сначала только членство человека в нем, потом check_state проверяет подпись и совпадение id
    wanted = _peek_ref(query.get("state", ""))
    statistics = wanted is not None and wanted.startswith(y.STATISTICS_REF)
    if statistics:
        wanted = wanted[len(y.STATISTICS_REF):]
    membership = None if wanted is None else svc.client_for_user(db, user, wanted)
    if membership is None or membership[1] != "owner":
        return _back_connect(settings, "oauth_failed")
    client = membership[0]
    try:
        ref = y.check_state(y.state_key(), query.get("state", ""), nonce, str(sess.id), svc.DbNonceStore(db))
        expected = (y.STATISTICS_REF if statistics else "") + str(client.id)
        if query.get("error") or not query.get("code") or ref != expected:
            raise y.OAuthError("неверный ответ")
        # обычное подключение просит и webmaster:verify, но без него подключение рабочее (connections.complete):
        # не выданное право не отменяет подключение, его добирает кнопка статистики (решение 838)
        required = y.STATISTICS_SCOPES if statistics else y.BASE_SCOPES
        tokens = gateway.exchange_code(query["code"], required=required)
        if tokens.scope is None:
            # При полной выдаче Яндекс может опустить scope: выдано все, что просит connect_start. Право создавать
            # счетчик (Issue #1207) просит только подключение, вход его не просит и выданным не считает.
            tokens.scope = " ".join((*y.SCOPES, *y.write_scopes()))
        info = gateway.user_info(tokens.access_token)
        if not svc.lock_owner(db, user.id, client.id):  # проект передали, пока отвечал Яндекс
            db.rollback()
            return _back_connect(settings, "oauth_failed")
        connections.save_tokens(db, client.id, user.id, info.uid, tokens, started=y.started_at(query["state"]))
    except connections.Superseded:
        return _back_connect(settings, "superseded")
    except y.ScopesMissing:
        return _back_connect(settings, "scopes_missing")
    except crypto.CryptoError:
        db.rollback()
        return _back_connect(settings, "storage")
    except y.OAuthError:
        return _back_connect(settings, "oauth_failed")
    if connected is not None:
        connected(client.id)
    return _back_connect(settings)


def _back_link(settings: Settings, error: str | None = None, merged=False) -> RedirectResponse:
    if error:
        params = {"link_error": error}
    else:
        params = {"linked": "yandex", "merged": "1"} if merged else {"linked": "yandex"}
    response = RedirectResponse(settings.app_origin + "/settings?" + urlencode(params), status_code=302)
    response.headers["Cache-Control"] = "no-store"
    return response


def _finish_link(request, query, nonce, db, settings, gateway, tasks, sender) -> Response:
    """Привязка Яндекс ID к аккаунту, вошедшему по почте (решение 50). state привязан к этой сессии и одноразовый,
    поэтому чужой код Яндекса к чужому аккаунту не прикрепить. Токены с правом только login:info не хранятся."""
    if query.get("error") == "access_denied":
        return _back_link(settings, "denied")
    found = svc.user_for_session(db, session_cookie.token(request.scope, settings), settings)
    if found is None:
        return _back_link(settings, "session_expired")
    user, sess, _ = found
    try:
        ref = y.check_state(y.state_key(), query.get("state", ""), nonce, str(sess.id), svc.DbNonceStore(db))
        if query.get("error") or not query.get("code") or ref != LINK_REF + str(user.id):
            raise y.OAuthError("неверный ответ")
        tokens = gateway.exchange_code(query["code"])
        info = gateway.user_info(tokens.access_token)
    except y.OAuthError:
        return _back_link(settings, "oauth_failed")
    try:
        keep, merged, added = svc.link_identity(db, user, yandex=info)
    except svc.LinkError as e:
        return _back_link(settings, e.code)
    if added and keep.email and ea.email_enabled(settings):
        # как при отвязке и смене пароля: о новом входе в аккаунт человек узнает из своей почты
        tasks.add_task(ea.send_notice, sender, "login_method_added", keep.email, settings.app_origin)
    response = _back_link(settings, merged=merged)
    if keep.id != user.id:  # текущий пустой аккаунт удален при слиянии: сессия ведет в оставшийся
        raw = svc.create_session(db, keep, settings, method="merge",
                                 device=svc.device_label(request.headers.get("user-agent")))
        session_cookie.put_session(response, raw, settings, settings.session_days * 86400)
    return response


@router.post("/auth/logout", status_code=204)
def logout(request: Request, db: Session = Depends(get_db), settings: Settings = Depends(get_settings)):
    raw = session_cookie.token(request.scope, settings)
    owner_id = None
    if raw:
        owner_id = db.scalar(select(UserSession.user_id).where(UserSession.token_hash == svc.hash_token(raw)))
    if owner_id is not None and account_switch.header_mismatch(request, owner_id):
        # вкладка показывает другой аккаунт (сменили в соседней вкладке): «Выйти» не закрывает чужой текущий вход
        return JSONResponse({"error": "account_changed"}, status_code=409)
    if owner_id is not None:
        support_mod.end_open(db, owner_id)  # режим поддержки закрывается на сервере, не только в браузере
    svc.end_session(db, raw)  # commit тут же
    response = Response(status_code=204)
    session_cookie.drop_session(response, settings)
    response.delete_cookie("echo_support", path="/")  # режим поддержки не переживает выход
    return response


@router.post("/auth/logout-all")
def logout_all(request: Request, db: Session = Depends(get_db), settings: Settings = Depends(get_settings)):
    """Выход со всех устройств: закрывает все сессии человека, включая эту (Issue #195). Без входа 401."""
    found = svc.user_for_session(db, session_cookie.token(request.scope, settings), settings)
    if found is None:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    if account_switch.header_mismatch(request, found[0].id):
        return JSONResponse({"error": "account_changed"}, status_code=409)
    support_mod.end_open(db, found[0].id)
    ended = db.execute(delete(UserSession).where(UserSession.user_id == found[0].id)).rowcount
    db.commit()
    known_sessions.forget_user(found[0].id)  # приоритет в ограничителях снимается сразу (Issue #715)
    response = JSONResponse({"ended": ended})
    session_cookie.drop_session(response, settings)
    response.delete_cookie("echo_support", path="/")  # режим поддержки не переживает выход
    return response
