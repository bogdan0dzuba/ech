"""Стратегия продвижения: чтение входов из базы, версии, отклонения тем, согласование плана (Issue #452, docs/STRATEGY.md).

Сборка не ходит в сеть: брифом, числами «Здоровья сайта», последним планом оптимизации, набором тем и отклонениями
клиента. Каждая выборка ограничена клиентом и его сайтом (составные ключи в базе не дают сослаться на чужой сайт).
Версия неизменна после записи, кроме однократного согласования плана месяца по plan_sha.
"""
import logging
import sys
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from echo_api import (
    article_review,
    connections,
    pii,
    service_hold,
    site_health,
    site_index,
    site_plan_service,
    webmaster_queries,
    work_access,
)
from echo_api import brief as brief_mod
from echo_api import site_index_service as sis
from echo_api import strategy as st
from echo_api import strategy_plan as plan_mod
from echo_api.db_locks import client_first, person_first
from echo_api.models import (
    Article,
    AuditLog,
    Brief,
    Client,
    PlatformAuditLog,
    Publication,
    Site,
    SiteIndex,
    SiteIndexPage,
    SitePlan,
    Strategy,
    StrategyTopicNote,
    StrategyTopicPin,
    StrategyTopicReview,
    StrategyTopicSet,
    StrategyTopicVeto,
    StrategyTopicYmyl,
    now,
)
from echo_api.service_package import month_cap, month_cap_view

log = logging.getLogger("echo_api.strategy")

BUILDS_PER_DAY = 30
SETS_PER_DAY = 20
MAX_VERSIONS_SHOWN = 20
LOCK_KEY = 452_001  # advisory-блокировка сборки по сайту (364_001 и другие заняты другими модулями)
REASON_MAX = 500


class StrategyError(Exception):
    def __init__(self, code: str, status: int = 409, **extra):
        super().__init__(code)
        self.code, self.status, self.extra = code, status, extra


def _iso(value):
    return site_health._iso(value)


def site_of(db: Session, client_id) -> Site | None:
    return db.scalar(select(Site).where(Site.client_id == client_id))


def _site_required(db: Session, client_id) -> Site:
    site = site_of(db, client_id)
    if site is None:
        raise StrategyError("no_site")
    return site


def _lock(db: Session, site: Site) -> None:
    db.execute(select(func.pg_advisory_xact_lock(LOCK_KEY, func.hashtext(str(site.id)))))


def _rows_first(db: Session, client_id, user_id) -> None:
    """Перед вставкой набора, версии и отклонения: база проверяет у них сайт раньше клиента и человека, навстречу
    сохранению сайта (#1496). Берем сами в общем порядке (db_locks)."""
    if user_id is not None:
        person_first(db, user_id)
    client_first(db, client_id)


def topic_set_of(db: Session, client_id, site: Site) -> StrategyTopicSet | None:
    return db.scalar(select(StrategyTopicSet).where(StrategyTopicSet.client_id == client_id,
                                                    StrategyTopicSet.site_id == site.id)
                     .order_by(StrategyTopicSet.imported_at.desc(), StrategyTopicSet.id.desc()).limit(1))


def known_topic_keys(db: Session, client_id) -> frozenset:
    """Ключи тем, которые уже в наборе клиента или отклонены: такие запросы не предлагаются кандидатами (#679)."""
    site = site_of(db, client_id)
    if site is None:
        return frozenset()
    keys = set(_vetoes(db, client_id, site))
    ts = topic_set_of(db, client_id, site)
    for t in (ts.topics if ts else None) or []:
        if isinstance(t, dict) and isinstance(t.get("query"), str):
            keys.add(st.topic_key(t["query"]))
    keys.discard("")
    return frozenset(keys)


def _vetoes(db: Session, client_id, site: Site) -> dict:
    rows = db.scalars(select(StrategyTopicVeto).where(StrategyTopicVeto.client_id == client_id,
                                                      StrategyTopicVeto.site_id == site.id)).all()
    # ключ пересчитывается из запроса: смена правил нормализации не теряет отклонения (приемка схемы, Д2)
    out = {}
    for r in rows:
        out[st.topic_key(r.query) or r.topic_key] = {"query": r.query, "reason": r.reason or None,
                                                        "rejected_at": _iso(r.rejected_at)}
    return out


def cloud_brief_sha(db: Session, client_id) -> str:
    """Полный sha256 текущего облачного брифа (тот же текст, что выгружается генерации, решения 80 и 87)."""
    row = db.get(Brief, client_id)
    return brief_mod.public_full_sha(brief_mod.public_text(row.data if row else {}, brief_mod.site_domain(db, client_id)))


def _pins(db: Session, client_id, site: Site) -> dict:
    """Закрепленные темы (замена из резерва, миграция 0097): ключ темы -> место в плане и запрос замененной темы. Ключи
    пересчитываются из запроса, как у отклонений."""
    rows = db.scalars(select(StrategyTopicPin).where(StrategyTopicPin.client_id == client_id,
                                                     StrategyTopicPin.site_id == site.id)).all()
    return {(st.topic_key(r.query) or r.topic_key): {"slot": int(r.slot), "replaces": r.replaces_query,
                                                      "replaces_key": st.topic_key(r.replaces_query) or r.replaces_key, "at": _iso(r.pinned_at)}
            for r in rows}


def _open_pins(db: Session, client_id, site: Site) -> dict:
    """Закрепления, которые еще держат место в плане: без тех, по которым статья уже написана после замены. Иначе
    выполненная замена занимала бы место новой темы в каждом следующем плане. В хеш решений входят все закрепления."""
    from echo_api import generation_input as gen  # модули ссылаются друг на друга

    rows = db.scalars(select(StrategyTopicPin).where(StrategyTopicPin.client_id == client_id,
                                                     StrategyTopicPin.site_id == site.id)).all()
    written = dict(db.execute(select(Article.slug, Article.created_at).where(Article.client_id == client_id)).all())
    done = {st.topic_key(r.query) for r in rows
            if (at := written.get(gen.translit(r.query))) is not None and at > r.pinned_at}
    return {k: v for k, v in _pins(db, client_id, site).items() if k not in done}


def _notes(db: Session, client_id, site: Site) -> dict:
    rows = db.scalars(select(StrategyTopicNote).where(StrategyTopicNote.client_id == client_id,
                                                      StrategyTopicNote.site_id == site.id)).all()
    return {(st.topic_key(r.query) or r.topic_key): {"text": r.note, "at": _iso(r.updated_at)} for r in rows}


def notes_of(db: Session, client_id) -> dict:
    """Комментарии клиента к темам сайта: ключ темы -> {"text", "at"} (для экрана «Стратегия» админки)."""
    site = site_of(db, client_id)
    return {} if site is None else _notes(db, client_id, site)


def _veto_sha(vetoes: dict, pins: dict | None = None) -> str:
    """Хеш отклонений клиента; закрепления (замена темы) входят в него, только когда они есть: версии до замен не
    устаревают (хеш прежний)."""
    if not pins:
        return st.sha(sorted(vetoes))
    return st.sha([sorted(vetoes), sorted((k, p["slot"]) for k, p in pins.items())])


def _plan_row(db: Session, client_id, site: Site) -> dict:
    row = db.scalar(select(SitePlan).where(SitePlan.client_id == client_id))
    if row is None or row.result is None or site_plan_service.interrupted(row.result) > 0:
        # метка обрывов первой диагностики (решение 969) не план: настоящего итога проверки еще нет
        return {"plan": None, "reason": "plan_missing", "finished_at": None}
    if row.site_url != site.url or site_plan_service.own_result(row.result, site.url) is None:
        # итог прежнего адреса, пока новый не проверен (в том числе когда его проверка оборвалась), не план нового (#983)
        return {"plan": None, "reason": "plan_other_site", "finished_at": _iso(row.finished_at)}
    return {"plan": row.result, "reason": None, "finished_at": _iso(row.finished_at)}


