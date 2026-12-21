"""Черновик следующего плана (docs/STRATEGY.md, «Черновик следующего плана»).

Первый черновик собирает доставка набора тем (решение 1256). Когда темы согласованного плана написаны, очередь отвечает
`plan_done`, и без нового плана цикл встает до нажатия клиента. Здесь сервер сам собирает следующую версию стратегии из
сохраненных данных: без сети, модели и новых тем. План по-прежнему согласует клиент; до этого действует прежний.

`due` это проверка условий (вызывается без блокировки, чтобы не считать стратегию на каждом проходе, и второй раз под
блокировкой сайта внутри `strategy_service.build`), `accept` проверяет готовый расчет, `run` собирает версию или
возвращает None. Повтор второй черновик не создает: последняя версия уже не согласована, а это условие `due`."""
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from echo_api import brief as brief_mod
from echo_api import generation_input as gen
from echo_api import service_hold, service_package
from echo_api import strategy as st
from echo_api import strategy_service as svc
from echo_api.models import Article, Publication, Site, StrategyTopicSet

# Запас работы, при котором пора готовить следующий план. Ненаписанных тем осталось не больше чем на неделю, а вместе с
# написанными, но еще не вышедшими статьями не больше чем на две: неделя на согласование плана клиентом и неделя на
# подготовку статьи (`generate_articles --start`). Без второго предела план писался бы за день, следующий сразу за ним.
UNWRITTEN_DAYS = 7
AHEAD_DAYS = 14
MONTH_DAYS = 30
WAITS = ("draft_not_ready", "rate_limited", "work_unavailable", "no_site")  # черновика нет по правилам, это не сбой


def _waiting_articles(db: Session, client_id) -> int:
    """Статьи, которые написаны, но нигде не вышли: без снятых и отклоненных."""
    out = select(Publication.article_id).where(Publication.client_id == client_id, Publication.status == "published")
    return db.scalar(select(func.count()).select_from(Article).where(
        Article.client_id == client_id, Article.withdrawn_at.is_(None), Article.status != "rejected",
        Article.id.not_in(out))) or 0


def _brief_ready(db: Session, client_id, ts: StrategyTopicSet) -> bool:
    state = brief_mod.public_state(db, client_id)
    return (not state["deletion_pending"] and state["ready"] and state["approved"]
            and state["full_sha"] == ts.brief_sha)


def due(db: Session, client_id, site: Site, ts: StrategyTopicSet | None) -> frozenset | None:
    """Пора ли собирать следующий план. None: нет. Иначе ключи тем действующего плана: новый план обязан принести хотя
    бы одну тему сверх них."""
    row = svc.latest(db, client_id, site)
    if row is None or row.approved_sha != row.plan_sha:  # смену адреса сайта ниже назовет approved_plan
        return None
    if ts is None or ts.site_url != site.url or service_hold.service_hold(db, client_id) is not None:
        return None
    if not _brief_ready(db, client_id, ts):
        return None
    cap = service_package.month_cap(db, client_id)[0]
    if not cap:
        return None
    plan = svc.approved_plan(db, client_id)
    if plan["status"] == "ok":
        known, unwritten = frozenset(t["key"] for t in plan["topics"]), len(gen.rows_of(db, client_id, plan["topics"])[0])
    elif plan["reason"] == "brief_changed":  # прежний план по старому брифу никто уже не пишет
        known, unwritten = frozenset(), 0
    else:
        return None
    if unwritten * MONTH_DAYS > cap * UNWRITTEN_DAYS:
        return None
    if (unwritten + _waiting_articles(db, client_id)) * MONTH_DAYS > cap * AHEAD_DAYS:
        return None
    pkg = service_package.open_package(db, client_id)
    if pkg is not None and service_package.remaining_of(db, pkg, reserve_queue=True, extra_queued=unwritten) <= 0:
        return None  # оплаченный объем уже занят написанным и согласованным
    return known if _unused(db, client_id, site, ts, known) else None


def _unused(db: Session, client_id, site: Site, ts: StrategyTopicSet, known: frozenset) -> bool:
    """Есть ли в наборе тема, которой нет в плане, среди статей и среди отклоненных. Дубли и похожие страницы сайта
    проверит сама сборка."""
    closed = known | set(svc._vetoes(db, client_id, site))
    closed |= {k for k, r in svc._reviews(db, client_id, site).items() if r["decision"] == "refuse"}
    written = set(db.scalars(select(Article.slug).where(Article.client_id == client_id)))
    for topic in ts.topics or []:
        query = topic.get("query") if isinstance(topic, dict) else None
        if isinstance(query, str) and st.topic_key(query) not in closed and gen.translit(query) not in written:
            return True
    return False


def check(db: Session, client_id, site: Site, ts: StrategyTopicSet | None) -> frozenset:
    known = due(db, client_id, site, ts)
    if known is None:
        raise svc.StrategyError("draft_not_ready")
    return known


def accept(db: Session, client_id, result: dict, known: frozenset) -> None:
    """Черновик сохраняется, только если даст автору новую работу: полный список страниц, план не пуст, в нем есть тема
    для новой статьи сверх действующего плана."""
    chosen = set(result["month_plan"]["topics"])
    cards = [t for t in result["topics"] if t["key"] in chosen]
    if (result["month_plan"]["status"] != "ok" or result["pages"]["status"] != "ok"
            or all(r["key"] in known for r in gen.rows_of(db, client_id, cards)[0])):
        raise svc.StrategyError("draft_not_ready")


def run(db: Session, client_id):
    """Собрать черновик следующего плана или вернуть None. Коммит за вызывающим; сбой расчета или базы уходит наверх."""
    site = svc.site_of(db, client_id)
    if site is None or due(db, client_id, site, svc.topic_set_of(db, client_id, site)) is None:
        return None
    try:
        with db.begin_nested():
            return svc.build(db, client_id, None, follow_up=True)
    except svc.StrategyError as exc:
        if exc.code not in WAITS:
            raise
        return None
