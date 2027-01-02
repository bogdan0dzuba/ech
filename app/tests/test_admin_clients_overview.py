"""Админка «Клиенты» (18.12.2026): почта владельца и способы входа, поиск, фильтры, сортировка, этап подключения,
карточка клиента. Числа Google админу не отдаются (решение 110), нет почты это null."""
import re
import uuid
from datetime import timedelta

from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in, stable_text
from sqlalchemy import delete, select, text, update
from test_article_results import published
from test_client_stage import CHOSEN, make, rec

from echo_api import client_overview, client_stall, clients_routes, publish_connection, site_health, sites_overview
from echo_api import yandex_oauth as y
from echo_api.main import app
from echo_api.models import AppUser, Brief, Client, Membership, ServicePackage, Site, now

H = {"Origin": ORIGIN}


def boss(web, monkeypatch):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    return web


def names(r):
    return [i["name"] for i in r.json()["items"]]


def set_email(db, cid, email):
    """email=None: владелец вошел только через Яндекс ID (у человека обязан быть хотя бы один способ входа)."""
    uid = db.scalar(select(Membership.user_id).where(Membership.client_id == cid))
    values = {"email": email}
    if email is None:
        values.update(yandex_uid="y" + uuid.uuid4().hex[:10], yandex_login="login-" + uuid.uuid4().hex[:6])
    db.execute(update(AppUser).where(AppUser.id == uid).values(**values))
    db.commit()


def test_owner_email_and_login_methods(web, db, gw, monkeypatch):
    b = boss(web, monkeypatch)
    cid = make(db, "С почтой")
    set_email(db, cid, "owner.one@example.test")
    items = {i["name"]: i for i in b.get("/api/admin/clients").json()["items"]}
    mine = items["С почтой"]["owner"]
    assert mine["email"] == "owner.one@example.test" and mine["login_methods"] == ["email"] and mine["members"] == 1
    # владелец, вошедший через Яндекс ID и без почты: честно «нет почты», а не пустая строка
    set_email(db, make(db, "Без почты"), None)
    item = next(i for i in b.get("/api/admin/clients").json()["items"] if i["name"] == "Без почты")
    assert item["owner"]["email"] is None and item["owner"]["login_methods"] == ["yandex"]
    assert "yandex_login" not in b.get("/api/admin/clients").text


def test_search_by_email_domain_name(web, db, gw, monkeypatch):
    b = boss(web, monkeypatch)
    a = make(db, "Вентпром", url="https://ventprom.example.test")
    c = make(db, "Ромашка", url="https://romashka.example.test")
    set_email(db, a, "Director.Vent@Example.test".lower())
    set_email(db, c, "info@romashka.example.test")
    assert names(b.get("/api/admin/clients", params={"q": "director.vent"})) == ["Вентпром"]  # почта
    assert names(b.get("/api/admin/clients", params={"q": "ROMASHKA.example"})) == ["Ромашка"]  # домен, без регистра
    assert names(b.get("/api/admin/clients", params={"q": "ромаш"})) == ["Ромашка"]  # название
    assert names(b.get("/api/admin/clients", params={"q": "нет такого"})) == []
    # знаки шаблона LIKE ищутся как есть и не находят всё подряд
    assert names(b.get("/api/admin/clients", params={"q": "%"})) == []
    assert names(b.get("/api/admin/clients", params={"q": "_"})) == []
    assert b.get("/api/admin/clients", params={"q": "x" * 101}).status_code == 422
    r = b.get("/api/admin/clients", params={"q": "vent"}).json()
    assert r["matched"] == 1 and r["total"] == 2 and r["counts"]["site_added"] == 1


def test_search_does_not_reveal_member_emails_and_rejects_control_chars(web, db, gw, monkeypatch):
    b = boss(web, monkeypatch)
    cid = make(db, "Команда", url="https://team.example.test")
    set_email(db, cid, "owner@example.test")
    member = AppUser(display_name="Участник", email="hidden.member@secret.test", email_verified_at=now())
    db.add(member)
    db.flush()
    db.add(Membership(client_id=cid, user_id=member.id, role="member"))
    db.commit()
    assert names(b.get("/api/admin/clients", params={"q": "owner@example"})) == ["Команда"]
    assert names(b.get("/api/admin/clients", params={"q": "hidden.member"})) == []  # почта участника не находится
    assert b.get("/api/admin/clients", params={"q": "a\x00b"}).status_code == 422
    assert b.get("/api/admin/clients", params={"q": "a\nb"}).status_code == 422


