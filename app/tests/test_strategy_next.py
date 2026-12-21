"""Черновик следующего плана (strategy_next): условия, границы, изоляция, гонка с кнопкой клиента, сводка."""
import json
from datetime import UTC, date, datetime, timedelta

import pytest
from notify_support import make_article, make_published
from sqlalchemy import select
from test_delivery_draft import builds, prepare, versions
from test_publisher import make_client

from echo_api import content_input, service_package, strategy_next
from echo_api import strategy_service as svc
from echo_api.database import session_factory
from echo_api.models import Article, Brief, Client, SitePlan, Strategy, StrategyTopicVeto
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
    """Потолок 3, тем 5: первый план из трех тем согласован клиентом, статей еще нет."""
    cid = prepare(web, db, gw, monkeypatch)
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
    cid = prepare(web, db, gw, monkeypatch)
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
    assert strategy_next.run(db, cid) is None
    db.commit()
    assert len(versions(db, cid)) == 1


def is_due(db, cid):
    db.expire_all()
    site = svc.site_of(db, cid)
    return strategy_next.due(db, cid, site, svc.topic_set_of(db, cid, site)) is not None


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
    assert record.getMessage() == "черновик следующего плана не собран (ZeroDivisionError)"
    assert tick(db) == 1


def test_two_clients_are_independent(cycle, db, tmp_path):
    first_id, first = cycle
    brief, plan = db.get(Brief, first_id), db.get(SitePlan, first_id)
    other = make_client(db, slug="second-shop", site=plan.site_url, baseline=False)
    db.add(Brief(client_id=other, data=brief.data, approved_sha=brief.approved_sha, approved_at=brief.approved_at))
    db.add(SitePlan(client_id=other, host=plan.host, site_url=plan.site_url, finished_at=plan.finished_at,
                    result=plan.result))
    svc.set_month(db, other, 3, "по договору")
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
