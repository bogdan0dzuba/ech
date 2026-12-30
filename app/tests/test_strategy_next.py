"""Планы статей без кнопок (strategy_next): следующий план, согласование системой, условия, изоляция, гонки, сводка."""
import json
import os
import uuid
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest
from notify_support import make_article, make_published
from sqlalchemy import create_engine, delete, select, text
from sqlalchemy.exc import OperationalError
from test_delivery_draft import builds, prepare, versions
from test_publisher import make_client
from test_strategy_api import H

from echo_api import (
    client_progress,
    content_input,
    numbers_summary,
    service_package,
    strategy_next,
    strategy_steps,
)
from echo_api import strategy_service as svc
from echo_api.database import session_factory
from echo_api.models import (
    Article,
    AuditLog,
    Brief,
    Client,
    Membership,
    ServicePackage,
    SiteIndex,
    SiteIndexPage,
    SitePlan,
    Strategy,
    StrategyTopicPin,
    StrategyTopicReview,
    StrategyTopicSet,
    StrategyTopicVeto,
)
from echo_api.notify import digest
from echo_api.publishing.topic_sets import import_client_topics

QUERIES = ("выбор кухонного уголка", "размеры мебельных фасадов", "уход за деревянной столешницей",
           "расчет вытяжки", "сборка гардеробной своими руками")
PAST = datetime(2026, 12, 1, tzinfo=UTC)


def deliver(db, tmp_path, cid, queries=QUERIES, name="2026-12-17.json"):
    slug = db.get(Client, cid).slug
    directory = tmp_path / "content" / slug / "topics"
    directory.mkdir(parents=True, exist_ok=True)
    body = {"source": "model", "generator": "тред", "brief_sha": svc.cloud_brief_sha(db, cid),
            "topics": [{"cluster": "Мебель", "query": q, "intent": "покупка", "asset": "таблица размеров кухонь",
                        "reason": "помощь в выборе"} for q in queries]}
    (directory / name).write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
    [report] = import_client_topics(session_factory(), slug, directory.parent, merge_sha="c" * 40,
                                    today=date(2026, 12, 17))
    assert report.status == "topics_loaded"


def approve_last(db, cid):
    row = versions(db, cid)[-1]
    svc.approve(db, cid, None, row.version, row.plan_sha)
    db.commit()
    return row


def planned(row):
    by = {t["key"]: t["query"] for t in row.result["topics"]}
    return [by[k] for k in row.result["month_plan"]["topics"]]


def fresh(row):
    """Новые статьи плана: свободные места после них сборка занимает обновлениями уже написанных."""
    month = row.result["month_plan"]["topics"]
    return [t["query"] for t in row.result["topics"] if t["key"] in month and t["decision"] == "new"]


def write(db, cid, queries, *, published=True):
    client = db.get(Client, cid)
    for q in queries:
        slug = strategy_next.gen.translit(q)
        if published:
            make_published(db, client, "Статья " + q, PAST).slug = slug
        else:
            make_article(db, client, title="Статья " + q, slug=slug)
    db.commit()


def tick(db):
    db.expire_all()
    out = content_input.build(db, {})
    db.expire_all()
    return out["counts"].get("next_draft", 0)


@pytest.fixture
def cycle(web, db, gw, monkeypatch, tmp_path):
    """Потолок 3, тем 5: клиент согласует планы сам, первый план из трех тем согласован, статей еще нет."""
    cid = prepare(web, db, gw, monkeypatch, auto=False)
    deliver(db, tmp_path, cid)
    row = approve_last(db, cid)
    assert len(planned(row)) == 3
    return cid, row


def test_next_draft_when_plan_is_written(cycle, db):
    cid, first = cycle
    old, old_sha = planned(first), first.plan_sha
    assert tick(db) == 0  # статьи не написаны
    write(db, cid, old[:2])
    assert tick(db) == 0  # одна тема из трех не написана: это больше недели работы при потолке 3
    write(db, cid, old[2:])
    assert tick(db) == 1
    first, draft = versions(db, cid)
    assert (draft.version, draft.built_by, draft.approved_sha) == (2, None, None)
    assert sorted(fresh(draft)) == sorted(set(QUERIES) - set(old))
    log = builds(db, cid)[-1]
    assert (log.actor_role, log.actor_user_id, log.object_id) == ("system", None, str(draft.id))
    # согласованным остается прежний план, повтор второй черновик не создает
    assert svc.approved_plan(db, cid)["plan_sha"] == old_sha == first.approved_sha
    assert tick(db) == 0 and tick(db) == 0
    assert len(versions(db, cid)) == 2
    # согласованный новый план уходит автору, следующего черновика пока нет
    approve_last(db, cid)
    assert svc.approved_plan(db, cid)["version"] == 2
    assert tick(db) == 0


def test_no_topics_left_in_set_waits_for_a_new_set(web, db, gw, monkeypatch, tmp_path):
    cid = prepare(web, db, gw, monkeypatch, auto=False)
    deliver(db, tmp_path, cid, QUERIES[:2])
    write(db, cid, planned(approve_last(db, cid)))
    assert tick(db) == 0
    deliver(db, tmp_path, cid, QUERIES[2:4], name="2026-12-18.json")  # черновик собирает уже доставка набора
    assert len(versions(db, cid)) == 2
    assert sorted(fresh(versions(db, cid)[-1])) == sorted(QUERIES[2:4])
    assert tick(db) == 0


def test_articles_waiting_for_publication_hold_the_next_plan(cycle, db):
    """План пишется за день: без этого предела следующие планы шли бы один за другим раньше выхода статей."""
    cid, first = cycle
    write(db, cid, planned(first), published=False)
    assert tick(db) == 0
    arts = db.scalars(select(Article).where(Article.client_id == cid)).all()
    arts[0].withdrawn_at = PAST
    db.commit()
    assert tick(db) == 0  # две статьи в запасе при потолке 3 это больше двух недель
    arts[1].status = "rejected"
    db.commit()
    assert tick(db) == 1


def test_rejected_and_refused_topics_do_not_make_a_plan(cycle, db):
    cid, first = cycle
    site = svc.site_of(db, cid)
    write(db, cid, planned(first))
    left = [q for q in QUERIES if q not in planned(first)]
    for q in left:
        db.add(StrategyTopicVeto(client_id=cid, site_id=site.id, topic_key=svc.st.topic_key(q), query=q))
    db.commit()
    assert tick(db) == 0 and not is_due(db, cid)
    db.delete(db.scalar(select(StrategyTopicVeto).where(StrategyTopicVeto.query == left[0])))
    db.commit()
    assert tick(db) == 1
    assert fresh(versions(db, cid)[-1]) == [left[0]]


def test_topics_that_rules_refuse_do_not_make_a_plan(cycle, db):
    """Тема набора свободна, но своя страница под нее уже есть: сборка дает обновление, а не статью."""
    cid, first = cycle
    write(db, cid, planned(first))
    plan = db.get(SitePlan, cid)
    result = json.loads(json.dumps(plan.result))
    for q in QUERIES:
        result["pages"].append({"url": plan.site_url + "/" + strategy_next.gen.translit(q), "title": q, "h1": q})
    plan.result = result
    db.commit()
    assert tick(db) == 0 and len(versions(db, cid)) == 1


def test_changed_brief_needs_a_new_topic_set(cycle, db, tmp_path):
    cid, first = cycle
    write(db, cid, planned(first)[:1])
    brief = db.get(Brief, cid)
    brief.data = {**brief.data, "company": "Мебель Плюс и партнеры"}
    db.commit()
    assert tick(db) == 0  # бриф не одобрен
    brief = db.get(Brief, cid)
    brief.approved_sha, brief.approved_at = svc.cloud_brief_sha(db, cid), PAST
    db.commit()
    assert tick(db) == 0  # набор тем по прежнему брифу
    deliver(db, tmp_path, cid, name="2026-12-18.json")
    draft = versions(db, cid)[-1]
    # недописанный план по старому брифу не мешает: его темы снова в новом
    assert draft.version == 2 and draft.approved_sha is None
    assert draft.result["brief_sha"] == svc.cloud_brief_sha(db, cid)


