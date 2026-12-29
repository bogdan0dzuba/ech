"""Набор тем клиента моделью: сообщения и сборка JSON (Issue #625). Чистые функции без сети, ключей, git и записи файлов.

Формат набора: docs/STRATEGY.md, раздел 4; правила тем: docs/CONTENT-GENERATION.md, раздел 2б. Модель возвращает только
темы, служебные поля (source, generator, brief_sha) ставит код. Темы под уже написанное и под свои страницы, повторы и темы
без актива отбрасываются теми же правилами, что у сервера (echo_api.strategy, check_topic_set.py), до загрузки.

Порции. Ответ до MAX_TOKENS вместе с рассуждением модели. Тема в пределах длин задания это до 400 знаков JSON, около 180
токенов; 25 тем это до 4500 токенов. Больший набор собирается порциями: темы прошлых порций передаются в have_queries
следующей, итог собирает merge_sets.
"""
from __future__ import annotations

import hashlib
import re

import check_articles as ca
import check_topic_set as cts
import topic_value as tv
from author_editor import data_rule, fence_all, load_one_json

st, pii, query_norm = cts.st, cts.pii, cts.query_norm

MAX_PER_CALL = 25
MAX_TOKENS = 12288
MAX_ANSWER_CHARS = 60_000
MAX_LISTED = 300  # строк списка страниц, статей и запросов в сообщении; отсев кодом идет по полным спискам
TOPIC_FIELDS = ("cluster", "query", "intent", "asset", "reason")  # строки; сверх них необязательное поле pages


class TopicsError(ValueError):
    """Ответ модели не дал набора: формат, обрыв или ни одной пригодной темы."""


def pages_of(pages_tsv: str) -> list:
    """Свои страницы из текста site-pages.tsv: [(url, title, h1)], как check_topic_set.read_pages."""
    out = []
    for line in (pages_tsv or "").splitlines():
        if line.strip() and not line.startswith("#"):
            out.append(tuple((line.split("\t") + ["", ""])[:3]))
    return out


def portions(total: int) -> list:
    """Размеры порций на набор из total тем (1-200): [25, 25, 10]."""
    if not 1 <= total <= st.MAX_TOPICS:
        raise ValueError(f"тем от 1 до {st.MAX_TOPICS}")
    return [min(MAX_PER_CALL, total - i) for i in range(0, total, MAX_PER_CALL)]


def _line(text: str, limit: int = 160) -> str:
    return re.sub(r"\s+", " ", st.clean(str(text))).strip()[:limit]


def topic_messages(brief: str, pages_tsv: str, have_titles: list, have_queries: list, count: int, *,
                   nonce: str | None = None) -> list:
    """Сообщения модели на одну порцию тем. have_titles: заголовки написанных статей; have_queries: запросы плана, статей и
    прошлых порций."""
    if not 1 <= count <= MAX_PER_CALL:
        raise ValueError(f"тем за один вызов от 1 до {MAX_PER_CALL}")
    pages = [" | ".join(x for x in (str(n), _line(u), _line(t), _line(h) if h != t else "") if x)
             for n, (u, t, h) in enumerate(pages_of(pages_tsv)[:MAX_LISTED], 1)]
    nonce, data = fence_all([
        ("БРИФ", brief),
        ("СТРАНИЦЫ САЙТА", "\n".join(pages) or "нет"),
        ("НАПИСАННЫЕ СТАТЬИ", "\n".join([_line(t) for t in have_titles][-MAX_LISTED:]) or "нет"),
        ("ЗАНЯТЫЕ ЗАПРОСЫ", "\n".join([_line(q) for q in have_queries][-MAX_LISTED:]) or "нет"),
    ], nonce)
    system = f"""Ты составляешь темы статей для сайта компании. {data_rule(nonce)}

Правила:
- Темы только по услугам, товарам и регионам брифа. Каждая тема отвечает на реальный вопрос будущего клиента, а не существует ради ключевого слова.
- У каждой темы свой актив: таблица, расчет, шаблон или чек-лист из фактов и цен брифа. Нельзя собрать: такую тему не предлагай.
- asset начинается с источника ценности, слова в «» взяты из брифа дословно ({", ".join(tv.FACTS)}; из других разделов только строка с числом), одно предложение брифа не больше чем у {tv.QUOTE_TOPICS} тем: «Данные компании: «слова брифа»; что будет в статье», «Свой расчет: «слова брифа с числом»; что считаем» или «Разбор случая: «слова брифа о том, что сделали»; что из него видно». Своего источника нет: «Общая тема: что будет в статье», таких не больше {tv.GENERAL_MAX}.
- Одна тема на одно намерение. Не повторяй страницы сайта, написанные статьи и занятые запросы, в том числе другой словоформой, городом, «цена», «стоимость», «купить», «как выбрать в этом году».
- Темы порции не похожи друг на друга: у каждой свои значимые слова в запросе.
- Подборку и рейтинг компаний («лучшие агентства», «топ-10 студий») не предлагай: клиент в ней сам участник. Вместо нее «как выбрать».
- Медицина, право, финансы, безопасность людей: только если в брифе есть строка «Специалист: <роль>».
- Без обещаний позиций, трафика и результата, без личных имен, телефонов и адресов, без чисел спроса (они тебе неизвестны), без буквы е с двумя точками, без угловых скобок и кавычек внутри значений, кроме «» у слов брифа в asset.
- Мало фактов в брифе: дай меньше тем, а не общие темы сверх предела.

Поля темы, все строки в одну строку:
- cluster: услуга или товар брифа, до 40 знаков, одинаково для тем одной услуги;
- query: поисковый запрос, как его пишет человек, строчными, до 80 знаков;
- intent: одно из слов {", ".join(st.INTENTS)};
- asset: источник ценности и что будет в статье, 20-250 знаков;
- reason: зачем тема клиенту, одна фраза до 100 знаков;
- pages: номера строк из СТРАНИЦЫ САЙТА, до {st.MAX_TOPIC_PAGES}, где страница про ту же услугу, что cluster. Главную и общие страницы не называй. Таких нет: [].

Ответ: строго один объект JSON без текста до и после, других полей нет:
{{"topics": [{{"cluster": "...", "query": "...", "intent": "обучение", "asset": "Данные компании: «...»; ...", "reason": "...", "pages": [1]}}]}}"""  # noqa: E501
    return [{"role": "system", "content": system},
            {"role": "user", "content": f"{data}\n\nПредложи до {count} новых тем и верни один JSON."}]


