"""Проба контентной аналитики Яндекс Метрики на счетчике одного разрешенного сайта (Issue #857, пакет B и проба D
исследования 18.12.2026, перечень цикла улучшения статей #856).

`python -m echo_api.metrika_probe <метка сайта>` (через `echo-ctl metrika-probe <метка>`): какие отчеты Метрики доступны
нашему доступу на чтение к счетчику сайта, включена ли контентная аналитика и отдает ли счетчик поведение читателя
(просмотры статей, доскроллы, дочтения, время, разрезы прокрутки). Ничего не создает и не меняет: только GET к
management/v1/counter и stat/v1/data, настройки счетчика не трогаются, новых прав не просится, посетителей не
имитирует, внешним моделям данных не передает.

Разрешенные сайты: закрытый список ALLOWED (метка -> домен), сейчас Лида и Echo AI (внутренние клиенты, решение 99);
сайт клиента и счетчик берутся из базы по домену, номер счетчика наружу не идет. Токен читается и расшифровывается
как у сборщика Метрики, но НЕ обновляется (нет обращения к серверу авторизации Яндекса и записи в базу, сессия базы
READ ONLY): токен у границы срока это отказ `token_expiring`, сначала `token-health-run`.

Пробы идут по одной, по возрастанию состава полей (порядок проверки на одном разрешенном блоге: исследование
18.12.2026, ветка chatgpt/article-pilot-20261218, коммит 0ae41e4, раздел 4; в main этих файлов нет), следующая только
после успеха той, от которой она зависит; успех: HTTP 200, форма ответа понятна,
выборки нет (accuracy=full, sampled=false):
- m0, m1: параметры счетчика (с дополнительным полем publisher_options и без): часовой пояс, признаки контентной
  аналитики, включены ли автоматические цели;
- g0 (Issue #2233): список целей счетчика: сколько их и какие у цели и условия поля, затем строки g0.1, g0.2 и далее по
  видам целей: тип, кто завел, состояние, типы условий. По ним сверяем формат, в котором цель создавать;
- v0 -> v1 -> v1g: визиты по странице входа, затем поиск без роботов, затем с отмеченной целью заявки;
- p0 -> p1 -> p2 -> p2b -> p2c: просмотры материалов по адресу, затем доскроллы и дочтения (проверка 0 <= R <= S <= V),
  время (сумма, среднее) и посетители;
- s1, s2: разрезы глубины прокрутки и части прочтения (каждый только после p0 и независимо друг от друга; группы
  расшифровываются позже, здесь только число строк);
- r0 -> r1 -> r2 -> r3 -> r4 (Issue #2193): запрос ночного сбора чтения статей (`yandex_api.metrika_reading`) за
  последнюю закрытую неделю: отбор по имени сайта, затем сортировка по адресу, затем полная страница строк; r3 и r4 те
  же запросы для времени и для переходов. У r2-r4 еще счетчики необычных строк: без адреса (nourl; одну сбор
  пропускает, с двух отказ), с повтором адреса (dup), с пустым (nul), дробным (frac) показателем (сбор отказывает,
  только если это наша статья), вне границ (big) и не той формы (odd: группировка не одна или показатель не число).
  Самих значений нет.
Полная остановка клиента (service_hold: заявка на удаление одобрена или просрочена, клиент закрыт или удален): отказ
`service_hold` до обращения к Метрике, как у сборщика (#627).
Контентная аналитика явно выключена (publisher_options.enabled = false в параметрах счетчика): пробы p и s не идут
(`skipped reason=content_off`), проба ее не включает: это делает counter_reading.

Журнал Actions публичный (Issue #180, решения 110 и 133): наружу строки `<проба>: ключ=значение ...` только из закрытых
наборов: HTTP-статус, закрытый код ошибки Метрики (error_type, [a-z_]), число строк отчета, признаки (выборка,
округление числа строк, наличие поля в ответе, порядок R <= S <= V, настройка контентной аналитики: включена ли и
какая разметка, право аккаунта на счетчик, выдано ли право записи), слова типов целей и их условий. Названий целей,
значений условий (кроме общих слов вида all_messengers), адресов страниц, значений
группировок, значений показателей (посетители, просмотры), номеров счетчика и целей, токена и текстов ответов нет.
Нет данных = «нет данных»: проба без строк это `rows=0`, не «работает» и не «не работает» (200 при пустой выдаче
подтверждает только синтаксис в этом контексте).

Период закрытый: PERIOD_DAYS суток, последний день на GAP_DAYS суток раньше сегодняшнего (московского) дня; даты
Метрика считает по часовому поясу счетчика. Запросы последовательные, пауза между ними, предел времени на запуск.
"""
import logging
import re
import sys
import time
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from typing import NamedTuple

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from echo_api import article_reading, crypto, lead_goals, service_hold
from echo_api import connections as conns
from echo_api import yandex_oauth as y
from echo_api.models import Site
from echo_api.yandex_api import (
    METRIKA_COUNTER,
    METRIKA_GOALS,
    METRIKA_LANDING_LIMIT,
    METRIKA_MAX_VALUE,
    METRIKA_READING_DIMENSION,
    METRIKA_STAT,
    ApiError,
    host_of,
)

