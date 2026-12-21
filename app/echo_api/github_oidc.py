"""Проверка токена GitHub OIDC, которым исполнитель статей подтверждает, кто он (Issue #1111, #625).

Работа `author.yml` закрытого репозитория ech-content получает у GitHub короткий токен (JWT, RS256) с адресатом
`echo-author-admission` и присылает его серверу. Общих секретов у ech-content и сервера нет: подпись проверяется
открытыми ключами GitHub, а принимается только эта работа этого репозитория на main, запущенная по расписанию или
вручную. Числовые id репозитория и владельца сверяются вместе с именем: имя после удаления мог бы занять другой.

Ключи (JWKS) берутся с одного зашитого адреса: без редиректов и переменных окружения, со сроком и пределом размера.
Они хранятся в памяти KEYS_TTL; к GitHub не больше одного обращения в REFRESH_EVERY, чем бы его ни вызвали: поток
выдуманных токенов не превращается в поток исходящих запросов. Обращение идет вне блокировки: пока оно идет, остальные
запросы без годного ключа получают отказ, а не держат потоки службы. Ключей нет или они устарели: отказ, не допуск.

Токен, его поля и ответ GitHub в журнал и в исключения не попадают: наружу только код причины.
"""
import base64
import json
import re
import threading
import time

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

ISSUER = "https://token.actions.githubusercontent.com"
JWKS_URL = ISSUER + "/.well-known/jwks"
AUDIENCE = "echo-author-admission"
REPOSITORY = "bogdan0dzuba/ech-content"
REF = "refs/heads/main"
# точные значения полей: любое другое значение, другой тип или пропуск поля это отказ
CLAIMS = {
    "iss": ISSUER,
    "aud": AUDIENCE,
    "repository": REPOSITORY,
    "repository_id": "1498024802",
    "repository_owner_id": "90786425",
    "ref": REF,
    "workflow_ref": "%s/.github/workflows/author.yml@%s" % (REPOSITORY, REF),
}
EVENTS = frozenset({"schedule", "workflow_dispatch"})

