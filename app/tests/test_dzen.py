"""Канал клиента в Дзене (dzen_routes.py): сохраняется только адрес канала, меняет его владелец."""
import pytest
from helpers import ORIGIN, sign_in
from sqlalchemy import select

from echo_api import service_hold
from echo_api.dzen_routes import channel_url
from echo_api.models import AuditLog, Client, Membership, TgChannel

H = {"Origin": ORIGIN}
URL = "/api/connections/dzen"
BY_ID = "https://dzen.ru/id/5e962f5996412e33aac40b42"


@pytest.mark.parametrize(("raw", "expected"), [
    (BY_ID, BY_ID), ("  dzen.ru/id/5e962f5996412e33aac40b42/?utm=1#x ", BY_ID), ("http://m.dzen.ru/kuhni", "https://dzen.ru/kuhni"),
    ("https://dzen.ru/a/azIxYV4m3T8yAuua", None), ("https://dzen.ru/news", None), ("https://dzen.ru/", None),
    ("https://dzen.ru/id/123", None), ("https://dzen.ru/kuhni/extra", None), ("https://evil.dzen.ru/kuhni", None),
    ("https://dzen.ru@evil.example/kuhni", None), ("https://dzen.ru:8443/kuhni", None), ("javascript:alert(1)", None),
    ("https://[dzen.ru/kuhni", None), ("https://dzen.ru/кухни", None), ("https://dzen.ru/ku\nhni", "https://dzen.ru/kuhni"),
    ("", None),
])
def test_only_a_channel_address_is_accepted(raw, expected):
    assert channel_url(raw) == expected


@pytest.fixture
def client_id(web, db):
    sign_in(web)
    return db.scalar(select(Membership.client_id))


def test_save_show_and_remove(web, db, client_id):
    assert web.get(URL).json() == {"url": None, "telegram": None}
    db.add(TgChannel(client_id=client_id, status="active", bot_username="b", chat_id="-1001", chat_username="kuhni"))
    db.commit()
    r = web.put(URL, json={"url": BY_ID + "?share=1"}, headers=H)
    assert (r.status_code, r.headers["cache-control"]) == (200, "no-store")
    assert r.json() == {"url": BY_ID, "telegram": "kuhni"}
    assert web.put(URL, json={"url": BY_ID}, headers=H).status_code == 200  # повтор журнал не множит
    r = web.put(URL, json={"url": "https://dzen.ru/a/azIxYV4m3T8yAuua"}, headers=H)
    assert (r.status_code, r.json()) == (422, {"error": "bad_url"})
    assert web.get(URL).json()["url"] == BY_ID
    assert web.delete(URL, headers=H).json()["url"] is None
    assert list(db.scalars(select(AuditLog.action).where(AuditLog.client_id == client_id, AuditLog.action.like("dzen%"))
                           .order_by(AuditLog.id))) == ["dzen_saved", "dzen_removed"]


def test_member_cannot_change_and_other_project_is_untouched(web, db, client_id):
    other = Client(name="Чужой", slug="other-dzen", dzen_url="https://dzen.ru/other")
    db.add(other)
    db.scalar(select(Membership).where(Membership.client_id == client_id)).role = "member"
    db.commit()
    assert web.get(URL).json()["url"] is None
    assert web.put(URL, json={"url": BY_ID}, headers=H).status_code == 403
    assert web.delete(URL, headers=H).status_code == 403
    db.expire_all()
    assert db.get(Client, other.id).dzen_url == "https://dzen.ru/other"


def test_stopped_project_can_only_forget_the_address(web, db, client_id, monkeypatch):
    db.get(Client, client_id).dzen_url = BY_ID
    db.commit()
    monkeypatch.setattr(service_hold, "is_held", lambda *a: True)
    assert web.put(URL, json={"url": "dzen.ru/kuhni"}, headers=H).json() == {"error": "service_hold"}
    assert web.delete(URL, headers=H).json()["url"] is None
