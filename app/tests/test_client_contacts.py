"""Владелец, почта, контакт клиента и возможные дубли в админке «Клиенты» (поручение владельца 18.12.2026, п. 1-2;
решение 949, миграция 0093). Почта из Яндекс ID только для связи: не способ входа, аккаунты по ней не связываются."""
import uuid
from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, begin, sign_in, stable_text
from sqlalchemy import select, text, update
from test_admin_clients_overview import boss, names
from test_client_stage import make
from test_password_login import box  # noqa: F401  фикстура ящика писем для отвязки
from test_support_mode import go

from echo_api import client_contacts as cc
from echo_api import client_overview
from echo_api import yandex_oauth as y
from echo_api.main import app
from echo_api.models import (
    AppUser,
    Brief,
    Client,
    EmailChallenge,
    Membership,
    PlatformAuditLog,
    Site,
    SiteMetricHistory,
    now,
)

H = {"Origin": ORIGIN}


def owner_of(db, cid):
    return db.scalar(select(AppUser).join(Membership, Membership.user_id == AppUser.id)
                     .where(Membership.client_id == cid))


def items(b, **params):
    return {i["name"]: i for i in b.get("/api/admin/clients", params=params).json()["items"]}


def contacts_url(cid):
    return f"/api/admin/clients/{cid}/contacts"


# --- состояние почты владельца ---

def test_owner_states_are_distinct(web, db, gw, monkeypatch):
    b = boss(web, monkeypatch)
    make(db, "Подтверждена")
    no_mail = make(db, "Без почты")
    pending = make(db, "Ждет кода")
    from_ya = make(db, "Из Яндекса")
    nobody = uuid.uuid4()
    db.add(Client(id=nobody, name="Без людей", slug="c-" + nobody.hex[:8]))
    for cid in (no_mail, pending, from_ya):
        u = owner_of(db, cid)
        u.email, u.yandex_uid, u.yandex_login = None, "y" + uuid.uuid4().hex[:8], "l" + uuid.uuid4().hex[:6]
    owner_of(db, from_ya).yandex_email = "from.ya@yandex.example"
    p = owner_of(db, pending)
    db.add(EmailChallenge(purpose="link", email="typed@example.test", user_id=p.id,
                          flow_hash=uuid.uuid4().bytes * 2, code_hash=b"x" * 32, ip_hash=b"i" * 16,
                          expires_at=now() + timedelta(minutes=10)))
    # истекший код не делает почту «ожидающей»
    q = owner_of(db, no_mail)
    db.add(EmailChallenge(purpose="link", email="old@example.test", user_id=q.id,
                          flow_hash=uuid.uuid4().bytes * 2, code_hash=b"x" * 32, ip_hash=b"i" * 16,
                          expires_at=now() - timedelta(minutes=1)))
    db.commit()
    got = items(b)
    assert got["Подтверждена"]["owner_state"] == "verified"
    assert got["Без почты"]["owner_state"] == "no_email"
    assert got["Ждет кода"]["owner_state"] == "pending"
    assert got["Из Яндекса"]["owner_state"] == "yandex_only"
    assert got["Без людей"]["owner_state"] == "absent" and got["Без людей"]["owner"] is None
    # адрес, который ждет кода, не показывается нигде: он не подтвержден
    assert "typed@example.test" not in b.get("/api/admin/clients").text
    assert "typed@example.test" not in b.get(f"/api/admin/clients/{pending}/overview").text
    ya = got["Из Яндекса"]["owner"]
    assert ya["email"] is None and ya["yandex_email"] == "from.ya@yandex.example"
    assert ya["login_methods"] == ["yandex"]  # почта из Яндекс ID способом входа не считается
    card = b.get(f"/api/admin/clients/{nobody}/overview").json()
    assert card["owner"] is None and card["owner_state"] == "absent"


def _link_code(db, user, *, used=False, expired=False):
    db.add(EmailChallenge(purpose="link", email="typed@example.test", user_id=user.id,
                          flow_hash=uuid.uuid4().bytes * 2, code_hash=b"x" * 32, ip_hash=b"i" * 16,
                          expires_at=now() + timedelta(minutes=-1 if expired else 10),
                          used_at=now() if used else None))