@pytest.mark.parametrize("stop", ["hold", "no_cap", "rate", "access", "package", "site"])
def test_stops(cycle, db, monkeypatch, stop):
    cid, first = cycle
    write(db, cid, planned(first))
    site = svc.site_of(db, cid)
    if stop == "hold":
        monkeypatch.setattr(strategy_next.service_hold, "service_hold", lambda db, client_id: "paused")
    elif stop == "no_cap":
        svc.set_month(db, cid, None)
    elif stop == "rate":
        monkeypatch.setattr(svc, "BUILDS_PER_DAY", 0)
    elif stop == "access":
        monkeypatch.setattr(svc.work_access, "allows", lambda db, client_id, action, **k: action != "strategy")
    elif stop == "package":
        monkeypatch.setattr(service_package, "open_package", lambda db, client_id: object())
        monkeypatch.setattr(service_package, "month_cap", lambda db, client_id, on=None: (3, "package"))
        monkeypatch.setattr(service_package, "remaining_of", lambda db, pkg, **k: 0)
    else:
        site.url = "https://other-shop.ru"
    db.commit()
    assert strategy_next.run(db, cid) == strategy_next.Step(why="topics" if stop == "site" else "limit")
    db.commit()
    assert len(versions(db, cid)) == 1


def is_due(db, cid):
    db.expire_all()
    site = svc.site_of(db, cid)
    return strategy_next.due(db, cid, site, svc.topic_set_of(db, cid, site))[0] is not None


@pytest.mark.parametrize("stop", ["set_site", "set_brief", "not_approved", "no_data", "deletion", "no_topics"])
def test_conditions_before_the_build(cycle, db, monkeypatch, stop):
    """Условия отвечают сами, до расчета стратегии: иначе каждый проход считал бы ее впустую."""
    cid, first = cycle
    write(db, cid, planned(first))
    assert is_due(db, cid)
    ts, brief = svc.topic_set_of(db, cid, svc.site_of(db, cid)), db.get(Brief, cid)
    if stop == "set_site":
        ts.site_url = "https://other-shop.ru"
    elif stop == "set_brief":
        ts.brief_sha = "0" * 64
    elif stop == "not_approved":
        brief.approved_sha = None
    elif stop == "deletion":
        monkeypatch.setattr(strategy_next.brief_mod, "deletion_pending", lambda db, client_id: True)
    elif stop == "no_data":
        monkeypatch.setattr(strategy_next.brief_mod, "REQUIRED", (*strategy_next.brief_mod.REQUIRED, "нет такого"))
    else:
        ts.topics = [t for t in ts.topics if t["query"] in planned(first)]
    db.commit()
    assert not is_due(db, cid)


def test_failure_does_not_stop_the_channel(cycle, db, monkeypatch, caplog):
    cid, first = cycle
    write(db, cid, planned(first))
    with monkeypatch.context() as patch:
        patch.setattr(svc.st, "build", lambda **k: 1 / 0)
        assert tick(db) == 0
    assert len(versions(db, cid)) == 1
    [record] = [r for r in caplog.records if r.name == "echo_api.content_input"]
    assert record.getMessage() == "следующий план статей не подготовлен (ZeroDivisionError)"
    assert tick(db) == 1


def test_two_clients_are_independent(cycle, db, tmp_path):
    first_id, first = cycle
    brief, plan = db.get(Brief, first_id), db.get(SitePlan, first_id)
    other = make_client(db, slug="second-shop", site=plan.site_url, baseline=False)
    db.add(Brief(client_id=other, data=brief.data, approved_sha=brief.approved_sha, approved_at=brief.approved_at))
    db.add(SitePlan(client_id=other, host=plan.host, site_url=plan.site_url, finished_at=plan.finished_at,
                    result=plan.result))
    svc.set_month(db, other, 3, "по договору")
    svc.set_approval_mode(db, other, None, False)
    db.commit()
    deliver(db, tmp_path, other)
    approve_last(db, other)
    write(db, first_id, planned(first))  # у соседа те же темы, его статей нет
    assert tick(db) == 1
    assert len(versions(db, first_id)) == 2 and len(versions(db, other)) == 1
    write(db, other, planned(versions(db, other)[0]))
    assert tick(db) == 1
    assert len(versions(db, first_id)) == 2 and len(versions(db, other)) == 2


def test_client_button_and_system_pass_race(cycle, db, monkeypatch):
    """Клиент нажал кнопку между проверкой условий и блокировкой: системная сборка видит его черновик и отступает."""
    cid, first = cycle
    write(db, cid, planned(first))
    lock, pressed = svc._lock, []

    def late(session, site):
        if not pressed:
            pressed.append(1)
            with session_factory()() as own:
                svc.build(own, cid, None)
                own.commit()
        lock(session, site)

    monkeypatch.setattr(svc, "_lock", late)
    assert tick(db) == 0
    assert pressed and [v.version for v in versions(db, cid)] == [1, 2]
    assert [b.actor_role for b in builds(db, cid)] == ["system", "client"]


def test_digest_tells_about_plan_waiting_for_approval(cycle, db, monkeypatch):
    cid, first = cycle
    window = (datetime.now(UTC) - timedelta(days=1), datetime.now(UTC))
    line = "Ждет согласования план статей на месяц: кабинет Echo AI, «Статьи», «План месяца»"
    assert line not in digest.collect(db, cid, ["awaiting"], *window)  # согласован
    write(db, cid, planned(first))
    assert tick(db) == 1
    assert digest.collect(db, cid, ["awaiting"], *window) == [line]
    assert digest.collect(db, cid, ["published", "connections"], *window) == []
    with monkeypatch.context() as patch:  # обслуживание остановлено: согласовать план нельзя, звать некуда
        patch.setattr(svc.work_access, "allows", lambda db, client_id, action, **k: action != "approve")
        assert digest.collect(db, cid, ["awaiting"], *window) == []
    svc.set_month(db, cid, 4, "по договору")  # версия устарела: согласовать ее нельзя, звать некуда
    db.commit()
    assert digest.collect(db, cid, ["awaiting"], *window) == []
    svc.set_month(db, cid, 3, "по договору")
    db.commit()
    approve_last(db, cid)
    assert digest.collect(db, cid, ["awaiting"], *window) == []
    assert db.scalar(select(Strategy.version).where(Strategy.client_id == cid).order_by(Strategy.version.desc())) == 2


# ---------------------------------------------------------------- план согласует система (режим по умолчанию)

@pytest.fixture
def auto(web, db, gw, monkeypatch, tmp_path):
    """Потолок 3, тем 5: план собран и согласован системой при доставке набора."""
    cid = prepare(web, db, gw, monkeypatch)
    deliver(db, tmp_path, cid)
    [row] = versions(db, cid)
    return cid, row


def approvals(db, cid):
    return db.scalars(select(AuditLog).where(AuditLog.client_id == cid, AuditLog.action == svc.APPROVED_BY_SYSTEM)
                      .order_by(AuditLog.id).execution_options(populate_existing=True)).all()


def current(db, cid):
    db.expire_all()
    plan = svc.approved_plan(db, cid)
    return plan["status"], plan.get("version")


def counts(db, manifest=None):
    db.expire_all()
    out = content_input.build(db, manifest or {})
    db.expire_all()
    return out


def test_system_approves_first_and_next_plan(auto, db, web):
    cid, row = auto
    assert (row.approved_sha, row.approved_by) == (row.plan_sha, None)
    [log] = approvals(db, cid)
    assert (log.actor_role, log.actor_user_id, log.object_id) == ("system", None, str(row.id))
    assert log.detail == {"version": 1, "plan_sha": row.plan_sha}
    view = web.get("/api/strategy").json()
    assert view["auto_approve"] is True and view["strategy"]["approved_by_system"] is True
    assert tick(db) == 0
    write(db, cid, planned(row))
    out = counts(db)
    assert (out["counts"]["next_draft"], out["counts"]["plan_approved"]) == (1, 1)
    assert current(db, cid) == ("ok", 2) and len(approvals(db, cid)) == 2
    [item] = out["items"]  # новый план уходит авторам этим же проходом
    assert "# plan_sha=" + versions(db, cid)[-1].plan_sha in item["files"]["plan.tsv"]
    again = counts(db)["counts"]
    assert "next_draft" not in again and "plan_approved" not in again and len(versions(db, cid)) == 2


def test_changed_brief_and_new_set_need_no_buttons(auto, db, tmp_path):
    """Echo AI 21.12: анкету дополнили, прежний план в состоянии brief_changed, набор новый, согласованных тем нет."""
    cid, row = auto
    brief = db.get(Brief, cid)
    brief.data = {**brief.data, "company": "Мебель Плюс и партнеры"}
    db.commit()
    db.expire_all()
    brief = db.get(Brief, cid)
    brief.approved_sha, brief.approved_at = svc.cloud_brief_sha(db, cid), PAST
    ts = svc.topic_set_of(db, cid, svc.site_of(db, cid))
    ts.brief_sha, ts.id = svc.cloud_brief_sha(db, cid), ts.id  # набор загружен вручную, доставка его не увидит
    db.commit()
    assert svc.approved_plan(db, cid)["reason"] == "brief_changed"
    out = counts(db)
    assert (out["counts"]["next_draft"], out["counts"]["plan_approved"]) == (1, 1)
    assert current(db, cid) == ("ok", 2)
    [item] = out["items"]
    assert "# plan_sha=" + versions(db, cid)[-1].plan_sha in item["files"]["plan.tsv"]


