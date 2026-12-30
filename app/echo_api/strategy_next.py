"""План статей без кнопок (docs/STRATEGY.md, «Черновик следующего плана» и «Кто согласует план»).

Сервер сам собирает следующую версию стратегии из сохраненных данных (без сети, модели и новых тем) и, если клиент не
взял согласование на себя, сам согласует план месяца. Раньше после первого черновика (решение 1256) цикл вставал до
нажатия клиента: темы написаны, очередь отвечает `plan_done`, следующего плана нет.

`due` это проверка условий (без блокировки, чтобы не считать стратегию на каждом проходе, и второй раз под блокировкой
сайта внутри `strategy_service.build`), `accept` проверяет готовый расчет, `approve_ready` согласует готовый план,
`run` делает оба шага. Повтор второй версии не создает: актуальный несогласованный план `due` не пересобирает."""
from datetime import datetime, timedelta
from typing import NamedTuple

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from echo_api import brief as brief_mod
from echo_api import generation_input as gen
from echo_api import page_watch_gate, service_hold, service_package
from echo_api import strategy as st
from echo_api import strategy_service as svc
from echo_api.models import Article, Publication, Site, Strategy, StrategyTopicSet, now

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
    why: str | None = None  # чего не хватает новому плану (WHY); None: план есть или новый еще не нужен


# Почему нового плана нет, хотя он нужен. Коды уходят счетчиками `no_draft_*` в публичный журнал канала входа:
# обслуживание, объем и допуск к работам сложены в один `limit`, чтобы по журналу не узнавалось состояние оплаты.
WHY = ("topics", "brief", "limit", "no_new_topics", "pages", "review", "empty")
FULL_PAGES = ("full", "near")  # коды strategy.pages_state, при которых правила допускают новую тему


def _waiting_articles(db: Session, client_id) -> int:
    """Статьи, которые написаны, но нигде не вышли: без снятых и отклоненных."""
    out = select(Publication.article_id).where(Publication.client_id == client_id, Publication.status == "published")
    return db.scalar(select(func.count()).select_from(Article).where(
        Article.client_id == client_id, Article.withdrawn_at.is_(None), Article.status != "rejected",
        Article.id.not_in(out))) or 0


def _brief_gap(db: Session, client_id, ts: StrategyTopicSet) -> str | None:
    """Чего не хватает брифу: `brief` (не заполнен, не одобрен), `topics` (набор тем сделан по прежнему)."""
    state = brief_mod.public_state(db, client_id)
    if state["deletion_pending"] or not state["ready"] or not state["approved"]:
        return "brief"
    return None if state["full_sha"] == ts.brief_sha else "topics"


def _outdated(db: Session, row: Strategy, site: Site, ts: StrategyTopicSet) -> bool:
    """Несогласованную версию пора пересобрать: она устарела, и согласовать ее нельзя. Если план согласует клиент, его
    собственную версию и версию, где он уже отклонял или менял темы, не трогаем: он работает с ней на экране.
    Версию с пустым планом система согласовать не может: она тоже ждет не клиента, а новую сборку."""
    if svc.auto_approves(db, row.client_id) and (row.result.get("month_plan") or {}).get("status") != "ok":
        return True
    why = svc._stale(db, row, site, ts, svc._vetoes(db, row.client_id, site))
    if not why:
        return False
    return svc.auto_approves(db, row.client_id) or (row.built_by is None and "vetoes_changed" not in why)


class Stock(NamedTuple):
    known: frozenset  # ключи тем действующего плана
    unwritten: int  # темы плана, статьи по которым еще ждем
    enough: bool  # работы хватает: следующий план пока не нужен
    outdated: bool = False  # план собран до замера спроса: ненаписанные темы заменит план по новому набору


def _quiet(db: Session, client_id, plan: dict) -> bool:
    """План согласован давно, а новых статей у клиента нет AHEAD_DAYS, и держит их не доля страниц в индексе."""
    at = now()
    last = db.scalar(select(func.max(Article.created_at)).where(Article.client_id == client_id))
    since = at - timedelta(days=AHEAD_DAYS)
    quiet = datetime.fromisoformat(plan["approved_at"]) <= since and (last is None or last <= since)
    return quiet and not page_watch_gate.blocked(db, client_id, at)


def writing(db: Session, client_id) -> bool:
    """По действующему плану еще пишут: есть ненаписанные темы, и план свежий или статьи появлялись недавно."""
    plan = svc.approved_plan(db, client_id)
    return plan["status"] == "ok" and bool(stock(db, client_id).unwritten) and not _quiet(db, client_id, plan)


def _leftover(db: Session, client_id, plan: dict, skipped: list) -> bool:
    """Остаток плана, который уже не напишут: часть статей есть, а новых у клиента нет AHEAD_DAYS (автору трижды
    отказали, нет специалиста). Без этого при малом потолке одна такая тема держала бы следующий план всегда. Пока
    новые статьи стоят по индексу (page_watch_gate), их не пишут по другой причине: это не остаток."""
    if not any(s["kind"] == "written" for s in skipped):
        return False
    return _quiet(db, client_id, plan)


