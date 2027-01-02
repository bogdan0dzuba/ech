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

# field=mirrors: зеркала счетчика (mirrors2 у новых счетчиков, mirrors у старых); по документации, живьем не проверено.
# Если запрос с параметром не удался (кроме отказа токена), он повторяется один раз без него: зеркал не будет
METRIKA_COUNTERS = "https://api-metrika.yandex.net/management/v1/counters?per_page=100&field=mirrors"
METRIKA_COUNTERS_PLAIN = "https://api-metrika.yandex.net/management/v1/counters?per_page=100"
METRIKA_PING = "https://api-metrika.yandex.net/management/v1/counters?per_page=1"
METRIKA_CREATE = "https://api-metrika.yandex.net/management/v1/counters"
METRIKA_COUNTER = "https://api-metrika.yandex.net/management/v1/counter/%d"
# настройка контентной аналитики приходит только по запросу поля (проверено живым ответом 02.01.2027)
METRIKA_COUNTER_READING = METRIKA_COUNTER + "?field=publisher_options"
METRIKA_COUNTER_FULL = METRIKA_COUNTER + "?field=publisher_options,mirrors,goals,filters,operations"
METRIKA_GOALS = "https://api-metrika.yandex.net/management/v1/counter/%d/goals"
METRIKA_STAT = "https://api-metrika.yandex.net/stat/v1/data"
METRIKA_MAX_VALUE = 10**15  # больше этого число отчета не принимается (предел site_health 10**12 с запасом)
METRIKA_NO_ROBOTS = "ym:s:isRobot=='No'"  # визиты людей (Issue #606, B5.26)
# переходы с наших постов в соцсетях (метку ставит publishing/marker.article_link); имя группировки по справочнику
# Метрики, на живом счетчике не проверено: отказ придет кодом
METRIKA_OUR_POSTS = METRIKA_NO_ROBOTS + " AND ym:s:UTMCampaign=='echo'"
METRIKA_FILTERS = frozenset({METRIKA_NO_ROBOTS, METRIKA_OUR_POSTS})
METRIKA_DAILY_LIMIT = 400  # строк (дней) в одном отчете по дням: догрузка просит не больше metric_days.DAYS_MAX
METRIKA_MAX_METRICS = 20  # показателей в одном запросе отчета (по памяти о документации, не проверено)
# группировки отчета, которые мы просим (Issue #613): дата визита, источник визита по последнему переходу, адрес
# ссылающейся страницы. Имена взяты из движка кейса Лиды (docs/LIDA-ANALYTICS-CASE.md), где отчеты с ними шли на
# живом счетчике; другие группировки не принимаются (bad_dimension). Имя сайта и путь страницы входа без параметров
# запроса (`ym:s:startURLDomain`, `ym:s:startURLPath`, решение 872): имена по справочнику Метрики, на живом счетчике
# не проверены; отказ Метрики придет сбоем, а не числами
METRIKA_DIMENSIONS = ("ym:s:date", "ym:s:lastTrafficSource", "ym:s:referer", "ym:s:startURLDomain",
                      "ym:s:startURLPath", "ym:s:startURL", "ym:s:UTMSource",
                      "ym:s:lastSearchEngineRoot", "ym:s:lastUTMSource")
# отчет по просмотрам (хитам, решение 1042): имя сайта и путь просмотренной страницы, показатель просмотры.
# Имена по справочнику Метрики (группировки ym:pv:URLDomain, ym:pv:URLPath, показатель ym:pv:pageviews), на живом
# счетчике не проверены: отказ придет кодом. Группировки и показатели визитов (ym:s:) и просмотров не смешиваются,
# фильтр отчету просмотров не передается
METRIKA_PV_DIMENSIONS = ("ym:pv:URLDomain", "ym:pv:URLPath")
METRIKA_PV_METRICS = ("ym:pv:pageviews",)
METRIKA_TABLE_LIMIT = 10_000  # строк на страницу отчета (предел Метрики по движку кейса Лиды)
METRIKA_DIM_MAX = 2048  # длиннее значение группировки обрезается: это адрес страницы, а не данные посетителя
# вклад статей (Issue #604): визиты людей из поиска (последний переход organic, без роботов) по странице входа. Имена
# по справочнику Метрики (примеры yandex.com/dev/metrika: trafficSource=='organic' AND isRobot=='No'), на живом
# счетчике НЕ проверены: отказ Метрики придет кодом ошибки, чисел тогда нет
METRIKA_ORGANIC = METRIKA_NO_ROBOTS + " AND ym:s:lastTrafficSource=='organic'"
METRIKA_LANDING_DIMENSION = "ym:s:startURL"
# та же страница входа без параметров запроса: Яндекс дописывает к каждому переходу свою метку (ysclid), и с полным
# адресом почти каждый визит это отдельная строка, а строки по малому числу людей Метрика не отдает
METRIKA_LANDING_PATH = "ym:s:startURLDomain,ym:s:startURLPath"
METRIKA_LANDING_LIMIT = 10_000  # строк на страницу отчета
METRIKA_URL_MAX = 2048  # длиннее адрес страницы входа обрезается
# чтение статей (Issue #858, решение по PR): контентная аналитика Метрики по адресу материала. Имена по справочнику
# Метрики и исследованию 18.12.2026 (раздел 4), на живом счетчике НЕ подтверждены (пробы #857 еще не запускались на
# Лиде): отказ Метрики придет кодом ошибки, чисел тогда нет. Замкнутый набор: другие показатели и группировки не
# принимаются (bad_metric), данных посетителей и поисковых фраз здесь нет
METRIKA_READING_DIMENSION = "ym:s:publisherArticleURL"
METRIKA_READING_METRICS = frozenset({
    "ym:s:publisherviews",  # V: просмотры материала
    "ym:s:publisherViewsFullScroll",  # S: просмотры с прокруткой до конца
    "ym:s:publisherViewsFullRead",  # R: просмотры с дочтением по алгоритму Метрики
    "ym:s:sumPublisherArticleInvolvedTimeSeconds",  # сумма секунд активности (складывается по непересекающимся неделям)
    "ym:s:publisherusers",  # посетители материала (по неделям не складываются)
    "ym:s:publisherArticleUsersRecircled",  # посетители, перешедшие к другому материалу (по неделям не складываются)
})
METRIKA_READING_HOST_RE = re.compile(r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?")
WEBMASTER_USER = "https://api.webmaster.yandex.net/v4/user"
WEBMASTER_HOSTS = "https://api.webmaster.yandex.net/v4/user/%s/hosts"
WEBMASTER_VERIFICATION = "https://api.webmaster.yandex.net/v4/user/%s/hosts/%s/verification"
WEBMASTER_HOST = "https://api.webmaster.yandex.net/v4/user/%s/hosts/%s/%s"
MAX_ITEMS = 100
MAX_MIRRORS = 20  # зеркал одного счетчика, которые мы читаем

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

SITEMAP_LISTS = ("user-added-sitemaps", "sitemaps")
SITEMAP_ID_RE = re.compile(r"[A-Za-z0-9._:-]{1,128}")
DAY_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}(?:$|[T ,])")
SEARCH_INDICATORS = ("TOTAL_SHOWS", "TOTAL_CLICKS", "AVG_SHOW_POSITION")
DIAG_SEVERITIES = ("FATAL", "CRITICAL", "POSSIBLE_PROBLEM", "RECOMMENDATION")
HISTORY_MAX_VALUE = 10**12  # больше за день ни в одной истории Вебмастера быть не может: это уже непонятный ответ
POPULAR_LIMIT = 500  # популярных запросов за один вызов (справочник Вебмастера: limit 1-500); больше не просим
IN_SEARCH_PAGE = 100  # адресов в одном запросе выборки
IN_SEARCH_MAX_PAGES = 30  # предел вызовов за прогон: больше 3000 адресов в поиске = «полного списка нет»
MAX_URL_LEN = 2048
# мониторинг запросов по адресам (Issue #608, решение 154, docs/research/yandex-query-analytics-2026-12.md)
QA_PAGE = 100  # адресов в одном ответе: 500 адресов по 14 дней дают ответ больше MAX_BODY
QA_MAX_PAGES = 30  # больше 3000 адресов с показами за две недели: «полного списка нет»
QA_FIELDS = {"IMPRESSIONS": "impressions", "CLICKS": "clicks", "POSITION": "position"}  # остальные поля не берем
QA_KNOWN = frozenset((*QA_FIELDS, "CTR", "DEMAND"))  # известные поля ответа; незнакомое поле пропускается
QA_LOCATION = "WEB_LOCATION"  # только веб-выдача; 400 = bad_request без повтора: числа другого охвата не смешиваем
MAX_SITEMAP_URL = 500
# подробности Вебмастера (Issue #973): коды проблем, события страниц, внешние ссылки
PROBLEM_CODE_RE = re.compile(r"[A-Z0-9_]{1,64}")  # код проблемы диагностики: иной не принимается, считается bad_codes
PROBLEM_SEVERITY_RE = re.compile(r"[A-Z_]{1,32}")
PROBLEM_STATES = ("PRESENT", "ABSENT", "UNDEFINED")
MAX_PROBLEMS = 300  # кодов проблем в одном ответе (в справочнике около 40); лишнее считается в bad_codes
EVENT_NAME_RE = re.compile(r"[A-Z_]{1,40}")  # event и excluded_url_status; неизвестный будущий код сохраняется кодом
WM_PAGE = 100  # строк на страницу образцов (справочник: limit 1-100)
WM_TITLE_MAX = 300
LINKS_HISTORY_MAX = 400  # точек истории внешних ссылок (самые поздние)
LINKS_VALUE_RE = re.compile(r"[0-9]{1,15}")


