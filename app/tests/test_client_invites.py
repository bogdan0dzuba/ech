"""Приглашение клиента из раздела «Клиенты» админки (миграция 0083, echo_api.client_invites).

Инварианты: приглашение допускает регистрацию ровно своему адресу при закрытой регистрации; ссылка в письме доступа
не дает (вход кодом на адрес); существующий аккаунт не приглашается и не меняется; при регистрации переносятся
название компании и тариф; повторная отправка с паузой и пределом, общий предел писем в час; отмена закрывает допуск;
доступ по разделу «clients», тариф у того, кто назначает тарифы; журнал без адресов.
"""
import uuid
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from sqlalchemy import select, text

from echo_api import client_invite_mail, client_invites, mail, work_access
from echo_api import service_package as sp
from echo_api import yandex_oauth as y
from echo_api.email_routes import get_mailer
from echo_api.main import app
from echo_api.models import (
    AccessGrant,
    AppUser,
    Client,
    Membership,
    PlatformAuditLog,
    ServicePackage,
    ServicePlan,
    now,
)

H = {"Origin": ORIGIN}
URL = "/api/admin/client-invites"


class Mailbox:
    def __init__(self):
        self.sent = []
        self.fail = None

    def __call__(self, to, subject, body, html=None):
        if self.fail:
            raise self.fail
        assert html and html.startswith("<!")  # оформленная версия уходит вместе с текстовой
        self.sent.append((to, subject, body))

    def code(self, to):
        for addr, _, body in reversed(self.sent):
            if addr == to and "Echo AI: " in body:
                return body.split("Echo AI: ", 1)[1][:6]
        raise AssertionError("кода нет")


@pytest.fixture
def box(web, monkeypatch):
    """Один ящик для кодов входа и для писем приглашений; настоящий Postbox не вызывается."""
    monkeypatch.setenv("ECHO_EMAIL_LOGIN", "on")
    monkeypatch.setenv("POSTBOX_KEY_ID", "id")
    monkeypatch.setenv("POSTBOX_KEY_SECRET", "secret")
    monkeypatch.setenv("POSTBOX_FROM", "noreply@echo-ai.tech")
    monkeypatch.setenv("ECHO_ADMIN_INVITE_MAIL", "on")
    b = Mailbox()
    app.dependency_overrides[get_mailer] = lambda: b
    app.dependency_overrides[client_invite_mail.get_mailer] = lambda: b
    return b


@pytest.fixture
def boss(web, box, monkeypatch):
    """Владелец super_admin, регистрация закрыта: попасть в кабинет можно только по приглашению."""
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    monkeypatch.setenv("ECHO_SIGNUP", "closed")
    sign_in(web)
    return web


def other_admin(gw, db, uid="5005", login="olga", sections=("clients", "articles")):
    gw.info = y.YandexUser(uid, login, "Ольга")
    c = TestClient(app, follow_redirects=False)
    db.execute(text("INSERT INTO app_user (id, yandex_uid, yandex_login, display_name, platform_role, created_at) "
                    "VALUES (gen_random_uuid(), :u, :l, 'Ольга', 'admin', now())"), {"u": uid, "l": login})
    db.execute(text("INSERT INTO admin_access (user_id, section, granted_at) SELECT id, s, now() FROM app_user, "
                    "unnest(CAST(:s AS text[])) AS s WHERE yandex_uid = :u"), {"u": uid, "s": list(sections)})
    db.commit()
    sign_in(c)
    return c


def invite(c, email="shop@mail.ru", **extra):
    return c.post(URL, json={"email": email, **extra}, headers=H)


def email_login(box, email):
    c = TestClient(app, follow_redirects=False)
    r = c.post("/auth/email/start", json={"email": email, "consent": True}, headers=H)
    assert r.status_code == 200, r.text
    try:
        code = box.code(email)
    except AssertionError:
        return c, None
    r = c.post("/auth/email/verify", json={"code": code, "offer": True}, headers=H)
    return c, r


def plan(db, title="Старт", active=True):
    p = ServicePlan(title=title, articles_per_month=4, term_months=3, active=active)
    db.add(p)
    db.commit()
    return p


def actions(db):
    db.expire_all()
    return [(a, d) for a, d in db.execute(select(PlatformAuditLog.action, PlatformAuditLog.detail)
                                          .order_by(PlatformAuditLog.id))]


