"""GitHub App Echo AI (Issue #757, этап 5 docs/SITE-REPO.md, docs/GITHUB-APP.md): подключение сайта из репозитория
без ключа клиента.

Клиент ставит приложение на свой аккаунт или организацию и выбирает репозиторий сайта; GitHub возвращает его на
`/auth/github/callback` с кодом авторизации. Номеру установки из адреса не верим (GitHub предупреждает, что его
подделывают): код меняется на ключ пользователя, установка и репозиторий берутся из `GET /user/installations` и
`GET /user/installations/{id}/repositories` (только то, что видят и приложение, и этот человек, и только репозитории,
куда у человека есть запись), затем ключ пользователя сразу отзывается и нигде не хранится.

Для публикации сервер выпускает ключ установки (`POST /app/installations/{id}/access_tokens`) на один репозиторий
(`repository_ids`) и с правами по шагу: чтение для проверок и предложения формата, запись (contents, pull_requests)
только публикатору. Ключ живет час у GitHub, у нас только в памяти процесса до 50 минут; в базу, журналы и ответы не
попадает.

Настройка (docs/GITHUB-APP.md, разделы 1 и 2): ECHO_GH_APP_ID и ECHO_GH_APP_SLUG (не секреты, по умолчанию
зарегистрированное приложение), ECHO_GH_APP_CLIENT_SECRET в /etc/echo/api.env через `echo-ctl sync-env` и
ECHO_GH_APP_PRIVATE_KEY_B64 (base64 файла .pem) в /etc/echo/github-app.env через `echo-ctl gh-app-key`.
Client ID не секрет: ECHO_GH_APP_CLIENT_ID или ответ `GET /app` (JWT).
Без секрета или ключа подключение через приложение выключено (`configured()` False, кабинет показывает только способ
с ключом клиента).
"""
import base64
import json
import os
import re
import threading
import time
from dataclasses import dataclass
from urllib.parse import quote, urlencode

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from echo_api import gh_guard
from echo_api.publishing import repo_link
from echo_api.publishing.github_repo import INSTALL_TOKEN_RE, valid_repo

API = "https://api.github.com"
WEB = "https://github.com"
API_VERSION = "2022-11-28"
USER_AGENT = "EchoAI-App/1.0 (+https://echo-ai.tech/)"
TIMEOUT = 20.0
DEFAULT_APP_ID = "6263583"  # приложение Echo-AI-clients владельца (17.12.2026), публичный номер
DEFAULT_SLUG = "echo-ai-clients"
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,33}$")
ID_RE = re.compile(r"^[0-9]{1,12}$")
CLIENT_ID_RE = re.compile(r"^(Iv[0-9A-Za-z.]{1,40}|[0-9a-f]{20})$")
CODE_RE = re.compile(r"^[A-Za-z0-9_-]{1,100}$")
TOKEN_CACHE_SECONDS = 50 * 60  # ключ установки живет 60 минут у GitHub; запас на один вызов адаптера (2 минуты)
MAX_INSTALLATIONS = 20  # установок нашего приложения, видимых одному человеку, разбираем не больше
MAX_CANDIDATES = 30  # вариантов «установка, репозиторий» в выборе кабинета (еще меньше, если не влезут в cookie)
MAX_REPO_PAGES = 10  # страниц по 100 репозиториев на установку, дальше не читаем («All repositories» на 1000+)
MAX_SCAN_PAGES = 20  # страниц по 100 установок приложения в суточной сверке
READ = {"contents": "read", "pull_requests": "read", "metadata": "read"}
WRITE = {"contents": "write", "pull_requests": "write", "metadata": "read"}

# причины, после которых доступ клиента не годится до его действия (статус needs_action, models.REPO_REASONS)
APP_REMOVED = "app_removed"  # установку удалили (404 при выпуске ключа)
APP_REPO_REMOVED = "app_repo_removed"  # репозиторий убрали из установки или клиент не принял права (422)
APP_SUSPENDED = "app_suspended"  # владелец аккаунта приостановил установку (403)
PERMANENT = frozenset({APP_REMOVED, APP_REPO_REMOVED, APP_SUSPENDED})


