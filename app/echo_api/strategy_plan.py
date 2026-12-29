"""План месяца в кабинете клиента: плановые даты, резерв тем, статус подготовки по каждой теме (приоритет 3 владельца
18.12.2026, docs/STRATEGY.md, раздел 6е).

Читает только факты базы и ничего не пишет. Версия стратегии неизменна: все, что зависит от сегодняшнего дня или от
состояния статей, считается здесь при каждом запросе и отдается рядом с версией (`strategy.plan`).

Плановая дата (честность: ориентир графика, не обещание):
- от кого считается: согласованный план идет от даты согласования плюс LEAD_DAYS (7 дней на подготовку статьи и
  утверждение клиентом: то же правило, что у генерации, `generate_articles --start`, docs/CONTENT-GENERATION.md);
  несогласованный план показывается так, как будто его согласовали сегодня, и помечен «ориентир»;
- темп: потолок статей в месяц (`service_package.month_cap`) на месяц пакета; тема номер i получает день
  `i * дней_месяца // потолок` от первой даты: пакет 30 в месяц это одна статья в день;
- у темы, по которой статья уже подготовлена, дата берется у статьи (`publish_after`), у вышедшей из публикации;
- нет потолка или плана: дат нет и причина названа, ноль и «догадка» не подставляются.
Дата в плане не передается генерации и не заставляет ее ставить такой день: генерация держит свои пределы
(`generate_articles.assign_date`), а настоящая дата статьи видна, когда она появилась.

Статус подготовки темы (`stage`): тема на согласовании, согласована и ждет подготовки, передана в подготовку, статья
готова (`needs_client`: ждет решения клиента, иначе выйдет сама), запрошены правки, утверждена и ждет публикации, ждет выхода страницы, публикация
задерживается, опубликована, отклонена, снята; отдельно «обновление страницы» (статья не пишется). Статья ищется по
slug темы (транслитерация запроса, `generation_input.translit`): точное совпадение или суффикс `-N`, который генерация
добавляет при совпадении slug.
"""
import calendar
import re
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import service_package as sp
from echo_api.models import Article, Publication, now
from echo_api.publishing import channel_marks, service_publication
from echo_api.publishing.content import STARTED
from echo_api.strategy import cards_by_key

LEAD_DAYS = 7  # подготовка статьи и утверждение клиентом: generate_articles.select_topics, --start по умолчанию
MAX_RESERVE = 30
PRESENT = ("new", "update")  # решения правил, при которых тема допущена в план


def _window_days(db: Session, client_id, day: date) -> int:
    """Сколько дней в месяце пакета, в который попадает `day`; без начавшегося пакета: календарный месяц."""
    pkg = sp.open_package(db, client_id)
    if pkg is not None and pkg.started_on <= day:
        n = 1
        while sp.month_window(pkg.started_on, n)[1] <= day and n < 10_000:
            n += 1
        low, high = sp.month_window(pkg.started_on, n)
        return (high - low).days
    return calendar.monthrange(day.year, day.month)[1]


