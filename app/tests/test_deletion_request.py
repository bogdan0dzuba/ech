"""Заявка на удаление аккаунта и данных (Issue #195, решение 79): заявка ничего не удаляет."""
import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from sqlalchemy import func, select, text
from test_email_login import age, box, email_login, link_email, link_verify  # noqa: F401

from echo_api import alerts
from echo_api import deletion_routes as dr
from echo_api import service_hold as sh
from echo_api import yandex_oauth as y
from echo_api.main import app
from echo_api.models import (
    AppUser,
    AuditLog,
    Client,
    DeletionRequest,
    Membership,
    PlatformAuditLog,
    Site,
    UserSession,
)

H = {"Origin": ORIGIN}
URL = "/api/me/deletion-request"
ASK = {"confirm": "удалить"}


def person(gw, uid, login, code):
    gw.info = y.YandexUser(uid, login, login.title())
    c = TestClient(app, follow_redirects=False)
    sign_in(c, code)
    return c


@pytest.fixture
def boss(web, monkeypatch):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    return web


@pytest.fixture
def petr(boss, gw):
    return person(gw, "4004", "petr", "code-3")


@pytest.fixture
def anna(petr, gw):
    return person(gw, "5005", "anna", "code-4")


def cid(c):
    return c.get("/api/me").json()["client"]["id"]


def stale(db, minutes=11):
    db.execute(text("UPDATE user_session SET created_at = now() - make_interval(mins => :m)"), {"m": minutes})
    db.commit()


def ask(c, body=ASK):
    return c.post(URL, json=body, headers=H)


def rows(db):
    db.expire_all()
    return db.scalars(select(DeletionRequest).order_by(DeletionRequest.created_at)).all()


# --- клиент ---

def test_owner_creates_request_and_nothing_is_deleted(petr, db):
    before = (db.scalar(select(func.count()).select_from(Client)), db.scalar(select(func.count()).select_from(AppUser)),
              db.scalar(select(func.count()).select_from(Membership)))
    r = ask(petr)
    assert r.status_code == 201
    body = r.json()
    assert body["request"]["status"] == "new" and body["request"]["can_withdraw"] is True
    assert body["request"]["due_on"] and body["request"]["decided_at"] is None and body["request"]["note"] is None
    assert body["response_working_days"] == 10 and body["backup_retention_days"] == 56
    assert petr.get(URL).json() == body
    after = (db.scalar(select(func.count()).select_from(Client)), db.scalar(select(func.count()).select_from(AppUser)),
             db.scalar(select(func.count()).select_from(Membership)))
    assert after == before  # заявка ничего не удаляет
    assert petr.get("/api/me").status_code == 200  # сессия и кабинет на месте
    row = rows(db)[0]
    assert str(row.client_id) == row.client_ref == cid(petr)
    entry = db.scalars(select(AuditLog).where(AuditLog.action == "deletion.request")).one()
    assert str(entry.client_id) == cid(petr) and entry.detail == {} and entry.actor_role == "client"


def test_no_request_yet_is_null_not_zero(petr):
    r = petr.get(URL)
    assert r.status_code == 200 and r.json()["request"] is None
    assert r.headers["cache-control"] == "no-store"


def test_confirmation_word_is_required(petr, db):
    for bad in ({"confirm": ""}, {"confirm": "да"}, {"confirm": "удалите"}, {"confirm": "удалить все"}):
        r = ask(petr, bad)
        assert (r.status_code, r.json()) == (400, {"error": "confirm_required"}), bad
    for bad in ({}, {"confirm": 1}, {"confirm": None}, {"confirm": "x" * 65}):
        assert ask(petr, bad).status_code == 422, bad
    assert rows(db) == []
    assert ask(petr, {"confirm": "  УДАЛИТЬ "}).status_code == 201  # регистр и пробелы не мешают


def test_second_request_is_409_and_single_row(petr, db):
    assert ask(petr).status_code == 201
    r = ask(petr)
    assert (r.status_code, r.json()) == (409, {"error": "already_requested"})
    assert len(rows(db)) == 1


def test_stale_login_cannot_file_request(petr, db):
    stale(db)
    r = ask(petr)
    assert (r.status_code, r.json()) == (403, {"error": "reauth_required"})
    assert rows(db) == []
    assert petr.get(URL).status_code == 200  # смотреть состояние можно и без свежего входа


