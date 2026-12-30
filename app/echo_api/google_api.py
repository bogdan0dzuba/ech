"""Google Search Console и GA4 клиента: списки сайтов и ресурсов для подключения, итоги для отчетов (Issue #332).

Чтение: права webmasters.readonly и analytics.readonly (google_oauth.py). Запись одна: подтвердить сайт клиента и
добавить его в Search Console (gsc_verify_token, gsc_verify_site, gsc_add_site; вызывает только google_site.py,
Issue #357).
Форматы ответов взяты из документации Google (прочитано 14.12.2026, запись 23.12.2026); запись на живом аккаунте НЕ
проверена.
- Search Console: GET https://www.googleapis.com/webmasters/v3/sites (siteEntry: siteUrl, permissionLevel),
  POST .../sites/{siteUrl}/searchAnalytics/query;
  https://developers.google.com/webmaster-tools/v1/sites/list
- GA4 Admin API: GET https://analyticsadmin.googleapis.com/v1beta/accountSummaries (propertySummaries),
  GET .../v1beta/properties/{id}/dataStreams (webStreamData: measurementId, defaultUri);
  https://developers.google.com/analytics/devguides/config/admin/v1/rest/v1beta/accountSummaries/list
- GA4 Data API: POST https://analyticsdata.googleapis.com/v1beta/properties/{id}:runReport.
- URL Inspection: POST https://searchconsole.googleapis.com/v1/urlInspection/index:inspect (чтение состояния адреса в
  индексе, права webmasters.readonly достаточно; docs/research/integrations-registry-2026-12.md), решение 1344.
Наружу отдаются только нужные поля: без адресов почты владельцев и прочих данных аккаунта.

Коды ошибок (ApiError.code):
- token_rejected: 401, токен недействителен (одно обновление и повтор, потом «нужно действие»);
- scope_missing: 403 из-за недостающего права (клиент не дал доступ к этому сервису);
- app_unavailable: 403 из-за нашего приложения (API не включен в проекте Google Cloud и т. п.): сбой у нас,
  клиента переподключать не просим;
- forbidden: прочий 403 (например, нет доступа к выбранному сайту или ресурсу);
- проверка живости токена (check, token_health.py, Issue #334): запрос чтения по каждому выданному праву, итог ok,
  token_rejected, app_unavailable или unavailable;
- rate_limited (429), unavailable (сеть, 5xx, неожиданный ответ), bad_id (неверный идентификатор в запросе);
- not_found: только у точечного чтения ресурса GA4 (ga4_property): 404 «такого ресурса нет» (Issue #494). В остальных
  вызовах 404 остается unavailable: коды списка и сбора чисел не меняются.
"""
import http.client
import json
import math
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from echo_api import google_oauth as go
from echo_api import page_address
from echo_api.yandex_api import host_of

GSC_SITES = "https://www.googleapis.com/webmasters/v3/sites"
GSC_QUERY = "https://www.googleapis.com/webmasters/v3/sites/%s/searchAnalytics/query"
GA_ACCOUNTS = "https://analyticsadmin.googleapis.com/v1beta/accountSummaries"
GA_PING = GA_ACCOUNTS + "?pageSize=1"  # проверка живости токена (token_health): одна запись списка
GA_STREAMS = "https://analyticsadmin.googleapis.com/v1beta/properties/%s/dataStreams"
GA_REPORT = "https://analyticsdata.googleapis.com/v1beta/properties/%s:runReport"
GSC_INSPECT = "https://searchconsole.googleapis.com/v1/urlInspection/index:inspect"
# Подтверждение и добавление сайта. Сверено 23.12.2026 с описаниями Google
# (www.googleapis.com/discovery/v1/apis/siteVerification/v1/rest и searchconsole.googleapis.com/$discovery/rest)
SV_TOKEN = "https://www.googleapis.com/siteVerification/v1/token"
SV_VERIFY = "https://www.googleapis.com/siteVerification/v1/webResource?verificationMethod=META"
GSC_ADD = "https://www.googleapis.com/webmasters/v3/sites/%s"
GENERATIVE_SCOPE = "generativeAi"  # searchAnalytics.query, поле scope: генеративный поиск (AI Overviews, AI Mode)
MAX_ITEMS = 100
MAX_PAGES = 20  # страниц одного списка GA4: не кончился, значит не прочитан (сбой), а не короткий
MAX_STREAM_LOOKUPS = 20  # ресурсов, у которых читаем потоки данных (адрес сайта и идентификатор G-...)
# секунд на потоки всех ресурсов в поиске и на страницы одного списка (проверяем после ответа): медленный Google не
# держит процесс минутами
STREAMS_BUDGET = 10.0
MAX_BODY = 1024 * 1024
PAGES_PER_CALL = 25  # адресов статей в одном запросе по страницам (вклад статей, Issue #604)
PAGES_REGEX_MAX = 4000  # длина выражения фильтра; предел Google по документации не проверен, берем с запасом
PAGES_MAX_ROWS = 1000  # строк ответа по страницам: адресов в запросе 25, с косой чертой и без, запас большой
ALL_PAGES_CALLS = 5  # ответов по PAGES_MAX_ROWS строк при чтении всех страниц сайта; больше: список неполный
DAILY_MAX_ROWS = 1000  # строк разреза по дням в одном ответе: догрузка просит не больше DAYS_MAX (metric_days) дней
DAY_KEY_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")

