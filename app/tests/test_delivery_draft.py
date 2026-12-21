"""Интеграционные проверки первого черновика при доставке набора тем."""
import json
from datetime import date

import pytest
from helpers import sign_in
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from test_publisher import make_client
from test_strategy_api import H, setup_site, sign_boss

from echo_api import content_input
from echo_api import strategy_service as svc
from echo_api.database import session_factory
from echo_api.models import AuditLog, Brief, Client, SitePlan, Strategy, StrategyTopicSet
from echo_api.publishing.topic_sets import import_client_topics


def prepare(web, db, gw, monkeypatch, *, approved=True, cap=True, auto=True):
    sign_in(web)
    cid = setup_site(web, db)
    response = web.put("/api/brief", json={"data": {"company": "Мебель Плюс"}}, headers=H)
    assert response.status_code == 200, response.text
    boss = sign_boss(gw, monkeypatch)
    if approved:
        url = "/api/admin/clients/%s/brief-public" % cid
        sha = boss.get(url).json()["full_sha"]
        response = boss.post(url + "/approve", json={"sha": sha}, headers=H)
        assert response.status_code == 200, response.text
    if cap:
        svc.set_month(db, cid, 3, "по договору")
    if not auto:  # владелец проекта согласует планы сам
        svc.set_approval_mode(db, cid, None, False)
    db.commit()
    return cid


def deliver(db, tmp_path, cid, *, name="2026-12-17.json", query="выбор кухонного уголка",
            asset="таблица размеров кухонь", dry_run=False):
    slug = db.get(Client, cid).slug
    directory = tmp_path / "content" / slug / "topics"
    directory.mkdir(parents=True, exist_ok=True)
    body = {"source": "model", "generator": "тред", "brief_sha": svc.cloud_brief_sha(db, cid),
            "topics": [{"cluster": "Мебель", "query": query, "intent": "покупка",
                        "asset": asset, "reason": "помощь в выборе"}]}
    (directory / name).write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
    return import_client_topics(session_factory(), slug, directory.parent, merge_sha="c" * 40,
                                today=date(2026, 12, 17), dry_run=dry_run)


def versions(db, cid):
    return db.scalars(select(Strategy).where(Strategy.client_id == cid)
                      .order_by(Strategy.version).execution_options(populate_existing=True)).all()


def builds(db, cid):
    return db.scalars(select(AuditLog).where(AuditLog.client_id == cid, AuditLog.action == "strategy.build")
                      .order_by(AuditLog.id).execution_options(populate_existing=True)).all()


@pytest.mark.parametrize("auto", [True, False])
def test_delivery_creates_first_plan(web, db, gw, monkeypatch, tmp_path, auto):
    cid = prepare(web, db, gw, monkeypatch, auto=auto)
    assert deliver(db, tmp_path, cid)[0].status == "topics_loaded"
    [draft] = versions(db, cid)
    [topic_set] = db.scalars(select(StrategyTopicSet).where(StrategyTopicSet.client_id == cid)).all()
    assert draft.topic_set_id == topic_set.id
    assert draft.version == 1 and draft.built_by is None
    assert draft.approved_by is None and draft.approved_sha == (draft.plan_sha if auto else None)
    assert draft.result["month_plan"]["status"] == "ok"
    assert any(t["decision"] == "new" for t in draft.result["topics"])
    [log] = builds(db, cid)
    assert log.actor_role == "system" and log.actor_user_id is None
    assert log.object_id == str(draft.id)


def test_writer_receives_only_approved_draft(web, db, gw, monkeypatch, tmp_path):
    cid = prepare(web, db, gw, monkeypatch, auto=False)
    assert deliver(db, tmp_path, cid)[0].status == "topics_loaded"
    [draft] = versions(db, cid)
    version = {"version": draft.version, "plan_sha": draft.plan_sha}
    before = content_input.build(db, {})
    assert before["counts"]["plan_not_approved"] == 1
    assert all("plan.tsv" not in item["files"] for item in before["items"])
    assert web.post("/api/strategy/approve", json=version, headers=H).status_code == 200
    db.expire_all()
    slug = db.get(Client, cid).slug
    [plan] = [item["files"]["plan.tsv"] for item in content_input.build(db, {})["items"] if item["slug"] == slug]
    assert "# plan_sha=" + draft.plan_sha in plan and "выбор кухонного уголка" in plan
    [row] = [x for x in plan.splitlines() if not x.startswith("#")]
    assert row.split("\t")[7] == "нет"  # категория по умолчанию (решение 1226), вопроса человеку нет
    repeat = content_input.build(db, {slug: {"plan.tsv": draft.plan_sha}})
    assert all("plan.tsv" not in item["files"] for item in repeat["items"])


