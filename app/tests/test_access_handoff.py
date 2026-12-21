"""Передача только проектов с подтвержденным делегированием. База тестовая."""
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException, Response
from sqlalchemy import select

from echo_api import access_handoff_routes as routes
from echo_api import access_invites as invites
from echo_api.models import AppUser, Client, Connection, Membership, PlatformAuditLog, Site, now


@pytest.fixture
def handoff_world(db):
    def user(role):
        uid = uuid4()
        row = AppUser(id=uid, email=f"{uid}@example.org", display_name="Тест", platform_role=role)
        db.add(row)
        db.flush()
        return row

    def project(owner, host, internal=False):
        row = Client(name=host, slug=uuid4().hex, internal=internal)
        db.add(row)
        db.flush()
        db.add(Site(client_id=row.id, url="https://" + host))
        db.add(Membership(client_id=row.id, user_id=owner.id, role="owner"))
        db.flush()
        return row

    a, b, c, root = user("admin"), user("admin"), user("admin"), user("super_admin")
    main = project(a, "example.org")
    project(a, "other.example.org")
    project(b, "second.example.org")
    _, token = invites.issue(db, main.id, "example.org", "client@example.org", a.id)
    state = invites.begin(db, token, "google", "browser")
    claimed = invites.claim(db, state, "google", "browser")
    invites.finish(db, claimed["id"], "google", "connected")
    db.add(Connection(client_id=main.id, provider="google", provider_uid="", status="active",
                      created_by=a.id, delegated_domain="example.org", access_token_enc=b"test-token"))
    db.commit()
    admin = SimpleNamespace(user=root, session=SimpleNamespace(mfa_at=None, created_at=now()))
    return a, b, c, main, admin


def body(a, b, domain="example.org"):
    return routes.Handoff(domain=domain, from_user_id=a.id, to_user_id=b.id)


def test_transfer_and_chain(db, handoff_world):
    a, b, c, main, admin = handoff_world
    cid = main.id
    result = routes.handoff(cid, body(a, b), Response(), admin, db)
    assert result["result"] == "transferred"
    assert db.get(Membership, (a.id, cid)) is None
    assert db.get(Membership, (b.id, cid)).role == "owner"
    assert db.scalar(select(Connection).where(Connection.client_id == cid)).access_token_enc == b"test-token"
    assert not invites.statuses(db, cid)["active"]
    # Второй перенос опирается на исходное приглашение и журнал первой передачи.
    routes.handoff(cid, body(b, c), Response(), admin, db)
    assert db.get(Membership, (b.id, cid)) is None
    assert db.get(Membership, (c.id, cid)).role == "owner"
    logs = db.scalars(select(PlatformAuditLog).where(
        PlatformAuditLog.action == "project.handoff", PlatformAuditLog.object_id == str(cid))).all()
    assert len(logs) == 2


@pytest.mark.parametrize("case,reason", [
    ("domain", "site_changed"), ("internal", "project_unavailable"),
    ("disabled", "staff_unavailable"), ("super", "staff_unavailable"),
    ("no_proof", "delegation_required"), ("shared", "shared_site"),
    ("last", "last_project"), ("member", "owner_changed"),
])
def test_rejects_without_changes(db, handoff_world, case, reason):
    a, b, c, main, admin = handoff_world
    cid = main.id
    if case == "internal":
        main.internal = True
    elif case == "disabled":
        b.disabled_at = now()
    elif case == "no_proof":
        db.execute(select(Connection).where(Connection.client_id == cid))
        conn = db.scalar(select(Connection).where(Connection.client_id == cid))
        conn.delegated_domain = None
    elif case == "shared":
        other = Client(name="Другой", slug=uuid4().hex)
        db.add(other)
        db.flush()
        db.add(Site(client_id=other.id, url="https://www.example.org"))
    elif case == "last":
        other_id = db.scalar(select(Membership.client_id).where(
            Membership.user_id == a.id, Membership.client_id != cid))
        db.delete(db.get(Membership, (a.id, other_id)))
    elif case == "member":
        db.add(Membership(client_id=cid, user_id=c.id, role="member"))
    db.commit()
    with pytest.raises(HTTPException) as error:
        routes.handoff(cid, body(a, admin.user if case == "super" else b,
                                 "wrong.org" if case == "domain" else "example.org"),
                       Response(), admin, db)
    assert error.value.detail == reason
    db.rollback()
    assert db.get(Membership, (a.id, cid)).role == "owner"
    assert db.get(Membership, (b.id, cid)) is None


def test_requires_recent_super_session(db, handoff_world):
    from datetime import timedelta

    a, b, _, main, admin = handoff_world
    admin.session.created_at = now() - timedelta(hours=1)
    with pytest.raises(HTTPException) as error:
        routes.handoff(main.id, body(a, b), Response(), admin, db)
    assert error.value.detail == "reauth_required"