PERMISSIONS = ("siteOwner", "siteFullUser", "siteRestrictedUser", "siteUnverifiedUser")
# идентификатор сайта Search Console: свойство домена (sc-domain:имя) или адрес-префикс (https://имя/путь/)
GSC_SITE_RE = re.compile(r"(?:sc-domain:[a-z0-9.-]{1,253}|https?://[a-z0-9.-]{1,253}(?::[0-9]{1,5})?/[^\s<>\"']{0,200})")
PROPERTY_RE = re.compile(r"[1-9][0-9]{0,19}")  # без ведущих нулей: «0424242» и «424242» один ресурс
TAG_RE = re.compile(r"[A-Za-z0-9_=-]{16,100}")  # значение метатега google-site-verification
_TAG_CONTENT = re.compile(r"""\bcontent\s*=\s*["']([^"']*)["']""", re.IGNORECASE)
MEASUREMENT_RE = re.compile(r"G-[A-Z0-9]{4,20}")
_REASON_RE = re.compile(r"[A-Za-z_]{1,60}")
_SCOPE_REASONS = {"ACCESS_TOKEN_SCOPE_INSUFFICIENT", "insufficientPermissions"}
# 403 из-за лимита или квоты, а не из-за доступа: точечное чтение ресурса GA4 (ga4_property) отдает его как rate_limited
_RATE_REASONS = {"rateLimitExceeded", "userRateLimitExceeded", "quotaExceeded", "dailyLimitExceeded",
                 "RATE_LIMIT_EXCEEDED", "RESOURCE_EXHAUSTED", "RATE_LIMIT", "QUOTA_EXCEEDED"}
_APP_REASONS = {"SERVICE_DISABLED", "accessNotConfigured", "API_DISABLED", "CONSUMER_INVALID", "PROJECT_DENIED"}