def test_new_counts_only_those_who_came_themselves(web, db, gw, monkeypatch):
    """Заголовок свернутого списка (Issue #1206, замечание 31): новые за 7 дней, без проектов сотрудников, внутренних и
    закрытых; поиск и фильтры число не меняют."""
    b = boss(web, monkeypatch)

    def new(**params):
        return b.get("/api/admin/clients", params=params).json()["new"]

    assert new() == 0  # пустой проект самого сотрудника не новый клиент
    make(db, "Пришел сам")
    make(db, "Пришел без сайта", site=False)
    assert new() == 2
    staff = make(db, "Завел сотрудник")
    uid = db.scalar(select(Membership.user_id).where(Membership.client_id == staff))
    db.execute(update(AppUser).where(AppUser.id == uid).values(platform_role="admin"))
    # клиент остался владельцем рядом с сотрудником, чей аккаунт старше: его проект по-прежнему новый
    both = make(db, "Помогает сотрудник")
    db.execute(update(AppUser).where(AppUser.id == uid).values(created_at=now() - timedelta(days=90)))
    db.add(Membership(client_id=both, user_id=uid, role="owner"))
    # второй владелец-клиент проект не удваивает, а клиент-участник в проекте сотрудника не делает его клиентским
    guest = AppUser(display_name="Второй", email="second@example.test", email_verified_at=now())
    db.add(guest)
    db.flush()
    db.add_all([Membership(client_id=both, user_id=guest.id, role="owner"),
                Membership(client_id=staff, user_id=guest.id, role="member")])
    for name, values in (("Давний", {"created_at": now() - timedelta(days=7, minutes=1)}), ("Свой", {"internal": True}),
                         ("Закрыт", {"status": "closed"}), ("Удален", {"status": "deleted"})):
        db.execute(update(Client).where(Client.id == make(db, name)).values(**values))
    almost = {"created_at": now() - timedelta(days=6, hours=23)}
    for name, values in (("Почти неделя", almost), ("Пробный", {"status": "trial"})):
        db.execute(update(Client).where(Client.id == make(db, name)).values(**values))
    db.commit()
    assert new() == new(q="нет такого") == new(stage="registered") == 5


def test_filters_counts_and_pages(web, db, gw, monkeypatch):
    b = boss(web, monkeypatch)
    for name, kw in (("Без сайта", {"site": False}), ("Только сайт", {}), ("Начато", {"yandex": "active"})):
        set_email(db, make(db, name, **kw), None)
    broken = make(db, "Сломано", yandex="needs_action", **CHOSEN)
    set_email(db, broken, "broken@example.test")
    out = b.get("/api/admin/clients").json()
    assert out["counts"]["registered"] == 1 and out["counts"]["site_added"] == 1
    assert out["counts"]["connecting"] == 2 and out["counts"]["problem"] == 1
    assert names(b.get("/api/admin/clients", params={"stage": "site_added"})) == ["Только сайт"]
    assert names(b.get("/api/admin/clients", params={"problem": "true"})) == ["Сломано"]
    no_mail = names(b.get("/api/admin/clients", params={"no_email": "true"}))
    assert "Сломано" not in no_mail and {"Без сайта", "Только сайт", "Начато"} <= set(no_mail)
    assert out["counts"]["no_email"] == len(no_mail) == 3
    assert b.get("/api/admin/clients", params={"stage": "bogus"}).status_code == 422
    assert b.get("/api/admin/clients", params={"stage": "ready"}).status_code == 422  # этапа ready нет (926)
    page = b.get("/api/admin/clients", params={"limit": 2, "offset": 2, "sort": "name", "dir": "asc"}).json()
    assert page["matched"] == 4 and len(page["items"]) == 2


