"""Анализ бизнеса и сайта клиента по этапам: что уже изучено, что идет, что ждет и почему (поручение владельца
18.12.2026, направление 2; решение 958, docs/decisions/958.md).

Модуль только читает базу. Сами этапы запускают уже существующие механизмы, без ожидания подключения блога:
- изучение сайта и техническое состояние: первая диагностика (`site_plan_service`), сама после сохранения сайта, а если
  сервер был занят, ее досылает сам сервер (`site_plan_service.sweep_once`), клиенту не нужно возвращаться в кабинет;
- страницы и статьи сайта: индекс страниц после диагностики (`site_index_service`) и страницы по Метрике (сборщик);
- данные Яндекса и Google: первый сбор сразу после подключения (`first_collect`, решение 840) и суточный прогон;
- спрос: популярные запросы Вебмастера (`webmaster_queries`, решение 153), снимок Вордстата пока вручную (#769);
- конкуренты: анкета и сайты, которые нейросети называют в ответах на вопросы клиента (замеры уже оплачены их
  бюджетом, новых расходов нет); поиск конкурентов по выдаче платный и без решения владельца не делается;
- перспективные направления: стратегия (`strategy`), когда пришел набор тем;
- информация о компании: анкета (облачный бриф), а пока она пуста, черновик «О компании» по сайту (решение 935).

Каждый этап независим: сбой или ожидание одного не останавливает остальные. Состояние: {state, reason, at, detail}.
state (STATES): done (готово), partial (готово частично), running (идет сейчас), queued (в очереди: сервер запустит
сам), waiting (ждет другой этап или вход), action (нужно действие клиента), failed (сбой, причина в reason; повтор сам
или по кнопке), off (у нас выключено или недоступно; причина в reason). reason: код из REASONS (None у done).
detail: счетчики без значений клиента (сколько страниц, тем, запросов), их можно показывать команде. auto у этапа
directions: планы согласует система (strategy_service.auto_approves), стратегию собирать не нужно (Issue #2010).

«Нет данных» не ноль (AGENTS.md, «Честность»): этап без данных никогда не done. Числа Google поддержке не раскрываются
(решение 110): этап sources говорит только о состоянии источников, без чисел.
"""
import uuid
from collections import Counter
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import ai_panel, client_stage, service_hold, site_plan_service, webmaster_queries, work_access
from echo_api import brief as brief_mod
from echo_api import company_profile_service as profile_svc
from echo_api import generation_input as gen
from echo_api import site_health as sh
from echo_api import strategy_service as strat
from echo_api.models import AiProbeAnswer, AiProbeRun, Brief, Client, Site, SiteIndex, SitePlan, WmQuery

KEYS = ("site", "company", "pages", "tech", "demand", "sources", "competitors", "directions")
STATES = ("done", "partial", "running", "queued", "waiting", "action", "failed", "off")
REASONS = frozenset({
    "no_site", "service_held", "site_pending", "plan_queued", "plan_running", "plan_failed", "plan_interrupted",
    "crawl_partial", "index_reading", "index_none",
    "brief_empty", "brief_partial", "brief_review", "brief_pii", "deletion_pending", "company_draft_pending",
    "company_draft_ready", "company_draft_gaps", "company_draft_unread",
    "wm_queries_off", "wm_not_connected", "wm_waiting", "wm_empty", "wm_error", "wm_not_loaded", "wm_not_indexed",
    "wordstat_manual",
    "sources_none", "sources_partial", "sources_no_numbers", "sources_waiting",
    "competitors_none", "competitors_candidates", "ai_probe_off",
    "topic_set_missing", "strategy_not_built", "strategy_stale",
})
AI_DAYS = 90  # окно ответов нейросетей для кандидатов в конкуренты
AI_ROWS = 2000  # не больше ответов на клиента за проход (каждый ответ до 100 ссылок)
CANDIDATES = 10


def _s(state: str, reason: str | None = None, at=None, **detail) -> dict:
    assert state in STATES and (reason is None or reason in REASONS), (state, reason)
    return {"state": state, "reason": reason, "at": at.isoformat() if isinstance(at, datetime) else at,
            "detail": detail}