class ApiError(RuntimeError):
    """code: см. описание модуля. status: HTTP-статус ответа Google (None: сети не было). rate: 403 с причиной лимита
    или квоты в теле (флаг, не текст). Без тел ответов и токенов."""

    def __init__(self, code, status=None, rate=False):
        super().__init__(code)
        self.code = code
        self.status = status
        self.rate = rate


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Токен в заголовке не должен уйти на другой адрес: перенаправления не выполняем."""

    def redirect_request(self, *args, **kwargs):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def _reasons(raw):
    """Коды причин из тела ошибки Google (error.errors[].reason, error.details[].reason), белый список символов."""
    try:
        err = json.loads(raw).get("error") or {}
        items = list(err.get("errors") or []) + list(err.get("details") or [])
        found = {i.get("reason") for i in items if isinstance(i, dict)}
        if isinstance(err.get("status"), str):
            found.add(err["status"])  # например RESOURCE_EXHAUSTED
    except (ValueError, TypeError, AttributeError):
        return set()
    return {r for r in found if isinstance(r, str) and _REASON_RE.fullmatch(r)}


def error_code(status, raw=b""):
    if status == 401:
        return "token_rejected"
    if status == 403:
        reasons = _reasons(raw)
        if reasons & _APP_REASONS:
            return "app_unavailable"
        if reasons & _SCOPE_REASONS:
            return "scope_missing"
        return "forbidden"
    if status == 429:
        return "rate_limited"
    return "unavailable"


def _http(method, url, headers, body=None):
    """JSON-ответ 2xx или ApiError с кодом. Тело запроса: JSON-объект или None."""
    data = None
    hdrs = dict(headers)
    if body is not None:
        data = json.dumps(body).encode()
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with _OPENER.open(req, timeout=20) as r:
            parsed = json.loads(r.read(MAX_BODY) or b"{}")
    except urllib.error.HTTPError as e:
        status = e.code
        try:
            raw = e.read(64 * 1024) if status == 403 else b""
        except (OSError, http.client.HTTPException):
            raw = b""
        e.close()
        rate = status == 403 and bool(_reasons(raw) & _RATE_REASONS)
        raise ApiError(error_code(status, raw), status, rate) from None
    except (OSError, ValueError, http.client.HTTPException):
        raise ApiError("unavailable") from None
    if not isinstance(parsed, dict):
        raise ApiError("unavailable")
    return parsed


def site_host(url):
    """Полное имя сайта клиента (с www, если оно есть), строчными, кириллица в punycode."""
    value = (url or "").strip().lower()
    try:
        host = urllib.parse.urlsplit(value if "//" in value else "//" + value).hostname or ""
    except ValueError:  # например «http://[x»: не адрес
        return ""
    try:
        return host.encode("idna").decode()
    except UnicodeError:
        return host


def gsc_matches(site_url, client_url):
    """Подходит ли сайт Search Console к сайту клиента (client_url: адрес сайта клиента).

    Свойство домена sc-domain:имя покрывает это имя и его поддомены, но не родительский домен: sc-domain:www.x.ru
    к x.ru и shop.x.ru не подходит. Адрес-префикс сравнивается по имени без www (сайт с переадресацией на www)."""
    host = site_host(client_url)
    if not host or not isinstance(site_url, str):
        return False
    if site_url.startswith("sc-domain:"):
        domain = site_host(site_url[len("sc-domain:"):])
        if not domain or "." not in domain:
            return False  # sc-domain:ru подходил бы к любому сайту зоны (приемка PR 339, F3)
        return host == domain or host.endswith("." + domain)
    return host_of(site_url) == host_of(host)


def gsc_part(site_url):
    """Свойство показывает только часть сайта: адрес-префикс с разделом (https://имя/archive/) или своим портом."""
    if site_url.startswith("sc-domain:"):
        return False
    netloc, _, path = site_url.partition("//")[2].partition("/")
    return bool(path) or ":" in netloc


def gsc_exact(site_url, client_url):
    """Свойство самого сайта: подходит (gsc_matches) и не шире его домена. Свойство родительского домена показало бы
    числа чужих поддоменов. Правило одно для ссылки клиенту и для кабинета (Issue #1206, раунд 7)."""
    return gsc_matches(site_url, client_url) and host_of(site_url.removeprefix("sc-domain:")) == host_of(client_url)


def gsc_order(site_url, client_url):
    """Ключ сортировки «лучшее первым», от порядка выдачи Google не зависит: весь сайт раньше его части, домен (основной
    раньше www) раньше адреса, точный адрес раньше похожего, https раньше http."""
    domain = site_url.startswith("sc-domain:")
    return (gsc_part(site_url), not domain, domain and site_url != "sc-domain:" + host_of(client_url),
            site_url != "https://" + site_host(client_url) + "/", not site_url.startswith("https:"), site_url)


_INSPECT_URL = re.compile(r"https?://[^\s<>\"#]{1,2000}", re.IGNORECASE)  # адрес уходит в теле запроса, а не в фильтре


def page_pattern(page_url):
    """Регулярное выражение (RE2) для фильтра одной страницы Search Console: ее адрес во всех формах, в каких его отдает
    Google (www, метки рекламы, косая черта, якорь: page_address.google_regex). None: адрес не подходит."""
    return page_address.google_regex(page_url)


def page_chunks(patterns: list) -> list:
    """[(метка, шаблон)] частями под один запрос gsc_pages: не больше PAGES_PER_CALL шаблонов и PAGES_REGEX_MAX знаков
    (адрес кириллицей в %-кодах длинный, 25 таких в предел не помещаются)."""
    out: list[list] = []
    size = 0
    for item in patterns:
        need = len(item[1]) + 1
        if not out or len(out[-1]) >= PAGES_PER_CALL or size + need > PAGES_REGEX_MAX:
            out.append([])
            size = 0
        out[-1].append(item)
        size += need
    return out


def gsc_position(raw, shows: int) -> float | None:
    """Средняя позиция строки Search Console. При показах больше 0 Google присылает позицию не меньше 1: позиции нет,
    она меньше 1, нечисло, NaN, бесконечность или отрицательная это непонятный ответ (ApiError unavailable), а не
    «позиции нет». При нуле показов (ресурс без показов: Search Console отдает строку из нулей, позиция 0) позиции нет:
    None; позиция не меньше 1 при нуле показов это противоречие (ApiError bad_response), а не нули (решение 876)."""
    if raw is not None and (isinstance(raw, bool) or not isinstance(raw, int | float)
                            or not math.isfinite(float(raw)) or raw < 0):
        raise ApiError("unavailable")
    if shows > 0:
        if raw is None or raw < 1:
            raise ApiError("unavailable")
        return float(raw)
    if raw is not None and raw >= 1:
        raise ApiError("bad_response")  # позиция без показов: ответ противоречив
    return None


def gsc_row(r: dict, generative: bool) -> dict:
    """Числа одной строки Search Console (итог или день): показы, клики, CTR (доля) и, кроме генеративного замера,
    позиция (gsc_position). Отрицательные и нечисловые значения это unavailable; при нуле показов CTR больше 0 это
    противоречие (bad_response), строка нулей это нули Google (решение 876). Клики больше показов отклоняет проверка
    каталога при записи (bad_response)."""
    out = {"impressions": int(r["impressions"]), "clicks": int(r["clicks"]), "ctr": float(r["ctr"])}
    if out["impressions"] < 0 or out["clicks"] < 0 or not math.isfinite(out["ctr"]) or out["ctr"] < 0:
        raise ApiError("unavailable")  # NaN, бесконечность и отрицательные числа не принимаются
    if out["impressions"] == 0 and out["ctr"] > 0:
        raise ApiError("bad_response")  # доля кликов без показов: ответ противоречив
    if generative:
        if r.get("position") is not None:
            raise ApiError("unavailable")  # позиция есть: ответ общий, а не генеративный
    else:
        out["avg_position"] = gsc_position(r.get("position"), out["impressions"])
    return out


def valid_site_url(value):
    return isinstance(value, str) and len(value) <= 300 and GSC_SITE_RE.fullmatch(value) is not None


def valid_property(value):
    return isinstance(value, str) and PROPERTY_RE.fullmatch(value) is not None


class GoogleApi:
    def __init__(self, request=_http):
        self.request = request

    @staticmethod
    def _auth(token):
        return {"Authorization": "Bearer " + token}

    def _get(self, url, token):
        return self.request("GET", url, self._auth(token))

    def check(self, token, scopes):
        """Жив ли токен: самые дешевые запросы чтения ТОЛЬКО по фактически выданным правам (connection.scopes):
        список сайтов Search Console при webmasters.readonly, accountSummaries?pageSize=1 при analytics.readonly.
        Невыданный сервис (not_granted) не проверяется и ошибкой не считается. Ответы не разбираются и не отдаются.

        Возвращает "ok" (хотя бы один выданный сервис ответил: токен жив, отказ второго сервиса не про токен: права
        в строке устарели, политика аккаунта, квота), "token_rejected" (401), "scope_missing" (все выданные сервисы
        отвечают «недостаточно прав»: доступ пуст; одно обновление и повтор покажут, так ли это), "app_unavailable"
        (403: API выключен в нашем проекте), "unavailable" (сеть, 5xx, 429, прочий 403, нет выданных прав на данные)."""
        granted = go.granted_set(scopes)
        urls = [url for scope, url in ((go.GSC_SCOPE, GSC_SITES), (go.GA4_SCOPE, GA_PING)) if scope in granted]
        if not urls:
            return "unavailable"
        codes = []
        for url in urls:
            try:
                self._get(url, token)
                codes.append("ok")
            except ApiError as e:
                codes.append(e.code)
                if e.code == "token_rejected":
                    break  # токен недействителен для всех сервисов: второй запрос не нужен
        for worst in ("token_rejected", "app_unavailable"):
            if worst in codes:
                return worst
        if "ok" in codes:
            return "ok"  # токен жив: отказ второго сервиса (права, политика аккаунта, квота) не про живость токена
        return "scope_missing" if all(c == "scope_missing" for c in codes) else "unavailable"

    def gsc_verify_token(self, token, site_url):
        """Код для метатега google-site-verification (webResource.getToken). У клиента ничего не меняет. Google отдает
        метатег целиком; берем только значение и только в ожидаемом виде: оно попадет на сайт клиента."""
        got = self.request("POST", SV_TOKEN, self._auth(token), {
            "verificationMethod": "META", "site": {"type": "SITE", "identifier": site_url}}).get("token")
        found = _TAG_CONTENT.search(got) if isinstance(got, str) else None
        value = found.group(1) if found else got
        if not isinstance(value, str) or not TAG_RE.fullmatch(value):
            raise ApiError("unavailable")
        return value

    def gsc_verify_site(self, token, site_url):
        """Подтвердить сайт: Google сам ищет метатег на главной (webResource.insert). True: подтвержден. False: метатега
        пока не видно (400). Повтор безопасен."""
        try:
            self.request("POST", SV_VERIFY, self._auth(token), {"site": {"type": "SITE", "identifier": site_url}})
        except ApiError as e:
            if e.status == 400:
                return False
            raise
        return True

    def gsc_add_site(self, token, site_url):
        """Добавить сайт в список Search Console этого аккаунта (sites.add). Повтор безопасен."""
        self.request("PUT", GSC_ADD % urllib.parse.quote(site_url, safe=""), self._auth(token))

    def _pages(self, url, token, budget, **query):
        """Страницы списка Admin API до последней. Недочитанный список это сбой: по нему нельзя сказать ни «ресурса
        нет», ни «все потоки одного сайта»."""
        started, page = time.monotonic(), None
        for _ in range(MAX_PAGES):
            params = {**query, **({"pageToken": page} if page else {})}
            data = self._get(url + ("?" + urllib.parse.urlencode(params) if params else ""), token)
            yield data
            page = data.get("nextPageToken")
            if not page:
                return
            if time.monotonic() - started > budget:
                break
        raise ApiError("unavailable")

    def gsc_sites(self, token):
        """[{site_url, permission, verified}]: verified False у siteUnverifiedUser (права на сайт не подтверждены)."""
        data = self._get(GSC_SITES, token)
        out = []
        try:
            for e in data.get("siteEntry") or []:
                url = e["siteUrl"]
                perm = e.get("permissionLevel")
                if not valid_site_url(url):
                    continue  # непривычная форма адреса: не показываем, чем подставлять в запросы
                perm = perm if perm in PERMISSIONS else None
                out.append({"site_url": url, "permission": perm, "verified": perm not in (None, "siteUnverifiedUser")})
                if len(out) >= MAX_ITEMS:
                    break  # список обрезан: видно по его длине
        except (KeyError, TypeError, AttributeError):
            raise ApiError("unavailable") from None
        return out

    def ga4_properties(self, token):
        """[{property_id, name, account, streams: [{measurement_id, uri}] или None}]. streams None = «не читали»
        (ресурсов больше MAX_STREAM_LOOKUPS или чтение потоков не удалось): это не «потоков нет»."""
        props = []
        try:
            for data in self._pages(GA_ACCOUNTS, token, STREAMS_BUDGET, pageSize=200):
                for acc in data.get("accountSummaries") or []:
                    account = str(acc.get("displayName") or "")[:200]
                    for p in acc.get("propertySummaries") or []:
                        pid = str(p["property"]).removeprefix("properties/")
                        if not valid_property(pid) or len(props) >= MAX_ITEMS:
                            continue
                        props.append({"property_id": pid, "name": str(p.get("displayName") or "")[:200],
                                      "account": account, "streams": None})
                if len(props) >= MAX_ITEMS:
                    break  # список обрезан: видно по его длине
        except (KeyError, TypeError, AttributeError):
            raise ApiError("unavailable") from None
        started = time.monotonic()
        for p in props[:MAX_STREAM_LOOKUPS]:
            if time.monotonic() - started > STREAMS_BUDGET:
                break  # остальные остаются streams: None («не читали»)
            try:
                p["streams"] = self.ga4_streams(token, p["property_id"])
            except ApiError as e:
                if e.code == "token_rejected":
                    raise
                p["streams"] = None
        return props

    def ga4_property(self, token, property_id):
        """Один ресурс GA4 точечно (Issue #494): только его потоки данных, тот же разбор, что у списка (ga4_streams).
        Чтение потоков и есть проверка доступа: 403 (forbidden) и 404 (not_found) значат «ресурса нет у клиента», 403
        с причиной лимита или квоты это rate_limited. Формат ответов Admin API для чужого и несуществующего ресурса
        живьем не проверен (приложения Google у сервиса еще нет). Элемент как у ga4_properties; name и account пусты
        (точечный запрос их не читает), streams всегда список. Прочие ApiError (token_rejected, unavailable,
        rate_limited, scope_missing, app_unavailable) пробрасываются: это не ответ о принадлежности."""
        try:
            streams = self.ga4_streams(token, property_id)
        except ApiError as e:
            if e.status == 404:
                raise ApiError("not_found", 404) from None
            if e.code == "forbidden" and e.rate:
                raise ApiError("rate_limited", e.status) from None  # 403 из-за лимита или квоты: не «нет доступа»
            raise
        return {"property_id": property_id, "name": "", "account": "", "streams": streams}

    def ga4_streams(self, token, property_id):
        if not valid_property(property_id):
            raise ApiError("bad_id")
        out = []
        try:
            pages = self._pages(GA_STREAMS % property_id, token, STREAMS_BUDGET)
            for s in (s for data in pages for s in data.get("dataStreams") or []):
                web = s.get("webStreamData")
                if s.get("type") != "WEB_DATA_STREAM" or not isinstance(web, dict):
                    continue
                mid = web.get("measurementId")
                uri = web.get("defaultUri")
                out.append({
                    "measurement_id": mid if isinstance(mid, str) and MEASUREMENT_RE.fullmatch(mid) else None,
                    "uri": str(uri)[:255] if isinstance(uri, str) else "",
                })
        except (TypeError, AttributeError):
            raise ApiError("unavailable") from None
        return out

    def gsc_totals(self, token, site_url, start, end):
        """Показы, клики, CTR и средняя позиция Google за даты start..end (YYYY-MM-DD) по сайту Search Console.
        Нет строк в ответе = None («нет данных»), в ноль не превращается."""
        if not valid_site_url(site_url):
            raise ApiError("bad_id")
        url = GSC_QUERY % urllib.parse.quote(site_url, safe="")
        data = self.request("POST", url, self._auth(token), {"startDate": start, "endDate": end, "dataState": "final"})
        rows = data.get("rows")
        if not rows:
            return None
        try:
            return gsc_row(rows[0], generative=False)
        except (KeyError, TypeError, ValueError, IndexError, AttributeError, OverflowError):
            raise ApiError("unavailable") from None

    def gsc_brand_split(self, token, site_url, start, end):
        """Показы и клики Google по названию компании и без него (разрез brandedClassification, Issue #2055):
        {"BRANDED": {...}, "NON_BRANDED": {...}}, поля как у gsc_totals. Группы нет в ответе: нет и здесь, это не
        ноль. None: Google запросы этого сайта не делит (их мало, поддомен или раздел сайта)."""
        if not valid_site_url(site_url):
            raise ApiError("bad_id")
        url = GSC_QUERY % urllib.parse.quote(site_url, safe="")
        data = self.request("POST", url, self._auth(token), {
            "startDate": start, "endDate": end, "dataState": "final", "dimensions": ["brandedClassification"]})
        rows = data.get("rows")
        if not rows:
            return None
        try:
            out = {r["keys"][0]: gsc_row(r, generative=False) for r in rows}
        except (KeyError, TypeError, ValueError, IndexError, AttributeError, OverflowError):
            raise ApiError("unavailable") from None
        if not out.keys() <= {"BRANDED", "NON_BRANDED"} or len(out) != len(rows):
            raise ApiError("unavailable")
        return out

    def gsc_generative_totals(self, token, site_url, start, end):
        """Показы, клики и CTR генеративного поиска Google (AI Overviews, AI Mode) за даты start..end: тот же метод
        searchAnalytics.query с параметром scope=generativeAi (Google добавил его 9.12.2026, права те же
        webmasters.readonly). Без разрезов: одна строка итога. Средней позиции и разреза по запросам в этом режиме нет.
        Это отдельный замер, с общими показателями поиска (gsc_totals) он не складывается. Формат ответа взят из
        документации Google (searchanalytics.query, 9.12.2026): если в строке есть позиция, значит параметр не
        подействовал и пришли общие числа: они под видом генеративных не принимаются (ApiError unavailable).
        Нет строк = None («нет данных»), в ноль не превращается."""
        if not valid_site_url(site_url):
            raise ApiError("bad_id")
        url = GSC_QUERY % urllib.parse.quote(site_url, safe="")
        body = {"startDate": start, "endDate": end, "dataState": "final", "scope": GENERATIVE_SCOPE}
        data = self.request("POST", url, self._auth(token), body)
        rows = data.get("rows")
        if not rows:
            return None
        try:
            return gsc_row(rows[0], generative=True)  # позиция в строке значит общий, а не генеративный ответ
        except (KeyError, TypeError, ValueError, IndexError, AttributeError, OverflowError):
            raise ApiError("unavailable") from None

    def gsc_page_totals(self, token, site_url, page_url, start, end):
        """Показы, клики, CTR и средняя позиция одной страницы за даты start..end (YYYY-MM-DD): тот же метод чтения
        searchAnalytics.query с фильтром по странице (Issue #453, результаты по вышедшей статье). Страница задается
        регулярным выражением «этот адрес, с косой чертой на конце или без», запросов и других страниц в ответе нет.
        Нет строк = None («нет данных»), в ноль не превращается."""
        if not valid_site_url(site_url):
            raise ApiError("bad_id")
        pattern = page_pattern(page_url)
        if pattern is None:
            raise ApiError("bad_id")
        url = GSC_QUERY % urllib.parse.quote(site_url, safe="")
        body = {"startDate": start, "endDate": end, "dataState": "final",
                "dimensionFilterGroups": [{"groupType": "and", "filters": [
                    {"dimension": "page", "operator": "includingRegex", "expression": pattern}]}]}
        data = self.request("POST", url, self._auth(token), body)
        rows = data.get("rows")
        if not rows:
            return None
        try:
            r = rows[0]
            out = {"impressions": int(r["impressions"]), "clicks": int(r["clicks"]),
                   "ctr": float(r["ctr"]), "avg_position": float(r["position"])}
        except (KeyError, TypeError, ValueError, IndexError, OverflowError):
            raise ApiError("unavailable") from None
        if (out["impressions"] < 0 or out["clicks"] < 0 or not math.isfinite(out["ctr"]) or out["ctr"] < 0
                or not math.isfinite(out["avg_position"]) or out["avg_position"] < 0):
            raise ApiError("unavailable")  # NaN, бесконечность и отрицательные числа не принимаются
        return out

    def _gsc_daily(self, token, site_url, start, end, generative, fresh=False):
        if not valid_site_url(site_url):
            raise ApiError("bad_id")
        url = GSC_QUERY % urllib.parse.quote(site_url, safe="")
        # fresh: dataState=all, свежие неокончательные данные последних дней (оперативные числа, решение 937); для
        # периодов анализа только final
        body = {"startDate": start, "endDate": end, "dataState": "all" if fresh else "final", "dimensions": ["date"],
                "rowLimit": DAILY_MAX_ROWS}
        if generative:
            body["scope"] = GENERATIVE_SCOPE
        data = self.request("POST", url, self._auth(token), body)
        rows = data.get("rows") or []
        if not isinstance(rows, list) or len(rows) > DAILY_MAX_ROWS:
            raise ApiError("unavailable")
        out = {}
        try:
            for r in rows:
                day = r["keys"][0]
                if not (isinstance(day, str) and DAY_KEY_RE.fullmatch(day)) or not start <= day <= end or day in out:
                    raise ApiError("unavailable")
                out[day] = gsc_row(r, generative)  # те же правила строки, что у итогов (решение 876)
        except (KeyError, TypeError, ValueError, IndexError, AttributeError, OverflowError):
            raise ApiError("unavailable") from None
        return out

    def gsc_daily(self, token, site_url, start, end, fresh=False):
        """Показы, клики, CTR (доля) и средняя позиция Google по дням start..end (YYYY-MM-DD): тот же метод чтения
        searchAnalytics.query с разрезом dimensions=["date"] (догрузка и числа одного дня, Issue #643). Возвращает
        {"YYYY-MM-DD": {...}}; дня, за который Google строки не прислал, в ответе нет (так Google отдает и день без
        показов, и день без данных: вызывающий их не различает и нулем не считает). fresh: вместе с неокончательными
        данными последних дней (dataState=all, оперативные числа, решение 937)."""
        return self._gsc_daily(token, site_url, start, end, generative=False, fresh=fresh)

    def gsc_generative_daily(self, token, site_url, start, end):
        """То же по генеративному поиску (scope=generativeAi, как gsc_generative_totals): показы, клики и CTR по дням,
        позиции нет; строка с позицией значит, что параметр не подействовал (ApiError unavailable)."""
        return self._gsc_daily(token, site_url, start, end, generative=True)

    def gsc_site_by_page(self, token, site_url, start, end):
        """Показы и клики всего сайта Search Console за start..end, посчитанные по страницам (aggregationType byPage):
        та же основа, что у сумм по страницам статей (gsc_pages), поэтому доля статей от сайта сравнима (вклад статей,
        Issue #604). Запросов (поисковых фраз) в ответе нет. Нет строк = None («нет данных»), в ноль не превращается."""
        if not valid_site_url(site_url):
            raise ApiError("bad_id")
        url = GSC_QUERY % urllib.parse.quote(site_url, safe="")
        data = self.request("POST", url, self._auth(token), {"startDate": start, "endDate": end, "dataState": "final",
                                                             "aggregationType": "byPage"})
        rows = data.get("rows")
        if not rows:
            return None
        try:
            out = {"impressions": int(rows[0]["impressions"]), "clicks": int(rows[0]["clicks"])}
        except (KeyError, TypeError, ValueError, IndexError, OverflowError):
            raise ApiError("unavailable") from None
        if out["impressions"] < 0 or out["clicks"] < 0 or len(rows) != 1:
            raise ApiError("unavailable")
        return out

    def gsc_pages(self, token, site_url, patterns, start, end, generative=False):
        """Показы и клики страниц за start..end: разрез dimensions=["page"] с фильтром по регулярному выражению из
        шаблонов page_address.google_regex (вклад статей, Issue #604). Только адреса страниц, поисковых фраз нет.
        Возвращает [(адрес, показы, клики)]; страницы без показов Google не присылает. Шаблонов не больше
        PAGES_PER_CALL, выражение не длиннее PAGES_REGEX_MAX (page_chunks); ответ в PAGES_MAX_ROWS строк мог быть
        обрезан и не принимается (too_many_rows). generative: то же по ответам ИИ (scope=generativeAi, Issue #2036);
        позиция в строке значит, что пришли общие числа поиска, и ответ не принимается (unavailable)."""
        if not valid_site_url(site_url):
            raise ApiError("bad_id")
        if (not isinstance(patterns, list | tuple) or not 1 <= len(patterns) <= PAGES_PER_CALL
                or any(not isinstance(p, str) or not p.startswith("^") or not p.endswith("$") for p in patterns)):
            raise ApiError("bad_id")
        expression = "|".join(patterns)
        if len(expression) > PAGES_REGEX_MAX:
            raise ApiError("bad_id")
        url = GSC_QUERY % urllib.parse.quote(site_url, safe="")
        body = {"startDate": start, "endDate": end, "dataState": "final", "dimensions": ["page"],
                "rowLimit": PAGES_MAX_ROWS, "dimensionFilterGroups": [{"groupType": "and", "filters": [
                    {"dimension": "page", "operator": "includingRegex", "expression": expression}]}]}
        if generative:
            body["scope"] = GENERATIVE_SCOPE
        data = self.request("POST", url, self._auth(token), body)
        rows = data.get("rows") or []
        if not isinstance(rows, list):
            raise ApiError("unavailable")
        if len(rows) >= PAGES_MAX_ROWS:
            raise ApiError("too_many_rows")
        out = []
        try:
            for r in rows:
                page = r["keys"][0]
                shows, clicks = int(r["impressions"]), int(r["clicks"])
                if (not isinstance(page, str) or shows < 0 or clicks < 0
                        or generative and r.get("position") is not None):
                    raise ApiError("unavailable")
                out.append((page, shows, clicks))
        except (KeyError, TypeError, ValueError, IndexError, OverflowError):
            raise ApiError("unavailable") from None
        return out

    def gsc_all_pages(self, token, site_url, start, end, check=None):
        """Показы, клики и средняя позиция ВСЕХ страниц сайта за start..end: разрез dimensions=["page"] без фильтра
        (проверка страниц, решение 1344). Поисковых фраз нет. Возвращает (строки, полный ли список): строка это
        (адрес, показы, клики, позиция), страницы без показов Google не присылает. Больше ALL_PAGES_CALLS ответов не
        читаем: список тогда неполный, и отсутствие адреса в нем не ноль показов. check: проверка времени клиента перед
        каждым ответом (collect_budget), бросает свое исключение."""
        if not valid_site_url(site_url):
            raise ApiError("bad_id")
        url = GSC_QUERY % urllib.parse.quote(site_url, safe="")
        out = []
        for call in range(ALL_PAGES_CALLS):
            if check is not None:
                check()
            body = {"startDate": start, "endDate": end, "dataState": "final", "dimensions": ["page"],
                    "rowLimit": PAGES_MAX_ROWS, "startRow": call * PAGES_MAX_ROWS}
            rows = self.request("POST", url, self._auth(token), body).get("rows") or []
            if not isinstance(rows, list) or len(rows) > PAGES_MAX_ROWS:
                raise ApiError("unavailable")
            try:
                for r in rows:
                    page = r["keys"][0]
                    if not isinstance(page, str):
                        raise ApiError("unavailable")
                    n = gsc_row(r, generative=False)
                    out.append((page, n["impressions"], n["clicks"], n["avg_position"]))
            except (KeyError, TypeError, ValueError, IndexError, AttributeError, OverflowError):
                raise ApiError("unavailable") from None
            if len(rows) < PAGES_MAX_ROWS:
                return out, True
        return out, False

    def gsc_inspect(self, token, site_url, page_url):
        """Состояние одного адреса в индексе Google (URL Inspection, решение 1344): что Google знает о странице, а не
        живая проверка. Только чтение: переобход этим вызовом не запрашивается. Ответ на английском (languageCode),
        чтобы текст состояния не зависел от языка аккаунта. Возвращает строки verdict, coverage, fetch, robots,
        last_crawl, google_canonical, user_canonical (чего Google не прислал: None). Ответ без indexStatusResult
        непонятен (unavailable). Адрес вне сайта Search Console Google отклоняет кодом 400: ApiError.status 400."""
        if not valid_site_url(site_url) or not isinstance(page_url, str) or not _INSPECT_URL.fullmatch(page_url):
            raise ApiError("bad_id")
        data = self.request("POST", GSC_INSPECT, self._auth(token),
                            {"inspectionUrl": page_url, "siteUrl": site_url, "languageCode": "en-US"})
        result = data.get("inspectionResult")
        status = result.get("indexStatusResult") if isinstance(result, dict) else None
        if not isinstance(status, dict) or not isinstance(status.get("coverageState"), str):
            raise ApiError("unavailable")

        def field(name, limit):
            value = status.get(name)
            return value.replace("\x00", "")[:limit] if isinstance(value, str) and value else None

        return {"verdict": field("verdict", 32), "coverage": field("coverageState", 160),
                "fetch": field("pageFetchState", 40), "robots": field("robotsTxtState", 40),
                "last_crawl": field("lastCrawlTime", 40), "google_canonical": field("googleCanonical", 2048),
                "user_canonical": field("userCanonical", 2048)}

    def ga4_daily(self, token, property_id, start, end, *, domain=None):
        """Сеансы и пользователи GA4 по дням start..end (YYYY-MM-DD): runReport с измерением date (Issue #643).
        Возвращает {"YYYY-MM-DD": {"sessions", "users"}}; день без строки в ответе отсутствует (нулем не считается).
        Пользователи одного дня не складываются в пользователей периода: это делает вызывающий (не суммирует)."""
        if not valid_property(property_id):
            raise ApiError("bad_id")
        body = {"dateRanges": [{"startDate": start, "endDate": end}], "dimensions": [{"name": "date"}],
                "metrics": [{"name": "sessions"}, {"name": "totalUsers"}], "limit": DAILY_MAX_ROWS}
        if domain:
            body["dimensionFilter"] = {"filter": {"fieldName": "hostName", "inListFilter": {
                "values": [domain, "www." + domain], "caseSensitive": False}}}
        data = self.request("POST", GA_REPORT % property_id, self._auth(token), body)
        rows = data.get("rows") or []
        if not isinstance(rows, list) or len(rows) > DAILY_MAX_ROWS:
            raise ApiError("unavailable")
        out = {}
        try:
            for r in rows:
                raw = r["dimensionValues"][0]["value"]
                if not (isinstance(raw, str) and re.fullmatch(r"[0-9]{8}", raw)):
                    raise ApiError("unavailable")
                day = "%s-%s-%s" % (raw[:4], raw[4:6], raw[6:])
                if not start <= day <= end or day in out:
                    raise ApiError("unavailable")
                values = [int(v["value"]) for v in r["metricValues"][:2]]
                if len(values) != 2 or min(values) < 0:
                    raise ApiError("unavailable")
                out[day] = {"sessions": values[0], "users": values[1]}
        except (KeyError, TypeError, ValueError, IndexError, AttributeError):
            raise ApiError("unavailable") from None
        return out

    def ga4_totals(self, token, property_id, start, end, *, domain=None):
        """Сеансы и пользователи GA4 за даты start..end. Нет строк = None («нет данных»)."""
        if not valid_property(property_id):
            raise ApiError("bad_id")
        body = {"dateRanges": [{"startDate": start, "endDate": end}],
                "metrics": [{"name": "sessions"}, {"name": "totalUsers"}]}
        if domain:
            body["dimensionFilter"] = {"filter": {"fieldName": "hostName", "inListFilter": {
                "values": [domain, "www." + domain], "caseSensitive": False}}}
        data = self.request("POST", GA_REPORT % property_id, self._auth(token), body)
        rows = data.get("rows")
        if not rows:
            return None
        try:
            values = [int(v["value"]) for v in rows[0]["metricValues"][:2]]
            return {"sessions": values[0], "users": values[1]}
        except (KeyError, TypeError, ValueError, IndexError):
            raise ApiError("unavailable") from None


def get_google_api() -> GoogleApi:
    return GoogleApi()
