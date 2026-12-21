"""Синтетическая проверка допуска после выгрузки (Issue #1111)."""
from sqlalchemy import text

from echo_api import content_admission, strategy_service
from test_strategy_generation_input import ready


def test_hold_blocks_old_export_and_resume_restores_access(web, db, gw, monkeypatch):
    _, cid = ready(web, db, gw, monkeypatch)
    from echo_api.models import Client
    client = db.get(Client, cid)
    slug = client.slug
    sha = strategy_service.approved_plan(db, cid)["plan_sha"]
    assert content_admission.check(db, slug, sha) == "ok"
    db.execute(text("UPDATE client SET status = 'suspended' WHERE id = :id"), {"id": cid})
    db.commit()
    assert content_admission.check(db, slug, sha) == "service_hold"
    db.execute(text("UPDATE client SET status = 'active' WHERE id = :id"), {"id": cid})
    db.commit()
    assert content_admission.check(db, slug, sha) == "ok"
    assert content_admission.check(db, slug, "0" * 64) == "stale_plan"


def test_unknown_client_and_invalid_input_are_denied(db):
    assert content_admission.check(db, "missing-client", "0" * 64) == "no_client"
    assert content_admission.check(db, "../client", "0" * 64) == "invalid"
    assert content_admission.check(db, "missing-client", "") == "invalid"