def page_index(db: Session, client_id, site: Site) -> dict | None:
    """Индекс страниц сайта (Issue #624): полнота по карте сайта и страницы. None: индекса этого адреса нет."""
    state = db.get(SiteIndex, client_id)
    if state is None or state.site_url != site.url or state.site_id != site.id:
        return None
    rows = {r.url: {"kind": r.kind, "final_url": r.final_url, "title": r.title, "h1": r.h1, "noindex": r.noindex,
                    "links": r.links, "lost": r.links_lost}
            for r in db.execute(select(SiteIndexPage.url, SiteIndexPage.kind, SiteIndexPage.final_url,
                                       SiteIndexPage.title, SiteIndexPage.h1, SiteIndexPage.noindex,
                                       SiteIndexPage.links, SiteIndexPage.links_lost)
                                .where(SiteIndexPage.client_id == client_id)).all()}
    out = site_index.summary({"urls": state.targets, "sitemap_count": state.sitemap_count,
                              "sitemap_state": state.sitemap_state, "cut": state.targets_cut}, rows)
    running = bool(state.running and state.heartbeat_at is not None
                   and (now() - state.heartbeat_at).total_seconds() < sis.HEARTBEAT_STALE)
    out.update(running=running, finished_at=_iso(state.finished_at), updated_at=_iso(state.updated_at),
               stop=state.stop)
    return out


def pages_state(db: Session, client_id, site: Site) -> str:
    """Полнота списка страниц кодом (`strategy.pages_state`) по тем же данным, что у сборки."""
    return st.pages_state(_plan_row(db, client_id, site), page_index(db, client_id, site))


def _index_ref(index: dict | None) -> str | None:
    """Признак версии индекса для «устарела»: новый список адресов (запуск плана) или конец прохода дочитывания."""
    return None if not index else "%s/%s" % (index.get("updated_at"), index.get("finished_at"))


def _index_now(db: Session, client_id, site: Site) -> str | None:
    """Признак версии индекса без чтения страниц и ссылок: сверка идет на каждый запрос экрана (Issue #654)."""
    row = db.execute(select(SiteIndex.updated_at, SiteIndex.finished_at).where(
        SiteIndex.client_id == client_id, SiteIndex.site_url == site.url, SiteIndex.site_id == site.id)).first()
    return None if row is None else _index_ref({"updated_at": _iso(row.updated_at), "finished_at": _iso(row.finished_at)})


def site_pages(db: Session, client_id, site: Site) -> list:
    """Свои страницы для выгрузки site-pages.tsv (#514): индекс обхода плана того же адреса и индекс страниц сайта, без
    повторов, по порядку: обход, затем карта сайта. [{"url", "title", "h1"}]."""
    out, seen = [], set()
    plan = _plan_row(db, client_id, site)["plan"]
    listed = list(plan.get("pages") or []) if isinstance(plan, dict) and plan.get("status") == "ok" else []
    index = page_index(db, client_id, site)
    listed += (index or {}).get("pages") or []
    for p in listed:
        if not isinstance(p, dict) or not isinstance(p.get("url"), str):
            continue
        k = site_index.key(p["url"])
        if k in seen:
            continue
        seen.add(k)
        out.append({"url": p["url"], "title": p.get("title"), "h1": p.get("h1")})
    return out


def _reviews(db: Session, client_id, site: Site) -> dict:
    rows = db.scalars(select(StrategyTopicReview).where(StrategyTopicReview.client_id == client_id,
                                                        StrategyTopicReview.site_id == site.id)).all()
    # ключ пересчитывается из запроса, как у отклонений: смена правил нормализации не теряет решения
    return {st.topic_key(r.query) or r.topic_key: {"query": r.query, "decision": r.decision, "reason": r.reason or None,
                                                   "at": _iso(r.decided_at)} for r in rows}


def _review_sha(reviews: dict) -> str | None:
    return st.sha(sorted((k, v["decision"]) for k, v in reviews.items())) if reviews else None


def _articles(db: Session, client_id) -> list:
    rows = db.execute(select(Article.title, Article.slug, Publication.url)
                      .outerjoin(Publication, (Publication.article_id == Article.id)
                                 & (Publication.client_id == Article.client_id)
                                 & (Publication.channel == "site") & (Publication.status == "published"))
                      .where(Article.client_id == client_id, Article.status != "rejected")).all()
    return [{"title": t, "slug": sl, "url": u} for t, sl, u in rows]


def _set_view(ts: StrategyTopicSet | None) -> dict | None:
    if ts is None:
        return None
    return {"id": str(ts.id), "source": ts.source, "generator": ts.generator or None, "brief_sha": ts.brief_sha,
            "count": len(ts.topics or []), "imported_at": _iso(ts.imported_at), "site_url": ts.site_url,
            "sha256": ts.sha256}


def _today_count(db: Session, model, column, client_id, site_id) -> int:
    since = now() - timedelta(days=1)
    return db.scalar(select(func.count()).select_from(model).where(model.client_id == client_id,
                                                                   model.site_id == site_id, column > since)) or 0


# ---------------------------------------------------------------- набор тем (админка)

def import_topic_set(db: Session, client_id, admin_user, body) -> StrategyTopicSet:
    """Проверить и сохранить набор тем сайта клиента. Коммит делает вызывающий (вместе с журналом платформы)."""
    site = _site_required(db, client_id)
    if not work_access.allows(db, client_id, "topics"):
        raise StrategyError("work_unavailable")
    try:
        clean = st.validate_topic_set(body)
    except st.TopicSetError as exc:
        raise StrategyError(exc.code, 422, index=exc.index, field=exc.field) from None
    _lock(db, site)
    if clean["brief_sha"] != cloud_brief_sha(db, client_id):
        raise StrategyError("brief_mismatch")  # набор сделан не по текущей анкете: темы и факты могли разойтись
    if _today_count(db, StrategyTopicSet, StrategyTopicSet.imported_at, client_id, site.id) >= SETS_PER_DAY:
        raise StrategyError("rate_limited", 429)
    _rows_first(db, client_id, admin_user.id if admin_user else None)
    ts = StrategyTopicSet(id=uuid.uuid4(), client_id=client_id, site_id=site.id, site_url=site.url,
                          source=clean["source"], generator=clean["generator"], sha256=st.sha(clean),
                          brief_sha=clean["brief_sha"], topics=clean["topics"], imported_at=now(),
                          imported_by=admin_user.id if admin_user else None)
    db.add(ts)
    db.flush()
    return ts


