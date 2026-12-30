"""Какие статьи на деле страницы услуг (docs/STRATEGY.md, раздел 5б): предложение, а не материал для чтения.

Такую страницу не берет лента Дзена в нашем блоге, и анонс сервер из нее не собирает: рассказ об услуге в Telegram и
Threads не публикуем (docs/SOCIAL-POSTS.md, раздел 1а). Отдельного столбца нет: признак дает набор тем, по которому
статья написана, то есть последний загруженный до нее. Наборы только добавляются, поэтому ответ со временем не меняется:
страница не вернется в ленту, а прежняя статья не выпадет из нее, если такой же запрос позже отдадут услуге.
"""
from sqlalchemy import case, cast, column, func, select, true
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from echo_api.models import StrategyTopicSet


def ids(db: Session, client_id, articles) -> frozenset:
    """Номера страниц услуг среди `articles` (нужны id, slug, created_at)."""
    from echo_api.generation_input import translit  # модули ссылаются друг на друга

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
    rows = db.execute(select(query, service, StrategyTopicSet.imported_at).select_from(StrategyTopicSet).join(
        t, true()).where(own, query.in_([q for q, slug in slugs.items() if slug in wanted]))
        .order_by(StrategyTopicSet.imported_at, StrategyTopicSet.id)).all()
    found = set()
    for a in articles:
        before = [s for q, s, at in rows if slugs[q] == a.slug and at <= a.created_at]
        if before and before[-1]:
            found.add(a.id)
    return frozenset(found)


def is_page(db: Session, article) -> bool:
    return article.id in ids(db, article.client_id, [article])