def _before_demand(db: Session, client_id, plan: dict, unwritten: int) -> bool:
    """План собран до первого замера спроса: числа нет ни у одной темы, а в новом наборе по тому же брифу тем с
    числом, которых в плане нет, хватает на замену (`_enough_demand`). Дописывать такой план значит неделями писать статьи, которых никто не ищет (#1879).
    Новый план собран уже по этому набору, поэтому замена бывает один раз. Клиенту, который согласует планы сам, его
    план не меняем."""
    if st.has_demand(plan["topics"]) or not svc.auto_approves(db, client_id):
        return False
    site = svc.site_of(db, client_id)
    ts = svc.topic_set_of(db, client_id, site) if site is not None else None
    if site is None or ts is None:
        return False
    row = db.scalar(select(Strategy).where(Strategy.site_id == site.id, Strategy.version == plan["version"]))
    if row is None or row.topic_set_id == ts.id or ts.site_url != site.url or _brief_gap(db, client_id, ts) is not None:
        return False
    known = {t["key"] for t in plan["topics"]}
    if known & svc._open_pins(db, client_id, site).keys():  # клиент сам поставил эту тему и ждет по ней статью
        return False
    fresh = writable(db, client_id, ts) - known
    fresh -= set(svc._vetoes(db, client_id, site))
    fresh -= {k for k, r in svc._reviews(db, client_id, site).items() if r["decision"] == "refuse"}
    return _enough_demand({st.topic_key(t["query"]) for t in ts.topics if t.get("demand")} & fresh, unwritten)


def _enough_demand(keys, unwritten: int) -> bool:
    """Тем с числом не меньше половины заменяемых: иначе месяц работы ушел бы за одну-две темы."""
    return len(keys) * 2 >= unwritten


def stock(db: Session, client_id) -> Stock:
    cap = service_package.month_cap(db, client_id)[0] or 0
    plan = svc.approved_plan(db, client_id)
    known, unwritten, outdated = frozenset(), 0, False  # плана не было или он по прежнему брифу или адресу: его никто уже не пишет
    if plan["status"] == "ok":
        known = frozenset(t["key"] for t in plan["topics"])
        rows, skipped = gen.rows_of(db, client_id, [t for t in plan["topics"] if t["decision"] == "new"])
        unwritten = 0 if rows and _leftover(db, client_id, plan, skipped) else len(rows)
        outdated = unwritten > 0 and _before_demand(db, client_id, plan, unwritten)
    held = 0 if outdated else unwritten
    ahead = held + _waiting_articles(db, client_id)
    # без потолка следующий план не нужен, пока осталась хоть какая-то работа
    return Stock(known, unwritten, held * MONTH_DAYS > cap * UNWRITTEN_DAYS or ahead * MONTH_DAYS > cap * AHEAD_DAYS, outdated)


def uncovered(db: Session, client_id) -> int:
    """Сколько статей предстоит взять из следующего набора тем: оплаченные без написанных, без стоящих в плане и без свободных
    тем действующего набора, но не больше месяца (по тому же брифу набор обновляется раз в 28 дней). 0: тарифа нет или все покрыто."""
    cap = service_package.month_cap(db, client_id)[0]
    pkg = service_package.open_package(db, client_id)
    if not cap or pkg is None:
        return 0
    have = stock(db, client_id)
    left = service_package.remaining_of(db, pkg, reserve_queue=True, extra_queued=0 if have.outdated else have.unwritten)
    site = svc.site_of(db, client_id)
    ts = svc.topic_set_of(db, client_id, site) if left > 0 and site is not None else None
    if site is not None and ts is not None and ts.site_url == site.url and ts.brief_sha == svc.cloud_brief_sha(db, client_id):
        # план до замера спроса заменят новым, и темы прежнего новый взять может: они свободны
        closed = (frozenset() if have.outdated else have.known) | set(svc._vetoes(db, client_id, site))
        closed |= {k for k, r in svc._reviews(db, client_id, site).items() if r["decision"] == "refuse"}
        left -= len(writable(db, client_id, ts) - closed)
    return max(0, min(cap, left))


def _waits_approval(db: Session, client_id, site: Site, ts: StrategyTopicSet | None) -> bool:
    row = svc.latest(db, client_id, site)
    return row is not None and row.approved_sha is None and not _outdated(db, row, site, ts)


def postponed(db: Session, client_id) -> bool:
    """Действующего плана нет (сменились бриф или адрес), но написанных статей хватает: новый план соберем, когда запас
    сократится. Это обычное ожидание, а не остановка."""
    site = svc.site_of(db, client_id)
    return (site is not None and bool(service_package.month_cap(db, client_id)[0])
            and not _waits_approval(db, client_id, site, svc.topic_set_of(db, client_id, site))
            and stock(db, client_id).enough)


