"""Стратегия продвижения сайта клиента: правила сборки (Issue #452, docs/STRATEGY.md).

Чистые функции: сети, базы и моделей здесь нет. Кандидаты тем приходят снаружи набором тем (validate_topic_set), все
остальное считается правилами: ключ темы против словоформ, регионов и «цена/стоимость», дубли со своими страницами и
статьями, тест допуска по активу, приоритет по спросу, намерению и услугам анкеты, план месяца.

Честность (CLAUDE.md, AGENTS.md):
- нет данных = «нет данных» с причиной, не ноль и не догадка; нет списка страниц сайта: «нужна проверка», а не новая статья;
- числовой балл клиенту не отдается, только уровень и причины;
- позиции, трафик и попадание в ответы нейросетей не обещаются.
"""
import hashlib
import itertools
import json
import math
import re
import unicodedata
from datetime import UTC, date, datetime

from echo_api import query_norm, topic_research

VERSION = 1
# намерения как в карточке статьи (CONTENT-QUALITY.md, scripts/check_articles.py INTENTS)
INTENTS = {"обучение": "Узнать или научиться", "сравнение": "Сравнить и выбрать", "покупка": "Купить или заказать",
           "навигация": "Найти компанию или страницу"}
YANDEX_POINTS = 1.0  # тема, по запросу которой сайт уже показывается в Яндексе (Issue #679)
# средняя позиция не хуже: сайт уже на первой странице Яндекса по запросу темы, балла нет, а новая статья идет на
# проверку человеку (тест допуска: нет близкой страницы под тот же запрос; приемка PR 699, С3)
FIRST_PAGE = 10.0
FIRST_PAGE_REASON = ("сайт уже на первой странице Яндекса по этому запросу (Вебмастер), хотя своей страницы под него "
                     "не нашли: решает человек, писать ли отдельную статью")
# им заменяется FIRST_PAGE_REASON в сохраненных версиях, когда данные Вебмастера стерты (webmaster_queries.erase)
FIRST_PAGE_ERASED = "внешние данные о показах сайта стерты при отключении: решает человек, писать ли отдельную статью"
INTENT_POINTS = {"сравнение": 1.0, "покупка": 1.0, "обучение": 0.5, "навигация": 0.0}
# Спрос, который сайту по силам, показов в месяц (Issue #2052): по более широкому запросу сайт, который в поиске почти не
# находят, на первую страницу быстро не выйдет. Порог предварительный: сверить по вышедшим статьям 20.01.2027
REACH = 300
WIDE_REASON = "широкий запрос: быстро выйти по нему на первую страницу трудно, поэтому приоритет снижен"
# О том же пишут каналы ниши, и такие записи набрали в разы больше обычного (отметка разбора, docs/NICHE-REACH.md): балл
# полный, если каналов несколько, один канал бывает случайностью. Чисел в причине нет: ее видит клиент
NICHE_POINTS = 1.0
NICHE_REASON = "в каналах вашей ниши есть записи на эту тему, у которых просмотров заметно больше обычного"
# намерения, при которых совпадение со страницей сайта (не статьей) значит «обновить ее»; у остальных страница могла
# быть страницей услуги под другое намерение: «нужна проверка» (приемка схемы, З2)
PAGE_UPDATE_INTENTS = frozenset(("покупка", "навигация"))
DEMAND_SOURCES = {"wordstat": "Яндекс Вордстат"}
SOURCES = ("model", "manual")
MAX_TOPICS = 200
MAX_BYTES = 256 * 1024
LIMITS = {"cluster": 100, "query": 200, "asset": 300, "reason": 300, "region": 100, "snapshot": 200, "segment": 60, "service": 100}
MAX_DEMAND = 100_000_000
MAX_TOPIC_PAGES = 5  # своих страниц сайта у одной темы (поле pages)
MAX_PAGE_URL = 300
MAX_SEGMENTS = 8  # страниц под отрасль покупателя в одном наборе: много похожих страниц разом поиск не берет (раздел 5а)
SEGMENT_SHARE = 3  # новые страницы отраслей идут первыми не больше чем на треть плана месяца, страницы услуг тоже
MAX_SERVICE_PAGES = 8  # страниц услуг клиента в одном наборе (раздел 5б)
ASSET_MIN = 10  # generate_articles.load_plan: «asset не описан»
# слова, которые отрасль не называют: по ним одним страницу отрасли не узнать
_SEGMENT_COMMON = query_norm.query_stemset(
    "компания фирма организация предприятие бизнес отрасль сфера рынок услуга сайт клиент малый средний крупный b2b")
_PAGE_URL = re.compile(r"https?://[^\s<>\"|\\]{3,}")
HIGH, MEDIUM = 4.0, 2.0
MAX_SITE_ACTIONS = 10
DEMAND_REASON = "спрос"  # с этого слова начинается причина приоритета о спросе (_points), ее же убирает hide_demand
NOTE = ("Стратегия собрана правилами из анкеты, данных подключенных сервисов, плана оптимизации и набора тем. Она не обещает "
        "ни позиций, ни трафика, ни попадания в ответы нейросетей. Где данных нет, так и написано.")

DECISIONS = {"new": "Новая статья", "update": "Обновить свою страницу", "refuse": "Отказ", "check": "Нужна проверка"}
# в том числе непарные служебные знаки Юникода (\ud800-\udfff): JSON их пропускает, а запись в базу падала бы (500)
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f\u200b-\u200f\u2028-\u202e\u2066-\u2069\ufeff\ud800-\udfff]")
_SHA = re.compile(r"[0-9a-f]{64}")
# ссылка на снимок Вордстата: путь в закрытом репозитории содержимого и sha256 файла (docs/STRATEGY.md, раздел 4)
_SNAPSHOT = re.compile(r"[A-Za-z0-9._/-]{1,130}@sha256:[0-9a-f]{64}")


class TopicSetError(ValueError):
    """Набор тем не прошел проверку: code для ответа, index темы (или None)."""

    def __init__(self, code: str, index: int | None = None, field: str | None = None):
        super().__init__(code)
        self.code, self.index, self.field = code, index, field


def clean(text: str) -> str:
    """Перед ключом и основами: NFC (разложенная «й» = составная) и без невидимых и комбинирующих знаков (мягкий
    перенос, нулевой ширины, ударение, соединитель графем). Иначе отклоненная тема возвращается в новом наборе под
    другим ключом (приемка PR 465, З1). Сама нормализация остается общей с scripts/check_articles.py."""
    out = []
    for ch in unicodedata.normalize("NFC", text):
        cat = unicodedata.category(ch)
        if ch in "\t\n\r\x0b\x0c\x85" or cat in ("Zl", "Zp"):
            out.append(" ")
        elif cat not in ("Cc", "Cf", "Mn"):
            out.append(ch)
    return "".join(out)


def topic_key(query: str) -> str:
    return query_norm.key(clean(query))