class AppError(Exception):
    """Сбой обращения к GitHub от имени приложения. code: короткий код без ответа GitHub; permanent: нужно действие
    клиента (needs_action), иначе временный сбой (network, unexpected, rate_limited, app_config: наша настройка)."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code
        self.permanent = code in PERMANENT


@dataclass(frozen=True)
class Candidate:
    """Репозиторий, который можно подключить: установка нашего приложения, видимая этому человеку, и репозиторий в ней,
    куда у него есть запись."""
    installation_id: int
    repository_id: int
    repo: str  # owner/name
    account: str  # логин аккаунта или организации установки
    whole_account: bool = False  # установка на все репозитории аккаунта («All repositories»), а не на выбранные
    # репозиторий продукта Echo AI (gh_guard): в выбор не попадает, причина нужна, чтобы назвать ее клиенту
    guard: str | None = None
    names_site: bool = False  # поле Website репозитория называет адрес сайта: в выборе первый и с пометкой (#1206)

    def to_json(self) -> dict:
        return {"installation_id": self.installation_id, "repository_id": self.repository_id, "repo": self.repo,
                "account": self.account, "names_site": self.names_site}


@dataclass(frozen=True)
class Installation:
    """Установка нашего приложения для суточной сверки: номер, номер аккаунта, «All repositories», приостановлена."""
    installation_id: int
    account_id: int
    whole_account: bool
    suspended: bool


def site_rank(repo: str, site_host: str) -> int:
    """0: имя репозитория похоже на адрес сайта (lida-ai.ru -> lida-ai, lida-ai.ru, lida-ai-site), иначе 1."""
    host = (site_host or "").lower().removeprefix("www.")
    name = repo.split("/", 1)[-1].lower()
    label = host.rsplit(".", 1)[0] if "." in host else host
    keys = {k for k in (host, label, label.replace(".", "-")) if len(k) >= 3}
    return 0 if any(k in name for k in keys) else 1


def _env(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


def app_id() -> str:
    value = _env("ECHO_GH_APP_ID", DEFAULT_APP_ID)
    return value if ID_RE.match(value) else ""


def slug() -> str:
    value = _env("ECHO_GH_APP_SLUG", DEFAULT_SLUG)
    return value if SLUG_RE.match(value) else ""


def _client_secret() -> str:
    value = _env("ECHO_GH_APP_CLIENT_SECRET")
    return value if re.fullmatch(r"[0-9A-Za-z_.-]{20,200}", value) else ""


_KEY_LOCK = threading.Lock()
_KEY_CACHE: dict[str, rsa.RSAPrivateKey] = {}


def _private_key() -> rsa.RSAPrivateKey | None:
    """Ключ из ECHO_GH_APP_PRIVATE_KEY_B64 (base64 файла .pem, PKCS#1 или PKCS#8). Непригодный ключ: None."""
    raw = _env("ECHO_GH_APP_PRIVATE_KEY_B64")
    if not raw:
        return None
    with _KEY_LOCK:
        if raw in _KEY_CACHE:
            return _KEY_CACHE[raw]
        try:
            pem = base64.b64decode(raw, validate=True)
            key = serialization.load_pem_private_key(pem, password=None)
        except (ValueError, TypeError):
            return None
        if not isinstance(key, rsa.RSAPrivateKey) or key.key_size < 2048:
            return None
        _KEY_CACHE.clear()
        _KEY_CACHE[raw] = key
        return key


def configured() -> bool:
    """Подключение через приложение возможно: номер, slug, секрет и годный закрытый ключ есть."""
    return bool(app_id() and slug() and _client_secret() and _private_key() is not None)


def install_url(state: str) -> str:
    return "%s/apps/%s/installations/new?%s" % (WEB, slug(), urlencode({"state": state}))


def page_url() -> str:
    """Публичная страница приложения: с нее клиент открывает настройки своей установки (Configure)."""
    return "%s/apps/%s" % (WEB, slug())


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def make_jwt(now: float | None = None) -> str:
    """JWT приложения (RS256, iss = App ID, срок 9 минут при пределе GitHub 10, iat на минуту раньше: сдвиг часов)."""
    key = _private_key()
    if key is None or not app_id():
        raise AppError("app_config")
    moment = int(time.time() if now is None else now)
    head = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode())
    claims = {"iat": moment - 60, "exp": moment + 540, "iss": app_id()}
    body = _b64url(json.dumps(claims, separators=(",", ":")).encode())
    signing = ("%s.%s" % (head, body)).encode()
    signature = key.sign(signing, padding.PKCS1v15(), hashes.SHA256())
    return "%s.%s" % (signing.decode(), _b64url(signature))


