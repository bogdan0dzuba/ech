"""Расширенное приглашение клиента (решение 945, п. 7; миграция 0096): контакт и комментарий, условия пакета и начало
обслуживания «с регистрации», «с даты», «после активации».

Инварианты: имя и телефон переносятся в контакт клиента; вид, цена и срок пакета из приглашения; дни с отправки
приглашения не идут; при «после активации» пакет создает только кнопка раздела «finance», один раз; условия и цену
задает только раздел «finance», цену видит только он; журнал без имен, телефонов и комментариев.
"""
from datetime import timedelta

from sqlalchemy import select, text
from test_client_invites import URL, H, actions, age_sessions, boss, box, email_login, invite, other_admin, plan  # noqa: F401

from echo_api import client_invites as ci
from echo_api import service_package as sp
from echo_api.models import AccessGrant, AppUser, Client, Membership, ServicePackage, now

PRICE = 1_230_000  # 12 300 ₽ в копейках: пример, не цена владельца


def owned_client(db, email):
    user = db.scalar(select(AppUser).where(AppUser.email == email))
    return db.scalar(select(Membership.client_id).where(Membership.user_id == user.id, Membership.role == "owner"))


def package(db, cid):
    db.expire_all()
    return db.scalar(select(ServicePackage).where(ServicePackage.client_id == cid, ServicePackage.closed_at.is_(None)))


def test_contact_note_and_paid_terms_move_to_client_at_signup(boss, box, db):  # noqa: F811 - фикстуры из импорта
    p = plan(db)
    r = invite(boss, company="ООО Ромашка", contact_name=" Анна  Петрова ", contact_phone="+7 (999) 123-45-67",
               note="Пришла с вебинара", plan_id=str(p.id), kind="paid", price_minor=PRICE, months=6)
    assert r.status_code == 201, r.text
    item = r.json()["item"]
    assert (item["contact_name"], item["contact_phone"], item["note"], item["kind"], item["price_minor"],
            item["term_months"], item["start_mode"]) == (
        "Анна Петрова", "+7 (999) 123-45-67", "Пришла с вебинара", "paid", PRICE, 6, "signup")
    assert "Анна" not in box.sent[-1][2] and "вебинара" not in box.sent[-1][2]  # в письмо клиенту не уходят
    _, r = email_login(box, "shop@mail.ru")
    assert r.status_code == 200, r.text
    cid = owned_client(db, "shop@mail.ru")
    client = db.get(Client, cid)
    assert (client.contact_name, client.contact_phone) == ("Анна Петрова", "+7 (999) 123-45-67")
    pkg = package(db, cid)
    assert (pkg.kind, pkg.price_minor, pkg.term_months, pkg.started_on, pkg.ends_on) == (
        "paid", PRICE, 6, sp.today(), None)
    used = [d for a, d in actions(db) if a == "client.invite_used"]
    assert used[0]["contact"] is True and used[0]["plan"] == "assigned"
    for action, detail in actions(db):
        for secret in ("Анна", "123-45", "вебинара", str(PRICE)):
            assert secret not in str(detail), (action, secret)
    db.expire_all()
    assert db.scalar(select(AccessGrant.package_applied_at)) is not None
    # после переноса источник контакта только клиент: в приглашении копии нет
    [row] = boss.get(URL).json()["items"]
    assert (row["status"], row["contact_name"], row["contact_phone"], row["note"]) == (
        "registered", None, None, "Пришла с вебинара")


def test_trial_days_and_future_start_date(boss, box, db):  # noqa: F811 - фикстуры из импорта
    p = plan(db)
    start = sp.today() + timedelta(days=5)
    r = invite(boss, plan_id=str(p.id), kind="trial", trial_days=14, start_mode="date", start_on=start.isoformat())
    assert r.status_code == 201, r.text
    _, r = email_login(box, "shop@mail.ru")
    pkg = package(db, owned_client(db, "shop@mail.ru"))
    assert (pkg.kind, pkg.price_minor, pkg.started_on, pkg.ends_on) == (
        "trial", None, start, start + timedelta(days=13))


