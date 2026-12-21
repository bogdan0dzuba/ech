"""Подключение Threads на синтетических ответах, без внешней сети."""
from urllib.parse import parse_qs, urlsplit

from helpers import ORIGIN, sign_in
from sqlalchemy import select

from echo_api import crypto
from echo_api import threads_connection as tc
from echo_api import threads_oauth as oauth
from echo_api.models import AuditLog, Connection, Membership

PATH = "/api/connections/threads"
HEADERS = {"Origin": ORIGIN}


def configure(monkeypatch):
    monkeypatch.setenv("THREADS_APP_ID", "123")
    monkeypatch.setenv("THREADS_APP_SECRET", "synthetic-secret")


def fake_graph(monkeypatch):
    calls = []

    def exchange(app_id, secret, uri, code):
        calls.append("exchange")
        assert app_id == "123" and secret == "synthetic-secret" and code == "synthetic-code"
        return "short-token", "456"

    def graph(path, params):
        calls.append(path)
        if path == "/access_token":
            assert params["grant_type"] == "th_exchange_token"
            return 200, {"access_token": "long-token", "expires_in": 5184000}
        assert path == "/v1.0/debug_token"
        assert params["input_token"] == "long-token"
        return 200, {"data": {"is_valid": True, "type": "USER", "user_id": "456",
                              "scopes": ["threads_basic", "threads_content_publish"]}}

    monkeypatch.setattr(oauth, "exchange_code", exchange)
    monkeypatch.setattr(tc, "graph_get", graph)
    return calls


def start(web):
    response = web.post(PATH + "/start", headers=HEADERS)
    assert response.status_code == 200
    return parse_qs(urlsplit(response.json()["url"]).query)["state"][0]


def test_disabled_and_origin(web, monkeypatch):
    monkeypatch.delenv("THREADS_APP_ID", raising=False)
    monkeypatch.delenv("THREADS_APP_SECRET", raising=False)
    sign_in(web)
    assert web.get(PATH).json() == {"available": False, "connected": False,
                                    "status": "disconnected", "username": None}
    assert web.post(PATH + "/start", headers=HEADERS).status_code == 503
    assert web.post(PATH + "/start").status_code == 403
    assert web.delete(PATH).status_code == 403


def test_connect_replay_disconnect_and_storage(web, db, monkeypatch):
    configure(monkeypatch)
    calls = fake_graph(monkeypatch)
    sign_in(web)
    state = start(web)
    response = web.get(PATH + "/callback", params={"state": state, "code": "synthetic-code"})
    assert response.status_code == 303 and response.headers["location"].endswith("/settings?threads=connected")
    row = db.scalar(select(Connection).where(Connection.provider == tc.PROVIDER))
    assert row and row.provider_uid == "456" and row.refresh_token_enc is None
    assert b"long-token" not in row.access_token_enc
    assert crypto.decrypt(row.access_token_enc, row.client_id, tc.PROVIDER, "access") == "long-token"
    assert web.get(PATH).json()["status"] == "connected"
    assert web.get(PATH + "/callback", params={"state": state, "code": "synthetic-code"}).headers[
        "location"].endswith("threads=error")
    assert calls == ["exchange", "/access_token", "/v1.0/debug_token"]
    assert web.delete(PATH, headers=HEADERS).status_code == 204
    db.refresh(row)
    assert row.status == "revoked" and row.access_token_enc is None
    assert web.get(PATH).json()["status"] == "disconnected"
    logs = db.scalars(select(AuditLog).where(AuditLog.action.like("threads.%")).order_by(AuditLog.id)).all()
    assert [entry.action for entry in logs] == ["threads.connect", "threads.disconnect"]
    assert all(entry.detail == {} for entry in logs)