def test_needs_session_and_origin(petr, db):
    anon = TestClient(app)
    assert anon.get(URL).status_code == 401
    assert anon.post(URL, json=ASK, headers=H).status_code == 401
    assert anon.delete(URL, headers=H).status_code == 401
    assert petr.post(URL, json=ASK, headers={"Origin": "https://evil.example"}).status_code == 403
    assert petr.post(URL, json=ASK).status_code == 403
    assert petr.delete(URL, headers={"Origin": "https://evil.example"}).status_code == 403
    assert rows(db) == []


def test_non_owner_member_sees_state_but_cannot_file_or_withdraw(petr, anna, db):
    assert ask(petr).status_code == 201
    anna_id = db.scalar(select(AppUser.id).where(AppUser.yandex_login == "anna"))
    db.execute(text("DELETE FROM membership WHERE user_id = :u"), {"u": anna_id})
    db.add(Membership(user_id=anna_id, client_id=uuid.UUID(cid(petr)), role="member"))
    db.commit()
    assert anna.get(URL).json()["request"]["status"] == "new"
    for r in (ask(anna), anna.delete(URL, headers=H)):
        assert (r.status_code, r.json()) == (403, {"error": "owner_only"})
    assert rows(db)[0].status == "new"


def test_clients_are_isolated(petr, anna, db):
    assert ask(petr).status_code == 201
    assert anna.get(URL).json()["request"] is None
    r = anna.delete(URL, headers=H)
    assert (r.status_code, r.json()) == (404, {"error": "not_found"})
    assert rows(db)[0].status == "new"  # чужой отзыв ничего не изменил
    assert ask(anna).status_code == 201  # у второго клиента своя заявка
    assert {r.client_ref for r in rows(db)} == {cid(petr), cid(anna)}
    assert petr.get(URL).json()["request"]["status"] == "new"


def test_withdraw_then_new_request(petr, db):
    assert petr.delete(URL, headers=H).status_code == 404  # отзывать нечего
    assert ask(petr).status_code == 201
    r = petr.delete(URL, headers=H)
    assert r.status_code == 200 and r.json()["request"]["status"] == "withdrawn"
    assert r.json()["request"]["can_withdraw"] is False
    assert rows(db)[0].withdrawn_at is not None
    assert ask(petr).status_code == 201  # после отзыва можно подать снова
    assert [r.status for r in rows(db)] == ["withdrawn", "new"]
    assert petr.get(URL).json()["request"]["status"] == "new"
    actions = db.scalars(select(AuditLog.action).where(AuditLog.action.like("deletion.%"))).all()
    assert sorted(actions) == ["deletion.request", "deletion.request", "deletion.withdraw"]


def test_withdraw_needs_fresh_login_like_create(petr, db):
    assert ask(petr).status_code == 201
    stale(db)
    r = petr.delete(URL, headers=H)
    assert (r.status_code, r.json()) == (403, {"error": "reauth_required"})
    assert rows(db)[0].status == "new"  # старая сессия не отменяет требование удаления


def test_create_withdraw_cycle_is_bounded(petr, db):
    for _ in range(dr.MAX_REQUESTS_PER_DAY):
        assert ask(petr).status_code == 201
        assert petr.delete(URL, headers=H).status_code == 200
    r = ask(petr)
    assert (r.status_code, r.json()) == (429, {"error": "too_many_requests"})
    assert len(rows(db)) == dr.MAX_REQUESTS_PER_DAY
    db.execute(text("UPDATE deletion_request SET created_at = now() - interval '25 hours'"))
    db.commit()
    assert ask(petr).status_code == 201  # сутки прошли


def test_merge_does_not_drop_client_with_active_request(web, box, db):  # noqa: F811
    """Пустой аккаунт по почте подал заявку, затем та же почта привязывается к аккаунту с данными: слияние не должно
    удалить клиента и осиротить заявку (она осталась бы new без клиента, решить ее нельзя)."""
    dup = TestClient(app, follow_redirects=False)
    email_login(dup, box, "ivan@mail.ru")
    assert ask(dup).status_code == 201
    dup_id = db.scalar(select(AppUser.id).where(AppUser.email == "ivan@mail.ru"))
    sign_in(web)
    db.add(Site(client_id=db.scalar(select(Membership.client_id).where(Membership.user_id != dup_id)),
                url="https://ivan.ru", engine="other"))
    db.commit()
    age(db, 61)
    link_email(web, "ivan@mail.ru")
    r = link_verify(web, box.code("ivan@mail.ru"))
    assert r.status_code == 409 and r.json() == {"error": "merge_needs_support"}
    db.expire_all()
    (row,) = rows(db)
    assert row.client_id is not None and row.status == "new"  # клиент и заявка на месте
    assert db.get(AppUser, dup_id) is not None