def test_owner_state_order_verified_pending_yandex(web, db, gw, monkeypatch):
    """Порядок состояний: подтвержденная почта важнее кода смены адреса, код важнее адреса из Яндекс ID;
    использованный код почту «ожидающей» не делает."""
    b = boss(web, monkeypatch)
    change = make(db, "Меняет почту")
    ya_pending = make(db, "Яндекс и код")
    used = make(db, "Код использован")
    _link_code(db, owner_of(db, change))  # подтвержденная почта и действующий код смены адреса
    u = owner_of(db, ya_pending)
    u.email, u.yandex_uid, u.yandex_login, u.yandex_email = None, "y-yp", "l-yp", "yp@yandex.example"
    _link_code(db, u)
    v = owner_of(db, used)
    v.email, v.yandex_uid, v.yandex_login = None, "y-used", "l-used"
    _link_code(db, v, used=True)
    db.commit()
    got = items(b)
    assert got["Меняет почту"]["owner_state"] == "verified"
    assert got["Яндекс и код"]["owner_state"] == "pending"
    assert got["Код использован"]["owner_state"] == "no_email"
    assert cc.pending_ids(db, [owner_of(db, used).id]) == set()


def test_owner_name_only_when_known(web, db, gw, monkeypatch):
    b = boss(web, monkeypatch)
    by_mail = make(db, "По почте")
    u = owner_of(db, by_mail)
    u.display_name = u.email.split("@")[0]  # так называет человека вход по почте: это не имя
    named = make(db, "С именем")
    owner_of(db, named).display_name = "Анна Смирнова"
    db.commit()
    got = items(b)
    assert got["По почте"]["owner"]["name"] is None
    assert got["С именем"]["owner"]["name"] == "Анна Смирнова"
    # владелец через Яндекс ID: имя от Яндекса (сайт нужен: пустой проект сотрудника в список не входит, Issue #1206)
    mine = db.scalar(select(Membership.client_id).join(AppUser, AppUser.id == Membership.user_id)
                     .where(AppUser.display_name == "Иван"))
    db.add(Site(client_id=mine, url="https://ivan.example.test", engine="other"))
    db.commit()
    got = items(b)
    assert any(i["owner"] and i["owner"]["name"] == "Иван" for i in got.values())


def test_name_from_address_follows_link_and_email_change():
    """Имя из адреса не остается после привязки Яндекс ID и смены почты; настоящее имя не трогается."""
    from echo_api import auth_service as svc
    u = AppUser(email="anna.k@example.test", display_name="anna.k")
    svc._set_identity(u, email="anna.new@example.test")
    assert u.display_name == "anna.new" and cc.name_known(u) is False
    svc._set_identity(u, yandex=y.YandexUser("9009", "annak", "Анна К."))
    assert u.display_name == "Анна К." and cc.name_known(u) is True and u.yandex_uid == "9009"
    svc._set_identity(u, email="third@example.test")
    assert u.display_name == "Анна К."
    v = AppUser(email="boris@example.test", display_name="boris", yandex_uid="y-b")
    assert cc.name_known(v) is False  # Яндекс ID привязан, а имя все еще из адреса


def test_no_email_filter_counts_pending_and_yandex_only(web, db, gw, monkeypatch):
    """«Нет подтвержденной почты»: ожидающая и почта из Яндекс ID подтвержденной не считаются."""
    b = boss(web, monkeypatch)
    cid = make(db, "Из Яндекса")
    u = owner_of(db, cid)
    u.email, u.yandex_uid, u.yandex_login, u.yandex_email = None, "y1x", "l1x", "a@yandex.example"
    db.commit()
    assert "Из Яндекса" in names(b.get("/api/admin/clients", params={"no_email": True}))


# --- поиск ---