def test_missing_permission_preserves_previous_connection(web, db, monkeypatch):
    configure(monkeypatch)
    fake_graph(monkeypatch)
    sign_in(web)
    state = start(web)
    assert web.get(PATH + "/callback", params={"state": state, "code": "synthetic-code"}).headers[
        "location"].endswith("threads=connected")
    monkeypatch.setattr(tc, "graph_get", lambda path, params: (
        (200, {"access_token": "replacement", "expires_in": 100}) if path == "/access_token" else
        (200, {"data": {"is_valid": True, "type": "USER", "user_id": "456", "scopes": ["threads_basic"]}})
    ))
    state = start(web)
    assert web.get(PATH + "/callback", params={"state": state, "code": "synthetic-code"}).headers[
        "location"].endswith("threads=error")
    row = db.scalar(select(Connection).where(Connection.provider == tc.PROVIDER))
    assert crypto.decrypt(row.access_token_enc, row.client_id, tc.PROVIDER, "access") == "long-token"


def test_member_cannot_start_disconnect_or_finish(web, db, monkeypatch):

    configure(monkeypatch)
    calls = fake_graph(monkeypatch)
    sign_in(web)
    state = start(web)
    membership = db.scalar(select(Membership))
    membership.role = "member"
    db.commit()
    assert web.get(PATH).status_code == 403
    assert web.post(PATH + "/start", headers=HEADERS).status_code == 403
    assert web.delete(PATH, headers=HEADERS).status_code == 403
    assert web.get(PATH + "/callback", params={"state": state, "code": "synthetic-code"}).headers[
        "location"].endswith("threads=error")
    assert not calls


def test_threads_is_checked_for_backup_but_not_analytics(web, db):
    from echo_api import backup_check, metric_days
    from echo_api.database import session_factory

    sign_in(web)
    member = db.scalar(select(Membership))
    for row in db.scalars(select(Connection).where(Connection.client_id == member.client_id)):
        db.delete(row)
    db.commit()
    tc.save(db, member.client_id, member.user_id, "456", "long-token", 3600)
    assert member.client_id not in metric_days.due_clients(session_factory())
    with session_factory()() as backup:
        counts = backup_check.check(backup)
        backup.rollback()
    assert counts["threads"] == (1, 0)


def test_disconnect_invalidates_pending_and_inflight_callback(web, db, monkeypatch):
    configure(monkeypatch)
    fake_graph(monkeypatch)
    sign_in(web)
    state = start(web)
    assert web.delete(PATH, headers=HEADERS).status_code == 204
    assert web.get(PATH + "/callback", params={"state": state, "code": "synthetic-code"}).headers[
        "location"].endswith("threads=error")
    state = start(web)

    def exchange(*args):
        assert web.delete(PATH, headers=HEADERS).status_code == 204
        return "short-token", "456"

    monkeypatch.setattr(oauth, "exchange_code", exchange)
    assert web.get(PATH + "/callback", params={"state": state, "code": "synthetic-code"}).headers[
        "location"].endswith("threads=error")
    assert web.get(PATH).json()["status"] == "disconnected"


def test_deletion_blocks_start_and_save(web, db, monkeypatch):
    from echo_api.models import DeletionRequest

    configure(monkeypatch)
    fake_graph(monkeypatch)
    sign_in(web)
    state = start(web)
    member = db.scalar(select(Membership))
    db.add(DeletionRequest(client_id=member.client_id, client_ref=str(member.client_id), status="new"))
    db.commit()
    assert web.post(PATH + "/start", headers=HEADERS).status_code == 409
    assert web.get(PATH + "/callback", params={"state": state, "code": "synthetic-code"}).headers[
        "location"].endswith("threads=error")
    assert web.delete(PATH, headers=HEADERS).status_code == 204


def test_support_cannot_finish(web, monkeypatch):
    from echo_api import support

    configure(monkeypatch)
    calls = fake_graph(monkeypatch)
    sign_in(web)
    state = start(web)
    monkeypatch.setattr(support, "active", lambda *args: object())
    response = web.get(PATH + "/callback", params={"state": state, "code": "synthetic-code"})
    assert response.status_code == 403
    assert response.json()["error"] == "support_forbidden"
    assert not calls