def test_same_site_brief_and_topics_have_independent_drafts(web, db, gw, monkeypatch, tmp_path):
    first = prepare(web, db, gw, monkeypatch)
    brief, plan = db.get(Brief, first), db.get(SitePlan, first)
    other = make_client(db, slug="second-shop", site=plan.site_url, baseline=False)
    db.add(Brief(client_id=other, data=brief.data, approved_sha=brief.approved_sha, approved_at=brief.approved_at))
    db.add(SitePlan(client_id=other, host=plan.host, site_url=plan.site_url, finished_at=plan.finished_at,
                    result=plan.result))
    svc.set_month(db, other, 3, "по договору")
    db.commit()
    assert svc.cloud_brief_sha(db, first) == svc.cloud_brief_sha(db, other)
    assert deliver(db, tmp_path, first)[0].status == "topics_loaded"
    assert versions(db, other) == [] and builds(db, other) == []
    assert deliver(db, tmp_path, other)[0].status == "topics_loaded"
    [a], [b] = versions(db, first), versions(db, other)
    assert a.version == b.version == 1
    assert a.site_id != b.site_id and a.topic_set_id != b.topic_set_id
    for cid, draft in ((first, a), (other, b)):
        assert db.get(StrategyTopicSet, draft.topic_set_id).client_id == cid
        [log] = builds(db, cid)
        assert log.object_id == str(draft.id)


def test_redelivery_does_not_build_again(web, db, gw, monkeypatch, tmp_path):
    cid = prepare(web, db, gw, monkeypatch)
    assert deliver(db, tmp_path, cid)[0].status == "topics_loaded"
    [before] = versions(db, cid)
    assert deliver(db, tmp_path, cid)[0].status == "topics_unchanged"
    assert [v.id for v in versions(db, cid)] == [before.id]
    assert len(builds(db, cid)) == 1


def test_prior_version_without_topic_set_does_not_block_first_draft(web, db, gw, monkeypatch, tmp_path):
    cid = prepare(web, db, gw, monkeypatch)
    earlier = svc.build(db, cid, None)
    assert earlier.topic_set_id is None
    db.commit()
    assert deliver(db, tmp_path, cid)[0].status == "topics_loaded"
    earlier, draft = versions(db, cid)
    assert draft.version == earlier.version + 1
    assert draft.topic_set_id is not None and draft.approved_sha == draft.plan_sha


@pytest.mark.parametrize("approve", [False, True])
def test_new_delivery_preserves_existing_draft_or_approved_plan(web, db, gw, monkeypatch, tmp_path, approve):
    cid = prepare(web, db, gw, monkeypatch, auto=False)
    assert deliver(db, tmp_path, cid)[0].status == "topics_loaded"
    [before] = versions(db, cid)
    if approve:
        response = web.post("/api/strategy/approve", json={"version": before.version, "plan_sha": before.plan_sha},
                            headers=H)
        assert response.status_code == 200, response.text
        db.refresh(before)
        assert before.approved_sha == before.plan_sha
    original = (before.id, before.plan_sha, before.approved_sha)
    result = deliver(db, tmp_path, cid, name="2026-12-18.json", query="размеры мебельных фасадов")
    assert result[0].status == "topics_loaded"
    after, *newer = versions(db, cid)
    assert (after.id, after.plan_sha, after.approved_sha) == original
    if approve:  # план согласован и не написан: следующий рано
        assert newer == [] and len(builds(db, cid)) == 1
    else:  # черновик системы по прежнему набору согласовать уже нельзя: собран новый, он тоже ждет клиента
        [draft] = newer
        assert draft.topic_set_id == svc.topic_set_of(db, cid, svc.site_of(db, cid)).id
        assert draft.approved_sha is None and draft.built_by is None