def import_delivered_topic_set(db: Session, client_id, body, *, merge_sha: str) -> tuple[StrategyTopicSet, bool]:
    """Набор тем из ech-content (доставка статей, docs/CONTENT-REPO.md, раздел 4, пункт 7): те же проверки, что у ручной вставки
    (validate_topic_set, brief_sha равен текущему облачному брифу, предел наборов в сутки), и сверх них те, что при
    ручном пути делает человек и скрипт check_topic_set: source только `model`, ПДн в запросе и активе (модуль pii). Число
    спроса здесь поставила упаковка из снимка Вордстата, а не модель (#769). Возвращает (набор, новый). Набор
    с теми же темами, который у сайта уже загружался (любой, не только последний), не грузится заново и бриф для него не
    сверяется: ручная загрузка после него не затирается файлом, который остался в ech-content, а смена брифа не делает
    его отказом. Исключение одно: действующий набор без чисел получает их один раз новой записью. Сайта нет, бриф сменился или набор не принят: StrategyError с кодом. Коммит делает
    вызывающий; журнал платформы: strategy.topics_delivery (id, число тем, хеши, без текста тем)."""
    try:
        clean = st.validate_topic_set(body, measured=True)
    except st.TopicSetError as exc:
        raise StrategyError(exc.code, 422, index=exc.index, field=exc.field) from None
    if clean["source"] != "model":
        raise StrategyError("not_model", 422, field="source")
    for i, topic in enumerate(clean["topics"]):
        for fields, name in ((("query", "asset"), "query"), (("segment",), "segment"), (("service",), "service")):
            if any(pii.kinds(topic.get(k) or "", names=False) for k in fields):
                raise StrategyError("pii", 422, index=i, field=name)
    site = _site_required(db, client_id)
    _lock(db, site)
    if not work_access.allows(db, client_id, "topics"):
        raise StrategyError("work_unavailable")
    digest = st.sha(st.without_demand(clean))  # без чисел: набор узнает и прежний код после отката
    same = [r for r in db.scalars(select(StrategyTopicSet).where(
        StrategyTopicSet.client_id == client_id, StrategyTopicSet.site_id == site.id, StrategyTopicSet.source == "model",
        StrategyTopicSet.brief_sha == clean["brief_sha"]).order_by(StrategyTopicSet.imported_at.desc(), StrategyTopicSet.id.desc()))
        if st.sha(st.without_demand({"source": r.source, "generator": r.generator, "brief_sha": r.brief_sha,
                                     "topics": r.topics})) == digest]
    fresh_brief = clean["brief_sha"] == cloud_brief_sha(db, client_id)
    if same:  # раньше отказа по брифу: после новой версии брифа уже загруженный набор не становится отказом
        current = topic_set_of(db, client_id, site)
        gets_demand = st.has_demand(clean["topics"]) and not st.has_demand(same[0].topics)
        if not (gets_demand and fresh_brief and current is not None and current.id == same[0].id):
            return same[0], False
    if not fresh_brief:
        raise StrategyError("brief_mismatch")
    if _today_count(db, StrategyTopicSet, StrategyTopicSet.imported_at, client_id, site.id) >= SETS_PER_DAY:
        raise StrategyError("rate_limited", 429)
    _rows_first(db, client_id, None)
    # сборка первого плана в этой же транзакции возьмет подключение, а набор ниже уже держит сайт (Issue #1514)
    webmaster_queries.hold_connection(db, client_id)
    ts = StrategyTopicSet(id=uuid.uuid4(), client_id=client_id, site_id=site.id, site_url=site.url,
                          source=clean["source"], generator=clean["generator"], sha256=digest,
                          brief_sha=clean["brief_sha"], topics=clean["topics"], imported_at=now(), imported_by=None)
    db.add(ts)
    db.add(PlatformAuditLog(actor_user_id=None, actor_role="system", action="strategy.topics_delivery",
                            object_id=str(client_id), detail={"topics": len(ts.topics), "sha256": digest,
                                                              "merge_sha": merge_sha}))
    db.flush()
    return ts, True


def topic_set_view(db: Session, client_id) -> dict:
    site = site_of(db, client_id)
    if site is None:
        return {"site": None, "topic_set": None, "topics": []}
    ts = topic_set_of(db, client_id, site)
    return {"site": site.url, "topic_set": _set_view(ts), "topics": list(ts.topics) if ts else []}


# ---------------------------------------------------------------- сборка версии (кабинет)

def _check_first_draft(db: Session, site: Site, delivery: StrategyTopicSet) -> None:
    """Вызывается под блокировкой сайта. Черновик без набора тем не мешает первому плану."""
    cid = site.client_id
    if delivery.client_id != cid or delivery.site_id != site.id or delivery.site_url != site.url:
        raise StrategyError("draft_not_ready")
    existing = db.scalar(select(Strategy.id).where(
        Strategy.client_id == cid, Strategy.site_id == site.id, Strategy.topic_set_id.is_not(None)
    ).limit(1))
    if existing is not None:
        raise StrategyError("draft_not_ready")
    state = brief_mod.public_state(db, cid)
    if (state["deletion_pending"] or not state["ready"] or not state["approved"]
            or state["full_sha"] != delivery.brief_sha):
        raise StrategyError("draft_not_ready")


def calculate(db: Session, client_id, site: Site, ts: StrategyTopicSet | None, *, health: dict | None = None,
              writable: frozenset | None = None, lock: bool = True) -> tuple[dict, list, str]:
    """Расчет стратегии по сохраненным данным без записи: (результат, входы, хеш отклонений). Им пользуются сборка и
    проверка `strategy_next.missing`; она ничего не сохранит и идет без блокировки строк (`lock=False`)."""
    brief_row = db.get(Brief, client_id)
    brief = dict(brief_row.data or {}) if brief_row else {}
    if health is not None and health.get("site") != site.url:
        health = None  # здоровье собрано по прежнему адресу: числа чужого сайта в стратегию не идут
    plan_row = _plan_row(db, client_id, site)
    topic_set = None
    if ts is not None:
        topic_set = {"source": ts.source, "generator": ts.generator, "brief_sha": ts.brief_sha,
                     "topics": ts.topics, "imported_at": _iso(ts.imported_at)}
    vetoes = _vetoes(db, client_id, site)
    pins = _pins(db, client_id, site)
    reviews = _reviews(db, client_id, site)
    index = page_index(db, client_id, site)
    cap = month_cap_view(db, client_id)
    month = cap["value"]
    tariff = cap["tariff"]
    month_note = None  # тариф назначен, но не начался: клиенту это не «нет тарифа» (честность: своя причина)
    if month is None and tariff is not None and not tariff["started"]:
        month_note = "тариф начнется %s: потолок статей в месяц берется из тарифа клиента" % ".".join(
            reversed(tariff["started_on"].split("-")))
    yandex = webmaster_queries.by_key(db, client_id, lock=lock)
    feedback = article_review.topic_feedback(db, client_id, now().date())
    page_feedback = article_review.page_feedback(db, client_id, ts.topics if ts is not None else [])
    by_slug = article_review.topics_by_slug(db, client_id, site)  # группа статьи, написанной и по прежнему набору тем
    articles = [{**a, **{k: (by_slug.get(a["slug"]) or {}).get(k) for k in ("cluster", "service", "query")}}
                for a in _articles(db, client_id)]
    result = st.build(brief=brief, site_url=site.url, health=health, plan_row=plan_row, topic_set=topic_set,
                      articles=articles, vetoes=vetoes, month_articles=month,
                      brief_sha=cloud_brief_sha(db, client_id),
                      google={"gsc": bool(site.gsc_site_url), "ga4": bool(site.ga4_property_id)},
                      page_index=index, reviews=reviews, yandex=yandex, month_note=month_note,
                      pins=_open_pins(db, client_id, site), feedback=feedback,
                      page_feedback=page_feedback, writable=writable)
    inputs = [
        {"name": "brief", "status": "ok" if brief_row and brief_row.data else "no_data",
         "at": _iso(brief_row.updated_at) if brief_row else None, "ref": result["brief_sha"]},
        {"name": "month_articles", "status": "ok" if month else "no_data", "value": month},
        {"name": "health", "status": "ok" if health else "no_data", "at": (health or {}).get("generated_at")},
        {"name": "site_plan", "status": "ok" if plan_row["plan"] else "no_data", "at": plan_row["finished_at"],
         "reason": plan_row["reason"]},
        {"name": "topic_set", "status": "ok" if ts else "no_data", "at": _iso(ts.imported_at) if ts else None,
         "ref": ts.sha256 if ts else None},
        {"name": "vetoes", "status": "ok", "count": len(vetoes), "pins": len(pins)},
        {"name": "page_index", "status": "ok" if index else "no_data", "at": (index or {}).get("finished_at"),
         "ref": _index_ref(index)},
        {"name": "reviews", "status": "ok", "count": len(reviews), "ref": _review_sha(reviews)},
        # популярные запросы Вебмастера (Issue #679): как числа «Здоровья сайта», снимок на момент сборки; новый
        # снимок версию устаревшей не делает (иначе согласование срывалось бы каждые сутки)
        {"name": "yandex_queries", "status": "ok" if yandex else "no_data",
         "at": (yandex or {}).get("meta", {}).get("fetched_at")},
        # выводы из вышедших статей: тоже снимок на момент сборки, новые дни версию устаревшей не делают
        {"name": "article_feedback", "status": feedback["status"], "at": feedback["to"], "reason": feedback["reason"]},
        {"name": "page_feedback", "status": page_feedback["status"], "at": page_feedback["to"],
         "reason": page_feedback["reason"]},
    ]
    return result, inputs, _veto_sha(vetoes, pins)