def test_changed_brief_with_articles_in_stock_is_not_a_stop(auto, db):
    """Echo AI 28.12: бриф сменили, набор по нему загружен, но написанных статей хватает. План соберется сам, когда запас
    сократится, а до этого система не говорит, что работа стоит (иначе через сутки команде уходит ложная тревога)."""
    cid, row = auto
    write(db, cid, planned(row), published=False)
    brief = db.get(Brief, cid)
    brief.data = {**brief.data, "company": "Мебель Плюс и партнеры"}
    db.commit()
    db.expire_all()
    brief = db.get(Brief, cid)
    brief.approved_sha, brief.approved_at = svc.cloud_brief_sha(db, cid), PAST
    ts = svc.topic_set_of(db, cid, svc.site_of(db, cid))
    old_sha, ts.brief_sha = ts.brief_sha, svc.cloud_brief_sha(db, cid)
    db.commit()
    assert svc.approved_plan(db, cid)["reason"] == "brief_changed"

    def work():
        db.expire_all()
        return client_progress.build(db, db.get(Client, cid))

    assert tick(db) == 0
    assert {step(db, cid, k)["done"] for k in ("review", "plan", "ymyl")} == {True}
    assert step(db, cid, "plan")["code"] == "postponed" and "сократится" in step(db, cid, "plan")["text"]
    out = work()
    assert not {"strategy", "plan", "handoff"} & set(out["blockers"]) and out["codes"]["plan"] == "postponed"
    # планы согласует клиент, решает команда или готовая версия ждет ближайшего прохода: это не ожидание запаса
    svc.set_approval_mode(db, cid, None, False)
    db.commit()
    assert (step(db, cid, "plan")["code"], step(db, cid, "plan")["who"]) == ("brief_changed", "client")
    svc.set_approval_mode(db, cid, None, True)
    db.commit()
    with pytest.MonkeyPatch.context() as m:
        view = svc.review_view
        m.setattr(svc, "review_view", lambda *a: {**view(*a), "topics": [{"rule_decision": "check", "review": None}]})
        assert step(db, cid)["code"] == "review_left" and not step(db, cid, "plan")["done"]
    draft = svc.build(db, cid, None)
    assert strategy_next.postponed(db, cid) is False
    db.delete(draft)
    db.commit()
    # набора по новому брифу нет: это настоящая остановка
    ts = svc.topic_set_of(db, cid, svc.site_of(db, cid))
    new_sha, ts.brief_sha = ts.brief_sha, old_sha
    db.commit()
    assert "strategy" in work()["blockers"] and step(db, cid, "plan")["code"] == "brief_changed"
    svc.topic_set_of(db, cid, svc.site_of(db, cid)).brief_sha = new_sha
    db.commit()
    # без потолка план не соберется и после выхода статей: обещать его нельзя
    with pytest.MonkeyPatch.context() as m:
        m.setattr(service_package, "month_cap", lambda *a: (None, None))
        assert strategy_next.postponed(db, cid) is False
    # запас сократился: план собирается и согласуется без человека
    for art in db.scalars(select(Article).where(Article.client_id == cid)).all()[1:]:
        art.withdrawn_at = PAST
    db.commit()
    assert tick(db) == 1 and current(db, cid) == ("ok", 2)
    assert step(db, cid, "plan")["code"] == "ok"


def test_topic_nobody_writes_does_not_hold_the_next_plan(auto, db, monkeypatch):
    """При потолке 3 одна ненаписанная тема это 10 дней работы. Тему, которая не вышла за две недели (три отказа автору,
    нет специалиста), новый план больше не ждет."""
    cid, row = auto
    old = planned(row)

    def age(plan, article):
        at = datetime.now(UTC)
        versions(db, cid)[0].approved_at = at - timedelta(days=plan)
        for art in db.scalars(select(Article).where(Article.client_id == cid)):
            art.created_at = at - timedelta(days=article)
        db.commit()
        db.expire_all()

    age(15, 0)
    assert tick(db) == 0  # ни одной статьи: план не пишут целиком, дело не в теме
    write(db, cid, old[:2])
    age(15, 15)
    with monkeypatch.context() as m:
        m.setattr(strategy_next.page_watch_gate, "blocked", lambda *a: True)
        assert strategy_next.stock(db, cid).unwritten == 1  # новые статьи стоят по индексу
    for fresh_plan_or_article in ((13, 15), (15, 13)):  # план новый или его еще пишут
        age(*fresh_plan_or_article)
        assert tick(db) == 0
    age(15, 15)
    assert tick(db) == 1 and current(db, cid) == ("ok", 2)
    assert set(QUERIES) - set(old) <= set(planned(versions(db, cid)[-1]))


DEMAND = {"count": 90, "month": "2026-12", "region": "Россия", "checked_at": "2026-12-10", "source": "wordstat"}


def new_set(db, cid, queries, demand=DEMAND, **over):
    """Набор тем позже действующего, как его кладет доставка: числа спроса уже в карточках."""
    old = svc.topic_set_of(db, cid, svc.site_of(db, cid))
    fields = {"brief_sha": old.brief_sha, "site_url": old.site_url, **over}
    db.add(StrategyTopicSet(id=uuid.uuid4(), client_id=cid, site_id=old.site_id, source="model", generator="тред",
                            sha256="f" * 64, imported_at=datetime.now(UTC), **fields,
                            topics=[{**old.topics[0], "query": q, "demand": demand} for q in queries]))
    db.commit()


def test_plan_made_before_demand_was_measured_is_replaced_once(auto, db):
    """Лида 29.12 (#1879): 26 тем плана без спроса ждали автора, хотя набор с числами давно загружен."""
    cid, row = auto
    write(db, cid, planned(row)[:1], published=False)
    new_set(db, cid, ("ремонт кухонной мойки", "замена дверных петель"))
    assert strategy_next.writing(db, cid)  # до замены по плану пишут
    assert tick(db) == 1 and current(db, cid) == ("ok", 2)
    assert set(planned(versions(db, cid)[-1])) == {"ремонт кухонной мойки", "замена дверных петель"}
    new_set(db, cid, ("побелка потолка в кухне",))
    assert tick(db) == 0 and len(versions(db, cid)) == 2  # у тем нового плана числа есть: ждет, пока его напишут


@pytest.mark.parametrize("case", ("no_numbers", "same_topics", "old_brief", "old_site", "client_approves", "rejected", "stock"))
def test_plan_without_demand_stays(auto, db, case):
    cid, row = auto
    query, more = "ремонт кухонной мойки", "замена дверных петель"
    over = {"old_brief": {"brief_sha": "0" * 64}, "old_site": {"site_url": "https://old.example"}}.get(case, {})
    new_set(db, cid, planned(row) if case == "same_topics" else (query, more), None if case == "no_numbers" else DEMAND, **over)
    if case == "client_approves":
        svc.set_approval_mode(db, cid, None, False)
    if case == "rejected":
        site = svc.site_of(db, cid)
        db.add(StrategyTopicVeto(client_id=cid, site_id=site.id, topic_key=strategy_next.st.topic_key(query), query=query,
                                 rejected_at=PAST))
    if case == "stock":  # готовых статей и так хватает
        write(db, cid, planned(row)[:2], published=False)
    db.commit()
    assert strategy_next.stock(db, cid).outdated is (case == "stock")
    assert tick(db) == 0 and len(versions(db, cid)) == 1


def test_plan_from_the_current_set_is_not_rebuilt(auto, db):
    """Число есть у темы резерва, а в план она не попала: этот же набор дал бы тот же план, и сборка шла бы каждый час."""
    cid, row = auto
    ts = svc.topic_set_of(db, cid, svc.site_of(db, cid))
    ts.topics = [t if t["query"] in planned(row) else {**t, "demand": DEMAND} for t in ts.topics]
    db.commit()
    assert strategy_next.stock(db, cid).outdated is False and tick(db) == 0


def test_replaced_topics_do_not_take_the_paid_volume(auto, db, monkeypatch):
    cid, row = auto
    seen = []
    monkeypatch.setattr(service_package, "open_package", lambda *a: SimpleNamespace(started_on=date(2099, 1, 1)))
    monkeypatch.setattr(service_package, "remaining_of", lambda *a, extra_queued, **k: seen.append(extra_queued) or 1)
    new_set(db, cid, ("ремонт кухонной мойки", "замена дверных петель"))
    assert is_due(db, cid) and seen == [0]


