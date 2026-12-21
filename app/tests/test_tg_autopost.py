# ruff: noqa: F811
"""Разрешение автопубликации Telegram привязано к подключению и сайту."""
from helpers import sign_in
from sqlalchemy import select
from test_tg_channel import URL, H, bot, connect, row  # noqa: F401

from echo_api.models import AuditLog, Site

AUTO = URL + "/autopost"


def toggle(web, version, enabled):
    return web.put(AUTO, headers=H, json={"enabled": enabled, "connection_version": version})


def test_autopost_requires_site_and_current_connection(web, db, bot):
    sign_in(web)
    state = connect(web).json()
    assert not state["autopost_enabled"]
    version = state["connection_version"]
    assert toggle(web, version, True).json()["error"] == "site_missing"
    cid = row(db).client_id
    site = Site(client_id=cid, url="https://example.org")
    db.add(site)
    db.commit()
    response = toggle(web, version, True)
    assert response.status_code == 200 and response.json()["autopost_enabled"]
    db.expire_all()
    stored = row(db)
    assert stored.autopost_since and stored.autopost_site_url == site.url
    assert toggle(web, version, False).json()["error"] == "connection_changed"
    version = response.json()["connection_version"]
    assert toggle(web, version, True).json()["connection_version"] == version
    site.url = "https://other.example"
    db.commit()
    assert toggle(web, version, True).json()["error"] == "site_changed"
    response = toggle(web, version, False)
    assert not response.json()["autopost_enabled"]
    db.expire_all()
    assert row(db).autopost_site_url is None and row(db).autopost_since is None
    assert len(db.scalars(select(AuditLog).where(AuditLog.action == "tg.autopost")).all()) == 2


def test_revoke_and_reconnect_clear_autopost(web, db, bot):
    from test_tg_channel import unlimit

    sign_in(web)
    state = connect(web).json()
    db.add(Site(client_id=row(db).client_id, url="https://example.org"))
    db.commit()
    state = toggle(web, state["connection_version"], True).json()
    unlimit(db)
    new = connect(web).json()
    assert not new["autopost_enabled"]
    assert toggle(web, state["connection_version"], True).status_code == 409
    assert web.delete(URL, headers=H).status_code == 200
    db.expire_all()
    assert row(db).autopost_since is None and row(db).autopost_site_url is None


def test_autopost_requires_login_and_strict_body(web, bot):
    assert toggle(web, "x", True).status_code == 401
    sign_in(web)
    assert toggle(web, "x", "true").status_code == 422


def test_autopost_owner_only_and_disable_when_access_lost(web, db, bot, gw):
    from fastapi.testclient import TestClient

    from echo_api import tg_channel as tg
    from echo_api import yandex_oauth as y
    from echo_api.main import app
    from echo_api.models import AppUser, Membership

    sign_in(web)
    state = connect(web).json()
    cid = row(db).client_id
    db.add(Site(client_id=cid, url="https://example.org"))
    user = AppUser(yandex_uid="3003", yandex_login="olga", display_name="Ольга")
    db.add(user)
    db.flush()
    db.add(Membership(user_id=user.id, client_id=cid, role="member"))
    db.commit()
    gw.info = y.YandexUser("3003", "olga", "Ольга")
    member = TestClient(app, follow_redirects=False)
    sign_in(member)
    assert toggle(member, state["connection_version"], True).status_code == 403
    state = toggle(web, state["connection_version"], True).json()
    assert tg.mark_problem(db, cid, row(db).chat_id, "bot_removed")
    state = web.get(URL).json()
    assert not state["autopost_enabled"]
    assert toggle(web, state["connection_version"], False).status_code == 200
    db.expire_all()
    assert row(db).autopost_since is None


def test_switching_site_does_not_transfer_permission(web, db, bot):
    sign_in(web)
    state = connect(web).json()
    db.add(Site(client_id=row(db).client_id, url="https://example.org"))
    db.commit()
    assert toggle(web, state["connection_version"], True).json()["autopost_enabled"]
    assert web.put("/api/site", json={"url": "other.example", "engine": "wordpress"}, headers=H).status_code == 200
    assert not web.get(URL).json()["autopost_enabled"]