def test_empty_staff_project_is_not_a_client(web, db, gw, monkeypatch):
    """Проект, созданный сотруднику при входе, в списке и счетчиках не виден (Issue #1206). Любой след работы (сайт,
    контакт, тариф, статус, «внутренний») его возвращает, а пустой проект клиента виден всегда."""
    b = boss(web, monkeypatch)
    make(db, "Клиент без сайта", site=False)
    mine = db.scalar(select(Membership.client_id).join(AppUser, AppUser.id == Membership.user_id)
                     .where(AppUser.platform_role != "client"))
    out = b.get("/api/admin/clients").json()
    assert [i["name"] for i in out["items"]] == ["Клиент без сайта"]
    assert out["total"] == out["matched"] == out["counts"]["registered"] == 1 and out["yandex_connected"] == 0
    assert b.get("/api/admin/clients/%s/overview" % mine).status_code == 200  # карточка по ссылке остается

    def seen():
        db.commit()
        got = b.get("/api/admin/clients").json()
        assert got["total"] == len(got["items"])
        return str(mine) in {i["id"] for i in got["items"]}

    client = lambda **v: db.execute(update(Client).where(Client.id == mine).values(**v))  # noqa: E731
    for field, on, off in (("contact_name", "Анна", None), ("contact_email", "a@example.test", None),
                           ("contact_phone", "+79000000000", None), ("internal", True, False),
                           ("status", "active", None)):
        client(**{field: on})
        assert seen(), field
        client(**{field: off})
        assert not seen(), field
    guest = AppUser(display_name="Клиент", email="guest@example.test", email_verified_at=now())
    db.add(guest)
    db.flush()
    db.add(Membership(user_id=guest.id, client_id=mine, role="member"))
    assert seen()  # в проект пришел второй человек
    db.execute(delete(Membership).where(Membership.user_id == guest.id))
    assert not seen()
    pack = ServicePackage(client_id=mine, plan_title="Старт", articles_per_month=8, term_months=3,
                          started_on=now().date())
    db.add(pack)
    assert seen()
    db.delete(pack)
    db.add(Site(client_id=mine, url="https://mine.example.test", engine="other"))
    assert seen()


def test_sort_puts_missing_last_in_both_directions(web, db, gw, monkeypatch):
    b = boss(web, monkeypatch)
    for name, email in (("Бета", "b@example.test"), ("Альфа", "a@example.test"), ("Гамма", None)):
        set_email(db, make(db, name), email)
    for direction in ("asc", "desc"):
        got = names(b.get("/api/admin/clients", params={"sort": "email", "dir": direction}))
        assert got[-1] == "Гамма", direction
    assert names(b.get("/api/admin/clients", params={"sort": "email", "dir": "asc"}))[:2] == ["Альфа", "Бета"]
    assert names(b.get("/api/admin/clients", params={"sort": "email", "dir": "desc"}))[:2] == ["Бета", "Альфа"]
    assert names(b.get("/api/admin/clients", params={"sort": "name", "dir": "asc"}))[:3] == ["Альфа", "Бета", "Гамма"]
    assert b.get("/api/admin/clients", params={"sort": "hack"}).status_code == 422


def test_plan_and_last_activity(web, db, gw, monkeypatch):
    b = boss(web, monkeypatch)
    cid = make(db, "С тарифом")
    db.add(ServicePackage(client_id=cid, plan_title="Старт", articles_per_month=8, term_months=3,
                          started_on=now().date()))
    uid = db.scalar(select(Membership.user_id).where(Membership.client_id == cid))
    db.execute(update(AppUser).where(AppUser.id == uid).values(last_login_at=now()))
    db.commit()
    item = next(i for i in b.get("/api/admin/clients").json()["items"] if i["name"] == "С тарифом")
    # решение 945: вход без открытия кабинета не активность; тариф с видом, датами и днями, без цены
    assert item["last_activity_at"] is None and item["owner"]["last_login_at"] is not None
    assert item["plan"]["title"] == "Старт" and item["plan"]["kind"] == "paid" and "price_minor" not in item["plan"]
    assert item["commerce"] == "active" and item["plan"]["days_left"] > 80
    db.execute(update(Membership).where(Membership.client_id == cid).values(last_active_at=now()))
    db.commit()
    item = next(i for i in b.get("/api/admin/clients").json()["items"] if i["name"] == "С тарифом")
    assert item["last_activity_at"] is not None
    other = next(i for i in b.get("/api/admin/clients", params={"q": "С тарифом"}).json()["items"])
    assert other["id"] == item["id"]
    quiet = make(db, "Без входов")
    one = next(i for i in b.get("/api/admin/clients", params={"q": "Без входов"}).json()["items"])
    assert one["id"] == str(quiet) and one["last_activity_at"] is None and one["plan"] is None  # нет данных = null
    assert one["commerce"] == "registered"


