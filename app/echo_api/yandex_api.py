"""Чтение Метрики и Вебмастера клиента: списки счетчиков и сайтов для подключения (права на чтение),
добавление сайта в Вебмастер и подтверждение прав (Issue #113).

Форматы ответов взяты из документации Яндекса (api-metrika.yandex.net/management/v1/counters,
api.webmaster.yandex.net/v4/user, /v4/user/{id}/hosts, POST /v4/user/{id}/hosts,
GET и POST /v4/user/{id}/hosts/{host-id}/verification) и НЕ проверены на живом аккаунте: из облачной среды Яндекс
недоступен. Какое право нужно для добавления и подтверждения (`webmaster:verify` или хватает `webmaster:hostinfo`),
документация не говорит. Наружу отдаются только нужные поля, без логинов владельцев и прочих данных.
"""
import http.client
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime

METRIKA_COUNTERS = "https://api-metrika.yandex.net/management/v1/counters?per_page=100"
METRIKA_PING = "https://api-metrika.yandex.net/management/v1/counters?per_page=1"
WEBMASTER_USER = "https://api.webmaster.yandex.net/v4/user"
WEBMASTER_HOSTS = "https://api.webmaster.yandex.net/v4/user/%s/hosts"
WEBMASTER_VERIFICATION = "https://api.webmaster.yandex.net/v4/user/%s/hosts/%s/verification"
MAX_ITEMS = 100

VERIFY_METHODS = ("META_TAG", "HTML_FILE", "DNS")  # явные способы (ApiExplicitVerificationType)
VERIFY_STATES = ("NONE", "IN_PROGRESS", "VERIFIED", "VERIFICATION_FAILED", "INTERNAL_ERROR")
VERIFY_TYPES = ("AUTO", "DELEGATED", "DNS", "HTML_FILE", "META_TAG", "TXT_FILE", "PDD")
# идентификатор сайта по примеру документации ("http:example.com:80"); строгая форма: он попадает в путь запроса
HOST_ID_RE = re.compile(r"https?:[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?:[0-9]{1,5}")
# формат кода подтверждения документация не называет: допускаем безопасные для HTML, имени файла и TXT-записи символы
UIN_RE = re.compile(r"[A-Za-z0-9_-]{6,128}")
_ERROR_CODE_RE = re.compile(r"[A-Z_]{1,60}")
_REASON_RE = re.compile(r"[A-Z_ ]{1,60}")


