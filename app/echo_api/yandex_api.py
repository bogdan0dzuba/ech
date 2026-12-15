"""Чтение Метрики и Вебмастера клиента: списки счетчиков и сайтов для подключения (права на чтение),
добавление сайта в Вебмастер и подтверждение прав (Issue #113).

Форматы ответов взяты из документации Яндекса (api-metrika.yandex.net/management/v1/counters,
api.webmaster.yandex.net/v4/user, /v4/user/{id}/hosts, POST /v4/user/{id}/hosts,
GET и POST /v4/user/{id}/hosts/{host-id}/verification) и НЕ проверены на живом аккаунте: из облачной среды Яндекс
недоступен. Какое право нужно для добавления и подтверждения (`webmaster:verify` или хватает `webmaster:hostinfo`),
документация не говорит. Наружу отдаются только нужные поля, без логинов владельцев и прочих данных.
"""
import email.utils
import http.client
import json
import math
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
WEBMASTER_HOST = "https://api.webmaster.yandex.net/v4/user/%s/hosts/%s/%s"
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

SITEMAP_ID_RE = re.compile(r"[A-Za-z0-9._:-]{1,128}")
DAY_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}(?:$|[T ,])")
SEARCH_INDICATORS = ("TOTAL_SHOWS", "TOTAL_CLICKS", "AVG_SHOW_POSITION")
DIAG_SEVERITIES = ("FATAL", "CRITICAL", "POSSIBLE_PROBLEM", "RECOMMENDATION")
IN_SEARCH_PAGE = 100  # адресов в одном запросе выборки
IN_SEARCH_MAX_PAGES = 30  # предел вызовов за прогон: больше 3000 адресов в поиске = «полного списка нет»
MAX_URL_LEN = 2048
MAX_SITEMAP_URL = 500


def _count(value):
    """Неотрицательное целое из ответа Яндекса; иначе None («нет данных»). bool и дробные не принимаются."""
    if isinstance(value, bool) or not isinstance(value, int | float) or isinstance(value, float) and (
            not math.isfinite(value) or value != int(value)):
        return None
    return int(value) if value >= 0 else None


def _sitemap_address(value):
    """Адрес карты сайта для тела запроса: http(s), без логина, пробелов и фрагмента."""
    if not isinstance(value, str) or not value or len(value) > MAX_SITEMAP_URL or any(c.isspace() or ord(c) < 32
                                                                                        for c in value):
        raise ApiError("bad_url")
    try:
        parts = urllib.parse.urlsplit(value)
        parts.port  # noqa: B018 - проверка порта
    except ValueError:
        raise ApiError("bad_url") from None
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password \
            or parts.fragment:
        raise ApiError("bad_url")
    return value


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