# ---- создание и письмо ------------------------------------------------------------------------------------------

def test_invite_sends_one_mail_without_token_and_lists_as_invited(boss, box, db):
    r = invite(boss, " Shop@Mail.ru ", company="ООО Ромашка", site_url="romashka.ru")
    assert r.status_code == 201, r.text
    item = r.json()["item"]
    assert (item["email"], item["company"], item["site_url"], item["status"], item["mail_status"]) == (
        "shop@mail.ru", "ООО Ромашка", "https://romashka.ru", "invited", "accepted")
    assert item["mail_count"] == 1 and item["client_id"] is None
    [(to, subject, body)] = box.sent
    assert to == "shop@mail.ru" and subject == "Приглашение в Echo AI"
    assert "сайт компании «ООО Ромашка»" in body and "/login" in body
    assert "token" not in body and "?" not in body.split("/login", 1)[1].split()[0]  # в ссылке ничего, кроме адреса
    listed = boss.get(URL).json()
    assert [i["email"] for i in listed["items"]] == ["shop@mail.ru"] and listed["ttl_days"] == 14
    # журнал без адреса и без названия компании
    for action, detail in actions(db):
        assert "shop@mail.ru" not in str(detail) and "Ромашка" not in str(detail), action
    assert [a for a, _ in actions(db)][-3:] == ["client.invite", "client.invite_mail", "client.invite_mail_result"]


@pytest.mark.parametrize("raw,code", [
    ("ivan-petrov", "invalid_email"), ("", "invalid_email"), ("a@b", "invalid_email"), ("x y@mail.ru", "invalid_email"),
])
def test_invalid_email(boss, raw, code):
    r = invite(boss, raw)
    assert (r.status_code, r.json()) == (400, {"error": code})


def test_invalid_site_and_company(boss):
    assert invite(boss, site_url="127.0.0.1").json() == {"error": "invalid_site"}
    assert invite(boss, company="a\x00b").json() == {"error": "invalid_company"}
    assert invite(boss, company="я" * 201).json() == {"error": "invalid_company"}
    # название уходит в письмо на чужой адрес: ссылок и адресов в нем нет (приемка С2)
    for bad in ("Ромашка». Оплатите счет: https://evil.example/pay", "www.evil.example", "Пишите на x@evil.example",
                "Оплатите: evil.example/pay", "evil.example:8080/pay", "1.2.3.4/pay", "evil.example?x=1",
                "evil.example#x", "оплата.рф/счет", "https：//evil", "x＠evil", "evil。example/pay",
                "evil.example./pay", "Ром\u202eашка"):
        assert invite(boss, company=bad).json() == {"error": "invalid_company"}, bad


@pytest.mark.parametrize("name", ["shop.ru", "ООО «Ромашка» (romashka.ru)", "А. Б. Иванов и сыновья", "Кто? Мы!",
                                  "Опт/розница 24/7", "ООО Ромашка/Лютик", "Салон №1", "ИП И.И.Иванов/Салон",
                                  "Автосервис ул.Ленина/2", "Склад №1.5/2"])
def test_ordinary_company_names_are_accepted(boss, name):
    r = invite(boss, company=name)
    assert r.status_code == 201 and r.json()["item"]["company"] == name


def test_list_shows_the_stage_of_a_registered_client(boss, box, db):
    """Этап вошедшего клиента виден прямо в списке приглашений (Issue #915), у ждущего его нет."""
    assert invite(boss, "wait@mail.ru").status_code == invite(boss).status_code == 201
    client_web, _ = email_login(box, "shop@mail.ru")

    def stages():
        return {i["email"]: i["stage"] for i in boss.get(URL).json()["items"]}

    assert stages() == {"shop@mail.ru": "registered", "wait@mail.ru": None}
    r = client_web.put("/api/site", json={"url": "https://romashka.example", "engine": "tilda"}, headers=H)
    assert r.status_code == 200, r.text
    assert stages()["shop@mail.ru"] == "site_added"
    listed = boss.get("/api/admin/clients").json()["items"]
    assert [c["stage"] for c in listed if c["name"] == "shop"] == ["site_added"]