def test_dry_run_does_not_persist_set_draft_or_audit(web, db, gw, monkeypatch, tmp_path):
    cid = prepare(web, db, gw, monkeypatch)
    assert deliver(db, tmp_path, cid, dry_run=True)[0].status == "topics_loaded"
    assert versions(db, cid) == [] and builds(db, cid) == []
    assert db.scalars(select(StrategyTopicSet).where(StrategyTopicSet.client_id == cid)).all() == []


@pytest.mark.parametrize("blocker", ["unapproved", "incomplete", "no_cap", "no_pages", "no_new"])
def test_delivery_without_ready_inputs_does_not_build(web, db, gw, monkeypatch, tmp_path, blocker):
    cid = prepare(web, db, gw, monkeypatch, approved=blocker != "unapproved", cap=blocker != "no_cap")
    if blocker == "incomplete":
        brief = db.get(Brief, cid)
        brief.data = {}
        db.commit()
    if blocker == "no_pages":
        db.execute(SitePlan.__table__.delete().where(SitePlan.client_id == cid))
        db.commit()
    kwargs = {"asset": ""} if blocker == "no_new" else {}
    assert deliver(db, tmp_path, cid, **kwargs)[0].status == "topics_loaded"
    assert versions(db, cid) == [] and builds(db, cid) == []


def test_updates_alone_do_not_create_a_draft(web, db, gw, monkeypatch, tmp_path):
    cid = prepare(web, db, gw, monkeypatch)
    assert deliver(db, tmp_path, cid, query="диваны с доставкой")[0].status == "topics_loaded"
    assert versions(db, cid) == [] and builds(db, cid) == []


def test_build_limit_preserves_import(web, db, gw, monkeypatch, tmp_path):
    cid = prepare(web, db, gw, monkeypatch)
    monkeypatch.setattr(svc, "BUILDS_PER_DAY", 0)
    assert deliver(db, tmp_path, cid)[0].status == "topics_loaded"
    assert versions(db, cid) == [] and builds(db, cid) == []
    assert svc.topic_set_of(db, cid, svc.site_of(db, cid)) is not None


def test_health_failure_does_not_rollback_delivery(web, db, gw, monkeypatch, tmp_path):
    cid = prepare(web, db, gw, monkeypatch)

    calls = []

    def unavailable(db, client_id, *, nested):
        calls.append((client_id, nested))
        raise RuntimeError("недоступен источник")

    monkeypatch.setattr(svc.site_health, "build", unavailable)
    assert deliver(db, tmp_path, cid)[0].status == "topics_loaded"
    [draft] = versions(db, cid)
    assert calls == [(cid, True)]
    assert draft.topic_set_id == svc.topic_set_of(db, cid, svc.site_of(db, cid)).id
    assert next(i for i in draft.inputs if i["name"] == "health")["status"] == "no_data"


@pytest.mark.parametrize("where", ["расчет", "после записи"])
def test_calculation_failure_keeps_topic_set(web, db, gw, monkeypatch, tmp_path, caplog, where):
    """Сбой самого расчета (не базы) не отменяет прием набора и не красит каждую доставку (приемка PR 1087, З1)."""
    cid = prepare(web, db, gw, monkeypatch)
    build = svc.build

    def broken(*args, **kwargs):
        build(*args, **kwargs)
        raise ValueError("кухонный уголок")

    with monkeypatch.context() as patch:
        if where == "расчет":
            patch.setattr(svc.st, "build", lambda **k: 1 / 0)
        else:
            patch.setattr(svc, "build", broken)
        assert deliver(db, tmp_path, cid)[0].status == "topics_loaded"
        assert deliver(db, tmp_path, cid)[0].status == "topics_unchanged"
    assert svc.topic_set_of(db, cid, svc.site_of(db, cid)) is not None
    assert versions(db, cid) == [] and builds(db, cid) == []
    [record] = [r for r in caplog.records if r.name == "echo_api.publishing.topic_sets"]
    assert record.getMessage() == "черновик стратегии не собран (%s)" % (
        "ZeroDivisionError" if where == "расчет" else "ValueError")