log = logging.getLogger("echo_api.metrika_probe")

SCHEMA = 1
ALLOWED = {"lida": "lida-ai.ru", "echo": "echo-ai.tech"}  # метка сайта -> домен без www; другие сайты пробе не доступны
PERIOD_DAYS = 90
GAP_DAYS = 3  # последние дни у Метрики неполные
PAUSE = 0.3  # секунд между запросами: один последовательный процесс, лимиты Метрики с запасом
DEADLINE = 240.0  # секунд на весь запуск
MSK = timezone(timedelta(hours=3))

P = "ym:s:"
VIEWS = P + "publisherviews"
FULL_SCROLL = P + "publisherViewsFullScroll"
FULL_READ = P + "publisherViewsFullRead"
SEARCH_NO_ROBOTS = "ym:s:lastTrafficSource=='organic' AND ym:s:isRobot=='No'"
_ETYPE_RE = re.compile(r"[a-z_]{1,40}")
_METRIC_RE = re.compile(r"ym:s:(?:[A-Za-z]{1,60}|goal[0-9]{1,18}visits)")
_TZ_RE = re.compile(r"[A-Za-z_]{2,20}/[A-Za-z_0-9+-]{2,30}")
_SCHEMA_RE = re.compile(r"[A-Za-z_-]{1,24}")
_KEY_RE = re.compile(r"[a-z_0-9]{1,40}")
_ALL_RE = re.compile(r"all_[a-z]{1,20}")
GOAL_KINDS = 20  # строк о видах целей, не больше


class Step(NamedTuple):
    label: str
    needs: str  # проба, успех которой нужен для этой
    dims: tuple
    metrics: tuple
    filters: str | None = None
    goal: bool = False  # к показателям добавляется визит с целью заявки (номер цели из базы)
    content: bool = False  # проба контентной аналитики: не идет, если она явно выключена
    reading: int = 0  # запрос ночного сбора (Issue #2193): 1 отбор по сайту, 2 и сортировка, 3 и полная страница


STEPS = (
    Step("v0", "m0", (P + "startURLPath",), (P + "visits",)),
    Step("v1", "v0", (P + "startURLPath",), (P + "visits",), SEARCH_NO_ROBOTS),
    Step("v1g", "v1", (P + "startURLPath",), (P + "visits",), SEARCH_NO_ROBOTS, goal=True),
    Step("p0", "m0", (P + "publisherArticleURL",), (VIEWS,), content=True),
    Step("p1", "p0", (P + "publisherArticleURL",), (VIEWS, FULL_SCROLL, FULL_READ), content=True),
    Step("p2", "p1", (P + "publisherArticleURL",), (VIEWS, FULL_SCROLL, FULL_READ,
                                                  P + "sumPublisherArticleInvolvedTimeSeconds"), content=True),
    Step("p2b", "p2", (P + "publisherArticleURL",), (VIEWS, FULL_SCROLL, FULL_READ,
                                                   P + "sumPublisherArticleInvolvedTimeSeconds",
                                                   P + "avgPublisherArticleInvolvedTimeSeconds"), content=True),
    Step("p2c", "p2b", (P + "publisherArticleURL",), (VIEWS, FULL_SCROLL, FULL_READ,
                                                    P + "sumPublisherArticleInvolvedTimeSeconds",
                                                    P + "avgPublisherArticleInvolvedTimeSeconds",
                                                    P + "publisherusers"), content=True),
    Step("s1", "p0", (P + "publisherArticleScrollDown",), (VIEWS,), content=True),
    Step("s2", "p0", (P + "publisherArticleReadPart",), (VIEWS,), content=True),
    Step("r0", "p1", (METRIKA_READING_DIMENSION,), article_reading.CORE, content=True, reading=1),
    Step("r1", "r0", (METRIKA_READING_DIMENSION,), article_reading.CORE, content=True, reading=2),
    Step("r2", "r1", (METRIKA_READING_DIMENSION,), article_reading.CORE, content=True, reading=3),
    Step("r3", "r1", (METRIKA_READING_DIMENSION,), article_reading.TIME, content=True, reading=3),
    Step("r4", "r1", (METRIKA_READING_DIMENSION,), article_reading.RECIRC, content=True, reading=3),
)