def _retry_after(raw, header=None):
    """Секунд до конца блокировки ответа 429: заголовок Retry-After (секунды или дата HTTP), иначе поле exceeded_until
    тела (формат не проверен: ISO-время); иначе None. Результат от 1 секунды до суток."""
    if isinstance(header, str) and header.strip():
        value = header.strip()
        try:
            if value.isascii() and value.isdigit():
                return max(1, min(86400, int(value)))
            moment = email.utils.parsedate_to_datetime(value)
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=UTC)
            return max(1, min(86400, int((moment - datetime.now(UTC)).total_seconds())))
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
    wait = None  # заголовок Retry-After ответа 429
    try:
        with _OPENER.open(req, timeout=20) as r:
            status, raw = r.status, r.read(MAX_BODY)
    except urllib.error.HTTPError as e:
        status = e.code
        wait = e.headers.get("Retry-After") if e.headers is not None else None
        try:
            raw = e.read(MAX_BODY)
        except (OSError, http.client.HTTPException):
            raw = b""
        e.close()
    except (OSError, ValueError, http.client.HTTPException):
        raise ApiError("unavailable") from None
    if status == 429:
        raise ApiError("rate_limited", _retry_after(raw, wait))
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

    # ---- Вебмастер: Sitemap и диагностика (Issue #36, решение 98) ----------------------------------------------------
    def forget_tokens(self):
        """Сборщик живет весь прогон по клиентам: после клиента токены из кэша убираем."""
        self._uids.clear()

    # Пути по реестру интеграций (docs/research/integrations-registry-2026-12.md в ветке PR #353, разделы 4 и 11).
    # Форматы ответов НЕ проверены на живом аккаунте (из облачной среды Яндекс недоступен): любое отклонение дает
    # ApiError("bad_response"), чисел вместо него не выдумываем. Все вызовы идут через self.request: ответ 429 несет
    # срок ожидания (rate_limited), токен только в заголовке, перенаправления не выполняются. Отправка Sitemap это
    # запись в Вебмастер клиента: ее разрешение и частоту решает вызывающий (webmaster_collect), здесь только вызов.

    def _wm_user_id(self, token):
        """Номер пользователя Вебмастера (кэш по токену на время жизни объекта); 429 несет срок ожидания."""
        if token not in self._uids:
            status, data = self._write_call("GET", WEBMASTER_USER, token)
            if not 200 <= status < 300:
                raise ApiError(_write_error(status, _error_code(data)) or "unavailable")
            try:
                self._uids[token] = int(data["user_id"])
            except (KeyError, TypeError, ValueError):
                raise ApiError("bad_response") from None
        return self._uids[token]

    def _wm_url(self, token, host_id, tail):
        if not isinstance(host_id, str) or not HOST_ID_RE.fullmatch(host_id):
            raise ApiError("bad_host_id")
        return WEBMASTER_HOST % (self._wm_user_id(token), urllib.parse.quote(host_id, safe=":"), tail)

    @staticmethod
    def _wm_data(status, data):
        """Тело успешного ответа или ApiError: общие коды записи, 404 HOST_NOT_FOUND (сайт убран из Вебмастера)."""
        if 200 <= status < 300:
            return data
        code = _error_code(data)
        if status == 404 and code == "HOST_NOT_FOUND":
            raise ApiError("host_not_found")
        raise ApiError(_write_error(status, code) or "unavailable")

    def _wm_get(self, token, host_id, tail, query=None):
        url = self._wm_url(token, host_id, tail)
        if query:
            url += "?" + urllib.parse.urlencode(query)
        return self._wm_data(*self._write_call("GET", url, token))

    def webmaster_submit_sitemap(self, token, host_id, sitemap_url):
        """POST /v4/user/{user-id}/hosts/{host-id}/user-added-sitemaps/, тело {"url": ...} (не /sitemaps: реестр
        интеграций, раздел 11). Права по реестру: webmaster:hostinfo и webmaster:verify. 2xx = принято (в ответе
        sitemap_id, если он есть и безопасен); успех запроса не значит индексацию. 409 SITEMAP_ALREADY_ADDED (код не
        проверен) = уже добавлена; иной 409 это ApiError("conflict")."""
        address = _sitemap_address(sitemap_url)
        status, data = self._write_call(
            "POST", self._wm_url(token, host_id, "user-added-sitemaps/"), token, {"url": address}
        )
        code = _error_code(data)
        if 200 <= status < 300:
            sid = data.get("sitemap_id")
            return {"sitemap_id": sid if isinstance(sid, str) and SITEMAP_ID_RE.fullmatch(sid) else None,
                    "already_added": False}
        if status == 409:
            if code == "SITEMAP_ALREADY_ADDED":
                return {"sitemap_id": None, "already_added": True}
            raise ApiError("conflict")
        if status == 400 and code in ("INVALID_URL", "ENTITY_VALIDATION_ERROR"):
            raise ApiError("bad_url")
        return self._wm_data(status, data)  # всегда ApiError: 2xx выше

    def webmaster_summary(self, token, host_id):
        """GET .../summary/: число страниц в поиске и исключенных; нет поля = None («нет данных»), не 0."""
        data = self._wm_get(token, host_id, "summary/")
        return {"searchable_pages": _count(data.get("searchable_pages_count")),
                "excluded_pages": _count(data.get("excluded_pages_count"))}

    def webmaster_in_search_urls(self, token, host_id):
        """GET .../search-urls/in-search/samples/ постранично (offset, limit). НЕ входит в реестр интеграций: путь и
        формат ({"count": N, "samples": [{"url": ...}]}) по памяти о справочнике и требуют сверки (вопрос в PR).
        Возвращает {"urls", "total", "complete"}: complete только если число адресов в ответах дошло до общего числа
        (Яндекс отдает выборку: иначе отсутствие адреса в списке ничего не доказывает)."""
        urls, seen, total, offset = [], set(), None, 0
        for _ in range(IN_SEARCH_MAX_PAGES):
            data = self._wm_get(token, host_id, "search-urls/in-search/samples/",
                                {"offset": offset, "limit": IN_SEARCH_PAGE})
            samples = data.get("samples")
            if not isinstance(samples, list):
                raise ApiError("bad_response")
            count = _count(data.get("count"))
            total = count if count is not None else total
            if not samples:
                break
            for item in samples:
                address = item.get("url") if isinstance(item, dict) else None
                if isinstance(address, str) and 0 < len(address) <= MAX_URL_LEN:
                    urls.append(address)
            offset += len(samples)
            fresh = [u for u in urls if u not in seen]
            if not fresh:  # страница ничего нового не дала (offset игнорируется или ответ повторился): дальше не идем
                break
            seen.update(fresh)
            if total is not None and len(seen) >= total:
                break
        urls = list(dict.fromkeys(urls))
        return {"urls": urls, "total": total, "complete": total is not None and len(urls) >= total}

    def webmaster_search_history(self, token, host_id, date_from, date_to):
        """GET .../search-queries/all/history/ (реестр, раздел 11): показы, клики и позиция по дням сайта целиком.
        date_from, date_to: date. Возвращает {"TOTAL_SHOWS": {"YYYY-MM-DD": число}, ...}; None у показателя, которого
        в ответе нет («нет данных»), пустой словарь: ответ пришел без дней."""
        query = [("query_indicator", name) for name in SEARCH_INDICATORS]
        query += [("date_from", date_from.isoformat()), ("date_to", date_to.isoformat())]
        data = self._wm_get(token, host_id, "search-queries/all/history/", query)
        indicators = data.get("indicators")
        if not isinstance(indicators, dict):
            raise ApiError("bad_response")
        out = {}
        for name in SEARCH_INDICATORS:
            series = indicators.get(name)
            if series is None:
                out[name] = None
                continue
            if not isinstance(series, list):
                raise ApiError("bad_response")
            days = {}
            for point in series:
                day = point.get("date") if isinstance(point, dict) else None
                value = point.get("value") if isinstance(point, dict) else None
                if not (isinstance(day, str) and DAY_RE.match(day)) or isinstance(value, bool) \
                        or not isinstance(value, int | float) or not math.isfinite(value) or value < 0:
                    raise ApiError("bad_response")
                days[day[:10]] = value
            out[name] = days
        return out

    def webmaster_diagnostics(self, token, host_id):
        """GET .../diagnostics: число найденных проблем по важности. UNDEFINED у проблемы = Яндекс не знает, в
        проверенные не входит (undefined); unchecked: важности, у которых есть непроверенные проблемы, у них нуля мы не
        знаем (вызывающий пишет там null, найденное число остается как «найдено не меньше»). Присутствующая проблема с
        незнакомой важностью это bad_response: недосчет проблем хуже явного сбоя."""
        data = self._wm_get(token, host_id, "diagnostics")
        problems = data.get("problems")
        if not isinstance(problems, dict):
            raise ApiError("bad_response")
        counts, checked, undefined, unchecked = dict.fromkeys(DIAG_SEVERITIES, 0), 0, 0, set()
        for item in problems.values():
            if not isinstance(item, dict):
                raise ApiError("bad_response")
            state = item.get("state")
            if state in ("PRESENT", "ABSENT"):
                checked += 1
            else:
                undefined += 1
                severity = item.get("severity")  # непроверенная проблема: ее важность «не знаем»
                unchecked.update((severity,) if isinstance(severity, str) and severity in counts else DIAG_SEVERITIES)
            if state == "PRESENT":
                severity = item.get("severity")
                if severity not in counts:
                    raise ApiError("bad_response")
                counts[severity] += 1
        counts["checked"], counts["undefined"], counts["unchecked"] = checked, undefined, frozenset(unchecked)
        return counts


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
