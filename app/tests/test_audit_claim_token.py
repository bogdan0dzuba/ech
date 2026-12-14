"""Одноразовый токен привязки отчета аудита к кабинету и индексы по client_id (Issue #284, решение 81)."""
import json
from datetime import UTC, datetime

import test_audit_api as base
import test_audit_cabinet as cab
from fastapi.testclient import TestClient
from notify_support import web_user
from sqlalchemy import select, text

from echo_api import audit_service
from echo_api.main import app
from echo_api.models import AuditLog, AuditReport

LANDING = base.LANDING
# фикстуры кабинета: вошедший владелец и сброс лимитов (db, web, gw приходят из conftest)
owner = cab.owner
fresh_limiters = cab.fresh_limiters
H = cab.H


def token_for(pub, key, headers=None):
    return pub.post("/public/audit/%s/claim-token" % key, headers=headers or {"Origin": LANDING})


def make_report(db):
    """Отчет посетителя лендинга и клиент публичной стороны: pub-клиент создается каждым тестом сам."""
    return cab.report(db)


def pub_client(ip="203.0.113.7"):
    return TestClient(app, client=(ip, 50000), follow_redirects=False)


def test_token_issue_claim_once(owner, db):
    web, client = owner
    row, key = make_report(db)
    r = token_for(pub_client(), key)
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) == {"token", "expires_in"} and body["expires_in"] == audit_service.CLAIM_TOKEN_TTL == 600
    token = body["token"]
    assert audit_service.KEY_RE.fullmatch(token) and token != key
    assert r.headers["cache-control"] == "no-store" and r.headers["referrer-policy"] == "no-referrer"
    db.expire_all()
    stored = db.get(AuditReport, row.id)
    assert stored.claim_token_sha256 == audit_service.key_hash(token) and token not in str(stored.claim_token_sha256)
    assert 0 < (stored.claim_token_expires_at - datetime.now(UTC)).total_seconds() <= 600
    # экран подтверждения видит отчет по токену и токен не тратит
    chk = web.post(cab.CHECK, json={"key": token}, headers=H)
    assert chk.status_code == 200 and chk.json()["already"] is False and chk.json()["report"]["domain"] == "example.ru"
    assert token not in chk.text and key not in chk.text
    again = web.post(cab.CHECK, json={"key": token}, headers=H)
    assert again.status_code == 200
    db.expire_all()
    assert db.get(AuditReport, row.id).client_id is None
    # привязка по токену
    c = cab.claim(web, token)
    assert c.status_code == 200 and c.json()["claimed"] is True and c.json()["report"]["id"] == str(row.id)
    assert token not in c.text and key not in c.text
    db.expire_all()
    done = db.get(AuditReport, row.id)
    assert done.client_id == client.id and done.claim_token_sha256 is None and done.claim_token_expires_at is None
    # повтор того же токена: токен одноразовый
    assert cab.claim(web, token).json() == {"error": "not_found"}
    assert web.post(cab.CHECK, json={"key": token}, headers=H).status_code == 404
    # ключ отчета по-прежнему работает (ручная вставка), повтор безвреден
    assert cab.claim(web, key).json()["claimed"] is False
    log = list(db.scalars(select(AuditLog).where(AuditLog.client_id == client.id)))
    assert len(log) == 1 and token not in json.dumps(log[0].detail) and token not in str(log[0].object_id)


def test_token_does_not_open_report_for_reading(owner, db):
    """Токен только для привязки: публичные чтение, PDF и заявка по токену не работают."""
    _, _ = owner
    row, key = make_report(db)
    pub = pub_client()
    token = token_for(pub, key).json()["token"]
    for path in ("", "/pdf"):
        assert pub.get("/public/audit/%s%s" % (token, path)).status_code == 404
    assert pub.post("/public/audit/%s/lead" % token, headers={"Origin": LANDING},
                    json={"contact": {"kind": "phone", "value": "+79990001122"}}).status_code == 404
    assert token_for(pub, token).status_code == 404  # токеном нельзя выпустить другой токен


def test_token_expires(owner, db):
    web, _ = owner
    row, key = make_report(db)
    token = token_for(pub_client(), key).json()["token"]
    db.execute(text("UPDATE audit_report SET claim_token_expires_at = now() - interval '1 second'"))
    db.commit()
    assert web.post(cab.CHECK, json={"key": token}, headers=H).status_code == 404
    r = cab.claim(web, token)
    assert (r.status_code, r.json()) == (404, {"error": "not_found"})
    db.expire_all()
    assert db.get(AuditReport, row.id).client_id is None
    # просроченный токен убирает очистка, ключ живой
    audit_service.housekeeping(db)
    db.expire_all()
    stored = db.get(AuditReport, row.id)
    assert stored.claim_token_sha256 is None and stored.claim_token_expires_at is None
    assert cab.claim(web, key).json()["claimed"] is True


def test_new_token_revokes_previous(owner, db):
    web, _ = owner
    _, key = make_report(db)
    pub = pub_client()
    first = token_for(pub, key).json()["token"]
    second = token_for(pub, key).json()["token"]
    assert first != second
    assert cab.claim(web, first).json() == {"error": "not_found"}
    assert cab.claim(web, second).json()["claimed"] is True


