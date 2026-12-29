"""Вход клиента в кабинет, который завел сотрудник (Issue #1671, шаг 2; echo_api.client_seat).

Инварианты: проект остается за сотрудником, адреса и данные прежние; клиент входит только подтвержденным адресом; до
его входа статьи согласует и разрешает менять сайт сотрудник, после входа только клиент; закрытый вход возвращает
права сотруднику и снимает разрешения клиента; на проект одно место; чужие проекты и свой кабинет клиента не задеты.
"""
import uuid
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from notify_support import make_article, make_published
from sqlalchemy import select, text
from test_admin_ai_keys import staff_user
from test_client_invites import URL, actions, boss, box, email_login, invite  # noqa: F401
from test_project_handoff import project, uid
from test_publisher import T0
from test_service_package import make_pkg
from test_work_access import pay

from echo_api import access, articles_routes, client_delete, client_seat, page_edit, page_merge, site_edit
from echo_api import service_activation as sa
from echo_api import service_package as sp
from echo_api import yandex_oauth as y
from echo_api.config import get_settings
from echo_api.main import app
from echo_api.models import (
    AccessGrant,
    AppUser,
    AuditLog,
    Client,
    DeletionRequest,
    Membership,
    PageEditSetting,
    PageMergeItem,
    Publication,
    ServicePlan,
    Site,
    SiteEdit,
    SiteEditSetting,
    now,
)

H = {"Origin": ORIGIN}
MAIL = "shop@mail.ru"


def path(cid, user_id=None):
    return f"/api/admin/clients/{cid}/login" + (f"/{user_id}" if user_id else "")


def give(c, cid, email=MAIL):
    return c.post(path(cid), json={"email": email}, headers=H)


def card(c, cid):
    r = c.get(f"/api/admin/clients/{cid}/overview")
    assert r.status_code == 200, r.text
    return r.json()["login"]


def person(db, email=MAIL):
    db.expire_all()
    return db.scalar(select(AppUser).where(AppUser.email == email))


def seats(db):
    db.expire_all()
    return {(m.client_id, m.role) for m in db.scalars(select(Membership).join(
        AppUser, AppUser.id == Membership.user_id).where(AppUser.platform_role == "client"))}


@pytest.fixture
def hire(boss, gw, db, monkeypatch):  # noqa: F811
    def add(*who, sections=("clients",)):
        monkeypatch.setenv("ECHO_SIGNUP", "open")
        c = staff_user(gw, db, *who, sections=sections)
        monkeypatch.setenv("ECHO_SIGNUP", "closed")
        return c
    return add


@pytest.fixture
def olga(hire, db):
    """Сотрудник с разделом «Клиенты», ведет один проект. Приглашать в готовый кабинет тариф ей не нужен."""
    c = hire()
    c.cid = project(db, uid(db, "olga"))
    c.headers["X-Echo-Project"] = str(c.cid)  # у нее есть и свой проект
    return c


@pytest.fixture
def listed(olga, monkeypatch):
    monkeypatch.setenv("ECHO_SIGNUP", "allowlist")


@pytest.fixture
def pair(olga, box, listed, db):  # noqa: F811
    """Сотрудник и вошедший клиент."""
    assert give(olga, olga.cid).status_code == 201
    shop, r = email_login(box, MAIL)
    assert r.status_code == 200, r.text
    return olga, shop


# ---- приглашение ------------------------------------------------------------------------------------------------

def test_invite_letter_names_the_site_and_card_waits(olga, box, listed, db):  # noqa: F811
    assert card(olga, olga.cid) == {"status": "none", "can_invite": True, "signup_closed": False}
    r = give(olga, olga.cid, " Shop@Mail.ru ")
    assert r.status_code == 201, r.text
    body = r.json()
    assert (body["status"], body["login"], body["mail_status"], body["can_resend"]) == (
        "invited", MAIL, "accepted", True)
    assert card(olga, olga.cid) == body
    [(to, subject, letter)] = box.sent
    assert to == MAIL and subject == "Ваш кабинет в Echo AI"
    assert "кабинет сайта client.example" in letter and "/login" in letter
    assert all(MAIL not in str(d) for _, d in actions(db))
    assert seats(db) == set()  # до входа доступа нет


def test_client_enters_the_same_cabinet_and_owns_nothing(pair, db):
    olga, shop = pair
    me = shop.get("/api/me").json()
    assert me["client"]["id"] == str(olga.cid) and me["site"]["url"] == "https://client.example"
    assert (me["membership_role"], me["decides"], me["view_only"], me["platform_role"]) == (
        "member", True, False, "client")
    assert [p["id"] for p in me["projects"]] == [str(olga.cid)]
    assert seats(db) == {(olga.cid, "member")}
    assert db.scalar(select(Membership.role).where(Membership.user_id == uid(db, "olga"))) == "owner"
    assert olga.get("/api/me").json()["decides"] is False
    shown = card(olga, olga.cid)
    assert (shown["status"], shown["login"], shown["disabled"]) == ("joined", MAIL, False)
    assert db.scalars(select(AuditLog.action).where(AuditLog.client_id == olga.cid,
                                                    AuditLog.action == "client.joined")).all() == ["client.joined"]
    [item] = olga.get(URL).json()["items"]
    assert (item["status"], item["client_id"], item["client_name"]) == ("registered", str(olga.cid), "Клиент")


def test_client_enters_through_yandex(olga, box, listed, gw, db):  # noqa: F811
    assert give(olga, olga.cid, "petr.shop@yandex.ru").status_code == 201
    gw.info = y.YandexUser("7007", "petr-shop", "Петр")
    c = TestClient(app, follow_redirects=False)
    sign_in(c)
    assert c.get("/api/me").json()["client"]["id"] == str(olga.cid)
    assert seats(db) == {(olga.cid, "member")}