def _rate_limited(r: httpx.Response) -> bool:
    """403 предела частоты, а не отказа: основной предел (`x-ratelimit-remaining: 0`) или вторичный (заголовок
    `retry-after` либо слова «secondary rate limit» в ответе). Вторичный раньше считался приостановкой установки
    (`app_suspended`, постоянная причина) и требовал действия клиента (приемка PR 819, Н2; Issue #824, п. 3)."""
    if r.headers.get("x-ratelimit-remaining") == "0" or r.headers.get("retry-after"):
        return True
    try:
        text = r.text[:2000].lower()
    except (UnicodeDecodeError, httpx.ResponseNotRead):
        return False
    return "secondary rate limit" in text or "abuse detection" in text


class Gateway:
    """Обращения к GitHub от имени приложения. Тесты подменяют transport (поддельный GitHub). Хосты зашиты, редиректам
    не следуем, переменные окружения httpx не читает (trust_env=False). Ответы GitHub в коды не копируются."""

    def __init__(self, transport=None, clock=time.monotonic):
        self._transport = transport
        self._clock = clock
        self._lock = threading.Lock()
        self._tokens: dict[tuple[int, int, bool], tuple[str, float]] = {}
        self._client_id: str | None = None

    def _http(self, base: str) -> httpx.Client:
        return httpx.Client(base_url=base, timeout=TIMEOUT, follow_redirects=False, trust_env=False,
                            transport=self._transport,
                            headers={"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": API_VERSION,
                                     "User-Agent": USER_AGENT})

    def _call(self, base: str, method: str, path: str, **kw) -> httpx.Response:
        try:
            with self._http(base) as http:
                r = http.request(method, path, **kw)
        except httpx.HTTPError:
            raise AppError("network") from None
        if r.status_code == 429 or (r.status_code == 403 and _rate_limited(r)):
            raise AppError("rate_limited")
        if r.status_code >= 500:
            raise AppError("network")
        return r

    @staticmethod
    def _json(r: httpx.Response):
        try:
            return r.json() if r.content else None
        except ValueError:
            return None

    # --- от имени приложения ---

    def client_id(self) -> str:
        """Client ID: из настройки или из `GET /app` (JWT); запоминается в процессе."""
        configured_id = _env("ECHO_GH_APP_CLIENT_ID")
        if configured_id:
            if not CLIENT_ID_RE.match(configured_id):
                raise AppError("app_config")
            return configured_id
        with self._lock:
            if self._client_id:
                return self._client_id
        r = self._call(API, "GET", "/app", headers={"Authorization": "Bearer " + make_jwt()})
        data = self._json(r)
        value = data.get("client_id") if r.status_code == 200 and isinstance(data, dict) else None
        if r.status_code == 401:
            raise AppError("app_config")
        if not isinstance(value, str) or not CLIENT_ID_RE.match(value):
            raise AppError("unexpected")
        with self._lock:
            self._client_id = value
        return value

    def installation_token(self, installation_id: int, repository_id: int, write: bool, fresh: bool = False) -> str:
        """Ключ установки на один репозиторий: запись (contents, pull_requests) только при write. AppError при отказе:
        404 установки нет (app_removed), 422 репозитория нет в установке или права не приняты (app_repo_removed),
        403 установка приостановлена (app_suspended), 401 наш ключ не подходит (app_config). fresh: не брать из памяти
        (подключение и проверка: после отказа GitHub прежний ключ мог стать негодным раньше срока). Отказ при выпуске
        стирает ключи этой установки из памяти."""
        if not (isinstance(installation_id, int) and isinstance(repository_id, int)
                and 0 < installation_id < 10 ** 12 and 0 < repository_id < 10 ** 12):
            raise AppError("unexpected")
        key = (installation_id, repository_id, write)
        if fresh:
            self.forget(installation_id)
        with self._lock:
            cached = self._tokens.get(key)
            if cached is not None and cached[1] > self._clock():
                return cached[0]
        r = self._call(API, "POST", "/app/installations/%d/access_tokens" % installation_id,
                       headers={"Authorization": "Bearer " + make_jwt()},
                       json={"repository_ids": [repository_id], "permissions": WRITE if write else READ})
        if r.status_code in (401, 403, 404, 422):
            self.forget(installation_id)
        if r.status_code == 404:
            raise AppError(APP_REMOVED)
        if r.status_code == 422:
            raise AppError(APP_REPO_REMOVED)
        if r.status_code == 403:
            raise AppError(APP_SUSPENDED)
        if r.status_code == 401:
            raise AppError("app_config")
        data = self._json(r)
        token = data.get("token") if r.status_code == 201 and isinstance(data, dict) else None
        if not isinstance(token, str) or not INSTALL_TOKEN_RE.match(token):
            raise AppError("unexpected")
        with self._lock:
            self._tokens[key] = (token, self._clock() + TOKEN_CACHE_SECONDS)
        return token

    def forget(self, installation_id: int) -> None:
        """Забыть ключи установки: отключение, смена репозитория, отказ GitHub этим ключом (401, 403, 404)."""
        with self._lock:
            for k in [k for k in self._tokens if k[0] == installation_id]:
                del self._tokens[k]

    # --- суточная сверка установок (решение 895 (1), Issue #824) ---

    def installations(self) -> list[Installation]:
        """Все установки нашего приложения (`GET /app/installations`, JWT), до MAX_SCAN_PAGES страниц по 100."""
        found: list[Installation] = []
        for page in range(1, MAX_SCAN_PAGES + 1):
            r = self._call(API, "GET", "/app/installations", params={"per_page": 100, "page": page},
                           headers={"Authorization": "Bearer " + make_jwt()})
            if r.status_code == 401:
                raise AppError("app_config")
            data = self._json(r)
            if r.status_code != 200 or not isinstance(data, list):
                raise AppError("unexpected")
            for inst in data:
                if not isinstance(inst, dict):
                    continue
                iid = inst.get("id")
                account = inst.get("account") if isinstance(inst.get("account"), dict) else {}
                aid = account.get("id")
                if isinstance(iid, int) and iid > 0:
                    found.append(Installation(iid, aid if isinstance(aid, int) and not isinstance(aid, bool) else 0,
                                              inst.get("repository_selection") == "all",
                                              inst.get("suspended_at") is not None))
            if len(data) < 100:
                return found
        raise AppError("too_many")

    def installation_repos(self, installation_id: int) -> list[tuple[int, int]]:
        """Состав установки: (номер репозитория, номер владельца) по `GET /installation/repositories` ключом установки
        только с правом metadata (без контента), до MAX_REPO_PAGES страниц. Ключ в память не кладется. AppError как у
        installation_token; too_many: репозиториев больше, чем читаем (сверка считает это находкой)."""
        if not (isinstance(installation_id, int) and 0 < installation_id < 10 ** 12):
            raise AppError("unexpected")
        r = self._call(API, "POST", "/app/installations/%d/access_tokens" % installation_id,
                       headers={"Authorization": "Bearer " + make_jwt()}, json={"permissions": {"metadata": "read"}})
        if r.status_code == 404:
            raise AppError(APP_REMOVED)
        if r.status_code == 403:
            raise AppError(APP_SUSPENDED)
        if r.status_code == 401:
            raise AppError("app_config")
        data = self._json(r)
        token = data.get("token") if r.status_code == 201 and isinstance(data, dict) else None
        if not isinstance(token, str) or not INSTALL_TOKEN_RE.match(token):
            raise AppError("unexpected")
        found: list[tuple[int, int]] = []
        for page in range(1, MAX_REPO_PAGES + 1):
            r = self._call(API, "GET", "/installation/repositories", params={"per_page": 100, "page": page},
                           headers={"Authorization": "Bearer " + token})
            data = self._json(r)
            repos = data.get("repositories") if r.status_code == 200 and isinstance(data, dict) else None
            if not isinstance(repos, list):
                raise AppError("unexpected")
            for repo in repos:
                if not isinstance(repo, dict):
                    continue
                owner = repo.get("owner") if isinstance(repo.get("owner"), dict) else {}
                rid, oid = repo.get("id"), owner.get("id")
                found.append((rid if isinstance(rid, int) and not isinstance(rid, bool) else 0,
                              oid if isinstance(oid, int) and not isinstance(oid, bool) else 0))
            if len(repos) < 100:
                return found
        raise AppError("too_many")

    # --- от имени человека, один раз при подключении ---

    def exchange_code(self, code: str) -> str:
        """Код авторизации -> ключ пользователя. AppError oauth_failed при отказе GitHub."""
        if not CODE_RE.match(code or ""):
            raise AppError("oauth_failed")
        secret = _client_secret()
        if not secret:
            raise AppError("app_config")
        r = self._call(WEB, "POST", "/login/oauth/access_token", headers={"Accept": "application/json"},
                       data={"client_id": self.client_id(), "client_secret": secret, "code": code})
        data = self._json(r)
        token = data.get("access_token") if r.status_code == 200 and isinstance(data, dict) else None
        if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{20,4000}", token):
            raise AppError("oauth_failed")
        return token

    def _user_get(self, user_token: str, path: str, params: dict) -> object:
        r = self._call(API, "GET", path, params=params, headers={"Authorization": "Bearer " + user_token})
        if r.status_code == 401:
            raise AppError("oauth_failed")
        if r.status_code != 200:
            raise AppError("unexpected")
        return self._json(r)

    def candidates(self, user_token: str, hint: int | None = None, site_host: str = "") -> list[Candidate]:
        """Репозитории, которые этот человек может подключить: установки нашего приложения, которые он видит, и в них
        репозитории с его правом записи (push или admin), не архивные; до MAX_REPO_PAGES страниц на установку.
        hint: номер установки из адреса возврата; если она видна и в ней есть такие репозитории, берется только она
        (выбор из того, что клиент только что поставил), иначе все установки. Порядок: сначала репозиторий,
        чье поле Website называет адрес сайта (names_site), затем похожие на него (site_rank), затем как отдал GitHub.
        Все найденные, обрезает вызывающий."""
        data = self._user_get(user_token, "/user/installations", {"per_page": 100})
        items = data.get("installations") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise AppError("unexpected")
        own = []
        for inst in items:
            if not isinstance(inst, dict) or str(inst.get("app_id")) != app_id():
                continue
            iid = inst.get("id")
            account = inst.get("account") if isinstance(inst.get("account"), dict) else {}
            login = account.get("login") if isinstance(account.get("login"), str) else ""
            if isinstance(iid, int) and iid > 0:
                own.append((iid, login, inst.get("repository_selection") == "all"))
        own = own[:MAX_INSTALLATIONS]
        found: list[Candidate] = []
        if hint is not None and any(iid == hint for iid, _, _ in own):
            found = self._writable(user_token, [x for x in own if x[0] == hint], site_host)
        if not found:
            found = self._writable(user_token, own, site_host)
        # sorted устойчив: внутри группы порядок GitHub
        return sorted(found, key=lambda c: (not c.names_site, site_rank(c.repo, site_host)))

    def _writable(self, user_token: str, installations: list, site_host: str = "") -> list[Candidate]:
        found: list[Candidate] = []
        for iid, login, whole in installations:
            for page in range(1, MAX_REPO_PAGES + 1):
                data = self._user_get(user_token, "/user/installations/%d/repositories" % iid,
                                      {"per_page": 100, "page": page})
                repos = data.get("repositories") if isinstance(data, dict) else None
                if not isinstance(repos, list):
                    raise AppError("unexpected")
                for repo in repos:
                    if not isinstance(repo, dict):
                        continue
                    perms = repo.get("permissions") if isinstance(repo.get("permissions"), dict) else {}
                    rid, name = repo.get("id"), repo.get("full_name")
                    if not (perms.get("push") is True or perms.get("admin") is True) or repo.get("archived"):
                        continue
                    if isinstance(rid, int) and rid > 0 and isinstance(name, str) and valid_repo(name):
                        owner = repo.get("owner") if isinstance(repo.get("owner"), dict) else {}
                        found.append(Candidate(iid, rid, name, login, whole,
                                               guard=gh_guard.verdict(rid, owner.get("id")),
                                               names_site=repo_link.same_site(repo.get("homepage"), site_host)))
                if len(repos) < 100:
                    break
        return found

    def revoke_user_token(self, user_token: str) -> bool:
        """Отозвать ключ пользователя сразу после проверки (`DELETE /applications/{client_id}/token`). Сбой не ошибка:
        ключ у нас не сохраняется и истекает через 8 часов."""
        try:
            cid, secret = self.client_id(), _client_secret()
            if not secret:
                return False
            r = self._call(API, "DELETE", "/applications/%s/token" % quote(cid, safe=""),
                           auth=(cid, secret), json={"access_token": user_token})
        except AppError:
            return False
        return r.status_code == 204


_GATEWAY: Gateway | None = None
_GATEWAY_LOCK = threading.Lock()


def get_gateway() -> Gateway:
    """Один на процесс: кэш ключей установки общий для кабинета и публикатора этого процесса."""
    global _GATEWAY
    with _GATEWAY_LOCK:
        if _GATEWAY is None:
            _GATEWAY = Gateway()
        return _GATEWAY