def _without_changed_google(health: dict | None, before: dict, after: dict) -> dict | None:
    """Здоровье без источников Google, выбор которых сняли или сменили, пока оно собиралось: числа уже стерты."""
    gone = {_GOOGLE_HEALTH_KEYS[key] for key in before if before[key] != after[key]}
    if health is None or not gone:
        return health
    return {**health, "sources": [s for s in health.get("sources") or [] if s.get("key") not in gone]}


def saved_health(db: Session, client_id) -> dict | None:
    """«Здоровье сайта» внутри транзакции вызывающего: у системной сборки и у проверки `strategy_next.missing` порядок
    тем считается по одним и тем же числам. Числа необязательны: сбой откатывает только точку сохранения."""
    try:
        with db.begin_nested():
            return site_health.build(db, client_id, nested=True)
    except Exception:  # noqa: BLE001 - без чисел «нет данных»
        _no_health()
        return None


def _no_health() -> None:
    log.warning("стратегия: здоровье сайта не собрано (%s)", type(sys.exc_info()[1]).__name__)


def build(db: Session, client_id, user_id, *, delivery: StrategyTopicSet | None = None,
          follow_up: bool = False) -> Strategy:
    """Ручная сборка читает здоровье до блокировки. При доставке блокировка уже взята вместе с записью набора.
    В этом случае сбой необязательного источника откатывает только точку сохранения (PR 465, B1).
    Системные сборки: `delivery` это первый черновик после набора тем, `follow_up` это черновик следующего плана
    (`strategy_next`, звать через его `run`). Условия обеих проверяются здесь под блокировкой сайта."""
    from echo_api import strategy_next  # модули ссылаются друг на друга

    system = delivery is not None or follow_up
    site = _site_required(db, client_id)
    google = {"gsc": site.gsc_site_url, "ga4": site.ga4_property_id}  # чьи числа Google войдут в здоровье
    if not work_access.allows(db, client_id, "strategy"):
        raise StrategyError("work_unavailable")
    if system:
        health = saved_health(db, client_id)
    else:
        try:
            health = site_health.build(db, client_id)
        except Exception:  # noqa: BLE001 - числа источников необязательны: без них «нет данных»
            health = None
            _no_health()
            db.rollback()
    db.expire_all()  # сайт читается заново из базы: адрес мог смениться, пока собиралось здоровье (до сборки записей нет)
    site = _site_required(db, client_id)
    _lock(db, site)
    if not work_access.allows(db, client_id, "strategy"):
        raise StrategyError("work_unavailable")
    if _today_count(db, Strategy, Strategy.built_at, client_id, site.id) >= BUILDS_PER_DAY:
        raise StrategyError("rate_limited", 429)
    ts = topic_set_of(db, client_id, site)
    if delivery is not None:
        _check_first_draft(db, site, delivery)
        if ts is None or ts.id != delivery.id:
            raise StrategyError("draft_not_ready")
    known = strategy_next.check(db, client_id, site, ts) if follow_up else None
    # Отключение Google берет ту же блокировку (erase_google_data): оно либо дождется этой версии и сотрет в ней числа,
    # либо уже сняло выбор сайта, и числа из здоровья, собранного раньше, в версию не попадут (решение 1507). Строка
    # подключения Яндекса и сайт раньше нее, как у connections.revoke: иначе сборка и отключение ждут друг друга.
    # Человек и клиент до них, в общем порядке (db_locks)
    _rows_first(db, client_id, user_id)
    webmaster_queries.hold_connection(db, client_id)
    db.execute(select(Site.id).where(Site.id == site.id).with_for_update(read=True, key_share=True))
    db.execute(select(func.pg_advisory_xact_lock(connections.REPORT_LOCK_NS, connections.report_lock_key(client_id))))
    db.refresh(site, ["gsc_site_url", "ga4_property_id"])
    health = _without_changed_google(health, google, {"gsc": site.gsc_site_url, "ga4": site.ga4_property_id})
    result, inputs, veto_sha = calculate(
        db, client_id, site, ts, health=health,
        writable=strategy_next.writable(db, client_id, ts) if follow_up else None)
    if delivery is not None:
        # Обновления не идут в генерацию. Новая тема в резерве за пределом месяца тоже не дает задания автору.
        chosen = set(result["month_plan"]["topics"])
        if (result["brief_sha"] != delivery.brief_sha or result["pages"]["status"] != "ok"
                or not any(t["key"] in chosen and t["decision"] == "new" for t in result["topics"])):
            raise StrategyError("draft_not_ready")
    if follow_up:
        strategy_next.accept(db, client_id, result, known)
    version = (db.scalar(select(func.max(Strategy.version)).where(Strategy.site_id == site.id)) or 0) + 1
    row = Strategy(id=uuid.uuid4(), client_id=client_id, site_id=site.id, site_url=site.url, version=version,
                   topic_set_id=ts.id if ts else None, veto_sha=veto_sha, inputs=inputs, result=result,
                   plan_sha=st.plan_sha(result), built_at=now(), built_by=user_id)
    db.add(row)
    role = "system" if system else "client"
    db.add(AuditLog(client_id=client_id, actor_user_id=user_id, actor_role=role, action="strategy.build",
                    object_id=str(row.id), detail={"version": version}))
    db.flush()
    return row


def latest(db: Session, client_id, site: Site) -> Strategy | None:
    """Последняя версия. Поля читаются из базы заново: версию могли согласовать, пока вызывающий ждал блокировку, а
    объект сеанса прочитан до нее (1267, С1: система перезаписывала согласование клиента)."""
    return db.scalar(select(Strategy).where(Strategy.client_id == client_id, Strategy.site_id == site.id)
                     .order_by(Strategy.version.desc()).limit(1).execution_options(populate_existing=True))


def _stale(db: Session, row: Strategy, site: Site, ts: StrategyTopicSet | None, vetoes: dict) -> list:
    """Почему версия устарела: после сборки менялись адрес сайта, набор тем, отклонения клиента, облачный бриф, потолок
    статей в месяц или план оптимизации (docs/STRATEGY.md, раздел 6)."""
    out = []
    if row.site_url != site.url:
        out.append("site_changed")
    if (ts.id if ts else None) != row.topic_set_id:
        out.append("topics_changed")
    if _veto_sha(vetoes, _pins(db, row.client_id, site)) != row.veto_sha:
        out.append("vetoes_changed")  # отклонили или вернули тему, заменили тему из резерва
    at = {i.get("name"): i for i in row.inputs or [] if isinstance(i, dict)}
    if cloud_brief_sha(db, row.client_id) != (row.result or {}).get("brief_sha"):
        out.append("brief_changed")
    month = month_cap(db, row.client_id)[0]
    if month != (at.get("month_articles") or {}).get("value"):
        out.append("month_changed")
    if _plan_row(db, row.client_id, site)["finished_at"] != (at.get("site_plan") or {}).get("at"):
        out.append("plan_changed")
    # версия до индекса страниц и решений человека (Issue #624) их не знала: без индекса и решений она не устарела
    if _index_now(db, row.client_id, site) != (at.get("page_index") or {}).get("ref"):
        out.append("index_changed")
    if _review_sha(_reviews(db, row.client_id, site)) != (at.get("reviews") or {}).get("ref"):
        out.append("reviews_changed")
    return out


PLAN_SEEN = "content_input.plan_seen"
PLAN_MISSING = "content_input.plan_missing"
MANUAL_EXPORT = "strategy.generation_export"


def last_plan_transfer(db: Session, client_id):
    """Оба кабинета читают одно последнее событие клиента. Возврат к старому хешу не оживляет старую передачу."""
    log_row = PlatformAuditLog
    return db.execute(select(log_row.action, log_row.created_at, log_row.detail).where(
        log_row.action.in_((MANUAL_EXPORT, PLAN_SEEN, PLAN_MISSING)), log_row.object_id == str(client_id))
        .order_by(log_row.created_at.desc(), log_row.id.desc()).limit(1)).first()