def test_existing_account_is_not_invited_and_invite_is_not_duplicated(boss, box, db):
    assert invite(boss).status_code == 201
    assert (invite(boss, "SHOP@mail.ru").status_code, invite(boss).json()) == (409, {"error": "already_invited"})
    # владелец уже зарегистрирован через Яндекс ID: его ящик на Яндексе это тот же человек
    r = invite(boss, "ivan@yandex.ru")
    assert (r.status_code, r.json()) == (409, {"error": "already_registered"})
    assert len(box.sent) == 1


# ---- регистрация по приглашению ----------------------------------------------------------------------------------

def test_invited_address_registers_when_signup_is_closed_and_gets_company_and_plan(boss, box, db):
    p = plan(db)
    assert invite(boss, company="ООО Ромашка", plan_id=str(p.id)).status_code == 201
    # постороннему письма с кодом нет: регистрация закрыта
    _, r = email_login(box, "stranger@mail.ru")
    assert r is None
    client_web, r = email_login(box, "shop@mail.ru")
    assert r.status_code == 200, r.text
    user = db.scalar(select(AppUser).where(AppUser.email == "shop@mail.ru"))
    cid = db.scalar(select(Membership.client_id).where(Membership.user_id == user.id, Membership.role == "owner"))
    db.expire_all()
    assert db.get(Client, cid).name == "ООО Ромашка"
    pkg = db.scalar(select(ServicePackage).where(ServicePackage.client_id == cid))
    assert (pkg.plan_id, pkg.plan_title, pkg.created_by) == (p.id, "Старт", None)
    [item] = boss.get(URL).json()["items"]
    assert (item["status"], item["client_id"], item["client_name"], item["can_resend"]) == (
        "registered", str(cid), "ООО Ромашка", False)
    used = [d for a, d in actions(db) if a == "client.invite_used"]
    assert used == [{"client_id": str(cid), "created": True, "company": True, "contact": False, "plan": "assigned"}]
    # приглашение одноразовое: повторный вход не меняет ничего, отменить нельзя
    assert boss.delete(f"{URL}/{item['id']}", headers=H).json() == {"error": "already_registered"}
    assert boss.post(f"{URL}/{item['id']}/resend", headers=H).json() == {"error": "already_registered"}


def test_inactive_plan_does_not_block_registration(boss, box, db):
    p = plan(db)
    assert invite(boss, plan_id=str(p.id)).status_code == 201
    db.execute(text("UPDATE service_plan SET active = false"))
    db.commit()
    _, r = email_login(box, "shop@mail.ru")
    assert r.status_code == 200
    assert db.scalar(select(ServicePackage.id)) is None
    used = [d for a, d in actions(db) if a == "client.invite_used"]
    assert used[0]["plan"] == "plan_inactive"


def test_yandex_mailbox_invite_admits_yandex_id(boss, box, db, gw):
    assert invite(boss, "Petr.Ivanov@yandex.ru", company="Петр").status_code == 201
    gw.info = y.YandexUser("7007", "petr-ivanov", "Петр Иванов")
    c = TestClient(app, follow_redirects=False)
    r = sign_in(c)
    assert "auth_error" not in r.headers["location"]
    [item] = boss.get(URL).json()["items"]
    assert item["status"] == "registered" and item["client_name"] == "Петр"


def test_existing_person_login_uses_invite_but_keeps_own_client(boss, box, db):
    assert invite(boss).status_code == 201
    # человек появился мимо приглашения (например, в открытом режиме или привязал адрес): его клиента не меняем
    u = AppUser(email="shop@mail.ru", email_verified_at=now(), display_name="shop")
    cl = Client(name="Свой", slug="c-own00001")
    db.add_all([u, cl])
    db.flush()
    db.add(Membership(user_id=u.id, client_id=cl.id, role="owner"))
    db.commit()
    _, r = email_login(box, "shop@mail.ru")
    assert r.status_code == 200
    db.expire_all()
    assert db.get(Client, cl.id).name == "Свой"
    used = [d for a, d in actions(db) if a == "client.invite_used"]
    assert used == [{"client_id": None, "created": False, "company": False, "contact": False, "plan": None}]


