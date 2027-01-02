"""Какие статьи на деле страницы услуг (docs/STRATEGY.md, раздел 5б) и предложения вообще: вместе со страницами под
отрасли (раздел 5а, `article.segment`). Предложение это не материал для чтения.

Такую страницу не берет лента Дзена, и анонс сервер из нее не собирает: рассказ об услуге в Telegram и Threads не
публикуем (docs/SOCIAL-POSTS.md, раздел 1а). У страницы услуги отдельного столбца нет: признак дает набор тем, по
которому статья написана, то есть последний загруженный до нее. Наборы только добавляются, поэтому ответ со временем
не меняется: страница не вернется в ленту, а прежняя статья не выпадет из нее, если такой же запрос позже отдадут
услуге.
"""
from sqlalchemy import case, cast, column, func, select, true
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from echo_api.models import StrategyTopicSet


def ids(db: Session, client_id, articles) -> frozenset:
    """Номера страниц услуг среди `articles` (нужны id, slug, created_at)."""
    from echo_api import strategy as st  # модули ссылаются друг на друга
    from echo_api.generation_input import translit

    topics = case((func.jsonb_typeof(StrategyTopicSet.topics) == "array", StrategyTopicSet.topics),
                  else_=cast([], JSONB))
    t = func.jsonb_array_elements(topics).table_valued(column("value", JSONB), name="t")
    query, service = t.c.value["query"].astext, func.coalesce(t.c.value["service"].astext, "")
    own = StrategyTopicSet.client_id == client_id
    slugs = {q: translit(q) for q in db.scalars(select(query).select_from(StrategyTopicSet).join(t, true())
                                               .where(own, service != "").distinct()) if q}
    wanted = {a.slug for a in articles} & set(slugs.values())
    if not wanted:
        return frozenset()
    rows = db.execute(select(query, t.c.value, StrategyTopicSet.imported_at, StrategyTopicSet.id).select_from(
        StrategyTopicSet).join(t, true()).where(own, query.in_([q for q, slug in slugs.items() if slug in wanted]))
        .order_by(StrategyTopicSet.imported_at, StrategyTopicSet.id)).all()
    found = set()
    for a in articles:
        before = [(topic, n) for q, topic, at, n in rows if slugs[q] == a.slug and at <= a.created_at]
        # запрос стоит в наборе дважды: порядок строк не важен, тему выбирает то же правило, что у плана
        if before and min((x for x, n in before if n == before[-1][1]), key=st.service_first).get("service"):
            found.add(a.id)
    return frozenset(found)


def is_page(db: Session, article) -> bool:
    return article.id in ids(db, article.client_id, [article])


def offer_ids(db: Session, client_id, articles) -> frozenset:
    """Номера страниц под отрасль или услугу среди `articles` (нужны id, slug, created_at, segment)."""
    return ids(db, client_id, articles) | {a.id for a in articles if a.segment}


def is_offer(db: Session, article) -> bool:
    """Страница под отрасль или услугу: предложение, в ленту Дзена не идет, анонс сервер из нее не собирает."""
    return bool(article.segment) or is_page(db, article)