def plan_handed_at(db: Session, client_id, plan_sha: str):
    last = last_plan_transfer(db, client_id)
    if last is not None and last.action != PLAN_MISSING and (last.detail or {}).get("plan_sha") == plan_sha:
        return _iso(last.created_at)
    return None


def _generation_state(db: Session, client_id, row: Strategy) -> dict | None:
    """Передача согласованного плана (#548): ручная выгрузка или подтверждение при чтении манифеста.
    Наружу идут только состояние и дата. Это не подтверждение запуска автора.
    None, когда передать нельзя, пока что-то не изменится не по вине админа: план не согласован или устарел (сменились
    адрес сайта или облачный бриф), в плане не осталось тем (все отклонены), заявка на удаление, собственный клиент
    Echo AI (выгрузки нет). Одно правило с выгрузкой: `generation_input.prepare`; `slug_random` (адрес папки еще не
    переименован) и состояние облачного брифа решает админ, клиенту остается «ждет»."""
    if row.approved_sha is None or row.approved_sha != row.plan_sha:
        return None
    from echo_api import generation_input as gen  # модули ссылаются друг на друга
    client = db.get(Client, client_id)
    try:
        gen.prepare(db, client)
    except gen.GenerationError as exc:
        if exc.code != "slug_random":
            return None
    if brief_mod.public_state(db, client_id)["deletion_pending"]:
        return None
    handed = plan_handed_at(db, client_id, row.plan_sha)
    if handed is not None:
        return {"state": "handed", "handed_at": handed}
    return {"state": "waiting", "handed_at": None}


_GOOGLE_HEALTH_KEYS = {key: health_key for key, health_key, _title in st.GOOGLE_SOURCES}


def _hide_google(source):
    """Режим «поддержка» (решение 110, п. 4): у строк Google в «Текущем состоянии» те же правила, что в «Здоровье
    сайта»: статус и причина, без чисел, периода и даты."""
    if not isinstance(source, dict) or source.get("key") not in _GOOGLE_HEALTH_KEYS:
        return source
    hidden = site_health.hide_google_numbers({**source, "key": _GOOGLE_HEALTH_KEYS[source["key"]]})
    return {**hidden, "key": source["key"]}


def erase_google(db: Session, client_id) -> None:
    """Стереть числа Google из сохраненных версий стратегии (решение 1507). Зовет connections.erase_google_data под
    блокировкой, которую берет и сборка: версия с числами после стирания не появится. Решения по темам, план и
    согласование не меняются. Не фиксирует транзакцию."""
    for row in db.scalars(select(Strategy).where(Strategy.client_id == client_id).with_for_update()):
        state = row.result.get("state") if isinstance(row.result, dict) else None
        if not isinstance(state, list) or not any(
                isinstance(s, dict) and s.get("key") in _GOOGLE_HEALTH_KEYS and s.get("items") for s in state):
            continue
        row.result = {**row.result, "state": [
            {**s, "status": "not_connected", "reason": None, "observed_at": None, "period": None, "items": []}
            if isinstance(s, dict) and s.get("key") in _GOOGLE_HEALTH_KEYS else s for s in state]}
    db.flush()


def _current(result: dict) -> dict:
    """Проекция старой версии для чтения. Снимок и его согласованный хеш не меняются."""
    topics = result.get("topics") or []
    cards = [{**t, "key": st.topic_key(t["query"]) or t["key"]} for t in topics]
    # Допущенные темы идут раньше отказов с тем же старым ключом.
    keys: dict[str, str] = {}
    for old, card in zip(topics, cards, strict=True):
        keys.setdefault(old["key"], card["key"])
    out = {**result, "topics": cards}
    if result.get("clusters"):
        out["clusters"] = [{**c, "topics": [keys.get(k, k) for k in c["topics"]]} for c in result["clusters"]]
    plan = result.get("month_plan")
    if plan and "topics" in plan:
        out["month_plan"] = {**plan, "topics": [keys.get(k, k) for k in plan["topics"]]}
    return out


def _decision(db, model, client_id, site, key):
    """Под блокировкой сайта освобождаем занятый старый ключ только при записи."""
    rows = db.scalars(select(model).where(model.client_id == client_id, model.site_id == site.id))
    current = {st.topic_key(r.query) or r.topic_key: r for r in rows}
    return _claim(db, current, key)


def _claim(db, current, key):
    found = current.get(key)
    if found is None:
        for target, row in current.items():
            if row.topic_key == key:
                row.topic_key = target
                db.flush()
                break
    return found


def view(db: Session, client_id, hide_google: bool = False) -> dict:
    site = site_of(db, client_id)
    out = {"site": site.url if site else None, "strategy": None, "versions": [], "topic_set": None, "vetoes": [],
           "stale": [], "builds_left": 0, "auto_approve": auto_approves(db, client_id),
           # числа Вордстата в кабинете только у своих проектов; команда видит их у любого клиента в админке, вход генерации
           "demand_shown": db.scalar(select(Client.internal).where(Client.id == client_id)) is True}
    if site is None:
        return out
    ts = topic_set_of(db, client_id, site)
    vetoes = _vetoes(db, client_id, site)
    out["topic_set"] = _set_view(ts)
    out["vetoes"] = [{"key": k, **v} for k, v in sorted(vetoes.items())]
    out["builds_left"] = max(0, BUILDS_PER_DAY - _today_count(db, Strategy, Strategy.built_at, client_id, site.id))
    rows = db.scalars(select(Strategy).where(Strategy.client_id == client_id, Strategy.site_id == site.id)
                      .order_by(Strategy.version.desc()).limit(MAX_VERSIONS_SHOWN)).all()
    out["versions"] = [{"version": r.version, "built_at": _iso(r.built_at), "approved_at": _iso(r.approved_at)}
                       for r in rows]
    if rows:
        row = rows[0]
        result = _current(row.result)
        # отклонения показываются по текущему состоянию (сборка могла быть до отклонения): метка в карточке
        notes = _notes(db, client_id, site)
        for card in result.get("topics") or []:
            v = vetoes.get(card.get("key"))
            card["vetoed_now"] = None if v is None else {"reason": v["reason"], "at": v["rejected_at"]}
            card["note"] = notes.get(card.get("key"))  # комментарий клиента без отклонения (миграция 0097)
        if not out["demand_shown"]:
            result["topics"] = [st.hide_demand(c) for c in result.get("topics") or []]
        if hide_google:
            result["state"] = [_hide_google(s) for s in result.get("state") or []]
        out["strategy"] = {"version": row.version, "built_at": _iso(row.built_at), "inputs": row.inputs,
                           "result": result, "plan_sha": row.plan_sha, "approved_at": _iso(row.approved_at),
                           "approved": row.approved_sha is not None and row.approved_sha == row.plan_sha}
        out["strategy"]["approved_by_system"] = db.scalar(select(AuditLog.id).where(
            AuditLog.client_id == client_id, AuditLog.action == APPROVED_BY_SYSTEM,
            AuditLog.object_id == str(row.id)).limit(1)) is not None
        out["strategy"]["generation"] = _generation_state(db, client_id, row)
        out["stale"] = _stale(db, row, site, ts, vetoes)
        # плановые даты, этап по теме, резерв и возможность замены (приоритет 3 владельца 18.12.2026)
        out["strategy"]["plan"] = plan_mod.view(db, client_id, result, vetoes, out["strategy"]["approved"],
                                                row.approved_at, out["strategy"]["generation"], out["stale"],
                                                swap_approved=out["auto_approve"])
    return out


# ---------------------------------------------------------------- отклонение темы и согласование (кабинет, владелец)

def _key_in_latest(db: Session, client_id, site: Site, key: str) -> dict:
    row = latest(db, client_id, site)
    card = None
    if row is not None:
        card = st.cards_by_key(_current(row.result)["topics"]).get(key)
    if card is None:
        raise StrategyError("topic_not_found", 404)
    return card