def test_card_who_what_where_next(web, db, gw, monkeypatch):
    b = boss(web, monkeypatch)
    cid = make(db, "Карточка", yandex="needs_action", **CHOSEN)
    set_email(db, cid, "card@example.test")
    r = b.get("/api/admin/clients/%s/overview" % cid)
    assert r.status_code == 200, r.text
    card = r.json()
    assert card["owner"]["email"] == "card@example.test" and "user_id" not in card["owner"]
    assert "display_name" not in card["owner"]
    assert card["stage"] == "connecting"
    assert {s["key"]: s["state"] for s in card["sources"]}["metrika"] == "reauth"  # решение 946
    metrika = next(s for s in card["sources"] if s["key"] == "metrika")
    assert metrika["checked"] == "access" and metrika["checked_at"]  # дата последней проверки подключения
    assert card["next_action"]["code"] == "reconnect_metrika" and card["next_action"]["who"] == "client"
    assert {"where": "metrika", "reason": "refresh_rejected", "state": "reauth"} in card["problems"]
    # решение 926: неподключенный блог это следующий шаг публикации, а не проблема, и аналитику не заслоняет
    assert card["next_publish"]["code"] == "publish_action_required" and card["next_publish"]["who"] == "client"
    assert all(p["where"] != "publish" for p in card["problems"])
    assert card["site"]["url"] == "https://example.test"
    # поля строки списка для действий карточки (пауза, срез, slug) приходят тем же построителем, что у списка
    row = card["row"]
    assert row["id"] == str(cid) and row["slug"].startswith("c-") and row["stage"] == card["stage"]
    assert {"publishing_paused", "baseline", "slug_locked"} <= set(row) and card["can_rename_slug"] is True
    # следующий шаг карточки тот же, что в строке списка: один расчет, а не второй
    listed = next(c for c in b.get("/api/admin/clients").json()["items"] if c["id"] == str(cid))
    assert row["summary"] and row["summary"]["next"] == listed["summary"]["next"]


def test_site_turned_off_by_the_client_has_nothing_to_fix(web, db, gw, monkeypatch):
    """Issue #918: клиент сам отключил сайт. Сбои сбора и блога не дело команды, пока он не вернется."""
    b = boss(web, monkeypatch)
    cid = make(db, "Отключен", yandex="active", **CHOSEN)
    row = db.scalar(select(Site).where(Site.client_id == cid))
    site_health.record_error(db, cid, "goals", site_health.subject_of("goals", row), "forbidden")
    rec(db, cid, "search", {"impressions": 10, "clicks": 1, "avg_position": 3.5})

    def see():
        card = b.get("/api/admin/clients/%s/overview" % cid).json()
        listed = next(c for c in b.get("/api/admin/clients").json()["items"] if c["id"] == str(cid))
        problem = b.get("/api/admin/clients", params={"problem": True}).json()
        return card, listed, [c["id"] for c in problem["items"]], problem["counts"]["problem"]

    monkeypatch.setattr(publish_connection, "states", lambda session, ids, *a: dict.fromkeys(ids, "error"))
    monkeypatch.setattr(publish_connection, "status",
                        lambda *a: {"state": "error", "fix": "repo_needs_action", "reason": None})
    before, row, ids, count = see()
    assert (ids, count) == ([str(cid)], 1)
    assert row["sources"] == {"metrika": "reauth", "webmaster": "ok", "gsc": "off", "ga4": "off"}
    assert {p["where"] for p in before["problems"]} == {"metrika", "publish"}
    db.execute(update(Client).where(Client.id == cid).values(site_off_at=now(), publishing_paused_at=now(),
                                                             publishing_paused_role="client"))
    db.commit()
    card, listed, ids, count = see()
    assert (ids, count, listed["problem"]) == ([], 0, False)
    assert listed["sources"] == {"metrika": "paused", "webmaster": "paused", "gsc": "off", "ga4": "off"}
    assert {s["key"]: s["state"] for s in card["sources"]} == listed["sources"]
    assert {s["reason"] for s in card["sources"] if s["state"] == "paused"} == {"site_off"}
    # полученное остается, сбой нет
    assert [p["key"] for s in card["sources"] for p in s["parts"]] == ["webmaster", "search"]
    assert card["next_action"] == card["next_publish"] == {"code": "site_off", "who": "client"}
    assert card["problems"] == [{"where": "paused", "reason": "client"}]  # пауза остается: ее ставили отдельно
    assert card["stage"] == before["stage"] == listed["stage"]  # этап прежний: доступы сохранены
    assert card["sources"][0]["checked_at"] == before["sources"][0]["checked_at"]
    db.execute(update(Client).where(Client.id == cid).values(site_off_at=None, publishing_paused_at=None))
    db.commit()
    assert see()[0]["problems"] == before["problems"]