def test_db_allows_one_active_request_per_client(petr, db):
    from sqlalchemy.exc import IntegrityError

    assert ask(petr).status_code == 201
    db.add(DeletionRequest(client_id=uuid.UUID(cid(petr)), client_ref=cid(petr), status="approved"))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()
    db.add(DeletionRequest(client_id=uuid.UUID(cid(petr)), client_ref=cid(petr), status="bogus"))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


# --- режим поддержки ---

def test_support_mode_cannot_see_or_touch_requests(boss, petr, db):
    assert ask(petr).status_code == 201
    start = boss.post("/api/support/start", json={"client_id": cid(petr), "reason": "Проверка"}, headers=H)
    assert start.status_code == 200
    r = boss.get(URL)
    assert (r.status_code, r.json()) == (403, {"error": "support_forbidden"})
    for r in (boss.post(URL, json=ASK, headers=H), boss.delete(URL, headers=H)):
        assert (r.status_code, r.json()) == (403, {"error": "support_read_only"})
    assert rows(db)[0].status == "new"
    boss.post("/api/support/end", headers=H)
    assert boss.get(URL).json()["request"] is None  # вне режима это его собственный клиент


# --- админ ---

def listing(c, **q):
    return c.get("/api/admin/deletion-requests", params=q)


def test_admin_list_has_no_logins_or_emails(boss, petr, db):
    assert ask(petr).status_code == 201
    r = listing(boss)
    assert r.status_code == 200
    data = r.json()
    assert data["can_decide"] is True
    assert data["counts"] == {"new": 1, "approved": 0, "done": 0, "declined": 0, "withdrawn": 0}
    (item,) = data["items"]
    assert item["status"] == "new" and item["client_id"] == cid(petr) and item["overdue"] is False
    assert item["client_name"] and item["due_on"]
    assert item["number"] == item["id"][:8]  # тот же номер, что в оповещении команде (#1783)
    assert set(item) == {"id", "number",
                         "client_id", "client_name", "status", "created_at", "due_on", "overdue", "decided_at",
                         "note", "client_ref", "brief_copies", "overdue_from", "decision_due_on", "delete_by",
                         "delete_near", "hold",
                         "revoked_at", "revoke_state", "executed_at"}
    assert item["client_ref"] == cid(petr) and item["brief_copies"] == 0  # копий брифа вне России нет (решение 87)
    # логинов, почт и ключей людей нет; название клиента может совпадать с именем человека (как в списке клиентов)
    assert "@" not in r.text and "yandex" not in r.text.lower() and "petr@" not in r.text
    # код Яндекса ищем в значениях полей, а не подстрокой по тексту: в метках времени и uuid бывают любые цифры
    assert set(data) == {"counts", "response_working_days", "can_decide", "items"}
    assert "4004" not in str({k: v for k, v in data.items() if k != "items"})
    time_or_uuid = {"id", "number", "client_id", "client_ref", "created_at", "due_on", "decided_at", "overdue_from",
                    "decision_due_on", "revoked_at", "executed_at"}
    for field, value in item.items():
        if field not in time_or_uuid:
            assert "4004" not in str(value), field
    assert listing(boss, status="approved").json()["items"] == []
    assert listing(boss, status="bogus").status_code == 422