def test_replacement_waits_for_the_topic_client_picked(auto, db, web):
    """Клиент сам поставил тему в план: до ее статьи план без спроса не заменяется, после нее заменяется."""
    cid, row = auto
    spare = web.get("/api/strategy").json()["strategy"]["plan"]["reserve"][0]
    swap = {"key": row.result["month_plan"]["topics"][1], "with_key": spare}
    assert web.post("/api/strategy/topics/swap", json=swap, headers=H).status_code == 200
    assert web.post("/api/strategy", headers=H).status_code == 201
    assert counts(db)["counts"]["plan_approved"] == 1
    picked = next(t["query"] for t in versions(db, cid)[-1].result["topics"] if t["key"] == spare)
    new_set(db, cid, ("ремонт кухонной мойки", "замена дверных петель", "побелка потолка в кухне"))
    assert not strategy_next.stock(db, cid).outdated
    assert tick(db) == 0
    assert picked in [t["query"] for t in svc.approved_plan(db, cid)["topics"]]
    write(db, cid, [picked])
    assert strategy_next.stock(db, cid).outdated


def test_replacement_needs_enough_topics_with_demand(auto, db):
    """Ненаписанных тем три: одна тема с числом план не заменит, две заменят. Отказ Echo AI из счета уходит."""
    cid, row = auto
    names = ("ремонт кухонной мойки", "замена дверных петель")
    new_set(db, cid, names[:1])
    assert strategy_next.stock(db, cid).outdated is False
    new_set(db, cid, names)
    assert strategy_next.stock(db, cid).outdated is True
    site = svc.site_of(db, cid)
    db.add(StrategyTopicReview(client_id=cid, site_id=site.id, topic_key=strategy_next.st.topic_key(names[0]), query=names[0],
                               decision="refuse", reason="не наша услуга", decided_at=PAST))
    db.commit()
    assert strategy_next.stock(db, cid).outdated is False and tick(db) == 0


@pytest.mark.parametrize("case", ("pages", "rules"))
def test_failed_replacement_keeps_the_plan_and_is_not_an_alarm(auto, db, monkeypatch, case):
    cid, row = auto
    new_set(db, cid, ("ремонт кухонной мойки", "замена дверных петель"))
    if case == "pages":
        set_index(db, cid, unread=5)
    else:  # правила допустили тему без числа, а темы с числом нет
        real = strategy_next.accept

        def accept(db, client_id, result, known):
            real(db, client_id, {**result, "topics": [{**t, "demand": None} for t in result["topics"]]}, known)
        monkeypatch.setattr(strategy_next, "accept", accept)
    out = counts(db)["counts"]
    assert "next_draft" not in out and not [k for k in out if k.startswith("no_draft")]
    assert current(db, cid) == ("ok", 1) and step(db, cid)["done"]


def test_update_of_an_old_article_does_not_make_the_plan_a_leftover(auto, db):
    """Во втором плане есть обновление прежней статьи, а новых статей ни одной: это не остаток плана."""
    cid, row = auto
    write(db, cid, planned(row))
    assert tick(db) == 1
    second, at = versions(db, cid)[-1], datetime.now(UTC) - timedelta(days=20)
    assert len(planned(second)) > len(fresh(second)) == 2
    second.approved_at = at
    for art in db.scalars(select(Article).where(Article.client_id == cid)):
        art.created_at = at
    db.commit()
    assert strategy_next.stock(db, cid).unwritten == 2


def test_first_plan_from_manual_set_needs_no_button(auto, db):
    """Набор есть, а версии нет (набор вставил админ или при доставке не было списка страниц)."""
    cid, row = auto
    db.delete(row)
    db.commit()
    assert tick(db) == 1 and current(db, cid) == ("ok", 1)


def test_draft_built_by_client_is_approved_on_the_next_pass(cycle, db):
    cid, first = cycle
    write(db, cid, planned(first))
    assert tick(db) == 1  # клиент согласует сам: ждет
    draft = versions(db, cid)[-1]
    assert draft.approved_sha is None
    draft.built_by = db.scalar(select(Membership.user_id).where(Membership.client_id == cid))
    svc.set_approval_mode(db, cid, None, True)
    db.commit()
    out = counts(db)["counts"]
    assert out["plan_approved"] == 1 and "next_draft" not in out
    assert current(db, cid) == ("ok", 2)


@pytest.mark.parametrize("stop", ["mode", "hold", "no_cap", "access", "brief", "no_data", "deletion", "stale"])
def test_system_does_not_approve(cycle, db, monkeypatch, stop):
    cid, first = cycle
    write(db, cid, planned(first))
    assert tick(db) == 1
    if stop != "mode":
        svc.set_approval_mode(db, cid, None, True)
    if stop == "hold":
        monkeypatch.setattr(strategy_next.service_hold, "service_hold", lambda db, client_id: "paused")
    elif stop == "no_cap":
        monkeypatch.setattr(strategy_next.service_package, "month_cap", lambda db, client_id, on=None: (None, None))
    elif stop == "access":
        monkeypatch.setattr(svc.work_access, "allows", lambda db, client_id, action, **k: action != "approve")
    elif stop == "brief":
        db.get(Brief, cid).approved_sha = None
    elif stop == "no_data":
        monkeypatch.setattr(strategy_next.brief_mod, "REQUIRED", (*strategy_next.brief_mod.REQUIRED, "нет такого"))
    elif stop == "deletion":
        monkeypatch.setattr(strategy_next.brief_mod, "deletion_pending", lambda db, client_id: True)
    elif stop == "stale":
        svc.set_month(db, cid, 4, "по договору")
    db.commit()
    db.expire_all()
    assert strategy_next.approve_ready(db, cid) is False
    db.commit()
    assert versions(db, cid)[-1].approved_sha is None and approvals(db, cid) == []


def test_client_takes_approval_back_during_the_pass(cycle, db, monkeypatch):
    """Клиент выключил режим между проверкой и блокировкой: план остается ждать его."""
    cid, first = cycle
    write(db, cid, planned(first))
    assert tick(db) == 1
    svc.set_approval_mode(db, cid, None, True)
    db.commit()
    lock, pressed = svc._lock, []

    def late(session, site):
        if not pressed:
            pressed.append(1)
            with session_factory()() as own:
                svc.set_approval_mode(own, cid, None, False)
                own.commit()
        lock(session, site)

    monkeypatch.setattr(svc, "_lock", late)
    assert strategy_next.approve_ready(db, cid) is False
    assert pressed and versions(db, cid)[-1].approved_sha is None


@pytest.mark.parametrize("who", ["client", "system"])
def test_system_does_not_overwrite_an_approval_made_meanwhile(cycle, db, monkeypatch, who):
    """Приемка 1267, С1: план согласовали, пока проход ждал блокировку. Остается первое согласование."""
    cid, first = cycle
    write(db, cid, planned(first))
    assert tick(db) == 1
    svc.set_approval_mode(db, cid, None, True)
    db.commit()
    owner = db.scalar(select(Membership.user_id).where(Membership.client_id == cid)) if who == "client" else None
    lock, pressed = svc._lock, []

    def late(session, site):
        if not pressed:
            pressed.append(1)
            with session_factory()() as own:
                row = svc.latest(own, cid, svc.site_of(own, cid))
                svc.approve(own, cid, owner, row.version, row.plan_sha, system=owner is None)
                own.commit()
        lock(session, site)

    monkeypatch.setattr(svc, "_lock", late)
    assert "plan_approved" not in counts(db)["counts"] and pressed
    draft = versions(db, cid)[-1]
    assert draft.approved_sha == draft.plan_sha and draft.approved_by == owner
    logs = db.scalars(select(AuditLog.action).where(AuditLog.client_id == cid, AuditLog.object_id == str(draft.id),
                                                    AuditLog.action.like("strategy.approve%"))).all()
    assert logs == ["strategy.approve" if owner else svc.APPROVED_BY_SYSTEM]


def test_only_owner_changes_the_mode(auto, db, web):
    cid, _ = auto
    db.scalar(select(Membership).where(Membership.client_id == cid)).role = "member"
    db.commit()
    assert web.put("/api/strategy/approval-mode", json={"auto": False}, headers=H).status_code == 403
    web.cookies.clear()
    assert web.put("/api/strategy/approval-mode", json={"auto": False}, headers=H).status_code == 401
    db.expire_all()
    assert svc.auto_approves(db, cid)