MAX_TOKEN = 8192  # токен GitHub около 2 КиБ; длиннее не разбирается
LEEWAY = 60  # секунд расхождения часов
TIMEOUT = 5.0  # на шаг обмена
DEADLINE = 10.0  # на весь ответ: медленная отдача по байту срок шага не нарушает
MAX_JWKS = 256 * 1024
MAX_KEYS = 50
KEYS_TTL = 3600
REFRESH_EVERY = 60
TOKEN_RE = re.compile(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")
KID_RE = re.compile(r"[A-Za-z0-9_.-]{1,128}")


class TokenError(Exception):
    """Токен не принят. code: короткий код причины для журнала, без содержимого токена."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class KeysUnavailable(TokenError):
    """Проверить нечем: ключи GitHub не получены. Тот же отказ, но временный."""

    def __init__(self):
        super().__init__("jwks_unavailable")


def _b64url(value: str) -> bytes:
    return base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)


def _object(part: str) -> dict:
    try:
        data = json.loads(_b64url(part))
    except (ValueError, RecursionError):
        raise TokenError("malformed") from None
    if not isinstance(data, dict):
        raise TokenError("malformed")
    return data


def _time(claims: dict, name: str) -> int:
    value = claims.get(name)
    if not isinstance(value, int) or isinstance(value, bool):
        raise TokenError("bad_" + name)
    return value


def parse_jwks(raw: bytes) -> dict[str, rsa.RSAPublicKey]:
    """{kid: ключ}. Берутся только ключи RSA от 2048 бит для подписи RS256, прочие пропускаются. Пусто: ValueError."""
    try:
        data = json.loads(raw)
    except RecursionError:
        raise ValueError("jwks") from None
    items = data.get("keys") if isinstance(data, dict) else None
    out = {}
    for item in (items if isinstance(items, list) else [])[:MAX_KEYS]:
        if (not isinstance(item, dict) or item.get("kty") != "RSA" or item.get("use", "sig") != "sig"
                or item.get("alg", "RS256") != "RS256"):
            continue
        kid, n, e = item.get("kid"), item.get("n"), item.get("e")
        if not all(isinstance(v, str) for v in (kid, n, e)) or not KID_RE.fullmatch(kid):
            continue
        try:
            key = rsa.RSAPublicNumbers(int.from_bytes(_b64url(e)), int.from_bytes(_b64url(n))).public_key()
        except ValueError:
            continue
        if 2048 <= key.key_size <= 8192:
            out[kid] = key
    if not out:
        raise ValueError("jwks")
    return out


class Verifier:
    """Проверка токена с ключами GitHub в памяти процесса. Тесты подменяют transport и часы."""

    def __init__(self, transport=None, clock=time.monotonic, wall=time.time):
        self._transport, self._clock, self._wall = transport, clock, wall
        self._lock = threading.Lock()
        self._keys: dict[str, rsa.RSAPublicKey] = {}
        self._loaded: float | None = None
        self._tried: float | None = None

    def _fetch(self) -> dict[str, rsa.RSAPublicKey] | None:
        """Ключи GitHub или None (сеть, код не 200, большой, медленный или негодный ответ)."""
        until = time.monotonic() + DEADLINE
        body = b""
        try:
            with (httpx.Client(timeout=TIMEOUT, follow_redirects=False, trust_env=False,
                               transport=self._transport) as http,
                  http.stream("GET", JWKS_URL, headers={"Accept": "application/json"}) as r):
                if r.status_code != 200:
                    return None
                for chunk in r.iter_bytes():
                    body += chunk
                    if len(body) > MAX_JWKS or time.monotonic() > until:
                        return None
            return parse_jwks(body)
        except (httpx.HTTPError, ValueError):
            return None

    def _known(self, kid: str, now: float) -> rsa.RSAPublicKey | None:
        """Ключ из памяти. Вызывать под блокировкой. KeysUnavailable: годного набора в памяти нет."""
        if self._loaded is None or now - self._loaded >= KEYS_TTL:
            raise KeysUnavailable
        return self._keys.get(kid)

    def _key(self, kid: str) -> rsa.RSAPublicKey:
        now = self._clock()
        with self._lock:
            try:
                key = self._known(kid, now)
            except KeysUnavailable:
                key = None
            if key is None and (self._tried is None or now - self._tried >= REFRESH_EVERY):
                self._tried = now  # отметка до обращения: неудача тоже ждет минуту
                refresh = True
            else:
                refresh = False
        if key is not None:
            return key
        fresh = self._fetch() if refresh else None
        with self._lock:
            if fresh is not None:
                self._keys, self._loaded = fresh, now
            key = self._known(kid, now)
        if key is None:
            raise TokenError("unknown_kid")
        return key

    def verify(self, token: str) -> dict:
        """Поля токена, если он подписан GitHub и выдан работе автора; иначе TokenError."""
        if not isinstance(token, str) or len(token) > MAX_TOKEN or not TOKEN_RE.fullmatch(token):
            raise TokenError("malformed")
        head_part, body_part, sign_part = token.split(".")
        head = _object(head_part)
        if head.get("alg") != "RS256" or "crit" in head:  # алгоритм задаем мы, а не токен: none и HS256 не проходят
            raise TokenError("bad_alg")
        kid = head.get("kid")
        if not isinstance(kid, str) or not KID_RE.fullmatch(kid):
            raise TokenError("unknown_kid")
        try:
            signature = _b64url(sign_part)
        except ValueError:
            raise TokenError("malformed") from None
        try:
            self._key(kid).verify(signature, ("%s.%s" % (head_part, body_part)).encode("ascii"), padding.PKCS1v15(),
                                  hashes.SHA256())
        except InvalidSignature:
            raise TokenError("bad_signature") from None
        claims = _object(body_part)
        now = self._wall()
        if _time(claims, "exp") <= now - LEEWAY:
            raise TokenError("expired")
        if _time(claims, "nbf") > now + LEEWAY or _time(claims, "iat") > now + LEEWAY:
            raise TokenError("not_yet_valid")
        for name, expected in CLAIMS.items():
            if claims.get(name) != expected:
                raise TokenError("bad_" + name)
        event = claims.get("event_name")
        if not isinstance(event, str) or event not in EVENTS:
            raise TokenError("bad_event_name")
        return claims


verifier = Verifier()