def reject(db: Session, client_id, user_id, key, reason) -> None:
    if not isinstance(key, str) or not key or len(key) > 200:
        raise StrategyError("topic_not_found", 404)
    reason = reason if isinstance(reason, str) else ""
    reason = st._CONTROL.sub("", reason).strip()
    if len(reason) > REASON_MAX:
        raise StrategyError("too_long", 422)
    site = _site_required(db, client_id)
    _lock(db, site)
    card = _key_in_latest(db, client_id, site, key)
    row = _decision(db, StrategyTopicVeto, client_id, site, key)
    _rows_first(db, client_id, user_id)
    if row is None:
        db.add(StrategyTopicVeto(client_id=client_id, site_id=site.id, topic_key=key, query=card["query"][:200],
                                 reason=reason, rejected_at=now(), rejected_by=user_id))
    else:
        row.reason = reason
    _drop_pins(db, client_id, site, key=key)  # отклоненная закрепленная тема больше не закреплена
    db.add(AuditLog(client_id=client_id, actor_user_id=user_id, actor_role="client", action="strategy.topic_reject",
                    detail={"key": key}))
    db.flush()


def _drop_pins(db: Session, client_id, site: Site, key: str | None = None, replaces: str | None = None) -> None:
    """Снять закрепления: темы `key` или все замены, сделанные на место `replaces` (ключи пересчитываются из запроса)."""
    for r in db.scalars(select(StrategyTopicPin).where(StrategyTopicPin.client_id == client_id,
                                                       StrategyTopicPin.site_id == site.id)).all():
        if (key is not None and ((st.topic_key(r.query) or r.topic_key) == key)) or (
                replaces is not None and ((st.topic_key(r.replaces_query) or r.replaces_key) == replaces)):
            db.delete(r)


def restore(db: Session, client_id, user_id, key) -> None:
    if not isinstance(key, str) or not key or len(key) > 200:
        raise StrategyError("topic_not_found", 404)
    site = _site_required(db, client_id)
    _lock(db, site)
    rows = [r for r in db.scalars(select(StrategyTopicVeto).where(StrategyTopicVeto.client_id == client_id,
                                                                  StrategyTopicVeto.site_id == site.id)).all()
            if (st.topic_key(r.query) or r.topic_key) == key]
    if not rows:
        raise StrategyError("topic_not_found", 404)
    for r in rows:
        db.delete(r)
    # возврат замененной темы отменяет замену; цепочка (A на B, B на C): закрепление B снято, значит снимается и
    # замена C, сделанная на месте B
    pending = [key]
    while pending:
        cur = pending.pop()
        for pin in db.scalars(select(StrategyTopicPin).where(StrategyTopicPin.client_id == client_id,
                                                           StrategyTopicPin.site_id == site.id)).all():
            if (st.topic_key(pin.replaces_query) or pin.replaces_key) == cur:
                pending.append(st.topic_key(pin.query) or pin.topic_key)
                db.delete(pin)
        db.flush()
    db.add(AuditLog(client_id=client_id, actor_user_id=user_id, actor_role="client", action="strategy.topic_restore",
                    detail={"key": key}))
    db.flush()


MAX_NOTE = 1000


def swap(db: Session, client_id, user_id, out_key, in_key) -> None:
    """Явная замена темы плана темой из резерва (приоритет 3 владельца 18.12.2026). Только в актуальном несогласованном
    плане: согласованный план неизменен (хеш согласован), в нем остаются комментарий и отклонение. Если планы согласует
    система, клиент не успел бы заменить тему до согласования, поэтому замена доступна и после: прежний план теряет
    замененную тему, выбранная войдет в следующую версию. Тему, по которой статья уже написана, в этом режиме заменить
    нельзя: вместо замены вышла бы статья сверх нее. Замененная тема отклоняется клиентом с причиной «заменена», выбранная закрепляется на ее месте (`StrategyTopicPin.slot`), потолок
    статей в месяц и порядок остальных тем не меняются. Новая версия собирается следующим шагом (версия устарела:
    vetoes_changed). Возврат замененной темы отменяет замену."""
    for k in (out_key, in_key):
        if not isinstance(k, str) or not k or len(k) > 200:
            raise StrategyError("topic_not_found", 404)
    if out_key == in_key:
        raise StrategyError("same_topic", 422)
    site = _site_required(db, client_id)
    _lock(db, site)
    row = latest(db, client_id, site)
    if row is None:
        raise StrategyError("topic_not_found", 404)
    auto = auto_approves(db, client_id)
    if row.approved_sha is not None and not auto:
        raise StrategyError("already_approved")
    vetoes = _vetoes(db, client_id, site)
    if _stale(db, row, site, topic_set_of(db, client_id, site), vetoes):
        raise StrategyError("stale")
    result = _current(row.result)
    plan = result.get("month_plan") or {}
    plan_keys = list(plan.get("topics") or [])
    by_key = st.cards_by_key(result["topics"])
    if plan.get("status") != "ok" or out_key not in plan_keys or out_key not in by_key:
        raise StrategyError("topic_not_found", 404)
    card = by_key.get(in_key)
    if card is None:
        raise StrategyError("topic_not_found", 404)
    if in_key in plan_keys:
        raise StrategyError("already_in_plan")
    if auto and plan_mod.progress(db, client_id, [by_key[out_key]], True, None, [], list(by_key.values()))[0]["article_id"]:
        raise StrategyError("already_written")
    if card.get("decision") not in plan_mod.PRESENT or in_key in vetoes:
        raise StrategyError("not_in_reserve")
    out_card = by_key[out_key]
    reason = ("Заменена по вашему выбору на тему «%s»" % card["query"])[:REASON_MAX]
    veto = _decision(db, StrategyTopicVeto, client_id, site, out_key)
    _rows_first(db, client_id, user_id)
    if veto is None:
        db.add(StrategyTopicVeto(client_id=client_id, site_id=site.id, topic_key=out_key, query=out_card["query"][:200],
                                 reason=reason, rejected_at=now(), rejected_by=user_id))
    else:
        veto.reason = reason
    # закрепление замененной темы не снимается: она отклонена, и сборка плана его пропускает; цепочку замен A на B,
    # затем B на C разматывает restore (возврат B отменяет замену C, возврат A отменяет обе)
    _drop_pins(db, client_id, site, key=in_key)
    db.flush()
    _decision(db, StrategyTopicPin, client_id, site, in_key)
    db.add(StrategyTopicPin(client_id=client_id, site_id=site.id, topic_key=in_key, query=card["query"][:200],
                            replaces_key=out_key, replaces_query=out_card["query"][:200], slot=plan_keys.index(out_key),
                            pinned_at=now(), pinned_by=user_id))
    db.add(AuditLog(client_id=client_id, actor_user_id=user_id, actor_role="client", action="strategy.topic_swap",
                    detail={"out": out_key, "in": in_key}))
    db.flush()


def set_note(db: Session, client_id, user_id, key, text) -> None:
    """Комментарий клиента к теме последней версии без отклонения (приоритет 3 владельца 18.12.2026). Пустой текст
    удаляет комментарий. План, его хеш и согласование не меняются; комментарий видит команда Echo AI, генерации
    статей он не передается (факты в статью идут только из брифа). Текст в журнал действий не пишется."""
    if not isinstance(key, str) or not key or len(key) > 200:
        raise StrategyError("topic_not_found", 404)
    text = st._CONTROL.sub("", text if isinstance(text, str) else "").strip()
    if len(text) > MAX_NOTE:
        raise StrategyError("too_long", 422)
    site = _site_required(db, client_id)
    _lock(db, site)
    card = _key_in_latest(db, client_id, site, key)
    row = _decision(db, StrategyTopicNote, client_id, site, key)
    if not text:
        if row is not None:
            db.delete(row)
    elif row is None:
        db.add(StrategyTopicNote(client_id=client_id, site_id=site.id, topic_key=key, query=card["query"][:200],
                                 note=text, updated_at=now(), updated_by=user_id))
    else:
        row.note, row.updated_at, row.updated_by = text, now(), user_id
    db.add(AuditLog(client_id=client_id, actor_user_id=user_id, actor_role="client", action="strategy.topic_note",
                    detail={"key": key, "cleared": not text}))
    db.flush()