def test_mode_change_waits_for_the_site_lock(auto, db):
    """Режим читают под блокировкой сайта, поэтому и меняют под ней."""
    cid, _ = auto
    svc._lock(db, svc.site_of(db, cid))
    with session_factory()() as own:
        own.execute(text("SET LOCAL lock_timeout = '200ms'"))
        with pytest.raises(OperationalError):
            svc.set_approval_mode(own, cid, None, False)
    db.rollback()


def test_broken_transaction_does_not_stop_the_channel(auto, db, monkeypatch):
    monkeypatch.setattr(strategy_next, "run", lambda session, client_id: session.execute(text("SELECT 1/0")))
    out = counts(db)
    assert out["counts"]["items"] == 1 and "plan.tsv" in out["items"][0]["files"]


def test_mode_belongs_to_one_client_and_keeps_current_plan(auto, db, web, tmp_path):
    cid, row = auto
    other = make_client(db, slug="second-shop", site="https://second-shop.ru", baseline=False)
    r = web.put("/api/strategy/approval-mode", json={"auto": False}, headers=H)
    assert r.status_code == 200 and r.json()["auto_approve"] is False
    assert r.json()["strategy"]["approved"] is True  # согласованный план действует
    db.expire_all()
    assert svc.auto_approves(db, other) and not svc.auto_approves(db, cid)
    assert web.put("/api/strategy/approval-mode", json={"auto": False}, headers=H).status_code == 200
    logs = db.scalars(select(AuditLog).where(AuditLog.action == svc.APPROVAL_MODE)).all()
    assert [(x.client_id, x.actor_role, x.detail) for x in logs] == [(cid, "client", {"auto": False})]
    assert logs[0].actor_user_id is not None
    write(db, cid, planned(row))
    assert tick(db) == 1 and current(db, cid) == ("ok", 1)  # следующий план ждет клиента
    assert web.put("/api/strategy/approval-mode", json={"auto": "нет"}, headers=H).status_code == 422


def test_client_edits_plan_approved_by_the_system(auto, db, web):
    """Отклонение действует сразу, замена входит в следующую версию, система ее согласует."""
    cid, row = auto
    keys = row.result["month_plan"]["topics"]
    spare = web.get("/api/strategy").json()["strategy"]["plan"]["reserve"]
    web.post("/api/strategy/topics/reject", json={"key": keys[0], "reason": "не наше"}, headers=H)
    db.expire_all()
    assert [t["key"] for t in svc.approved_plan(db, cid)["topics"]] == keys[1:]
    assert web.post("/api/strategy", headers=H).status_code == 201
    assert web.post("/api/strategy/topics/swap", json={"key": keys[1], "with_key": spare[1]}, headers=H).status_code == 200
    assert web.post("/api/strategy", headers=H).status_code == 201
    assert counts(db)["counts"]["plan_approved"] == 1
    now = [t["key"] for t in svc.approved_plan(db, cid)["topics"]]
    assert set(now) == {spare[0], spare[1], keys[2]}


def test_topic_with_an_article_is_not_swapped_after_the_system(auto, db, web):
    """Приемка 1267, Н2: замена написанной темы дала бы новую статью сверх прежней."""
    cid, row = auto
    keys = row.result["month_plan"]["topics"]
    write(db, cid, planned(row)[:1], published=False)
    done = svc.st.topic_key(planned(row)[0])
    spare = web.get("/api/strategy").json()["strategy"]["plan"]["reserve"][0]
    r = web.post("/api/strategy/topics/swap", json={"key": done, "with_key": spare}, headers=H)
    assert (r.status_code, r.json()["error"]) == (409, "already_written")
    free = next(k for k in keys if k != done)
    assert web.post("/api/strategy/topics/swap", json={"key": free, "with_key": spare}, headers=H).status_code == 200


def test_outdated_system_draft_is_rebuilt(cycle, db):
    """Потолок сменился, пока черновик ждал клиента: согласовать его нельзя, система собирает новый."""
    cid, first = cycle
    write(db, cid, planned(first))
    assert tick(db) == 1
    svc.set_month(db, cid, 4, "по договору")
    db.commit()
    assert tick(db) == 1 and [v.version for v in versions(db, cid)] == [1, 2, 3]
    assert tick(db) == 0
    # клиент начал менять темы: его экран не трогаем
    draft = versions(db, cid)[-1]
    svc.reject(db, cid, None, draft.result["month_plan"]["topics"][0], "")
    db.commit()
    assert tick(db) == 0
    svc.set_approval_mode(db, cid, None, True)  # согласует система: собирает и согласует сама
    db.commit()
    assert tick(db) == 1 and current(db, cid) == ("ok", 4)


def test_outdated_version_built_by_the_client_stays(cycle, db):
    """Клиент согласует планы сам и сам собрал версию: устаревшую пересобирает он, а не сервер у него за спиной."""
    cid, first = cycle
    write(db, cid, planned(first))
    owner = db.scalar(select(Membership.user_id).where(Membership.client_id == cid))
    svc.build(db, cid, owner)
    svc.set_month(db, cid, 4, "по договору")
    db.commit()
    assert tick(db) == 0 and [v.version for v in versions(db, cid)] == [1, 2]
    svc.set_approval_mode(db, cid, None, True)
    db.commit()
    assert tick(db) == 1 and current(db, cid) == ("ok", 3)


def test_topics_refused_by_echo_ai_are_not_a_reason_to_build(auto, db):
    cid, row = auto
    write(db, cid, planned(row))
    site = svc.site_of(db, cid)
    for q in set(QUERIES) - set(planned(row)):
        db.add(StrategyTopicReview(client_id=cid, site_id=site.id, topic_key=svc.st.topic_key(q), query=q,
                                   decision="refuse", reason="не подходит", decided_at=PAST))
    db.commit()
    assert not is_due(db, cid)


@pytest.mark.parametrize("case", ["rejected", "pinned", "bad_topics"])
def test_topics_without_an_article_do_not_take_places(web, db, gw, monkeypatch, tmp_path, case):
    """Самопроверка PR 1267: такие темы занимали весь план, и следующий не собирался никогда."""
    cid = prepare(web, db, gw, monkeypatch)
    deliver(db, tmp_path, cid)
    [row] = versions(db, cid)
    old = planned(row)
    left = sorted(set(QUERIES) - set(old))
    if case == "rejected":
        write(db, cid, old, published=False)
        for a in db.scalars(select(Article).where(Article.client_id == cid)):
            a.status = "rejected"
    elif case == "pinned":  # клиент заменил все три темы, статьи по выбранным написаны
        site = svc.site_of(db, cid)
        for i, q in enumerate(old):
            db.add(StrategyTopicPin(client_id=cid, site_id=site.id, topic_key=svc.st.topic_key(q), query=q,
                                    replaces_key="было%d" % i, replaces_query="было%d" % i, slot=i, pinned_at=PAST))
        write(db, cid, old)
    else:  # статьи нет, а описание актива у тем плана слишком короткое: автору они не уйдут
        ts = svc.topic_set_of(db, cid, svc.site_of(db, cid))
        ts.topics = [{**t, "asset": "таблица"} if t["query"] in old else t for t in ts.topics]
        db.delete(row)
    db.commit()
    assert tick(db) == 1
    assert sorted(fresh(versions(db, cid)[-1])) == left
    assert current(db, cid)[0] == "ok"


def test_open_pin_keeps_its_place(auto, db):
    """Замена, по которой статья еще не написана, держит место; статья, вышедшая до замены, ее не отменяет."""
    cid, row = auto
    site, q = svc.site_of(db, cid), planned(row)[0]
    db.add(StrategyTopicPin(client_id=cid, site_id=site.id, topic_key=svc.st.topic_key(q), query=q, replaces_key="было",
                            replaces_query="было", slot=0, pinned_at=datetime.now(UTC) + timedelta(hours=1)))
    db.commit()
    assert list(svc._open_pins(db, cid, site)) == [svc.st.topic_key(q)]
    write(db, cid, [q])
    assert list(svc._open_pins(db, cid, site)) == [svc.st.topic_key(q)]


def test_digest_is_silent_when_the_system_approves(cycle, db):
    cid, first = cycle
    window = (datetime.now(UTC) - timedelta(days=1), datetime.now(UTC))
    write(db, cid, planned(first))
    assert tick(db) == 1
    assert len(digest.collect(db, cid, ["awaiting"], *window)) == 1
    svc.set_approval_mode(db, cid, None, True)
    db.commit()
    assert digest.collect(db, cid, ["awaiting"], *window) == []