def test_search_by_contacts_owner_name_and_yandex_email(web, db, gw, monkeypatch):
    b = boss(web, monkeypatch)
    a = make(db, "Альфа")
    c = make(db, "Бета")
    g = make(db, "Гамма")
    client_a = db.get(Client, a)
    cc.set_contacts(db, client_a, name="Ольга Петрова", email="office@alpha.example", phone="+7 (000) 555-01-23")
    owner_of(db, c).display_name = "Борис Ковалев"
    u = owner_of(db, g)
    u.email, u.yandex_uid, u.yandex_login, u.yandex_email = None, "y2x", "l2x", "gamma.boss@yandex.example"
    db.commit()
    assert names(b.get("/api/admin/clients", params={"q": "ольга"})) == ["Альфа"]
    assert names(b.get("/api/admin/clients", params={"q": "office@alpha"})) == ["Альфа"]
    assert names(b.get("/api/admin/clients", params={"q": "0005550123"})) == ["Альфа"]  # телефон по цифрам
    assert names(b.get("/api/admin/clients", params={"q": "+7 000 555"})) == ["Альфа"]
    assert names(b.get("/api/admin/clients", params={"q": "ковалев"})) == ["Бета"]
    assert names(b.get("/api/admin/clients", params={"q": "gamma.boss"})) == ["Гамма"]
    assert names(b.get("/api/admin/clients", params={"q": "7-7-7"})) == []  # 777 нет; дефисы: не совпасть с hex
    assert names(b.get("/api/admin/clients", params={"q": "5-5"})) == []  # меньше трех цифр по телефону не ищем


def test_search_by_name_does_not_reveal_members(web, db, gw, monkeypatch):
    b = boss(web, monkeypatch)
    cid = make(db, "Команда")
    member = AppUser(display_name="Скрытый Участник", email="m@example.test", email_verified_at=now(),
                     yandex_email="m.ya@yandex.example")
    db.add(member)
    db.flush()
    db.add(Membership(client_id=cid, user_id=member.id, role="member"))
    db.commit()
    assert names(b.get("/api/admin/clients", params={"q": "скрытый"})) == []
    assert names(b.get("/api/admin/clients", params={"q": "m.ya@"})) == []


# --- контакт клиента ---

def test_contacts_put_validate_and_audit_without_values(web, db, gw, monkeypatch):
    b = boss(web, monkeypatch)
    cid = make(db, "Контакт")
    r = b.put(contacts_url(cid), json={"name": "  Ольга   Петрова ", "email": "Office@Alpha.Example",
                                       "phone": "+7 000 555-01-23"}, headers=H)
    assert r.status_code == 200, r.text
    assert r.json()["changed"] is True
    assert r.json()["contacts"]["name"] == "Ольга Петрова" and r.json()["contacts"]["email"] == "office@alpha.example"
    # не переданное поле не меняется, null стирает
    r = b.put(contacts_url(cid), json={"phone": None}, headers=H).json()
    assert r["contacts"]["phone"] is None and r["contacts"]["name"] == "Ольга Петрова"
    assert b.put(contacts_url(cid), json={"name": "Ольга Петрова"}, headers=H).json()["changed"] is False
    for body, code in (({"email": "не адрес"}, "bad_email"), ({"phone": "12"}, "bad_phone"),
                       ({"phone": "12-34"}, "bad_phone"),
                       ({"phone": "звоните"}, "bad_phone"), ({"name": "x@y.example"}, "bad_name"),
                       ({"name": "https://evil"}, "bad_name"), ({"name": "a" * 201}, "bad_name"),
                       ({"name": "a\x00b"}, "bad_name")):
        r = b.put(contacts_url(cid), json=body, headers=H)
        assert (r.status_code, r.json().get("error", r.json().get("detail"))) == (422, code), body
    assert b.put(contacts_url(cid), json={"name": 5}, headers=H).status_code == 422
    card = b.get(f"/api/admin/clients/{cid}/overview").json()
    assert card["contacts"]["name"] == "Ольга Петрова" and card["contacts"]["phone"] is None
    logs = db.scalars(
        select(PlatformAuditLog).where(PlatformAuditLog.action == "client.contacts").order_by(PlatformAuditLog.id)
    ).all()
    assert len(logs) == 2
    # значения ищутся в подробностях, а id записи проверяется точно: в случайном uuid клиента бывают цифры «555»
    # (нестабильность CI), а строгое равенство ловит и ПДн в object_id (приемка PR 999)
    raw = stable_text([x.detail for x in logs])
    assert "Ольга" not in raw and "office@" not in raw and "555" not in raw  # без значений (ПДн)
    assert [x.object_id for x in logs] == [str(cid)] * 2
    assert logs[0].detail == {"fields": ["email", "name", "phone"]}
    row = db.get(Client, cid, populate_existing=True)
    assert row.contact_updated_by is not None and row.contact_updated_at is not None


