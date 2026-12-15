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
import math
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, date, datetime
from email.utils import parsedate_to_datetime

METRIKA_COUNTERS = "https://api-metrika.yandex.net/management/v1/counters?per_page=100"
METRIKA_PING = "https://api-metrika.yandex.net/management/v1/counters?per_page=1"
METRIKA_COUNTER = "https://api-metrika.yandex.net/management/v1/counter/%d"
METRIKA_GOALS = "https://api-metrika.yandex.net/management/v1/counter/%d/goals"
METRIKA_STAT = "https://api-metrika.yandex.net/stat/v1/data"
METRIKA_MAX_VALUE = 10**15  # больше этого число отчета не принимается (предел site_health 10**12 с запасом)
METRIKA_MAX_METRICS = 20  # показателей в одном запросе отчета (по памяти о документации, не проверено)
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
# показатели отчета Метрики, которые мы просим: визиты и достижения одной цели (номер цели из ее списка)
METRIKA_METRIC_RE = re.compile(r"ym:s:(?:visits|goal[0-9]{1,18}reaches)")
_ERROR_CODE_RE = re.compile(r"[A-Z_]{1,60}")
_REASON_RE = re.compile(r"[A-Z_ ]{1,60}")


class ApiError(RuntimeError):
    """code: token_rejected (401, 403: токен отозван или нет прав), unavailable (остальное). Без тел ответов.
    retry_after: секунд до повтора, только у rate_limited."""

    def __init__(self, code, retry_after=None):
        super().__init__(code)
        self.code = code
        self.retry_after = retry_after


def _positive_id(value):
    """Номер счетчика или цели: положительное целое меньше 10**18 (строка только из цифр ASCII тоже годится)."""
    if isinstance(value, bool):
        raise ValueError(value)
    if isinstance(value, str):
        if not (value.isascii() and value.isdigit() and len(value) <= 18):
            raise ValueError(value)
        value = int(value)
    if not isinstance(value, int) or not 0 < value < 10**18:
        raise ValueError(value)
    return value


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


