"""Вход и выбор сообщества в отдельной базе, все ответы VK синтетические."""
from urllib.parse import parse_qs, urlsplit

import pytest
from helpers import ORIGIN, sign_in
from sqlalchemy import select

from echo_api import backup_check, crypto
from echo_api import vk_access as vk
from echo_api.models import AuditLog, Connection, Membership

PATH = "/api/connections/vk"
H = {"Origin": ORIGIN}
TOKEN = "synthetic-vk-access"


@pytest.fixture
def mock_vk(monkeypatch):
    monkeypatch.setenv("ECHO_VK_APP_ID", "42")
    calls = []

    def fake(url, data):
        calls.append(url)
        if url == "https://id.vk.com/oauth2/auth":
            assert data["device_id"] == "device"
            assert data["code"] == "fake-code"
            assert data["code_verifier"] not in data["state"]
            return {"access_token": TOKEN, "expires_in": 3600, "state": data["state"], "user_id": 12}
        assert data["access_token"] == TOKEN
        record = {"id": 55, "admin_level": 3, "name": "Тест"}
        if url.endswith("groups.get"):
            return {"response": {"count": 1, "items": [record]}}
        if url.endswith("groups.getById"):
            return {"response": {"groups": [record]}}
        assert url.endswith("account.getAppPermissions")
        return {"response": 8192}

    monkeypatch.setattr(vk, "_post", fake)
    return calls


def begin(web):
    response = web.post(PATH + "/start", headers=H)
    assert response.status_code == 200
    url = urlsplit(response.json()["url"])
    assert url.hostname == "id.vk.com" and url.path == "/authorize"
    query = parse_qs(url.query)
    assert query["code_challenge_method"] == ["S256"]
    assert "code_verifier" not in query
    return {"state": query["state"][0], "code": "fake-code", "device_id": "device"}


def test_lifecycle(web, db, mock_vk):
    sign_in(web)
    params = begin(web)
    cookie = web.cookies.get(vk.COOKIE)
    callback = web.get(vk.CALLBACK, params=params)
    assert callback.status_code == 303 and callback.headers["location"].endswith("?vk=connected")
    assert callback.headers["referrer-policy"] == "no-referrer"
    assert web.get(PATH).json()["status"] == "choose_group"
    web.cookies.set(vk.COOKIE, cookie, path=vk.CALLBACK)
    assert web.get(vk.CALLBACK, params=params).headers["location"].endswith("?vk=error")
    assert len(mock_vk) == 1
    assert web.post(PATH + "/groups", headers=H).json() == {"groups": [{"id": 55, "name": "Тест"}]}
    assert web.put(PATH + "/group", headers=H, json={"group_id": True}).status_code == 422
    assert web.put(PATH + "/group", headers=H, json={"group_id": 56}).status_code == 403
    assert web.put(PATH + "/group", headers=H, json={"group_id": 55}).json() == {
        "available": True, "group_id": 55, "status": "connected", "can_publish": False,
    }
    row = db.scalar(select(Connection).where(Connection.provider == "vk_wall"))
    assert row.provider_uid == "55" and TOKEN.encode() not in row.access_token_enc
    assert crypto.decrypt(row.access_token_enc, row.client_id, "vk_wall", "access") == TOKEN
    assert backup_check.check(db)["vk_wall"] == (1, 0)
    assert TOKEN not in web.get(PATH).text
    assert all(TOKEN not in str(log.detail) for log in db.scalars(select(AuditLog)))
    assert web.delete(PATH, headers=H).status_code == 204
    db.refresh(row)
    assert row.access_token_enc is None and not row.provider_uid
    assert web.post(PATH + "/groups", headers=H).status_code == 409
    assert web.get(PATH).json()["status"] == "disconnected"


@pytest.mark.parametrize("field", ["state", "device_id", "code", "error"])
def test_refuse_incomplete_or_cancelled(web, mock_vk, field):
    sign_in(web)
    params = begin(web)
    if field == "error":
        params[field] = "denied"
    else:
        del params[field]
    assert web.get(vk.CALLBACK, params=params).headers["location"].endswith("?vk=error")
    assert not mock_vk
    assert web.get(PATH).json()["status"] == "disconnected"


def test_role_lost(web, db, mock_vk):
    sign_in(web)
    params = begin(web)
    db.scalar(select(Membership)).role = "member"
    db.commit()
    assert web.get(vk.CALLBACK, params=params).headers["location"].endswith("?vk=error")
    assert web.post(PATH + "/start", headers=H).status_code == 403
    assert not mock_vk


def test_disabled_and_origin(web, monkeypatch):
    sign_in(web)
    monkeypatch.delenv("ECHO_VK_APP_ID", raising=False)
    assert web.get(PATH).json()["available"] is False
    assert web.post(PATH + "/start", headers=H).status_code == 503
    assert web.post(PATH + "/start").status_code == 403


def test_wrong_exchange_state(monkeypatch):
    monkeypatch.setattr(vk, "_post", lambda *_: {
        "access_token": TOKEN, "user_id": 1, "expires_in": 5, "state": "changed"})
    with pytest.raises(vk.VkError):
        vk.exchange(("123", "https://example.org"), "expected", "code", "device", "proof")


def test_wall_permission_refused(web, mock_vk, monkeypatch):
    sign_in(web)
    web.get(vk.CALLBACK, params=begin(web))
    original = vk._post
    monkeypatch.setattr(vk, "_post", lambda url, data:
                        {"response": 0} if "Permissions" in url else original(url, data))
    assert web.put(PATH + "/group", json={"group_id": 55}, headers=H).status_code == 403
    assert web.get(PATH).json()["group_id"] is None


@pytest.mark.parametrize("previous", [True, False])
def test_disconnect_invalidates_pending_callback(web, mock_vk, previous):
    sign_in(web)
    if previous:
        web.get(vk.CALLBACK, params=begin(web))
    params = begin(web)
    cookie = web.cookies.get(vk.COOKIE)
    assert web.delete(PATH, headers=H).status_code == 204
    web.cookies.set(vk.COOKIE, cookie, path=vk.CALLBACK)
    assert web.get(vk.CALLBACK, params=params).headers["location"].endswith("?vk=error")
    assert web.get(PATH).json()["status"] == "disconnected"
    assert len(mock_vk) == int(previous)
    # Действительно новый вход остается доступен.
    web.cookies.delete(vk.COOKIE)
    assert web.get(vk.CALLBACK, params=begin(web)).headers["location"].endswith("?vk=connected")