def test_foreign_client_cannot_use_token_of_claimed_report(owner, db, gw):
    web, client = owner
    row, key = make_report(db)
    cab.claim(web, key)  # отчет уже у первого клиента
    token = token_for(pub_client(), key).json()["token"]  # ключ знает и посетитель: токен выдается, но чужому не годится
    petr = web_user(gw, "2002", "petr")
    r = cab.claim(petr, token)
    unknown = cab.claim(petr, audit_service.new_key())
    assert (r.status_code, r.json()) == (404, {"error": "not_found"}) == (unknown.status_code, unknown.json())
    assert petr.post(cab.CHECK, json={"key": token}, headers=H).status_code == 404
    db.expire_all()
    stored = db.get(AuditReport, row.id)
    assert stored.client_id == client.id and stored.claim_token_sha256 is not None  # чужая попытка токен не тратит
    assert cab.claim(web, token).json()["claimed"] is False  # владелец повторяет по токену: безвредно, токен стерт
    db.expire_all()
    assert db.get(AuditReport, row.id).claim_token_sha256 is None


def test_limit_reached_keeps_token(owner, db, monkeypatch):
    web, _ = owner
    monkeypatch.setattr(audit_service, "MAX_CLAIMED", 1)
    _, k1 = make_report(db)
    row2, k2 = make_report(db)
    assert cab.claim(web, k1).status_code == 200
    token = token_for(pub_client("203.0.113.8"), k2).json()["token"]
    assert cab.claim(web, token).json() == {"error": "limit_reached"}
    db.expire_all()
    assert db.get(AuditReport, row2.id).claim_token_sha256 == audit_service.key_hash(token)  # отказ токен не тратит


def test_token_endpoint_rules(owner, db):
    _, key = make_report(db)
    pub = pub_client()
    assert token_for(pub, key, {"Origin": "https://evil.example"}).status_code == 403
    assert token_for(pub, audit_service.new_key()).status_code == 404
    assert token_for(pub, "short").status_code == 404
    assert pub.post("/public/audit/%s/claim-token" % key).status_code == 200  # без Origin (сервер, curl): как у заявки
    assert pub.get("/public/audit/%s/claim-token" % key).status_code == 405
    pre = pub.options("/public/audit/%s/claim-token" % key, headers={"Origin": LANDING,
                      "Access-Control-Request-Method": "POST"})
    assert pre.status_code == 200 and pre.headers["access-control-allow-origin"] == LANDING


def test_token_issue_is_rate_limited(owner, db):
    _, key = make_report(db)
    pub = pub_client("203.0.113.9")
    codes = [token_for(pub, key).status_code for _ in range(32)]
    assert codes[:30] == [200] * 30 and codes[30] == 429


def test_bad_token_form_is_422_bad_key(owner, db):
    web, _ = owner
    r = cab.claim(web, "x" * 42)
    assert (r.status_code, r.json()) == (422, {"error": "bad_key"})


def test_token_and_key_are_indistinguishable_in_responses(owner, db):
    """Неизвестный токен, просроченный токен и неизвестный ключ отвечают одинаково."""
    web, _ = owner
    _, key = make_report(db)
    token = token_for(pub_client(), key).json()["token"]
    db.execute(text("UPDATE audit_report SET claim_token_expires_at = now() - interval '1 minute'"))
    db.commit()
    answers = {(r.status_code, json.dumps(r.json())) for r in (
        cab.claim(web, token), cab.claim(web, audit_service.new_key()))}
    assert answers == {(404, '{"error": "not_found"}')}


def test_client_index_exists(db):
    idx = {r[0]: r[1] for r in db.execute(text(
        "SELECT indexname, indexdef FROM pg_indexes WHERE tablename = 'audit_report'"))}
    assert "client_id" in idx.get("ix_audit_report_client", "") and "WHERE" in idx["ix_audit_report_client"]
    assert "UNIQUE" in idx.get("uq_audit_report_claim_token", "") and "claim_token_sha256" in idx["uq_audit_report_claim_token"]
    # счетчик предела и список клиента: планировщик может взять индекс (на пустой таблице вынуждаем enable_seqscan=off)
    db.execute(text("SET LOCAL enable_seqscan = off"))
    plan = " ".join(r[0] for r in db.execute(text(
        "EXPLAIN SELECT count(*) FROM audit_report WHERE client_id = '00000000-0000-0000-0000-000000000001'")))
    db.rollback()
    assert "ix_audit_report_client" in plan, plan


def test_cleanup_helper_only_touches_expired(owner, db):
    _, key1 = make_report(db)
    row2, key2 = make_report(db)
    t1 = token_for(pub_client("203.0.113.10"), key1).json()["token"]
    token_for(pub_client("203.0.113.11"), key2)
    db.execute(text("UPDATE audit_report SET claim_token_expires_at = now() - interval '1 second' "
                    "WHERE id <> :id"), {"id": row2.id})
    db.commit()
    audit_service.housekeeping(db)
    left = db.scalars(select(AuditReport.claim_token_sha256).where(AuditReport.claim_token_sha256.is_not(None))).all()
    assert len(left) == 1 and left != [audit_service.key_hash(t1)]


def test_claim_by_key_keeps_token_and_tab_still_works(owner, db):
    """Отчет привязан ключом, а вкладка с лендинга открыта токеном: она не должна показывать «не найден»."""
    web, _ = owner
    row, key = make_report(db)
    token = token_for(pub_client(), key).json()["token"]
    assert cab.claim(web, key).json()["claimed"] is True
    chk = web.post(cab.CHECK, json={"key": token}, headers=H)
    assert chk.status_code == 200 and chk.json()["already"] is True
    again = cab.claim(web, token)
    assert again.status_code == 200 and again.json()["claimed"] is False
    db.expire_all()
    assert db.get(AuditReport, row.id).claim_token_sha256 is None  # повтор тем же клиентом токен тратит
