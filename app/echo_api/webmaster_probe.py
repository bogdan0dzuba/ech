"""Проба методов Яндекс Вебмастера (решение 805, раздел (6); Issue #758): какие вызовы чтения Яндекс отдает нашему
токену клиента, а какие отклоняет, и каким кодом.

Зачем: у Лиды список сайтов (`GET .../user/{id}/hosts`) читается и помечает сайт подтвержденным, а каждый вызов данных
сайта получает 403 ACCESS_FORBIDDEN. Это может быть нехватка права у приложения (по справочнику ошибок Вебмастера
ACCESS_FORBIDDEN значит «нет права на действие»), а может быть и временная недоступность разделов Вебмастера после
сбоя Яндекса. Проба вызывает по очереди закрытый список методов только чтения и возвращает по каждому HTTP-статус,
код ошибки Яндекса (поле error_code, белый список [A-Z_]) и имена полей тела ошибки. Тексты ответов, адреса,
номера сайта и пользователя и токен не возвращаются и не печатаются (решения 110 и 133, Issue #180: итог идет в
публичный журнал Actions строкой счетчиков).

Сравнение двух групп различает причины: методы, которые окно прав Яндекса относит к `webmaster:hostinfo` (внешние
ссылки), против методов индексации и поиска. Отвечают первые и отклоняются вторые: скорее всего, не хватает права у
приложения (не исключены и другие причины: доступ выдан не полностью, подключен не тот Яндекс ID); сбой Яндекса дал
бы ответы 5xx или отказ всем методам сайта одинаково. Отказ всем методам, включая список сайтов:
токен или доступ к Вебмастеру в целом. Ответы 5xx и отсутствие ответа: недоступность Яндекса, не наша интеграция.

Ничего не создает и не меняет в аккаунте клиента: только GET, без `.../verification` (этот вызов создает код
подтверждения, решение 44). Вызывает пробу сборщик Вебмастера (webmaster_collect.ClientRun.probe) у клиента, чье
чтение прав или данных в этом прогоне получило отказ 403: в каждом таком прогоне (суточный по таймеру и ручные
token-health-run), 13 вызовов GET; чтение прав идет без паузы MIN_GAP, пока права в базе не «подтвержден».
"""
import re
import urllib.parse
from datetime import date, timedelta

from echo_api.yandex_api import HOST_ID_RE, WEBMASTER_HOST, WEBMASTER_HOSTS, ApiError

# (метка, хвост пути относительно сайта или None для списка сайтов, параметры запроса; даты добавляются по флагу)
METHODS = (
    ("hosts", None, (), False),  # список сайтов пользователя: им сборщик читает права (решение 776)
    ("host", "", (), False),  # сведения об одном сайте
    ("summary", "summary/", (), False),  # сводка: страницы в поиске, исключенные
    ("owners", "owners/", (), False),  # подтвержденные владельцы сайта
    ("indexing", "indexing/history/", (("indexing_indicator", "DOWNLOADED"),), True),
    ("insearch", "search-urls/in-search/history/", (), True),
    ("popular", "search-queries/popular/", (("order_by", "TOTAL_SHOWS"), ("query_indicator", "TOTAL_SHOWS")), True),
    ("qhistory", "search-queries/all/history/", (("query_indicator", "TOTAL_SHOWS"),), True),
    ("diag", "diagnostics/", (), False),
    ("sitemaps", "sitemaps/", (), False),
    ("extlinks", "links/external/history/", (("indicator", "LINKS_TOTAL_COUNT"),), False),  # право hostinfo
    ("extsample", "links/external/samples/", (("offset", "0"), ("limit", "1")), False),  # право hostinfo
)
WINDOW = 30  # дней в периоде вызовов с датами
LAG = 3  # последние дни у Яндекса неполные
MAX_FIELDS = 4  # имен полей тела ошибки на метод
MAX_KEYS = 60  # ключей пробы в строке итога: белый список echo-ctl пропускает строку не длиннее 200 счетчиков
_FIELD_RE = re.compile(r"[a-z_]{1,24}")
_CODE_RE = re.compile(r"[A-Z_]{1,60}")


class Halt(Exception):
    """Дальше не вызывать: Яндекс просит паузу (429) или отверг токен; why: rate_limited или token_rejected."""

    def __init__(self, why, retry_after=None):
        super().__init__(why)
        self.why, self.retry_after = why, retry_after


