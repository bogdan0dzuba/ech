"""«Мои сайты»: остановка подготовки на настоящем расчете хода работы, без подмены client_progress.build."""
import pytest
from sqlalchemy import select
from test_sites_overview import LONG, NONE
from test_strategy_next import auto, cycle, deliver, prepare, versions  # noqa: F401

from echo_api import client_slug, content_input
from echo_api import sites_overview as so
from echo_api import strategy_service as svc
from echo_api.models import AppUser, Brief, Client, Membership


@pytest.fixture(autouse=True)
def rest_is_ready(monkeypatch):
    monkeypatch.setattr(so.pc, "states", lambda _db, ids, *_: dict.fromkeys(ids, "connected"))
    monkeypatch.setattr(so.stage_mod, "next_action", lambda *_: NONE)
    monkeypatch.setattr(so.client_overview, "plans", lambda _db, ids: dict.fromkeys(ids, LONG))
    monkeypatch.setattr(so, "_brief", lambda *_: None)


def next_of(db, cid, role="owner"):
    db.expire_all()
    member = db.scalar(select(Membership).where(Membership.client_id == cid))
    member.role = role
    user = db.get(AppUser, member.user_id)
    user.platform_role = "admin"
    db.commit()
    [row] = [r for r in so.build(db, user) if r["id"] == str(cid)]
    return {k: row["next"][k] for k in ("code", "who", "reason") if k in row["next"]}


def doubt(db, row):
    """Одна тема вне плана получает «нужна проверка» без решения."""
    month = row.result["month_plan"]["topics"]
    topics = [dict(t) for t in row.result["topics"]]
    spare = next(t for t in topics if t["key"] not in month)
    spare["decision"] = spare["rule_decision"] = "check"
    row.result = {**row.result, "topics": topics}
    db.commit()


def strategy_code(db, cid):
    client = db.get(Client, cid)
    [s] = [s for s in so.client_progress.build(db, client)["steps"] if s["key"] == "strategy"]
    return s["state"], s["code"]


def test_approved_plan_is_not_a_stop(auto, db):  # noqa: F811
    cid, row = auto
    assert next_of(db, cid)["code"] == "preparing"
    doubt(db, row)
    assert strategy_code(db, cid) == ("blocked", "review_review_left")
    assert next_of(db, cid)["code"] == "preparing"
    content_input.build(db, {})  # план уходит авторам
    db.commit()
    assert next_of(db, cid)["code"] == "preparing"


def test_plan_waiting_for_approval_goes_first(web, db, gw, monkeypatch, tmp_path):
    cid = prepare(web, db, gw, monkeypatch, auto=False)
    deliver(db, tmp_path, cid)
    doubt(db, versions(db, cid)[-1])
    assert svc.approved_plan(db, cid)["status"] != "ok"
    assert next_of(db, cid) == {"code": "approve_plan", "who": "me"}


def test_topics_without_plan_wait_for_the_team(auto, db):  # noqa: F811
    cid, row = auto
    row.approved_at = row.approved_sha = None
    doubt(db, row)
    assert next_of(db, cid) == {"code": "prepare_stuck", "who": "team", "reason": "topics"}


def test_unread_pages_are_checked_by_the_owner(auto, db, monkeypatch):  # noqa: F811
    cid, row = auto
    db.delete(row)
    db.commit()
    monkeypatch.setattr(svc, "pages_state", lambda *_: "unread")
    monkeypatch.setattr(so.client_progress.strategy_steps.strategy_next, "missing", lambda *_: "pages")
    assert next_of(db, cid) == {"code": "prepare_stuck", "who": "me", "reason": "pages"}
    assert next_of(db, cid, "member") == {"code": "prepare_stuck", "who": "client", "reason": "pages"}
    monkeypatch.setattr(svc, "pages_state", lambda *_: "reading")
    assert next_of(db, cid)["code"] == "preparing"


def test_folder_without_a_name_is_seen_before_topics(web, db, gw, monkeypatch):
    cid = prepare(web, db, gw, monkeypatch)
    assert db.get(Brief, cid) is not None and next_of(db, cid)["code"] == "preparing"
    monkeypatch.setattr(client_slug, "needs_manual", lambda *_: True)
    assert next_of(db, cid) == {"code": "prepare_stuck", "who": "team", "reason": "folder"}


def test_approved_plan_that_cannot_leave_is_a_stop(auto, db, monkeypatch):  # noqa: F811
    cid, row = auto
    doubt(db, row)
    monkeypatch.setattr(client_slug, "needs_manual", lambda *_: True)
    assert next_of(db, cid) == {"code": "prepare_stuck", "who": "team", "reason": "folder"}
