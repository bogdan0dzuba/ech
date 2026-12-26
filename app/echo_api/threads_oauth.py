"""Параметры OAuth Threads. Хранение и привязка состояния к клиенту остаются вызывающему коду."""
import hmac
import re
from urllib.parse import urlencode, urlsplit

import httpx


class ThreadsOAuthError(RuntimeError):
    """Безопасная для журнала ошибка OAuth без ответа сервиса и секретов."""


def _redirect(uri):
    try:
        p = urlsplit(uri)
        if p.scheme != "https" or not p.hostname or p.username or p.password or p.fragment or p.query:
            raise ValueError()
    except ValueError:
        raise ValueError("неверный HTTPS callback") from None


def authorization_url(app_id: str, redirect_uri: str, state: str) -> str:
    _redirect(redirect_uri)
    if not re.fullmatch(r"[0-9]+", app_id) or not state or not isinstance(state, str):
        raise ValueError("неверные параметры OAuth")
    return "https://threads.com/oauth/authorize?" + urlencode({
        "client_id": app_id, "redirect_uri": redirect_uri, "scope": "threads_basic,threads_content_publish",
        "response_type": "code", "state": state,
    })


def callback_code(params, expected_state: str) -> str:
    """Вызывающий код обязан извлечь и одноразово погасить состояние своего клиента."""
    state = params.get("state")
    if (not isinstance(state, str) or not isinstance(expected_state, str) or not expected_state
            or not hmac.compare_digest(
                state.encode(), expected_state.encode())):
        raise ThreadsOAuthError("неверное состояние OAuth")
    code = params.get("code")
    if params.get("error") or not isinstance(code, str) or not code or "#" in code:
        raise ThreadsOAuthError("авторизация Threads не завершена")
    return code


def exchange_code(app_id: str, app_secret: str, redirect_uri: str, code: str, *, transport=None) -> tuple[str, str]:
    """Однократный обмен. Возвращает токен и ID пользователя для защищенного хранения."""
    _redirect(redirect_uri)
    if not re.fullmatch(r"[0-9]+", app_id) or not app_secret or not code:
        raise ValueError("неверные параметры OAuth")
    try:
        with httpx.Client(transport=transport, timeout=20, follow_redirects=False, trust_env=False) as client:
            response = client.post("https://graph.threads.com/oauth/access_token", data={
                "client_id": app_id, "client_secret": app_secret, "redirect_uri": redirect_uri,
                "code": code, "grant_type": "authorization_code",
            })
            if response.status_code != 200:
                raise ThreadsOAuthError("обмен кода Threads отклонен или не подтвержден")
            data = response.json()
            token, uid = data.get("access_token"), str(data.get("user_id", ""))
            if not isinstance(token, str) or not token or not re.fullmatch(r"[0-9]+", uid):
                raise ThreadsOAuthError("неверный ответ OAuth Threads")
            return token, uid
    except (httpx.HTTPError, ValueError, AttributeError):
        raise ThreadsOAuthError("обмен кода Threads не подтвержден") from None


def _project_ref(project_id):
    import uuid

    return "threads|" + str(uuid.UUID(str(project_id)))


def start_flow(app_id, redirect_uri, project_id, owner_session_id, state_key, store, now=None):
    """ID проекта и сессии берутся из проверенного сервером доступа владельца."""
    from echo_api import yandex_oauth as shared

    state, nonce = shared.make_state(state_key, _project_ref(project_id), owner_session_id, store, now)
    return authorization_url(app_id, redirect_uri, state), nonce


def finish_flow(params, nonce, project_id, owner_session_id, state_key, store, now=None):
    """Перед вызовом проверить роль владельца в текущем проекте. store.consume должен быть атомарным."""
    from echo_api import yandex_oauth as shared

    try:
        ref = shared.check_state(state_key, params.get("state", ""), nonce, owner_session_id, store, now)
        if not hmac.compare_digest(ref, _project_ref(project_id)):
            raise ValueError()
        code = params.get("code")
        if params.get("error") or not isinstance(code, str) or not code or "#" in code:
            raise ValueError()
        return code
    except (shared.OAuthError, ValueError, TypeError):
        raise ThreadsOAuthError("авторизация Threads не подтверждена") from None


def refresh_long_token(token, issued_at, expires_at, *, now, get):
    """get(path, params) выполняется сервером без журналирования URL. Ошибка требует сверки или нового входа."""
    if not token or now < issued_at + 86400 or now >= expires_at:
        raise ThreadsOAuthError("needs_action: токен нельзя продлить сейчас")
    try:
        status, data = get("https://graph.threads.com/refresh_access_token",
                           {"grant_type": "th_refresh_token", "access_token": token})
        value, ttl = data.get("access_token"), data.get("expires_in")
        if status != 200 or not isinstance(value, str) or not value or type(ttl) is not int or ttl <= 0:
            raise ValueError()
        return value, now + ttl
    except Exception:  # noqa: BLE001 - ответы и URL могут содержать токен
        raise ThreadsOAuthError("needs_action: продление не подтверждено") from None