def _aware(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def _site_stage(site: Site | None, row: SitePlan | None, auto: bool, now: datetime, held: bool = False) -> dict:
    """Изучение сайта: проба и обход первой диагностики того же адреса. Ждущий запуск (строки нет, другой адрес или
    оборванный запуск без результата) «в очереди» только если его действительно подберет досылка: автозапуск включен и
    клиент не остановлен (service_hold FULL); иначе остановка (off) или кнопка владельца (action)."""
    if site is None:
        return _s("action", "no_site")
    fresh = row is not None and _aware(row.started_at) is not None and now - _aware(row.started_at) < timedelta(
        seconds=site_plan_service.STALE_SECONDS)
    same = row is not None and row.site_url == site.url
    if same and row.running and fresh:
        return _s("running", "plan_running", row.started_at)
    plan = site_plan_service.own_result(row.result, row.site_url) if same else None  # прежний адрес не свой, #983
    if plan is not None and site_plan_service.interrupted(plan) > 0 and row.running:
        if site_plan_service.retry_left(plan):  # метка обрыва: повтор поставит досылка (решение 958)
            plan = None
        else:  # обрывалась подряд до предела: автоповтора больше нет, только кнопка
            return _s("failed", "plan_interrupted", row.started_at, tries=site_plan_service.interrupted(plan))
    if plan is None:  # не запускалась для этого адреса или запуск оборван без результата: подберет досылка
        if held:
            return _s("off", "service_held")
        return _s("queued", "plan_queued") if auto else _s("action", "plan_queued")
    crawl = plan.get("crawl") if isinstance(plan.get("crawl"), dict) else {}
    if plan.get("status") != "ok":
        again = site_plan_service.retry_at(row, site) if auto and not held and site_plan_service.sweep_on() else None
        return _s("failed", "plan_failed", row.finished_at, text=str(plan.get("reason") or "")[:200],
                  **({"retry_at": again.isoformat()} if again else {}))
    checked = crawl.get("checked") if isinstance(crawl.get("checked"), int) else None
    if crawl.get("partial") or crawl.get("stop"):
        return _s("partial", "crawl_partial", row.finished_at, checked=checked)
    return _s("done", None, row.finished_at, checked=checked)


def _tech_stage(site_state: dict, row: SitePlan | None) -> dict:
    """Техническое состояние: пункты плана оптимизации (проверки обхода, скорость и индексация из источников)."""
    if site_state["state"] not in ("done", "partial"):
        if site_state["state"] == "failed":
            return _s("failed", "plan_failed")
        if site_state["state"] == "off":
            return _s("off", site_state["reason"])
        return _s("waiting", "site_pending") if site_state["reason"] != "no_site" else _s("action", "no_site")
    plan = row.result
    totals = plan.get("totals") if isinstance(plan.get("totals"), dict) else {}
    detail = {k: totals.get(k) for k in ("items", "high", "checks", "no_data") if isinstance(totals.get(k), int)}
    if site_state["state"] == "partial":  # обход неполный: часть проверок сделана не по всем страницам
        return _s("partial", "crawl_partial", row.finished_at, **detail)
    return _s("done", None, row.finished_at, **detail)


def _pages_stage(db: Session, cid, site: Site | None, site_state: dict, index: SiteIndex | None) -> dict:
    """Страницы сайта: список, который видят стратегия и генерация (generation_input.site_pages). done ровно когда он не
    пуст: так этап совпадает с шагом «Сайт изучен» хода работы клиента."""
    if site is None:
        return _s("action", "no_site")
    pages = gen.site_pages(db, cid)
    reading = index is not None and index.site_url == site.url and index.running
    if pages:
        return _s("partial" if reading else "done", "index_reading" if reading else None, pages=len(pages))
    if reading:
        return _s("running", "index_reading")
    if site_state["state"] == "off":
        return _s("off", site_state["reason"])
    if site_state["state"] in ("queued", "running"):
        return _s("waiting", "site_pending")
    if site_state["state"] == "failed":
        return _s("failed", "plan_failed")
    return _s("failed", "index_none")


def _company_stage(db: Session, cid, row: Brief | None) -> dict:
    """Информация о компании: анкета (облачный бриф). Те же правила, что у шага brief стратегии (strategy_steps).
    Анкета не заполнена: этап называет черновик по сайту, если он есть или собирается (company_profile_service)."""
    state = brief_mod.public_state(db, cid, row)
    if state["deletion_pending"]:
        return _s("off", "deletion_pending")
    draft = profile_svc.draft_state(db, cid) if state["missing"] else None
    if draft is not None and draft["state"] != "none":
        return _s("running" if draft["state"] == "pending" else "action", "company_draft_%s" % draft["state"],
                  missing=len(draft["missing"]))
    if len(state["missing"]) == len(brief_mod.REQUIRED):
        return _s("action", "brief_empty")
    if state["missing"]:
        return _s("action", "brief_partial", missing=len(state["missing"]))
    if state["findings"]:
        return _s("waiting", "brief_pii")
    if not state["approved"]:
        return _s("waiting", "brief_review")
    return _s("done", None, state["approved_at"])


def _demand_stage(site: Site | None, src: dict, wq: WmQuery | None) -> dict:
    """Поисковый спрос: популярные запросы сайта в Яндексе (снимок Вебмастера). Вордстат пока вручную (#769)."""
    if site is None:
        return _s("action", "no_site")
    mine = wq if wq is not None and site.webmaster_host_id and wq.host_id == sh.norm_subject(
        site.webmaster_host_id) else None  # как webmaster_queries._current: снимок того же сайта Вебмастера
    if mine is not None and mine.status == "ok":
        return _s("done", None, mine.fetched_at, queries=len(mine.rows or []), wordstat="manual")
    if mine is not None and mine.status == "empty":
        return _s("partial", "wm_empty", mine.attempted_at, wordstat="manual")
    failed = mine if mine is not None and mine.status == "error" else None
    absent = failed if failed is not None and failed.error in ("not_loaded", "not_indexed") else None
    if absent is not None and absent.rows:  # данных нет у Яндекса, это не сбой: прежние запросы остаются
        return _s("partial", "wm_%s" % absent.error, absent.fetched_at, queries=len(absent.rows), wordstat="manual")
    if mine is not None and mine.status == "error" and mine.rows:  # прежний снимок того же сайта остался
        return _s("partial", "wm_error", mine.fetched_at, queries=len(mine.rows), code=mine.error, wordstat="manual")
    if not webmaster_queries.enabled():
        return _s("off", "wm_queries_off", wordstat="manual")
    if src["webmaster"]["state"] in ("off", "todo", "problem"):
        return _s("action", "wm_not_connected", wordstat="manual")
    if absent is not None:
        return _s("queued", "wm_%s" % absent.error, absent.attempted_at, wordstat="manual")
    if mine is not None and mine.status == "error":
        return _s("failed", "wm_error", mine.attempted_at, code=mine.error, wordstat="manual")
    return _s("queued", "wm_waiting", wordstat="manual")


def _sources_stage(site: Site | None, src: dict) -> dict:
    """Данные Яндекса и Google: состояние четырех источников (как в админке «Клиенты»), без чисел."""
    if site is None:
        return _s("action", "no_site")
    states = {k: v["state"] for k, v in src.items()}
    good = [k for k, v in states.items() if v in ("ok", "stale")]
    detail = {k: states[k] for k in client_stage.SOURCE_KEYS}
    if all(states[k] in ("ok", "stale") for k in ("metrika", "webmaster")):
        return _s("done", None, **detail)
    linked = {k for k, v in src.items() if v["state"] in client_stage.CONNECTED and not v.get("unproven")}
    if linked >= set(client_stage.REQUIRED) and (good or "waiting" not in states.values()):
        return _s("partial", "sources_no_numbers", **detail)  # добавлять нечего, просто чисел пока не хватает
    if good:
        return _s("partial", "sources_partial", **detail)
    if any(v == "waiting" for v in states.values()):
        return _s("queued", "sources_waiting", **detail)
    # Подключен, но чисел нет: Метрика не насчитала визитов или сбой у нас. Подключать нечего (#1206, замечание 40)
    if linked:
        return _s("partial", "sources_partial", **detail)
    return _s("action", "sources_none", **detail)


def _candidates(db: Session, cid, now: datetime) -> tuple[bool, list]:
    """(замеры были, [(host, раз)]): сайты класса «прочие» в ответах нейросетей за AI_DAYS, только замеры live."""
    since = now - timedelta(days=AI_DAYS)
    rows = db.execute(
        select(AiProbeAnswer.links).join(AiProbeRun, AiProbeRun.id == AiProbeAnswer.run_id)
        .where(AiProbeAnswer.client_id == cid, AiProbeRun.client_id == cid, AiProbeRun.mode == "live",
               AiProbeAnswer.asked_at >= since, AiProbeAnswer.status.in_(("ok", "partial")))
        .order_by(AiProbeAnswer.asked_at.desc()).limit(AI_ROWS)).all()
    seen = Counter()
    for (links,) in rows:
        hosts = {r.get("host") for r in links or [] if isinstance(r, dict) and r.get("class") == "other"}
        seen.update(h for h in hosts if isinstance(h, str) and h)
    return bool(rows), [(h, n) for h, n in sorted(seen.items(), key=lambda kv: (-kv[1], kv[0]))[:CANDIDATES]]


def _competitors_stage(db: Session, cid, row: Brief | None, now: datetime, keep: dict | None = None) -> dict:
    text = (row.data or {}).get("competitors") if row else None
    # одни ссылки на страницы в соцсетях без названий: искать в ответах нечего, но конкурентов человек указал
    listed = ai_panel.parse_competitors(text) or ai_panel.parse_list(text, ai_panel.MAX_COMPETITORS, 300)
    probed, candidates = _candidates(db, cid, now)
    if keep is not None:
        keep[cid] = candidates
    detail = {"brief": len(listed), "candidates": len(candidates)}
    if listed:
        return _s("done", None, **detail)
    if candidates:
        return _s("partial", "competitors_candidates", **detail)
    return _s("action", "competitors_none" if probed else "ai_probe_off", **detail)


def _directions_stage(db: Session, cid, site: Site | None) -> dict:
    """Перспективные направления: темы стратегии с приоритетом (strategy.build), когда пришел набор тем."""
    if site is None:
        return _s("action", "no_site")
    ts = strat.topic_set_of(db, cid, site)
    row = strat.latest(db, cid, site)
    if row is None:
        if ts is None:
            return _s("waiting", "topic_set_missing")
        return _s("action", "strategy_not_built", topics=len(ts.topics or []), auto=strat.auto_approves(db, cid))
    topics = [t for t in (row.result or {}).get("topics") or [] if isinstance(t, dict)]
    levels = Counter(t.get("level") for t in topics)
    detail = {"topics": len(topics), "high": levels.get("high", 0)}
    if strat._stale(db, row, site, ts, strat._vetoes(db, cid, site)):
        return _s("partial", "strategy_stale", row.built_at, **detail, auto=strat.auto_approves(db, cid))
    return _s("done", None, row.built_at, **detail)


def _guard(db: Session, fn, *args) -> dict:
    """Сбой одного этапа не прячет остальные: этап получает failed без текста ошибки. Каждый этап идет в своей точке
    сохранения (SAVEPOINT): ошибка SQL откатывает только ее, транзакция остается рабочей для следующих этапов и
    следующих клиентов (echo-ctl numbers идет одной транзакцией READ ONLY)."""
    try:
        with db.begin_nested():
            return fn(*args)
    except Exception as exc:  # noqa: BLE001 - причину наружу не отдаем, только имя класса
        return {"state": "failed", "reason": None, "at": None, "detail": {"error": type(exc).__name__}}


def stages(db: Session, client_ids, auto: bool = True, now: datetime | None = None,
           candidates: dict | None = None) -> dict[uuid.UUID, dict]:
    """{client_id: {key: {state, reason, at, detail}}} по KEYS. Источники и строки плана читаются пакетно, страницы,
    стратегия и анкета по клиенту (несколько запросов на клиента). auto: автозапуск диагностики включен
    (ECHO_SITE_AUTO_PLAN); выключен: диагностика не «в очереди», а ждет кнопку. candidates: словарь, куда положить
    кандидатов в конкуренты по клиенту (чтобы кабинет не считал их второй раз)."""
    ids = list(client_ids)
    if not ids:
        return {}
    now = now or datetime.now(UTC)
    sites = {s.client_id: s for s in db.scalars(select(Site).where(Site.client_id.in_(ids)))}
    plans = {p.client_id: p for p in db.scalars(select(SitePlan).where(SitePlan.client_id.in_(ids)))}
    indexes = {i.client_id: i for i in db.scalars(select(SiteIndex).where(SiteIndex.client_id.in_(ids)))}
    briefs = {b.client_id: b for b in db.scalars(select(Brief).where(Brief.client_id.in_(ids)))}
    wqs = {w.client_id: w for w in db.scalars(select(WmQuery).where(WmQuery.client_id.in_(ids)))}
    sources = client_stage.source_states(db, ids)
    held = set(db.scalars(service_hold.held_ids(service_hold.FULL).where(Client.id.in_(ids))))
    out = {}
    for cid in ids:
        site, plan = sites.get(cid), plans.get(cid)
        site_state = _guard(db, _site_stage, site, plan, auto, now, cid in held)
        if (site_state["detail"].get("retry_at") and work_access.enforcing()
                and not work_access.allows(db, cid, "diagnostics")):
            del site_state["detail"]["retry_at"]  # без оплаты досылка сайт не берет: повтора не обещаем
        out[cid] = {
            "site": site_state,
            "company": _guard(db, _company_stage, db, cid, briefs.get(cid)),
            "pages": _guard(db, _pages_stage, db, cid, site, site_state, indexes.get(cid)),
            "tech": _guard(db, _tech_stage, site_state, plan),
            "demand": _guard(db, _demand_stage, site, sources[cid], wqs.get(cid)),
            "sources": _guard(db, _sources_stage, site, sources[cid]),
            "competitors": _guard(db, _competitors_stage, db, cid, briefs.get(cid), now, candidates),
            "directions": _guard(db, _directions_stage, db, cid, site),
        }
    return out


def view(db: Session, client_id, auto: bool = True) -> dict:
    """Ответ кабинета: этапы по порядку KEYS и кандидаты в конкуренты (сайты из ответов нейросетей, только адреса)."""
    found: dict = {}
    one = stages(db, [client_id], auto, candidates=found)[client_id]
    return {"stages": [{"key": k, **one[k]} for k in KEYS],
            "candidates": [{"host": h, "answers": n} for h, n in found.get(client_id, [])]}