class Halt(Exception):
    """Дальше не вызывать: Метрика просит паузу (429), отвергла токен (401) или вышло время запуска."""

    def __init__(self, why):
        super().__init__(why)
        self.why = why


class Result(NamedTuple):
    label: str
    ok: bool
    fields: tuple  # ((ключ, значение), ...): значение целое, "-" или код из закрытого набора


def period(today: date) -> tuple[date, date]:
    last = today - timedelta(days=GAP_DAYS)
    return last - timedelta(days=PERIOD_DAYS - 1), last


def _call(api, token: str, url: str, clock, deadline: float, pause: float):
    """(HTTP-статус, тело как словарь). Статус 0: ответа нет. 429 и 401: Halt."""
    if clock() > deadline:
        raise Halt("deadline")
    time.sleep(pause)
    try:
        status, data = api.request("GET", url, api._auth(token))
    except ApiError as e:
        if e.code == "rate_limited":
            raise Halt("rate_limited") from None
        detail = getattr(e, "detail", None)
        if isinstance(detail, str) and re.fullmatch(r"http_5[0-9]{2}", detail):
            return int(detail[5:]), {}
        return 0, {}
    if status == 401:
        raise Halt("token_rejected")
    return status, data if isinstance(data, dict) else {}


def _etype(data: dict) -> str:
    """Код ошибки Метрики (errors[0].error_type) из закрытого шаблона [a-z_]; иначе «-»; тексты ответа не читаются."""
    errors = data.get("errors")
    first = errors[0] if isinstance(errors, list) and errors else None
    raw = first.get("error_type") if isinstance(first, dict) else None
    return raw if isinstance(raw, str) and _ETYPE_RE.fullmatch(raw) else "-"


def _word(raw) -> str:
    """Слово настройки Метрики как есть (json-ld и json_ld различимы), остальное «other»."""
    return raw.lower() if isinstance(raw, str) and _SCHEMA_RE.fullmatch(raw) else "other"


def _counter_fields(data: dict, cid: int) -> tuple[tuple, bool, object]:
    """Поля пробы параметров счетчика, признак успеха и признак «контентная аналитика включена» (1, 0 или None)."""
    counter = data.get("counter")
    if not isinstance(counter, dict):
        return (("shape", 0),), False, None
    try:
        same = int(counter.get("id")) == cid
    except (TypeError, ValueError, OverflowError):  # Infinity и NaN в номере счетчика
        same = False
    name = counter.get("time_zone_name")
    offset = counter.get("time_zone_offset")
    pub = counter.get("publisher_options")
    enabled = None
    schema = options = "-"
    if isinstance(pub, dict):
        listed = pub.get("schema_options")
        if isinstance(listed, list):
            options = "+".join(_word(x) for x in listed[:5]) or "none"
        if "enabled" in pub and (isinstance(pub["enabled"], bool) or pub["enabled"] in (0, 1)):
            enabled = int(bool(pub["enabled"]))
        raw = pub.get("schema")
        if isinstance(raw, str):
            schema = _word(raw)
    keys = sum(1 for k in counter if isinstance(k, str) and "publisher" in k.lower())
    fields = (
        ("id_ok", int(same)),
        ("tz", re.sub(r"[^a-z]+", "_", name.lower()) if isinstance(name, str) and _TZ_RE.fullmatch(name) else "-"),
        ("tz_min", offset if isinstance(offset, int) and not isinstance(offset, bool) and -1500 <= offset <= 1500
         else "-"),
        ("pub_keys", keys),
        ("pub_on", "-" if enabled is None else enabled),
        ("pub_schema", schema),
        ("pub_options", options),
        ("perm", _word(counter.get("permission")) if counter.get("permission") is not None else "-"),
        ("autogoals", "-" if "autogoals_enabled" not in counter else _flag(counter["autogoals_enabled"])),
    )
    return fields, same, enabled