REVIEW_DECISIONS = ("new", "refuse")


def review(db: Session, client_id, admin_user, key, decision, reason) -> None:
    """Решение человека Echo AI по теме последней версии (Issue #624, админка, раздел «clients»). «new» только у темы,
    на которую правило ответило «нужна проверка»; «refuse» с причиной у любой темы. Повтор заменяет решение.
    Коммит и журнал платформы делает вызывающий."""
    if not isinstance(key, str) or not key or len(key) > 200:
        raise StrategyError("topic_not_found", 404)
    if decision not in REVIEW_DECISIONS:
        raise StrategyError("bad_decision", 422)
    reason = st._CONTROL.sub("", reason if isinstance(reason, str) else "").strip()
    if len(reason) > REASON_MAX:
        raise StrategyError("too_long", 422)
    if decision == "refuse" and not reason:
        raise StrategyError("reason_required", 422)  # отказ человека без причины клиенту не объяснить
    site = _site_required(db, client_id)
    _lock(db, site)
    card = _key_in_latest(db, client_id, site, key)
    if decision == "new" and card.get("rule_decision", card.get("decision")) != "check":
        raise StrategyError("not_check")  # свою страницу или статью, найденную правилом, человек не перекрывает
    row = _decision(db, StrategyTopicReview, client_id, site, key)
    if row is None:
        db.add(StrategyTopicReview(client_id=client_id, site_id=site.id, topic_key=key, query=card["query"][:200],
                                   decision=decision, reason=reason, decided_at=now(),
                                   decided_by=admin_user.id if admin_user else None))
    else:
        row.decision, row.reason, row.decided_at = decision, reason, now()
        row.decided_by = admin_user.id if admin_user else None
    db.flush()


def unreview(db: Session, client_id, key) -> None:
    """Снять решение человека: тема возвращается к решению правила."""
    if not isinstance(key, str) or not key or len(key) > 200:
        raise StrategyError("topic_not_found", 404)
    site = _site_required(db, client_id)
    _lock(db, site)
    rows = [r for r in db.scalars(select(StrategyTopicReview).where(StrategyTopicReview.client_id == client_id,
                                                                    StrategyTopicReview.site_id == site.id)).all()
            if (st.topic_key(r.query) or r.topic_key) == key]
    if not rows:
        raise StrategyError("topic_not_found", 404)
    for r in rows:
        db.delete(r)
    db.flush()


YMYL = ("нет", "медицина", "право", "финансы", "безопасность")  # как generation_input.YMYL и CHECK миграции 0078


def _ymyl_rows(db: Session, client_id, site: Site) -> dict:
    """Строки отметок человека под текущими ключами."""
    rows = db.scalars(select(StrategyTopicYmyl).where(StrategyTopicYmyl.client_id == client_id,
                                                      StrategyTopicYmyl.site_id == site.id)).all()
    # В отметке нет текста. Единственный источник запроса — действовавший при ее записи план.
    if not rows:
        return {}
    versions = db.execute(select(Strategy.id, Strategy.approved_at).where(
        Strategy.client_id == client_id, Strategy.site_id == site.id,
        Strategy.approved_sha.is_not(None), Strategy.approved_at.is_not(None)).order_by(Strategy.version.desc())).all()
    snapshots = {}
    out = {}
    for r in rows:
        version = next((v.id for v in versions if v.approved_at <= r.decided_at), None)
        if version and version not in snapshots:
            snapshots[version] = db.scalar(select(Strategy.result).where(
                Strategy.client_id == client_id, Strategy.site_id == site.id, Strategy.id == version))
        snapshot = snapshots.get(version)
        key = r.topic_key
        if snapshot:
            for card in snapshot.get("topics") or []:
                if card["key"] == key:
                    key = st.topic_key(card["query"]) or key
                    break
        out[key] = r
    return out


def ymyl_of(db: Session, client_id, site: Site) -> dict:
    return {k: (r.ymyl, r.brief_sha) for k, r in _ymyl_rows(db, client_id, site).items()}


def set_ymyl(db: Session, client_id, admin_user, key, value) -> None:
    """Человек Echo AI называет ymyl темы согласованного плана (PR #833, решение 1226): явная категория сильнее
    значения по умолчанию, value None ее снимает. Только тема действующего плана месяца (approved_plan): ymyl нужен
    plan.tsv генерации, у темы вне плана он ничего не решает. Хранится по ключу темы: тема с тем же ключом в следующем
    плане получает его снова, в том числе после смены брифа. Без записи действует «нет», решение за человека не пишется.
    Коммит и журнал платформы делает вызывающий."""
    if not isinstance(key, str) or not key or len(key) > 200:
        raise StrategyError("topic_not_found", 404)
    if value is not None and value not in YMYL:
        raise StrategyError("bad_ymyl", 422)
    site = _site_required(db, client_id)
    _lock(db, site)
    plan = approved_plan(db, client_id)
    if plan["status"] != "ok":
        raise StrategyError("not_approved")
    if key not in {t.get("key") for t in plan["topics"]}:
        raise StrategyError("topic_not_found", 404)
    row = _claim(db, _ymyl_rows(db, client_id, site), key)
    if value is None:
        if row is not None:
            db.delete(row)
    elif row is None:
        db.add(StrategyTopicYmyl(client_id=client_id, site_id=site.id, topic_key=key, ymyl=value,
                                 brief_sha=plan["brief_sha"], decided_at=now(),
                                 decided_by=admin_user.id if admin_user else None))
    else:
        row.topic_key = key
        row.ymyl, row.brief_sha, row.decided_at = value, plan["brief_sha"], now()
        row.decided_by = admin_user.id if admin_user else None
    db.flush()


def review_view(db: Session, client_id) -> dict:
    """Для админки: темы последней версии, где решает человек (правило ответило «нужна проверка» или решение уже есть),
    действующие решения, состояние индекса страниц сайта."""
    site = site_of(db, client_id)
    out = {"version": None, "built_at": None, "topics": [], "reviews": [], "pages": None, "stale": []}
    if site is None:
        return out
    reviews = _reviews(db, client_id, site)
    out["reviews"] = [{"key": k, **v} for k, v in sorted(reviews.items())]
    index = page_index(db, client_id, site)
    if index is not None:
        out["pages"] = {k: v for k, v in index.items() if k != "pages"}
    row = latest(db, client_id, site)
    if row is None:
        return out
    out["version"], out["built_at"] = row.version, _iso(row.built_at)
    out["stale"] = _stale(db, row, site, topic_set_of(db, client_id, site), _vetoes(db, client_id, site))
    for t in _current(row.result)["topics"]:
        rule = t.get("rule_decision", t.get("decision"))
        if rule != "check" and t.get("key") not in reviews:
            continue
        out["topics"].append({k: t.get(k) for k in ("key", "cluster", "query", "intent", "asset", "decision",
                                                     "decision_reason", "nearest", "priority")}
                             | {"rule_decision": rule, "review": reviews.get(t.get("key"))})
    return out


APPROVAL_MODE = "strategy.approval_mode"
APPROVED_BY_SYSTEM = "strategy.approve_system"


def auto_approves(db: Session, client_id) -> bool:
    """Согласует ли планы месяца система (решение 1267): да, пока владелец проекта не взял это на себя. Режим это
    последняя запись журнала клиента: журнал живет, пока жив клиент, отдельной таблицы не нужно."""
    detail = db.scalar(select(AuditLog.detail).where(AuditLog.client_id == client_id, AuditLog.action == APPROVAL_MODE)
                       .order_by(AuditLog.id.desc()).limit(1))
    return (detail or {}).get("auto") is not False


def set_approval_mode(db: Session, client_id, user_id, auto: bool) -> None:
    """Кто согласует планы месяца. Уже согласованный план режим не меняет."""
    _lock(db, _site_required(db, client_id))
    if auto_approves(db, client_id) is not auto:
        db.add(AuditLog(client_id=client_id, actor_user_id=user_id, actor_role="client", action=APPROVAL_MODE,
                        detail={"auto": auto}))
        db.flush()


