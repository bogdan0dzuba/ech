"""Доступ к сайту клиента на WordPress в кабинете (решение 76): /api/connections/wordpress.

Клиент берется из сессии (api_routes.current), менять доступ может только владелец клиента; режим «поддержка»
только читает. Пароль приложения приходит в теле запроса (ручной ввод) или в строке запроса callback кнопки «Разрешить»
(Issue #129, решение 125), проверяется на сайте и сохраняется зашифрованным; в ответы, журналы и сообщения об ошибках он
не попадает. Проверка и сохранение у обоих путей одни: wp_credentials.connect.
"""
import logging
from urllib.parse import urlencode, urlsplit

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from echo_api import auth_service as svc
from echo_api import crypto, session_cookie, shown_version, site_setup
from echo_api import wp_authorize as wa
from echo_api import wp_credentials as wpc
from echo_api import yandex_oauth as y
from echo_api.api_routes import Current, current, owner
from echo_api.auth_routes import _peek_ref, nonce_cookie, put_cookie
from echo_api.config import Settings, get_settings
from echo_api.database import get_db
from echo_api.publishing import wp_sections
from echo_api.publishing.wordpress import WordPressCredentials

router = APIRouter(prefix="/api/connections/wordpress")
log = logging.getLogger("echo_api.wordpress")


def _error(code: str, status: int = 422):
    headers = {"Retry-After": str(wpc.CHECK_INTERVAL)} if code in ("rate_limited", "busy") else None
    return JSONResponse({"error": code}, status_code=status, headers=headers)


class AccessBody(BaseModel):
    # repr=False: тело запроса с паролем не печатается в отладочных выводах pydantic
    username: str = Field(max_length=60)
    app_password: str = Field(max_length=64, repr=False)
    path: str = Field(default="", max_length=100)


@router.get("")
def get_access(cur: Current = Depends(current), db: Session = Depends(get_db)):
    return wpc.view(wpc.get(db, cur.client.id))


@router.put("")
def put_access(body: AccessBody, cur: Current = Depends(owner), db: Session = Depends(get_db),
               checker: wpc.Checker = Depends(wpc.get_checker)):
    """Проверить доступ на сайте и сохранить. Непроверенный доступ не сохраняется, прежний остается как был."""
    try:
        username = wpc.normalize_username(body.username)
        password = wpc.normalize_password(body.app_password)  # основной пароль никуда не отправляется
    except wpc.InputError as e:
        return _error(e.code)
    site = wpc.site_of(db, cur.client.id)
    if site is None:
        return _error("no_site", 409)
    try:
        url = wpc.wp_url(site.url, body.path)
    except wpc.InputError as e:
        return _error(e.code)
    try:
        row = wpc.connect(db, checker, cur.client.id, cur.user.id, url, username, password)
    except wpc.ConnectError as e:
        return _error(e.code, e.status)
    return wpc.view(row)


@router.post("/check")
def check_access(cur: Current = Depends(owner), db: Session = Depends(get_db),
                 checker: wpc.Checker = Depends(wpc.get_checker)):
    """Проверить сохраненный доступ заново (клиент поменял роль, включил пароли приложений и т.п.).
    Временный сбой: статус не меняется, в ответе поле problem."""
    try:
        row, transient = wpc.recheck(db, checker, cur.client.id, cur.user.id)
    except wpc.ConnectError as e:
        return _error(e.code, e.status)
    body = wpc.view(row)
    if transient:
        body["problem"] = transient
    return body


class SectionBody(BaseModel):
    section_id: int | None = Field(ge=1, le=wp_sections.MAX_ID)  # null: рубрика по умолчанию сайта


@router.put("/section")
def put_section(body: SectionBody, cur: Current = Depends(owner), db: Session = Depends(get_db),
                expected: shown_version.Expected = None):
    """Раздел сайта, в который выходят следующие статьи. Вышедшие не переносим.
    expected: версия доступа с экрана, он уже другой: 409 connection_changed."""
    try:
        return wpc.view(wpc.set_section(db, cur.client.id, cur.user.id, body.section_id, expected))
    except wpc.ConnectError as e:
        return _error(e.code, e.status)


@router.delete("")
def delete_access(cur: Current = Depends(owner), db: Session = Depends(get_db),
                  checker: wpc.Checker = Depends(wpc.get_checker), expected: shown_version.Expected = None):
    """Отключить: стереть пароль у нас (всегда), затем попытаться удалить пароль приложения на сайте.
    Отзыв на сайте не ограничивается частотой проверок: отключение не должно ждать.
    expected: версия доступа с экрана, он уже другой: 409 connection_changed, на сайт не ходим."""
    try:
        erased = wpc.revoke(db, cur.client.id, cur.user.id, expected=expected)
    except wpc.OwnerChanged:  # проект передали, пока запрос ждал
        return _error("owner_only", 403)
    if erased is None:
        return _error("not_connected", 409)
    creds, uuid = erased
    remote = False
    if creds is not None:
        try:
            remote = checker.revoke(cur.client.id, creds, uuid)
        except Exception:  # noqa: BLE001 - у нас доступ уже стерт; сбой отзыва на сайте значит «отзовите сами»
            remote = False
    return {"remote_revoked": remote}