def _flag(value) -> str:
    """Признак вместе с его видом: писать его придется в том же виде."""
    return {"True": "true", "False": "false", "1": "1", "0": "0"}.get(str(value), "other")


def _keys(items: list) -> str:
    """Имена полей через «+»; строка вывода не длиннее 300 знаков."""
    return "+".join(sorted({k for i in items if isinstance(i, dict) for k in i
                            if isinstance(k, str) and _KEY_RE.fullmatch(k)}))[:200] or "-"


def _condition(c: dict) -> str:
    """Тип условия и вид его значения. Само значение показываем, только если это общее слово (all_messengers): имя формы
    и адрес страницы это данные сайта."""
    url = c.get("url")
    return "%s=%s" % (_word(c.get("type")),
                      url if isinstance(url, str) and _ALL_RE.fullmatch(url) else "set" if url else "empty")


def _goal_results(label: str, status: int, data: dict) -> list[Result]:
    """Строка о списке целей и по строке на каждый их вид."""
    if status != 200:
        return [Result(label, False, (("http", status), ("etype", _etype(data))))]
    goals = data.get("goals")
    if not isinstance(goals, list) or not all(isinstance(g, dict) for g in goals):
        return [Result(label, False, (("http", status), ("shape", 0)))]
    kinds, conditions = set(), []
    for g in goals:
        raw = g.get("conditions")
        found = [c for c in raw if isinstance(c, dict)] if isinstance(raw, list) else []
        conditions += found
        shown = sorted({_condition(c) for c in found})[:3]
        kinds.add((("type", _word(g.get("type"))), ("source", _word(g.get("goal_source"))),
                   ("state", _word(g.get("status"))), ("cond", "+".join(shown) or "none")))
    head = Result(label, True, (("http", status), ("goals", len(goals)), ("cond_keys", _keys(conditions)[:60]),
                                ("keys", _keys(goals))))
    return [head, *(Result("%s.%d" % (label, n), True, kind) for n, kind in enumerate(sorted(kinds)[:GOAL_KINDS], 1))]


def _numbers(values, count: int):
    if not isinstance(values, list) or len(values) != count:
        return None
    for v in values:
        if v is not None and (isinstance(v, bool) or not isinstance(v, int | float)):
            return None
    return values


def _row_faults(page: list) -> tuple:
    """Сколько в отчете необычных строк и каких (см. начало файла); сами адреса и числа наружу не идут."""
    c = dict.fromkeys(("nourl", "dup", "nul", "frac", "big", "odd"), 0)
    seen = set()
    for r in page:
        dims = r.get("dimensions") if isinstance(r, dict) else None
        first = dims[0] if isinstance(dims, list) and dims and isinstance(dims[0], dict) else {}
        url = first.get("name") or first.get("id")
        if not isinstance(url, str):
            c["nourl"] += 1
        elif url in seen:
            c["dup"] += 1
        else:
            seen.add(url)
        values = r.get("metrics") if isinstance(r, dict) else None
        values = values if isinstance(values, list) else []
        nums = [v for v in values if isinstance(v, int | float) and not isinstance(v, bool)]
        c["odd"] += (not isinstance(dims, list) or len(dims) != 1 or not isinstance(dims[0], dict)
                     or len(nums) + sum(v is None for v in values) != len(values))
        c["nul"] += any(v is None for v in values)
        c["frac"] += any(isinstance(v, float) and v % 1 != 0 for v in nums)
        c["big"] += any(not 0 <= v <= METRIKA_MAX_VALUE for v in nums)
    return tuple(c.items())


def _stat_fields(step: Step, metrics: tuple, data: dict) -> tuple[tuple, bool]:
    """Поля пробы отчета и признак успеха. Значений показателей и группировок в полях нет, только счетчики, признаки."""
    rows = data.get("total_rows")
    page = data.get("data")
    if isinstance(rows, bool) or not isinstance(rows, int) or not 0 <= rows <= 10**9 or not isinstance(page, list):
        return (("shape", 0),), False
    sampled = int(data.get("sampled") is True)
    rounded = int(data.get("total_rows_rounded") is True)
    query = data.get("query")
    got = query.get("metrics") if isinstance(query, dict) else None
    qok = "-" if got is None else int(got == list(metrics))
    cells = [len(r.get("metrics", [])) if isinstance(r, dict) and isinstance(r.get("metrics"), list) else -1
             for r in page]
    cols = "-" if not cells else int(all(c == len(metrics) for c in cells))
    fields = [("rows", rows), ("sampled", sampled), ("rounded", rounded), ("query", qok), ("cols", cols)]
    if step.label == "p1":
        nums = _numbers(data.get("totals"), 3)
        views, scroll, read = nums if nums else (None, None, None)
        known = nums is not None and None not in nums
        fields.append(("order", "-" if not known else int(0 <= read <= scroll <= views)))
    if step.reading == 3:
        fields.extend(_row_faults(page))
    ok = not sampled and qok != 0 and cols != 0
    return tuple(fields), ok