def approve(db: Session, client_id, user_id, version, plan_sha, *, system: bool = False) -> Strategy:
    """Согласовать план месяца последней версии. Только если версия последняя, не устарела и клиент видел тот же план.
    `system`: согласует сервер (звать через `strategy_next.approve_ready`), режим проверяется под блокировкой."""
    site = _site_required(db, client_id)
    _lock(db, site)
    _rows_first(db, client_id, user_id)  # журнал сошлется на человека, а проверка оплаты держит клиента
    if system and not auto_approves(db, client_id):
        raise StrategyError("client_approves")
    row = latest(db, client_id, site)
    if not work_access.allows(db, client_id, "approve"):
        raise StrategyError("work_unavailable")
    if row is None or not isinstance(version, int) or row.version != version or plan_sha != row.plan_sha:
        raise StrategyError("stale")
    if row.approved_sha is not None:
        raise StrategyError("already_approved")
    if _stale(db, row, site, topic_set_of(db, client_id, site), _vetoes(db, client_id, site)):
        raise StrategyError("stale")
    if (row.result.get("month_plan") or {}).get("status") != "ok":
        raise StrategyError("empty_plan")
    row.approved_at, row.approved_by, row.approved_sha = datetime.now(UTC), user_id, row.plan_sha
    db.add(AuditLog(client_id=client_id, actor_user_id=user_id, actor_role="system" if system else "client",
                    action=APPROVED_BY_SYSTEM if system else "strategy.approve", object_id=str(row.id),
                    detail={"version": row.version} | ({"plan_sha": row.plan_sha} if system else {})))
    db.flush()
    return row


def awaits_approval(db: Session, client_id) -> bool:
    """План месяца собран, и согласовать его может только клиент: он согласует планы сам, условия те же, что у
    `approve`."""
    if auto_approves(db, client_id):
        return False
    site = site_of(db, client_id)
    row = latest(db, client_id, site) if site is not None else None
    return (row is not None and row.approved_sha is None
            and (row.result.get("month_plan") or {}).get("status") == "ok"
            and not _stale(db, row, site, topic_set_of(db, client_id, site), _vetoes(db, client_id, site))
            and work_access.allows(db, client_id, "approve"))


def system_plan(db: Session, client_id, since: datetime, until: datetime) -> int:
    """Сколько тем для новых статей в действующем плане, если его согласовала система в промежутке (since, until].
    Иначе 0: согласовал клиент, план прежний, в нем одни обновления страниц, обслуживание остановлено, нет допуска к
    работам, или план уже не действует (сменились сайт, бриф, все темы отклонены)."""
    row_id = db.scalar(select(AuditLog.object_id).where(
        AuditLog.client_id == client_id, AuditLog.action == APPROVED_BY_SYSTEM, AuditLog.created_at > since,
        AuditLog.created_at <= until).order_by(AuditLog.id.desc()).limit(1))
    if (row_id is None or service_hold.service_hold(db, client_id) is not None
            or not work_access.allows(db, client_id, "approve")):
        return 0
    plan = approved_plan(db, client_id)
    row = db.get(Strategy, uuid.UUID(row_id))
    if plan["status"] != "ok" or row is None or row.version != plan["version"]:
        return 0
    return sum(t["decision"] == "new" for t in plan["topics"])


def approved_plan(db: Session, client_id) -> dict:
    """Вход для боевой генерации (#320): план месяца последней согласованной версии сайта (docs/STRATEGY.md, раздел 6а).
    Не отдается (status no_data с причиной), если сменился адрес сайта или облачный бриф после согласования; тема,
    отклоненная клиентом после согласования, из плана исключается (согласование остальных тем остается). Новый набор
    тем, новый план оптимизации и новые версии без согласования действующий план не меняют."""
    site = site_of(db, client_id)
    if site is None:
        return {"status": "no_data", "reason": "no_site", "topics": []}
    row = db.scalar(select(Strategy).where(Strategy.client_id == client_id, Strategy.site_id == site.id,
                                           Strategy.approved_sha.is_not(None))
                    .order_by(Strategy.version.desc()).limit(1))
    if row is None or row.approved_sha != row.plan_sha:
        return {"status": "no_data", "reason": "not_approved", "topics": []}
    if row.site_url != site.url:
        return {"status": "no_data", "reason": "site_changed", "version": row.version, "topics": []}
    if row.result.get("brief_sha") != cloud_brief_sha(db, client_id):
        return {"status": "no_data", "reason": "brief_changed", "version": row.version, "topics": []}
    vetoes = _vetoes(db, client_id, site)
    reviews = _reviews(db, client_id, site)
    result = _current(row.result)
    by_key = st.cards_by_key(result["topics"])
    plan = result.get("month_plan") or {}
    keys = [k for k in plan.get("topics") or [] if k in by_key]

    # При замене отказ мог записаться на последний дубль, а место в плане ведет к первому.
    # После разделения ключей решение любой карточки относится ко всему старому месту.
    blocked = {
        old["key"] for old, card in zip(row.result.get("topics") or [], result["topics"], strict=True)
        if card["key"] in vetoes or reviews.get(card["key"], {}).get("decision") == "refuse"
    }

    def dropped(old_key, k):
        """Тема выходит из согласованного плана: клиент отклонил, Echo AI отказал или снял свое «новая», на котором
        держалось решение темы (правило отвечало «нужна проверка»), Issue #624."""
        r = reviews.get(k) or {}
        return (old_key in blocked
                or (by_key[k].get("rule_decision") == "check" and r.get("decision") != "new"))

    original = (row.result.get("month_plan") or {}).get("topics") or []
    excluded = [k for old_key, k in zip(original, plan.get("topics") or [], strict=True)
                if k in by_key and dropped(old_key, k)]
    named = ymyl_of(db, client_id, site)

    def with_ymyl(card):
        """Сохраненная категория действует и после смены брифа. Значение по умолчанию не записывается как решение."""
        value, _ = named.get(card["key"], (card.get("ymyl"), None))
        return {**card, "ymyl": value or "нет", "ymyl_source": "explicit" if value else "default"}

    return {"status": "ok", "version": row.version, "approved_at": _iso(row.approved_at), "plan_sha": row.plan_sha,
            "brief_sha": row.result.get("brief_sha"), "month_articles": plan.get("month_articles"), "excluded": excluded,
            "topics": [with_ymyl(by_key[k]) for k in keys if k not in excluded]}


MAX_OVERRIDE_REASON = 500


def set_month(db: Session, client_id, value, reason=None, admin=None) -> None:
    """Исключение из тарифа: потолок статей в месяц, отличный от тарифа (PR #825, З3; решения 134, 827). Число 1-60 и
    причина обязательны вместе (без причины reason_required); value None снимает исключение и причину, потолок снова
    берется из тарифа. Прежнее поле `strategy_month_articles` только зеркалит значение для отката релиза, код его не читает (миграция 0077)."""
    if value is not None and (isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 60):
        raise StrategyError("bad_value", 422)
    client = db.get(Client, client_id, with_for_update=True)
    if client is None:
        raise StrategyError("not_found", 404)
    if value is None:
        client.strategy_month_override = client.strategy_month_override_reason = None
        client.strategy_month_override_at = client.strategy_month_override_by = None
        client.strategy_month_override_legacy = False
        client.strategy_month_articles = None  # зеркало для отката релиза: снятое не воскресает (Н2 PR 827)
        db.flush()
        return
    text = st._CONTROL.sub("", reason).strip() if isinstance(reason, str) else ""
    if not text:
        raise StrategyError("reason_required", 422)
    if len(text) > MAX_OVERRIDE_REASON:
        raise StrategyError("reason_too_long", 422)
    client.strategy_month_override = value
    client.strategy_month_override_reason = text
    client.strategy_month_override_at = now()
    client.strategy_month_override_by = admin.id if admin is not None else None
    client.strategy_month_override_legacy = False  # заданное админом сейчас сильнее тарифа
    client.strategy_month_articles = value  # зеркало для отката релиза (код его не читает)
    db.flush()