def stemset(text) -> frozenset:
    return query_norm.query_stemset(clean(text)) if isinstance(text, str) else frozenset()


def _similar(a: frozenset, b: frozenset) -> bool:
    if not a or not b:
        return False
    return a <= b or query_norm.jaccard(a, b) >= query_norm.SIMILARITY


# ---------------------------------------------------------------- набор тем

def _text(raw, field: str, index: int, required: bool) -> str:
    if raw is None:
        raw = ""
    if not isinstance(raw, str):
        raise TopicSetError("bad_value", index, field)
    value = re.sub(r"\s+", " ", clean(_CONTROL.sub("", raw))).strip()
    if required and not value:
        raise TopicSetError("required", index, field)
    if len(value) > LIMITS[field]:
        raise TopicSetError("too_long", index, field)
    return value


def _demand(raw, index: int, today: date, source_set: str, measured: bool):
    if raw is None:
        return None
    if source_set != "manual" and not measured:
        # число от модели не проверить: выдать его за Вордстат значит нарушить «у числа есть источник» (приемка, Д3)
        raise TopicSetError("demand_from_model", index, "demand")
    if not isinstance(raw, dict) or set(raw) - {"count", "month", "region", "checked_at", "source", "snapshot", "phrase"}:
        raise TopicSetError("bad_demand", index, "demand")
    count = raw.get("count")
    if isinstance(count, bool) or not isinstance(count, int) or not 0 <= count <= MAX_DEMAND:
        raise TopicSetError("bad_demand", index, "demand.count")
    month = raw.get("month")
    if not isinstance(month, str) or not re.fullmatch(r"20\d\d-(0[1-9]|1[0-2])", month):
        raise TopicSetError("bad_demand", index, "demand.month")
    checked = raw.get("checked_at")
    try:
        checked_day = date.fromisoformat(checked) if isinstance(checked, str) and len(checked) == 10 else None
    except ValueError:
        checked_day = None
    if checked_day is None or checked_day > today or month > checked_day.strftime("%Y-%m"):
        raise TopicSetError("bad_demand", index, "demand.checked_at")  # спрос из будущего или за еще не прошедший месяц
    source = raw.get("source")
    if source not in DEMAND_SOURCES:
        raise TopicSetError("bad_demand", index, "demand.source")
    snapshot = raw.get("snapshot")
    if not isinstance(snapshot, str) or not _SNAPSHOT.fullmatch(snapshot) or ".." in snapshot:
        raise TopicSetError("bad_demand", index, "demand.snapshot")
    region = _text(raw.get("region"), "region", index, False)
    phrase = _text(raw.get("phrase"), "query", index, False)
    return {"count": count, "month": month, "region": region or None, "checked_at": checked, "source": source,
            "snapshot": snapshot, **({"phrase": phrase} if phrase else {})}


def page_url_ok(value) -> bool:
    return isinstance(value, str) and len(value) <= MAX_PAGE_URL and bool(_PAGE_URL.fullmatch(value)) \
        and not _CONTROL.search(value)


def _pages(raw, index: int) -> dict:
    """Необязательное поле темы pages: адреса своих страниц сайта о той же услуге. Пустое поле в набор не пишется: хеш
    наборов без него остается прежним, и повторная доставка старого файла не создает второй набор."""
    if raw is None or raw == []:
        return {}
    if not isinstance(raw, list) or len(raw) > MAX_TOPIC_PAGES or not all(page_url_ok(u) for u in raw):
        raise TopicSetError("bad_pages", index, "pages")
    return {"pages": list(dict.fromkeys(raw))}


def segment_stems(segment, query: str) -> frozenset:
    """Основы отрасли, которыми она названа в самом запросе. Пусто: запрос не об этой отрасли."""
    return (stemset(segment) & stemset(query)) - _SEGMENT_COMMON


def _segment(raw, index: int, query: str, taken: set) -> dict:
    """Необязательное поле темы segment: отрасль покупателя, под которую пишется отдельная страница. Отрасль названа в
    запросе вместе с услугой, одна страница на отрасль. Пустое поле не пишется, как pages: хеш прежних наборов не меняется."""
    value = _text(raw, "segment", index, False)
    if not value:
        return {}
    stems = segment_stems(value, query)
    # каждое слово отрасли есть в запросе: иначе спрос доказан для «клиник», а страница пишется для «ветеринарных клиник»
    whole = stemset(value) - _SEGMENT_COMMON <= stems
    if not stems or not whole or not stemset(query) - stems or any(stems <= x or x <= stems for x in taken):
        raise TopicSetError("bad_segment", index, "segment")
    taken.add(stems)
    if len(taken) > MAX_SEGMENTS:
        raise TopicSetError("too_many_segments", index, "segment")
    return {"segment": value}


def _service(raw, index: int, intent: str, segment: dict, taken: set) -> dict:
    """Необязательное поле темы service: услуга из анкеты, под которую пишется страница услуги, а не статья (раздел 5б).
    Читатель такой страницы выбирает исполнителя: намерение только «покупка», одна страница на услугу, с отраслью не вместе."""
    value = _text(raw, "service", index, False)
    if not value:
        return {}
    stems = stemset(value)
    if intent != "покупка" or segment or not stems or stems in taken:
        raise TopicSetError("bad_service", index, "service")
    taken.add(stems)
    if len(taken) > MAX_SERVICE_PAGES:
        raise TopicSetError("too_many_services", index, "service")
    return {"service": value}


def close_topics(a: frozenset, a_segment: frozenset, b: frozenset, b_segment: frozenset) -> bool:
    """Два запроса набора близки: одна это статья или две, решает человек. Страницы разных отраслей («продвижение сайта
    клиники» и «продвижение сайта магазина») и общая тема без отрасли это разные страницы, хотя слова почти те же."""
    if (a_segment and not a_segment <= b) or (b_segment and not b_segment <= a):
        return False
    return query_norm.jaccard(a, b) >= query_norm.SIMILARITY


_HOME_PATH = re.compile(r"/*((ru|en|uk|be|kk|uz|de|fr|es|zh)/*)?(index\.(html?|php))?", re.IGNORECASE)


def is_home(url) -> bool:
    """Главная: корень сайта, /index.html, /index.php и корень языка (/ru/); /it/ или /pr/ это раздел
    услуги, а не язык."""
    if not isinstance(url, str):
        return False
    _host, _slash, path = re.split(r"[?#]", url.split("://", 1)[-1])[0].partition("/")
    return _HOME_PATH.fullmatch(path) is not None


def home_head(url, title) -> frozenset | None:
    """Основы начала заголовка главной, до двоеточия, запятой, черты или тире: чему посвящен сайт целиком («Стоматология
    Улыбка в Казани: имплантация, брекеты» → стоматология, улыбка). Дальше обычно список услуг. Не главная: None."""
    if not is_home(url):
        return None
    return stemset(re.split(r"[:,;|•—–]|\s-\s", title if isinstance(title, str) else "", maxsplit=1)[0])


