"""Отзыв VK и Threads при удалении клиента (Refs #1180)."""
from sqlalchemy import select

from echo_api import deletion_revoke as revoke
from echo_api.models import Client, Connection, DeletionRequest


def test_social_access_deleted_and_retry_keeps_evidence(db):
    client = Client(name="Первый", slug="first")
    other = Client(name="Второй", slug="second")
    db.add_all([client, other])
    db.flush()
    for cid in (client.id, other.id):
        for provider in ("vk_wall", "threads"):
            db.add(Connection(client_id=cid, provider=provider, provider_uid="123", scopes="publish",
                              status="active", access_token_enc=b"synthetic", refresh_token_enc=b"synthetic"))
    req = DeletionRequest(client_id=client.id, client_ref=str(client.id), status="approved")
    db.add(req)
    db.commit()
    assert set(revoke.live_access(db, client.id)) == {"vk_wall", "threads"}
    result = revoke.revoke_all(db, req.id)
    assert result["vk_wall"] == result["threads"] == "erased_client_must_revoke"
    assert revoke.live_access(db, client.id) == []
    for row in db.scalars(select(Connection).where(Connection.client_id == client.id)):
        assert row.status == "revoked" and row.access_token_enc is None and row.refresh_token_enc is None
        assert row.provider_uid == row.scopes == ""
    assert set(revoke.live_access(db, other.id)) == {"vk_wall", "threads"}
    repeated = revoke.revoke_all(db, req.id)
    assert repeated["vk_wall"] == repeated["threads"] == "erased_client_must_revoke"
    row = db.scalar(select(Connection).where(Connection.client_id == client.id, Connection.provider == "threads"))
    row.status, row.access_token_enc = "active", b"new"
    db.commit()
    assert revoke.live_access(db, client.id) == ["threads"]