def test_cancel_closes_registration(boss, box, db):
    item = invite(boss).json()["item"]
    assert boss.delete(f"{URL}/{item['id']}", headers=H).status_code == 204
    assert boss.get(URL).json()["items"] == []
    box.sent.clear()
    _, r = email_login(box, "shop@mail.ru")
    assert r is None and box.sent == []
    assert boss.delete(f"{URL}/{item['id']}", headers=H).status_code == 404


def test_expired_invite_does_not_admit_and_resend_renews_it(boss, box, db):
    item = invite(boss).json()["item"]
    db.execute(text("UPDATE access_grant SET expires_at = now() - interval '1 minute', "
                    "mail_sent_at = now() - interval '1 hour'"))
    db.commit()
    assert boss.get(URL).json()["items"][0]["status"] == "expired"
    box.sent.clear()
    _, r = email_login(box, "shop@mail.ru")
    assert r is None
    r = boss.post(f"{URL}/{item['id']}/resend", headers=H)
    assert r.status_code == 200, r.text
    assert (r.json()["item"]["status"], r.json()["item"]["mail_count"]) == ("invited", 2)
    db.execute(text("UPDATE email_challenge SET created_at = created_at - interval '2 minutes'"))
    db.commit()
    _, r = email_login(box, "shop@mail.ru")
    assert r.status_code == 200
    # истекшее приглашение можно заменить новым
    item2 = invite(boss, "new@mail.ru").json()["item"]
    db.execute(text("UPDATE access_grant SET expires_at = now() - interval '1 minute' WHERE id = :i"),
               {"i": item2["id"]})
    db.commit()
    assert invite(boss, "new@mail.ru").status_code == 201


# ---- пределы писем ----------------------------------------------------------------------------------------------

def test_resend_pause_and_limit(boss, box, db):
    item = invite(boss).json()["item"]
    r = boss.post(f"{URL}/{item['id']}/resend", headers=H)
    assert (r.status_code, r.json()) == (429, {"error": "resend_too_soon"})
    for n in range(2, client_invite_mail.MAX_PER_INVITE + 1):
        db.execute(text("UPDATE access_grant SET mail_sent_at = now() - interval '11 minutes'"))
        db.commit()
        r = boss.post(f"{URL}/{item['id']}/resend", headers=H)
        assert r.json()["item"]["mail_count"] == n, r.text
    db.execute(text("UPDATE access_grant SET mail_sent_at = now() - interval '11 minutes'"))
    db.commit()
    r = boss.post(f"{URL}/{item['id']}/resend", headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "resend_limit"})
    assert len(box.sent) == client_invite_mail.MAX_PER_INVITE


def test_hourly_cap_keeps_invite_without_mail(boss, box, db, monkeypatch):
    monkeypatch.setattr(client_invite_mail, "MAX_PER_HOUR", 2)
    assert [invite(boss, f"c{i}@mail.ru").json()["item"]["mail_status"] for i in range(3)] == [
        "accepted", "accepted", "rate_limited"]
    assert len(box.sent) == 2
    # допуск есть и без письма
    _, r = email_login(box, "c2@mail.ru")
    assert r.status_code == 200


def test_mail_switch_off_and_rejected(boss, box, db, monkeypatch):
    monkeypatch.setenv("ECHO_ADMIN_INVITE_MAIL", "off")
    # Один и тот же срок должен иметь одинаковую запись до и после чтения из PostgreSQL.
    monkeypatch.setattr(client_invites, "now", lambda: now().astimezone(sp.MSK))
    item = invite(boss).json()["item"]
    assert item["expires_at"].endswith("+00:00")
    assert (item["mail_status"], item["mail_count"], box.sent) == ("disabled", 0, [])
    # без письма повтор срок не продлевает: иначе продление без паузы и предела (приемка С4)
    for _ in range(3):
        again = boss.post(f"{URL}/{item['id']}/resend", headers=H).json()["item"]
        assert (again["mail_status"], again["mail_count"], again["expires_at"]) == (
            "disabled", 0, item["expires_at"])
    monkeypatch.setenv("ECHO_ADMIN_INVITE_MAIL", "on")
    box.fail = mail.MailRejected("x")
    assert invite(boss, "b@mail.ru").json()["item"]["mail_status"] == "rejected"
    box.fail = RuntimeError("boom shop@mail.ru")
    assert invite(boss, "c@mail.ru").json()["item"]["mail_status"] == "unknown"
    assert "boom" not in str(actions(db))