def test_contacts_are_not_a_login_and_do_not_link(web, db, gw, monkeypatch):
    """Контактная почта, совпадающая с почтой другого аккаунта, ничего не связывает и не дает входа."""
    b = boss(web, monkeypatch)
    a = make(db, "А")
    other = make(db, "Б")
    other_mail = owner_of(db, other).email
    r = b.put(contacts_url(a), json={"email": other_mail}, headers=H)
    assert r.status_code == 200
    db.expire_all()
    assert owner_of(db, a).email != other_mail
    assert db.scalar(select(Membership.client_id).where(Membership.user_id == owner_of(db, other).id)) == other


def test_contacts_need_clients_section_and_refuse_deleted(web, db, gw, monkeypatch):
    b = boss(web, monkeypatch)
    cid = make(db, "Раздел")
    gw.info = y.YandexUser("3003", "olga", "Ольга")
    olga = TestClient(app, follow_redirects=False)
    sign_in(olga, "code-2")
    b.post("/api/admin/admins", json={"login": "olga"}, headers=H)
    sign_in(olga)  # выдача роли закрыла прежний сеанс
    db.execute(text("DELETE FROM admin_access WHERE user_id = (SELECT id FROM app_user WHERE yandex_login = 'olga') "
                    "AND section = 'clients'"))
    db.commit()
    assert olga.put(contacts_url(cid), json={"name": "Х"}, headers=H).status_code == 403
    assert TestClient(app).put(contacts_url(cid), json={"name": "Х"}, headers=H).status_code == 401
    db.execute(update(Client).where(Client.id == cid).values(status="deleted"))
    db.commit()
    assert b.put(contacts_url(cid), json={"name": "Х"}, headers=H).status_code == 409
    assert b.put(contacts_url(uuid.uuid4()), json={"name": "Х"}, headers=H).status_code == 404


def test_set_contacts_module_rules(db):
    cid = make(db, "Модуль")
    c = db.get(Client, cid)
    assert cc.set_contacts(db, c, name="", email="  ", phone=None) is False  # пустое это «нет», а не изменение
    assert cc.contacts(c) is None
    with pytest.raises(cc.ContactError):
        cc.set_contacts(db, c, phone="+7 9")
    assert c.contact_phone is None and c.contact_updated_at is None  # ошибка ничего не записала
    assert cc.set_contacts(db, c, phone="8 (900) 123-45-67") is True
    db.commit()


def test_client_delete_clears_contacts():
    import inspect

    from echo_api import client_delete

    src = inspect.getsource(client_delete)
    for col in ("contact_name", "contact_email", "contact_phone", "contact_updated_at", "contact_updated_by"):
        assert "client." + col in src


# --- дубли ---

def test_duplicates_flag_filter_and_card_compare(web, db, gw, monkeypatch):
    b = boss(web, monkeypatch)
    a = make(db, "Первый", url="https://echo.example.test")
    c = make(db, "Второй", url="https://WWW.echo.example.test/")
    alone = make(db, "Один", url="https://alone.example.test")
    db.commit()
    got = items(b)
    assert got["Первый"]["duplicates"] == [str(c)] and got["Второй"]["duplicates"] == [str(a)]
    assert got["Один"]["duplicates"] == []
    out = b.get("/api/admin/clients", params={"dup": True}).json()
    assert sorted(names_of(out)) == ["Второй", "Первый"] and out["counts"]["dup"] == 2
    # дубль виден, даже если поиск нашел только одного из двух
    assert items(b, q="Второй")["Второй"]["duplicates"] == [str(a)]
    card = b.get(f"/api/admin/clients/{a}/overview").json()
    assert [d["id"] for d in card["duplicates"]] == [str(a), str(c)]
    first = card["duplicates"][0]
    assert set(first) >= {"owner", "stage", "sources", "history_days", "articles", "published", "brief", "plan",
                          "site_off", "created_at"}
    assert "@" not in str(card["duplicates"])  # сравнение без адресов
    assert b.get(f"/api/admin/clients/{alone}/overview").json()["duplicates"] == []