def test_strict_payment_mode_lets_the_client_in_but_opens_no_own_project(olga, box, listed, db, monkeypatch):  # noqa: F811
    assert give(olga, olga.cid).status_code == 201
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    shop, r = email_login(box, MAIL)
    assert r.status_code == 200, r.text
    assert seats(db) == {(olga.cid, "member")}
    r = shop.post("/api/projects", json={"name": "Свой"}, headers=H)
    assert r.status_code >= 400 and seats(db) == {(olga.cid, "member")}


def test_other_address_does_not_enter(olga, box, listed, db):  # noqa: F811
    assert give(olga, olga.cid).status_code == 201
    _, r = email_login(box, "other@mail.ru")
    assert r is None and seats(db) == set()


def test_existing_account_gets_the_site_at_once(olga, box, listed, db):  # noqa: F811
    first = olga.cid
    second = project(db, uid(db, "olga"), url="https://second.example", name="Второй")
    assert give(olga, first).status_code == 201
    shop, _ = email_login(box, MAIL)
    sent = len(box.sent)
    r = give(olga, second)
    assert r.status_code == 201 and r.json()["status"] == "joined"
    assert len(box.sent) == sent  # письма нет: сайт уже в списке у клиента
    assert seats(db) == {(first, "member"), (second, "member")}
    assert {p["id"] for p in shop.get("/api/me").json()["projects"]} == {str(first), str(second)}
    assert "client.login_opened" in [a for a, _ in actions(db)]


def test_person_with_two_accounts_gets_the_site_in_the_one_with_this_address(olga, listed, db):
    """Вошел через Яндекс с логином-адресом, потом по почте: сайт появляется в аккаунте с приглашенным адресом."""
    db.add(AppUser(yandex_uid="77", yandex_login=MAIL, display_name="Яндекс", created_at=now() - timedelta(days=9)))
    db.add(AppUser(email=MAIL, email_verified_at=now(), display_name="Почта"))
    db.commit()
    assert give(olga, olga.cid).json()["status"] == "joined"
    assert client_seat.people(db, [olga.cid]) == {olga.cid: {person(db).id}}


def test_account_registered_meanwhile_enters_by_invite_and_keeps_own_cabinet(olga, box, listed, db, monkeypatch):  # noqa: F811
    """Приглашение ждало, а человек уже завел свой кабинет: сайт добавится при следующем входе, свой останется."""
    assert give(olga, olga.cid, "petr.shop@yandex.ru").status_code == 201
    own = Client(name="Свой", slug="c-own00001")
    me = AppUser(email="petr.shop@yandex.ru", email_verified_at=now(), display_name="Петр")
    db.add_all([own, me])
    db.flush()
    db.add(Membership(user_id=me.id, client_id=own.id, role="owner"))
    db.commit()
    _, r = email_login(box, "petr.shop@yandex.ru")
    assert r.status_code == 200, r.text
    assert seats(db) == {(own.id, "owner"), (olga.cid, "member")}
    db.refresh(own)
    assert own.name == "Свой"


@pytest.mark.parametrize("breaks,code", [
    ("internal", "project_unavailable"), ("deleted", "project_unavailable"), ("deletion", "project_unavailable"),
    ("approved", "project_unavailable"),
    ("empty", "project_unavailable"), ("client", "client_owns"),
])
def test_unsuitable_project_is_refused(olga, listed, db, breaks, code):
    c = db.get(Client, olga.cid)
    if breaks == "internal":
        c.internal = True
    elif breaks == "deleted":
        c.status = "deleted"
    elif breaks in ("deletion", "approved"):
        db.add(DeletionRequest(client_id=c.id, client_ref=str(c.id), requested_by=uid(db, "olga"),
                               status="new" if breaks == "deletion" else "approved"))
    elif breaks == "empty":
        db.execute(text("DELETE FROM membership WHERE client_id = :c"), {"c": c.id})
    else:
        owner = AppUser(email="own@mail.ru", email_verified_at=now(), display_name="Клиент")
        db.add(owner)
        db.flush()
        db.add(Membership(user_id=owner.id, client_id=c.id, role="owner"))
    db.commit()
    r = give(olga, olga.cid)
    assert (r.status_code, r.json()) == (409, {"error": code})
    assert db.scalar(select(AccessGrant.id)) is None
    if code == "client_owns":
        assert card(olga, olga.cid) == {"status": "own"}
    elif breaks != "deleted":
        assert card(olga, olga.cid) == {"status": "none", "can_invite": False, "signup_closed": False}


def test_wrong_person_or_address(olga, listed, db):
    other = project(db, uid(db, "olga"), url="https://second.example", name="Второй")
    assert give(olga, olga.cid, "ivan@yandex.ru").json() == {"error": "staff_account"}
    assert give(olga, olga.cid, "без собаки").json() == {"error": "invalid_email"}
    assert give(olga, uuid.uuid4()).status_code == 404 and give(olga, "x").status_code == 404
    off = AppUser(email="off@mail.ru", email_verified_at=now(), display_name="Ушел", disabled_at=now())
    db.add(off)
    db.commit()
    assert give(olga, olga.cid, "off@mail.ru").json() == {"error": "account_disabled"}
    assert give(olga, olga.cid).status_code == 201
    assert give(olga, olga.cid, "new@mail.ru").json() == {"error": "seat_invited"}  # место ждет другого
    assert give(olga, olga.cid, " Shop@mail.ru").json() == {"error": "already_invited"}
    assert card(olga, olga.cid)["login"] == MAIL
    assert give(olga, other).json() == {"error": "invited_elsewhere"}