def _reading_query(label: str, today: date, host: str) -> dict:
    """Чем запрос ночного сбора отличается от остальных проб; у них пусто."""
    part = next((s.reading for s in STEPS if s.label == label), 0)
    if not part:
        return {}
    week = article_reading.closed_weeks(today)[-1]
    query: dict = {"date1": week.isoformat(), "date2": (week + timedelta(days=6)).isoformat(),
                   "filters": "%s=@'%s'" % (METRIKA_READING_DIMENSION, host)}
    if part > 1:
        query["sort"] = METRIKA_READING_DIMENSION
    if part > 2:
        query.update(offset=1, limit=METRIKA_LANDING_LIMIT)
    return query


def run_probe(api, token: str, counter: int, goal_ids, today: date, host: str, pause: float = PAUSE,
              clock=time.monotonic) -> list[Result]:
    """Пробы по порядку; Result по каждой (в том числе пропущенной). 429, отвергнутый токен и предел времени
    останавливают запуск: оставшиеся пробы получают `skipped reason=<причина>`."""
    first, last = period(today)
    deadline = clock() + DEADLINE
    ids = sorted(g for g in goal_ids if isinstance(g, int) and not isinstance(g, bool) and 0 < g < 10**18)
    base = {"ids": counter, "date1": first.isoformat(), "date2": last.isoformat(), "accuracy": "full", "limit": 1}
    results: list[Result] = []
    done: dict[str, bool] = {}
    content_on = None  # 1/0 из параметров счетчика, None: не известно
    halted = ""

    def finish(label, ok, fields):
        results.append(Result(label, ok, tuple(fields)))
        done[label] = ok

    def counter_probe(label, query):
        nonlocal content_on
        url = METRIKA_COUNTER % counter + ("?" + urllib.parse.urlencode(query) if query else "")
        status, data = _call(api, token, url, clock, deadline, pause)
        if status != 200:
            return finish(label, False, (("http", status), ("etype", _etype(data))))
        fields, ok, enabled = _counter_fields(data, counter)
        if enabled is not None and (content_on is None or enabled == 1):
            content_on = enabled
        finish(label, ok, (("http", status), *fields))

    def goals_probe(label):
        status, data = _call(api, token, METRIKA_GOALS % counter, clock, deadline, pause)
        results.extend(_goal_results(label, status, data))

    def skip(label, reason):
        results.append(Result(label, False, (("skipped", reason),)))
        done[label] = False

    plan = [("m0", None), ("m1", {"field": "publisher_options"}), ("g0", None), *((s.label, s) for s in STEPS)]
    for label, spec in plan:
        if halted:
            skip(label, halted)
            continue
        try:
            if label in ("m0", "m1"):
                counter_probe(label, spec)
                continue
            if label == "g0":
                goals_probe(label)
                continue
            step = spec
            if step.content and content_on == 0:
                skip(label, "content_off")
                continue
            if not done.get(step.needs):
                skip(label, "need_" + step.needs)
                continue
            metrics = step.metrics
            if step.goal:
                if not ids:
                    skip(label, "no_goal")
                    continue
                metrics = (*metrics, "ym:s:goal%dvisits" % ids[0])
            if not all(_METRIC_RE.fullmatch(m) for m in metrics):  # закрытый список: чужое имя в запрос не идет
                skip(label, "bad_metric")
                continue
            query = {**base, "dimensions": ",".join(step.dims), "metrics": ",".join(metrics)}
            if step.filters:
                query["filters"] = step.filters
            query.update(_reading_query(label, today, host))
            status, data = _call(api, token, METRIKA_STAT + "?" + urllib.parse.urlencode(query), clock, deadline,
                                 pause)
            if status != 200:
                finish(label, False, (("http", status), ("etype", _etype(data))))
                continue
            fields, ok = _stat_fields(step, metrics, data)
            finish(label, ok, (("http", status), *fields))
        except Halt as h:
            halted = h.why
            if h.why == "rate_limited":
                results.append(Result(label, False, (("http", 429),)))
                done[label] = False
            else:
                skip(label, h.why)
    return results