def _count(value):
    """Неотрицательное целое из ответа Яндекса; иначе None («нет данных»). bool и дробные не принимаются."""
    if isinstance(value, bool) or not isinstance(value, int | float) or isinstance(value, float) and (
            not math.isfinite(value) or value != int(value)):
        return None
    return int(value) if value >= 0 else None


def _sitemap_address(value):
    return _page_address(value, MAX_SITEMAP_URL)


def _page_address(value, limit=MAX_URL_LEN):
    """Адрес для тела запроса: http(s), без логина, пробелов и фрагмента."""
    if not isinstance(value, str) or not value or len(value) > limit or any(c.isspace() or ord(c) < 32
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


def clean_text(value, limit: int):
    """Текст из ответа Яндекса для базы: управляющие символы (в том числе NUL, он роняет запись в PostgreSQL) и
    суррогаты убраны, пробелы схлопнуты, не длиннее limit. Не строка или пусто: None."""
    if not isinstance(value, str):
        return None
    cleaned = "".join(ch for ch in value if ch.isprintable() or ch.isspace())
    cleaned = " ".join(cleaned.encode("utf-8", "ignore").decode("utf-8").split())[:limit]
    return cleaned or None


def wm_address(value):
    """Адрес из ответа Вебмастера для хранения: http(s), не длиннее MAX_URL_LEN, без пробелов и управляющих символов.
    Иначе None. Адрес только показывается: его никогда не запрашивают (сторонние сайты из ссылок не обходятся)."""
    if not isinstance(value, str) or not 0 < len(value) <= MAX_URL_LEN:
        return None
    if any(c.isspace() or not c.isprintable() for c in value):
        return None
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:  # одинокий суррогат из JSON
        return None
    return value if value.lower().startswith(("http://", "https://")) else None


def wm_date(value):
    """Дата и время из ответа Вебмастера в виде ISO 8601 или None."""
    if not isinstance(value, str) or not 8 <= len(value) <= 40:
        return None
    try:
        return datetime.fromisoformat(value).isoformat()
    except ValueError:
        return None


def _problem_row(code, item):
    """Строка проблемы диагностики или None (код не по форме: пропускается, вызывающий считает bad_codes)."""
    if not isinstance(code, str) or not PROBLEM_CODE_RE.fullmatch(code) or not isinstance(item, dict):
        return None
    severity, state = item.get("severity"), item.get("state")
    return {"code": code,
            "severity": severity if isinstance(severity, str) and PROBLEM_SEVERITY_RE.fullmatch(severity) else None,
            "state": state if state in PROBLEM_STATES else None,
            "last_state_update": wm_date(item.get("last_state_update"))}


def _event_row(item):
    """Строка события страницы (search-urls/events/samples) или None (не по форме)."""
    if not isinstance(item, dict):
        return None
    url, event = wm_address(item.get("url")), item.get("event")
    if url is None or not isinstance(event, str) or not EVENT_NAME_RE.fullmatch(event):
        return None
    status, http = item.get("excluded_url_status"), item.get("bad_http_status")
    return {"url": url, "title": clean_text(item.get("title"), WM_TITLE_MAX),
            "event_date": wm_date(item.get("event_date")), "last_access": wm_date(item.get("last_access")),
            "event": event,
            "excluded_url_status": status if isinstance(status, str) and EVENT_NAME_RE.fullmatch(status) else None,
            "bad_http_status": http if isinstance(http, int) and not isinstance(http, bool) and 100 <= http <= 599
            else None, "target_url": wm_address(item.get("target_url"))}


def _link_row(item):
    """Строка образца внешней ссылки (links/external/samples) или None: адрес назначения обязателен. source_url чужой
    сайт: хранится, только если http(s) и не длиннее MAX_URL_LEN, иначе None; никогда не запрашивается."""
    if not isinstance(item, dict):
        return None
    destination = wm_address(item.get("destination_url"))
    if destination is None:
        return None
    return {"source_url": wm_address(item.get("source_url")), "destination_url": destination,
            "discovery_date": wm_date(item.get("discovery_date")),
            "source_last_access_date": wm_date(item.get("source_last_access_date"))}


class ApiError(RuntimeError):
    """code: token_rejected (401, 403: токен отозван или нет прав), unavailable (остальное). Без тел ответов.
    retry_after: секунд до повтора, только у rate_limited.
    detail: закрытая подробность для диагностики, без тел ответов и значений; None, если подробности нет. Виды:
    у Метрики http_bad_request, http_other, shape (Issue #759); у отказа 403 вызова Вебмастера (forbidden) метка кода
    ошибки Яндекса из белого списка, строчными буквами и «_» до 24 знаков (access_forbidden, nocode без кода, у вызова
    номера пользователя приставка u_; Issue #758). Сборщик Вебмастера выводит любую подробность такого вида счетчиком
    в итог (ClientRun._detail). Другой вид (решение 805, раздел (6)): у unavailable из ответа 5xx вызова с записью
    (_http_call) http_<статус>; в цифрах, поэтому шаблон [a-z_] сборщика и список DETAILS разреза источников его не
    пропускают, читает только проба методов Вебмастера (webmaster_probe).
    Еще один вид: у bad_response вклада статей причина из списка WHY (article_contribution): числа отчета не сошлись,
    goals значит непонятный ответ о целях.
    status и error_code: HTTP-статус ответа и код ошибки Яндекса из белого списка (у 5xx любого вызова через _http_call,
    у отправки Sitemap и чтения списков карт); сборщик выводит их в итог, иначе отказ Яндекса не
    отличить от «Яндекс не отвечает»."""

    def __init__(self, code, retry_after=None, detail=None, status=None):
        super().__init__(code)
        self.code = code
        self.retry_after = retry_after
        self.detail = detail
        self.status = status
        self.error_code = None


def _metrika_numbers(values, count: int) -> list:
    """Показатели строки отчета: ровно count чисел или None; иное (строка, bool, бесконечность, за пределами
    METRIKA_MAX_VALUE, другое количество) это ValueError, вызывающий превращает его в bad_response."""
    if not isinstance(values, list) or len(values) != count:
        raise ValueError("metrics")
    for v in values:
        if v is not None and (isinstance(v, bool) or not isinstance(v, int | float)
                              or (isinstance(v, float) and not math.isfinite(v)) or abs(v) > METRIKA_MAX_VALUE):
            raise ValueError("metric")
    return list(values)


def _metrika_dim(value) -> dict:
    """Значение группировки: {"id", "name"}, каждое строка (не длиннее METRIKA_DIM_MAX) или None."""
    if not isinstance(value, dict):
        raise TypeError("dimension")
    out = {}
    for key in ("id", "name"):
        v = value.get(key)
        if isinstance(v, bool) or (v is not None and not isinstance(v, str | int)):
            raise TypeError(key)
        out[key] = None if v is None else str(v)[:METRIKA_DIM_MAX]
    return out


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


def _goal_targets(goal: dict) -> list[str]:
    """Условия цели Метрики строками «тип:значение» по порядку; непонятное условие пропускается."""
    found = goal.get("conditions")
    return sorted("%s:%s" % (c.get("type") or "", c.get("url") or "")
                  for c in (found if isinstance(found, list) else []) if isinstance(c, dict))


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
    try:
        parsed = json.loads(raw) if raw else {}
    except ValueError:
        parsed = {}
    if status == 429:
        limited = ApiError("rate_limited", _retry_after(raw, retry_header))
        limited.error_code = _error_code(parsed)  # QUOTA_EXCEEDED: кончился дневной предел одного метода
        raise limited
    if status >= 500:  # статус в подробности только для пробы методов Вебмастера (webmaster_probe), без тела
        failure = ApiError("unavailable", detail="http_%d" % status if status < 600 else None, status=status)
        failure.error_code = _error_code(parsed)  # код из белого списка: по нему видно, что не так с запросом
        raise failure
    return status, parsed if isinstance(parsed, dict) else {}


def _error_code(data):
    """Короткий код ошибки Вебмастера (HOST_ALREADY_ADDED и т. п.), только из белого списка символов."""
    raw = data.get("error_code") if isinstance(data, dict) else None
    return raw if isinstance(raw, str) and _ERROR_CODE_RE.fullmatch(raw) else None


# 404 Вебмастера «данных по сайту еще нет» -> код ApiError
_WM_NOT_READY = {"HOST_NOT_LOADED": "not_loaded", "HOST_NOT_INDEXED": "not_indexed"}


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


def _forbidden_detail(status, code, prefix=""):
    """Метка отказа для диагностики (ApiError.detail): только у 403, код Яндекса уже прошел белый список _error_code."""
    if status != 403:
        return None
    label = (prefix + (code or "NOCODE").lower())[:24]
    return label if re.fullmatch(r"[a-z_]{1,24}", label) else prefix + "other"


def host_of(url):
    """Имя сайта без схемы, пути и www: для сравнения счетчика и сайта."""
    value = (url or "").strip().lower()
    if "//" not in value:
        value = "//" + value
    try:
        host = urllib.parse.urlsplit(value).hostname or ""
    except ValueError:  # например «http://[x»: не адрес, сравнивать нечего
        return ""
    host = host[4:] if host.startswith("www.") else host
    try:
        return host.encode("idna").decode()  # окна.рф и xn--... сравниваются как один сайт
    except UnicodeError:
        return host


def _mirrors(counter):
    """Адреса зеркал счетчика: mirrors2 (элементы {"site": "имя"}) и mirrors (старое поле: список строк или список
    объектов {"site": "имя"}); непонятное пропускается."""
    out = []
    for key in ("mirrors2", "mirrors"):
        items = counter.get(key)
        for m in items if isinstance(items, list) else ():
            site = m.get("site") if isinstance(m, dict) else (m if key == "mirrors" else None)  # строки: старое поле
            if isinstance(site, str) and site and len(out) < MAX_MIRRORS:
                out.append(site[:255])
    return out


class YandexApi:
    def __init__(self, get=_http_get, request=_http_call):
        self.get = get
        self.request = request
        self._uids = {}  # номер пользователя Вебмастера по токену; объект живет один запрос кабинета

    def _auth(self, token):
        return {"Authorization": "OAuth " + token}

    def metrika_counters(self, token):
        try:
            data = self.get(METRIKA_COUNTERS, self._auth(token))
        except ApiError as e:
            if e.code == "token_rejected":
                raise
            data = self.get(METRIKA_COUNTERS_PLAIN, self._auth(token))
        out = []
        try:
            for c in data["counters"][:MAX_ITEMS]:
                site = (c.get("site2") or {}).get("site") or c.get("site") or ""
                out.append({"id": int(c["id"]), "name": str(c.get("name") or "")[:200], "site": str(site)[:255],
                            "mirrors": _mirrors(c)})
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

    def metrika_create_counter(self, token, site_url, name):
        """POST /management/v1/counters, право metrika:write: счетчик на имя сайта, Вебвизор выключен. Возвращает номер.

        Формат тела по документации Яндекса, живьем НЕ проверен (Issue #1207). Повтор создает второй счетчик, поэтому
        вызывающий пишет операцию в журнал до вызова, а при unavailable и bad_response сверяет список, не повторяя.
        ApiError: forbidden (нет права), rejected (Яндекс не принял запрос, счетчика нет), rate_limited (не выполнен),
        token_rejected, unavailable и bad_response (исход неизвестен)."""
        host = host_of(site_url)
        if not host:
            raise ApiError("bad_url")
        body = {"counter": {"name": (clean_text(name, 100) or host), "site2": {"site": host},
                            "code_options": {"async": 1, "visor": 0, "clickmap": 1}}}
        status, data = self._write_call("POST", METRIKA_CREATE, token, body)
        if status == 403:
            raise ApiError("forbidden")
        if not 200 <= status < 300:
            raise ApiError("rejected")
        try:
            return _positive_id(data["counter"]["id"])
        except (KeyError, TypeError, ValueError):
            raise ApiError("bad_response") from None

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
        known = {401: "token_rejected", 403: "token_rejected", 404: "not_found"}.get(status)
        if known is not None:
            raise ApiError(known)
        # 400 (Метрика не приняла сам запрос) и прочие 4xx различаются только в диагностике (Issue #759)
        raise ApiError("bad_response", detail="http_bad_request" if status == 400 else "http_other")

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
        """GET /management/v1/counter/{id}/goals: список {"id", "name", "type", "source", "status", "targets"}. Пустой
        список (целей нет) это {"goals": []}; ответ без ключа goals считается непонятным (bad_response), а не «целей
        нет». source: auto (цель завела сама Метрика) или user; targets: условия цели строками «тип:значение»."""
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
                     "type": str(g.get("type") or "")[:40], "source": str(g.get("goal_source") or "")[:20],
                     "status": str(g.get("status") or "")[:20], "targets": _goal_targets(g)} for g in goals]
        except (KeyError, TypeError, ValueError, AttributeError):
            raise ApiError("bad_response") from None

    def metrika_create_goal(self, token, counter_id, goal):
        """POST /management/v1/counter/{id}/goals, право metrika:write: новая цель {"name", "type", "conditions"}.
        Возвращает ее номер. Повтор создает вторую такую же, поэтому вызывающий пишет операцию в журнал до вызова
        (counter_goals). Ошибки как у metrika_create_counter."""
        status, data = self._write_call("POST", METRIKA_GOALS % _positive_id(counter_id), token, {"goal": goal})
        self._metrika_written(status)
        try:
            return _positive_id(data["goal"]["id"])
        except (KeyError, TypeError, ValueError):
            raise ApiError("bad_response") from None

    def metrika_totals(self, token, counter_id, metrics, date_from, date_to, filters=None):
        """GET /stat/v1/data без группировок: итоги за даты date_from..date_to включительно (date, день по часовому
        поясу счетчика). metrics: ym:s:visits и ym:s:goal<номер>reaches, до METRIKA_MAX_METRICS. Возвращает
        {"values": [число или None по каждому показателю], "sampled": bool}. None = Метрика числа не дала (нет
        данных), ноль из этого не делается. accuracy=full просит данные без выборки. filters: None или METRIKA_NO_ROBOTS
        (визиты без роботов; другие строки фильтра не принимаются, bad_filter: фильтр из чужих данных не строим).
        Название измерения по справочнику Метрики, на живом счетчике не проверено: отказ Метрики приходит как
        bad_response, и вызывающий не выдает такое число за известное."""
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
        if filters is not None and filters not in METRIKA_FILTERS:
            raise ApiError("bad_filter")
        params = {"ids": cid, "metrics": ",".join(metrics), "date1": date_from.isoformat(),
                  "date2": date_to.isoformat(), "accuracy": "full"}
        if filters is not None:
            params["filters"] = filters
        query = urllib.parse.urlencode(params)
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

    def metrika_table(self, token, counter_id, dimensions, metrics, date_from, date_to, filters=None, offset=1,
                      limit=METRIKA_TABLE_LIMIT, include_undefined=True, sort: bool | str = False):
        """GET /stat/v1/data с группировками: одна страница строк отчета (Issue #613, разрезы по источнику визита).
        dimensions: только из METRIKA_DIMENSIONS (дата визита, источник визита по последнему переходу, адрес
        ссылающейся страницы; имена из движка кейса Лиды, где они отработали на живом счетчике, формат id источника
        по справочнику, не проверен); metrics и filters как у metrika_totals; offset с 1, limit до METRIKA_TABLE_LIMIT.
        Отчет по просмотрам: только METRIKA_PV_DIMENSIONS и METRIKA_PV_METRICS, без фильтра, sort "pageviews" или
        False (решение 1042).
        Возвращает {"rows": [{"dims": [{"id", "name"} по каждой группировке], "values": [...]}], "total_rows",
        "totals", "sampled"}; id и name это строка или None (визит без ссылающейся страницы). Строка, у которой число
        показателей или группировок не то, и число вне границ это bad_response: частичного отчета не отдаем."""
        try:
            cid = _positive_id(counter_id)
        except ValueError:
            raise ApiError("bad_counter") from None
        views = isinstance(dimensions, list | tuple) and any(d in METRIKA_PV_DIMENSIONS for d in dimensions)
        allowed = METRIKA_PV_DIMENSIONS if views else METRIKA_DIMENSIONS
        if (not isinstance(dimensions, list | tuple) or not 1 <= len(dimensions) <= len(allowed)
                or len(set(dimensions)) != len(dimensions) or any(d not in allowed for d in dimensions)):
            raise ApiError("bad_dimension")
        if (not isinstance(metrics, list | tuple) or not 1 <= len(metrics) <= METRIKA_MAX_METRICS
                or any(not isinstance(m, str) for m in metrics)
                or any((m not in METRIKA_PV_METRICS) if views else not METRIKA_METRIC_RE.fullmatch(m)
                       for m in metrics)):
            raise ApiError("bad_metric")
        if (views and (filters is not None or sort not in (False, "pageviews"))) or (not views and sort == "pageviews"):
            raise ApiError("bad_filter")
        for day in (date_from, date_to):
            if not isinstance(day, date) or isinstance(day, datetime):
                raise ApiError("bad_period")
        if date_from > date_to:
            raise ApiError("bad_period")
        if filters is not None and filters not in METRIKA_FILTERS:
            raise ApiError("bad_filter")
        for n, high in ((offset, 10**9), (limit, METRIKA_TABLE_LIMIT)):
            if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= high:
                raise ApiError("bad_page")
        params = {"ids": cid, "dimensions": ",".join(dimensions), "metrics": ",".join(metrics),
                  "date1": date_from.isoformat(), "date2": date_to.isoformat(), "accuracy": "full",
                  "offset": offset, "limit": limit}
        if include_undefined:
            # по справочнику API отчетов Метрики параметр включает строки с неопределенным значением ПЕРВОЙ группировки
            # (визит без ссылающейся страницы: ее вызывающий ставит первой). У Лиды и Echo AI он расхождение сумм не
            # вылечил (решение 788), поэтому сбор не полагается на него и берет такие визиты остатком основы; параметр
            # оставлен, он безвреден
            params["include_undefined"] = "true"
        if sort == "pageviews":
            params["sort"] = ",".join(["-ym:pv:pageviews", *dimensions])  # по убыванию просмотров
        elif sort == "visits":
            # по убыванию визитов, при равенстве по группировкам: при обрезке отчета остаются строки с большими числами,
            # порядок между страницами не плавает (offset)
            params["sort"] = ",".join(["-ym:s:visits", *dimensions])
        elif sort:
            params["sort"] = ",".join(dimensions)  # порядок строк между страницами не плавает (offset)
        if filters is not None:
            params["filters"] = filters
        data = self._metrika_read(token, METRIKA_STAT + "?" + urllib.parse.urlencode(params))
        try:
            raw_rows, total = data["data"], data.get("total_rows")
            if not isinstance(raw_rows, list) or len(raw_rows) > limit:
                raise TypeError("data")
            if isinstance(total, bool) or not isinstance(total, int) or not 0 <= total <= 10**9:
                raise TypeError("total_rows")
            totals = data.get("totals")
            if totals is not None:
                totals = _metrika_numbers(totals, len(metrics))
            rows = []
            for r in raw_rows:
                dims = r["dimensions"]
                if not isinstance(dims, list) or len(dims) != len(dimensions):
                    raise TypeError("dimensions")
                rows.append({"dims": [_metrika_dim(d) for d in dims],
                             "values": _metrika_numbers(r["metrics"], len(metrics))})
        except (KeyError, TypeError, ValueError, AttributeError):
            raise ApiError("bad_response", detail="shape") from None  # форма ответа не та (Issue #759)
        return {"rows": rows, "total_rows": total, "totals": totals, "sampled": data.get("sampled") is True}

    def metrika_daily(self, token, counter_id, metrics, date_from, date_to, filters=None):
        """GET /stat/v1/data с группировкой ym:s:date: те же показатели, что у metrika_totals, по дням
        date_from..date_to (догрузка и числа одного дня, Issue #643). Возвращает
        {"days": {"YYYY-MM-DD": [число или None по каждому показателю]}, "sampled": bool}. Дня без визитов Метрика
        строкой не присылает (по справочнику, не проверено): такого дня в ответе нет, и вызывающий нулем его не
        считает. Проверки аргументов те же, что у metrika_totals; строк не больше METRIKA_DAILY_LIMIT (диапазон
        длиннее отклоняется до запроса, bad_period)."""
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
        if date_from > date_to or (date_to - date_from).days + 1 > METRIKA_DAILY_LIMIT:
            raise ApiError("bad_period")
        if filters is not None and filters not in METRIKA_FILTERS:
            raise ApiError("bad_filter")
        params = {"ids": cid, "metrics": ",".join(metrics), "dimensions": "ym:s:date", "date1": date_from.isoformat(),
                  "date2": date_to.isoformat(), "accuracy": "full", "limit": METRIKA_DAILY_LIMIT, "sort": "ym:s:date"}
        if filters is not None:
            params["filters"] = filters
        data = self._metrika_read(token, METRIKA_STAT + "?" + urllib.parse.urlencode(params))
        rows = data.get("data")
        if not isinstance(rows, list) or len(rows) > METRIKA_DAILY_LIMIT:
            raise ApiError("bad_response")
        days = {}
        for row in rows:
            try:
                name = row["dimensions"][0]["name"]
                values = row["metrics"]
            except (KeyError, TypeError, IndexError):
                raise ApiError("bad_response") from None
            if not (isinstance(name, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", name)) \
                    or not date_from.isoformat() <= name <= date_to.isoformat() or name in days \
                    or not isinstance(values, list) or len(values) != len(metrics):
                raise ApiError("bad_response")
            for v in values:
                if v is not None and (isinstance(v, bool) or not isinstance(v, int | float)
                                      or (isinstance(v, float) and not math.isfinite(v))
                                      or abs(v) > METRIKA_MAX_VALUE):
                    raise ApiError("bad_response")
            days[name] = list(values)
        return {"days": days, "sampled": data.get("sampled") is True}

    # ---- Вебмастер: Sitemap и диагностика (Issue #36, решение 117) ----------------------------------------
    def metrika_landing(self, token, counter_id, metrics, date_from, date_to, offset=1, full_url=False):
        """Визиты людей из поиска по странице входа за date_from..date_to (вклад статей, Issue #604): GET /stat/v1/data
        с группировкой METRIKA_LANDING_PATH (full_url: METRIKA_LANDING_DIMENSION, адрес с параметрами) и единственным
        фильтром METRIKA_ORGANIC (другие не принимаются: поисковых фраз и данных посетителей не читаем). metrics как у
        metrika_totals; offset с 1. Возвращает {"rows": [(адрес страницы входа или None, [числа])], "total_rows",
        "totals", "sampled", "withheld"}. withheld: признак contains_sensitive_data, Метрика вправе не показать строки
        по малому числу людей (адреса страниц входа из их числа), в totals такие визиты есть. Строка с другим числом
        показателей или число вне границ это bad_response."""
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
        if isinstance(offset, bool) or not isinstance(offset, int) or not 1 <= offset <= 10**9:
            raise ApiError("bad_page")
        dimensions = METRIKA_LANDING_DIMENSION if full_url else METRIKA_LANDING_PATH
        params = {"ids": cid, "dimensions": dimensions, "metrics": ",".join(metrics),
                  "filters": METRIKA_ORGANIC, "date1": date_from.isoformat(), "date2": date_to.isoformat(),
                  "accuracy": "full", "offset": offset, "limit": METRIKA_LANDING_LIMIT,
                  "include_undefined": "true",  # визит без адреса страницы входа тоже строка
                  "sort": dimensions}  # порядок строк между страницами не плавает (Issue #773)
        data = self._metrika_read(token, METRIKA_STAT + "?" + urllib.parse.urlencode(params))

        def numbers(values):
            if not isinstance(values, list) or len(values) != len(metrics):
                raise ValueError("metrics")
            for v in values:
                if v is not None and (isinstance(v, bool) or not isinstance(v, int | float)
                                      or (isinstance(v, float) and not math.isfinite(v))
                                      or not 0 <= v <= METRIKA_MAX_VALUE):
                    raise ValueError("metric")
            return list(values)

        try:
            raw, total = data["data"], data.get("total_rows")
            if not isinstance(raw, list) or len(raw) > METRIKA_LANDING_LIMIT:
                raise TypeError("data")
            if isinstance(total, bool) or not isinstance(total, int) or not 0 <= total <= 10**9:
                raise TypeError("total_rows")
            totals = data.get("totals")
            totals = None if totals is None else numbers(totals)
            rows = []
            for r in raw:
                dims = r["dimensions"]
                if not isinstance(dims, list) or len(dims) != (1 if full_url else 2):
                    raise TypeError("dimensions")
                names = [d.get("name") or d.get("id") for d in dims]
                if any(n is not None and not isinstance(n, str) for n in names):
                    raise TypeError("url")
                url = None if None in names or not names[0] else names[0] if full_url else \
                    "https://%s/%s" % (names[0], names[1].lstrip("/"))
                rows.append((None if url is None else url[:METRIKA_URL_MAX], numbers(r["metrics"])))
        except (KeyError, TypeError, ValueError, AttributeError):
            raise ApiError("bad_response", detail="shape") from None
        return {"rows": rows, "total_rows": total, "totals": totals, "sampled": data.get("sampled") is True,
                "withheld": data.get("contains_sensitive_data") is True}

    def metrika_counter_settings(self, token, counter_id):
        """GET /management/v1/counter/{id} с полем publisher_options: часовой пояс счетчика и признак
        «контентная аналитика включена» (Issues #858, #2193). {"tz": имя пояса или None, "publisher": True,
        False или None}. None = в ответе поля нет или оно непонятно: «не известно», а не «выключено». Номер в
        ответе должен совпасть с запрошенным."""
        try:
            cid = _positive_id(counter_id)
        except ValueError:
            raise ApiError("bad_counter") from None
        data = self._metrika_read(token, METRIKA_COUNTER_READING % cid)
        try:
            c = data["counter"]
            if _positive_id(c["id"]) != cid:
                raise ValueError("id")
        except (KeyError, TypeError, ValueError, AttributeError):
            raise ApiError("bad_response") from None
        name = c.get("time_zone_name")
        tz = name if isinstance(name, str) and re.fullmatch(r"[A-Za-z_]{2,20}/[A-Za-z_0-9+-]{2,30}", name) else None
        pub = c.get("publisher_options")
        enabled = pub.get("enabled") if isinstance(pub, dict) else None
        return {"tz": tz, "publisher": enabled if isinstance(enabled, bool) else None}

    def metrika_reading_settings(self, token, counter_id):
        """Настройка контентной аналитики и весь счетчик для сверки после записи: {"counter": ответ как есть, "on":
        True, False или None (поля нет), "schema": слово строчными или None, "options": слова разметки в написании
        Метрики}. Мимо памяти ответов AccountApi: после записи нужен свежий ответ."""
        cid = _positive_id(counter_id)
        status, data = self._write_call("GET", METRIKA_COUNTER_FULL % cid, token)
        self._metrika_written(status)
        try:
            c = data["counter"]
            if _positive_id(c["id"]) != cid:
                raise ValueError("id")
            pub = c.get("publisher_options")
            pub = pub if isinstance(pub, dict) else {}
            on, schema, options = pub.get("enabled"), pub.get("schema"), pub.get("schema_options")
        except (KeyError, TypeError, ValueError, AttributeError):
            raise ApiError("bad_response") from None
        return {"counter": c, "on": on if isinstance(on, bool) else None,
                "schema": schema.lower() if isinstance(schema, str) else None,
                "options": [o for o in options if isinstance(o, str)] if isinstance(options, list) else []}

    def metrika_update_counter(self, token, counter_id, fields):
        """PUT /management/v1/counter/{id}, право metrika:write: меняет названные поля. На живом счетчике не проверено,
        остаются ли прежними неназванные: вызывающий перечитывает счетчик (counter_reading). Ошибки как у
        metrika_create_counter; unavailable: исход неизвестен."""
        status, _ = self._write_call("PUT", METRIKA_COUNTER % _positive_id(counter_id), token, {"counter": fields})
        self._metrika_written(status)

    @staticmethod
    def _metrika_written(status):
        if not 200 <= status < 300:
            raise ApiError({403: "forbidden", 404: "not_found"}.get(status, "rejected"))

    def metrika_reading_on(self, token, counter_id, date_from, date_to):
        """Отдает ли счетчик контентную аналитику (Issue #2193): самый простой отчет, адрес материала и просмотры, без
        фильтра и сортировки. False: Метрика отвечает 400 и на него. На живых счетчиках 01.01.2027: 200 там, где
        аналитика собирается, 400 invalid_parameter там, где материалов у нее нет. Другой отказ поднимается."""
        params = {"ids": _positive_id(counter_id), "dimensions": METRIKA_READING_DIMENSION,
                  "metrics": "ym:s:publisherviews", "date1": date_from.isoformat(), "date2": date_to.isoformat(),
                  "accuracy": "full", "limit": 1}
        try:
            self._metrika_read(token, METRIKA_STAT + "?" + urllib.parse.urlencode(params))
        except ApiError as e:
            if e.code == "bad_response" and e.detail == "http_bad_request":
                return False
            raise
        return True

    def metrika_reading(self, token, counter_id, metrics, date_from, date_to, host, offset=1):
        """Чтение материалов из контентной аналитики Метрики за date_from..date_to (Issue #858): GET /stat/v1/data с
        единственной группировкой METRIKA_READING_DIMENSION (адрес материала), показателями из METRIKA_READING_METRICS
        (до METRIKA_MAX_METRICS; состав и порядок в ответе сверяются без учета регистра),
        accuracy=full и фильтром «адрес содержит имя сайта host». Фильтр только сужает
        выдачу: чужие строки отсекает вызывающий по ключу адреса (итоги отфильтрованного отчета за одну статью не
        принимаются). Сортировка по адресу, offset с 1. Возвращает {"rows": [(адрес или None, [числа или None])],
        "total_rows", "rounded": число строк округлено, "sampled"}. Строка с другим числом показателей, число вне
        границ или повтор адреса это bad_response: частичного отчета не отдаем."""
        try:
            cid = _positive_id(counter_id)
        except ValueError:
            raise ApiError("bad_counter") from None
        if (not isinstance(metrics, list | tuple) or not 1 <= len(metrics) <= METRIKA_MAX_METRICS
                or len(set(metrics)) != len(metrics)
                or any(m not in METRIKA_READING_METRICS for m in metrics)):
            raise ApiError("bad_metric")
        for day in (date_from, date_to):
            if not isinstance(day, date) or isinstance(day, datetime):
                raise ApiError("bad_period")
        if date_from > date_to:
            raise ApiError("bad_period")
        if isinstance(offset, bool) or not isinstance(offset, int) or not 1 <= offset <= 10**9:
            raise ApiError("bad_page")
        if not isinstance(host, str) or not METRIKA_READING_HOST_RE.fullmatch(host):
            raise ApiError("bad_filter")
        params = {"ids": cid, "dimensions": METRIKA_READING_DIMENSION, "metrics": ",".join(metrics),
                  "filters": "%s=@'%s'" % (METRIKA_READING_DIMENSION, host), "sort": METRIKA_READING_DIMENSION,
                  "date1": date_from.isoformat(), "date2": date_to.isoformat(), "accuracy": "full",
                  "offset": offset, "limit": METRIKA_LANDING_LIMIT}
        data = self._metrika_read(token, METRIKA_STAT + "?" + urllib.parse.urlencode(params))
        try:
            raw, total = data["data"], data.get("total_rows")
            if not isinstance(raw, list) or len(raw) > METRIKA_LANDING_LIMIT:
                raise ValueError("data")
            if isinstance(total, bool) or not isinstance(total, int) or not 0 <= total <= 10**9:
                raise ValueError("total_rows")
            query = data.get("query")
            got = query.get("metrics") if isinstance(query, dict) else None
            if got is not None and ([str(m).lower() for m in got] != [m.lower() for m in metrics]):
                raise ValueError("other_metrics")  # Метрика вернула другой состав или порядок: столбцы нельзя читать
            rows, seen = [], set()
            for r in raw:
                dims = r["dimensions"]
                if not isinstance(dims, list) or len(dims) != 1 or not isinstance(dims[0], dict):
                    raise ValueError("dimensions")
                url = dims[0].get("name") or dims[0].get("id")
                if url is not None and not isinstance(url, str):
                    raise ValueError("url")
                values = r["metrics"]
                if not isinstance(values, list) or len(values) != len(metrics):
                    raise ValueError("columns")
                for v in values:
                    if v is not None and (isinstance(v, bool) or not isinstance(v, int | float)
                                          or (isinstance(v, float) and not math.isfinite(v))
                                          or not 0 <= v <= METRIKA_MAX_VALUE):
                        raise ValueError("number")
                if url in seen:
                    raise ValueError("duplicate")
                seen.add(url)
                rows.append((None if url is None else url[:METRIKA_URL_MAX], list(values)))
        except ValueError as e:  # ValueError здесь только свой, с названием причины (Issue #2193)
            raise ApiError("bad_response", detail="shape_%s" % e) from None
        except (KeyError, TypeError, AttributeError):
            raise ApiError("bad_response", detail="shape") from None
        return {"rows": rows, "total_rows": total, "rounded": data.get("total_rows_rounded") is True,
                "sampled": data.get("sampled") is True}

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
                code = _error_code(data)
                raise ApiError(_write_error(status, code) or "unavailable",
                               detail=_forbidden_detail(status, code, "u_"), status=status)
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
        """Тело успешного ответа или ApiError: общие коды записи, 404 HOST_NOT_FOUND (сайт убран из Вебмастера),
        404 HOST_NOT_LOADED (сайт недавно добавлен, данных у Яндекса еще нет) и HOST_NOT_INDEXED (сайт еще не в
        поиске): последние два не сбой, а «данных еще нет» (Issue #1206, замечание 50). Коды по справочнику Яндекса."""
        if 200 <= status < 300:
            return data
        code = _error_code(data)
        if status == 404 and code == "HOST_NOT_FOUND":
            raise ApiError("host_not_found")
        if status == 404 and code in _WM_NOT_READY:
            raise ApiError(_WM_NOT_READY[code])
        raise ApiError(_write_error(status, code) or "unavailable", detail=_forbidden_detail(status, code))

    def _wm_get(self, token, host_id, tail, query=None):
        url = self._wm_url(token, host_id, tail)
        if query:
            url += "?" + urllib.parse.urlencode(query)
        return self._wm_data(*self._write_call("GET", url, token))

    def webmaster_submit_sitemap(self, token, host_id, sitemap_url):
        """POST /v4/user/{user-id}/hosts/{host-id}/user-added-sitemaps, тело {"url": ...} (не /sitemaps: реестр
        интеграций, раздел 11; без «/» в конце, как на странице метода в справочнике). Права по реестру:
        webmaster:hostinfo и webmaster:verify. 2xx = принято (в ответе sitemap_id, если он есть и безопасен); успех
        запроса не значит индексацию. 409 SITEMAP_ALREADY_ADDED (код по справочнику, живьем не проверен) = уже
        добавлена; иной 409 это ApiError("conflict")."""
        address = _sitemap_address(sitemap_url)
        status, data = self._write_call(
            "POST", self._wm_url(token, host_id, "user-added-sitemaps"), token, {"url": address}
        )
        code = _error_code(data)
        if 200 <= status < 300:
            sid = data.get("sitemap_id")
            return {"sitemap_id": sid if isinstance(sid, str) and SITEMAP_ID_RE.fullmatch(sid) else None,
                    "already_added": False}
        if status == 409 and code == "SITEMAP_ALREADY_ADDED":
            return {"sitemap_id": None, "already_added": True}
        try:
            if status == 409:
                raise ApiError("conflict")
            if status == 400 and code in ("INVALID_URL", "ENTITY_VALIDATION_ERROR"):
                raise ApiError("bad_url")
            return self._wm_data(status, data)  # всегда ApiError: 2xx выше
        except ApiError as e:
            e.status, e.error_code = status, code
            raise

    def webmaster_recrawl(self, token, host_id, url):
        """Попросить робота обойти страницу: POST /v4/user/{user-id}/hosts/{host-id}/recrawl/queue, тело {"url": ...}
        (Issue #2053). На сайте ничего не меняет, расходует дневной предел сайта. 2xx = просьба принята, в ответе
        task_id и остаток предела quota_remainder. 409 URL_ALREADY_ADDED = страница уже в очереди. 429 QUOTA_EXCEEDED =
        дневной предел исчерпан (ApiError rate_limited с этим error_code). Коды по справочнику Яндекса, прочитанному
        через поиск, живьем не проверены. Возвращает {"already": bool, "left": int или None}."""
        address = _page_address(url)
        status, data = self._write_call("POST", self._wm_url(token, host_id, "recrawl/queue"), token, {"url": address})
        if 200 <= status < 300:
            left = data.get("quota_remainder")
            return {"already": False, "left": left if type(left) is int and left >= 0 else None}
        code = _error_code(data)
        if status == 409 and code == "URL_ALREADY_ADDED":
            return {"already": True, "left": None}
        try:
            return self._wm_data(status, data)  # всегда ApiError: 2xx выше
        except ApiError as e:
            e.status, e.error_code = status, code
            raise

    def webmaster_sitemap_listed(self, token, host_id, tail, sitemap_url):
        """Есть ли карта в списке Вебмастера: GET .../user-added-sitemaps (добавленные людьми и приложениями) или
        .../sitemaps (которые Яндекс нашел сам, например по robots.txt). Только чтение, право webmaster:hostinfo.
        Сравнивается адрес целиком, берется первая сотня строк: нет карты в ней значит False. Формат (sitemaps[],
        sitemap_url) по открытым клиентам API, живьем не проверен; непонятный ответ это bad_response, а не «нет»."""
        if tail not in SITEMAP_LISTS:
            raise ValueError("tail")
        url = self._wm_url(token, host_id, tail) + "?limit=100"
        status, data = self._write_call("GET", url, token)
        try:
            rows = self._wm_data(status, data).get("sitemaps")
        except ApiError as e:
            e.status, e.error_code = status, _error_code(data)
            raise
        if not isinstance(rows, list):
            raise ApiError("bad_response")
        return any(isinstance(r, dict) and r.get("sitemap_url") == sitemap_url for r in rows)

    def webmaster_host_verified(self, token, host_id):
        """Подтверждены ли права на сайт: GET .../user/{id}/hosts (список сайтов, право webmaster:hostinfo), поле
        verified у нашего сайта. True или False; None, если поля нет или оно не логическое («нет данных»), или сайта
        нет в списке из MAX_ITEMS и более строк; нет сайта в списке короче это host_not_found. MAX_ITEMS наш порог, а не
        предел Яндекса: листание и предел этого списка в справочнике не названы, поэтому длинный список полным не
        считаем. Список тем же доступом у Лиды читается, а GET одного сайта (.../hosts/{id}/) получал 403 (Issue #758),
        поэтому читаем список: он же дает кабинету «подтвержден». Ничего не создает в аккаунте клиента (в отличие от
        GET .../verification). Формат по справочнику Яндекса, живьем не проверен."""
        if not isinstance(host_id, str) or not HOST_ID_RE.fullmatch(host_id):
            raise ApiError("bad_host_id")
        data = self._wm_data(*self._write_call("GET", WEBMASTER_HOSTS % self._wm_user_id(token), token))
        hosts = data.get("hosts") if isinstance(data, dict) else None
        if not isinstance(hosts, list):
            raise ApiError("bad_response")
        for h in hosts:
            if isinstance(h, dict) and h.get("host_id") == host_id:
                flag = h.get("verified")
                return flag if isinstance(flag, bool) else None
        if len(hosts) >= MAX_ITEMS:
            return None  # список мог быть обрезан: отсутствие в нем ничего не доказывает
        raise ApiError("host_not_found")

    def webmaster_summary(self, token, host_id):
        """GET .../summary/: число страниц в поиске и исключенных; нет поля = None («нет данных»), не 0."""
        data = self._wm_get(token, host_id, "summary/")
        return {"searchable_pages": _count(data.get("searchable_pages_count")),
                "excluded_pages": _count(data.get("excluded_pages_count"))}

    def webmaster_in_search_urls(self, token, host_id, check=None):
        """GET .../search-urls/in-search/samples/ постранично (offset, limit). НЕ входит в реестр интеграций: путь и
        формат ({"count": N, "samples": [{"url": ...}]}) по памяти о справочнике и требуют сверки (вопрос в PR).
        Возвращает {"urls", "total", "complete"}: complete только если число адресов в ответах дошло до общего числа
        (Яндекс отдает выборку: иначе отсутствие адреса в списке ничего не доказывает).
        check: функция без аргументов, вызывается перед каждой страницей; она сама бросает исключение, когда время
        клиента вышло (collect_budget.Budget.check, Issue #523): до 30 страниц по 20 с не должны пережить службу."""
        urls, seen, total, offset = [], set(), None, 0
        for _ in range(IN_SEARCH_MAX_PAGES):
            if check is not None:
                check()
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

    def webmaster_popular_queries(self, token, host_id, date_from=None, date_to=None):
        """GET .../search-queries/popular (Issue #679, справочник Вебмастера «host-search-queries-popular»; чтение,
        право webmaster:hostinfo): популярные запросы сайта за период, сортировка по показам, одна страница до
        POPULAR_LIMIT строк (Яндекс отдает не больше 3000 лучших запросов, страница до 500). date_from, date_to: date;
        без них Яндекс берет свой период (по справочнику последняя неделя).

        Возвращает {"rows": [{"query", "shows", "clicks", "position"}], "listed", "total", "date_from", "date_to"}:
        listed это число строк в ответе до отбрасывания строк без показов, total это
        поле count ответа (сколько запросов у Яндекса всего, None если нет), даты периода из ответа (YYYY-MM-DD или
        None). Показатель, которого нет у строки, это None («нет данных»), не 0; строка без показов отбрасывается
        (сортировать и сравнивать ее не по чему). 404 HOST_NOT_INDEXED (сайт еще не в поиске): ApiError("not_indexed").
        Форма ответа по справочнику и клиентам npm и PyPI, живьем на нашем приложении не проверена: любое отклонение
        (не словарь, не список, число вне формы) дает ApiError("bad_response"), строки не выдумываются."""
        query = [("order_by", "TOTAL_SHOWS"), *[("query_indicator", name) for name in SEARCH_INDICATORS],
                 ("device_type_indicator", "ALL"), ("offset", 0), ("limit", POPULAR_LIMIT)]
        if date_from is not None and date_to is not None:
            query += [("date_from", date_from.isoformat()), ("date_to", date_to.isoformat())]
        url = self._wm_url(token, host_id, "search-queries/popular") + "?" + urllib.parse.urlencode(query)
        status, data = self._write_call("GET", url, token)
        data = self._wm_data(status, data)
        items = data.get("queries") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise ApiError("bad_response")
        rows = []
        for item in items[:POPULAR_LIMIT]:
            if not isinstance(item, dict) or not isinstance(item.get("indicators"), dict):
                raise ApiError("bad_response")
            text_ = item.get("query_text")
            if not isinstance(text_, str):
                raise ApiError("bad_response")
            ind = item["indicators"]
            values = {}
            for name in SEARCH_INDICATORS:
                value = ind.get(name)
                if value is None:
                    values[name] = None
                    continue
                if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value) \
                        or value < 0 or value > HISTORY_MAX_VALUE:
                    raise ApiError("bad_response")
                values[name] = value
            if not values["TOTAL_SHOWS"]:
                continue  # без показов (или без числа показов) строка ничего не говорит о спросе
            position = values["AVG_SHOW_POSITION"]
            rows.append({"query": text_, "shows": int(round(values["TOTAL_SHOWS"])),
                         "clicks": None if values["TOTAL_CLICKS"] is None else int(round(values["TOTAL_CLICKS"])),
                         "position": round(position, 2) if position is not None and position >= 1 else None})

        def day(value):
            return value[:10] if isinstance(value, str) and DAY_RE.match(value) else None

        return {"rows": rows, "listed": len(items), "total": _count(data.get("count")),
                "date_from": day(data.get("date_from")), "date_to": day(data.get("date_to"))}

    # Истории для свежести (Issue #607, уточнение решения 117): даты и значения, чтобы найти последний ненулевой день.
    # Пути и параметры НЕ из реестра и НЕ проверены на живом аккаунте (из облачной среды Яндекс недоступен): любое
    # отклонение (код, форма ответа) это ApiError, вызывающий считает «даты реального наблюдения нет» и числа
    # источника не трогает. Первый живой прогон на Лиде сверяет форму (docs/CABINET.md, «Свежесть Вебмастера»).
    HISTORY_KINDS = {
        "in_search": ("search-urls/in-search/history/", ()),  # страницы сайта в поиске по дням
        "indexing": ("indexing/history/", (("indexing_indicator", "DOWNLOADED"),)),  # загрузка страниц роботом
    }

    def webmaster_history(self, token, host_id, kind, date_from, date_to):
        """GET история Вебмастера: строки ответа [(дата как прислал Яндекс, число, имя показателя или "")] за
        date_from..date_to (даты date).
        Ответ принимается в двух формах: {"history": [{"date", "value"}]} и {"indicators": {ИМЯ: [{"date", "value"}]}}.
        За один день строк бывает несколько: складывать их нельзя, у истории «в поиске» это обновления одного числа
        (webmaster_collect.pages_by_day). Пустой ответ это []: «Яндекс дней не прислал», не ноль. Неизвестный вид, не
        список, дата или число вне формы: ApiError("bad_response")."""
        if kind not in self.HISTORY_KINDS:
            raise ApiError("bad_response")
        tail, extra = self.HISTORY_KINDS[kind]
        query = [*extra, ("date_from", date_from.isoformat()), ("date_to", date_to.isoformat())]
        data = self._wm_get(token, host_id, tail, query)
        if not isinstance(data, dict):
            raise ApiError("bad_response")
        if isinstance(data.get("history"), list):
            series = {"": data["history"]}
        elif isinstance(data.get("indicators"), dict):
            series = data["indicators"]
        else:
            raise ApiError("bad_response")
        out: list[tuple[str, float, str]] = []
        for name, points in series.items():
            if not isinstance(points, list):
                raise ApiError("bad_response")
            for point in points:
                day = point.get("date") if isinstance(point, dict) else None
                value = point.get("value") if isinstance(point, dict) else None
                if not (isinstance(day, str) and DAY_RE.match(day)) or isinstance(value, bool) \
                        or not isinstance(value, int | float) or abs(value) > HISTORY_MAX_VALUE \
                        or not math.isfinite(value) or value < 0:  # огромное целое: abs до isfinite, без OverflowError
                    raise ApiError("bad_response")
                try:
                    date.fromisoformat(day[:10])  # 2026-13-45 по форме дата, по сути нет
                except ValueError:
                    raise ApiError("bad_response") from None
                out.append((day, value, name))
        return out

    def _wm_post(self, token, host_id, tail, body):
        """(статус, данные) POST по сайту Вебмастера. Для чтения через POST (мониторинг запросов): ничего не меняет."""
        return self._write_call("POST", self._wm_url(token, host_id, tail), token, body)

    def webmaster_query_analytics_urls(self, token, host_id, check=None):
        """POST .../query-analytics/list, text_indicator=URL (Issue #608, решение 154): показы, клики и средняя позиция
        по адресам страниц сайта по дням. Метод только читает (POST здесь не запись: в аккаунте клиента ничего не
        создается и не меняется, закрытый список записи решения 44 не затронут), право webmaster:hostinfo. Яндекс
        хранит только последние две недели. Формат по справочнику (выдержки) и открытым клиентам API, живьем в нашем
        коде не проверен (docs/research/yandex-query-analytics-2026-12.md, разделы 2 и 6).

        Страницами по QA_PAGE до общего числа строк count, не больше QA_MAX_PAGES. Повтор адреса (порядок строк между
        страницами не задан) не считается дважды. Возвращает {"urls": {адрес: {"YYYY-MM-DD": {"impressions",
        "clicks", "position"}}}, "bad_urls": [адрес], "count", "unique", "dupes", "rows", "pages", "complete"}.
        complete только если уникальных адресов ровно count: иначе отсутствие адреса ничего не доказывает. Строка с
        неверными числами (bad_urls) считается для полноты, но дней не несет: решает вызывающий (record_search).
        400 (Яндекс не принял тело, например search_location) это bad_request без повтора без поля: числа другого
        охвата выдачи смешались бы с прежними днями и дали бы ложные пересмотры (приемка PR 690, С4).
        check: функция без аргументов перед каждой страницей (предел времени клиента, collect_budget)."""
        got = self._query_analytics(token, host_id, "URL", check)
        return {"urls": got.pop("found"), "bad_urls": got.pop("bad"), **got}

    def webmaster_query_analytics_queries(self, token, host_id, check=None):
        """Тот же метод с text_indicator=QUERY (Issue #679): запросы сайта за последние две недели. Запасной источник,
        когда search-queries/popular пуст. Метод только читает; живьем строки QUERY пришли 24.12.2026.

        Дни запроса складываются: показы и клики суммой, позиция средняя по дням, взвешенная показами (дни без позиции
        не входят). Порядок строк Яндекс не обещает, поэтому читаются все страницы (предел QA_MAX_PAGES), и только потом
        берутся POPULAR_LIMIT лучших по показам. Ответ той же формы, что у webmaster_popular_queries, и у строки
        еще days, {день: (показы, клики)}: из дней складывается месяц (search_split.put_days). listed это число
        разных запросов до отбора, строка без показов и строка с неверными числами отбрасываются, date_from и date_to
        это первый и последний день, которые прислал Яндекс (None, если дней нет). partial: разных запросов прочитано
        не столько, сколько назвал Яндекс (предел страниц, повторы, нет count), лучшие могли не попасть. Ни одной
        строки с показами при неверных числах, недочитанном списке или без count это bad_response, не «запросов нет»."""
        got = self._query_analytics(token, host_id, "QUERY", check)
        rows, dates = [], set()
        for text_, days in got["found"].items():
            dates.update(days)
            shows = sum(d["impressions"] for d in days.values())
            if not shows:
                continue
            placed = [d for d in days.values() if d["position"] is not None and d["impressions"]]
            weight = sum(d["impressions"] for d in placed)
            rows.append({"query": text_, "shows": shows, "clicks": sum(d["clicks"] for d in days.values()),
                         "position": round(sum(d["position"] * d["impressions"] for d in placed) / weight, 2)
                         if weight else None,
                         "days": {day[:10]: (d["impressions"], d["clicks"]) for day, d in days.items()}})
        if not rows and (got["bad"] or not got["complete"]):
            raise ApiError("bad_response")
        rows.sort(key=lambda row: (-row["shows"], row["query"]))
        return {"rows": rows[:POPULAR_LIMIT], "listed": got["unique"], "total": got["count"],
                "partial": not got["complete"],
                "date_from": min(dates, default=None), "date_to": max(dates, default=None)}

    def _query_analytics(self, token, host_id, kind, check):
        """Страницы query-analytics/list для вида строк kind (URL или QUERY), описание у вызывающих."""
        body = {"offset": 0, "limit": QA_PAGE, "device_type_indicator": "ALL", "text_indicator": kind,
                "search_location": QA_LOCATION}
        found, bad, total, rows, dupes, pages = {}, set(), None, 0, 0, 0
        for _ in range(QA_MAX_PAGES):
            if check is not None:
                check()
            status, data = self._wm_post(token, host_id, "query-analytics/list", body)
            if status == 400:
                raise ApiError("bad_request")
            data = self._wm_data(status, data)
            items = data.get("text_indicator_to_statistics") if isinstance(data, dict) else None
            if not isinstance(items, list):
                raise ApiError("bad_response")
            pages += 1
            count = _count(data.get("count"))
            total = count if count is not None else total
            fresh = 0
            for item in items:
                text_, days, broken = _qa_row(item, kind)
                rows += 1
                if text_ in found:
                    dupes += 1
                    continue
                found[text_] = days
                if broken:
                    bad.add(text_)
                fresh += 1
            if not items or not fresh:
                break  # пустая страница или ничего нового (offset не работает): дальше не идем
            body["offset"] += len(items)
            if total is not None and len(found) >= total:
                break
        return {"found": {t: d for t, d in found.items() if d is not None}, "bad": sorted(bad), "count": total,
                "unique": len(found), "dupes": dupes, "rows": rows, "pages": pages,
                "complete": total is not None and len(found) == total}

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
        rows, bad_codes = [], 0
        for code, item in problems.items():
            if not isinstance(item, dict):
                raise ApiError("bad_response")
            row = _problem_row(code, item)  # коды проблем для снимка (Issue #973); счетчики ниже от них не зависят
            if row is None or len(rows) >= MAX_PROBLEMS:
                bad_codes += 1
            else:
                rows.append(row)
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
        counts["problems"], counts["bad_codes"] = rows, bad_codes
        return counts

    def _wm_pages(self, token, host_id, tail, key, parse, pages, check):
        """Постраничное чтение образцов (offset, limit=WM_PAGE) не больше pages страниц. Стоп: пустая страница, число
        прочитанных строк дошло до count (без count: страница короче WM_PAGE), страница ничего нового не дала (Яндекс
        игнорирует offset: truncated). Возвращает {"rows" (разобранные, без точных повторов), "count" (поле count
        ответа или None), "read" (строк прочитано), "pages", "bad" (строк не по форме), "repeats" (точных повторов),
        "truncated"}. truncated: прочитали не все, что Яндекс предлагал, из-за нашего предела страниц (или повтора
        страницы): отсутствие адреса в образцах ничего не доказывает. check: функция перед каждой страницей (предел
        времени клиента, collect_budget)."""
        rows, seen, total, offset, bad, repeats, ended, read_pages = [], set(), None, 0, 0, 0, False, 0
        for _ in range(max(1, pages)):
            if check is not None:
                check()
            data = self._wm_get(token, host_id, tail, {"offset": offset, "limit": WM_PAGE})
            items = data.get(key) if isinstance(data, dict) else None
            if not isinstance(items, list):
                raise ApiError("bad_response")
            read_pages += 1
            count = _count(data.get("count"))
            total = count if count is not None else total
            if not items:
                ended = True
                break
            moved = 0
            for item in items:
                row = parse(item)
                if row is None:
                    bad += 1
                    moved += 1
                    continue
                ident = tuple(row.items())
                if ident in seen:
                    repeats += 1
                    continue
                seen.add(ident)
                rows.append(row)
                moved += 1
            offset += len(items)
            if total is not None and offset >= total or total is None and len(items) < WM_PAGE:
                ended = True
                break
            if not moved:  # страница целиком повтор прежних: offset не работает, дальше не идем
                break
        return {"rows": rows, "count": total, "read": offset, "pages": read_pages, "bad": bad, "repeats": repeats,
                "truncated": not ended}

    def webmaster_events(self, token, host_id, pages=5, check=None):
        """GET .../search-urls/events/samples/ (offset, limit=100, не больше pages страниц): последние события страниц
        «появилась в поиске» и «исключена из поиска» с причиной исключения (Issue #973, справочник «hosts-search-events-
        samples», T1 #137: до 50 000 образцов, фильтра по дате нет). Строка: url, title (до 300 знаков, без управляющих
        символов), event_date, last_access, event, excluded_url_status, bad_http_status, target_url. Подробности
        чтения: _wm_pages. Хост строки и повтор адреса решает вызывающий (wm_details). Формат по справочнику, живьем
        не проверен."""
        return self._wm_pages(token, host_id, "search-urls/events/samples/", "samples", _event_row, pages, check)

    def webmaster_links_samples(self, token, host_id, pages=2, check=None):
        """GET .../links/external/samples/ (offset, limit=100, не больше pages страниц): образцы внешних ссылок на сайт
        (Issue #973, справочник «host-links-external-samples»: count относится к доступным образцам, общий предел не
        опубликован). Строка: source_url (чужой сайт, только хранится), destination_url, discovery_date,
        source_last_access_date. Оценки качества ссылки в ответе нет и мы ее не вводим."""
        return self._wm_pages(token, host_id, "links/external/samples/", "links", _link_row, pages, check)

    def webmaster_links_history(self, token, host_id):
        """GET .../links/external/history/?indicator=LINKS_TOTAL_COUNT: число внешних ссылок по дням (Issue #973,
        справочник «host-links-external-history»; тип value в справочнике расходится: таблица говорит строка, пример
        число). Принимается целое или строка из цифр, иное значение или дата не по форме: точка пропускается (bad).
        Повтор даты: последняя точка, не сумма (два замера за день не складываются). Возвращает {"points": [{"date",
        "value"}] по возрастанию даты, не больше LINKS_HISTORY_MAX самых поздних, "bad", "repeats"}. Нет показателя
        LINKS_TOTAL_COUNT или он не список: bad_response; пустой список это пустой ряд (нет данных, не ноль)."""
        data = self._wm_get(token, host_id, "links/external/history/", {"indicator": "LINKS_TOTAL_COUNT"})
        indicators = data.get("indicators") if isinstance(data, dict) else None
        series = indicators.get("LINKS_TOTAL_COUNT") if isinstance(indicators, dict) else None
        if not isinstance(series, list):
            raise ApiError("bad_response")
        by_day, bad, repeats = {}, 0, 0
        for point in series:
            day = point.get("date") if isinstance(point, dict) else None
            value = point.get("value") if isinstance(point, dict) else None
            if isinstance(value, str) and LINKS_VALUE_RE.fullmatch(value):
                value = int(value)
            if not (isinstance(day, str) and DAY_RE.match(day)) or isinstance(value, bool) \
                    or not isinstance(value, int) or not 0 <= value <= HISTORY_MAX_VALUE:
                bad += 1
                continue
            try:
                date.fromisoformat(day[:10])
            except ValueError:
                bad += 1
                continue
            repeats += day[:10] in by_day
            by_day[day[:10]] = value  # повтор даты: последняя точка
        points = [{"date": d, "value": by_day[d]} for d in sorted(by_day)][-LINKS_HISTORY_MAX:]
        return {"points": points, "bad": bad, "repeats": repeats}


class _BadRow(Exception):
    """Числа строки мониторинга запросов неверны: строка считается для полноты списка, дней не несет."""


def _qa_row(item, kind="URL"):
    """Строка мониторинга запросов: (адрес, а при kind QUERY текст запроса, {день: {"impressions",
    "clicks", "position"}} или None, неверна ли).
    Неверная форма строки (не тот тип, нет адреса, незнакомая дата) это bad_response для всего чтения: без адреса
    полноту не посчитать. Неверные числа одного адреса (повтор показателя за день, отрицательное, бесконечное или
    нецелое число показов и кликов, у дня нет показов или кликов, кликов больше показов) делают неверной только эту
    строку (третье значение True, дней нет): одна аномальная строка не отнимает у клиента весь сайт (приемка PR 690,
    С5), а решает, что с ней делать, record_search. Адрес длиннее MAX_URL_LEN считается для полноты, дней не несет.
    Позиция меньше 1 = позиции нет (None). Известные ненужные поля (CTR, DEMAND) и незнакомые поля из заглавных букв
    пропускаются."""
    if not isinstance(item, dict):
        raise ApiError("bad_response")
    ind = item.get("text_indicator")
    address = ind.get("value") if isinstance(ind, dict) and ind.get("type") == kind else None
    if not isinstance(address, str) or not address:
        raise ApiError("bad_response")
    stats = item.get("statistics")
    if not isinstance(stats, list):
        raise ApiError("bad_response")
    try:
        days = _qa_days(stats)
    except _BadRow:
        return address, None, True
    return address, (days if len(address) <= MAX_URL_LEN else None), False


def _qa_days(stats):
    days = {}
    for point in stats:
        if not isinstance(point, dict):
            raise ApiError("bad_response")
        day, field, value = point.get("date"), point.get("field"), point.get("value")
        if not (isinstance(day, str) and DAY_RE.match(day)) or not isinstance(field, str):
            raise ApiError("bad_response")
        try:
            date.fromisoformat(day[:10])
        except ValueError:
            raise ApiError("bad_response") from None
        if field not in QA_FIELDS:
            if field in QA_KNOWN or _ERROR_CODE_RE.fullmatch(field):
                continue  # CTR, DEMAND и новые поля не берем
            raise ApiError("bad_response")
        if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
            raise _BadRow
        slot = days.setdefault(day[:10], {})
        key = QA_FIELDS[field]
        if key in slot or key == "position" and "_no_position" in slot:
            raise _BadRow
        if key == "position":
            if value >= 1:  # позиции меньше 1 не бывает (у дня без показов Яндекс может прислать 0): нет позиции
                slot[key] = float(value)
            else:
                slot.setdefault("_no_position", True)
        else:
            if value < 0 or value != int(value) or value > HISTORY_MAX_VALUE:
                raise _BadRow
            slot[key] = int(value)
    for slot in days.values():
        slot.pop("_no_position", None)
        if "impressions" not in slot or "clicks" not in slot or slot["clicks"] > slot["impressions"]:
            raise _BadRow  # нет показов или кликов (в примерах есть всегда) или кликов больше
        slot.setdefault("position", None)
    return days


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
