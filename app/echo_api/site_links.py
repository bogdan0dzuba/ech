"""Страницы сайта клиента, с которых стоит поставить ссылку на новую статью (Issue #971, решение 1003). Чистые функции.

Откуда данные: сохраненный план оптимизации (SitePlan.result): индекс страниц `pages` (адрес, title, h1, noindex; решение
452) и блок `links` (входящие ссылки страниц, состояние вышедших статей; site_plan.links_block). Ничего не запрашивается у
сайта, моделей нет: сопоставление идет по основам слов (query_norm: русский Snowball без служебных, коммерческих и
географических слов, как у стратегии и проверки статей), так тема статьи и тема страницы считаются одинаково.

Правила честности: подбор только по полному обходу (блок `links` со status ok); неполный или без данных: «нет данных» с
причиной, а не список наугад. Это рекомендация для человека: страница выбрана по словам в title и h1, не по смыслу текста.
"""
from echo_api import query_norm

LIMIT = 3  # страниц в ответе
MIN_SHARE = 1 / 3  # доля основ темы, которая должна совпасть с title и h1 страницы
MAX_TOPIC = 200
MAX_WORDS = 5


def _key(url):
    from echo_api import site_plan  # одно правило «та же страница» с планом оптимизации (без схемы, www и слеша)

    return site_plan._key(url)


def _matched_words(text, topic_stems):
    """Слова title и h1 страницы, чья основа совпала с темой (для объяснения админу), без повторов, не больше MAX_WORDS."""
    words = []
    for token in query_norm.tokens(text):
        if token in query_norm.STOP_WORDS or token in words:
            continue
        if query_norm.stems([token])[0] in topic_stems:
            words.append(token)
    return words[:MAX_WORDS]


def suggest(plan, topic, article_url=None, linked_from=(), limit=LIMIT):
    """2-3 страницы сайта для ссылки на статью по теме. plan: результат плана (с `pages` и `links`). article_url: адрес самой
    статьи (она в список не попадает). linked_from: страницы, которые уже ссылаются на статью (не предлагаются повторно).
    Возвращает {status ok|no_data, reason, pages: [{url, title, h1, inbound, matched, share}]}.
    Порядок: больше совпавших основ темы, затем больше входящих ссылок (страница, на которую ссылаются, лучше передает вес),
    затем адрес. Страницы с noindex, оболочки со скриптом (в `links.pages` их нет) и сама статья исключены."""
    topic = (topic if isinstance(topic, str) else "")[:MAX_TOPIC]
    if not isinstance(plan, dict) or plan.get("status") != "ok":
        return {"status": "no_data", "reason": "план оптимизации сайта еще не собран", "pages": []}
    links = plan.get("links")
    if not isinstance(links, dict) or links.get("status") != "ok":
        reason = (links or {}).get("reason") if isinstance(links, dict) else None
        return {"status": "no_data", "reason": reason or "входящие ссылки не посчитаны: нужен полный обход сайта", "pages": []}
    stems = query_norm.query_stemset(topic)
    if not stems:
        return {"status": "no_data", "reason": "в теме нет значимых слов", "pages": []}
    inbound = {_key(p["url"]): p for p in links.get("pages") or [] if isinstance(p, dict) and isinstance(p.get("url"), str)}
    skip = {_key(u) for u in linked_from if isinstance(u, str)}
    if article_url:
        skip.add(_key(article_url))
    found = []
    for page in plan.get("pages") or []:
        if not isinstance(page, dict) or not isinstance(page.get("url"), str) or page.get("noindex"):
            continue
        key = _key(page["url"])
        info = inbound.get(key)
        if info is None or key in skip:
            continue  # нет в блоке входящих ссылок: оболочка, закрыта от индексации или не из этого обхода
        text = "%s %s" % (page.get("title") or "", page.get("h1") or "")
        common = stems & query_norm.query_stemset(text)
        share = len(common) / len(stems)
        if not common or share < MIN_SHARE:
            continue
        found.append((len(common), info["inbound"], page["url"], {
            "url": page["url"], "title": page.get("title"), "h1": page.get("h1"), "inbound": info["inbound"],
            "matched": _matched_words(text, common), "share": round(share, 2)}))
    found.sort(key=lambda r: (-r[0], -r[1], r[2]))
    rows = [r[3] for r in found[:max(1, min(int(limit), 10))]]
    return {"status": "ok", "reason": None if rows else "подходящих по словам страниц нет", "pages": rows}
