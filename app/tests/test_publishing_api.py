"""API публикаций кабинета /api/publishing: состояние, пауза, предел. Изоляция клиентов, роли, журнал."""
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from helpers import sign_in
from notify_support import HEADERS, client_of, web_user
from sqlalchemy import select, text

from echo_api.main import app
from echo_api.models import AuditLog
from echo_api.publishing import content as c

URL = "/api/publishing"


@pytest.fixture
def owner(web, gw, db):
    sign_in(web)
    return web, client_of(db, "ivan")


def actions(db, client):
    db.expire_all()
    return [a.action for a in db.scalars(select(AuditLog).where(AuditLog.client_id == client.id).order_by(AuditLog.id))]


def test_requires_login(owner):
    anon = TestClient(app)
    assert anon.get(URL).status_code == 401
    assert anon.post(f"{URL}/pause", json={"reason": "x"}, headers=HEADERS).status_code == 401
    assert anon.post(f"{URL}/resume", headers=HEADERS).status_code == 401


def test_state_has_no_invented_data(owner):
    web, _ = owner
    d = web.get(URL).json()
    assert d["paused"] is None and d["channels"] == []
    assert d["limits"] == {"site_per_day": 2, "channel_per_day": 2}  # канал не реже сайта (решение 1286)


def test_zero_channel_limit_is_shown_as_is(owner, db):
    web, client = owner
    client.channel_daily_limit = 0
    db.commit()
    assert web.get(URL).json()["limits"] == {"site_per_day": 2, "channel_per_day": 0}


def test_pause_resume_and_audit(owner, db):
    web, client = owner
    r = web.post(f"{URL}/pause", json={"reason": "  Идет   ремонт сайта "}, headers=HEADERS)
    assert r.status_code == 200
    p = r.json()["paused"]
    assert p["reason"] == "Идет ремонт сайта" and p["by"] == "client" and p["at"]
    assert web.post(f"{URL}/pause", json={"reason": "еще"}, headers=HEADERS).json() == {"error": "already_paused"}
    r = web.post(f"{URL}/resume", headers=HEADERS)
    assert r.status_code == 200 and r.json()["paused"] is None
    assert web.post(f"{URL}/resume", headers=HEADERS).json() == {"error": "not_paused"}
    assert actions(db, client) == ["publishing_paused", "publishing_resumed"]


def test_pause_validation(owner):
    web, _ = owner
    raw = {"Content-Type": "application/json", **HEADERS}
    for body, code in ((b'{"reason":"   "}', "reason_required"), ('{"reason":"%s"}' % ("я" * 501), "reason_too_long"),
                       (b'{"reason":"\\ud800"}', "invalid_reason"), (b'{"reason":"a\\u0000b"}', "invalid_reason")):
        content = body if isinstance(body, bytes) else body.encode()
        r = web.post(f"{URL}/pause", content=content, headers=raw)
        assert (r.status_code, r.json()) == (400, {"error": code})
    assert web.get(URL).json()["paused"] is None


def test_member_reads_but_cannot_change(owner, db):
    web, _ = owner
    db.execute(text("UPDATE membership SET role = 'member'"))
    db.commit()
    assert web.get(URL).status_code == 200
    for r in (web.post(f"{URL}/pause", json={"reason": "x"}, headers=HEADERS), web.post(f"{URL}/resume", headers=HEADERS)):
        assert r.status_code == 403


def test_admin_pause_is_not_lifted_by_client(owner, db):
    web, client = owner
    c.set_pause(db, client.id, user_id=None, role="admin", reason="проверка", now=datetime(2026, 12, 10, tzinfo=UTC))
    db.commit()
    assert web.get(URL).json()["paused"]["by"] == "admin"
    assert web.post(f"{URL}/resume", headers=HEADERS).json() == {"error": "paused_by_admin"}
    assert web.get(URL).json()["paused"] is not None


def test_other_client_not_affected(owner, gw):
    web, _ = owner
    other = web_user(gw, "2002", "petr")
    web.post(f"{URL}/pause", json={"reason": "тест"}, headers=HEADERS)
    assert other.get(URL).json()["paused"] is None


def test_limit_shows_tariff_pace(owner, db):
    """Решение 959: у клиента с тарифом до 31 статьи в месяц кабинет видит предел 1 в сутки, а не site_daily_limit."""
    from echo_api import service_package as sp
    from echo_api.models import ServicePackage
    web, client = owner
    db.add(ServicePackage(client_id=client.id, plan_title="Т", articles_per_month=30, term_months=1,
                          started_on=sp.today(), opening_balance=0))
    db.commit()
    assert web.get(URL).json()["limits"] == {"site_per_day": 1, "channel_per_day": 1}
