"""Проверки жизненного цикла приглашения без внешних сервисов."""
import uuid
from datetime import timedelta

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from echo_api import access_invites as invites


@pytest.fixture
def db():
    engine = sa.create_engine("sqlite://")
    meta = sa.MetaData()
    clients = sa.Table("client", meta, sa.Column("id", sa.Uuid, primary_key=True))
    sites = sa.Table("site", meta, sa.Column("client_id", sa.Uuid), sa.Column("url", sa.String))
    meta.create_all(engine)
    invites._meta.create_all(engine, tables=[invites._inv, invites._step])
    with Session(engine) as session:
        cid = uuid.uuid4()
        session.execute(clients.insert().values(id=cid))
        session.execute(sites.insert().values(client_id=cid, url="https://example.org"))
        yield session, cid
    engine.dispose()


def issue(db, cid):
    return invites.issue(db, cid, "example.org", " Client@Example.org ", uuid.uuid4())


def test_lifecycle_and_hashes(db):
    session, cid = db
    ident, raw = issue(session, cid)
    row = session.execute(sa.select(invites._inv)).one()
    assert row.secret_hash != raw.encode()
    assert row.email_hash != b"client@example.org"
    assert invites.lookup(session, raw)["domain"] == "example.org"
    assert invites.statuses(session, cid)["google"] == "pending"
    state = invites.begin(session, raw, "google", "browser")
    assert invites.claim(session, state, "google", "other") is None
    assert invites.claim(session, state, "yandex", "browser") is None
    result = invites.claim(session, state, "google", "browser")
    assert result["id"] == ident and result["client_id"] == cid
    assert invites.email_matches(result["email"], "CLIENT@example.org")
    assert not invites.email_matches(result["email"], "other@example.org")
    assert invites.claim(session, state, "google", "browser") is None
    assert invites.finish(session, ident, "google", "connected")
    assert invites.begin(session, raw, "google", "browser") is None
    assert not invites.skip(session, raw, "google")
    assert invites.skip(session, raw, "yandex")
    assert invites.statuses(session, cid)["yandex"] == "skipped"


def test_reissue_revoke_and_site_change(db):
    session, cid = db
    _, old = issue(session, cid)
    state = invites.begin(session, old, "yandex", "browser")
    _, new = issue(session, cid)
    assert invites.lookup(session, old) is None
    assert invites.claim(session, state, "yandex", "browser") is None
    session.execute(sa.update(invites._site).where(invites._site.c.client_id == cid).values(url="https://other.org"))
    assert invites.lookup(session, new) is None
    assert invites.begin(session, new, "google", "browser") is None
    assert not invites.statuses(session, cid)["active"]


def test_expiry_and_replaced_state(db, monkeypatch):
    session, cid = db
    clock = invites._now()
    monkeypatch.setattr(invites, "_now", lambda: clock)
    _, raw = invites.issue(session, cid, "example.org", "a@b.org", uuid.uuid4(), ttl=1000)
    first = invites.begin(session, raw, "google", "browser")
    second = invites.begin(session, raw, "google", "browser")
    assert invites.claim(session, first, "google", "browser") is None
    clock += timedelta(seconds=601)
    assert invites.claim(session, second, "google", "browser") is None
    clock += timedelta(seconds=400)
    assert invites.lookup(session, raw) is None


def test_missing_actor_and_invalid_inputs(db):
    session, cid = db
    _, raw = issue(session, cid)
    state = invites.begin(session, raw, "google", "browser")
    session.execute(invites._inv.update().values(created_by=None))
    assert invites.claim(session, state, "google", "browser") is None
    assert invites.claim(session, state, "google", "browser") is None
    with pytest.raises(ValueError):
        invites.issue(session, cid, "other.org", "a@b.org", uuid.uuid4(), ttl=0)
    with pytest.raises(ValueError):
        invites.begin(session, raw, "unknown", "browser")