def test_mail_is_not_sent_for_invite_cancelled_before_send(boss, box, db, monkeypatch):
    original = client_invite_mail.complete

    def cancel_first(session, gid, *a, **k):
        session.execute(text("DELETE FROM access_grant WHERE id = :i"), {"i": gid})
        session.commit()
        return original(session, gid, *a, **k)

    monkeypatch.setattr(client_invite_mail, "complete", cancel_first)
    r = invite(boss)
    assert r.status_code == 201 and r.json()["item"]["mail_status"] == "inactive"
    assert box.sent == []


# ---- доступ ------------------------------------------------------------------------------------------------------

def test_access_by_section_and_plan_needs_tariff_right(boss, box, db, gw, monkeypatch):
    p = plan(db)
    staff = other_admin(gw, db)
    listed = staff.get(URL).json()
    assert (listed["can_set_plan"], listed["plans"]) == (False, [])
    assert invite(staff, "a@mail.ru").status_code == 201
    r = invite(staff, "b@mail.ru", plan_id=str(p.id))
    assert (r.status_code, r.json()) == (403, {"error": "section_closed"})
    closed = other_admin(gw, db, "6006", "anna", sections=("articles",))
    for r in (closed.get(URL), invite(closed, "c@mail.ru")):
        assert (r.status_code, r.json()) == (403, {"error": "section_closed"})
    gw.info = y.YandexUser("8008", "client-x", "Клиент")
    monkeypatch.setenv("ECHO_SIGNUP", "open")
    client = TestClient(app, follow_redirects=False)
    sign_in(client)
    assert (client.get(URL).status_code, client.get(URL).json()) == (403, {"error": "admin_only"})
    anon = TestClient(app, follow_redirects=False)
    assert anon.get(URL).status_code == 401
    fin = other_admin(gw, db, "9009", "petr", sections=("clients", "finance"))
    listed = fin.get(URL).json()
    assert listed["can_set_plan"] is True and [x["title"] for x in listed["plans"]] == ["Старт"]
    assert invite(fin, "d@mail.ru", plan_id=str(p.id)).status_code == 201
    manager = other_admin(gw, db, "7007", "daria", sections=("clients", "service_packages"))
    assert manager.get(URL).json()["can_set_plan"] is True
    assert invite(manager, "e@mail.ru", plan_id=str(p.id)).status_code == 201


def test_closed_signup_admits_only_super_admin_invites(boss, box, db, gw, monkeypatch):
    """Режим «закрыта» остается выключателем: приглашение обычного админа при нем регистрацию не открывает, пока
    режим не сменят; приглашение суперадмина открывает (приемка С1, решение 894)."""
    staff = other_admin(gw, db)
    assert (staff.get(URL).json()["signup_closed"], boss.get(URL).json()["signup_closed"]) == (True, False)
    assert invite(staff, "a@mail.ru").status_code == 201
    assert invite(boss, "b@mail.ru").status_code == 201
    box.sent.clear()
    _, r = email_login(box, "a@mail.ru")
    assert r is None  # кода нет: регистрация закрыта
    _, r = email_login(box, "b@mail.ru")
    assert r.status_code == 200, r.text
    # суперадмин открыл регистрацию по списку: приглашение админа снова действует
    monkeypatch.setenv("ECHO_SIGNUP", "allowlist")
    assert staff.get(URL).json()["signup_closed"] is False
    db.execute(text("UPDATE email_challenge SET created_at = created_at - interval '2 minutes'"))
    db.commit()
    _, r = email_login(box, "a@mail.ru")
    assert r.status_code == 200, r.text
    # автор приглашения потерял роль суперадмина: при «закрыта» его приглашение тоже не действует
    monkeypatch.setenv("ECHO_SIGNUP", "closed")
    assert invite(boss, "c@mail.ru").status_code == 201
    box.sent.clear()
    db.execute(text("UPDATE app_user SET disabled_at = now() WHERE yandex_login = 'ivan'"))
    db.commit()
    _, r = email_login(box, "c@mail.ru")
    assert r is None