def test_digest_names_a_plan_approved_by_the_system_once(auto, db):
    """Issue #1276: строка о готовом плане приходит в одной сводке, соседние окна ее не повторяют и не теряют."""
    cid, row = auto
    other = make_client(db, slug="second-shop", site="https://second-shop.ru", baseline=False)
    [log] = approvals(db, cid)
    line = "Готов план на месяц, новых статей: 3. Лишние темы можно убрать: кабинет Echo AI, «Статьи», «План месяца»"

    def lines(client_id, start, end, kinds=("awaiting",)):
        at = log.created_at + timedelta(hours=1)  # окно сдвинуто на час назад
        return digest.collect(db, client_id, list(kinds), at + timedelta(minutes=start), at + timedelta(minutes=end))

    assert lines(cid, -30, 0) == [line]
    assert lines(cid, 0, 30) == [] and lines(cid, -60, -1) == []
    assert lines(cid, -30, 30, ("published", "connections")) == [] and lines(other, -30, 30) == []
    svc.reject(db, cid, None, row.result["month_plan"]["topics"][0], "")
    db.commit()
    assert lines(cid, -30, 30) == [line.replace(": 3.", ": 2.")]
    db.get(Brief, cid).data = {**db.get(Brief, cid).data, "company": "Другая компания"}
    db.commit()
    db.expire_all()
    assert lines(cid, -30, 30) == []  # план уже не действует


def around(db, cid):
    """Окно сводки, в которое попали все согласования системой."""
    logs = approvals(db, cid)
    return (logs[0].created_at + timedelta(minutes=59), logs[-1].created_at + timedelta(minutes=61))


def test_digest_tells_only_the_owner_of_the_plan(auto, db):
    """У соседа свой действующий план той же версии, но согласовал его не сервер: чужая запись журнала не считается."""
    cid, row = auto
    other = make_client(db, slug="second-shop", site="https://second-shop.ru", baseline=False)
    site = svc.site_of(db, other)
    db.add(Strategy(client_id=other, site_id=site.id, site_url=site.url, version=row.version, veto_sha=row.veto_sha,
                    inputs=[], result={**row.result, "brief_sha": svc.cloud_brief_sha(db, other)},
                    plan_sha=row.plan_sha, approved_sha=row.plan_sha, approved_at=row.approved_at))
    db.commit()
    assert svc.approved_plan(db, other)["status"] == "ok"
    assert len(digest.collect(db, cid, ["awaiting"], *around(db, cid))) == 1
    assert digest.collect(db, other, ["awaiting"], *around(db, cid)) == []


def test_digest_names_the_latest_plan_of_the_window(auto, db):
    cid, row = auto
    write(db, cid, planned(row))
    assert tick(db) == 1
    assert len(approvals(db, cid)) == 2
    topics = len(fresh(versions(db, cid)[-1]))
    [line] = digest.collect(db, cid, ["awaiting"], *around(db, cid))
    assert line.startswith("Готов план на месяц, новых статей: %d." % topics)


def test_digest_after_the_client_took_over_the_approval(auto, db):
    """Первый план согласовала система, второй ждет клиента: одна строка о том, что ждет. Согласовал сам: ни одной."""
    cid, row = auto
    window = around(db, cid)
    svc.set_approval_mode(db, cid, None, False)
    db.commit()
    write(db, cid, planned(row))
    assert tick(db) == 1
    [line] = digest.collect(db, cid, ["awaiting"], *window)
    assert line.startswith("Ждет согласования план")
    approve_last(db, cid)
    assert digest.collect(db, cid, ["awaiting"], *window) == []


def test_digest_counts_only_topics_for_new_articles(auto, db):
    cid, row = auto
    cards = [{**t, "decision": "update"} for t in row.result["topics"]]
    first = next(i for i, t in enumerate(cards) if t["key"] in row.result["month_plan"]["topics"])
    row.result = {**row.result, "topics": [*cards[:first], {**cards[first], "decision": "new"}, *cards[first + 1:]]}
    db.commit()
    [line] = digest.collect(db, cid, ["awaiting"], *around(db, cid))
    assert line.startswith("Готов план на месяц, новых статей: 1.")
    row.result = {**row.result, "topics": cards}
    db.commit()
    assert digest.collect(db, cid, ["awaiting"], *around(db, cid)) == []


def test_digest_is_silent_without_access_to_work(auto, db, monkeypatch):
    """Допуска нет: убрать тему в кабинете нельзя, поэтому и не зовем."""
    cid, _ = auto
    db.get(Client, cid).internal = False
    db.commit()
    assert len(digest.collect(db, cid, ["awaiting"], *around(db, cid))) == 1
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    assert digest.collect(db, cid, ["awaiting"], *around(db, cid)) == []


def test_digest_is_silent_when_the_service_is_stopped(auto, db):
    cid, _ = auto
    db.get(Client, cid).status = "suspended"
    db.commit()
    assert digest.collect(db, cid, ["awaiting"], *around(db, cid)) == []


def test_digest_does_not_call_a_plan_ready_when_the_client_approved_it(cycle, db):
    cid, _ = cycle
    window = (datetime.now(UTC) - timedelta(days=1), datetime.now(UTC) + timedelta(hours=2))
    assert digest.collect(db, cid, ["awaiting"], *window) == []


def test_client_who_approves_may_swap_a_written_topic(auto, db):
    """Приемка 1267: запрет замены написанной темы действует, только когда планы согласует система."""
    cid, row = auto
    site = svc.site_of(db, cid)
    write(db, cid, planned(row)[:1], published=False)
    svc.set_approval_mode(db, cid, None, False)
    row.approved_sha = row.approved_at = None
    db.commit()
    done, spare = svc.st.topic_key(planned(row)[0]), svc.plan_mod.reserve(row.result, {})[0]
    svc.swap(db, cid, None, done, spare)
    assert done in svc._vetoes(db, cid, site)


@pytest.mark.parametrize("mode", [True, False])
def test_team_sees_who_acts(cycle, db, mode):
    cid, first = cycle
    write(db, cid, planned(first))
    first.approved_sha = first.approved_at = None
    svc.set_approval_mode(db, cid, None, mode)
    db.commit()
    plan = next(s for s in strategy_steps.screen(db, cid)["steps"] if s["key"] == "plan")
    assert (plan["code"], plan["who"]) == ("not_approved", "system" if mode else "client")


# ---------------------------------------------------------------- почему плана нет, почти полный список страниц

def set_index(db, cid, *, lost=0, unread=0, total=10):
    """Обход плана неполный, список страниц держится на индексе по карте сайта: total адресов, у первой страницы не
    видно lost ссылок, последние unread адресов не прочитаны."""
    db.expire_all()
    site, row = svc.site_of(db, cid), db.get(SitePlan, cid)
    row.result = {**row.result, "crawl": {**row.result["crawl"], "links_dropped": 1}}
    urls = ["https://shop.ru/i%d" % i for i in range(total)]
    db.execute(delete(SiteIndexPage).where(SiteIndexPage.client_id == cid))
    db.execute(delete(SiteIndex).where(SiteIndex.client_id == cid))
    db.add(SiteIndex(client_id=cid, site_id=site.id, site_url=site.url, targets=urls, sitemap_count=total,
                     sitemap_state="complete", targets_cut=False, running=False))
    db.flush()
    for i, u in enumerate(urls[:total - unread]):
        db.add(SiteIndexPage(client_id=cid, site_id=site.id, url=u, kind="page", status=200, title="Заметка %d" % i,
                             links=[], links_lost=lost if i == 0 else 0))
    db.commit()


def step(db, cid, key="review"):
    db.expire_all()
    return next(s for s in strategy_steps.screen(db, cid)["steps"] if s["key"] == key)


def test_plan_with_one_page_not_read_to_the_end(web, db, gw, monkeypatch, tmp_path):
    """Случай Echo AI целиком: пришел набор, у списка страниц один невидимый хвост: план собран и согласован сразу."""
    cid = prepare(web, db, gw, monkeypatch)
    set_index(db, cid, lost=1)
    deliver(db, tmp_path, cid)
    [row] = versions(db, cid)
    assert current(db, cid) == ("ok", 1) and len(planned(row)) == 3
    card = next(t for t in row.result["topics"] if t["query"] == planned(row)[0])
    assert card["decision"] == "new" and "почти полный" in card["decision_reason"]
    write(db, cid, planned(row))
    got = counts(db)["counts"]  # следующий план: тем же правилом, одним проходом
    assert (got["next_draft"], got["plan_approved"]) == (1, 1) and not [k for k in got if k.startswith("no_draft")]
    assert client_progress.build(db, db.get(Client, cid))["codes"]["index"] == "near"