def test_neighbour_projects_are_not_mixed_up(olga, box, listed, db):  # noqa: F811
    """У одного сотрудника два клиента и сайт с заявкой на удаление: приглашение, вход и закрытие касаются одного."""
    one, two = olga.cid, project(db, uid(db, "olga"), url="https://second.example", name="Второй")
    gone = project(db, uid(db, "olga"), url="https://gone.example", name="Удаляют")
    for cid, status in ((gone, "new"), (one, "declined")):
        db.add(DeletionRequest(client_id=cid, client_ref=str(cid), status=status, requested_by=uid(db, "olga")))
    db.commit()
    other = "second@mail.ru"
    assert give(olga, two, other).status_code == 201
    assert card(olga, one) == {"status": "none", "can_invite": True, "signup_closed": False}
    assert give(olga, one).status_code == 201
    assert ["second.example" in letter for _, _, letter in box.sent] == [True, False]

    email_login(box, MAIL)
    assert seats(db) == {(one, "member")} and card(olga, two)["status"] == "invited"  # чужое приглашение цело
    email_login(box, other)
    mine, their = person(db).id, person(db, other).id
    assert client_seat.people(db, [one]) == {one: {mine}}
    assert client_seat.may_consent(db, one, mine) and not client_seat.may_consent(db, one, their)
    assert (card(olga, one)["login"], card(olga, two)["login"]) == (MAIL, other)
    assert give(olga, one, "third@mail.ru").json() == {"error": "already_joined"}

    assert olga.delete(path(one, their), headers=H).status_code == 404
    assert olga.delete(path(one, mine), headers=H).status_code == 200
    assert seats(db) == {(two, "member")} and card(olga, two)["status"] == "joined"


def test_section_is_required(olga, hire):
    c = hire("4004", "vera", sections=("articles",))
    assert give(c, olga.cid).status_code == 403
    assert c.delete(path(olga.cid, uuid.uuid4()), headers=H).status_code == 403


def test_closed_registration_belongs_to_the_owner_of_the_service(olga, boss, box, db):  # noqa: F811
    assert card(olga, olga.cid)["signup_closed"] is True and card(boss, olga.cid)["signup_closed"] is False
    r = give(olga, olga.cid)
    assert (r.status_code, r.json()) == (403, {"error": "signup_closed"})
    assert give(boss, olga.cid).json()["signup_closed"] is False
    assert card(olga, olga.cid)["signup_closed"] is False  # пригласил суперадмин: вход открыт, письмо повторит и Ольга
    owner = db.scalar(select(AppUser).where(AppUser.platform_role == "super_admin"))
    owner.disabled_at = now()  # закрыли вход тому, кто пригласил: по его письму уже не войти, и карточка это говорит
    db.commit()
    assert card(olga, olga.cid)["signup_closed"] is True
    owner.disabled_at = None
    db.execute(text("UPDATE access_grant SET mail_sent_at = now() - interval '1 hour'"))
    db.commit()
    [invited] = olga.get(URL).json()["items"]
    r = olga.post(f"{URL}/{invited['id']}/resend", headers=H)
    assert r.status_code == 200, r.text
    _, r = email_login(box, MAIL)
    assert r.status_code == 200 and seats(db) == {(olga.cid, "member")}


def test_closed_registration_does_not_stop_a_person_who_has_an_account(olga, box, db):  # noqa: F811
    db.add(AppUser(email=MAIL, email_verified_at=now(), display_name="Клиент"))
    db.commit()
    assert give(olga, olga.cid).json()["status"] == "joined" and seats(db) == {(olga.cid, "member")}


def test_closed_after_the_invite_shows_that_the_letter_cannot_be_repeated(olga, boss, box, listed, db,  # noqa: F811
                                                                          monkeypatch):
    invite_id = give(olga, olga.cid).json()["invite_id"]
    monkeypatch.setenv("ECHO_SIGNUP", "closed")
    db.execute(text("UPDATE access_grant SET mail_sent_at = now() - interval '1 hour'"))
    db.commit()
    for c in (olga, boss):  # решает тот, кто пригласил, а не тот, кто смотрит
        assert card(c, olga.cid)["signup_closed"] is True
        assert c.post(f"{URL}/{invite_id}/resend", headers=H).json() == {"error": "signup_closed"}
    assert email_login(box, MAIL)[1] is None


def test_resend_cancel_and_expired(olga, box, listed, db):  # noqa: F811
    first = give(olga, olga.cid).json()["invite_id"]
    assert olga.post(f"{URL}/{first}/resend", headers=H).json() == {"error": "resend_too_soon"}
    db.execute(text("UPDATE access_grant SET mail_sent_at = now() - interval '1 hour'"))
    db.commit()
    r = olga.post(f"{URL}/{first}/resend", headers=H)
    assert r.status_code == 200, r.text
    assert [s for _, s, _ in box.sent] == ["Ваш кабинет в Echo AI"] * 2
    db.execute(text("UPDATE access_grant SET mail_sent_at = NULL"))
    db.get(Client, olga.cid).internal = True
    db.commit()
    assert olga.post(f"{URL}/{first}/resend", headers=H).json() == {"error": "project_unavailable"}
    db.get(Client, olga.cid).internal = False
    db.execute(text("UPDATE access_grant SET expires_at = :t"), {"t": now() - timedelta(minutes=1)})
    db.commit()
    assert card(olga, olga.cid)["status"] == "expired"
    _, r = email_login(box, MAIL)
    assert r is None
    second = give(olga, olga.cid, "new@mail.ru").json()  # истекшее не держит место
    assert second["status"] == "invited" and second["login"] == "new@mail.ru"
    assert olga.delete(f"{URL}/{second['invite_id']}", headers=H).status_code == 204
    assert card(olga, olga.cid) == {"status": "none", "can_invite": True, "signup_closed": False}


def test_place_lost_before_login_leaves_no_account(olga, box, listed, db):  # noqa: F811
    """Код уже отправлен, а проект за это время закрыли: полуготовый аккаунт без проекта не появляется."""
    assert give(olga, olga.cid).status_code == 201
    c = TestClient(app, follow_redirects=False)
    assert c.post("/auth/email/start", json={"email": MAIL, "consent": True}, headers=H).status_code == 200
    db.get(Client, olga.cid).internal = True
    db.commit()
    r = c.post("/auth/email/verify", json={"code": box.code(MAIL), "offer": True}, headers=H)
    assert r.status_code >= 400
    assert person(db) is None and seats(db) == set()