class AuthorizeBody(BaseModel):
    path: str = Field(default="", max_length=100)  # подкаталог установки, как у ручного ввода


@router.post("/authorize")
def authorize(body: AuthorizeBody | None = None, cur: Current = Depends(owner), db: Session = Depends(get_db),
              settings: Settings = Depends(get_settings), checker: wpc.Checker = Depends(wpc.get_checker)):
    """Начало подключения кнопкой «Разрешить»: найти на сайте клиента страницу `authorize-application.php` и отдать
    адрес с подписанным state. Ответ: {authorize_url}. Механизма нет или он выключен: {error: no_authorize}, кабинет
    оставляет ручной ввод. Только владелец; обращения к сайту не чаще раза в CHECK_INTERVAL секунд (тот же счетчик,
    что у проверки)."""
    site = wpc.site_of(db, cur.client.id)
    if site is None:
        return _error("no_site", 409)
    try:
        url = wpc.wp_url(site.url, body.path if body else "")
    except wpc.InputError as e:
        return _error(e.code)
    try:
        address, nonce = begin(db, settings, checker, cur.client.id, url,
                               lambda attempt: wa.ref(cur.client.id, url, attempt), cur.session.id)
    except BeginError as e:
        return _error(e.code, e.status)
    response = JSONResponse({"authorize_url": address})
    name = nonce_cookie(wa.NONCE_COOKIE, str(cur.client.id))
    put_cookie(response, name, nonce, settings, wa.COOKIE_PATH, y.STATE_TTL)
    return response


class BeginError(Exception):
    def __init__(self, code: str, status: int = 422):
        super().__init__(code)
        self.code, self.status = code, status


def begin(db: Session, settings: Settings, checker: wpc.Checker, client_id, url: str, ref, session,
          plugin_only: bool = False) -> tuple[str, str]:
    """(адрес страницы «Разрешить» с подписанным state, nonce для cookie). Общее для кабинета и ссылки клиента.
    ref(номер попытки): что подписать в state.
    plugin_only (ссылка клиента): годится только страница плагина Echo AI Connect, встроенная страница WordPress дала бы
    доступ вошедшего администратора, а такой мы не принимаем."""
    if wa.callback_urls(settings.api_origin, "x") is None:
        raise BeginError("not_configured", 503)  # адрес возврата обязан быть https: иначе WordPress его не примет
    attempt = wpc.allow_call(db, client_id)
    if not attempt:
        raise BeginError("rate_limited", 429)
    try:
        found, problem = checker.find_authorize(client_id, url, plugin=plugin_only)
    except wpc.Busy:
        raise BeginError("busy", 503) from None
    if problem is not None:
        raise BeginError(problem)
    endpoint = wa.valid_endpoint(found, url) if found else None
    if endpoint is None:
        raise BeginError("no_authorize")
    if plugin_only and not endpoint.endswith(wa.PLUGIN_FILE):
        raise BeginError("no_plugin")
    try:
        state, nonce = y.make_state(y.state_key(), ref(attempt), str(session), svc.NoNonceStore())
    except y.OAuthError:
        raise BeginError("oauth_failed", 503) from None
    return wa.authorize_url(endpoint, *wa.callback_urls(settings.api_origin, state), state), nonce


def _back(settings: Settings, result: str, used: str | None = None) -> RedirectResponse:
    """Всегда 303 на экран доступа в кабинете с кодом результата (ok, rejected или код ошибки), без строки запроса
    WordPress: пароль не возвращается и не отражается. used: имя cookie nonce, когда state принят и израсходован, она
    очищается; чужой запрос с негодным state ее не стирает (иначе он ломал бы подключение, которое идет у клиента)."""
    response = RedirectResponse(settings.app_origin + "/connect?" + urlencode({"step": "access", "wordpress": result}),
                                status_code=303)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    if used:
        response.delete_cookie(used, path=wa.COOKIE_PATH)
    return response


@router.get("/callback")
def callback(request: Request, db: Session = Depends(get_db), settings: Settings = Depends(get_settings),
             checker: wpc.Checker = Depends(wpc.get_checker), runner=Depends(site_setup.get_runner),
             deps=Depends(site_setup.get_deps)):
    """Возврат с сайта клиента после «Разрешить» или отказа. В строке запроса лежит пароль приложения (так задумано
    механизмом WordPress): он читается только из request.query_params, не попадает в аргументы функций, исключения и
    журналы (сбой логируется одним именем класса), ответ 303 строки запроса не содержит."""
    if wa.parse_link_ref(_peek_ref(request.query_params.get("state", ""))) is not None:
        from echo_api import access_site  # подключение по ссылке клиента; импорт на месте, без цикла

        return access_site.callback(request, db, checker, lambda cid: site_setup.resume(db, cid, runner, deps))
    used = []  # имя cookie израсходованного state (пустой список: не израсходован)
    try:
        result = _finish(request, db, settings, checker, used)
    except crypto.CryptoError:  # KeyUnavailable тоже: ключа шифрования нет или он не тот
        db.rollback()
        result = "storage"
    except Exception as e:  # noqa: BLE001 - только имя класса: в сообщении и цепочке может быть запрос с паролем
        db.rollback()
        log.error("wordpress callback: сбой %s", type(e).__name__)
        result = "failed"
    return _back(settings, result, used[0] if used else None)


