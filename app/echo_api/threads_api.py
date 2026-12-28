"""Обращения к Threads при подключении профиля: согласие, токены, имя профиля (docs/THREADS.md).

Документы Meta: https://developers.facebook.com/documentation/threads/get-started (согласие и короткий токен на час) и
https://developers.facebook.com/documentation/threads/get-started/long-lived-tokens (обмен на 60 дней и продление).
Токен и секрет приложения Meta принимает только в адресе запроса, поэтому сеть на http.client: httpx и urllib3 пишут
адреса в журнал. Ответы площадки в ошибки не попадают.
"""
import http.client
import json
import re
from dataclasses import dataclass
from urllib.parse import urlencode

HOST = "graph.threads.net"
AUTHORIZE_URL = "https://threads.com/oauth/authorize"
SCOPES = "threads_basic,threads_content_publish"
TIMEOUT = 20
LIMIT = 65536
TTL_MAX = 400 * 86400
DEAD = frozenset((190, 102))  # токен отозван или истек; остальное может быть сбоем площадки
_UID = re.compile(r"[0-9]{1,32}")
_NAME = re.compile(r"[A-Za-z0-9._]{1,64}")


class ThreadsError(RuntimeError):
    """code: denied (площадка отказала), dead (токен не действует), network (нет понятного ответа)."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, repr=False)
class Token:
    value: str
    expires_in: int


@dataclass(frozen=True)
class Profile:
    user_id: str
    username: str


def authorize_url(app_id: str, redirect_uri: str, state: str) -> str:
    return AUTHORIZE_URL + "?" + urlencode({"client_id": app_id, "redirect_uri": redirect_uri, "scope": SCOPES,
                                            "response_type": "code", "state": state})


def _http(method: str, path: str, body: str | None, headers: dict) -> tuple[int, bytes]:
    conn = http.client.HTTPSConnection(HOST, timeout=TIMEOUT)
    try:
        conn.request(method, path, body=body, headers=headers)
        response = conn.getresponse()
        return response.status, response.read(LIMIT + 1)
    finally:
        conn.close()


class ThreadsApi:
    """send(метод, путь, тело, заголовки) -> (код, байты): тесты подменяют сеть."""

    def __init__(self, send=_http):
        self._send = send

    def _ask(self, method: str, path: str, fields: dict, token: str = "") -> dict:
        query, headers = urlencode(fields), {"Accept": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        if method == "POST":
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        try:
            status, raw = self._send(method, path if method == "POST" else path + "?" + query,
                                     query if method == "POST" else None, headers)
            data = json.loads(raw) if len(raw) <= LIMIT else None
        except (OSError, http.client.HTTPException, ValueError, RecursionError):
            raise ThreadsError("network") from None  # причина может содержать адрес с токеном
        if status == 200 and isinstance(data, dict) and "error" not in data:
            return data
        error = data.get("error") if isinstance(data, dict) else None
        code = error.get("code") if isinstance(error, dict) else None
        if type(code) is int and code in DEAD:
            raise ThreadsError("dead")
        raise ThreadsError("denied" if 400 <= status < 500 and status != 429 else "network")

    def _token(self, data: dict) -> Token:
        value, ttl = data.get("access_token"), data.get("expires_in")
        if not isinstance(value, str) or not re.fullmatch(r"[\x21-\x7e]{10,2000}", value) \
                or type(ttl) is not int or not 0 < ttl <= TTL_MAX:
            raise ThreadsError("network")
        return Token(value, ttl)

    def exchange(self, app_id: str, secret: str, redirect_uri: str, code: str) -> Token:
        """Код согласия на токен, живущий 60 дней (короткий живет час и нигде не хранится)."""
        short = self._ask("POST", "/oauth/access_token", {
            "client_id": app_id, "client_secret": secret, "grant_type": "authorization_code",
            "redirect_uri": redirect_uri, "code": code}).get("access_token")
        if not isinstance(short, str) or not short:
            raise ThreadsError("network")
        return self._token(self._ask("GET", "/access_token", {
            "grant_type": "th_exchange_token", "client_secret": secret, "access_token": short}))

    def refresh(self, token: str) -> Token:
        """Новые 60 дней. Площадка требует, чтобы токену было больше суток."""
        return self._token(self._ask("GET", "/refresh_access_token",
                                     {"grant_type": "th_refresh_token", "access_token": token}))

    def profile(self, token: str) -> Profile:
        data = self._ask("GET", "/v1.0/me", {"fields": "id,username"}, token)
        uid, name = str(data.get("id", "")), data.get("username")
        if not _UID.fullmatch(uid) or not isinstance(name, str) or not _NAME.fullmatch(name):
            raise ThreadsError("network")
        return Profile(uid, name)


def get_threads_api() -> ThreadsApi:
    return ThreadsApi()