def test_work_unavailable_in_build_keeps_topic_set(web, db, gw, monkeypatch, tmp_path, caplog):
    """Право на работы закрылось между приемом набора и сборкой: набор остается, это не сбой."""
    cid = prepare(web, db, gw, monkeypatch)
    monkeypatch.setattr(svc.work_access, "allows", lambda db, client_id, action, **k: action != "strategy")
    assert deliver(db, tmp_path, cid)[0].status == "topics_loaded"
    assert versions(db, cid) == []
    assert not [r for r in caplog.records if r.name == "echo_api.publishing.topic_sets"]


def test_redelivery_after_missing_data_is_fixed_does_not_build(web, db, gw, monkeypatch, tmp_path):
    """Решение, п. (1): автоматика срабатывает только на новый набор, дальше план собирает клиент."""
    cid = prepare(web, db, gw, monkeypatch, cap=False)
    assert deliver(db, tmp_path, cid)[0].status == "topics_loaded"
    svc.set_month(db, cid, 3, "по договору")
    db.commit()
    assert deliver(db, tmp_path, cid)[0].status == "topics_unchanged"
    assert versions(db, cid) == []


def test_unknown_pages_block_draft_even_with_human_decision(web, db, gw, monkeypatch, tmp_path):
    cid = prepare(web, db, gw, monkeypatch)
    db.execute(SitePlan.__table__.delete().where(SitePlan.client_id == cid))
    db.commit()
    decided = {svc.st.topic_key("выбор кухонного уголка"): {"query": "выбор кухонного уголка", "decision": "new",
                                                          "reason": "проверено", "at": None}}
    monkeypatch.setattr(svc, "_reviews", lambda *a: decided)
    assert deliver(db, tmp_path, cid)[0].status == "topics_loaded"
    assert versions(db, cid) == []
    manual = svc.build(db, cid, None)  # руками собрать можно: тема есть, мешает только неполный список страниц
    assert manual.result["month_plan"]["topics"] and manual.result["pages"]["status"] != "ok"


def test_deletion_request_blocks_draft(web, db, gw, monkeypatch, tmp_path):
    cid = prepare(web, db, gw, monkeypatch)
    state = svc.brief_mod.public_state
    monkeypatch.setattr(svc.brief_mod, "public_state", lambda *a, **k: {**state(*a, **k), "deletion_pending": True})
    assert deliver(db, tmp_path, cid)[0].status == "topics_loaded"
    assert versions(db, cid) == []


def test_storage_error_rolls_back_both_and_retry_succeeds(web, db, gw, monkeypatch, tmp_path):
    cid = prepare(web, db, gw, monkeypatch)
    build = svc.build

    def interrupted(*args, **kwargs):
        build(*args, **kwargs)
        raise OperationalError("insert", {}, Exception("после записи черновика"))

    with monkeypatch.context() as patch:
        patch.setattr(svc, "build", interrupted)
        assert deliver(db, tmp_path, cid)[0].status == "topics_error"
    assert versions(db, cid) == [] and builds(db, cid) == []
    assert svc.topic_set_of(db, cid, svc.site_of(db, cid)) is None
    assert deliver(db, tmp_path, cid)[0].status == "topics_loaded"
    assert len(versions(db, cid)) == len(builds(db, cid)) == 1


def test_parallel_delivery_creates_one_draft(web, db, gw, monkeypatch, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import NullPool

    from echo_api.database import database_url

    cid = prepare(web, db, gw, monkeypatch)
    assert deliver(db, tmp_path, cid, dry_run=True)[0].status == "topics_loaded"
    slug = db.get(Client, cid).slug
    engine = create_engine(database_url(), poolclass=NullPool)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    start = Barrier(2, timeout=10)

    def run():
        start.wait()
        return import_client_topics(sessions, slug, tmp_path / "content" / slug, merge_sha="c" * 40,
                                    today=date(2026, 12, 17))[0].status

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(run) for _ in range(2)]
            assert sorted(f.result(timeout=30) for f in futures) == ["topics_loaded", "topics_unchanged"]
    finally:
        engine.dispose()
    assert len(versions(db, cid)) == len(builds(db, cid)) == 1
