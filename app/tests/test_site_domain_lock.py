"""Домен внешнего проекта нельзя заменить самостоятельно в строгом режиме."""
from datetime import date
from uuid import UUID

from helpers import ORIGIN, sign_in
from sqlalchemy import select
from test_service_package import make_pkg

from echo_api import service_package, work_access
from echo_api.finance.models import ClientPayment
from echo_api.models import Client, Site, now

H = {"Origin": ORIGIN}


def test_external_domain_cannot_move_or_reset_but_first_site_and_same_host_work(web, db, gw, monkeypatch):
    # Первый вход выполняем до включения строгой регистрации.
    monkeypatch.setenv("ECHO_PAID_ACCESS", "observe")
    sign_in(web)
    cid = web.get("/api/me").json()["client"]["id"]
    make_pkg(db, db.get(Client, UUID(cid)))
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    assert web.put("/api/site", json={"url": "https://first.example"}, headers=H).status_code == 200
    assert web.put("/api/site", json={"url": "https://www.first.example/blog/", "engine": "wordpress"},
                   headers=H).status_code == 200
    # Пустой адрес не сбрасывает привязку. Следующая попытка сменить домен также запрещена.
    assert web.put("/api/site", json={"url": ""}, headers=H).status_code == 422
    for url in ("https://second.example", "https://www.second.example/path"):
        r = web.put("/api/site", json={"url": url}, headers=H)
        assert (r.status_code, r.json()) == (409, {"error": "site_domain_locked"})
    db.expire_all()
    site = db.scalar(select(Site).where(Site.client_id == UUID(cid)))
    assert site.url == "https://www.first.example" and site.engine == "wordpress"


def test_internal_and_observe_allow_domain_changes(web, db, gw, monkeypatch):
    monkeypatch.setenv("ECHO_PAID_ACCESS", "observe")
    sign_in(web)
    cid = web.get("/api/me").json()["client"]["id"]
    assert web.put("/api/site", json={"url": "first.example"}, headers=H).status_code == 200
    assert web.put("/api/site", json={"url": "second.example"}, headers=H).status_code == 200
    client = db.get(Client, UUID(cid))
    client.internal = True
    db.commit()
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    assert web.put("/api/site", json={"url": "third.example"}, headers=H).status_code == 200


def test_paid_project_cannot_move_work_to_another_domain(web, db, gw, monkeypatch):
    monkeypatch.setenv("ECHO_PAID_ACCESS", "observe")
    sign_in(web)
    cid = UUID(web.get("/api/me").json()["client"]["id"])
    assert web.put("/api/site", json={"url": "paid.example"}, headers=H).status_code == 200
    today = date(2026, 12, 19)
    monkeypatch.setattr(service_package, "today", lambda: today)
    client = db.get(Client, cid)
    make_pkg(db, client, started=today, term=1)
    db.add(ClientPayment(client_id=cid, amount_minor=10000, paid_on=today,
                         period_from=today, period_to=today))
    db.commit()
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    assert work_access.paid_access(db, cid)
    r = web.put("/api/site", json={"url": "another.example"}, headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "site_domain_locked"})
    db.expire_all()
    assert db.scalar(select(Site.url).where(Site.client_id == cid)) == "https://paid.example"
    assert work_access.allows(db, cid, "generate")


def test_uncontracted_site_editable_until_first_payment_even_if_voided(web, db, gw, monkeypatch):
    monkeypatch.setenv("ECHO_PAID_ACCESS", "observe")
    sign_in(web)
    cid = UUID(web.get("/api/me").json()["client"]["id"])
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    for host in ("initial.example", "corrected.example"):
        assert web.put("/api/site", json={"url": host}, headers=H).status_code == 200
    today = service_package.today()
    payment = ClientPayment(client_id=cid, amount_minor=10000, paid_on=today, period_from=today, period_to=today)
    db.add(payment)
    db.commit()
    assert web.put("/api/site", json={"url": "new.example"}, headers=H).status_code == 409
    payment.voided_at, payment.void_reason = now(), "Ошибка"
    db.commit()
    assert web.put("/api/site", json={"url": "new.example"}, headers=H).status_code == 409
    db.expire_all()
    assert db.scalar(select(Site.url).where(Site.client_id == cid)) == "https://corrected.example"
