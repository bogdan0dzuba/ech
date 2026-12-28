"""Переезд не переносит доступ, договор и данные из другого проекта. Сеть и почта не нужны."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN
from notify_support import make_article, make_client, make_user
from sqlalchemy import select, text
from test_admin_ai_keys import staff_user
from test_client_invites import invite
from test_client_payments import add, boss, cid, petr, stale  # noqa: F401
from test_service_package import make_pkg, plan_of

from echo_api import client_invites, client_slug, projects, service_package, work_access
from echo_api.finance import payments
from echo_api.finance.models import ClientPayment
from echo_api.main import app
from echo_api.models import (
    AccessGrant,
    AppUser,
    Article,
    AuditLog,
    Client,
    DeletionRequest,
    Membership,
    PlatformAuditLog,
    ServicePackage,
    Site,
    now,
)

H = {"Origin": ORIGIN}
DAY = date(2026, 12, 12)
OLD = "https://first.example"
NEW = "https://second.example"
BODY = {"expected_url": OLD, "url": NEW, "reason": "relocation", "confirmed": True}


def path(source):
    return f"/api/admin/clients/{source}/domain-move"


@pytest.fixture
def source(petr, db, monkeypatch):  # noqa: F811
    original = UUID(cid(petr))
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    monkeypatch.setattr(service_package, "today", lambda: DAY)
    monkeypatch.setattr(payments, "today", lambda: DAY)
    db.add(Site(client_id=original, url=OLD, metrika_counter_id=345))
    db.commit()
    return original


def prepare(admin, source, **over):
    resp = admin.post(path(source), json={**BODY, **over}, headers=H)
    assert resp.status_code == 201, resp.text
    return resp.json()


def decide(admin, source, card, action="activate", **over):
    body = {"expected_url": OLD, "project_id": card["id"], "url": card["url"], "confirmed": True, **over}
    return admin.post(path(source) + "/" + action, json=body, headers=H)


def owner(db, source):
    return db.scalar(select(Membership.user_id).where(Membership.client_id == source, Membership.role == "owner"))


def contract(db, admin, target, start=DAY, received=DAY):
    tariff = plan_of(db, title="Переезд")
    package, _ = service_package.assign(db, target, None, tariff.id, start, months=1, price_minor=156000)
    db.commit()
    response = add(admin, target, amount_minor=156000, paid_on=received.isoformat(),
                   period_from=start.isoformat(), period_to=service_package.last_day(package).isoformat())
    assert response.status_code == 200, response.text
    return response.json()["id"]


def test_separate_paid_project_preserves_the_original_and_only_grants_its_owner(boss, petr, db, source):  # noqa: F811
    old = db.get(Client, source)
    old.contact_email = "contact@example.com"
    other = make_user(db, "teammate")
    db.add(Membership(client_id=source, user_id=other.id, role="member"))
    make_article(db, old)
    package = make_pkg(db, old, DAY, term=1)
    assert add(boss, source, amount_minor=230000, paid_on=DAY.isoformat()).status_code == 200
    assert boss.get(path(source)).json() == {"available": True, "pending": None}
    card = prepare(boss, source, url=" HTTP://Second.Example/ ")
    assert card["url"] == NEW
    target = UUID(card["id"])
    assert target != source
    assert boss.get(path(source)).json() == {"available": True, "pending": card}
    assert [p["id"] for p in petr.get("/api/me").json()["projects"]] == [str(source)]
    assert petr.get("/api/me", headers={projects.HEADER: card["id"]}).status_code == 404
    assert not db.get(Client, target).contact_email
    assert not db.scalar(select(Site.id).where(Site.client_id == target))
    assert not db.scalar(select(ClientPayment.id).where(ClientPayment.client_id == target))
    assert not db.scalar(select(ServicePackage.id).where(ServicePackage.client_id == target))
    assert not db.scalar(select(AccessGrant.id).where(AccessGrant.invited_client_id == target))
    assert decide(boss, source, card).json() == {"error": "payment_required"}
    start = DAY + timedelta(days=2)
    contract(db, boss, target, start=start)
    assert card["id"] not in [p["id"] for p in client_invites.prepared_clients(db)]
    assert invite(boss, prepared_client_id=card["id"]).json() == {"error": "client_unavailable"}
    assert not owner(db, target)
    assert decide(boss, source, card).json() == card
    assert decide(boss, source, card).status_code == 409
    assert boss.get(path(source)).json()["pending"] is None
    assert db.execute(select(Membership.user_id, Membership.role).where(
        Membership.client_id == target)).all() == [(owner(db, source), "owner")]
    assert {p["id"]: p["promotion"] for p in petr.get("/api/me").json()["projects"]} == {
        str(source): "enabled", card["id"]: "scheduled"}
    assert work_access.allows(db, source, "generate")
    assert not work_access.allows(db, target, "generate")
    assert work_access.allows(db, target, "generate", on=start)
    db.expire_all()
    assert service_package.open_package(db, source).id == package.id
    assert db.scalar(select(Article.client_id)) == source
    assert not db.scalar(select(Article.id).where(Article.client_id == target))
    assert set(db.execute(select(Site.client_id, Site.url, Site.metrika_counter_id))) >= {
        (source, OLD, 345), (target, NEW, None)}
    events = db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action.like("domain_move.%"))
                        .order_by(PlatformAuditLog.id)).all()
    assert [e.action for e in events] == ["domain_move.prepare", "domain_move.activate"]
    assert events[0].detail["reason"] == "relocation"
    assert all(e.actor_user_id and e.object_id == str(target) and e.detail["client_id"] == str(source) for e in events)
    assert ".example" not in str([e.detail for e in events]) and "@" not in str([e.detail for e in events])


def test_permissions_and_observation(boss, petr, source, gw, db, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ECHO_PAID_ACCESS", "observe")
    one = staff_user(gw, db, sections=("clients",))
    two = staff_user(gw, db, uid="7719", login="leo", sections=("finance",))
    both = staff_user(gw, db, uid="7720", login="ilya", sections=("finance", "clients"))
    assert boss.get(path(source)).json() == {"available": False, "pending": None}
    assert boss.post(path(source), headers=H, json=BODY).json() == {"error": "mode_changed"}
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    card = prepare(both, source)
    for who in (petr, one, two):
        assert who.get(path(source)).status_code == 403
        assert who.post(path(source), headers=H, json=BODY).status_code == 403
        assert decide(who, source, card).status_code == 403
        assert decide(who, source, card, "cancel").status_code == 403
    assert boss.get(path(source)).json()["pending"] == card


def test_explicit_decisions_and_no_retargeting(boss, source, db):  # noqa: F811
    for url in ("localhost", "https://127.0.0.1", "127.01", "-bad.example", "bad-.example",
                "target.example/there", "target.example?a=1",
                "target.example#name", "target.example:443", "https://name@target.example", "a.internal"):
        r = boss.post(path(source), headers=H, json={**BODY, "url": url})
        assert r.status_code == 422 and r.json()["error"] == "bad_url"
    for extra in ({"confirmed": False}, {"confirmed": 1}, {"reason": "other"}, {"email": "new@example.com"}):
        assert boss.post(path(source), headers=H, json={**BODY, **extra}).status_code == 422
    for extra, code in (({"url": "www.first.example"}, "project_exists"), ({"expected_url": NEW}, "source_changed")):
        assert boss.post(path(source), headers=H, json={**BODY, **extra}).json() == {"error": code}
    card = prepare(boss, source, reason="correction")
    assert boss.post(path(source), headers=H, json=BODY).json() == {"error": "domain_move_pending"}
    other, _ = make_client(db)
    contract(db, boss, other.id)
    for change in ({"project_id": str(other.id)}, {"project_id": str(uuid4())}, {"url": OLD}):
        assert decide(boss, source, card, **change).json() == {"error": "project_unavailable"}
        assert decide(boss, source, card, "cancel", **change).status_code == 409
    assert decide(boss, source, card, confirmed=False).status_code == 422
    assert decide(boss, source, card, expected_url=NEW).json() == {"error": "source_changed"}
    assert not owner(db, UUID(card["id"]))


def test_unpaid_future_and_voided_payment_cannot_activate_cancel_preserves_records(boss, source, db, monkeypatch):  # noqa: F811
    card = prepare(boss, source)
    target = UUID(card["id"])
    tomorrow = DAY + timedelta(days=1)
    payment = contract(db, boss, target, start=tomorrow, received=tomorrow)
    assert decide(boss, source, card).json() == {"error": "payment_required"}
    monkeypatch.setattr(service_package, "today", lambda: tomorrow)
    monkeypatch.setattr(payments, "today", lambda: tomorrow)
    assert boss.post(f"/api/admin/finance/payments/{payment}/void", headers=H,
                     json={"reason": "Ошибка"}).status_code == 200
    assert decide(boss, source, card).json() == {"error": "payment_required"}
    monkeypatch.setenv("ECHO_PAID_ACCESS", "observe")
    assert boss.get(path(source)).json() == {"available": False, "pending": card}
    assert decide(boss, source, card).json() == {"error": "mode_changed"}
    assert decide(boss, source, card, "cancel").json() == card
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    assert decide(boss, source, card).status_code == 409
    assert db.get(ClientPayment, UUID(payment)).voided_at
    assert service_package.open_package(db, target)
    assert not owner(db, target)
    assert prepare(boss, source)["id"] != card["id"]


@pytest.mark.parametrize("change", ["owner", "disabled", "two_owners", "source", "deleted", "internal",
                                     "site", "name", "member", "contact", "content", "limit", "duplicate"])
def test_changed_owner_or_target_blocks_activation(boss, source, db, change, monkeypatch):  # noqa: F811
    card = prepare(boss, source)
    target = UUID(card["id"])
    contract(db, boss, target)
    original_owner = owner(db, source)
    stranger = make_user(db, "other")
    project = db.get(Client, target)
    if change in ("owner", "two_owners"):
        if change == "owner":
            db.get(Membership, (original_owner, source)).role = "member"
        db.add(Membership(client_id=source, user_id=stranger.id, role="owner"))
    elif change == "disabled":
        db.get(AppUser, original_owner).disabled_at = now()
    elif change == "source":
        db.scalar(select(Site).where(Site.client_id == source)).url = "https://changed.example"
    elif change == "deleted":
        db.add(DeletionRequest(client_id=source, client_ref=str(source), status="new"))
    elif change == "internal":
        project.internal = True
    elif change == "site":
        db.add(Site(client_id=target, url="https://other.example"))
    elif change == "name":
        project.name = "another.example"
    elif change == "member":
        db.add(Membership(client_id=target, user_id=stranger.id, role="member"))
    elif change == "contact":
        project.contact_phone = "+79990000000"
    elif change == "content":
        make_article(db, project)
    elif change == "limit":
        monkeypatch.setattr(projects, "MAX_OWNED", 1)
    else:
        # Дубль, уже существовавший до проверки резервов, по-прежнему блокирует выдачу.
        duplicate, _ = make_client(db)
        db.add(Membership(client_id=duplicate.id, user_id=original_owner, role="member"))
        db.add(Site(client_id=duplicate.id, url="https://www.second.example"))
    db.commit()
    assert decide(boss, source, card).status_code == 409
    assert not owner(db, target)
    state = boss.get(path(source)).json()
    assert "another.example" not in str(state) and "other.example" not in str(state)
    if change in ("limit", "duplicate"):
        assert not state["available"]
    if change in ("name", "internal"):
        assert state == {"available": False, "pending": {**card, "url": ""}}
        assert decide(boss, source, card, url="").status_code == 409
    if change in ("owner", "two_owners", "disabled", "name", "internal"):
        assert not state["available"]
        assert decide(boss, source, state["pending"], "cancel").status_code == 200
        assert not owner(db, target)


def test_changed_owner_releases_quota_without_transferring_the_preparation(boss, source, db, monkeypatch):  # noqa: F811
    card = prepare(boss, source)
    target = UUID(card["id"])
    contract(db, boss, target)
    previous = db.get(AppUser, owner(db, source))
    replacement = make_user(db, "replacement")
    assert projects.reserved(db, previous, NEW)
    db.get(Membership, (previous.id, source)).role = "member"
    db.add(Membership(client_id=source, user_id=replacement.id, role="owner"))
    db.commit()
    assert not projects.reserved(db, previous, NEW)
    assert not projects.reserved(db, replacement, NEW)
    assert boss.get(path(source)).json() == {"available": False, "pending": card}
    assert decide(boss, source, card).json() == {"error": "owner_unavailable"}
    # Прежний владелец может занять освободившееся место и домен в другом проекте.
    with monkeypatch.context() as limits:
        limits.setattr(projects, "MAX_OWNED", 1)
        other = projects.create(db, previous, "Другой сайт", "https://www.second.example")

    # При возврате владельца выдача повторно проверяет домен. Отмена остается доступной.
    db.get(Membership, (replacement.id, source)).role = "member"
    db.get(Membership, (previous.id, source)).role = "owner"
    db.commit()
    assert boss.get(path(source)).json() == {"available": False, "pending": card}
    assert decide(boss, source, card).json() == {"error": "project_exists"}
    assert not projects.site_taken(db, previous, NEW, other.id)
    assert projects.site_taken(db, previous, NEW, source)
    assert decide(boss, source, card, "cancel").status_code == 200
    assert not owner(db, target) and owner(db, other.id) == previous.id
    assert not projects.reserved(db, previous, NEW)


def test_one_pending_host_per_owner_even_across_sources_and_parallel_requests(boss, source, db):  # noqa: F811
    account = db.get(AppUser, owner(db, source))
    second = projects.create(db, account, "Сайт", "https://other.example")
    jobs = [(source, OLD, NEW), (second.id, "https://other.example", "www.second.example")]
    cookies = dict(boss.cookies)
    barrier = Barrier(2)

    def send(job):
        ident, old, target = job
        sender = TestClient(app, follow_redirects=False)
        sender.cookies.update(cookies)
        barrier.wait(timeout=10)
        return sender.post(path(ident), headers=H, json={**BODY, "expected_url": old, "url": target})

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(send, jobs))
    assert sorted(r.status_code for r in responses) == [201, 409]
    assert [r.json() for r in responses if r.status_code == 409] == [{"error": "project_exists"}]
    # Другой владелец не узнает о заявке по тому же адресу.
    foreign, _ = make_client(db)
    db.add(Site(client_id=foreign.id, url=OLD))
    db.commit()
    assert prepare(boss, foreign.id, reason="new_site")["url"] == NEW


def test_owner_creation_respects_pending_host_and_quota(boss, petr, source, db, monkeypatch):  # noqa: F811
    contract(db, boss, source)
    card = prepare(boss, source)
    target = UUID(card["id"])
    payload = {"name": "Еще один", "site_url": "https://www.second.example/"}
    duplicate = petr.post("/api/projects", headers=H, json=payload)
    assert duplicate.status_code == 409 and duplicate.json() == {"error": "project_exists"}
    monkeypatch.setattr(projects, "MAX_OWNED", 2)
    extra = petr.post("/api/projects", headers=H, json={"name": "Третий"})
    assert extra.status_code == 409 and extra.json() == {"error": "project_limit"}
    assert boss.get(path(source)).json()["available"]
    assert decide(boss, source, card, "cancel", cancel_reason="duplicate").status_code == 200
    event = db.scalar(select(PlatformAuditLog).where(PlatformAuditLog.action == "domain_move.cancel"))
    assert event.detail["cancel_reason"] == "duplicate"
    assert petr.post("/api/projects", headers=H, json=payload).status_code == 201
    assert not owner(db, target)


def test_pending_and_cancelled_keep_payment_without_allowing_work(boss, source, db):  # noqa: F811
    card = prepare(boss, source)
    target = UUID(card["id"])
    payment = contract(db, boss, target)
    for move, status in (("pending", "registered"), ("cancelled", "ended")):
        if move == "cancelled":
            assert decide(boss, source, card, "cancel").status_code == 200
        assert not work_access.allows(db, target, "generate", on=DAY)
        assert not work_access.invitation_access(db, target)
        assert work_access.preview(db, DAY)["projects"]["unissued"] == 1
        rows = boss.get("/api/admin/clients").json()["items"]
        row = next(item for item in rows if item["id"] == card["id"])
        assert row["domain_move"] == move and row["commerce"] == status
        assert db.get(ClientPayment, UUID(payment)).voided_at is None


def test_deleted_source_with_retained_preparation(boss, source, db):  # noqa: F811
    card = prepare(boss, source)
    db.get(Client, source).status = "deleted"
    db.commit()
    assert boss.get(path(source)).json() == {"available": False, "pending": card}
    row = boss.get(f"/api/admin/clients/{card['id']}/overview").json()["row"]
    assert row["domain_move_source_deleted"] and row["domain_move_source_id"] == str(source)
    assert decide(boss, source, card, expected_url="").status_code == 404
    assert decide(boss, source, card, "cancel", expected_url="").status_code == 200
    assert boss.get(path(source)).status_code == 404


def test_orphan_preparation_can_only_be_cancelled(boss, source, db, monkeypatch, tmp_path):  # noqa: F811
    from test_client_delete import AT, gw

    from echo_api import client_delete as cd

    card = prepare(boss, source)
    target = UUID(card["id"])
    payment = contract(db, boss, target)
    neighbor, _ = make_client(db)
    db.add(Site(client_id=neighbor.id, url="https://neighbor.example"))
    db.commit()
    neighbor_payment = add(boss, neighbor.id, amount_minor=310000, paid_on=DAY.isoformat())
    assert neighbor_payment.status_code == 200
    # Нельзя обойти проверку живого источника через целевую карточку.
    assert decide(boss, target, card, expected_url="").status_code == 409
    assert decide(boss, target, card, "cancel", expected_url="").status_code == 409
    source_payment = add(boss, source, amount_minor=230000, paid_on=DAY.isoformat())
    assert source_payment.status_code == 200
    req = DeletionRequest(client_id=source, client_ref=str(source), status="approved",
                          created_at=AT - timedelta(days=10), decided_at=AT - timedelta(days=8))
    db.add(req)
    db.commit()
    monkeypatch.setenv(cd.FLAG_ENV, "1")
    monkeypatch.setenv(cd.PLANS_DIR_ENV, str(tmp_path / "plans"))
    monkeypatch.setenv(cd.ACTS_DIR_ENV, str(tmp_path / "acts"))
    monkeypatch.setenv(cd.RECIPIENT_ENV, "age1" + "a" * 58)
    # Шифрование акта проверяется в test_client_delete; здесь важен жизненный цикл переезда.
    monkeypatch.setattr(cd, "_age", lambda recipient, data, out: out.write_bytes(b"test"))
    cd.revoke(db, str(source), gw=gw(), at=AT - timedelta(minutes=6))
    cd.dry_run(db, str(source), at=AT - timedelta(minutes=5))
    result = cd.apply(db, str(source), backup_at=AT - timedelta(minutes=10), at=AT)
    assert result["residual"] == {} and cd.verify(db, str(source))["ok"]
    assert boss.get(path(source)).status_code == 404
    assert db.scalar(select(PlatformAuditLog.detail).where(
        PlatformAuditLog.action == "domain_move.prepare", PlatformAuditLog.object_id == card["id"])) == {}
    orphan = {"id": card["id"], "url": ""}
    assert boss.get(path(target)).json() == {"available": False, "pending": orphan}
    rows = boss.get("/api/admin/clients").json()["items"]
    row = next(item for item in rows if item["id"] == card["id"])
    assert "domain_move_source_id" not in row
    assert row["domain_move"] == "pending"
    assert decide(boss, target, orphan, expected_url="").status_code == 409
    assert decide(boss, target, orphan, "cancel", expected_url="", project_id=str(neighbor.id)).status_code == 409
    assert not owner(db, target)
    assert card["id"] not in [p["id"] for p in client_invites.prepared_clients(db)]
    assert invite(boss, prepared_client_id=card["id"]).json() == {"error": "client_unavailable"}
    assert decide(boss, target, card, "cancel", expected_url="").status_code == 409
    assert decide(boss, target, orphan, "cancel", expected_url="").status_code == 200
    assert boss.get(path(source)).status_code == 404
    assert boss.get(path(target)).json() == {"available": False, "pending": None}
    assert decide(boss, target, orphan, "cancel", expected_url="").status_code == 409
    rows = boss.get("/api/admin/clients").json()["items"]
    assert next(item for item in rows if item["id"] == card["id"])["domain_move"] == "cancelled"
    assert db.get(ClientPayment, UUID(payment)).voided_at is None
    assert db.get(ClientPayment, UUID(source_payment.json()["id"])).voided_at is None
    assert db.get(Client, source).status == "deleted"
    assert not owner(db, target)
    assert not db.scalar(select(Site.id).where(Site.client_id == target))
    assert db.scalar(select(Site.url).where(Site.client_id == neighbor.id)) == "https://neighbor.example"
    assert db.get(ClientPayment, UUID(neighbor_payment.json()["id"])).voided_at is None


def test_held_card_and_readable_domain(boss, source, db):  # noqa: F811
    card = prepare(boss, source, url="пример.рф")
    assert card["url"] == "https://xn--e1afmkfd.xn--p1ai" and card["display_url"] == "https://пример.рф"
    assert boss.get(path(source)).json()["pending"] == card
    db.get(Client, UUID(card["id"])).status = "suspended"
    db.commit()
    assert decide(boss, source, card).json() == {"error": "service_hold"}


def test_pending_preparation_blocks_manual_slug_change_but_activation_assigns_it(boss, source, db):  # noqa: F811
    """Служебное имя меняется внутри выдачи только после проверки подготовленной карточки."""
    card = prepare(boss, source)
    target = UUID(card["id"])
    before = db.get(Client, target).slug
    with pytest.raises(client_slug.SlugError) as error:
        client_slug.rename(db, target, "second")
    assert error.value.code == "slug_domain_move_pending"
    assert client_slug.blocked_ids(db, [target]) == {target: "slug_domain_move_pending"}
    db.rollback()

    contract(db, boss, target)
    assert decide(boss, source, card).status_code == 200
    db.expire_all()
    assert db.get(Client, target).slug == "second" and before.startswith("c-")


def test_same_receipt_between_projects_needs_separate_confirmation(boss, source, db):  # noqa: F811
    target = UUID(prepare(boss, source)["id"])
    fields = {"amount_minor": 156000, "paid_on": DAY.isoformat(), "period_from": DAY.isoformat(),
              "period_to": (DAY + timedelta(days=10)).isoformat()}
    assert add(boss, source, **fields).status_code == 200
    path_pay = f"/api/admin/finance/clients/{target}/payments"
    blocked = boss.post(path_pay, headers=H, json={**fields, "allow_overlap": True})
    assert blocked.status_code == 409 and blocked.json() == {"error": "similar_project_payment"}
    assert db.scalar(select(ClientPayment.id).where(ClientPayment.client_id == target)) is None
    assert boss.post(path_pay, headers=H, json={**fields, "confirm_other_project": True}).status_code == 200


def test_same_receipt_on_cancelled_preparation_still_needs_confirmation(boss, source, db):  # noqa: F811
    """Отмена подготовки не удаляет факт поступления и не скрывает возможный повтор в другой карточке."""
    card = prepare(boss, source)
    target = UUID(card["id"])
    fields = {"amount_minor": 156000, "paid_on": DAY.isoformat(), "period_from": DAY.isoformat(),
              "period_to": (DAY + timedelta(days=10)).isoformat()}
    path_pay = f"/api/admin/finance/clients/{target}/payments"
    assert boss.post(path_pay, headers=H, json=fields).status_code == 200
    assert decide(boss, source, card, "cancel").status_code == 200

    blocked = add(boss, source, **fields)
    assert blocked.status_code == 409 and blocked.json() == {"error": "similar_project_payment"}
    assert boss.post(f"/api/admin/finance/clients/{source}/payments", headers=H,
                     json={**fields, "confirm_other_project": True}).status_code == 200


def test_hidden_project_and_its_new_card_stay_together(boss, source, gw, db, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ECHO_PAID_ACCESS", "observe")
    staff = staff_user(gw, db, sections=("clients", "finance"))
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")

    def ids():
        r = staff.get("/api/admin/clients")
        assert r.status_code == 200, r.text
        return {x["id"] for x in r.json()["items"]}

    def put(cid, value):
        return boss.post(f"/api/admin/clients/{cid}/hidden", json={"hidden": value}, headers=H)

    client = db.get(Client, source)
    client.test = True
    db.commit()
    assert put(source, True).status_code == 200
    card = prepare(boss, source)["id"]
    assert not {str(source), card} & ids()
    for side in (source, card):
        assert put(side, True).json() == {"hidden": True}  # ничего не меняет
        assert put(side, False).json() == {"error": "domain_move_pending"}
    db.execute(text("UPDATE client SET hidden = false"))
    db.commit()
    assert {str(source), card} <= ids()
    for side in (source, card):
        assert put(side, True).json() == {"error": "domain_move_pending"}
    assert staff.get(path(source)).json()["pending"]["id"] == card


def test_hidden_project_still_takes_its_address_quota_and_payment(boss, source, gw, db, monkeypatch):  # noqa: F811
    """Сотрудник скрытого проекта не видит, но второй карточки на тот же адрес и ту же оплату не заведет."""
    monkeypatch.setenv("ECHO_PAID_ACCESS", "observe")
    staff = staff_user(gw, db, sections=("clients", "finance", "service_packages"))
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    other = Client(name="Второй", slug="second-hidden", hidden=True, test=True)
    db.add(other)
    db.flush()
    db.add_all([Site(client_id=other.id, url=NEW), Membership(client_id=other.id, user_id=owner(db, source),
                                                              role="owner")])
    db.commit()

    def ask(url):
        r = staff.post(path(source), json={**BODY, "url": url}, headers=H)
        return r.status_code, r.json().get("error")

    assert ask(NEW) == (409, "project_exists")
    monkeypatch.setattr(projects, "MAX_OWNED", 2)
    assert ask("https://third.example") == (409, "project_limit")
    monkeypatch.setattr(projects, "MAX_OWNED", 3)
    assert ask("https://third.example") == (201, None)
    fields = {"amount_minor": 156000, "paid_on": DAY.isoformat(), "period_from": DAY.isoformat(),
              "period_to": (DAY + timedelta(days=10)).isoformat()}
    assert add(boss, other.id, **fields).status_code == 200
    pay = f"/api/admin/finance/clients/{source}/payments"
    r = staff.post(pay, headers=H, json=fields)
    assert (r.status_code, r.json()) == (409, {"error": "similar_project_payment"})
    assert staff.post(pay, headers=H, json={**fields, "confirm_other_project": True}).status_code == 200


def test_prepared_card_keeps_www_address(boss, source, db):  # noqa: F811
    """Название карточки читается без «www.», а адрес нового сайта берется как введен."""
    card = prepare(boss, source, url="www.second.example")
    assert card["url"] == "https://www.second.example"
    assert boss.get(path(source)).json()["pending"] == card
    assert db.get(Client, UUID(card["id"])).name == "second.example"


def test_opened_card_and_plan_set_by_route_do_not_block_activation(boss, petr, db, source):  # noqa: F811
    """След просмотра (support.view) у невыданной карточки не делает ее чужой: переход завершается."""
    card = prepare(boss, source)
    target = UUID(card["id"])
    for part in ("overview", "package", "domain-move"):
        assert boss.get(f"/api/admin/clients/{target}/{part}").status_code == 200
    contract(db, boss, target)
    assert db.scalar(select(AuditLog.id).where(AuditLog.client_id == target, AuditLog.action == "support.view"))
    assert boss.get(path(source)).json() == {"available": True, "pending": card}
    db.add(AuditLog(client_id=target, actor_role="client", action="site.moved"))  # иной след мешает
    db.commit()
    assert decide(boss, source, card).json() == {"error": "project_unavailable"}
    db.execute(text("DELETE FROM audit_log WHERE action = 'site.moved'"))
    db.commit()
    assert decide(boss, source, card).json() == card
