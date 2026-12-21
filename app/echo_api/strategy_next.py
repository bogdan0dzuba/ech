"""План статей без кнопок (docs/STRATEGY.md, «Черновик следующего плана» и «Кто согласует план»).

Сервер сам собирает следующую версию стратегии из сохраненных данных (без сети, модели и новых тем) и, если клиент не
взял согласование на себя, сам согласует план месяца. Раньше после первого черновика (решение 1256) цикл вставал до
нажатия клиента: темы написаны, очередь отвечает `plan_done`, следующего плана нет.

`due` это проверка условий (без блокировки, чтобы не считать стратегию на каждом проходе, и второй раз под блокировкой
сайта внутри `strategy_service.build`), `accept` проверяет готовый расчет, `approve_ready` согласует готовый план,
`run` делает оба шага. Повтор второй версии не создает: актуальный несогласованный план `due` не пересобирает."""
from typing import NamedTuple

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from echo_api import brief as brief_mod
from echo_api import generation_input as gen
from echo_api import service_hold, service_package
from echo_api import strategy as st
from echo_api import strategy_service as svc
from echo_api.models import Article, Publication, Site, Strategy, StrategyTopicSet

# Запас работы, при котором пора готовить следующий план. Ненаписанных тем осталось не больше чем на неделю, а вместе с
# написанными, но еще не вышедшими статьями не больше чем на две: неделя на согласование (если планы согласует клиент)
# и неделя на подготовку статьи (`generate_articles --start`). Без второго предела план писался бы за день, следующий сразу за ним.
UNWRITTEN_DAYS = 7
AHEAD_DAYS = 14
MONTH_DAYS = 30
WAITS = ("draft_not_ready", "rate_limited", "work_unavailable", "no_site")  # черновика нет по правилам, это не сбой
NOT_NOW = ("stale", "already_approved", "client_approves", "empty_plan", "work_unavailable", "no_site")


class Step(NamedTuple):
    built: Strategy | None = None  # собранная версия
    approved: bool = False  # план согласован системой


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


def _outdated(db: Session, row: Strategy, site: Site, ts: StrategyTopicSet) -> bool:
    """Несогласованную версию пора пересобрать: она устарела, и согласовать ее нельзя. Если план согласует клиент, его
    собственную версию и версию, где он уже отклонял или менял темы, не трогаем: он работает с ней на экране."""
    why = svc._stale(db, row, site, ts, svc._vetoes(db, row.client_id, site))
    if not why:
        return False
    return svc.auto_approves(db, row.client_id) or (row.built_by is None and "vetoes_changed" not in why)


def due(db: Session, client_id, site: Site, ts: StrategyTopicSet | None) -> frozenset | None:
    """Пора ли собирать следующий план. None: нет. Иначе ключи тем действующего плана: новый план обязан принести хотя
    бы одну тему сверх них."""
    if ts is None or ts.site_url != site.url or service_hold.service_hold(db, client_id) is not None:
        return None
    if not _brief_ready(db, client_id, ts):
        return None
    cap = service_package.month_cap(db, client_id)[0]
    if not cap:
        return None
    row = svc.latest(db, client_id, site)
    if row is not None and row.approved_sha is None and not _outdated(db, row, site, ts):
        return None  # план ждет согласования
    plan = svc.approved_plan(db, client_id)
    known, unwritten = frozenset(), 0  # плана не было или он по прежнему брифу или адресу: его никто уже не пишет
    if plan["status"] == "ok":
        known, unwritten = frozenset(t["key"] for t in plan["topics"]), len(gen.rows_of(db, client_id, plan["topics"])[0])
    if unwritten * MONTH_DAYS > cap * UNWRITTEN_DAYS:
        return None
    if (unwritten + _waiting_articles(db, client_id)) * MONTH_DAYS > cap * AHEAD_DAYS:
        return None
    pkg = service_package.open_package(db, client_id)
    if pkg is not None and service_package.remaining_of(db, pkg, reserve_queue=True, extra_queued=unwritten) <= 0:
        return None  # оплаченный объем уже занят написанным и согласованным
    closed = known | set(svc._vetoes(db, client_id, site))
    closed |= {k for k, r in svc._reviews(db, client_id, site).items() if r["decision"] == "refuse"}
    return known if writable(db, client_id, ts) - closed else None


def writable(db: Session, client_id, ts: StrategyTopicSet) -> frozenset:
    """Темы набора, по которым выгрузка даст автору задание. Остальные (статья уже есть, в том числе отклоненная или
    снятая, короткий актив, ПДн, пустой slug) места в плане не занимают: статьи по ним не будет, и цикл встал бы."""
    cards = [{"key": st.topic_key(t["query"]), "query": t["query"], "asset": t.get("asset"), "intent": t.get("intent"),
              "demand": t.get("demand"), "decision": "new"}
             for t in ts.topics or [] if isinstance(t, dict) and isinstance(t.get("query"), str)]
    return frozenset(r["key"] for r in gen.rows_of(db, client_id, cards)[0])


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


def approve_ready(db: Session, client_id) -> bool:
    """Согласовать последний план месяца от имени системы, если клиент не согласует планы сам. Условия те же, что у
    кнопки (`strategy_service.approve`), и сверх них: обслуживание не остановлено, потолок месяца задан, облачный бриф
    заполнен, одобрен и без заявки на удаление."""
    site = svc.site_of(db, client_id)
    row = svc.latest(db, client_id, site) if site is not None else None
    if row is None or row.approved_sha is not None or not svc.auto_approves(db, client_id):
        return False
    if service_hold.service_hold(db, client_id) is not None or not service_package.month_cap(db, client_id)[0]:
        return False
    state = brief_mod.public_state(db, client_id)
    if state["deletion_pending"] or not state["ready"] or not state["approved"]:
        return False
    try:
        with db.begin_nested():
            svc.approve(db, client_id, None, row.version, row.plan_sha, system=True)
    except svc.StrategyError as exc:
        if exc.code not in NOT_NOW:
            raise
        return False
    return True


def run(db: Session, client_id) -> Step:
    """Согласовать готовый план или собрать следующий и согласовать его. Коммит за вызывающим; сбой расчета или базы
    уходит наверх."""
    if approve_ready(db, client_id):
        return Step(approved=True)
    site = svc.site_of(db, client_id)
    if site is None or due(db, client_id, site, svc.topic_set_of(db, client_id, site)) is None:
        return Step()
    try:
        with db.begin_nested():
            row = svc.build(db, client_id, None, follow_up=True)
    except svc.StrategyError as exc:
        if exc.code not in WAITS:
            raise
        return Step()
    return Step(row, approve_ready(db, client_id))