def test_missing_pages_are_named_and_do_not_build(web, db, gw, monkeypatch, tmp_path):
    cid = prepare(web, db, gw, monkeypatch)
    set_index(db, cid, unread=4)
    deliver(db, tmp_path, cid)
    assert versions(db, cid) == []
    monkeypatch.setattr(svc.st, "build", lambda **k: pytest.fail("лишний расчет на каждом проходе"))
    assert counts(db)["counts"]["no_draft_pages"] == 1
    monkeypatch.undo()
    got = step(db, cid)
    assert (got["code"], got["who"]) == ("waits_pages", "admin") and "еще не прочитана" in got["text"]
    assert "система соберет" not in got["text"]
    db.get(SiteIndex, cid).running, db.get(SiteIndex, cid).heartbeat_at = True, datetime.now(UTC)
    db.commit()
    assert (step(db, cid)["code"], step(db, cid)["who"]) == ("waits_pages", "system")
    assert client_progress.build(db, db.get(Client, cid))["codes"]["index"] == "reading"
    set_index(db, cid)
    assert step(db, cid)["code"] == "not_built"
    got = counts(db)["counts"]
    assert (got["next_draft"], got["plan_approved"]) == (1, 1) and "no_draft_pages" not in got


def test_empty_version_does_not_hold_the_system(web, db, gw, monkeypatch, tmp_path):
    """Клиент нажал кнопку, пока страницы не прочитаны: пустой план согласовать нельзя, и он не держит следующий."""
    cid = prepare(web, db, gw, monkeypatch)
    set_index(db, cid, unread=4)
    deliver(db, tmp_path, cid)
    row = svc.build(db, cid, None)
    db.commit()
    assert row.result["month_plan"]["status"] == "no_data"
    monkeypatch.setattr(svc, "_stale", lambda *a: [])  # версия не устарела: держала бы очередь без конца
    assert counts(db)["counts"]["no_draft_pages"] == 1
    monkeypatch.undo()
    set_index(db, cid)
    assert counts(db)["counts"]["next_draft"] == 1 and current(db, cid) == ("ok", 2)


def test_reasons_are_counted_only_when_a_plan_is_needed(auto, db, tmp_path, monkeypatch):
    cid, row = auto

    def reasons():
        return {k: v for k, v in counts(db)["counts"].items() if k.startswith("no_draft")}

    assert reasons() == {}  # план есть и не написан
    write(db, cid, QUERIES)
    assert reasons() == {"no_draft_no_new_topics": 1}
    ts = svc.topic_set_of(db, cid, svc.site_of(db, cid))
    ts.brief_sha = "0" * 64
    db.commit()
    assert reasons() == {"no_draft_topics": 1}
    svc.set_month(db, cid, None)
    db.commit()
    assert reasons() == {"no_draft_limit": 1}

    def broken(*a):
        raise RuntimeError("сбой")
    monkeypatch.setattr(strategy_next, "due", broken)
    assert reasons() == {"no_draft_error": 1}


def test_steps_name_what_the_next_plan_needs(auto, db, monkeypatch):
    """Первый план написан: админка называет то же, что счетчики, а не «готово»."""
    cid, row = auto
    assert step(db, cid)["done"] is True
    write(db, cid, planned(row))
    assert step(db, cid)["done"] is True  # следующий план система соберет сама
    write(db, cid, sorted(set(QUERIES) - set(planned(row))))
    got = step(db, cid)
    assert (got["code"], got["who"], got["action"]) == ("no_new_topics", "admin", "topics_input")
    # по действующему плану еще есть что писать: о новом наборе предупреждаем, но работу он не держит (Issue #1778)
    with monkeypatch.context() as m:
        m.setattr(strategy_next, "writing", lambda *a: True)
        m.setattr(strategy_next, "missing", lambda *a, **kw: "no_new_topics")
        got = step(db, cid)
        assert got["done"] is True and got["text"].endswith("понадобится новый набор.")
        m.setattr(svc, "approved_plan", lambda *a: {"status": "none", "reason": "not_approved", "topics": []})
        assert step(db, cid)["code"] == "no_new_topics"
    with monkeypatch.context() as m:
        m.setattr(strategy_next, "due", lambda *a: (None, "limit"))
        assert step(db, cid)["done"] is True  # отработанный пакет: обычное состояние, не задержка команды
        m.setattr(svc, "approved_plan", lambda *a: {"status": "none", "reason": "not_approved", "topics": []})
        assert (step(db, cid)["code"], step(db, cid)["who"]) == ("limit", "admin")
    svc.set_approval_mode(db, cid, None, False)
    db.commit()
    assert step(db, cid)["done"] is True  # планы согласует клиент: следующий ход за ним, шаг прежний


def test_topics_covered_by_own_pages_are_not_promised(web, db, gw, monkeypatch, tmp_path):
    """Все темы набора уже закрыты страницами сайта: расчет пуст, счетчик и админка говорят об этом одинаково."""
    cid = prepare(web, db, gw, monkeypatch)
    set_index(db, cid)
    for page, query in zip(db.scalars(select(SiteIndexPage).where(SiteIndexPage.client_id == cid)).all(), QUERIES,
                           strict=False):
        page.title = query
    db.commit()
    deliver(db, tmp_path, cid)
    assert versions(db, cid) == [] and counts(db)["counts"]["no_draft_empty"] == 1
    got = step(db, cid)
    assert (got["code"], got["who"]) == ("no_new_topics", "admin")
    assert "когда готовы шаги выше" in step(db, cid, "plan")["text"]
    assert versions(db, cid) == []  # проверка для экрана ничего не записала


def test_topics_waiting_for_a_decision_are_not_a_reason_for_a_new_set(web, db, gw, monkeypatch, tmp_path):
    """Похожие страницы есть, но намерение другое: решает человек. После решения план собирается сам."""
    cid = prepare(web, db, gw, monkeypatch)
    set_index(db, cid)
    page = db.scalar(select(SiteIndexPage).where(SiteIndexPage.client_id == cid).limit(1))
    page.title = QUERIES[0]
    db.commit()
    monkeypatch.setattr(svc.st, "PAGE_UPDATE_INTENTS", ())
    deliver(db, tmp_path, cid, QUERIES[:1])
    assert versions(db, cid) == [] and counts(db)["counts"]["no_draft_review"] == 1
    got = step(db, cid)
    assert (got["code"], got["who"], got["action"]) == ("review_left", "admin", None)
    veto = StrategyTopicVeto(client_id=cid, site_id=svc.site_of(db, cid).id, topic_key=svc.st.topic_key(QUERIES[0]),
                             query=QUERIES[0], reason="")
    db.add(veto)
    db.commit()
    assert counts(db)["counts"]["no_draft_no_new_topics"] == 1  # отклоненную клиентом тему решать незачем
    db.delete(veto)
    db.commit()
    row = svc.build(db, cid, None)  # кнопка в кабинете: тема появилась на экране команды
    db.add(StrategyTopicReview(client_id=cid, site_id=row.site_id, topic_key=svc.st.topic_key(QUERIES[0]),
                               query=QUERIES[0], decision="new"))
    db.commit()
    got = counts(db)["counts"]
    assert (got["next_draft"], got["plan_approved"]) == (1, 1) and planned(versions(db, cid)[-1]) == [QUERIES[0]]


def test_topic_rejected_by_the_client_does_not_wait_for_a_decision(web, db, gw, monkeypatch, tmp_path):
    """Одна тема закрыта своей страницей, вторую («нужна проверка») клиент отклонил: решать нечего, нужен новый набор."""
    cid = prepare(web, db, gw, monkeypatch)
    set_index(db, cid)
    pages = db.scalars(select(SiteIndexPage).where(SiteIndexPage.client_id == cid).limit(2)).all()
    pages[0].title, pages[1].title = QUERIES[:2]
    db.add(StrategyTopicVeto(client_id=cid, site_id=svc.site_of(db, cid).id, topic_key=svc.st.topic_key(QUERIES[1]),
                             query=QUERIES[1], reason=""))
    db.commit()
    decide = svc.st._decide

    def mixed(card, *args):
        decide(card, *args)
        if card["query"] == QUERIES[1]:
            card["decision"] = "check"
    monkeypatch.setattr(svc.st, "_decide", mixed)
    deliver(db, tmp_path, cid, QUERIES[:2])
    assert counts(db)["counts"]["no_draft_empty"] == 1
    db.execute(delete(StrategyTopicVeto).where(StrategyTopicVeto.client_id == cid))
    db.commit()
    assert counts(db)["counts"]["no_draft_review"] == 1


def test_limit_is_named_only_when_a_plan_is_needed(auto, db):
    cid, row = auto
    svc.set_month(db, cid, None)
    db.commit()
    assert not [k for k in counts(db)["counts"] if k.startswith("no_draft")]  # план еще не написан
    write(db, cid, planned(row), published=False)
    assert not [k for k in counts(db)["counts"] if k.startswith("no_draft")]  # статьи ждут выхода
    for a in db.scalars(select(Article).where(Article.client_id == cid)):
        a.withdrawn_at = PAST
    db.commit()
    assert counts(db)["counts"]["no_draft_limit"] == 1