def test_card_without_email_is_honest(web, db, gw, monkeypatch):
    b = boss(web, monkeypatch)
    cid = make(db, "Без почты", site=False)
    uid = db.scalar(select(Membership.user_id).where(Membership.client_id == cid))
    db.execute(update(AppUser).where(AppUser.id == uid).values(email=None, yandex_uid="777", yandex_login="someone"))
    db.commit()
    card = b.get("/api/admin/clients/%s/overview" % cid).json()
    assert card["owner"]["email"] is None and card["owner"]["login_methods"] == ["yandex"]
    assert card["owner"]["yandex_login"] == "someone"  # для связи: логин Яндекса только в карточке
    assert card["stage"] == "registered" and card["next_action"]["code"] == "add_site" and card["site"] is None
    assert card["next_publish"] == {"code": "add_site", "who": "client"}


def test_card_never_shows_google_numbers(web, db, gw, monkeypatch):
    b = boss(web, monkeypatch)
    cid = make(db, "Google", google="active", gsc_site_url="sc-domain:example.test", ga4_property_id="1")
    rec(db, cid, "google_search", {"impressions": 98765, "clicks": 4321, "ctr": 4.4, "avg_position": 7.7})
    rec(db, cid, "google_traffic", {"sessions": 13579, "users": 2468})
    text = b.get("/api/admin/clients/%s/overview" % cid).text
    for number in ("98765", "4321", "13579", "2468"):
        # число отдельным значением, а не цифры внутри случайного id или времени (id совпадал на CI PR 926)
        assert not re.search(r"(?<![0-9A-Za-z.-])%s(?![0-9A-Za-z.-])" % number, text), number
    card = b.get("/api/admin/clients/%s/overview" % cid).json()
    parts = {p["key"]: p for s in card["sources"] for p in s["parts"]}
    assert parts["google_search"]["observed_at"] is None  # ни даты, ни периода (решение 110)
    assert {s["key"]: s["state"] for s in card["sources"]}["gsc"] == "ok"
    assert "98765" not in stable_text(b.get("/api/admin/clients").text)


def test_card_yandex_parts_have_date_and_counts_but_no_values(web, db, gw, monkeypatch):
    b = boss(web, monkeypatch)
    cid = make(db, "Яндекс", yandex="active", **CHOSEN)
    rec(db, cid, "goals", {"visits": 24680, "visits_no_robots": 24000})
    card = b.get("/api/admin/clients/%s/overview" % cid)
    stable = stable_text(card.text)
    assert "24680" not in stable and "24000" not in stable  # числа клиента в админку не идут
    goals = next(p for s in card.json()["sources"] for p in s["parts"] if p["key"] == "goals")
    assert goals["observed_at"] is not None and goals["have"] == 2 and goals["status"] == "ok"


def test_card_access_and_not_found(web, db, gw, monkeypatch):
    b = boss(web, monkeypatch)
    cid = make(db, "Чужой")
    assert TestClient(app).get("/api/admin/clients/%s/overview" % cid).status_code == 401
    assert b.get("/api/admin/clients/%s/overview" % uuid.uuid4()).status_code == 404
    assert b.get("/api/admin/clients/not-a-uuid/overview").status_code == 404
    gw.info = y.YandexUser("3003", "olga", "Ольга")
    olga = TestClient(app, follow_redirects=False)
    sign_in(olga, "code-2")
    assert olga.get("/api/admin/clients/%s/overview" % cid).json() == {"error": "admin_only"}
    b.post("/api/admin/admins", json={"login": "olga"}, headers=H)
    sign_in(olga)  # выдача роли закрыла прежний сеанс
    assert olga.get("/api/admin/clients/%s/overview" % cid).status_code == 200  # «Клиенты» открыт по умолчанию
    uid = db.scalar(select(AppUser.id).where(AppUser.yandex_login == "olga"))
    b.put("/api/admin/admins/%s/sections" % uid, json={"sections": []}, headers=H)
    assert olga.get("/api/admin/clients/%s/overview" % cid).json() == {"error": "section_closed"}
    assert olga.get("/api/admin/clients").json() == {"error": "section_closed"}


def test_list_has_no_secrets_or_finance(web, db, gw, monkeypatch):
    b = boss(web, monkeypatch)
    make(db, "Секреты", yandex="active", google="active", **CHOSEN)
    text = b.get("/api/admin/clients").text + b.get("/api/admin/clients/%s/overview" % db.scalar(
        select(Client.id).where(Client.name == "Секреты"))).text
    for word in ("access_token", "refresh_token", "password", "amount", "payment", "provider_uid"):
        assert word not in text, word