@pytest.mark.parametrize("change", [{"internal": True}, {"test": True}, {"archived_at": now()}, {"status": "deleted"}])
def test_our_test_and_archived_sites_are_not_duplicates(web, db, gw, monkeypatch, change):
    """Echo AI нарочно ведут под отдельным аккаунтом (владелец, 25.12.2026): это не дубль ни в строке, ни в карточке."""
    b = boss(web, monkeypatch)
    a = make(db, "Первый", url="https://echo.example.test")
    c = make(db, "Второй", url="https://www.echo.example.test")
    for key, value in change.items():
        setattr(db.get(Client, a), key, value)
    db.commit()
    assert client_overview.duplicates(db, [a, c]) == {}
    out = b.get("/api/admin/clients").json()
    assert out["counts"]["dup"] == 0 and all(i["duplicates"] == [] for i in out["items"])
    assert b.get(f"/api/admin/clients/{c}/overview").json()["duplicates"] == []


def test_team_site_is_not_a_duplicate(web, db, gw, monkeypatch):
    from echo_api import team_project

    boss(web, monkeypatch)
    a = make(db, "Общий", url="https://echo.example.test")
    c = make(db, "Второй", url="https://echo.example.test")
    assert set(client_overview.duplicates(db, [a, c])) == {a, c}
    monkeypatch.setattr(team_project, "configured_id", lambda s: a)
    assert client_overview.duplicates(db, [a, c]) == {}


def test_duplicate_host_ignores_port_and_trailing_dot():
    from echo_api.client_overview import _domain
    for url in ("https://echo.example.test", "https://echo.example.test:443/blog", "https://echo.example.test./",
                "https://WWW.Echo.example.test?x=1", "https://u@echo.example.test:8443#a"):
        assert _domain(url) == "echo.example.test", url
    assert _domain(None) is None and _domain("https://") is None


def names_of(out):
    return [i["name"] for i in out["items"]]


def test_duplicates_counts_real_facts(web, db, gw, monkeypatch):
    b = boss(web, monkeypatch)
    a = make(db, "С историей", url="https://same.example.test")
    c = make(db, "Пустой", url="https://same.example.test")
    today = now().date()
    for d in range(3):  # три дня одного источника и один день второго: считаются дни, а не строки
        db.add(SiteMetricHistory(client_id=a, source="search", subject="s", grain="day", day=today - timedelta(days=d),
                                 data={}, fetched_at=now()))
    db.add(SiteMetricHistory(client_id=a, source="goals", subject="g", grain="day", day=today, data={},
                             fetched_at=now()))
    db.add(SiteMetricHistory(client_id=a, source="search", subject="s", grain="window", day=today, data={},
                             fetched_at=now()))  # сумма окна днем истории не считается
    db.add(Brief(client_id=a, data={}))
    db.commit()
    card = b.get(f"/api/admin/clients/{c}/overview").json()
    rows = {d["name"]: d for d in card["duplicates"]}
    empty = rows["Пустой"]
    assert empty["history_days"] == 0 and empty["articles"] == 0 and empty["brief"] is False
    assert rows["С историей"]["history_days"] == 3 and rows["С историей"]["brief"] is True


# --- почта из Яндекс ID ---

def test_fetch_user_info_reads_default_email():
    def reply(body):
        return lambda url, headers: body

    u = y.fetch_user_info("T", get=reply({"id": "1", "login": "ivan", "default_email": " Ivan@Yandex.Example "}))
    assert u.email == "ivan@yandex.example"
    assert y.fetch_user_info("T", get=reply({"id": "1", "login": "ivan"})).email is None
    long_addr = "x@" + "a" * 260 + ".example"
    for bad in ("", "no-at", "a@b", "a@@b.example", "a b@c.example", 5, None, long_addr, "a@.example"):
        assert y.fetch_user_info("T", get=reply({"id": "1", "login": "ivan", "default_email": bad})).email is None
    assert "ivan@" not in repr(u)  # ПДн не в журналах