def test_numbers_work_when_the_plan_is_about_to_be_built(auto, db, caplog):
    """Приемка 1287, С1: сводка чисел идет в сеансе READ ONLY, проверка для шагов не берет блокировок."""
    cid, row = auto
    write(db, cid, planned(row))
    site = svc.site_of(db, cid)
    assert strategy_next.due(db, cid, site, svc.topic_set_of(db, cid, site))[0] is not None
    db.commit()
    lines = [x for x in numbers_summary.run(create_engine(os.environ["DATABASE_URL"])) if x.startswith("  cycle")]
    assert not any("failed" in x for x in lines) and any(" index=full " in x for x in lines), lines
    assert not any("strategy/" in x for x in lines)  # сбой расчета сделал бы шаг неготовым
    # и «Здоровье сайта» для порядка тем (#2052) собралось в этом сеансе: его сбой виден только в журнале
    assert not [r for r in caplog.records if r.name in ("echo_api.strategy_steps", svc.log.name, svc.site_health.log.name)]


def test_steps_and_build_count_with_the_same_numbers(auto, db, monkeypatch):
    """#2052: порядок тем зависит от переходов из Яндекса. Проверка для шагов берет те же числа, что сборка, и так же
    обходится без них."""
    cid, row = auto
    write(db, cid, planned(row))
    site = svc.site_of(db, cid)
    health = {"site": site.url, "sources": [{"key": "search", "items": [{"key": "clicks", "value": 5000}]}]}
    seen, real = [], svc.st.build
    monkeypatch.setattr(svc.st, "build", lambda **k: seen.append(k["health"]) or real(**k))
    monkeypatch.setattr(svc.site_health, "build", lambda *a, **k: health)
    assert strategy_next.missing(db, cid, site, svc.topic_set_of(db, cid, site)) is None
    monkeypatch.setattr(svc.site_health, "build", lambda s, *a, **k: s.execute(text("SELECT 1 / 0")))
    assert strategy_next.missing(db, cid, site, svc.topic_set_of(db, cid, site)) is None
    monkeypatch.setattr(svc.site_health, "build", lambda *a, **k: health)
    assert strategy_next.run(db, cid).built is not None
    assert seen == [health, None, health]


def test_next_plan_is_built_without_health(auto, db, monkeypatch):
    """Ошибка базы в «Здоровье сайта» откатывает только точку сохранения: следующий план собран без его чисел."""
    cid, row = auto
    write(db, cid, planned(row))
    monkeypatch.setattr(svc.site_health, "build", lambda s, *a, **k: s.execute(text("SELECT 1 / 0")))
    built = strategy_next.run(db, cid).built
    assert built is not None and {x["name"]: x["status"] for x in built.inputs}["health"] == "no_data"


def test_broken_calculation_does_not_hide_the_steps(auto, db, monkeypatch, caplog):
    cid, row = auto
    write(db, cid, planned(row))

    def broken(**k):
        db.execute(text("SELECT 1 / 0"))
    monkeypatch.setattr(svc.st, "build", broken)
    assert (step(db, cid)["code"], step(db, cid)["who"]) == ("error", "admin")
    assert step(db, cid, "ymyl")["done"] is True
    assert any("DataError" in r.getMessage() for r in caplog.records)


def test_delivery_with_unread_pages_does_not_build(web, db, gw, monkeypatch, tmp_path):
    """Решение «новая» человека дает тему и при неполном списке, но при доставке система такой план не собирает."""
    cid = prepare(web, db, gw, monkeypatch)
    set_index(db, cid, unread=4)
    for q in QUERIES:
        db.add(StrategyTopicReview(client_id=cid, site_id=svc.site_of(db, cid).id, topic_key=svc.st.topic_key(q),
                                   query=q, decision="new"))
    db.commit()
    deliver(db, tmp_path, cid)
    assert versions(db, cid) == []


def test_steps_for_a_stale_version_and_without_topics(web, db, gw, monkeypatch, tmp_path):
    cid = prepare(web, db, gw, monkeypatch)
    assert step(db, cid)["code"] == "not_built" and "бриф и набор тем" in step(db, cid)["text"]
    set_index(db, cid, unread=4)
    deliver(db, tmp_path, cid)
    row = svc.build(db, cid, None)
    row.result = {**row.result, "topics": []}  # решать по темам нечего
    db.commit()
    with monkeypatch.context() as m:
        m.setattr(svc, "_stale", lambda *a: [])  # версия не устарела, но пустая: согласовать нечего
        assert step(db, cid)["code"] == "waits_pages"
    set_index(db, cid, unread=5)
    assert step(db, cid)["code"] == "waits_pages"


def test_empty_version_of_a_client_who_approves_stays(cycle, db):
    """Планы согласует клиент: его пустую версию сервер сам не заменяет."""
    cid, first = cycle
    write(db, cid, planned(first))
    row = svc.build(db, cid, db.scalar(select(Membership.user_id).where(Membership.client_id == cid)))
    row.result = {**row.result, "month_plan": {**row.result["month_plan"], "status": "no_data", "topics": []}}
    db.commit()
    assert not is_due(db, cid) and tick(db) == 0


def test_incomplete_pages_are_refused_after_the_calculation(cycle, db):
    """Решения Echo AI «новая» дают план и при неполном списке страниц, но система такой план не собирает."""
    cid, first = cycle
    result = {**first.result, "pages": {**first.result["pages"], "status": "partial"}}
    strategy_next.accept(db, cid, first.result, frozenset())
    with pytest.raises(svc.StrategyError) as exc:
        strategy_next.accept(db, cid, result, frozenset())
    assert exc.value.extra["why"] == "pages"


def test_first_plan_on_the_whole_set_does_not_ask_for_a_new_one_at_once(web, db, gw, monkeypatch, tmp_path):
    """Issue #1778, п. 10: в наборе три темы, все ушли в первый план, по нему еще ничего не написано."""
    cid = prepare(web, db, gw, monkeypatch)
    svc.set_month(db, cid, 20, "проверка")
    db.commit()
    deliver(db, tmp_path, cid, QUERIES[:3])
    row = versions(db, cid)[-1]
    assert row.approved_sha and len(planned(row)) == 3
    assert strategy_next.missing(db, cid, svc.site_of(db, cid), svc.topic_set_of(db, cid, svc.site_of(db, cid))) == (
        "no_new_topics")
    got = step(db, cid)
    assert got["done"] is True and strategy_steps.NEXT_SET.strip() in got["text"]
    later = datetime.now(UTC) + timedelta(days=strategy_next.AHEAD_DAYS + 1)
    with monkeypatch.context() as m:  # план встал, статей по нему нет: остановка снова видна
        m.setattr(strategy_next, "now", lambda: later)
        assert step(db, cid)["code"] == "no_new_topics"
    write(db, cid, planned(row))
    got = step(db, cid)
    assert (got["done"], got["code"]) == (False, "no_new_topics")  # план написан: теперь набор действительно нужен


def test_uncovered_counts_only_what_a_new_set_must_give(auto, db):
    """Тем в наборе пять, в плане три: из семи оплаченных статей следующему набору остаются две (#2080)."""
    cid, row = auto
    assert strategy_next.uncovered(db, cid) == 0  # тарифа нет
    pkg = ServicePackage(client_id=cid, plan_title="Месяц", articles_per_month=7, term_months=1,
                         started_on=date(2026, 11, 20))
    db.add(pkg)
    db.commit()
    assert strategy_next.uncovered(db, cid) == 2
    free = next(q for q in QUERIES if q not in fresh(row))
    write(db, cid, fresh(row)[:1])
    write(db, cid, fresh(row)[1:2], published=False)
    assert strategy_next.uncovered(db, cid) == 2  # написанная статья больше не тема плана: дважды не вычитается
    have = strategy_next.stock(db, cid)
    with pytest.MonkeyPatch.context() as m:  # план до замера спроса заменят: его темы снова свободны и вычитаются раз
        m.setattr(strategy_next, "stock", lambda *_: have._replace(outdated=True))
        assert strategy_next.uncovered(db, cid) == 2
    db.add(StrategyTopicVeto(client_id=cid, site_id=row.site_id, topic_key=svc.st.topic_key(free), query=free, reason=""))
    db.commit()
    assert strategy_next.uncovered(db, cid) == 3
    pkg.articles_per_month = 30  # потолок месяца три: больше набор давать не обязан
    db.commit()
    assert strategy_next.uncovered(db, cid) == 3
