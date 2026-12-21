"""Синтетическая проверка допуска после выгрузки (Issue #1111)."""
from sqlalchemy import text
from test_content_input import give_ymyl
from test_strategy_generation_input import ready

from echo_api import content_admission, strategy_service


def test_hold_blocks_old_export_and_resume_restores_access(web, db, gw, monkeypatch):
    _, cid = ready(web, db, gw, monkeypatch)
    give_ymyl(db, cid)
    from echo_api.models import Client
    client = db.get(Client, cid)
    slug = client.slug
    plan = strategy_service.approved_plan(db, cid)
    sha = plan["plan_sha"]
    keys = [plan["topics"][0]["key"]]
    assert content_admission.check(db, slug, sha, keys) == "ok"
    db.execute(text("UPDATE client SET status = 'suspended' WHERE id = :id"), {"id": cid})
    db.commit()
    assert content_admission.check(db, slug, sha, keys) == "service_hold"
    db.execute(text("UPDATE client SET status = 'active' WHERE id = :id"), {"id": cid})
    db.commit()
    assert content_admission.check(db, slug, sha, keys) == "ok"
    assert content_admission.check(db, slug, "0" * 64, keys) == "stale_plan"
    assert content_admission.check(db, slug, sha, ["foreign-topic"]) == "no_topic"


def test_unknown_client_and_invalid_input_are_denied(db):
    assert content_admission.check(db, "missing-client", "0" * 64, ["topic"]) == "no_client"
    assert content_admission.check(db, "../client", "0" * 64, ["topic"]) == "invalid"
    assert content_admission.check(db, "missing-client", "", ["topic"]) == "invalid"
    assert content_admission.check(db, "missing-client", "0" * 64, []) == "invalid"


def test_missing_ymyl_and_revoked_brief_block_old_plan(web, db, gw, monkeypatch):
    _, cid = ready(web, db, gw, monkeypatch)
    from echo_api.models import Brief, Client
    slug = db.get(Client, cid).slug
    plan = strategy_service.approved_plan(db, cid)
    keys = [plan["topics"][0]["key"]]
    assert content_admission.check(db, slug, plan["plan_sha"], keys) == "no_ymyl"
    give_ymyl(db, cid)
    assert content_admission.check(db, slug, plan["plan_sha"], keys) == "ok"
    brief = db.get(Brief, cid)
    brief.approved_sha = None
    db.commit()
    assert content_admission.check(db, slug, plan["plan_sha"], keys) == "no_brief"


def test_changed_brief_invalidates_old_plan_even_after_approval(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    give_ymyl(db, cid)
    from helpers import ORIGIN

    from echo_api.models import Client
    slug = db.get(Client, cid).slug
    plan = strategy_service.approved_plan(db, cid)
    keys = [plan["topics"][0]["key"]]
    assert content_admission.check(db, slug, plan["plan_sha"], keys) == "ok"
    response = web.put("/api/brief", json={"data": {"company": "Другая компания"}},
                       headers={"Origin": ORIGIN})
    assert response.status_code == 200
    assert content_admission.check(db, slug, plan["plan_sha"], keys) == "no_brief"
    url = "/api/admin/clients/%s/brief-public" % cid
    sha = boss.get(url).json()["full_sha"]
    assert boss.post(url + "/approve", json={"sha": sha}, headers={"Origin": ORIGIN}).status_code == 200
    assert content_admission.check(db, slug, plan["plan_sha"], keys) == "no_plan"