def test_lost_place_does_not_close_open_registration(olga, box, db, monkeypatch):  # noqa: F811
    """Регистрация открыта всем: негодное приглашение не делает человеку хуже, чем без него."""
    monkeypatch.setenv("ECHO_SIGNUP", "open")
    assert give(olga, olga.cid).status_code == 201
    db.get(Client, olga.cid).internal = True
    db.commit()
    shop, r = email_login(box, MAIL)
    assert r.status_code == 200, r.text
    me = shop.get("/api/me").json()
    assert me["membership_role"] == "owner" and me["client"]["id"] != str(olga.cid)
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    assert access.registration_target(db, get_settings(), {"email:" + MAIL}) == (False, None)


def test_deleted_project_takes_the_waiting_invite_with_it(olga, listed, db):
    """Адрес приглашенного, который не вошел, стирается вместе с проектом (docs/DATA-DELETION.md)."""
    other = project(db, uid(db, "olga"), url="https://second.example", name="Второй")
    assert give(olga, olga.cid).status_code == give(olga, other, "second@mail.ru").status_code == 201
    rows = select(AccessGrant.label).where(
        client_delete._person_where("access_grant", client_delete.people(db, olga.cid), olga.cid))
    assert db.scalars(rows).all() == [MAIL]


def test_deleted_project_takes_the_used_invite_too(pair, db):
    """Клиент остается: у него есть и свой кабинет. Его адрес, имя и комментарий в приглашении уходят с проектом."""
    olga, _ = pair
    own = Client(name="Свой", slug="c-own00002")
    db.add(own)
    db.flush()
    db.add(Membership(user_id=person(db).id, client_id=own.id, role="owner"))
    db.commit()
    ppl = client_delete.people(db, olga.cid)
    assert (ppl.delete, ppl.membership_only) == ([], 2)  # клиент и ведущий сотрудник
    rows = select(AccessGrant.label).where(client_delete._person_where("access_grant", ppl, olga.cid))
    assert db.scalars(rows).all() == [MAIL]


@pytest.mark.parametrize("waits,goes", [
    (None, True), ("client_invite", False), ("admin_invite", False), ("signup", True), ("same", True),
    ("expired", True), ("owns", False), ("team", False)])
def test_person_whose_login_was_closed_leaves_with_the_project(pair, box, db, waits, goes):  # noqa: F811
    """Проекта у него нет, и сам заявку на удаление он не подаст. Если его ждут в другом месте, аккаунт остается."""
    olga, _ = pair
    who = person(db).id
    assert olga.delete(path(olga.cid, who), headers=H).status_code == 200
    db.execute(text("DELETE FROM access_grant"))  # вход помнит и журнал: приглашения могло не быть
    if waits == "owns":
        own = Client(name="Свой", slug="c-own00003")
        db.add(own)
        db.flush()
        db.add(Membership(user_id=who, client_id=own.id, role="owner"))
    elif waits == "team":
        db.get(AppUser, who).platform_role = "admin"
    elif waits:
        kind = "client_invite" if waits in ("same", "expired") else waits
        db.add(AccessGrant(kind=kind, identity="email:" + MAIL, label=MAIL,
                           expires_at=now() + timedelta(days=-1 if waits == "expired" else 1),
                           invited_client_id=olga.cid if waits == "same" else None))
    db.commit()
    ppl = client_delete.people(db, olga.cid, lock=True)
    assert ppl.delete == ([who] if goes else []) and ppl.emails == ([MAIL] if goes else [])
    assert ppl.membership_only == 1  # только ведущий сотрудник


def test_person_who_is_in_the_project_leaves_with_it_even_if_awaited(pair, db):
    """Заявку подали при нем: приглашение в другое место удаление не останавливает, как и раньше."""
    olga, _ = pair
    db.add(AccessGrant(kind="admin_invite", identity="email:" + MAIL, label=MAIL, expires_at=now() + timedelta(days=1)))
    db.commit()
    assert client_delete.people(db, olga.cid).delete == [person(db).id]


def test_only_those_who_entered_leave_with_the_project(pair, db):
    """Чужая запись в журнале проекта и чужое приглашение ничего не решают."""
    olga, _ = pair
    who = person(db).id
    assert olga.delete(path(olga.cid, who), headers=H).status_code == 200
    guest = AppUser(email="guest@mail.ru", email_verified_at=now(), display_name="Гость")
    db.add(guest)
    db.flush()
    db.add_all([AuditLog(client_id=olga.cid, actor_user_id=guest.id, actor_role="client", action="brief.save"),
                AccessGrant(kind="client_invite", identity="email:third@mail.ru", label="third@mail.ru",
                            expires_at=now() + timedelta(days=1))])
    db.commit()
    assert client_delete.people(db, olga.cid).delete == [who]


def test_invite_used_by_the_other_account_of_the_same_mailbox_stays(olga, db):
    """ivan@yandex.ru и логин ivan это один ключ: по приглашению вошел второй аккаунт, проект у него другой."""
    mail_user, yandex = (AppUser(email="shop@yandex.ru", display_name="Почта"),
                         AppUser(yandex_uid="77", yandex_login="shop", display_name="Яндекс"))
    other = Client(name="Другой", slug="c-other001")
    db.add_all([mail_user, yandex, other])
    db.flush()
    db.add_all([Membership(user_id=mail_user.id, client_id=olga.cid, role="member"),
                AccessGrant(kind="client_invite", identity="ya:shop", label="shop@yandex.ru", used_by=yandex.id,
                            used_at=now(), expires_at=now(), invited_client_id=other.id),
                AccessGrant(kind="signup", identity="ya:shop", label="shop", used_by=mail_user.id, used_at=now())])
    db.commit()
    ppl = client_delete.people(db, olga.cid)
    assert ppl.delete == [mail_user.id]
    rows = select(AccessGrant.kind).where(client_delete._person_where("access_grant", ppl, olga.cid))
    assert db.scalars(rows).all() == ["signup"]