def test_activity_marked_only_by_own_cabinet_requests(web, db, gw, monkeypatch):
    """Решение 945: запрос человека к своему кабинету пишет membership.last_active_at (не чаще раза в 10 минут);
    маршруты админки и чтение списка админом активность клиента не меняют."""
    sign_in(web)
    cid = db.scalar(select(Membership.client_id))
    assert db.scalar(select(Membership.last_active_at).where(Membership.client_id == cid)) is None
    assert web.get("/api/me").status_code == 200  # /api/me грузит и админка: не активность (приемка, Н1)
    assert db.scalar(select(Membership.last_active_at).where(Membership.client_id == cid)) is None
    assert web.get("/api/package").status_code == 200
    first = db.scalar(select(Membership.last_active_at).where(Membership.client_id == cid))
    assert first is not None
    web.get("/api/package")
    db.expire_all()
    assert db.scalar(select(Membership.last_active_at).where(Membership.client_id == cid)) == first  # не чаще


def views(b, **params):
    r = b.get("/api/admin/clients", params=params)
    assert r.status_code == 200, r.text
    return r.json()


def staff_id(db):
    return db.scalar(select(AppUser.id).where(AppUser.platform_role == "super_admin"))


def test_mine_filter_counts_and_summary(web, db, gw, monkeypatch):
    """Один список: «Мои» это членства сотрудника, строка несет ту же сводку, что «Мои сайты»."""
    b = boss(web, monkeypatch)
    own, other = make(db, "Свой"), make(db, "Чужой", url="https://other.example.test")
    db.add(Membership(user_id=staff_id(db), client_id=own, role="owner"))
    db.commit()
    out = views(b)
    assert {i["name"] for i in out["items"]} == {"Свой", "Чужой"}
    assert out["counts"]["views"] == {"all": 2, "mine": 1, "stalls": 0, "wait": 0, "tests": 0, "archive": 0}
    rows = {i["name"]: i["summary"] for i in out["items"]}
    assert rows["Свой"]["id"] == str(own) and rows["Свой"]["next"]["code"] and rows["Чужой"]["id"] == str(other)
    assert set(rows["Чужой"]["services"]) == {"yandex", "google", "site", "telegram", "vk", "threads"}
    mine = views(b, view="mine")
    assert [i["name"] for i in mine["items"]] == ["Свой"] and mine["matched"] == 1
    assert mine["counts"]["views"]["all"] == 2 and mine["counts"]["site_added"] == 1  # этапы внутри отбора
    assert views(b, view="mine", q="other")["matched"] == 0
    assert b.get("/api/admin/clients", params={"view": "bogus"}).status_code == 422


def test_visits_of_every_site_are_shown_to_the_employee(web, db, gw, monkeypatch):
    """Кабинет клиента открыт сотруднику целиком, поэтому и визиты в строке есть у всех (решение 1666)."""
    b = boss(web, monkeypatch)
    own, led, foreign = (make(db, n, url=f"https://{n}.example.test") for n in ("own", "led", "foreign"))
    db.add(Membership(user_id=staff_id(db), client_id=own, role="owner"))
    colleague = db.scalar(select(Membership.user_id).where(Membership.client_id == led))
    db.execute(update(AppUser).where(AppUser.id == colleague).values(platform_role="admin"))
    db.commit()
    monkeypatch.setattr(sites_overview, "_visits", lambda _db, _sites, ids: {i: {"count": 7} for i in ids})
    got = {i["name"]: i["summary"]["visits"] for i in views(b)["items"]}
    assert got == {"own": {"count": 7}, "led": {"count": 7}, "foreign": {"count": 7}}
    assert foreign