def test_plan_errors(boss, db):
    p = plan(db, active=False)
    assert invite(boss, plan_id=str(p.id)).json() == {"error": "plan_inactive"}
    assert invite(boss, plan_id="00000000-0000-0000-0000-000000000000").json() == {"error": "plan_not_found"}
    assert invite(boss, plan_id="nope").json() == {"error": "plan_not_found"}
    assert db.scalar(select(AccessGrant.id).where(AccessGrant.kind == "client_invite")) is None


@pytest.mark.parametrize("path", ["", "/prepare"])
def test_tariff_changed_while_the_form_was_open(boss, box, db, monkeypatch, path):
    """Цена приглашения и карточки берется из тарифа: если его поправили, пока форма открыта, человек это увидит."""
    if path:
        monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    p = plan(db)
    seen = {"articles_per_month": p.articles_per_month, "term_months": p.term_months, "price_minor": p.price_minor}
    p.price_minor = 777_000
    db.commit()
    body = {"email": "shop@mail.ru", "company": "Ромашка", "plan_id": str(p.id), "seen": seen,
            **({"start_on": sp.today().isoformat()} if path else {})}
    r = boss.post(URL + path, headers=H, json=body)
    assert (r.status_code, r.json()) == (409, {"error": "plan_changed"}) and box.sent == []
    assert db.scalar(select(AccessGrant.id).where(AccessGrant.kind == "client_invite")) is None
    assert db.scalar(select(ServicePackage.id)) is None
    body["seen"] = seen | {"price_minor": 777_000}
    assert boss.post(URL + path, headers=H, json=body).status_code == 201


def test_other_grant_kinds_cannot_carry_client_fields(db):
    from sqlalchemy.exc import IntegrityError

    db.add(AccessGrant(kind="signup", identity="email:x@mail.ru", company="X"))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()
    db.add(AccessGrant(kind="client_invite", identity="email:x@mail.ru"))  # без срока нельзя
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_signup_check_holds_invite_until_commit(boss, box, db):
    """Проверка допуска держит строку приглашения FOR SHARE до commit входа: отмена ждет конца регистрации и не
    теряет компанию и тариф между проверкой и погашением (приемка С3)."""
    from sqlalchemy.exc import OperationalError
    from sqlalchemy.orm import Session as OrmSession

    from echo_api import access
    from echo_api.config import get_settings

    assert invite(boss).status_code == 201
    signup = OrmSession(bind=db.get_bind())
    other = OrmSession(bind=db.get_bind())
    try:
        assert access.signup_allowed(signup, get_settings(), {"email:shop@mail.ru"}) is True
        other.execute(text("SET LOCAL lock_timeout = '200ms'"))
        with pytest.raises(OperationalError):
            other.execute(text("DELETE FROM access_grant WHERE kind = 'client_invite'"))
    finally:
        other.rollback()
        signup.rollback()
        other.close()
        signup.close()

# ---- выдача доступа только после оплаты --------------------------------------------------------------------------


def _prepare_paid(boss, db):
    p = plan(db)
    response = boss.post(f"{URL}/prepare", headers=H, json={
        "start_on": sp.today().isoformat(),
        "email": "shop@mail.ru", "company": "Тестовая компания", "plan_id": str(p.id),
        "price_minor": 125000, "months": 1})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_prepare_rejects_registered_email_before_creating_card(boss, db, monkeypatch):
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    p = plan(db)
    db.add(AppUser(email="existing@mail.ru", email_verified_at=now(), display_name="Клиент"))
    db.commit()
    before = len(list(db.scalars(select(Client.id))))
    response = boss.post(f"{URL}/prepare", headers=H, json={
        "start_on": sp.today().isoformat(),
        "email": " Existing@Mail.ru ", "company": "Компания", "plan_id": str(p.id)})
    assert (response.status_code, response.json()) == (409, {"error": "already_registered"})
    assert len(list(db.scalars(select(Client.id)))) == before
    assert not db.scalar(select(PlatformAuditLog.id).where(PlatformAuditLog.action == "client.prepare"))