def test_admin_access_matrix(boss, petr, anna, gw, db):
    assert ask(petr).status_code == 201
    rid = str(rows(db)[0].id)
    base = f"/api/admin/deletion-requests/{rid}"
    anon = TestClient(app)
    assert anon.get("/api/admin/deletion-requests").status_code == 401
    for c in (petr, anna):  # обычные клиенты
        assert c.get("/api/admin/deletion-requests").json() == {"error": "admin_only"}
        for act in ("approve", "decline"):
            r = c.post(f"{base}/{act}", json={"note": "x"}, headers=H)
            assert (r.status_code, r.json()) == (403, {"error": "admin_only"})
    olga = person(gw, "3003", "olga", "code-2")
    boss.post("/api/admin/admins", json={"login": "olga"}, headers=H)  # раздел «Клиенты» открыт по умолчанию
    sign_in(olga)  # выдача роли закрыла прежний сеанс
    assert listing(olga).status_code == 200  # видеть заявки может admin с разделом clients
    for act in ("approve", "decline"):
        r = olga.post(f"{base}/{act}", json={"note": "причина"}, headers=H)
        assert (r.status_code, r.json()) == (403, {"error": "super_admin_only"})  # решает только владелец платформы
    assert rows(db)[0].status == "new"
    oid = db.scalar(select(AppUser.id).where(AppUser.yandex_login == "olga"))
    boss.put(f"/api/admin/admins/{oid}/sections", json={"sections": ["finance"]}, headers=H)
    assert listing(olga).json() == {"error": "section_closed"}


@pytest.mark.parametrize("applies", [False, True])
def test_approve_alerts_owner_before_access_is_revoked(boss, petr, db, monkeypatch, applies):
    seen = []
    monkeypatch.setattr(alerts, "send_async", seen.append)
    monkeypatch.setattr(dr, "execution_enabled", lambda: applies)
    monkeypatch.setattr(dr, "revoke_all", lambda *a: seen.append("revoke"))
    assert ask(petr).status_code == 201
    rid = str(rows(db)[0].id)
    r = boss.post(f"/api/admin/deletion-requests/{rid}/approve", json={}, headers=H)
    assert r.status_code == 200
    text_ = alerts.DELETION_APPROVED_TEXT % (rid[:8], alerts.DELETION_REVOKES_TEXT if applies else "")
    assert seen == ([text_, "revoke"] if applies else [text_])
    assert "petr" not in text_ and rid not in text_
    assert boss.post(f"/api/admin/deletion-requests/{rid}/approve", json={}, headers=H).status_code == 409
    assert seen.count(text_) == 1


def test_approve_marks_only_and_keeps_all_data(boss, petr, db):
    assert ask(petr).status_code == 201
    rid = str(rows(db)[0].id)
    counts = {m: db.scalar(select(func.count()).select_from(m)) for m in (Client, AppUser, Membership, UserSession)}
    r = boss.post(f"/api/admin/deletion-requests/{rid}/approve", json={"note": "  личность подтверждена  "}, headers=H)
    assert r.status_code == 200 and r.json()["status"] == "approved" and r.json()["note"] == "личность подтверждена"
    db.expire_all()
    assert {m: db.scalar(select(func.count()).select_from(m)) for m in counts} == counts  # ничего не удалено
    seen = petr.get(URL).json()["request"]
    assert seen["status"] == "approved" and seen["decided_at"] and seen["can_withdraw"] is False
    assert seen["note"] == "личность подтверждена"
    assert petr.get("/api/me").status_code == 200
    r = petr.delete(URL, headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "not_withdrawable"})
    assert ask(petr).json() == {"error": "already_requested"}  # одобренная заявка еще действует
    again = boss.post(f"/api/admin/deletion-requests/{rid}/approve", json={}, headers=H)
    assert (again.status_code, again.json()) == (409, {"error": "bad_transition"})
    late = boss.post(f"/api/admin/deletion-requests/{rid}/decline", json={"note": "поздно"}, headers=H)
    assert late.status_code == 409
    log = db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action == "deletion.approved")).one()
    assert log.object_id == rid and log.detail == {"client_id": cid(petr)} and log.actor_role == "super_admin"
    mine = db.scalars(select(AuditLog).where(AuditLog.action == "deletion.approved")).one()
    assert mine.detail == {} and str(mine.client_id) == cid(petr)
    assert "petr" not in str(log.detail) and "@" not in str(log.detail)