def covers(stems: frozenset, segment: frozenset, page: frozenset, page_segment: frozenset = frozenset(),
           head: frozenset | None = None) -> bool:
    """Своя страница уже отвечает на запрос. Для страницы отрасли это любая страница, где названы и отрасль, и хоть что-то
    еще из запроса («Клиенты для юристов: компании под вашу практику» для «поиск клиентов для юристов»); общая страница
    услуги без отрасли ее не заменяет. Обратно тоже: наша статья под отрасль (page_segment) общую тему услуги не закрывает.
    Слова «сайт», «услуга», «компания» сами по себе услугу не называют; но почти тот же
    заголовок («Сайты для клиник» для «создание сайта клиники») это та же страница, как и у обычной темы.
    head (home_head): страница главная. Ее заголовок перечисляет все услуги сразу, и слова темы внутри него еще не страница
    этой услуги. Главная отвечает на запрос, если заголовок почти тот же или все слова запроса в его начале."""
    if head is not None and not stems <= head and query_norm.jaccard(stems, page) < query_norm.SIMILARITY:
        return False
    if segment:
        return segment <= page and (bool((stems - segment - _SEGMENT_COMMON) & page) or _similar(stems, page))
    if not page_segment <= stems:
        return False
    return _similar(stems, page)


def without_demand(clean: dict) -> dict:
    """Проверенный набор без чисел спроса: по нему узнается тот же набор до и после замера Вордстата."""
    return {**clean, "topics": [{**t, "demand": None} for t in clean["topics"]]}


def hide_demand(card: dict) -> dict:
    """Карточка темы для кабинета внешнего клиента (решение владельца 28.12.2026, #1773): без числа Вордстата, запроса и
    снимка, без причины приоритета с этим числом и без пояснения автора набора (свободный текст, экран его не показывает)."""
    return {**card, "demand": None, "reason_external": None,
            "reasons": [r for r in card.get("reasons") or [] if not str(r).startswith(DEMAND_REASON)]}


def has_demand(topics) -> bool:
    return any(t.get("demand") for t in topics or [])


def validate_topic_set(body, today: date | None = None, measured: bool = False) -> dict:
    """Проверить набор тем (формат docs/STRATEGY.md, раздел 4). Возвращает чистый набор; ошибка: TopicSetError.
    Неверное поле отклоняет весь набор: частично загруженный набор выдавал бы пропуски за отказ темы.
    measured: набор пришел доставкой, где спрос ставит из снимка Вордстата упаковка (scripts/content_ext_pack.py), стерев
    все, что написал автор набора: только тогда число принимается и у набора от модели."""
    today = today or datetime.now(UTC).date()
    if not isinstance(body, dict) or set(body) - {"source", "generator", "brief_sha", "topics"}:
        raise TopicSetError("bad_body")
    source = body.get("source")
    if source not in SOURCES:
        raise TopicSetError("bad_source", None, "source")
    generator = body.get("generator") or ""
    if not isinstance(generator, str) or len(generator) > 100:
        raise TopicSetError("bad_value", None, "generator")
    generator = _CONTROL.sub("", generator).strip()
    brief_sha = body.get("brief_sha")
    if not isinstance(brief_sha, str) or not _SHA.fullmatch(brief_sha):
        raise TopicSetError("bad_value", None, "brief_sha")
    topics = body.get("topics")
    if not isinstance(topics, list) or not topics:
        raise TopicSetError("no_topics", None, "topics")
    if len(topics) > MAX_TOPICS:
        raise TopicSetError("too_many", None, "topics")
    clean = []
    segments: set = set()
    services: set = set()
    for i, raw in enumerate(topics):
        if not isinstance(raw, dict) or set(raw) - {"cluster", "query", "intent", "asset", "reason", "demand", "pages",
                                                     "segment", "service"}:
            raise TopicSetError("bad_topic", i)
        intent = raw.get("intent")
        if intent not in INTENTS:
            raise TopicSetError("bad_intent", i, "intent")
        query = _text(raw.get("query"), "query", i, True)
        segment = _segment(raw.get("segment"), i, query, segments)
        clean.append({
            "cluster": _text(raw.get("cluster"), "cluster", i, True),
            "query": query,
            "intent": intent,
            "asset": _text(raw.get("asset"), "asset", i, False),
            "reason": _text(raw.get("reason"), "reason", i, False),
            "demand": _demand(raw.get("demand"), i, today, source, measured),
            **_pages(raw.get("pages"), i),
            **segment,
            **_service(raw.get("service"), i, intent, segment, services),
        })
    out = {"source": source, "generator": generator, "brief_sha": brief_sha, "topics": clean}
    if len(canonical(out)) > MAX_BYTES:
        raise TopicSetError("too_large")
    return out


