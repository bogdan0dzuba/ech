"""Стартовая страница сотрудника (Issue #1671): выбор хранится у человека, прав не дает и клиенту не нужен."""
import pytest
from helpers import ORIGIN, sign_in
from sqlalchemy import text

H = {"Origin": ORIGIN}
URL = "/api/account/start-page"


@pytest.fixture
def staff(web, db):
    sign_in(web)
    db.execute(text("UPDATE app_user SET platform_role = 'admin'"))
    db.commit()
    return web


def shown(web):
    return web.get("/api/me").json()["start_page"]


def test_choice_is_kept_and_can_be_dropped(staff):
    assert shown(staff) is None
    r = staff.put(URL, json={"page": "receipts"}, headers=H)
    assert (r.status_code, r.json()) == (200, {"start_page": "receipts"})
    assert shown(staff) == "receipts"
    assert staff.put(URL, json={"page": None}, headers=H).status_code == 200
    assert shown(staff) is None


@pytest.mark.parametrize("body", [
    {}, {"page": ""}, {"page": "a" * 33}, {"page": "/admin/team"}, {"page": "Клиенты"}, {"page": "team\n"}, {"page": 1},
    {"page": "team", "user_id": "x"},
])
def test_only_a_short_key_is_accepted(staff, body):
    staff.put(URL, json={"page": "leads"}, headers=H)
    assert staff.put(URL, json=body, headers=H).status_code == 422
    assert shown(staff) == "leads"


def test_choice_opens_nothing(staff, db):
    assert staff.put(URL, json={"page": "team"}, headers=H).status_code == 200
    assert "team" not in staff.get("/api/me").json()["admin_sections"]


def test_client_has_no_start_page(staff, db):
    staff.put(URL, json={"page": "leads"}, headers=H)
    db.execute(text("UPDATE app_user SET platform_role = 'client'"))  # роль сняли, выбор в базе остался
    db.commit()
    assert shown(staff) is None
    r = staff.put(URL, json={"page": "clients"}, headers=H)
    assert (r.status_code, r.json()) == (403, {"error": "admin_only"})


def test_only_own_choice_changes(staff, db):
    db.execute(text("INSERT INTO app_user (id, email, display_name, platform_role, created_at, start_page) "
                    "VALUES (gen_random_uuid(), 'other@example.ru', 'Другой', 'admin', now(), 'log')"))
    db.commit()
    staff.put(URL, json={"page": "leads"}, headers=H)
    assert db.scalar(text("SELECT start_page FROM app_user WHERE display_name = 'Другой'")) == "log"


def test_login_is_required(web):
    assert web.put(URL, json={"page": "clients"}, headers=H).status_code == 401


def test_support_mode_neither_shows_nor_changes_it(staff, db):
    staff.put(URL, json={"page": "leads"}, headers=H)
    db.execute(text("UPDATE app_user SET platform_role = 'super_admin'"))
    client = db.execute(text("INSERT INTO client (id, name, slug, created_at) "
                             "VALUES (gen_random_uuid(), 'Другой', 'other', now()) RETURNING id")).scalar()
    db.commit()
    r = staff.post("/api/support/start", json={"client_id": str(client), "reason": "Проверка заявки"}, headers=H)
    assert r.status_code == 200, r.text
    assert shown(staff) is None
    assert staff.put(URL, json={"page": "team"}, headers=H).status_code == 403
    db.rollback()
    assert db.scalar(text("SELECT start_page FROM app_user WHERE platform_role = 'super_admin'")) == "leads"