def test_decline_needs_reason_and_client_sees_it(boss, petr, db):
    assert ask(petr).status_code == 201
    rid = str(rows(db)[0].id)
    url = f"/api/admin/deletion-requests/{rid}/decline"
    for body, code in (({}, "reason_required"), ({"note": "   "}, "reason_required"),
                       ({"note": "x" * 501}, "reason_too_long"), ({"note": "a\x00b"}, "invalid_reason")):
        r = boss.post(url, json=body, headers=H)
        assert (r.status_code, r.json()) == (400, {"error": code}), body
    assert boss.post(url, json={"note": 5}, headers=H).status_code == 422
    assert rows(db)[0].status == "new"
    r = boss.post(url, json={"note": "Заявку подал не владелец"}, headers=H)
    assert r.status_code == 200 and r.json()["status"] == "declined"
    seen = petr.get(URL).json()["request"]
    assert seen["status"] == "declined" and seen["note"] == "Заявку подал не владелец"
    assert ask(petr).status_code == 201  # после отказа можно подать снова
    assert petr.get(URL).json()["request"]["status"] == "new"


def test_approval_needs_valid_id_and_works_all_session(boss, petr, db):
    assert ask(petr).status_code == 201
    rid = str(rows(db)[0].id)
    for bad in ("nope", str(uuid.uuid4())):
        assert boss.post(f"/api/admin/deletion-requests/{bad}/approve", json={}, headers=H).status_code == 404
    stale(db)
    r = boss.post(f"/api/admin/deletion-requests/{rid}/approve", json={"note": "x"}, headers=H)
    assert r.status_code == 200 and rows(db)[0].status == "approved"  # повторный вход не нужен


def test_withdrawn_request_cannot_be_decided(boss, petr, db):
    assert ask(petr).status_code == 201
    rid = str(rows(db)[0].id)
    petr.delete(URL, headers=H)
    r = boss.post(f"/api/admin/deletion-requests/{rid}/approve", json={}, headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "bad_transition"})
    assert rows(db)[0].status == "withdrawn"


def test_request_outlives_client_row(boss, petr, db):
    """После будущего исполнения строки клиента не будет: запись о заявке остается с client_ref."""
    assert ask(petr).status_code == 201
    rid = str(rows(db)[0].id)
    db.execute(text("DELETE FROM client WHERE id = :c"), {"c": cid(petr)})
    db.commit()
    row = rows(db)[0]
    assert row.client_id is None and row.client_ref
    (item,) = listing(boss).json()["items"]
    assert item["client_id"] is None and item["client_name"] is None
    r = boss.post(f"/api/admin/deletion-requests/{rid}/approve", json={}, headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "client_gone"})


# --- срок ответа ---

def test_due_date_counts_working_days():
    fri = datetime(2026, 12, 11, 15, 0, tzinfo=UTC)
    assert dr.due_on(fri) == date(2026, 12, 25)  # пятница + 10 рабочих дней
    sat = datetime(2026, 12, 12, 1, 0, tzinfo=UTC)
    assert dr.due_on(sat) == date(2026, 12, 25)
    mon = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
    assert dr.due_on(mon) == date(2026, 12, 28)


def test_overdue_only_for_open_requests():
    row = DeletionRequest(client_ref="x", status="new", created_at=datetime(2026, 12, 1, tzinfo=UTC))
    assert dr.due_on(row.created_at) == date(2026, 12, 15)  # вторник + 10 рабочих дней
    assert dr.overdue(row, date(2026, 12, 14)) is False
    assert dr.overdue(row, date(2026, 12, 15)) is False  # в день срока еще не просрочено
    assert dr.overdue(row, date(2026, 12, 16)) is True
    row.status = "declined"
    assert dr.overdue(row, date(2027, 1, 1)) is False


# --- остановка процессов по заявке (Issue #627, PR 1, docs/DATA-DELETION.md, раздел 4) ---

def hold_of(db, client_id):
    db.expire_all()
    return sh.service_hold(db, uuid.UUID(str(client_id)))


def age_requests(db, days):
    db.execute(text("UPDATE deletion_request SET created_at = created_at - make_interval(days => :d)"), {"d": days})
    db.commit()


def test_new_request_holds_light_and_withdrawal_releases(petr, db):
    assert hold_of(db, cid(petr)) is None
    assert ask(petr).status_code == 201
    assert hold_of(db, cid(petr)) == "deletion_request" and sh.level_of("deletion_request") == "light"
    assert petr.delete(URL, headers=H).status_code == 200
    assert hold_of(db, cid(petr)) is None  # отзыв владельцем возвращает легкую ступень в работу