def test_former_client_is_found_by_the_used_invite(pair, db):
    olga, _ = pair
    who = person(db).id
    assert olga.delete(path(olga.cid, who), headers=H).status_code == 200
    db.execute(text("DELETE FROM audit_log"))
    db.commit()
    assert client_delete.people(db, olga.cid).delete == [who]


def test_place_taken_away_during_login_rolls_everything_back(olga, box, listed, db, monkeypatch):  # noqa: F811
    assert give(olga, olga.cid).status_code == 201
    monkeypatch.setattr(client_seat, "take", lambda *_: False)
    _, r = email_login(box, MAIL)
    assert r is None or r.status_code >= 400
    assert person(db) is None and seats(db) == set()


# ---- кто решает -------------------------------------------------------------------------------------------------

def decide(c, art, decision="approve", **extra):
    return c.post(f"/api/articles/{art.id}/decision", headers=H,
                  json={"decision": decision, "content_sha256": art.content_sha256, **extra})


def test_staff_decides_until_the_client_enters(olga, box, listed, db):  # noqa: F811
    one, two = (make_article(db, db.get(Client, olga.cid), title=t, slug=t) for t in ("a", "b"))
    db.commit()
    assert olga.get("/api/me").json()["decides"] is True
    assert give(olga, olga.cid).status_code == 201
    assert decide(olga, one).status_code == 200  # приглашение само прав не забирает
    shop, _ = email_login(box, MAIL)
    r = decide(olga, two)
    assert (r.status_code, r.json()["error"]) == (403, "client_decides")
    r = decide(shop, two)
    assert r.status_code == 200 and r.json()["status"] == "approved", r.text


SWITCHES = ("/api/site/edit/permission", "/api/site/edit/old-posts", "/api/site/page-edit/permission",
            "/api/site/page-merge/permission")


@pytest.mark.parametrize("url", SWITCHES)
def test_only_the_client_allows_changing_the_site(pair, url):
    olga, shop = pair
    on = {"enabled": True, **({"version": "x"} if "page-" in url else {"confirm": True})}
    off = {"enabled": False}
    r = olga.put(url, json=on, headers=H)
    assert (r.status_code, r.json()["error"]) == (403, "client_decides")
    assert olga.put(url, json=off, headers=H).status_code != 403  # выключить может и сотрудник
    assert shop.put(url, json=on, headers=H).status_code != 403
    assert shop.put(url, json=off, headers=H).status_code != 403


def test_auto_accept_is_the_clients_choice(pair):
    olga, shop = pair
    r = olga.put("/api/articles/auto-accept", json={"enabled": True}, headers=H)
    assert (r.status_code, r.json()["error"]) == (403, "client_decides")
    assert shop.put("/api/articles/auto-accept", json={"enabled": True}, headers=H).status_code == 409  # нет тарифа


@pytest.fixture
def paid(pair, db, monkeypatch):
    """Оплаченный тариф, сотруднику открыт раздел «Тарифы и автопубликация»."""
    olga, shop = pair
    monkeypatch.setattr(sp, "today", lambda: T0.date())
    monkeypatch.setattr(articles_routes, "now", lambda: T0)
    client = db.get(Client, olga.cid)
    make_pkg(db, client, T0.date().replace(day=1), apm=30, term=1)
    pay(db, client)
    db.execute(text("INSERT INTO admin_access (user_id, section, granted_at) VALUES (:u, 'service_packages', now())"),
               {"u": uid(db, "olga")})
    db.commit()
    url = f"/api/admin/clients/{olga.cid}/service-activation"

    def switch(on):
        v = olga.get(url).json()
        return olga.put(url, headers=H, json={"site_id": v["site_id"], "package_id": v["package_id"], "enabled": on,
                                              "site_url": v["sites"][0]["url"]})
    switch.view = lambda: olga.get(url).json()
    return olga, shop, switch


AUTO = "/api/articles/auto-accept"


def auto(c, on=None):
    r = c.get(AUTO) if on is None else c.put(AUTO, json={"enabled": on}, headers=H)
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.parametrize("by_client", [True, False])
def test_release_without_consent_is_turned_on_only_by_the_client(paid, db, by_client):
    """Кто бы ни выключил автоматический выход, после входа клиента включает его он, а не сотрудник в карточке."""
    olga, shop, switch = paid
    assert auto(shop)["enabled"] is True and switch.view()["client_decides"] is False
    if by_client:
        auto(shop, False)
    else:
        assert switch(False).status_code == 200
    assert auto(shop) == {"enabled": False, "turned_off": True, "can_enable": True, "stopped": "place"}
    assert switch.view()["client_decides"] is True
    r = switch(True)
    assert (r.status_code, r.json()["error"]) == (403, "client_decides")
    assert auto(shop)["enabled"] is False
    assert auto(shop, True)["enabled"] is True


def test_new_plan_does_not_turn_the_release_on_for_the_client(paid, db):
    olga, shop, switch = paid
    auto(shop, False)
    v = switch.view()
    plan = ServicePlan(title="Другой", articles_per_month=20, term_months=1, price_minor=100)
    db.add(plan)
    db.commit()
    body = {"plan_id": str(plan.id), "expected_package_id": v["package_id"], "started_on": T0.date().isoformat(),
            "auto_publish": {"site_id": v["site_id"], "site_url": v["sites"][0]["url"]}}
    r = olga.put(f"/api/admin/clients/{olga.cid}/service-package", json=body, headers=H)
    assert (r.status_code, r.json()["error"]) == (403, "client_decides")
    assert switch.view()["package_id"] == v["package_id"] and auto(shop)["enabled"] is False