def test_stalls_filter_oldest_first_and_empty_staff_project(web, db, gw, monkeypatch):
    b = boss(web, monkeypatch)
    fresh, old, calm = make(db, "Недавно"), make(db, "Давно"), make(db, "Идет")

    def seen(cid, step, days, who="team"):
        client_stall._log(db, client_stall.SEEN, cid, now() - timedelta(days=days), step=step, code="x", who=who,
                          text="Причина")

    seen(fresh, "site", 2)
    seen(old, "company", 1)  # считается самая давняя остановка, а не последняя
    seen(old, "site", 9, "client")
    db.commit()
    out = views(b, view="stalls", sort="waiting", dir="asc")
    assert [i["name"] for i in out["items"]] == ["Давно", "Недавно"] and out["counts"]["views"]["stalls"] == 2
    first = out["items"][0]["stalls"]
    assert [s["step"] for s in first] == ["site", "company"]  # один клиент один раз, все шаги, давние первыми
    assert first[0]["who"] == "client" and first[0]["text"] == "Причина" and first[0]["hours"] == 216
    assert next(i for i in views(b)["items"] if i["id"] == str(calm))["stalls"] == []
    # очередь напоминает и о проекте сотрудника с заполненным брифом: из списка он не пропадает
    mine = db.scalar(select(Membership.client_id).where(Membership.user_id == staff_id(db)))
    db.add(Brief(client_id=mine, data={"company": "Мы"}))
    seen(mine, "site", 3)
    db.commit()
    assert str(mine) in {i["id"] for i in views(b, view="stalls")["items"]}
    # метка «Тест» снимает клиента с очереди сразу
    db.execute(update(Client).where(Client.id == old).values(test=True))
    db.commit()
    assert "Давно" not in names(b.get("/api/admin/clients", params={"view": "stalls"}))


def test_waiting_for_client_and_tests_filters(web, db, gw, monkeypatch):
    """«Ждем клиента»: хотя бы одна остановка за клиентом. «Тесты»: метка команды, архивных там нет."""
    b = boss(web, monkeypatch)
    theirs, both, ours, probe, gone = (make(db, n) for n in ("Клиент", "Оба", "Команда", "Тест", "Архив"))
    for cid, step, who in ((theirs, "site", "client"), (both, "site", "team"), (both, "company", "client"),
                           (ours, "site", "team")):
        days = 9 if who == "team" else 2 if cid == theirs else 1
        client_stall._log(db, client_stall.SEEN, cid, now() - timedelta(days=days), step=step, code="x", who=who,
                          text="")
    db.execute(update(Client).where(Client.id.in_([probe, gone])).values(test=True))
    db.execute(update(Client).where(Client.id == gone).values(archived_at=now()))
    db.commit()
    wait, tests = views(b, view="wait"), views(b, view="tests")
    assert {i["name"] for i in wait["items"]} == {"Клиент", "Оба"} and [i["name"] for i in tests["items"]] == ["Тест"]
    # ждем клиента дольше там, где дольше стоит его шаг, а не шаг команды
    assert [i["name"] for i in views(b, view="wait", sort="waiting", dir="asc")["items"]] == ["Клиент", "Оба"]
    assert [i["name"] for i in views(b, view="stalls", sort="waiting", dir="asc")["items"]][-1] == "Клиент"
    assert wait["counts"]["views"] == {"all": 4, "mine": 0, "stalls": 3, "wait": 2, "tests": 1, "archive": 1}


def test_order_by_visits_plan_and_lead(web, db, gw, monkeypatch):
    """Порядок по столбцам считается по всему списку, а не по странице; пропуск в конце при любом направлении."""
    b = boss(web, monkeypatch)
    ids = {n: make(db, n, url=f"https://{n}.example.test") for n in ("one", "two", "zero", "none")}
    counts = {ids["one"]: 5, ids["two"]: 40, ids["zero"]: 0}
    monkeypatch.setattr(sites_overview, "_visits",
                        lambda _db, _sites, asked: {i: {"count": counts[i]} for i in asked if i in counts})

    def order(sort, direction, **params):
        return [i["name"] for i in views(b, sort=sort, dir=direction, **params)["items"]]

    assert order("visits", "desc") == ["two", "one", "zero", "none"]
    assert order("visits", "asc") == ["zero", "one", "two", "none"]
    assert order("visits", "desc", limit=1, offset=1) == ["one"]
    monkeypatch.setattr(client_overview, "plans", lambda _db, _ids: {
        ids[n]: {"title": n, "kind": "paid", "started_on": "2026-12-01", "ends_on": "2099-01-01", "days_left": 9,
                 "articles_per_month": k} for n, k in (("one", 30), ("zero", 10))})
    assert order("plan", "desc")[:2] == ["one", "zero"] and order("plan", "asc")[:2] == ["zero", "one"]
    for name, person in (("one", "яна"), ("two", "Анна")):
        user = db.scalar(select(Membership.user_id).where(Membership.client_id == ids[name]))
        db.execute(update(AppUser).where(AppUser.id == user).values(platform_role="admin", display_name=person))
    db.commit()
    assert order("lead", "asc")[:2] == ["two", "one"] and order("lead", "desc")[:2] == ["one", "two"]
    # имя неизвестно (client_contacts.name_known): сотрудник стоит по началу почты, как подписан
    nameless = db.scalar(select(Membership.user_id).where(Membership.client_id == ids["one"]))
    db.execute(update(AppUser).where(AppUser.id == nameless).values(display_name="aa", email="aa@example.test"))
    db.commit()
    assert order("lead", "asc")[:2] == ["one", "two"]