def test_decline_releases_and_approve_makes_it_full(boss, petr, anna, db):
    assert ask(petr).status_code == 201
    rid = str(rows(db)[0].id)
    assert boss.post(f"/api/admin/deletion-requests/{rid}/approve", json={}, headers=H).status_code == 200
    assert hold_of(db, cid(petr)) == "deletion_approved" and sh.level_of("deletion_approved") == "full"
    assert hold_of(db, cid(anna)) is None  # чужой клиент не затронут


def test_declined_request_releases(boss, petr, db):
    assert ask(petr).status_code == 201
    rid = str(rows(db)[0].id)
    r = boss.post(f"/api/admin/deletion-requests/{rid}/decline", json={"note": "не владелец"}, headers=H)
    assert r.status_code == 200 and hold_of(db, cid(petr)) is None


def test_request_without_decision_becomes_overdue_on_the_eleventh_working_day(petr, db):
    assert ask(petr).status_code == 201
    assert hold_of(db, cid(petr)) == "deletion_request"
    age_requests(db, 30)
    assert hold_of(db, cid(petr)) == "deletion_overdue" and sh.level_of("deletion_overdue") == "full"
    assert petr.delete(URL, headers=H).status_code == 200  # просроченную заявку владелец отозвать может
    assert hold_of(db, cid(petr)) is None


def test_admin_resume_button_does_not_lift_the_hold(boss, petr, db):
    assert ask(petr).status_code == 201
    c = cid(petr)
    pause = boss.post(f"/api/admin/clients/{c}/publishing/pause", json={"reason": "проверка"}, headers=H)
    assert pause.status_code == 200
    assert boss.post(f"/api/admin/clients/{c}/publishing/resume", headers=H).status_code == 200
    db.expire_all()
    assert db.get(Client, uuid.UUID(c)).publishing_paused_at is None  # ручная пауза снята
    assert hold_of(db, c) == "deletion_request"  # остановка осталась
    assert boss.post(f"/api/admin/clients/{c}/publishing/resume", headers=H).status_code == 409  # паузы не было


def test_admin_view_shows_stage_dates_and_what_still_works(boss, petr, db):
    assert ask(petr).status_code == 201
    (item,) = listing(boss).json()["items"]
    created = datetime.fromisoformat(item["created_at"]).astimezone(UTC).date()
    assert item["decision_due_on"] == (created + timedelta(days=18)).isoformat()
    assert item["overdue_from"] == (date.fromisoformat(item["due_on"]) + timedelta(days=1)).isoformat()
    assert item["hold"]["reason"] == "deletion_request" and item["hold"]["level"] == "light"
    assert item["hold"]["stopped"] == ["publisher", "site_edit", "indexnow", "generation", "import"]
    assert "metrika" in item["hold"]["running"] and "notify" in item["hold"]["running"]
    age_requests(db, 30)
    (item,) = listing(boss).json()["items"]
    assert item["overdue"] is True and item["hold"]["reason"] == "deletion_overdue" and item["hold"]["running"] == []
    rid = item["id"]
    r = boss.post(f"/api/admin/deletion-requests/{rid}/approve", json={}, headers=H)
    assert r.json()["hold"]["reason"] == "deletion_approved" and r.json()["hold"]["level"] == "full"
    r = boss.post(f"/api/admin/deletion-requests/{rid}/reopen", headers=H)
    assert r.json()["hold"]["reason"] == "deletion_overdue"  # срок идет от подачи: давняя заявка снова просрочена


def test_approved_request_shows_deletion_deadline_not_answer_deadline(boss, petr, db):
    assert ask(petr).status_code == 201
    (item,) = listing(boss).json()["items"]
    assert item["delete_by"] is None and item["delete_near"] is False  # еще не одобрена
    boss.post(f"/api/admin/deletion-requests/{item['id']}/approve", json={}, headers=H)
    row = rows(db)[0]
    today = datetime(2027, 3, 1, tzinfo=UTC)  # понедельник
    row.created_at = today - timedelta(days=20)  # срок ответа прошел, до срока удаления 10 дней
    view = dr.admin_view(row, "К", today.date())
    assert view["overdue"] is True and view["delete_near"] is False and view["delete_by"] == "2027-03-11"
    row.created_at = today - timedelta(days=24)
    view = dr.admin_view(row, "К", today.date())
    assert view["delete_near"] is True and view["delete_by"] == "2027-03-07"
    db.rollback()