def test_start_date_passed_before_signup_starts_on_signup_day(boss, box, db):  # noqa: F811 - фикстуры из импорта
    """Дни до регистрации не идут: дата начала из приглашения прошла, обслуживание начинается в день регистрации."""
    p = plan(db)
    assert invite(boss, plan_id=str(p.id), kind="free", months=2, start_mode="date",
                  start_on=sp.today().isoformat()).status_code == 201
    db.execute(text("UPDATE access_grant SET start_on = start_on - 10"))
    db.commit()
    _, r = email_login(box, "shop@mail.ru")
    pkg = package(db, owned_client(db, "shop@mail.ru"))
    assert (pkg.kind, pkg.term_months, pkg.started_on, pkg.price_minor) == ("free", 2, sp.today(), None)


def test_after_admin_activation_waits_then_activates_once(boss, box, db):  # noqa: F811 - фикстуры из импорта
    p = plan(db)
    assert invite(boss, plan_id=str(p.id), price_minor=PRICE, start_mode="admin").status_code == 201
    _, r = email_login(box, "shop@mail.ru")
    assert r.status_code == 200
    cid = owned_client(db, "shop@mail.ru")
    assert package(db, cid) is None
    view = boss.get(f"/api/admin/clients/{cid}/package").json()
    pending = view["pending_activation"]
    assert (pending["plan_title"], pending["kind"], pending["price_minor"], pending["term_months"]) == (
        "Старт", "paid", PRICE, 3)
    used = [d for a, d in actions(db) if a == "client.invite_used"]
    assert used[0]["plan"] == "awaiting_activation"
    r = boss.post(f"/api/admin/clients/{cid}/package/activate", headers=H)
    assert r.status_code == 201, r.text
    assert r.json()["pending_activation"] is None
    pkg = package(db, cid)
    assert (pkg.kind, pkg.price_minor, pkg.started_on) == ("paid", PRICE, sp.today())
    again = boss.post(f"/api/admin/clients/{cid}/package/activate", headers=H)
    assert (again.status_code, again.json()) == (409, {"error": "nothing_to_activate"})
    assert db.scalar(select(ServicePackage.id).where(ServicePackage.client_id == cid).offset(1)) is None


def test_manual_assignment_replaces_waiting_activation(boss, box, db):  # noqa: F811 - фикстуры из импорта
    p = plan(db)
    assert invite(boss, plan_id=str(p.id), start_mode="admin").status_code == 201
    email_login(box, "shop@mail.ru")
    cid = owned_client(db, "shop@mail.ru")
    r = boss.put(f"/api/admin/clients/{cid}/package", headers=H,
                 json={"plan_id": str(p.id), "started_on": sp.today().isoformat(), "kind": "free"})
    assert r.status_code == 201, r.text
    assert r.json()["pending_activation"] is None
    assert boss.post(f"/api/admin/clients/{cid}/package/activate", headers=H).json() == {
        "error": "nothing_to_activate"}


def test_activation_of_other_client_is_refused(boss, box, db):  # noqa: F811 - фикстуры из импорта
    """Ожидание принадлежит только первому клиенту человека: чужой клиент (владелец super_admin) активировать нечего."""
    p = plan(db)
    assert invite(boss, plan_id=str(p.id), start_mode="admin").status_code == 201
    email_login(box, "shop@mail.ru")
    other = db.scalar(select(Client.id).where(Client.id != owned_client(db, "shop@mail.ru")))
    assert boss.post(f"/api/admin/clients/{other}/package/activate", headers=H).json() == {
        "error": "nothing_to_activate"}