def test_visits_order_hides_numbers_of_a_closed_site(web, db, gw, monkeypatch):
    """Чьи визиты сотруднику не показаны, того и в порядке по визитам нет: место в списке тоже число."""
    b = boss(web, monkeypatch)
    ids = [make(db, n, url=f"https://{n}.example.test") for n in ("low", "closed")]
    monkeypatch.setattr(sites_overview, "_visits",
                        lambda _db, _s, asked: {i: {"count": 1 + 9 * ids.index(i)} for i in asked})
    db.execute(delete(Membership).where(Membership.client_id == ids[1]))  # проект без владельца сотруднику не открыт
    db.commit()
    out = views(b, sort="visits", dir="desc")["items"]
    assert [(i["name"], (i["summary"]["visits"] or {}).get("count")) for i in out] == [("low", 1), ("closed", None)]


def test_visits_order_reads_the_current_site_and_the_shared_one(web, db, gw, monkeypatch):
    """Порядок считает визиты нынешнего адреса каждого сайта, и общий сайт команды стоит в нем наравне с остальными."""
    b = boss(web, monkeypatch)
    ids = [make(db, n, url=f"https://{n}.example.test") for n in ("low", "shared")]
    db.execute(delete(Membership).where(Membership.client_id == ids[1]))  # открыт только как общий сайт команды
    db.commit()
    monkeypatch.setattr(clients_routes.team_project, "shared", lambda _db, _user: (_db.get(Client, ids[1]), "x"))
    monkeypatch.setattr(sites_overview, "_visits",
                        lambda _db, sites, asked: {i: {"count": 1 + 9 * ids.index(i)} for i in asked if i in sites})
    assert [i["name"] for i in views(b, sort="visits", dir="desc")["items"]] == ["shared", "low"]


def test_visits_failure_keeps_the_list(web, db, gw, monkeypatch):
    b = boss(web, monkeypatch)
    make(db, "Есть")

    def broken(*_a):
        raise RuntimeError("x")

    monkeypatch.setattr(sites_overview, "_visits", broken)
    assert [i["name"] for i in views(b, sort="visits")["items"]] == ["Есть"]


def test_test_projects_are_last_in_any_order(web, db, gw, monkeypatch):
    b = boss(web, monkeypatch)
    probe = make(db, "Абв")
    make(db, "Где")
    make(db, "Ежз")
    db.execute(update(Client).where(Client.id == probe).values(test=True))
    db.commit()
    for params in ({}, {"sort": "name", "dir": "asc"}, {"sort": "name", "dir": "desc"}):
        assert names(b.get("/api/admin/clients", params=params))[-1] == "Абв", params


def test_broken_summary_leaves_the_list(web, db, gw, monkeypatch):
    b = boss(web, monkeypatch)
    make(db, "Клиент")

    def fail(session, *_a):
        session.execute(text("select 1 / 0"))  # именно ошибка базы: без вложенной транзакции упал бы и весь ответ

    monkeypatch.setattr(sites_overview, "_rows", fail)
    out = views(b)
    assert [i["name"] for i in out["items"]] == ["Клиент"] and out["items"][0]["summary"] is None


def test_card_marks_results_behind_only_after_ninety_days(web, db, gw, monkeypatch):
    """Пометка «Проверьте результат» только команде и только когда после 90 дней людей из поиска не видно."""
    b = boss(web, monkeypatch)
    cid = make(db, "Срок", **CHOSEN)
    today = now().astimezone(site_health.MSK).date()
    url = "/api/admin/clients/%s/overview" % cid
    assert b.get(url).json()["outlook_behind"] is None  # статей нет
    published(db, cid, "fresh", today - timedelta(days=30))
    assert b.get(url).json()["outlook_behind"] is None  # рано
    published(db, cid, "old", today - timedelta(days=120))
    db.get(Client, cid).internal = True  # работа идет; без подключенного продвижения отставания не считаем
    db.commit()
    assert b.get(url).json()["outlook_behind"] == 120