def _retry_after(raw, header=None):
    """Секунд до конца блокировки: заголовок Retry-After ответа 429 (целые секунды или дата HTTP), иначе поле
    exceeded_until тела (формат не проверен: ISO-время); иначе None. Результат от 1 секунды до суток."""
    if isinstance(header, str) and header.strip():
        value = header.strip()
        try:
            seconds = int(value) if value.isascii() and value.isdigit() else int(
                (parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds())
            return max(1, min(86400, seconds))
        except (ValueError, TypeError, OverflowError):
            pass  # заголовок не разобран: пробуем тело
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
    retry_header = None
    try:
        with _OPENER.open(req, timeout=20) as r:
            status, raw = r.status, r.read(MAX_BODY)
    except urllib.error.HTTPError as e:
        status = e.code
        retry_header = e.headers.get("Retry-After") if e.headers is not None else None
        try:
            raw = e.read(MAX_BODY)
        except (OSError, http.client.HTTPException):
            raw = b""
        e.close()
    except (OSError, ValueError, http.client.HTTPException):
        raise ApiError("unavailable") from None
    if status == 429:
        raise ApiError("rate_limited", _retry_after(raw, retry_header))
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

    # ---- Метрика: счетчик и цели (Issue #35): только чтение, право metrika:read; метрика:write не запрашивается ----
    # Форматы по документации Яндекса (management/v1/counter/{id}, .../goals, stat/v1/data) по памяти исполнителя и
    # реестру интеграций; НЕ проверены на живом счетчике: из облачной среды Яндекс недоступен. Токен в адрес и в
    # журнал не попадает, наружу отдаются только нужные поля.

    def _metrika_read(self, token, url):
        """Тело ответа 2xx или ApiError: token_rejected (401 и 403, как у остальных вызовов чтения: отозванный токен
        и нет прав на счетчик по статусу не различить, тело ответа не разбираем), not_found (404), rate_limited (429,
        retry_after из Retry-After или тела), unavailable (сеть, 5xx), bad_response (прочее)."""
        status, data = self.request("GET", url, self._auth(token))
        if 200 <= status < 300:
            return data
        raise ApiError({401: "token_rejected", 403: "token_rejected", 404: "not_found"}.get(status, "bad_response"))

    def metrika_counter(self, token, counter_id):
        """GET /management/v1/counter/{id}: {"id", "name", "site"} счетчика клиента. Чужой или удаленный: not_found
        или token_rejected. Номер в ответе должен совпасть с запрошенным."""
        try:
            cid = _positive_id(counter_id)
        except ValueError:
            raise ApiError("bad_counter") from None
        data = self._metrika_read(token, METRIKA_COUNTER % cid)
        try:
            c = data["counter"]
            if _positive_id(c["id"]) != cid:
                raise ValueError("id")
            site = (c.get("site2") or {}).get("site") or c.get("site") or ""
            return {"id": cid, "name": str(c.get("name") or "")[:200], "site": str(site)[:255]}
        except (KeyError, TypeError, ValueError, AttributeError):
            raise ApiError("bad_response") from None

    def metrika_goals(self, token, counter_id):
        """GET /management/v1/counter/{id}/goals: список {"id", "name", "type"}. Пустой список (целей нет) это
        {"goals": []}; ответ без ключа goals считается непонятным (bad_response), а не «целей нет»."""
        try:
            cid = _positive_id(counter_id)
        except ValueError:
            raise ApiError("bad_counter") from None
        data = self._metrika_read(token, METRIKA_GOALS % cid)
        try:
            goals = data["goals"]
            if not isinstance(goals, list):
                raise TypeError("goals")
            return [{"id": _positive_id(g["id"]), "name": str(g.get("name") or "")[:200],
                     "type": str(g.get("type") or "")[:40]} for g in goals]
        except (KeyError, TypeError, ValueError, AttributeError):
            raise ApiError("bad_response") from None

    def metrika_totals(self, token, counter_id, metrics, date_from, date_to):
        """GET /stat/v1/data без группировок: итоги за даты date_from..date_to включительно (date, день по часовому
        поясу счетчика). metrics: ym:s:visits и ym:s:goal<номер>reaches, до METRIKA_MAX_METRICS. Возвращает
        {"values": [число или None по каждому показателю], "sampled": bool}. None = Метрика числа не дала (нет
        данных), ноль из этого не делается. accuracy=full просит данные без выборки."""
        try:
            cid = _positive_id(counter_id)
        except ValueError:
            raise ApiError("bad_counter") from None
        if (not isinstance(metrics, list | tuple) or not 1 <= len(metrics) <= METRIKA_MAX_METRICS
                or any(not isinstance(m, str) or not METRIKA_METRIC_RE.fullmatch(m) for m in metrics)):
            raise ApiError("bad_metric")
        for day in (date_from, date_to):
            if not isinstance(day, date) or isinstance(day, datetime):
                raise ApiError("bad_period")
        if date_from > date_to:
            raise ApiError("bad_period")
        query = urllib.parse.urlencode({"ids": cid, "metrics": ",".join(metrics), "date1": date_from.isoformat(),
                                        "date2": date_to.isoformat(), "accuracy": "full"})
        data = self._metrika_read(token, METRIKA_STAT + "?" + query)
        totals, rows = data.get("totals"), data.get("data")
        if isinstance(totals, list) and len(totals) == len(metrics):
            values = totals
        elif isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict) and isinstance(
                rows[0].get("metrics"), list) and len(rows[0]["metrics"]) == len(metrics):
            values = rows[0]["metrics"]
        elif rows == [] and "totals" not in data:
            values = [None] * len(metrics)  # ни одной строки: Метрика числа не дала
        else:
            raise ApiError("bad_response")
        clean = []
        for v in values:
            # числа вне разумных границ (10**400 и т. п.) это непонятный ответ: так сумма целей не переполнит float, а
            # math.isfinite не получит целое, которое не помещается в float; тонкие границы проверяет record
            if v is not None and (isinstance(v, bool) or not isinstance(v, int | float)
                                  or (isinstance(v, float) and not math.isfinite(v)) or abs(v) > METRIKA_MAX_VALUE):
                raise ApiError("bad_response")
            clean.append(v)
        return {"values": clean, "sampled": data.get("sampled") is True}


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