def test_clients_section_sets_contact_but_not_terms_and_sees_no_price(boss, box, db, gw):  # noqa: F811 - фикстуры из импорта
    p = plan(db)
    assert invite(boss, "first@mail.ru", plan_id=str(p.id), price_minor=PRICE).status_code == 201
    olga = other_admin(gw, db)
    r = invite(olga, contact_name="Анна", note="перезвонить")
    assert r.status_code == 201, r.text
    assert "price_minor" not in r.json()["item"]
    for terms in ({"kind": "free"}, {"start_mode": "admin"}, {"price_minor": PRICE}, {"months": 2}):
        r = invite(olga, "next@mail.ru", **terms)
        assert (r.status_code, r.json()) == (403, {"error": "section_closed"}), terms
    listed = olga.get(URL).json()
    assert listed["plans"] == [] and all("price_minor" not in i for i in listed["items"])
    first = next(i for i in listed["items"] if i["email"] == "first@mail.ru")
    assert (first["plan_title"], first["kind"]) == ("Старт", "paid")


def test_terms_validation(boss, db):  # noqa: F811 - фикстуры из импорта
    p = plan(db)
    pid = str(p.id)
    today = sp.today()
    cases = [
        ({"kind": "free"}, "terms_without_plan"),
        ({"plan_id": pid, "kind": "free", "price_minor": PRICE}, "bad_price"),
        ({"plan_id": pid, "price_minor": 0}, "bad_price"),
        ({"plan_id": pid, "kind": "trial"}, "trial_needs_days"),
        ({"plan_id": pid, "kind": "trial", "trial_days": 367}, "trial_needs_days"),
        ({"plan_id": pid, "kind": "trial", "trial_days": 7, "months": 1}, "bad_term"),
        ({"plan_id": pid, "trial_days": 7}, "bad_term"),
        ({"plan_id": pid, "months": 37}, "bad_term"),
        ({"plan_id": pid, "kind": "gift"}, "bad_kind"),
        ({"plan_id": pid, "start_mode": "later"}, "bad_start_mode"),
        ({"plan_id": pid, "start_mode": "date"}, "bad_start"),
        ({"plan_id": pid, "start_mode": "date", "start_on": (today - timedelta(days=1)).isoformat()}, "bad_start"),
        ({"plan_id": pid, "start_mode": "date", "start_on": (today + timedelta(days=401)).isoformat()}, "bad_start"),
        ({"plan_id": pid, "start_mode": "date", "start_on": "2026-13-01"}, "bad_start"),
        ({"plan_id": pid, "start_on": today.isoformat()}, "bad_start"),
        ({"contact_phone": "позвонить"}, "bad_phone"),
        ({"contact_name": "https://evil.example"}, "bad_name"),
        ({"note": "я" * 501}, "invalid_note"),
        ({"note": "a\x00b"}, "invalid_note"),
    ]
    for body, code in cases:
        r = invite(boss, **body)
        assert r.json() == {"error": code}, (body, r.text)
    assert db.scalar(select(AccessGrant.id)) is None


def test_old_invite_rows_assign_paid_from_plan(db):
    """Строка до миграции 0096 условий не хранит: платный пакет по тарифу, как раньше."""
    grant = AccessGrant(kind=ci.KIND, identity="email:x@mail.ru", plan_id=None)
    assert ci._package_args(grant, sp.today()) == {"kind": "paid"}
    assert ci.start_day(grant, sp.today()) == sp.today()


def test_check_constraints_keep_terms_on_client_invites_only(db):
    for sql in ("INSERT INTO access_grant (id, kind, identity, label, mail_count, note) "
                "VALUES (gen_random_uuid(), 'signup', 'email:a@mail.ru', '', 0, 'x')",
                "INSERT INTO access_grant (id, kind, identity, label, mail_count, expires_at, package_kind) "
                "VALUES (gen_random_uuid(), 'client_invite', 'email:b@mail.ru', '', 0, now(), 'trial')",
                "INSERT INTO access_grant (id, kind, identity, label, mail_count, expires_at, start_mode) "
                "VALUES (gen_random_uuid(), 'client_invite', 'email:c@mail.ru', '', 0, now(), 'date')",
                "INSERT INTO access_grant (id, kind, identity, label, mail_count, expires_at, package_kind, "
                "price_minor) VALUES (gen_random_uuid(), 'client_invite', 'email:d@mail.ru', '', 0, now(), 'free', 5)"):
        try:
            db.execute(text(sql))
            db.commit()
        except Exception:  # noqa: BLE001 - ожидаем отказ CHECK
            db.rollback()
        else:
            raise AssertionError(sql)