def render(label: str, results: list[Result], today: date) -> list[str]:
    last = period(today)[1]
    lines = ["metrika-probe: schema=%d site=%s days=%d to=%s" % (SCHEMA, label, PERIOD_DAYS, last.isoformat())]
    for r in results:
        lines.append("%s: %s" % (r.label, " ".join("%s=%s" % kv for kv in r.fields)))
    lines.append("done: probes=%d ok=%d" % (len(results), sum(1 for r in results if r.ok)))
    return lines


class Refused(Exception):
    """Запуск невозможен до обращения к Метрике; code из закрытого списка."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def load_target(db: Session, label: str):
    """(токен, номер счетчика, номера целей заявок, выдано ли право записи) сайта по метке. Только чтение базы, токен
    не обновляется."""
    host = ALLOWED.get(label)
    if host is None:
        raise Refused("site_not_allowed")
    sites = [s for s in db.scalars(select(Site).where(Site.url.ilike("%" + host + "%")))
             if host_of(s.url) == host and s.metrika_counter_id]
    if not sites:
        raise Refused("no_site_or_counter")
    if len(sites) > 1:  # прежний отключенный проект того же сайта выбору не мешает
        live = [s for s in sites if not service_hold.is_held(db, s.client_id, service_hold.FULL)
                and (c := conns.get(db, s.client_id)) is not None and c.status == "active"]
        sites = live or sites
    if len(sites) > 1:
        raise Refused("many_sites")
    site = sites[0]
    # как у сборщика: остановленному клиенту обращений к Метрике нет (#627)
    if service_hold.is_held(db, site.client_id, service_hold.FULL):
        raise Refused("service_hold")
    conn = conns.get(db, site.client_id)
    if conn is None or conn.status == "revoked" or conn.access_token_enc is None:
        raise Refused("not_connected")
    if conn.status != "active":
        raise Refused("needs_action")
    if conns._expiring(conn):
        raise Refused("token_expiring")  # обновление пишет в базу и ходит к Яндексу: это token-health-run, не проба
    try:
        token = crypto.decrypt(conn.access_token_enc, conn.client_id, conn.provider, "access")
    except crypto.KeyUnavailable:
        raise Refused("key_unavailable") from None
    except crypto.CryptoError:
        raise Refused("unreadable") from None
    can_write = y.WRITE_SCOPE in (conn.scopes or "").split()
    return token, int(site.metrika_counter_id), lead_goals.chosen(site), can_write


def main(argv=None, api=None, engine=None, today: date | None = None) -> int:
    """Коды выхода: 0 пробы выполнены (исходы в строках), 2 неверное использование, 3 запуск невозможен."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) != 1 or not re.fullmatch(r"[a-z][a-z0-9-]{0,31}", argv[0]):
        print("использование: python -m echo_api.metrika_probe МЕТКА_САЙТА", file=sys.stderr)
        return 2
    label = argv[0]
    if label not in ALLOWED:  # до базы и Метрики
        print("metrika-probe: refused reason=site_not_allowed")
        return 3
    today = today or datetime.now(MSK).date()
    from echo_api.database import get_engine
    own = engine is None
    engine = get_engine() if own else engine
    try:
        try:
            with engine.connect() as conn:
                conn.execute(text("SET SESSION default_transaction_read_only = on"))
                conn.commit()
                try:
                    with Session(bind=conn, expire_on_commit=False) as db:
                        target = load_target(db, label)
                finally:
                    conn.rollback()
                    conn.execute(text("RESET default_transaction_read_only"))
                    conn.commit()
        except Refused as e:
            print("metrika-probe: refused reason=%s" % e.code)
            return 3
    finally:
        if own:
            engine.dispose()
    token, counter, goals, can_write = target
    if api is None:
        from echo_api.yandex_api import YandexApi
        api = YandexApi()
    lines = render(label, run_probe(api, token, counter, goals, today, ALLOWED[label]), today)
    lines.insert(1, "a0: write_scope=%d" % can_write)
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    sys.exit(main())