def test_staff_confirms_the_new_address_and_the_client_turns_on(paid, db):
    _, shop, switch = paid
    auto(shop, False)
    db.execute(text("UPDATE site SET url = 'https://new.example'"))
    db.commit()
    view = switch.view()
    assert (view["site_changed"], view["client_decides"], auto(shop)["can_enable"]) == (True, True, False)
    assert view["confirm_address"] is False  # режим выключен: подтверждать нечего
    assert switch(True).status_code == 403
    assert switch(False).status_code == 200
    assert switch.view()["site_changed"] is False and auto(shop, True)["enabled"] is True


def test_staff_checks_the_new_address_while_nobody_turned_the_release_off(paid, db):
    """Режим не выключали, его остановила смена адреса: сверка остается за сотрудником и после входа клиента."""
    olga, shop, switch = paid
    db.add(AuditLog(client_id=olga.cid, actor_role="client", action=sa.ADDRESS_CHANGED, object_id="", detail={}))
    db.commit()
    view = switch.view()
    assert (view["enabled"], view["site_changed"], view["client_decides"]) == (False, True, False)
    assert switch(True).status_code == 200 and auto(shop)["enabled"] is True


@pytest.mark.parametrize("joined", [True, False])
def test_new_address_is_confirmed_without_turning_the_release_off(paid, db, joined):
    """Первая принятая статья запомнила адрес, потом его сменили. Вошедшему клиенту режим не выключают: обратно включил
    бы только он. Без клиента порядок прежний: сотрудник выключает и включает."""
    olga, shop, switch = paid
    sa.remember(db, olga.cid)
    db.execute(text("UPDATE site SET url = 'https://new.example'"))
    db.commit()
    if not joined:
        assert olga.delete(path(olga.cid, person(db).id), headers=H).status_code == 200
    view = switch.view()
    assert (view["enabled"], view["site_changed"], view["confirm_address"]) == (True, True, joined)
    assert auto(olga)["enabled"] is False
    r = switch(True)
    if joined:
        assert r.status_code == 200 and auto(shop)["enabled"] is True
        assert (r.json()["site_changed"], r.json()["confirm_address"]) == (False, False)
    else:
        assert (r.status_code, r.json()["error"]) == (409, "site_changed")
        assert switch(False).status_code == 200 and switch(True).status_code == 200


def test_closed_login_returns_the_release_to_staff(paid, db):
    olga, shop, switch = paid
    auto(shop, False)
    assert olga.delete(path(olga.cid, person(db).id), headers=H).status_code == 200
    assert switch.view()["client_decides"] is False and switch(True).status_code == 200


def test_release_switch_while_the_login_is_being_closed(paid, db, monkeypatch):
    olga, shop, _ = paid
    auto(shop, False)
    cid, who, lock, closed = olga.cid, person(db).id, articles_routes.content.lock_client, []

    def late(*args):
        if not closed:
            closed.append(olga.delete(path(cid, who), headers=H).status_code)
        return lock(*args)

    monkeypatch.setattr(articles_routes.content, "lock_client", late)
    r = shop.put(AUTO, json={"enabled": True}, headers=H)
    assert closed == [200] and (r.status_code, r.json()["error"]) == (403, "owner_only")


@pytest.mark.parametrize("method,url", [
    ("put", "/api/site"), ("post", "/api/connections/yandex/start"), ("post", "/api/publishing/pause"),
    ("post", "/api/access-link"), ("post", "/api/strategy/approve"), ("post", "/api/site/off"),
])
def test_managing_stays_with_staff(pair, method, url):
    _, shop = pair
    r = getattr(shop, method)(url, json={}, headers=H)
    assert (r.status_code, r.json()["error"]) == (403, "owner_only")


def test_permission_lives_while_the_person_may_give_it(pair, db):
    olga, _ = pair
    site = db.scalar(select(Site).where(Site.client_id == olga.cid))
    client_id, who = olga.cid, person(db).id
    db.add_all([PageEditSetting(site_id=site.id, client_id=client_id, enabled=True, changed_at=now(), changed_by=who,
                                version=page_edit.PERMISSION_VERSION, merge_version=page_merge.PERMISSION_VERSION,
                                merge_at=now(), merge_by=who),
                SiteEditSetting(site_id=site.id, client_id=client_id, enabled=False, changed_at=now(),
                                old_version=site_edit.OLD_VERSION, old_by=who, old_at=now())])
    db.commit()

    def allowed():
        db.expire_all()
        return (page_edit.staff_allowed(db, site.id), page_merge.enabled(db, site.id),
                site_edit._old_accepted(db, site.id, (site_edit.OLD_VERSION,)))

    assert allowed() == (True, True, True)
    assert olga.delete(path(client_id, who), headers=H).status_code == 200
    assert allowed() == (False, False, False)
    staff = uid(db, "olga")  # прежнее разрешение ведущего сотрудника действует
    db.execute(text("UPDATE page_edit_setting SET changed_by = :u, merge_by = :u, merge_version = :v"),
               {"u": staff, "v": page_merge.PERMISSION_VERSION})
    db.execute(text("UPDATE site_edit_setting SET old_by = :u, old_version = :v"),
               {"u": staff, "v": site_edit.OLD_VERSION})
    db.commit()
    assert allowed() == (True, True, True)