def _tidy(raw: dict) -> dict:
    """Знаки, которые не примет план тем (load_plan: управляющие, кавычки, < >), и букву е с двумя точками убирает код, а не повтор вызова."""
    return {k: _line(re.sub(r"[<>\"]", "", raw.get(k) or ""), 10_000).replace("ё", "е").replace("Ё", "Е") for k in TOPIC_FIELDS}


def filter_topics(topics: list, pages_tsv: str = "", have_titles: list = (), have_queries: list = (),
                  brief: str | None = None) -> tuple[list, list]:
    """(пригодные темы, отброшенные [(запрос, причина)]). Правила сервера (strategy) и check_topic_set, но вместо «нужна
    проверка» тема отбрасывается: человека, который решил бы, в этом пути нет."""
    pages = [(st.stemset(text), st.home_head(u, text)) for u, t, h in pages_of(pages_tsv) for text in (t, h)]
    titles = [s for s in map(st.stemset, have_titles) if s]
    taken = [s for s in map(st.stemset, have_queries) if s]
    kept, dropped = [], []
    for raw in topics:
        links = raw.get("pages") if isinstance(raw, dict) else None
        if links is not None:
            raw = {k: v for k, v in raw.items() if k != "pages"}
        if not isinstance(raw, dict) or set(raw) - set(TOPIC_FIELDS) or not all(isinstance(v, str) for v in raw.values()):
            dropped.append(("", "поля темы не по формату"))
            continue
        t = _tidy(raw)
        stems = st.stemset(t["query"])
        text = " ".join((t["query"], t["asset"], t["reason"]))
        reason = None
        if any(len(t[k]) > st.LIMITS[k] for k in ("cluster", "query", "asset", "reason")):
            reason = "поле длиннее допустимого"
        elif not t["cluster"]:
            reason = "нет кластера"
        elif not stems:
            reason = "в запросе нет значимых слов"
        elif t["intent"] not in st.INTENTS:
            reason = "неизвестное намерение"
        elif len(t["asset"]) < cts.ASSET_MIN:
            reason = "нет актива"
        elif brief is not None and tv.problems([t["asset"]], brief):  # до сверки запросов: негодная тема запрос не занимает
            reason = "нет источника ценности"
        elif any(pii.kinds(t[k], names=False) for k in ("query", "asset", "reason", "cluster")):
            reason = "похоже на персональные данные"
        elif cts.ranking(t["query"]) or cts.ranking(t["asset"]):
            reason = "подборка компаний"
        elif any(kind for kind, _ in ca.promises(text)):
            reason = "обещание результата"
        elif any(query_norm.jaccard(stems, s) >= query_norm.SIMILARITY for s in taken):
            reason = "повтор или близкая тема"
        elif any(st._similar(stems, s) for s in titles):
            reason = "статья уже написана"
        elif any(st.covers(stems, frozenset(), s, head=head) for s, head in pages if s):
            reason = "есть своя страница"
        if reason:
            dropped.append((t["query"][:200], reason))
            continue
        taken.append(stems)
        kept.append({**t, "pages": links} if links else t)
    return kept, dropped