def _status(e: ApiError) -> str:
    """Статус для вызова, который транспорт превратил в ApiError: 5xx (подробность http_NNN), иначе noanswer."""
    detail = getattr(e, "detail", None)
    if isinstance(detail, str) and re.fullmatch(r"http_5[0-9]{2}", detail):
        return detail[5:]
    return "noanswer"


def probe(api, token: str, host_id: str, today: date, check=None) -> list[tuple[str, str, str | None, tuple]]:
    """Список (метка, статус, код ошибки Яндекса или None, имена полей тела ошибки) по METHODS.

    Статус: HTTP-код строкой ("200", "403", "503") или "noanswer" (сеть, нет ответа). Код ошибки и поля только у
    ответов не 2xx, только из белых списков. check(): вызывается перед каждым методом (предел времени клиента), его
    исключение выходит наружу вместе с уже собранным (атрибут partial). 429 и отвергнутый токен: Halt после записи
    этого метода, собранное в Halt.partial."""
    if not isinstance(host_id, str) or not HOST_ID_RE.fullmatch(host_id):
        raise ApiError("bad_host_id")
    auth = api._auth(token)
    out: list[tuple[str, str, str | None, tuple]] = []
    try:
        uid = api._wm_user_id(token)
    except ApiError as e:
        if e.code == "rate_limited":
            halt = Halt("rate_limited", e.retry_after)
            halt.partial = [("user", "429", None, ())]
            raise halt from None
        # token_rejected: 401 или 403 INVALID_OAUTH_TOKEN (транспорт их не различает), пишем 401
        status = {"forbidden": "403", "token_rejected": "401"}.get(e.code) or _status(e)
        out.append(("user", status, None, ()))
        if e.code == "token_rejected":
            halt = Halt("token_rejected")
            halt.partial = out
            raise halt from None
        return out
    out.append(("user", "200", None, ()))
    period = (("date_from", (today - timedelta(days=WINDOW)).isoformat()),
              ("date_to", (today - timedelta(days=LAG)).isoformat()))
    site = urllib.parse.quote(host_id, safe=":")
    for label, tail, params, dated in METHODS:
        if check is not None:
            try:
                check()
            except Exception as e:
                e.partial = out
                raise
        url = WEBMASTER_HOSTS % uid if tail is None else WEBMASTER_HOST % (uid, site, tail)
        query = [*params, *(period if dated else ())]
        if query:
            url += "?" + urllib.parse.urlencode(query)
        try:
            status, data = api.request("GET", url, auth)
        except ApiError as e:
            if e.code == "rate_limited":
                out.append((label, "429", None, ()))
                halt = Halt("rate_limited", e.retry_after)
                halt.partial = out
                raise halt from None
            out.append((label, _status(e), None, ()))
            continue
        if 200 <= status < 300:
            out.append((label, str(status), None, ()))
            continue
        raw = data.get("error_code") if isinstance(data, dict) else None
        code = raw if isinstance(raw, str) and _CODE_RE.fullmatch(raw) else None
        fields = tuple(sorted(k for k in data if isinstance(k, str) and _FIELD_RE.fullmatch(k)))[:MAX_FIELDS] \
            if isinstance(data, dict) else ()
        out.append((label, str(status), code, fields))
        if status == 401 or (status == 403 and code == "INVALID_OAUTH_TOKEN"):
            halt = Halt("token_rejected")
            halt.partial = out
            raise halt
    return out


def counters(results) -> dict[str, int]:
    """Счетчики для строки итога сборщика (белый список echo-ctl token-health-run: ключ [a-z_]{1,40}, значение число):
    p_<метка>_http = HTTP-статус метода (0: ответа нет), p_<метка>_<код Яндекса строчными> = 1 и
    p_<метка>_f_<поле> = 1 (имена полей тела ошибки). Статус это значение, а не сумма: при пробе нескольких клиентов
    за прогон остается статус последнего (число проб в счетчике probe_clients)."""
    out: dict[str, int] = {}
    for label, status, code, fields in results:
        out[_key("p_%s_http" % label)] = int(status) if status.isdigit() else 0
        if code:
            out[_key("p_%s_%s" % (label, code.lower()))] = 1
        for f in fields:
            if len(out) >= MAX_KEYS:  # поля тела ошибки отбрасываются первыми, статус метода остается
                break
            out[_key("p_%s_f_%s" % (label, f))] = 1
    return out


def _key(key: str) -> str:
    return key[:40]