def _finish(request: Request, db: Session, settings: Settings, checker: wpc.Checker, used: list) -> str:
    query = request.query_params
    state = query.get("state", "")
    found = svc.user_for_session(db, session_cookie.token(request.scope, settings), settings)
    if found is None:
        return "session_expired"
    user, sess, _ = found
    # клиент и адрес берем из ref подписанного state (вкладка и заголовок проекта на возврате недоступны, как у Google);
    # подпись и совпадение ref проверяет check_state ниже, членство и роль владельца проверяются до него
    parsed = wa.parse_ref(_peek_ref(state))
    if parsed is None:
        return "state_invalid"
    membership = svc.client_for_user(db, user, parsed[0])
    if membership is None:
        return "state_invalid"
    client, role = membership
    if role != "owner":
        return "owner_only"
    url, attempt = parsed[1], parsed[2]
    name = nonce_cookie(wa.NONCE_COOKIE, str(client.id))
    try:
        ok = y.check_state(y.state_key(), state, request.cookies.get(name, ""), str(sess.id),
                           svc.DbNonceStore(db)) == wa.ref(client.id, url, attempt)
    except y.OAuthError:
        ok = False
    if not ok:
        return "state_invalid"
    used.append(name)
    result = outcome(db, request, client.id, user.id, url, checker, attempt)
    if result != "ok":
        wpc.audit_authorize(db, client.id, user.id, result)
    return result


def _discard(checker: wpc.Checker, client_id, url: str, login: str, password: str) -> None:
    """Пароль выдан сайтом, но не сохранен: отозвать его на сайте по проверенному адресу
    (best effort, исход не меняет)."""
    try:
        checker.discard(client_id, WordPressCredentials(url, login, password))
    except Exception:  # noqa: BLE001 - без сообщения и цепочки: в них запрос с паролем
        pass


def drop_issued(request: Request, url: str, checker: wpc.Checker, whose) -> None:
    """Возврат принят, а сохранять доступ уже некуда: отозвать выданный пароль, если он от того же WordPress.
    whose: чье место занять (Places), клиента у закрытой ссылки уже не узнать."""
    query = request.query_params
    try:
        login = wpc.normalize_username(query.get("user_login") or "")
        password = wpc.normalize_password(query.get("password") or "")
    except wpc.InputError:
        return
    if wa.same_install(query.get("site_url"), url):
        _discard(checker, whose, url, login, password)


def _same_host_target(site_url: str, url: str) -> str | None:
    """Адрес WordPress на хосте из state с подкаталогом из site_url
    (если тот же хост и подкаталог допустим), иначе None."""
    if not wa.same_host(site_url, url):
        return None
    try:
        return wpc.wp_url("https://" + urlsplit(url).netloc, urlsplit(site_url).path)
    except wpc.InputError:
        return None


def outcome(db, request, client_id, user_id, url, checker, attempt: int, link_valid=None) -> str:
    query = request.query_params
    if query.get("rejected") or query.get("success") == "false":
        return "rejected"
    site_url, login, secret = query.get("site_url"), query.get("user_login"), query.get("password")
    if not site_url or not login or not secret:
        return "bad_response"
    try:  # нерабочий формат пароля никуда не отправляется (это может быть основной пароль): отзывать нечем
        username = wpc.normalize_username(login)
        password = wpc.normalize_password(secret)
    except wpc.InputError as e:
        return e.code
    if not wa.same_install(site_url, url):
        # пароль выдал другой адрес: отзыв только на нашем хосте из state и только если site_url указывает на него же
        # (другой подкаталог); на чужом хосте не отзываем и пароль туда не отправляем
        target = _same_host_target(site_url, url)
        if target is not None:
            _discard(checker, client_id, target, username, password)
        return "host_mismatch"
    try:
        site = wpc.site_of(db, client_id)
        if site is None:
            result = "no_site"
        elif wpc.wp_url(site.url, urlsplit(url).path) != url:  # сайт в кабинете сменили, пока клиент был на WordPress
            result = "site_changed"
        else:
            result = None
    except wpc.InputError:
        result = "site_changed"
    except Exception:
        _discard(checker, client_id, url, username, password)
        raise
    if result is not None:
        _discard(checker, client_id, url, username, password)
        return result
    try:
        wpc.connect(db, checker, client_id, user_id, url, username, password, limit=False, issued=True,
                    link_valid=link_valid, attempt=attempt)
    except wpc.ConnectError as e:
        return e.code
    return "ok"