def parse_topics(text: str) -> list:
    """Сырые темы из ответа модели: строго {"topics": [...]}, иначе TopicsError."""
    data = load_one_json(text, MAX_ANSWER_CHARS, TopicsError)
    if not isinstance(data, dict) or set(data) != {"topics"} or not isinstance(data["topics"], list):
        raise TopicsError("нужно ровно поле topics со списком тем")
    return data["topics"]


def _link(topics: list, pages_tsv: str) -> list:
    """Номера строк списка страниц в поле pages заменить адресами из site-pages.tsv. Негодный номер или адрес
    отбрасывается без темы: привязка только уточняет очередность."""
    urls = [u for u, _, _ in pages_of(pages_tsv)[:MAX_LISTED]]
    out = []
    for t in topics:
        if isinstance(t, dict) and "pages" in t:
            raw = t["pages"] if isinstance(t["pages"], list) else []
            found = [urls[n - 1] for n in raw if type(n) is int and 1 <= n <= len(urls)]
            t = {**t, "pages": [u for u in dict.fromkeys(found) if st.page_url_ok(u)][:st.MAX_TOPIC_PAGES]}
        out.append(t)
    return out


def _envelope(topics: list, sha: str, generator: str) -> dict:
    if not topics:
        raise TopicsError("пригодных тем нет")
    body = {"source": "model", "generator": generator, "brief_sha": sha, "topics": topics}
    try:
        try:
            clean = st.validate_topic_set(body)
        except st.TopicSetError as e:
            if e.code != "too_large":
                raise
            # длинные адреса страниц не должны стоить всего набора
            clean = st.validate_topic_set({**body, "topics": [{k: t[k] for k in TOPIC_FIELDS} for t in topics]})
    except st.TopicSetError as e:
        raise TopicsError(f"набор не прошел проверку сервера: {e.code}") from None
    # [] пишем и без привязки: набор, где поля pages нет ни у одной темы, check_topic_set не примет
    return {**clean, "topics": [{**{k: v for k, v in t.items() if k != "demand"}, "pages": t.get("pages", [])}
                                for t in clean["topics"]]}


def build_set(text: str, brief_bytes: bytes, generator: str, *, pages_tsv: str = "", have_titles: list = (),
              have_queries: list = (), linked: bool = True) -> dict:
    """Набор из ответа модели на одну порцию. linked: список страниц тот же, что видела модель (иначе ее номера страниц
    не читаются). brief_bytes: байты файла brief-public.md. Негодные темы отброшены (причины дает
    filter_topics); ни одной годной: TopicsError."""
    brief = brief_bytes.decode("utf-8", "replace")
    kept, _ = filter_topics(_link(parse_topics(text), pages_tsv if linked else ""), pages_tsv, have_titles, have_queries, brief)
    return _envelope(valued(kept, brief), hashlib.sha256(brief_bytes).hexdigest(), generator)


def valued(topics: list, brief: str) -> list:
    """Темы с источником ценности (topic_value): пределы считаются на все темы сразу."""
    bad = {i for i, _ in tv.problems([t["asset"] for t in topics], brief)}
    return [t for i, t in enumerate(topics) if i not in bad]


def merge_sets(sets: list, *, pages_tsv: str = "", have_titles: list = (), have_queries: list = (),
               limit: int = st.MAX_TOPICS, brief: str) -> dict:
    """Один набор из порций: порядок сохраняется, повторы и близкие темы между порциями отсеиваются, не больше limit тем.
    Порции по разным брифам не объединяются. brief: в разных порциях бывают куски одного его предложения."""
    if not sets:
        raise TopicsError("нет порций")
    if len({s["brief_sha"] for s in sets}) != 1:
        raise TopicsError("порции сделаны по разным версиям брифа")
    if not 1 <= limit <= st.MAX_TOPICS:
        raise ValueError(f"limit от 1 до {st.MAX_TOPICS}")
    kept, _ = filter_topics([t for s in sets for t in s["topics"]], pages_tsv, have_titles, have_queries)
    return _envelope(valued(kept, brief)[:limit], sets[0]["brief_sha"], sets[0]["generator"])
