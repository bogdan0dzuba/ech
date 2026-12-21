"""Согласия VK и Threads на синтетических данных PostgreSQL."""
from datetime import UTC, datetime, timedelta

import pytest
from helpers import ORIGIN, sign_in
from sqlalchemy import select
from test_publisher import make_client, make_user, new_article, variant

from echo_api import social_autopost as social
from echo_api.models import Client, Connection, Membership, Site, SocialAutopost

T = datetime(2026, 12, 10, 9, tzinfo=UTC)
H = {"Origin": ORIGIN}


def connect(db, cid, channel):
    if not db.scalar(select(Membership.user_id).where(Membership.client_id == cid)):
        user = make_user(db, uid=str(cid))
        db.add(Membership(client_id=cid, user_id=user, role="owner"))
        db.commit()
    row = Connection(client_id=cid, provider=social.PROVIDERS[channel], provider_uid="123",
                     scopes="wall" if channel == "vk" else "threads_basic threads_content_publish",
                     access_token_enc=b"synthetic", expires_at=T + timedelta(days=1000),
                     status="active", updated_at=T)
    db.add(row)
    db.commit()
    return row


def owner_id(db, cid):
    return db.scalar(select(Membership.user_id).where(Membership.client_id == cid))


def enable(db, cid, channel, stamp=T):
    state = social.view(db, cid, channel, stamp)
    return social.set_consent(db, cid, owner_id(db, cid), channel, True,
                              state["consent_version"], state["target"], stamp)


@pytest.mark.parametrize("channel", ["vk", "threads"])
def test_gate_consent_time_and_connection_version(db, monkeypatch, channel):
    cid = make_client(db)
    row = connect(db, cid, channel)
    monkeypatch.delenv(social.FLAGS[channel], raising=False)
    state = social.view(db, cid, channel, T)
    assert state["target"] == channel + ":123" and not state["available"] and not state["enabled"]
    with pytest.raises(social.ConsentError, match="auto_unavailable"):
        enable(db, cid, channel)
    monkeypatch.setenv(social.FLAGS[channel], "1")
    assert enable(db, cid, channel)["enabled"]
    assert social.permitted_target(db, cid, channel, T, T) is None
    assert social.permitted_target(db, cid, channel, T + timedelta(seconds=1), T) == channel + ":123"
    old_version = social.view(db, cid, channel, T)["consent_version"]
    row.updated_at = T + timedelta(seconds=2)
    db.commit()
    assert not social.view(db, cid, channel, T)["enabled"]
    assert social.permitted_target(db, cid, channel, T + timedelta(seconds=3), T) is None
    with pytest.raises(social.ConsentError, match="consent_version_changed"):
        social.set_consent(db, cid, owner_id(db, cid), channel, True, old_version, channel + ":123", T)


def test_site_change_and_return_does_not_restore_consent(db, monkeypatch):
    cid = make_client(db)
    connect(db, cid, "vk")
    monkeypatch.setenv("ECHO_VK_AUTOPOST", "1")
    old_version = enable(db, cid, "vk")["consent_version"]
    site = db.scalar(select(Site).where(Site.client_id == cid))
    original = site.url
    site.url = "https://other.example"
    db.commit()
    site.url = original
    db.commit()
    assert db.get(SocialAutopost, (cid, "vk")) is None
    assert not social.view(db, cid, "vk", T)["enabled"]
    with pytest.raises(social.ConsentError, match="consent_version_changed"):
        social.set_consent(db, cid, owner_id(db, cid), "vk", True, old_version, "vk:123", T)


def test_token_change_with_same_timestamp_clears_consent(db, monkeypatch):
    cid = make_client(db)
    row = connect(db, cid, "threads")
    monkeypatch.setenv("ECHO_THREADS_AUTOPOST", "1")
    old_version = enable(db, cid, "threads")["consent_version"]
    row.access_token_enc = b"replacement"
    db.commit()
    assert db.get(SocialAutopost, (cid, "threads")) is None
    with pytest.raises(social.ConsentError, match="consent_version_changed"):
        social.set_consent(db, cid, owner_id(db, cid), "threads", True, old_version, "threads:123", T)


def test_expiry_scopes_hold_and_target_checked(db, monkeypatch):
    cid = make_client(db)
    row = connect(db, cid, "threads")
    monkeypatch.setenv("ECHO_THREADS_AUTOPOST", "1")
    state = social.view(db, cid, "threads", T)
    with pytest.raises(social.ConsentError, match="target_changed"):
        social.set_consent(db, cid, owner_id(db, cid), "threads", True, state["consent_version"], "threads:999", T)
    enable(db, cid, "threads")
    row.scopes = "threads_basic"
    db.commit()
    assert not social.view(db, cid, "threads", T)["available"]
    row.scopes = "threads_basic threads_content_publish"
    row.expires_at = T
    db.commit()
    assert not social.view(db, cid, "threads", T)["available"]
    row.expires_at = T + timedelta(days=1)
    db.get(Client, cid).status = "suspended"
    db.commit()
    assert not social.view(db, cid, "threads", T)["available"]
    assert social.permitted_target(db, cid, "threads", T + timedelta(seconds=1), T) is None


def test_api_owner_origin_and_versions(web, db, monkeypatch):
    sign_in(web)
    cid = db.scalar(select(Client.id))
    db.add(Site(client_id=cid, url="https://kuhni.ru", engine="wordpress"))
    db.commit()
    connect(db, cid, "vk")
    monkeypatch.setenv("ECHO_VK_AUTOPOST", "1")
    path = "/api/connections/vk/autopost"
    state = web.get(path).json()
    assert state["available"] and not state["enabled"]
    body = {"enabled": True, "target": state["target"], "consent_version": state["consent_version"]}
    assert web.put(path, json=body).status_code == 403
    assert web.put(path, json={**body, "target": "vk:999"}, headers=H).status_code == 409
    assert web.put(path, json={**body, "enabled": "true"}, headers=H).status_code == 422
    assert web.put(path, json=body, headers=H).json()["enabled"]
    assert not web.put(path, json={**body, "enabled": False}, headers=H).json()["enabled"]
    member = db.scalar(select(Membership).where(Membership.client_id == cid))
    member.role = "member"
    db.commit()
    with pytest.raises(social.ConsentError, match="owner_only"):
        social.set_consent(db, cid, member.user_id, "vk", True, state["consent_version"], state["target"], T)
    db.rollback()
    assert web.get(path).status_code == 403
    assert web.put(path, json=body, headers=H).status_code == 403


def test_candidate_filter_respects_consent_time_and_target(db, monkeypatch):
    cid = make_client(db)
    connect(db, cid, "vk")
    monkeypatch.setenv("ECHO_VK_AUTOPOST", "1")
    aid = new_article(db, cid, variants=[variant("vk")])
    from echo_api.models import Article, Publication

    art = db.get(Article, aid)
    enable(db, cid, "vk", art.created_at + timedelta(seconds=1))
    stmt = select(Article.id).join(Publication, Publication.article_id == Article.id).where(
        social.candidate_filter("vk", T))
    assert not db.scalars(stmt).all()
    art.created_at += timedelta(seconds=2)
    db.commit()
    assert db.scalars(stmt).all()