@pytest.mark.parametrize("by_client", [True, False])
def test_closed_login_takes_back_the_post_edit_permission(pair, db, by_client):
    """Снимаем то, что разрешил клиент, разрешения ведущего сотрудника остаются. Новый вход снятое не возвращает."""
    olga, _ = pair
    site = db.scalar(select(Site).where(Site.client_id == olga.cid))
    cid, sid, who = olga.cid, site.id, person(db).id
    giver = who if by_client else uid(db, "olga")
    db.add_all([SiteEditSetting(site_id=sid, client_id=cid, enabled=True, changed_at=now(), changed_by=giver,
                                old_version=site_edit.OLD_VERSION, old_by=giver, old_at=now()),
                PageEditSetting(site_id=sid, client_id=cid, enabled=True, changed_at=now(), changed_by=giver,
                                version=page_edit.PERMISSION_VERSION, merge_version=page_merge.PERMISSION_VERSION,
                                merge_at=now(), merge_by=giver)])
    db.commit()
    for step in (lambda: olga.delete(path(cid, who), headers=H), lambda: give(olga, cid)):
        assert step().status_code in (200, 201)
        db.expire_all()
        assert {site_edit.enabled(db, sid), site_edit.old_allowed(db, sid), page_edit.staff_allowed(db, sid),
                page_merge.enabled(db, sid)} == {not by_client}


@pytest.mark.parametrize("by_client", [True, False])
def test_closed_login_drops_the_edits_that_waited_for_consent(pair, db, by_client):
    """Разрешение клиента снято, и предложенные правки больше не ждут. При разрешении сотрудника они остаются."""
    olga, _ = pair
    site = db.scalar(select(Site).where(Site.client_id == olga.cid))
    ids, who = dict(site_id=site.id, client_id=olga.cid), person(db).id
    giver, later = who if by_client else uid(db, "olga"), now() + timedelta(days=1)
    make_published(db, db.get(Client, olga.cid), "Кухни", now())
    text_of = dict(post_id=1, post_url="https://client.example/1", field="title", before_value="а", after_value="б",
                   before_modified="x", before_sha="0" * 64, expires_at=later)
    page = dict(url="https://client.example/a", slug="a", repo="shop/site", path="a.md", blob="0" * 40, title="А",
                info={}, preview_sha="0" * 64, expires_at=later)
    db.add_all([SiteEditSetting(**ids, enabled=True, changed_at=now(), changed_by=giver),
                PageEditSetting(**ids, enabled=False, changed_at=now(), changed_by=giver, merge_by=giver,
                                merge_at=now(), merge_version=page_merge.PERMISSION_VERSION),
                SiteEdit(**ids, **text_of, publication_id=db.scalar(select(Publication.id))),
                PageMergeItem(**ids, **page)])
    db.commit()
    assert olga.delete(path(olga.cid, who), headers=H).status_code == 200
    db.expire_all()
    left = "rejected" if by_client else "proposed"
    assert [db.scalar(select(m.status)) for m in (SiteEdit, PageMergeItem)] == [left, left]


def test_closed_login_ends_every_permission_for_good(pair, db):
    """Вошел снова: прежние разрешения сами не возвращаются, клиент дает их заново."""
    olga, _ = pair
    site = db.scalar(select(Site).where(Site.client_id == olga.cid))
    client_id, sid, who = olga.cid, site.id, person(db).id
    db.add_all([PageEditSetting(site_id=sid, client_id=client_id, enabled=False, changed_at=now(), changed_by=who,
                                merge_version=page_merge.PERMISSION_VERSION, merge_at=now(), merge_by=who),
                SiteEditSetting(site_id=sid, client_id=client_id, enabled=True, changed_by=who, changed_at=now(),
                                old_version=site_edit.OLD_VERSION, old_by=who, old_at=now())])
    db.commit()

    def on():
        db.expire_all()
        return page_merge.enabled(db, sid), site_edit.old_allowed(db, sid), site_edit.enabled(db, sid)

    assert on() == (True, True, True)
    assert olga.delete(path(client_id, who), headers=H).status_code == 200
    assert give(olga, client_id).json()["status"] == "joined"
    assert on() == (False, False, False)


@pytest.mark.parametrize("url,service,body", [
    (SWITCHES[0], site_edit, {"confirm": True}), (SWITCHES[1], site_edit, {"version": site_edit.OLD_VERSION}),
    (SWITCHES[2], page_edit, {"version": page_edit.PERMISSION_VERSION}),
    (SWITCHES[3], page_merge, {"version": page_merge.PERMISSION_VERSION})])
def test_permission_given_while_the_login_is_being_closed(pair, db, monkeypatch, url, service, body):
    """Клиент нажал «Разрешить», а вход закрыли, пока запрос ждал замка: разрешения от него не остается."""
    olga, shop = pair
    site = db.scalar(select(Site).where(Site.client_id == olga.cid))
    client_id, who = olga.cid, person(db).id
    site.engine = "wordpress"
    db.commit()
    monkeypatch.setattr(site_edit, "_access_row", lambda *_: object())
    lock, closed = service._lock, []

    def late(*args):
        if not closed:  # отметка раньше запроса: закрытие входа берет тот же замок
            closed.append(0)
            closed[0] = olga.delete(path(client_id, who), headers=H).status_code
        return lock(*args)

    monkeypatch.setattr(service, "_lock", late)
    place = {"site": "https://client.example"} if service is site_edit else {
        "repo": "shop/site", "site_url": "https://client.example"}
    r = shop.put(url, json={"enabled": True, **body, **place}, headers=H)
    assert closed == [200] and (r.status_code, r.json()["error"]) == (403, "owner_only")


# ---- закрыть вход -----------------------------------------------------------------------------------------------

def test_closed_login_returns_decisions_to_staff(pair, box, db):  # noqa: F811
    olga, shop = pair
    who = person(db).id
    assert olga.delete(path(olga.cid, uid(db, "olga")), headers=H).status_code == 404  # ведущего так не убрать
    assert olga.delete(path(olga.cid, uuid.uuid4()), headers=H).status_code == 404
    r = olga.delete(path(olga.cid, who), headers=H)
    assert (r.status_code, r.json()) == (200, {"status": "none", "can_invite": True, "signup_closed": False})
    assert shop.get("/api/me").status_code == 403 and olga.get("/api/me").json()["decides"] is True
    assert person(db) is not None and seats(db) == set()
    assert olga.delete(path(olga.cid, who), headers=H).status_code == 404
    db.execute(text("DELETE FROM email_challenge"))  # пауза между кодами
    db.commit()
    _, r = email_login(box, MAIL)  # погашенное приглашение вход не возвращает
    assert r.status_code == 200 and seats(db) == set()
    assert give(olga, olga.cid).json()["status"] == "joined"  # вернуть можно одним действием