def test_prepare_requires_valid_email_without_creating_card(boss, db, monkeypatch):
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    p = plan(db)
    before = len(list(db.scalars(select(Client.id))))
    invalid = boss.post(f"{URL}/prepare", headers=H, json={
        "start_on": sp.today().isoformat(),
        "email": "invalid", "company": "Компания", "plan_id": str(p.id)})
    missing = boss.post(f"{URL}/prepare", headers=H, json={
        "start_on": sp.today().isoformat(), "company": "Компания", "plan_id": str(p.id)})
    no_date = boss.post(f"{URL}/prepare", headers=H, json={
        "email": "new@mail.ru", "company": "Компания", "plan_id": str(p.id)})
    assert no_date.status_code == 422
    assert (invalid.status_code, invalid.json()) == (400, {"error": "invalid_email"})
    assert missing.status_code == 422
    assert len(list(db.scalars(select(Client.id)))) == before


def _pay(boss, cid):
    today = sp.today()
    response = boss.post(f"/api/admin/finance/clients/{cid}/payments", headers=H, json={
        "amount_minor": 125000, "paid_on": today.isoformat(), "period_from": today.isoformat(),
        "period_to": (sp.add_months(today, 1) - timedelta(days=1)).isoformat()})
    assert response.status_code == 200, response.text
    return response.json()["id"]


def test_future_paid_package_allows_invitation_and_login_but_not_work(boss, box, db, monkeypatch):
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    today = sp.today()
    start = today + timedelta(days=3)
    p = plan(db)
    prepared = boss.post(f"{URL}/prepare", headers=H, json={
        "email": "shop@mail.ru", "company": "Тестовая компания", "plan_id": str(p.id),
        "price_minor": 125000, "months": 1, "start_on": start.isoformat()})
    assert prepared.status_code == 201, prepared.text
    cid = prepared.json()["id"]
    payment = boss.post(f"/api/admin/finance/clients/{cid}/payments", headers=H, json={
        "amount_minor": 125000, "paid_on": today.isoformat(), "period_from": start.isoformat(),
        "period_to": (sp.add_months(start, 1) - timedelta(days=1)).isoformat()})
    assert payment.status_code == 200, payment.text
    invitation = invite(boss, prepared_client_id=cid)
    assert invitation.status_code == 201, invitation.text
    customer, login = email_login(box, "shop@mail.ru")
    assert login.status_code == 200 and login.json()["created"]
    assert [c["id"] for c in customer.get("/api/me").json()["projects"]] == [cid]
    db.expire_all()
    assert not work_access.allows(db, uuid.UUID(cid), "generate", on=today)


def test_prepared_card_requires_payment_and_goes_to_its_only_owner(boss, box, db, monkeypatch):
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    cid = _prepare_paid(boss, db)
    client_id = uuid.UUID(cid)
    original = db.scalar(select(ServicePackage.id).where(ServicePackage.client_id == client_id))
    assert original and not db.scalar(select(Membership.user_id).where(Membership.client_id == client_id))
    assert not db.scalar(select(AccessGrant.id))
    listed = boss.get(URL).json()
    assert listed["paid_only"] and [c["id"] for c in listed["prepared"]] == [cid]
    assert invite(boss).json() == {"error": "prepared_client_required"}
    assert invite(boss, prepared_client_id=cid).json() == {"error": "payment_required"}
    assert email_login(box, "unknown@mail.ru")[1] is None and not box.sent
    _pay(boss, cid)
    for extra in ({"kind": "trial"}, {"kind": "free"}, {"price_minor": 1}):
        assert invite(boss, prepared_client_id=cid, **extra).json() == {"error": "prepared_client_required"}
    response = invite(boss, prepared_client_id=cid, contact_name="Анна")
    assert response.status_code == 201, response.text
    assert len(box.sent) == 1 and not boss.get(URL).json()["prepared"]
    assert invite(boss, "second@mail.ru", prepared_client_id=cid).json() == {"error": "client_unavailable"}
    customer, login = email_login(box, "shop@mail.ru")
    assert login.status_code == 200 and login.json()["created"]
    assert [c["id"] for c in customer.get("/api/me").json()["projects"]] == [cid]
    db.expire_all()
    assert db.get(Client, client_id).contact_name == "Анна"
    assert list(db.scalars(select(ServicePackage.id).where(ServicePackage.client_id == client_id))) == [original]
    assert invite(boss, "other@mail.ru", prepared_client_id=cid).json() == {"error": "client_unavailable"}