def test_login_scope_email_only_with_switch(web, monkeypatch):
    q = parse_qs(urlparse(begin(web)).query)
    assert "login:email" not in q["scope"][0] and "optional_scope" not in q
    monkeypatch.setenv("ECHO_YANDEX_EMAIL", "on")
    q = parse_qs(urlparse(begin(TestClient(app, follow_redirects=False))).query)
    # почта необязательным правом: человек может отказаться на экране Яндекса, обязательные права прежние
    assert q["optional_scope"] == ["login:email"]
    assert q["scope"][0].split() == list(y.SCOPES)


def test_sign_in_stores_yandex_email_but_not_login_email(web, db, gw, monkeypatch):
    gw.info = y.YandexUser("5005", "petya", "Петр", "petya@yandex.example")
    r = sign_in(web)
    assert r.status_code == 302
    u = db.scalar(select(AppUser).where(AppUser.yandex_uid == "5005"))
    assert u.yandex_email == "petya@yandex.example" and u.yandex_email_at is not None
    assert u.email is None  # не способ входа
    me = web.get("/api/me").json()["user"]
    assert me["email"] is None and me["yandex_email"] == "petya@yandex.example"


def test_unlink_yandex_clears_yandex_email(web, db, gw, box, monkeypatch):  # noqa: F811
    """Отвязал Яндекс ID: адрес из него не хранится, не виден и не ищется (ПДн без источника)."""
    gw.info = y.YandexUser("8008", "olya", "Оля", "olya@yandex.example")
    sign_in(web)
    db.execute(update(AppUser).where(AppUser.yandex_uid == "8008")
               .values(email="olya@example.test", email_verified_at=now()))
    db.commit()
    assert web.post("/api/account/yandex/unlink", headers=H).json()["ok"] is True
    u = db.scalar(select(AppUser).where(AppUser.email == "olya@example.test"))
    db.refresh(u)
    assert u.yandex_uid is None and u.yandex_email is None and u.yandex_email_at is None
    assert web.get("/api/me").json()["user"]["yandex_email"] is None


def test_support_mode_hides_own_yandex_email(web, db, gw, monkeypatch):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    gw.info = y.YandexUser("1001", "ivan", "Иван", "ivan@yandex.example")
    sign_in(web)
    assert web.get("/api/me").json()["user"]["yandex_email"] == "ivan@yandex.example"
    gw.info = y.YandexUser("4004", "petr", "Петр")
    petr = TestClient(app, follow_redirects=False)
    sign_in(petr, "code-3")
    cid = petr.get("/api/me").json()["client"]["id"]
    assert web.post("/api/support/start", json=go(cid), headers=H).status_code == 200
    assert web.get("/api/me").json()["user"]["yandex_email"] is None


def test_yandex_email_matching_other_account_does_not_link(web, db, gw, monkeypatch):
    """Совпадение адреса из Яндекс ID с почтой другого аккаунта: два разных аккаунта, ничего не объединено."""
    other = AppUser(email="same@example.test", email_verified_at=now(), display_name="same")
    db.add(other)
    db.commit()
    gw.info = y.YandexUser("6006", "vasya", "Вася", "same@example.test")
    assert sign_in(web).status_code == 302
    ya = db.scalar(select(AppUser).where(AppUser.yandex_uid == "6006"))
    assert ya.id != other.id and ya.email is None and ya.yandex_email == "same@example.test"
    db.expire_all()
    assert db.get(AppUser, other.id).yandex_uid is None


def test_later_login_without_email_keeps_known_address(web, db, gw, monkeypatch):
    gw.info = y.YandexUser("7007", "kolya", "Коля", "kolya@yandex.example")
    sign_in(web)
    gw.info = y.YandexUser("7007", "kolya", "Коля")  # право не выдано или выключатель выключен
    sign_in(TestClient(app, follow_redirects=False), "code-2")
    u = db.scalar(select(AppUser).where(AppUser.yandex_uid == "7007"))
    db.refresh(u)
    assert u.yandex_email == "kolya@yandex.example"


def test_models_have_no_unique_on_yandex_email(db):
    idx = db.scalars(text("SELECT indexdef FROM pg_indexes WHERE tablename = 'app_user'")).all()
    assert not any("yandex_email" in i for i in idx)