def test_existing_person_login_with_waiting_invite_gets_no_activation(boss, box, db):  # noqa: F811 - фикстуры из импорта
    """Вход уже существующего человека гасит приглашение, но клиента не создает: у его клиента нет ожидания, активация
    условий чужого приглашения невозможна (приемка PR 990, С1)."""
    p = plan(db)
    assert invite(boss, company="Чужая", plan_id=str(p.id), price_minor=PRICE, start_mode="admin").status_code == 201
    u = AppUser(email="shop@mail.ru", email_verified_at=now(), display_name="shop")
    cl = Client(name="Свой", slug="c-own00002")
    db.add_all([u, cl])
    db.flush()
    db.add(Membership(user_id=u.id, client_id=cl.id, role="owner"))
    db.commit()
    cid = cl.id
    _, r = email_login(box, "shop@mail.ru")
    assert r.status_code == 200
    assert boss.get(f"/api/admin/clients/{cid}/package").json()["pending_activation"] is None
    r = boss.post(f"/api/admin/clients/{cid}/package/activate", headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "nothing_to_activate"})
    assert package(db, cid) is None


def test_waiting_stays_with_invited_client_not_owners_other_project(boss, box, db):  # noqa: F811 - фикстуры из импорта
    """Ожидание принадлежит клиенту, созданному приглашением: второй проект владельца его не получает, даже когда
    членство в первом снято."""
    p = plan(db)
    assert invite(boss, plan_id=str(p.id), start_mode="admin").status_code == 201
    email_login(box, "shop@mail.ru")
    first = owned_client(db, "shop@mail.ru")
    user = db.scalar(select(AppUser).where(AppUser.email == "shop@mail.ru"))
    second = Client(name="Второй", slug="c-second01")
    db.add(second)
    db.flush()
    db.add(Membership(user_id=user.id, client_id=second.id, role="owner"))
    db.execute(text("DELETE FROM membership WHERE client_id = :c"), {"c": first})
    db.commit()
    assert boss.get(f"/api/admin/clients/{second.id}/package").json()["pending_activation"] is None
    assert boss.get(f"/api/admin/clients/{first}/package").json()["pending_activation"] is not None


def test_signup_mode_with_refused_plan_is_not_waiting(boss, box, db):  # noqa: F811 - фикстуры из импорта
    """«С регистрации», а назначение отказало (тариф выключен): это не ожидание активации, кнопки нет."""
    p = plan(db)
    assert invite(boss, plan_id=str(p.id)).status_code == 201
    db.execute(text("UPDATE service_plan SET active = false"))
    db.commit()
    email_login(box, "shop@mail.ru")
    cid = owned_client(db, "shop@mail.ru")
    assert boss.get(f"/api/admin/clients/{cid}/package").json()["pending_activation"] is None


def test_activation_needs_login_within_ten_minutes(boss, box, db):  # noqa: F811 - фикстуры из импорта
    p = plan(db)
    assert invite(boss, plan_id=str(p.id), start_mode="admin").status_code == 201
    email_login(box, "shop@mail.ru")
    cid = owned_client(db, "shop@mail.ru")
    age_sessions(db, 11)
    r = boss.post(f"/api/admin/clients/{cid}/package/activate", headers=H)
    assert (r.status_code, r.json()) == (403, {"error": "reauth_required"})
    assert package(db, cid) is None


def test_resend_by_clients_section_hides_price(boss, box, db, gw):  # noqa: F811 - фикстуры из импорта
    p = plan(db)
    item = invite(boss, plan_id=str(p.id), price_minor=PRICE).json()["item"]
    assert item["price_minor"] == PRICE
    olga = other_admin(gw, db)
    db.execute(text("UPDATE access_grant SET mail_sent_at = now() - interval '11 minutes'"))
    db.commit()
    r = olga.post(f"{URL}/{item['id']}/resend", headers=H)
    assert r.status_code == 200, r.text
    assert "price_minor" not in r.json()["item"] and r.json()["item"]["kind"] == "paid"