def due(db: Session, client_id, site: Site, ts: StrategyTopicSet | None) -> tuple[frozenset | None, str | None]:
    """Пора ли собирать следующий план: (ключи тем действующего плана, None), новый план обязан принести хотя бы одну
    тему сверх них. (None, None): план есть. (None, код WHY): план нужен, но собрать его не из чего."""
    if _waits_approval(db, client_id, site, ts):
        return None, None
    known, unwritten, enough, outdated = stock(db, client_id)
    if enough:
        return None, None
    if service_hold.service_hold(db, client_id) is not None or not service_package.month_cap(db, client_id)[0]:
        return None, "limit"
    if ts is None or ts.site_url != site.url:
        return None, "topics"
    gap = _brief_gap(db, client_id, ts)
    if gap is not None:
        return None, gap
    pkg = service_package.open_package(db, client_id)
    if pkg is not None and service_package.remaining_of(db, pkg, reserve_queue=True,
                                                            extra_queued=0 if outdated else unwritten) <= 0:
        return None, "limit"  # оплаченный объем уже занят написанным и согласованным
    closed = known | set(svc._vetoes(db, client_id, site))
    closed |= {k for k, r in svc._reviews(db, client_id, site).items() if r["decision"] == "refuse"}
    if not writable(db, client_id, ts) - closed:
        return None, "no_new_topics"
    if svc.pages_state(db, client_id, site) not in FULL_PAGES:
        return None, "pages"  # сборка дала бы только «нужна проверка»: не считаем ее на каждом проходе
    return known, None


def writable(db: Session, client_id, ts: StrategyTopicSet) -> frozenset:
    """Темы набора, по которым выгрузка даст автору задание. Остальные (статья уже есть, в том числе отклоненная или
    снятая, короткий актив, ПДн, пустой slug) места в плане не занимают: статьи по ним не будет, и цикл встал бы."""
    cards = [{"key": st.topic_key(t["query"]), "query": t["query"], "asset": t.get("asset"), "intent": t.get("intent"),
              "demand": t.get("demand"), "segment": t.get("segment"), "service": t.get("service"),
              "decision": "new"}
             for t in ts.topics or [] if isinstance(t, dict) and isinstance(t.get("query"), str)]
    return frozenset(r["key"] for r in gen.rows_of(db, client_id, cards)[0])


def check(db: Session, client_id, site: Site, ts: StrategyTopicSet | None) -> frozenset:
    known, why = due(db, client_id, site, ts)
    if known is None:
        raise svc.StrategyError("draft_not_ready", why=why)
    return known


def accept(db: Session, client_id, result: dict, known: frozenset) -> None:
    """Черновик сохраняется, только если даст автору новую работу: полный (или почти полный) список страниц, план не пуст, в нем есть тема
    для новой статьи сверх действующего плана."""
    chosen = set(result["month_plan"]["topics"])
    cards = [t for t in result["topics"] if t["key"] in chosen]
    if result["pages"]["status"] != "ok":
        raise svc.StrategyError("draft_not_ready", why="pages")
    if result["month_plan"]["status"] != "ok" or all(
            r["key"] in known for r in gen.rows_of(db, client_id, cards)[0]):
        # тем для статей нет, но часть набора ждет решения человека: новый набор пока не нужен
        waits = any(t["decision"] == "check" and not t["vetoed"] and t["key"] not in known for t in result["topics"])
        raise svc.StrategyError("draft_not_ready", why="review" if waits else "empty")
    have = stock(db, client_id)
    if have.outdated and not _enough_demand({t["key"] for t in cards if t["decision"] == "new" and t.get("demand")}
                                            - known, have.unwritten):
        raise svc.StrategyError("draft_not_ready", why="empty")  # правила отсеяли темы с числом: прежний план остается


def missing(db: Session, client_id, site: Site, ts: StrategyTopicSet | None) -> str | None:
    """Чего не хватает новому плану (код WHY) для шагов админки. None: план есть или система соберет его ближайшим
    проходом. Тот же расчет, что у сборки, без записи и блокировок: годится и для сеанса READ ONLY."""
    known, why = due(db, client_id, site, ts)
    if _still_written(db, client_id):
        return None
    if known is None:
        return why
    try:
        result = svc.calculate(db, client_id, site, ts, health=svc.saved_health(db, client_id),
                               writable=writable(db, client_id, ts), lock=False)[0]
        accept(db, client_id, result, known)
    except svc.StrategyError as exc:
        return exc.extra.get("why")
    return None


def _still_written(db: Session, client_id) -> bool:
    """Замена плана без спроса не вышла: по прежнему плану пишут, работа не стоит, и тревоги нет."""
    return stock(db, client_id).outdated and writing(db, client_id)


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
    if site is None:
        return Step()
    known, why = due(db, client_id, site, svc.topic_set_of(db, client_id, site))
    if known is None:
        return Step(why=None if _still_written(db, client_id) else why)
    try:
        with db.begin_nested():
            row = svc.build(db, client_id, None, follow_up=True)
    except svc.StrategyError as exc:
        if exc.code not in WAITS:
            raise
        if _still_written(db, client_id):
            return Step()
        return Step(why=exc.extra.get("why") if exc.code == "draft_not_ready" else "limit")
    return Step(row, approve_ready(db, client_id))