def test_void_between_code_and_login_prevents_signup_and_resend(boss, box, db, monkeypatch):
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    cid = _prepare_paid(boss, db)
    payment = _pay(boss, cid)
    iid = invite(boss, prepared_client_id=cid).json()["item"]["id"]
    customer = TestClient(app, follow_redirects=False)
    email = "shop@mail.ru"
    assert customer.post("/auth/email/start", json={"email": email, "consent": True}, headers=H).status_code == 200
    code = box.code(email)
    response = boss.post(f"/api/admin/finance/payments/{payment}/void", headers=H, json={"reason": "Ошибка"})
    assert response.status_code == 200, response.text
    login = customer.post("/auth/email/verify", json={"code": code, "offer": True}, headers=H)
    assert (login.status_code, login.json()) == (403, {"error": "signup_closed"})
    assert not db.scalar(select(AppUser.id).where(AppUser.email == email))
    db.execute(text("UPDATE access_grant SET mail_sent_at = now() - interval '20 minutes'"))
    db.commit()
    assert boss.post(f"{URL}/{iid}/resend", headers=H).json() == {"error": "payment_required"}


def test_paid_access_preserves_old_invites_but_does_not_open_signup(boss, box, db, monkeypatch):
    monkeypatch.setenv("ECHO_PAID_ACCESS", "observe")
    iid = invite(boss).json()["item"]["id"]
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    assert boss.get(URL).json()["items"][0]["needs_payment_link"]
    box.sent.clear()  # Письмо старого приглашения не является кодом входа.
    assert email_login(box, "shop@mail.ru")[1] is None
    assert boss.delete(f"{URL}/{iid}", headers=H).status_code == 204


def test_paid_invitation_only_for_explicit_preparation_and_finance(boss, box, db, gw, monkeypatch):
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    other = Client(name="Карточка без участников", slug="test-no-members")
    db.add(other)
    db.commit()
    assert invite(boss, prepared_client_id=str(other.id)).json() == {"error": "client_unavailable"}
    cid = _prepare_paid(boss, db)
    _pay(boss, cid)
    staff = other_admin(gw, db)
    assert staff.get(URL).json()["prepared"] == []
    assert invite(staff, prepared_client_id=cid).status_code == 403
    assert not box.sent


def test_yandex_claims_same_prepared_card_and_existing_owner_keeps_login(boss, db, gw, monkeypatch):
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    cid = _prepare_paid(boss, db)
    payment = _pay(boss, cid)
    assert invite(boss, "Petr.Ivanov@yandex.ru", prepared_client_id=cid).status_code == 201
    gw.info = y.YandexUser("7007", "petr-ivanov", "Петр Иванов")
    customer = TestClient(app, follow_redirects=False)
    assert "auth_error" not in sign_in(customer).headers["location"]
    assert customer.get("/api/me").json()["client"]["id"] == cid
    response = boss.post(f"/api/admin/finance/payments/{payment}/void", headers=H, json={"reason": "Ошибка"})
    assert response.status_code == 200
    again = TestClient(app, follow_redirects=False)
    assert "auth_error" not in sign_in(again).headers["location"]
    assert again.get("/api/me").json()["client"]["id"] == cid


def test_paid_invite_cannot_claim_card_for_existing_account(boss, box, db, monkeypatch):
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    cid = _prepare_paid(boss, db)
    _pay(boss, cid)
    email = "invited@example.org"
    response = invite(boss, email, prepared_client_id=cid, contact_name="Анна")
    assert response.status_code == 201
    iid = uuid.UUID(response.json()["item"]["id"])

    # Адрес мог оказаться привязан к существующему аккаунту после приглашения.
    user = AppUser(email=email, email_verified_at=now(), display_name="Клиент")
    own = Client(name="Своя карточка", slug="c-existing01")
    db.add_all([user, own])
    db.flush()
    db.add(Membership(user_id=user.id, client_id=own.id, role="owner"))
    db.commit()

    customer, login = email_login(box, email)
    assert login.status_code == 200
    assert [c["id"] for c in customer.get("/api/me").json()["projects"]] == [str(own.id)]
    db.expire_all()
    assert db.scalar(select(Membership.user_id).where(Membership.client_id == uuid.UUID(cid))) is None
    assert db.get(AccessGrant, iid).used_at is None
    assert db.get(Client, uuid.UUID(cid)).contact_name is None