def test_finished_request_has_no_hold_block(boss, petr, db):
    assert ask(petr).status_code == 201
    rid = str(rows(db)[0].id)
    boss.post(f"/api/admin/deletion-requests/{rid}/decline", json={"note": "не владелец"}, headers=H)
    (item,) = listing(boss).json()["items"]
    assert item["hold"] is None and item["decision_due_on"] is None and item["overdue_from"] is None


def test_suspended_status_shows_in_hold_of_active_request(boss, petr, db):
    assert ask(petr).status_code == 201
    db.get(Client, uuid.UUID(cid(petr))).status = "closed"
    db.commit()
    (item,) = listing(boss).json()["items"]
    assert item["hold"]["reason"] == "closed" and item["hold"]["level"] == "full"


def test_reopen_returns_approved_request_to_review_and_releases_full_hold(boss, petr, db):
    assert ask(petr).status_code == 201
    rid = str(rows(db)[0].id)
    boss.post(f"/api/admin/deletion-requests/{rid}/approve", json={"note": "ok"}, headers=H)
    assert hold_of(db, cid(petr)) == "deletion_approved"
    r = boss.post(f"/api/admin/deletion-requests/{rid}/reopen", headers=H)
    assert r.status_code == 200 and r.json()["status"] == "new" and r.json()["note"] is None
    assert r.json()["decided_at"] is None and hold_of(db, cid(petr)) == "deletion_request"
    seen = petr.get(URL).json()["request"]
    assert seen["status"] == "new" and seen["can_withdraw"] is True and seen["note"] is None
    log = db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action == "deletion.reopen")).one()
    assert log.object_id == rid and log.actor_role == "super_admin" and log.detail == {"client_id": cid(petr)}
    mine = db.scalars(select(AuditLog).where(AuditLog.action == "deletion.reopen")).one()
    assert mine.detail == {} and str(mine.client_id) == cid(petr)
    assert len(rows(db)) == 1  # новой строки нет, действующая заявка одна


def test_reopen_only_for_approved_requests(boss, petr, db):
    assert ask(petr).status_code == 201
    rid = str(rows(db)[0].id)
    url = f"/api/admin/deletion-requests/{rid}/reopen"
    assert boss.post(url, headers=H).status_code == 409  # new: возвращать нечего
    boss.post(f"/api/admin/deletion-requests/{rid}/decline", json={"note": "нет"}, headers=H)
    assert boss.post(url, headers=H).json() == {"error": "bad_transition"}
    assert boss.post("/api/admin/deletion-requests/not-an-id/reopen", headers=H).status_code == 404
    assert boss.post(f"/api/admin/deletion-requests/{uuid.uuid4()}/reopen", headers=H).status_code == 404
    assert hold_of(db, cid(petr)) is None


def test_reopen_needs_super_admin(boss, petr, anna, gw, db):
    assert ask(petr).status_code == 201
    rid = str(rows(db)[0].id)
    boss.post(f"/api/admin/deletion-requests/{rid}/approve", json={}, headers=H)
    url = f"/api/admin/deletion-requests/{rid}/reopen"
    anon = TestClient(app)
    assert anon.post(url, headers=H).status_code == 401
    assert petr.post(url, headers=H).json() == {"error": "admin_only"}  # владелец клиента вернуть заявку не может
    olga = person(gw, "3003", "olga", "code-2")
    boss.post("/api/admin/admins", json={"login": "olga"}, headers=H)
    sign_in(olga)  # выдача роли закрыла прежний сеанс
    assert olga.post(url, headers=H).json() == {"error": "super_admin_only"}
    assert hold_of(db, cid(petr)) == "deletion_approved"


def test_reopen_of_request_of_vanished_client_is_409(boss, petr, db):
    assert ask(petr).status_code == 201
    rid = str(rows(db)[0].id)
    boss.post(f"/api/admin/deletion-requests/{rid}/approve", json={}, headers=H)
    db.execute(text("UPDATE deletion_request SET client_id = NULL"))
    db.commit()
    assert boss.post(f"/api/admin/deletion-requests/{rid}/reopen", headers=H).json() == {"error": "client_gone"}