def test_disabled_account_does_not_hold_decisions(pair, db):
    olga, _ = pair
    db.execute(text("UPDATE app_user SET disabled_at = now() WHERE email = :e"), {"e": MAIL})
    db.commit()
    assert olga.get("/api/me").json()["decides"] is True
    assert card(olga, olga.cid)["disabled"] is True
    assert not client_seat.may_consent(db, olga.cid, person(db).id)


def test_disabled_account_suspends_the_post_edit_permission(pair, db):
    olga, _ = pair
    site = db.scalar(select(Site).where(Site.client_id == olga.cid))
    db.add(SiteEditSetting(site_id=site.id, client_id=olga.cid, enabled=True, changed_at=now(),
                           changed_by=person(db).id))
    db.commit()
    for moment, works in (("now()", False), ("NULL", True)):
        db.execute(text(f"UPDATE app_user SET disabled_at = {moment} WHERE email = :e"), {"e": MAIL})
        db.commit()
        assert site_edit.enabled(db, site.id) is works


def test_person_invited_to_the_team_gets_no_client_seat(olga, listed, db):
    """Человека успели позвать и в администраторы: приглашение клиента места ему не дает."""
    grant_id = give(olga, olga.cid).json()["invite_id"]
    user = AppUser(email=MAIL, display_name="Анна", platform_role="client")
    db.add_all([user, AccessGrant(kind="admin_invite", identity=access.identity_lenient(MAIL), label=MAIL,
                                  expires_at=now() + timedelta(days=1))])
    db.commit()
    grant = db.get(AccessGrant, uuid.UUID(grant_id))
    client_seat.lock(db, olga.cid)
    assert client_seat.take(db, user, grant, created=False) is False
    db.rollback()
    db.execute(text("DELETE FROM access_grant WHERE kind = 'admin_invite'"))
    db.commit()
    client_seat.lock(db, olga.cid)
    assert client_seat.take(db, user, grant, created=False) is True


def test_handoff_keeps_the_client(pair, boss, hire, db):  # noqa: F811
    olga, shop = pair
    project(db, uid(db, "olga"), url="https://own.example", name="Свой")
    anna = hire("4005", "anna")
    r = boss.post(f"/api/admin/clients/{olga.cid}/handoff", headers=H, json={
        "expected_url": "https://client.example", "from_user_id": str(uid(db, "olga")),
        "to_user_id": str(uid(db, "anna"))})
    assert r.status_code == 200, r.text
    assert shop.get("/api/me").json()["decides"] is True
    me = anna.get("/api/me", headers={"X-Echo-Project": str(olga.cid)}).json()
    assert (me["membership_role"], me["decides"]) == ("owner", False)


def test_ordinary_cabinet_owner_decides(boss, box, db):  # noqa: F811
    """Клиент со своим кабинетом: ничего не изменилось, места в нем не занять."""
    assert invite(boss).status_code == 201
    shop, _ = email_login(box, MAIL)
    me = shop.get("/api/me").json()
    assert (me["membership_role"], me["decides"]) == ("owner", True)
    assert box.sent[0][1] == "Приглашение в Echo AI"
    db.execute(text("UPDATE client SET name = 'Новое имя' WHERE id = :c"), {"c": me["client"]["id"]})
    db.commit()
    [item] = boss.get(URL).json()["items"]
    assert (item["client_id"], item["client_name"]) == (me["client"]["id"], "Новое имя")
    assert card(boss, me["client"]["id"]) == {"status": "own"}
    assert client_seat.joined(db, uuid.UUID(me["client"]["id"])) is None


def test_member_of_a_clients_own_cabinet_only_reads(boss, box, db):  # noqa: F811
    assert invite(boss).status_code == 201
    shop, _ = email_login(box, MAIL)
    cid = uuid.UUID(shop.get("/api/me").json()["client"]["id"])
    guest = AppUser(email="guest@mail.ru", email_verified_at=now(), display_name="Гость")
    db.add(guest)
    db.flush()
    db.add(Membership(user_id=guest.id, client_id=cid, role="member"))
    db.commit()
    assert client_seat.joined(db, cid) is None and shop.get("/api/me").json()["decides"] is True
    assert not client_seat.decides(db, guest, "member", cid) and not client_seat.may_consent(db, cid, guest.id)
    reader, _ = email_login(box, "guest@mail.ru")
    r = reader.put(SWITCHES[0], json={"enabled": False}, headers=H)
    assert (r.status_code, r.json()["error"]) == (403, "owner_only")


def test_client_chooses_letters_for_himself_only(pair, db, monkeypatch):
    """Вопрос о письмах видит и клиент, чей сайт ведет сотрудник: выбор его, у сотрудника своя отметка."""
    monkeypatch.setenv("ECHO_REPORT_MAIL", "on")
    olga, shop = pair
    url = "/api/notify/mail"
    before = shop.get(url)
    assert before.status_code == 200 and (before.json()["address"], before.json()["asked"]) == (MAIL, False)
    r = shop.put(url, json={"on": True, "reports_on": True}, headers=H)
    assert r.status_code == 200 and (r.json()["on"], r.json()["reports_on"]) == (True, True)
    assert olga.get(url).json()["asked"] is False
    assert shop.get("/api/notify/telegram").status_code == 403  # чатами управляет сотрудник
    db.expire_all()
    [row] = db.scalars(select(AuditLog).where(AuditLog.action == "notify.mail")).all()
    assert row.actor_user_id == person(db).id