class ApiError(RuntimeError):
    """code: token_rejected (401, 403: токен отозван или нет прав), unavailable (остальное). Без тел ответов.
    retry_after: секунд до повтора, только у rate_limited."""

    def __init__(self, code, retry_after=None):
        super().__init__(code)
        self.code = code
        self.retry_after = retry_after


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Токен в заголовке не должен уйти на другой адрес: перенаправления не выполняем."""

    def redirect_request(self, *args, **kwargs):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)
MAX_BODY = 1024 * 1024  # байт ответа Яндекса, который мы готовы читать


def _http_get(url, headers):
    req = urllib.request.Request(url, headers=headers)
    try:
        with _OPENER.open(req, timeout=20) as r:
            return json.loads(r.read(MAX_BODY))
    except urllib.error.HTTPError as e:
        code = e.code
        e.close()
        raise ApiError("token_rejected" if code in (401, 403) else "unavailable") from None
    except (OSError, ValueError, http.client.HTTPException):
        raise ApiError("unavailable") from None


def _retry_after(raw):
    """Секунд до конца блокировки по полю exceeded_until ответа 429 (формат не проверен: ISO-время); иначе None."""
    try:
        until = json.loads(raw).get("exceeded_until")
        moment = datetime.fromisoformat(until.replace("Z", "+00:00"))
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
        return max(1, min(86400, int((moment - datetime.now(UTC)).total_seconds())))
    except (ValueError, TypeError, AttributeError):
        return None


def _http_call(method, url, headers, body=None):
    """Вызов с записью: (HTTP-статус, разобранный JSON или {}). Ответы 2xx-4xx отдаются вызывающему (у Яндекса в 403,
    409 и 422 есть содержательные коды), сеть и 5xx дают ApiError('unavailable'). Тело запроса: JSON-объект или None."""
    data = None
    hdrs = dict(headers)
    if body is not None:
        data = json.dumps(body).encode()
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with _OPENER.open(req, timeout=20) as r:
            status, raw = r.status, r.read(MAX_BODY)
    except urllib.error.HTTPError as e:
        status = e.code
        try:
            raw = e.read(MAX_BODY)
        except (OSError, http.client.HTTPException):
            raw = b""
        e.close()
    except (OSError, ValueError, http.client.HTTPException):
        raise ApiError("unavailable") from None
    if status == 429:
        raise ApiError("rate_limited", _retry_after(raw))
    if status >= 500:
        raise ApiError("unavailable")
    try:
        parsed = json.loads(raw) if raw else {}
    except ValueError:
        parsed = {}
    return status, parsed if isinstance(parsed, dict) else {}


def _error_code(data):
    """Короткий код ошибки Вебмастера (HOST_ALREADY_ADDED и т. п.), только из белого списка символов."""
    raw = data.get("error_code") if isinstance(data, dict) else None
    return raw if isinstance(raw, str) and _ERROR_CODE_RE.fullmatch(raw) else None


def _write_error(status, code):
    """Общие ошибки записи по справке Вебмастера (errors): 403 ACCESS_FORBIDDEN (нет права) и INVALID_OAUTH_TOKEN
    (токен неверный), 400 INVALID_URL и ENTITY_VALIDATION_ERROR (адрес не принят). Прочее решает вызывающий."""
    if status == 403 and code == "INVALID_OAUTH_TOKEN":
        return "token_rejected"
    if status == 403 and code not in ("INVALID_USER_ID", "HOSTS_LIMIT_EXCEEDED"):
        return "forbidden"  # ACCESS_FORBIDDEN и любой другой 403 без известного кода
    if status == 400 and code in ("INVALID_URL", "ENTITY_VALIDATION_ERROR"):
        return "bad_url"
    return None


def host_of(url):
    """Имя сайта без схемы, пути и www: для сравнения счетчика и сайта."""
    value = (url or "").strip().lower()
    if "//" not in value:
        value = "//" + value
    host = urllib.parse.urlsplit(value).hostname or ""
    host = host[4:] if host.startswith("www.") else host
    try:
        return host.encode("idna").decode()  # окна.рф и xn--... сравниваются как один сайт
    except UnicodeError:
        return host


class YandexApi:
    def __init__(self, get=_http_get, request=_http_call):
        self.get = get
        self.request = request
        self._uids = {}  # номер пользователя Вебмастера по токену; объект живет один запрос кабинета

    def _auth(self, token):
        return {"Authorization": "OAuth " + token}

    def metrika_counters(self, token):
        data = self.get(METRIKA_COUNTERS, self._auth(token))
        out = []
        try:
            for c in data["counters"][:MAX_ITEMS]:
                site = (c.get("site2") or {}).get("site") or c.get("site") or ""
                out.append({"id": int(c["id"]), "name": str(c.get("name") or "")[:200], "site": str(site)[:255]})
        except (KeyError, TypeError, ValueError, AttributeError):
            raise ApiError("unavailable") from None
        return out

    def webmaster_hosts(self, token):
        auth = self._auth(token)
        try:
            user_id = int(self.get(WEBMASTER_USER, auth)["user_id"])
            data = self.get(WEBMASTER_HOSTS % user_id, auth)
            out = []
            for h in data["hosts"][:MAX_ITEMS]:
                out.append(
                    {
                        "host_id": str(h["host_id"])[:300],
                        "url": str(h.get("unicode_host_url") or h["ascii_host_url"])[:255],
                        "verified": bool(h.get("verified")),
                    }
                )
        except (KeyError, TypeError, ValueError, AttributeError):
            raise ApiError("unavailable") from None
        return out

    # ---- Вебмастер: добавить сайт и подтвердить права (Issue #113); форматы по документации, живьем не проверены ----

    def _user_id(self, token):
        if token not in self._uids:
            try:
                self._uids[token] = int(self.get(WEBMASTER_USER, self._auth(token))["user_id"])
            except (KeyError, TypeError, ValueError, AttributeError):
                raise ApiError("bad_response") from None
        return self._uids[token]

    def _write_call(self, method, url, token, body=None):
        """(статус, данные); 401 = токен отвергнут. Остальные статусы разбирает вызывающий."""
        status, data = self.request(method, url, self._auth(token), body)
        if status == 401:
            raise ApiError("token_rejected")
        return status, data

    def webmaster_add_host(self, token, site_url):
        """POST /v4/user/{id}/hosts, тело {"host_url": ...}. Уже добавленный сайт (409 HOST_ALREADY_ADDED) не ошибка.

        Возвращает {"host_id", "already_added"}. Адрес только вида https://имя (его нормализует кабинет, раздел сайта).
        """
        parts = urllib.parse.urlsplit(site_url)
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.path not in ("", "/") or parts.query:
            raise ApiError("bad_url")
        url = "%s://%s" % (parts.scheme, parts.hostname)
        status, data = self._write_call("POST", WEBMASTER_HOSTS % self._user_id(token), token, {"host_url": url})
        code = _error_code(data)
        if status in (200, 201) or (status == 409 and code == "HOST_ALREADY_ADDED"):
            host_id = data.get("host_id")
            if not isinstance(host_id, str) or not HOST_ID_RE.fullmatch(host_id):
                raise ApiError("bad_response")
            return {"host_id": host_id, "already_added": status == 409}
        if status == 403 and code == "HOSTS_LIMIT_EXCEEDED":
            raise ApiError("hosts_limit")
        raise ApiError(_write_error(status, code) or "unavailable")

    def webmaster_verification(self, token, host_id):
        """GET .../verification: состояние и код подтверждения (verification_uin). Код создается этим вызовом."""
        status, data = self._write_call("GET", self._verification_url(token, host_id), token)
        return self._verification_result(status, data)

    def webmaster_start_verification(self, token, host_id, method):
        """POST .../verification?verification_type=...: Яндекс проверяет сайт; код размещают до вызова."""
        if method not in VERIFY_METHODS:
            raise ApiError("bad_method")
        url = self._verification_url(token, host_id) + "?" + urllib.parse.urlencode({"verification_type": method})
        status, data = self._write_call("POST", url, token)
        return self._verification_result(status, data)

    def _verification_url(self, token, host_id):
        if not isinstance(host_id, str) or not HOST_ID_RE.fullmatch(host_id):
            raise ApiError("bad_host_id")
        return WEBMASTER_VERIFICATION % (self._user_id(token), urllib.parse.quote(host_id, safe=":"))

    @staticmethod
    def _verification_result(status, data):
        code = _error_code(data)
        if 200 <= status < 300:  # проверка уже запущена у Яндекса, даже если ответ не 200
            return _normalize_verification(data)
        if status == 404 and code == "HOST_NOT_FOUND":
            raise ApiError("host_not_found")
        if status == 409 and code == "VERIFICATION_ALREADY_IN_PROGRESS":
            raise ApiError("already_in_progress")
        if status == 422 and code == "NO_VERIFICATION_RECORD":
            raise ApiError("no_verification_record")
        raise ApiError(_write_error(status, code) or "unavailable")

    def check(self, token):
        """Жив ли токен для обоих сервисов: самые дешевые запросы чтения (один счетчик Метрики, id в Вебмастере).

        Возвращает "ok", "token_rejected" (хотя бы один сервис ответил 401 или 403) или "unavailable".
        Ответы не разбираются и наружу не отдаются.
        """
        results = []
        for url in (METRIKA_PING, WEBMASTER_USER):
            try:
                self.get(url, self._auth(token))
                results.append("ok")
            except ApiError as e:
                results.append(e.code)
        for worst in ("token_rejected", "unavailable"):
            if worst in results:
                return worst
        return "ok"


def _normalize_verification(data):
    """Только нужные поля и только разрешенные значения; неизвестное состояние не выдумываем (bad_response)."""
    state = data.get("verification_state")
    if state not in VERIFY_STATES:
        raise ApiError("bad_response")
    uin = data.get("verification_uin")
    if uin is not None and not (isinstance(uin, str) and UIN_RE.fullmatch(uin)):
        raise ApiError("bad_response")
    vtype = data.get("verification_type")
    info = data.get("fail_info")
    reason = info.get("reason") if isinstance(info, dict) else None
    checked = data.get("latest_verification_time")
    return {
        "state": state,
        "uin": uin,
        "method": vtype if vtype in VERIFY_TYPES else None,
        "fail_reason": reason.replace(" ", "_") if isinstance(reason, str) and _REASON_RE.fullmatch(reason) else None,
        "checked_at": checked[:40] if isinstance(checked, str) else None,
    }


def get_api() -> YandexApi:
    return YandexApi()