def slot_dates(first: date, cap: int, window_days: int, count: int) -> list[date]:
    """Даты тем плана: тема i в день `first + i * window_days // cap`."""
    return [first + timedelta(days=(i * window_days) // cap) for i in range(count)]


def schedule(db: Session, client_id, month_plan: dict, approved_at, count: int, today: date | None = None) -> tuple[dict, list]:
    """(описание графика, даты тем плана по порядку)."""
    today = today or sp.today()
    cap = month_plan.get("month_articles")
    if month_plan.get("status") != "ok" or not isinstance(cap, int) or cap < 1:
        return {"status": "no_data", "reason": month_plan.get("reason") or "плана нет"}, []
    approved = sp.local_day(approved_at) if approved_at is not None else None
    first = (approved or today) + timedelta(days=LEAD_DAYS)
    days = _window_days(db, client_id, first)
    dates = slot_dates(first, cap, days, count)
    return {"status": "ok", "reason": None, "basis": "approved" if approved else "preview", "from": first.isoformat(),
            "per_month": cap, "window_days": days, "lead_days": LEAD_DAYS}, dates


MAX_SUFFIX = 20  # суффикс `-N` ставит генерация при совпадении slug в одной выгрузке: он мал; год или модель в запросе нет


def _match(base: str, articles: list, others: frozenset = frozenset()):
    """Статья темы: slug равен основе или основа с суффиксом -N (2..MAX_SUFFIX); не отклоненная лучше отклоненной.
    `others`: slug других тем версии: статья с таким slug принадлежит той теме, а не этой («кухонный уголок 2026» это не
    вторая статья про «кухонный уголок»). Лучше «нет статьи», чем чужая статья и ссылка на чужую страницу."""
    if not base:
        return None

    def ours(slug: str) -> bool:
        if slug == base:
            return True
        m = re.fullmatch(re.escape(base) + r"-(\d+)", slug)
        return bool(m) and 2 <= int(m.group(1)) <= MAX_SUFFIX and slug not in others

    found = [a for a in articles if ours(a.slug)]
    found.sort(key=lambda a: (a.status == "rejected", a.slug != base, len(a.slug), a.slug))
    return found[0] if found else None


def _stage(card: dict, approved: bool, generation: dict | None, art, pub) -> str:
    if card.get("decision") == "update":
        return "page_update"
    if art is None:
        if not approved:
            return "topic"
        return "preparing" if (generation or {}).get("state") == "handed" else "queued"
    if art.withdrawn_at is not None:
        return "withdrawn"
    if pub is not None and pub.status == "published":
        return "published"
    if art.status == "rejected":
        return "rejected"
    if art.status == "in_review" and (pub is None or pub.status not in STARTED):
        return "review"
    if art.status == "revision_requested":
        return "revision"
    if pub is None or pub.status in ("pending", "publishing"):
        return "approved"
    return "awaiting" if pub.status == "awaiting" else "problem"


def progress(db: Session, client_id, cards: list, approved: bool, generation: dict | None, dates: list,
             all_cards: list | None = None) -> list:
    """По теме плана: этап, дата, статья. cards: карточки тем плана по порядку, dates: плановые даты по порядку."""
    from echo_api import generation_input as gen  # тот же slug, что у выгрузки (модули ссылаются друг на друга)
    articles = db.execute(select(Article.id, Article.slug, Article.title, Article.status, Article.withdrawn_at,
                                 Article.publish_after).where(Article.client_id == client_id)).all()
    pubs = {}
    for p in db.execute(select(Publication.article_id, Publication.status, Publication.url, Publication.published_at)
                        .where(Publication.client_id == client_id, Publication.channel == "site")).all():
        # у статьи одна строка канала site (uq_publication_article_channel)
        pubs[p.article_id] = p
    automatic = (service_publication.automatic_ids(db, client_id, now())
                 if any(a.status == "in_review" for a in articles) else set())
    today = sp.today()
    bases = {gen.translit(c.get("query") or "") for c in (all_cards if all_cards is not None else cards)}
    own = [gen.translit(c.get("query") or "") for c in cards]
    found = [_match(base, list(articles), frozenset(bases - {base})) if c.get("decision") == "new" else None
             for c, base in zip(cards, own, strict=True)]
    marks = channel_marks.of(db, client_id, [a.id for a in found if a is not None], automatic, now())
    out = []
    for i, (card, art) in enumerate(zip(cards, found, strict=True)):
        pub = pubs.get(art.id) if art is not None else None
        stage = _stage(card, approved, generation, art, pub)
        planned = dates[i] if i < len(dates) else None
        day, kind = planned, "plan" if planned else None
        if art is not None and stage == "published" and pub.published_at is not None:
            day, kind = sp.local_day(pub.published_at), "published"
        elif art is not None and art.publish_after is not None and stage not in ("rejected", "withdrawn"):
            day, kind = sp.local_day(art.publish_after), "article"
        out.append({"key": card["key"], "stage": stage, "date": day.isoformat() if day else None, "date_kind": kind,
                    "late": bool(day and kind != "published" and day < today
                                 and stage not in ("page_update", "rejected", "withdrawn", "published")),
                    "article_id": str(art.id) if art is not None else None,
                    "title": art.title if art is not None else None,
                    "channels": marks.get(art.id, []) if art is not None else [],
                    "url": pub.url if stage == "published" and pub is not None else None,
                    "needs_client": stage == "review" and art.id not in automatic})
    return out


def reserve(result: dict, vetoes: dict) -> list:
    """Резерв: допущенные правилами темы версии, которые не вошли в план и не отклонены клиентом. Порядок как в версии."""
    in_plan = set((result.get("month_plan") or {}).get("topics") or [])
    out = [t["key"] for t in result.get("topics") or []
           if t.get("decision") in PRESENT and t.get("key") and t["key"] not in in_plan and t["key"] not in vetoes]
    return out[:MAX_RESERVE]


def view(db: Session, client_id, result: dict, vetoes: dict, approved: bool, approved_at, generation: dict | None,
         stale: list, swap_approved: bool = False) -> dict:
    """Дополнение к версии для кабинета: график, этап по каждой теме плана, резерв, можно ли заменять тему."""
    by_key = cards_by_key(result.get("topics") or [])
    month_plan = result.get("month_plan") or {}
    cards = [by_key[k] for k in month_plan.get("topics") or [] if k in by_key]
    sched, dates = schedule(db, client_id, month_plan, approved_at if approved else None, len(cards))
    items = progress(db, client_id, cards, approved, generation, dates, list(by_key.values()))
    spare = reserve(result, vetoes) if month_plan.get("status") == "ok" else []
    # замена возможна, пока план не согласован и версия актуальна: после согласования план неизменен (хеш согласован);
    # планы, которые согласует система, можно менять и после (strategy_service.swap)
    return {"schedule": sched, "items": items, "reserve": spare,
            "swap": bool(spare and cards and (swap_approved or not approved) and not stale)}