def canonical(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def sha(value) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


# ---------------------------------------------------------------- сборка

def _goals(brief: dict) -> dict:
    def field(name):
        v = brief.get(name)
        return v.strip() if isinstance(v, str) and v.strip() else None

    out = {}
    for name, label in (("goal", "Цель продвижения"), ("services", "Услуги и товары"), ("regions", "Регионы"),
                        ("audience", "Аудитория"), ("competitors", "Конкуренты")):
        value = field(name)
        out[name] = {"label": label, "value": value[:2000] if value else None,
                     "reason": None if value else "в анкете не заполнено"}
    return out


def _source_view(key: str, s: dict) -> dict:
    return {"key": key, "title": s.get("title"), "origin": s.get("origin"), "status": s.get("status"),
            "reason": s.get("reason"), "observed_at": s.get("observed_at"), "period": s.get("period"),
            "items": [{"label": i.get("label"), "value": i.get("value"), "unit": i.get("unit"),
                       "text": i.get("text")} for i in s.get("items") or [] if isinstance(i, dict)]}


# источники Google в «Здоровье сайта» (сборщик google_metrics, Issue #335) под прежними ключами стратегии
GOOGLE_SOURCES = (("gsc", "google_search", "Показы и клики в Google"),
                  ("ga4", "google_traffic", "Визиты по Google Analytics 4"))


def _state(health: dict | None, google: dict) -> list:
    """Текущее состояние: числа источников «Здоровья сайта» как есть (статус, период, дата), Яндекс, PageSpeed и Google
    (Search Console, GA4: те же строки, что на экране «Здоровье сайта», Issue #624, A9-18)."""
    out = []
    keep = ("search", "goals", "indexing", "speed")
    sources = (health or {}).get("sources") if isinstance(health, dict) else None
    by_key = {s.get("key"): s for s in sources or [] if isinstance(s, dict)}
    for key in keep:
        s = by_key.get(key)
        if s is None:
            out.append({"key": key, "title": key, "origin": None, "status": "no_data",
                        "reason": "health_unavailable", "observed_at": None, "period": None, "items": []})
            continue
        out.append(_source_view(key, s))
    for key, health_key, title in GOOGLE_SOURCES:
        s = by_key.get(health_key)
        if s is not None:
            out.append({**_source_view(key, s), "title": s.get("title") or title})
            continue
        selected = google.get(key)  # «Здоровье сайта» не собрано: числа неизвестны, а не «сбора нет»
        out.append({"key": key, "title": title, "origin": "Google", "status": "no_data" if selected else "not_connected",
                    "reason": "health_unavailable" if selected else None, "observed_at": None, "period": None,
                    "items": []})
    return out


def _site_actions(plan_row: dict | None) -> dict:
    """Срочные правки сайта из плана оптимизации того же адреса (#364). Плана нет: «нет данных»."""
    if not plan_row or not isinstance(plan_row.get("plan"), dict):
        return {"status": "no_data", "reason": plan_row.get("reason") if plan_row else "plan_missing", "built_at": None,
                "totals": None, "items": []}
    plan = plan_row["plan"]
    if plan.get("status") != "ok":
        return {"status": "no_data", "reason": "plan_no_data", "built_at": plan.get("built_at"), "totals": None,
                "items": []}
    items = [i for i in plan.get("items") or [] if isinstance(i, dict) and i.get("priority") in ("high", "medium")]
    return {"status": "ok", "reason": None, "built_at": plan.get("built_at"), "totals": plan.get("totals"),
            "items": [{"id": i.get("id"), "title": i.get("title"), "priority": i.get("priority"), "count": i.get("count"),
                       "of": i.get("of")} for i in items[:MAX_SITE_ACTIONS]]}


def _crawl_full(crawl: dict) -> bool:
    """Обход плана полный: не остановлен (очередь адресов пройдена до конца), ни одна своя страница не осталась без
    ответа (401, 403, 429, 5xx, таймаут: B2), ни одна ссылка не отброшена пределом списка, карта сайта прочитана целиком
    или ее нет. Число «найдено» не сравнивается: в него входят картинки и PDF карты, файлы по ссылкам (RSS) и ссылки на
    другие сайты, которые страницами сайта не являются (приемка PR 465, B4, N1-N3). Нет поля (план до этой правки): не
    полный."""
    return (not crawl.get("partial") and crawl.get("stop") is None and crawl.get("unreadable") == 0
            and crawl.get("links_dropped") == 0 and crawl.get("sitemap") in ("none", "complete"))


def _index_why(index: dict | None, crawl: dict, checked: int) -> str:
    """Почему список страниц неполный, простыми словами: что прочитано и чего не хватает (docs/STRATEGY.md, раздел 3а)."""
    if not index:
        return "обход сайта неполный (проверено %d страниц%s)" % (checked, _unanswered(crawl.get("unreadable")))
    parts = ["прочитано %d из %d адресов карты сайта и ссылок" % (index["read"], index["total"])]
    if index["unreadable"]:
        parts.append("не ответили %d" % index["unreadable"])
    if index["pending"]:
        parts.append("еще не прочитаны %d%s" % (index["pending"], ", чтение идет" if index.get("running") else
                                                  ": их прочитает следующий запуск плана оптимизации"))
    if index["sitemap_state"] == "none":
        parts.append("карты сайта нет, поэтому полнота по ней не проверяется")
    elif index["sitemap_state"] != "complete" or not index["sitemap"]:
        parts.append("карта сайта прочитана не вся")
    if index.get("lost"):
        parts.append("на прочитанных страницах видны не все свои ссылки (не видно: %d, страница прочитана не вся или "
                     "адрес глубже предела)" % index["lost"])
    if index["cut"]:
        parts.append("адресов больше предела списка")
    return "список страниц сайта %s (%s)" % ("почти полный" if index.get("near") else "неполный", ", ".join(parts))


def pages_state(plan_row: dict | None, index: dict | None) -> str:
    """Список страниц одним кодом (numbers, шаги, счетчики передачи): full, near (почти полный), none или почему
    неполный. Первые два допускают новые темы, как в `_own_pages`."""
    _, status, _, why = _own_pages(plan_row, [], index)
    if status == "ok":
        return "near" if why else "full"
    if status == "none" or not index:
        return "none" if status == "none" else "crawl_partial"
    if index["pending"]:
        return "reading" if index.get("running") else "unread"
    if index["sitemap_state"] == "none" or not index["sitemap"]:
        return "no_sitemap"
    if index["sitemap_state"] != "complete":
        return "sitemap_partial"
    if index["cut"]:
        return "list_cut"
    return "unanswered" if index["unreadable"] else "links_lost" if index["lost"] else "no_pages"


def _address(url: str) -> str:
    host, slash, path = url.split("://", 1)[-1].partition("/")
    return (host.lower().removeprefix("www.") + slash + path).rstrip("/")


def _nearest(pages: list, stems: frozenset, segment: frozenset, intent: str) -> dict | None:
    """Самая близкая своя страница под запрос, а не первая по списку: тему «лечение кариеса» закрывает страница услуги,
    а не общий список. Главный запрос сайта («стоматология») остается у главной, а не уходит на «Детскую стоматологию»,
    пока нет страницы почти с тем же заголовком. При равной близости: для покупки страница услуги, для остальных
    намерений статья."""
    found = [p for p in pages if covers(stems, segment, p["key"], p.get("segment", frozenset()), p.get("head"))]
    first = "page" if intent in PAGE_UPDATE_INTENTS else "article"

    def rank(p: dict) -> tuple:
        near = query_norm.jaccard(stems, p["key"])
        return near >= query_norm.SIMILARITY or stems <= (p.get("head") or frozenset()), near, p["kind"] == first

    return max(found, key=rank, default=None)


def _service_page(pages: list, stems: frozenset, service: frozenset) -> dict | None:
    """Своя страница, при которой страница услуги не нужна: страница этой услуги на сайте клиента (тот же признак, что на
    экране «Где появиться») или та, что уже написал движок. Обычная статья об услуге ее не заменяет (раздел 5б), пока
    запрос не тот же самый: два одинаковых запроса не пропустит и проверка статей."""
    from echo_api.service_pages import is_service_page  # модули ссылаются друг на друга

    def own(p: dict) -> bool:
        if stems in (p["key"], p.get("query")):
            return True
        if p["kind"] == "article":
            return query_norm.jaccard(service, p.get("service") or frozenset()) >= query_norm.SIMILARITY
        return is_service_page(p) and any(covers(s, frozenset(), p["key"], head=p.get("head")) for s in (stems, service))

    return max(filter(own, pages), key=lambda p: query_norm.jaccard(service, p["key"]), default=None)


def _own_pages(plan_row: dict | None, articles: list, index: dict | None = None):
    """Свои страницы для проверки дублей: индекс страниц сайта (карта сайта целиком и дочитывание, Issue #624), индекс
    обхода плана оптимизации того же адреса и статьи клиента. status: ok (список полный: индекс по карте сайта полный
    или почти полный, либо обход полный), partial (что-то прочитано, но не все), none (списка страниц нет). Только ok
    допускает «новую» статью (приемка схемы, Д1). Страницы под noindex тоже свои (Issue #624). Страница списка с адресом
    нашей статьи это статья, а не страница услуги: иначе тема по ней уходила бы человеку. why: чего не хватает в
    списке: причина для «нужна проверка», а при ok пробелы почти полного индекса (их видно в карточке темы)."""
    pages, seen, full, near = [], set(), False, False
    plan = (plan_row or {}).get("plan") if plan_row else None
    plan_ok = isinstance(plan, dict) and plan.get("status") == "ok"
    crawl = plan.get("crawl") if plan_ok and isinstance(plan.get("crawl"), dict) else {}
    plan_index = plan.get("pages") if plan_ok else None
    listed = []
    if isinstance(plan_index, list) and plan_index:
        full = _crawl_full(crawl)
        listed.extend(plan_index)
    if index:
        full = full or bool(index.get("complete"))
        near = not full and bool(index.get("near"))
        listed.extend(index.get("pages") or [])
    ours = {_address(a["url"]): a for a in articles if isinstance(a.get("url"), str)}
    for p in listed:
        if not isinstance(p, dict) or not isinstance(p.get("url"), str):
            continue
        address = _address(p["url"])
        if address in seen:
            continue
        seen.add(address)
        ours_here = ours.get(address)
        for text in (p.get("title"), p.get("h1")):
            stems = stemset(text)
            if stems:
                pages.append({"url": p["url"], "slug": ours_here.get("slug") if ours_here else None,
                              "title": p.get("title") or p.get("h1"), "key": stems,
                              "head": home_head(p["url"], text), "kind": "article" if ours_here else "page", "noindex": bool(p.get("noindex"))})
    checked = len(seen)
    status = "ok" if (full or near) and checked else "partial" if checked or index else "none"
    why = None if status == "ok" and not near else ("нет списка страниц сайта" if status == "none" else _index_why(index, crawl, checked))
    for a in articles:
        k = stemset(a.get("title"))
        if k:
            pages.append({"url": a.get("url"), "slug": a.get("slug"), "title": a.get("title"), "key": k,
                          "kind": "article", "noindex": False, "query": stemset(a.get("query")),
                          "service": stemset(a.get("service"))})
    return pages, status, checked, why


def _first_page(y: dict | None) -> bool:
    return bool(y) and bool(y.get("shows")) and y.get("position") is not None and y["position"] <= FIRST_PAGE


def _shown_text(y: dict, meta: dict) -> str:
    period = ("%s..%s" % (meta.get("period_from"), meta.get("period_to")) if meta.get("period_from")
              else "период не указан")
    clicks = "клики: нет данных" if y.get("clicks") is None else "кликов %s" % "{:,}".format(y["clicks"]).replace(",", " ")
    position = ("средняя позиция: нет данных" if y.get("position") is None
                else "средняя позиция %s" % ("%.1f" % y["position"]).replace(".", ","))
    head = "сайт уже на первой странице Яндекса" if _first_page(y) else "есть показы в Яндексе"
    return "%s: показов %s, %s, %s (%s, запросов: %d, Вебмастер)" % (
        head, "{:,}".format(y["shows"]).replace(",", " "), clicks, position, period, y["queries"])


def site_reach(health: dict | None) -> int:
    """Запрос с каким спросом сайту по силам: от REACH, а если Яндекс уже дает сайту больше переходов за 28 дней, то
    столько, сколько дает (последние собранные числа: день без сбора не должен менять порядок тем). Числа Google здесь не
    участвуют: политика говорит, что другого применения у них нет (site/lib/google-policy.mjs, решение 1507)."""
    sources = health.get("sources") if isinstance(health, dict) else None
    clicks = [i.get("value") for s in sources or [] if isinstance(s, dict) and s.get("key") == "search"
              for i in s.get("items") or [] if isinstance(i, dict) and i.get("key") == "clicks"]
    return max([REACH, *(c for c in clicks if isinstance(c, int))])


def _demand_points(topic: dict, reach: int, yandex: dict | None) -> tuple[float, bool]:
    """Вклад спроса темы в балл и широкий ли запрос. До порога больше спрос, выше тема; за порогом вклад убывает так же,
    как рос, но не ниже 1: тема выходит позже, а не пропадает. Сайт уже на первой странице Яндекса: запрос ему по силам.
    За порогом вклад не растет и не убывает у двух видов тем: записи о том же в каналах ниши набрали больше обычного
    (просмотры дадут и посты) и страница под отрасль (их мало, и пишем мы их под частые запросы)."""
    count = topic["demand"]["count"]
    if count <= reach or _first_page(yandex):
        return 1 + math.log10(count + 1), False
    if topic.get("segment") or topic_research.reach(topic.get("reason")):
        return 1 + math.log10(reach + 1), False
    return max(1.0, 1 + math.log10(reach + 1) - math.log10(count / reach)), True


def _points(topic: dict, services: frozenset, yandex: dict | None = None, meta: dict | None = None,
            learned: dict | None = None, reach: int = REACH) -> tuple[float, list]:
    reasons, score = [], 0.0
    d = topic.get("demand")
    if d is not None:
        points, wide = _demand_points(topic, reach, yandex)
        score += points
        reasons.append("%s %s в месяц%s (%s, %s%s, снято %s)" % (
            DEMAND_REASON, "{:,}".format(d["count"]).replace(",", " "),
            " по запросу «%s»" % d["phrase"] if d.get("phrase") else "", DEMAND_SOURCES[d["source"]], d["month"],
            ", " + d["region"] if d.get("region") else "", d["checked_at"]))
        if wide:
            reasons.append(WIDE_REASON)
    else:
        reasons.append("%s: нет данных" % DEMAND_REASON)
    score += INTENT_POINTS[topic["intent"]]
    reasons.append("намерение: %s" % INTENTS[topic["intent"]].lower())
    if services and topic["_stems"] & services:
        score += 1
        reasons.append("связана с услугами из анкеты")
    niche = topic_research.reach(topic.get("reason"))
    if niche:
        score += NICHE_POINTS if niche[0] > 1 else NICHE_POINTS / 2
        reasons.append(NICHE_REASON)
    if yandex is not None and yandex.get("shows"):
        # сайт уже показывается по этому запросу (популярные запросы Вебмастера, Issue #679, решение 153 предв.):
        # спрос подтвержден данными самого клиента; один балл, как связь с услугами, если сайт еще не на первой
        # странице (там новая статья спорна: решение темы в build)
        if not _first_page(yandex):
            score += YANDEX_POINTS
        reasons.append(_shown_text(yandex, meta or {}))
    if learned is not None:  # что дали статьи и прежние страницы той же группы тем (article_review)
        score += learned["points"]
        reasons.append(learned["reason"])
    return score, reasons


def _level(score: float) -> str:
    return "high" if score >= HIGH else "medium" if score >= MEDIUM else "low"


RANK = {"high": 0, "medium": 1, "low": 2}


def _unanswered(n) -> str:
    return ", не ответили %d" % n if isinstance(n, int) and n > 0 else ""


def _decide(card: dict, stems: frozenset, segment: frozenset, pages: list, page_status: str, why: str | None) -> None:
    # Генерация использует транслитерацию запроса как slug. Заголовок готовой статьи может отличаться.
    from echo_api.generation_input import translit

    slug = translit(card["query"])
    match = next((p for p in pages if slug and p["kind"] == "article" and p["slug"] == slug), None)
    if match is None:
        match = (_service_page(pages, stems, stemset(card["service"])) if card.get("service")
                 else _nearest(pages, stems, segment, card["intent"]))
    if match is not None:
        card["nearest"] = {"url": match["url"], "slug": match["slug"], "title": match["title"], "kind": match["kind"]}
        if match.get("noindex"):
            card["nearest"]["noindex"] = True
        what = "статья" if match["kind"] == "article" else "страница"
        if not card["asset"]:
            card["decision"], card["decision_reason"] = "refuse", "есть своя %s под этот запрос, а сделать новую статью полезнее пока нечем" % what
        elif match["kind"] == "page" and card["intent"] not in PAGE_UPDATE_INTENTS:
            card["decision"] = "check"
            card["decision_reason"] = ("похожая страница сайта есть, но у нее может быть другое намерение (например, "
                                       "страница услуги): решает человек, обновить ее или писать отдельно")
        else:
            card["decision"], card["decision_reason"] = "update", "есть своя %s под этот запрос: обновить ее, а не делать новую" % what
    elif not card["asset"]:
        card["decision"], card["decision_reason"] = "refuse", "не будем писать: пока нечем сделать статью полезнее других (нет таблицы, расчета или образца)"
    elif page_status == "none":
        card["decision"], card["decision_reason"] = "check", "нет списка страниц сайта: дубли со своими страницами проверить нельзя"
    elif page_status == "partial":
        card["decision"] = "check"
        card["decision_reason"] = "%s: своей страницы среди прочитанных нет, но она может быть среди остальных" % why
    else:
        card["decision"] = "new"
        card["decision_reason"] = "своей страницы под этот запрос не нашли" + ("; %s" % why if why else "")


def _apply_review(card: dict, review: dict | None) -> None:
    """Решение человека Echo AI по теме (Issue #624): «отказ» действует всегда (отказ не добавляет риска), «новая» только
    там, где правило ответило «нужна проверка» (найденную правилом свою страницу или статью человек не перекрывает).
    rule_decision: что ответило правило; review.applied: изменило ли решение человека итог."""
    card["rule_decision"] = card["decision"]
    if not review:
        return
    applied = False
    if review.get("decision") == "refuse" and card["decision"] != "refuse":
        card["decision"] = "refuse"
        card["decision_reason"] = "решение Echo AI: отказ" + (": %s" % review["reason"] if review.get("reason") else "")
        applied = True
    elif review.get("decision") == "new" and card["decision"] == "check":
        card["decision"] = "new"
        card["decision_reason"] = "решение Echo AI: новая статья (правило: %s)" % card["decision_reason"]
        applied = True
    card["review"] = {"decision": review.get("decision"), "reason": review.get("reason") or None, "at": review.get("at"),
                      "applied": applied}


def build(*, brief: dict, site_url: str, health: dict | None, plan_row: dict | None, topic_set: dict | None,
          articles: list, vetoes: dict, month_articles: int | None, brief_sha: str | None,
          google: dict | None = None, now: datetime | None = None, page_index: dict | None = None,
          reviews: dict | None = None, yandex: dict | None = None, month_note: str | None = None,
          pins: dict | None = None, writable: frozenset | None = None, feedback: dict | None = None,
          page_feedback: dict | None = None) -> dict:
    """Собрать стратегию. brief: данные анкеты; brief_sha: полный sha256 текущего облачного брифа; plan_row: {"plan":
    result плана того же адреса} или {"plan": None, "reason"}; topic_set: проверенный набор (validate_topic_set) с
    imported_at или None; articles: [{"title", "url"}] статей клиента; vetoes: ключ темы -> {"reason", "rejected_at"};
    month_articles: потолок статей в месяц из карточки клиента (не цель); page_index: индекс страниц сайта
    (site_index.summary, Issue #624) или None; reviews: ключ темы -> решение человека {"decision", "reason", "at"};
    yandex: популярные запросы Вебмастера (webmaster_queries.by_key, Issue #679) или None («нет данных»);
    month_note: причина «потолка нет», если она не «нет тарифа» (тариф назначен, но еще не начался);
    pins: ключ закрепленной темы -> {"slot": место в плане, "replaces": запрос замененной темы} (явная замена темы из
    резерва, приоритет 3 владельца 18.12.2026): закрепленная допущенная тема встает на свое место в плане.
    writable: ключи тем, по которым выгрузка даст задание автору (`strategy_next.writable`); новая тема вне них место в
    плане не занимает. None: без этой проверки (сборка клиента).
    feedback: выводы по группам тем из вышедших статей (article_review.topic_feedback) или None: меняют только очередность.
    page_feedback: то же по прежним страницам сайта (article_review.page_feedback); вывод по своим статьям важнее.
    Не бросает исключений на неожиданный вид входных данных плана и чисел."""
    stamp = (now or datetime.now(UTC)).strftime("%Y-%m-%dT%H:%M:%SZ")
    brief = brief if isinstance(brief, dict) else {}
    services = stemset(brief.get("services"))
    pages, page_status, pages_checked, why = _own_pages(plan_row, articles, page_index)
    reviews = reviews or {}
    y_keys = (yandex or {}).get("keys") or {}
    y_meta = (yandex or {}).get("meta") or {}
    by_articles = (feedback or {}).get("clusters") or {}
    by_pages = (page_feedback or {}).get("clusters") or {}
    learned = {**by_pages, **by_articles}
    reach = site_reach(health)
    topics_out, clusters = [], {}
    seen = {}  # ключ темы -> индекс в topics_out (дубли внутри набора)
    raw = list(topic_set.get("topics") or []) if topic_set else []
    from echo_api.generation_input import translit
    # статьи, написанные по темам отраслей этого же набора: узнаются по slug, как в _decide
    by_slug = {translit(t["query"]): segment_stems(t["segment"], t["query"]) for t in raw if t.get("segment")}
    for p in pages:
        if p["kind"] == "article" and p["slug"] and p["slug"] in by_slug:
            p["segment"] = by_slug[p["slug"]]
    kept: list = []  # (карточка, основы, основы отрасли, страница ли услуги) тем с уникальным ключом: близкие запросы
    brief_match = bool(topic_set) and topic_set.get("brief_sha") == brief_sha
    # дубль оставляет страницу услуги (без годного актива автору она не уйдет и статью не вытесняет), дальше тему с большим
    # спросом: сначала обходим их (нет данных в конце), порядок набора внутри
    def turn(t: dict) -> tuple:
        return service_first(t), -(t["demand"]["count"] if t.get("demand") else -1)

    order = sorted(range(len(raw)), key=lambda i: turn(raw[i]))
    for i in order:
        t = dict(raw[i])
        stems = stemset(t["query"])
        key = topic_key(t["query"])
        t["_stems"] = stems
        segment = segment_stems(t.get("segment"), t["query"])
        card = {"key": key, "cluster": t["cluster"], "query": t["query"], "intent": t["intent"],
                "intent_text": INTENTS[t["intent"]], "asset": t["asset"] or None, "reason_external": t["reason"] or None,
                "demand": t.get("demand"), "nearest": None, "decision": None, "decision_reason": None,
                "priority": None, "reasons": [], "vetoed": None, "page_check": page_status,
                "pages_checked": pages_checked}
        shown = y_keys.get(key) if key else None
        card["yandex"] = None if shown is None else {k: shown.get(k) for k in ("shows", "clicks", "queries", "position")}
        if t.get("segment"):
            card["segment"] = t["segment"]  # только у страниц отраслей: карточки и хеш прежних планов не меняются
        if t.get("service"):
            card["service"] = t["service"]
        score, reasons = _points(t, services, shown, y_meta, learned.get(topic_key(t["cluster"])), reach)
        if t.get("segment"):
            reasons.append("отдельная страница для отрасли: %s" % t["segment"])
        if t.get("service"):
            reasons.append("страница услуги: %s" % t["service"])
        card["priority"], card["reasons"], card["_score"] = _level(score), reasons, score
        if not key:
            card["decision"], card["decision_reason"] = "refuse", "в запросе нет значимых слов"
        elif key in seen:
            first = topics_out[seen[key]]
            card["decision"], card["decision_reason"] = "refuse", "дубль темы «%s» (словоформа, город или «цена»)" % first["query"]
        else:
            seen[key] = len(topics_out)
            page = bool(t.get("service"))  # страница услуги и статья о ней это разные страницы, хотя слова почти те же
            similar = next((o for o, o_stems, o_segment, o_page in kept
                            if page == o_page and close_topics(stems, segment, o_stems, o_segment)), None)
            if similar is not None:
                # как query-similar в проверке статей: близкие запросы разводит человек, а не правило (приемка PR 465)
                card["decision"] = "check"
                card["decision_reason"] = "похожа на тему «%s» (сходство запросов): решает человек, одна это статья или две" % similar["query"]
            else:
                _decide(card, stems, segment, pages, page_status, why)
                if card["decision"] == "new" and _first_page(shown):
                    # своей страницы в индексе не нашли, но Яндекс уже показывает сайт по этому запросу на первой
                    # странице: страница, вероятно, есть; до решения человека (Issue #624) новая статья не допускается
                    card["decision"] = "check"
                    card["decision_reason"] = FIRST_PAGE_REASON
            kept.append((card, stems, segment, page))
        _apply_review(card, reviews.get(key) if key else None)
        veto = vetoes.get(key) if key else None
        if veto is not None:
            card["vetoed"] = {"reason": veto.get("reason") or None, "at": veto.get("rejected_at")}
        topics_out.append(card)
    # кластеры: приоритет лучшей допущенной темы
    for card in topics_out:
        c = clusters.setdefault(card["cluster"], {"name": card["cluster"], "priority": None, "_score": -1.0,
                                                  "topics": [], "admitted": 0})
        c["topics"].append(card["key"] or card["query"])
        if card["decision"] in ("new", "update") and not card["vetoed"]:
            c["admitted"] += 1
            # балл темы бывает отрицательным (поправка группы): первая допущенная тема задает приоритет при любом балле
            if c["priority"] is None or card["_score"] > c["_score"]:
                c["_score"], c["priority"] = card["_score"], card["priority"]
    cluster_list = sorted(clusters.values(), key=lambda c: (c["priority"] is None, RANK.get(c["priority"], 3),
                                                            -c["_score"], c["name"]))
    for c in cluster_list:
        c["reason"] = ("допущено тем: %d из %d" % (c["admitted"], len(c["topics"])) if c["admitted"]
                       else "нет допущенных тем")
        del c["_score"]
    admitted = [c for c in topics_out if c["decision"] in ("new", "update") and not c["vetoed"]
                and (writable is None or c["decision"] != "new" or c["key"] in writable)]
    # Обновления не идут в генерацию статей. Явные замены клиента учитывает apply_pins ниже.
    admitted.sort(key=lambda c: (c["decision"] != "new", RANK[c["priority"]], -c["_score"],
                                 -(c["demand"]["count"] if c["demand"] else -1), c["query"]))
    admitted = _spread_pages(_take_turns(admitted, _written(articles), pins or {}), month_articles)
    if topic_set is None:
        plan = {"status": "no_data", "reason": "набор тем еще не загружен", "month_articles": month_articles, "topics": []}
    elif not brief_match:
        plan = {"status": "no_data", "reason": "набор тем сделан по прежней версии анкеты: нужен новый набор",
                "month_articles": month_articles, "topics": []}
    elif month_articles is None:
        plan = {"status": "no_data", "reason": month_note or "нет тарифа: потолок статей в месяц берется из тарифа клиента",
                "month_articles": None,
                "topics": []}
    elif not admitted:
        plan = {"status": "no_data", "reason": "нет допущенных тем", "month_articles": month_articles, "topics": []}
    else:
        in_plan = apply_pins([c["key"] for c in admitted], pins or {}, month_articles)
        plan = {"status": "ok", "reason": None if len(admitted) >= month_articles else
                "допущенных тем меньше потолка статей в месяц: план короче, объем не цель", "month_articles": month_articles,
                "topics": in_plan}
        for card in topics_out:
            if card["key"] in in_plan and card["key"] in (pins or {}):
                card["pinned"] = {"replaces": (pins or {})[card["key"]].get("replaces")}
    for card in topics_out:
        del card["_score"]
    in_set = {topic_key(name) for name in clusters}  # группы прежних наборов в сводке поправок не считаем
    topics_out.sort(key=lambda c: (c["decision"] not in ("new", "update"), RANK[c["priority"]], c["query"]))
    return {"v": VERSION, "built_at": stamp, "site_url": site_url, "goals": _goals(brief),
            "state": _state(health, google or {}), "site_actions": _site_actions(plan_row),
            "pages": {"status": page_status, "checked": pages_checked, "index": None if not page_index else {
                k: page_index.get(k) for k in ("complete", "near", "total", "sitemap", "sitemap_state", "cut", "read",
                                               "unreadable", "lost", "pending", "running", "finished_at")}},
            "yandex_queries": {"status": "no_data"} if yandex is None else {
                "status": y_meta.get("status"), "period_from": y_meta.get("period_from"),
                "period_to": y_meta.get("period_to"), "fetched_at": y_meta.get("fetched_at"),
                "count": y_meta.get("count"), "matched": sum(1 for c in topics_out if c.get("yandex"))},
            "article_feedback": {k: (feedback or {}).get(k) for k in ("reason", "from", "to")} | {
                "status": (feedback or {}).get("status") or "no_data",
                "groups": {v: sum(1 for k, c in by_articles.items() if c["verdict"] == v and k in in_set)
                           for v in ("leads", "visits", "silent")}},
            "page_feedback": {k: (page_feedback or {}).get(k) for k in ("reason", "from", "to")} | {
                "status": (page_feedback or {}).get("status") or "no_data",
                "groups": {v: sum(1 for k, c in by_pages.items() if c["verdict"] == v and k not in by_articles)
                           for v in ("leads", "visits")}},
            "clusters": cluster_list, "topics": topics_out,
            "month_plan": plan, "brief_sha": brief_sha, "topic_set": None if topic_set is None else {
                "source": topic_set.get("source"), "generator": topic_set.get("generator") or None,
                "imported_at": topic_set.get("imported_at"), "count": len(raw), "brief_match": brief_match},
            "decisions": DECISIONS, "note": NOTE}


def _written(articles: list) -> dict:
    """{ключ группы: сколько статей уже написано}. Группу статьи дает вызывающий (article_review.topics_by_slug): она
    известна и по прежним наборам тем, в новом наборе написанных тем уже нет."""
    out: dict[str, int] = {}
    for a in articles:
        if a.get("cluster"):
            key = topic_key(a["cluster"])
            out[key] = out.get(key, 0) + 1
    return out


def _take_turns(cards: list, written: dict, pinned=()) -> list:
    """Темы для новых статей с одинаковым баллом и спросом берем по очереди из разных групп: первой ту, где статей меньше.
    Раньше такую ничью решал алфавит, и план месяца мог целиком уйти в одну группу, а об остальных движок ничего не
    узнавал. Закрепленные темы (pinned, ключи) займут место в плане сами: их группы считаем сразу."""
    new = [c for c in cards if c["decision"] == "new"]
    group = {c["cluster"]: topic_key(c["cluster"]) for c in new}
    count = dict(written)
    for c in new:
        if c["key"] in pinned:
            count[group[c["cluster"]]] = count.get(group[c["cluster"]], 0) + 1
    out = []
    for _rank, same in itertools.groupby(new, lambda c: (c["priority"], c["_score"], (c["demand"] or {}).get("count"))):
        left = list(same)
        while left:
            chosen = min(left, key=lambda c: count.get(group[c["cluster"]], 0))
            left.remove(chosen)
            out.append(chosen)
            if chosen["key"] not in pinned:
                count[group[chosen["cluster"]]] = count.get(group[chosen["cluster"]], 0) + 1
    return out + [c for c in cards if c["decision"] != "new"]


def service_first(t: dict) -> int:
    """Чья очередь у тем с одним запросом: страница услуги, статья, страница услуги без годного актива (ее не напишут)."""
    return 1 if not t.get("service") else 0 if len(t.get("asset") or "") >= ASSET_MIN else 2


def _spread_pages(cards: list, cap: int | None) -> list:
    """Новые страницы услуг и отраслей в плане месяца, каждые не больше чем на треть. Страницы услуг идут первыми: запрос
    с ценой ищут реже общего, и по баллу они ждали бы месяцами, а именно их нейросетям не хватает (раздел 5б).
    У запроса с отраслью балл высокий, эти стоят по баллу. Лишние тех и других ждут за остальными новыми
    статьями. Других тем нет: порядок прежний."""
    first = max(1, (cap or 0) // SEGMENT_SHARE)
    new = [c for c in cards if c["decision"] == "new"]
    services, segments = ([c for c in new if c.get(k)] for k in ("service", "segment"))
    lead, over = services[:first], {id(c) for c in services[first:] + segments[first:]}
    rest = [c for c in new if not any(c is x for x in lead)]
    return (lead + [c for c in rest if id(c) not in over] + [c for c in rest if id(c) in over]
            + [c for c in cards if c["decision"] != "new"])


def apply_pins(keys: list, pins: dict, cap: int) -> list:
    """Темы плана месяца: допущенные по порядку важности без закрепленных, закрепленные допущенные темы встают на свое
    место (`slot`, с нуля; дальше конца списка: в конец), затем потолок статей в месяц (закрепленная тема не уходит за потолок: ее место не дальше последнего места плана, пока
    закреплений не больше потолка). Закрепленная тема, которая не
    допущена (отклонена, отказ, уже не в наборе), игнорируется: ее место занимает следующая по важности."""
    allowed = set(keys)
    pinned = sorted((k for k in pins if k in allowed), key=lambda k: (pins[k].get("slot", 0), k))
    out = [k for k in keys if k not in set(pinned)]
    last = -1
    for i, k in enumerate(pinned):  # по возрастанию места; два закрепления на одно место идут друг за другом
        pos = min(max(int(pins[k].get("slot", 0)), last + 1), len(out))
        pos = min(pos, max(cap - (len(pinned) - i), last + 1))  # потолок ниже места: тема встает в пределах плана
        out.insert(pos, k)
        last = pos
    return out[:cap]


def cards_by_key(topics: list) -> dict:
    """Карточка темы по ключу. У дублей внутри набора ключ один, а место в плане и решения относятся к самой теме, а не к
    ее дублю с отказом: берем допущенную карточку, затем ту, которой отказало не правило, затем первую."""
    def rank(card):
        if card.get("decision") in ("new", "update"):
            return 0
        return 1 if card.get("rule_decision", card.get("decision")) != "refuse" else 2

    out: dict = {}
    for card in topics:
        key = card.get("key")
        if key and (key not in out or rank(card) < rank(out[key])):
            out[key] = card
    return out


def plan_sha(result: dict) -> str:
    """Хеш плана месяца: что именно согласовано (карточки тем плана целиком, не только ключи)."""
    by_key = cards_by_key(result.get("topics") or [])
    plan = result.get("month_plan") or {}
    cards = [{k: by_key[key].get(k) for k in ("key", "cluster", "query", "intent", "asset", "demand", "nearest",
                                               "decision")}
             | {k: by_key[key][k] for k in ("segment", "service") if by_key[key].get(k)} for key in plan.get("topics") or [] if key in by_key]
    return sha({"month_articles": plan.get("month_articles"), "cards": cards, "site_url": result.get("site_url"),
                "brief_sha": result.get("brief_sha")})
