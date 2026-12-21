"""Передача проекта сотруднику: меняется только владелец, личные доступы прежнего сотрудника не переходят."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from helpers import ORIGIN
from notify_support import make_user
from sqlalchemy import func, select
from test_admin_ai_keys import staff_user
from test_client_payments import boss, cid, petr, stale  # noqa: F401

from echo_api import access_invites, domain_moves, projects, support, team_project
from echo_api.models import (
    AppUser,
    AuditLog,
    Client,
    Connection,
    DeletionRequest,
    Membership,
    NotifyChat,
    NotifyLinkCode,
    NotifyMessage,
    PlatformAuditLog,
    PlatformSetting,
    Site,
    SupportSession,
    now,
)

H = {"Origin": ORIGIN}
URL = "https://client.example"


def path(client_id):
    return f"/api/admin/clients/{client_id}/handoff"


def uid(db, login):
    return db.scalar(select(AppUser.id).where(AppUser.yandex_login == login))


def project(db, owner_id, url=URL, name="Клиент"):
    client = Client(name=name, slug="c-" + uuid4().hex[:8])
    db.add(client)
    db.flush()
    db.add(Site(client_id=client.id, url=url, metrika_counter_id=345))
    db.add(Membership(client_id=client.id, user_id=owner_id, role="owner"))
    db.commit()
    return client.id


@pytest.fixture
def world(boss, gw, db):  # noqa: F811
    """boss суперадмин, olga ведет клиента и свой проект, anna получает."""
    olga, anna = staff_user(gw, db), staff_user(gw, db, "4005", "anna")
    target = project(db, uid(db, "olga"))
    db.add(Connection(client_id=target, provider="yandex", provider_uid="1", status="active",
                      created_by=uid(db, "olga"), delegated_domain="client.example", access_token_enc=b"token"))
    db.commit()
    return {"olga": olga, "anna": anna, "client": target}


def give(admin, db, client_id, to="anna", **over):
    body = {"expected_url": URL, "from_user_id": str(uid(db, "olga")), "to_user_id": str(uid(db, to)), **over}
    db.rollback()  # не держим снимок теста, пока работает запрос
    return admin.post(path(client_id), json=body, headers=H)


def owners(db, client_id):
    db.expire_all()
    return list(db.scalars(select(AppUser.yandex_login).join(Membership, Membership.user_id == AppUser.id)
                           .where(Membership.client_id == client_id, Membership.role == "owner")))


def refused(admin, db, client_id, code, status=409, **over):
    """Отказ называет причину и ничего не меняет, даже ссылку для клиента."""
    before = (owners(db, client_id), access_invites.statuses(db, client_id))
    r = give(admin, db, client_id, **over)
    assert (r.status_code, r.json()) == (status, {"error": code})
    assert (owners(db, client_id), access_invites.statuses(db, client_id)) == before
    assert not db.scalar(select(PlatformAuditLog.id).where(PlatformAuditLog.action == "project.handoff"))


def visible(who):
    return {p["id"] for p in who.get("/api/me").json()["projects"]}


def test_only_the_owner_changes(boss, db, world):  # noqa: F811
    client = world["client"]
    olga, other = uid(db, "olga"), project(db, uid(db, "olga"), "https://other.example")
    access_invites.issue(db, client, "client.example", olga)
    db.commit()
    assert str(client) in visible(world["olga"])
    assert str(client) not in visible(world["anna"])
    offer = boss.get(path(client))
    assert offer.headers["cache-control"] == "no-store"
    offer = offer.json()
    assert offer["reason"] is None and offer["owner"]["login"] == "olga"
    assert {"id": str(uid(db, "anna")), "name": "Петр", "login": "anna", "problem": None} in offer["staff"]
    assert str(olga) not in [u["id"] for u in offer["staff"]]

    r = give(boss, db, client)
    assert r.status_code == 200, r.text
    assert owners(db, client) == ["anna"]
    assert owners(db, other) == ["olga"]
    assert str(client) in visible(world["anna"])
    assert str(client) not in visible(world["olga"])
    header = {projects.HEADER: str(client)}
    assert world["olga"].get("/api/me", headers=header).status_code == 404
    assert world["anna"].get("/api/me", headers=header).json()["client"]["id"] == str(client)
    site = db.scalar(select(Site).where(Site.client_id == client))
    conn = db.scalar(select(Connection).where(Connection.client_id == client))
    assert (site.url, site.metrika_counter_id) == (URL, 345)
    assert (conn.status, conn.access_token_enc, conn.delegated_domain) == ("active", b"token", "client.example")
    assert not access_invites.statuses(db, client)["active"]
    for log in (PlatformAuditLog, AuditLog):
        event = db.scalar(select(log).where(log.action == "project.handoff"))
        assert event.object_id == str(client)
        assert event.detail == {"from_user_id": str(olga), "to_user_id": str(uid(db, "anna")), "chats_unlinked": 0}
    # повтор того же запроса ничего не возвращает прежнему сотруднику
    assert give(boss, db, client).json() == {"error": "owner_changed"}
    assert owners(db, client) == ["anna"]


def test_only_super_admin_with_fresh_login(boss, db, world, petr):  # noqa: F811
    client = world["client"]
    for who in (world["olga"], world["anna"]):
        assert who.get(path(client)).json() == {"error": "super_admin_only"}
        assert give(who, db, client).json() == {"error": "super_admin_only"}
    assert petr.get(path(client)).json() == {"error": "admin_only"}
    stale(db)
    assert boss.get(path(client)).status_code == 200
    refused(boss, db, client, "reauth_required", 403)


def test_personal_connection_does_not_move(boss, db, world):  # noqa: F811
    """Токен из входа самого сотрудника открывал бы новому человеку все сайты его аккаунта."""
    client = world["client"]
    db.add(Connection(client_id=client, provider="google", provider_uid="2", status="needs_action",
                      created_by=uid(db, "olga")))
    db.commit()
    offer = boss.get(path(client)).json()
    assert (offer["reason"], offer["personal"]) == ("personal_connection", ["google"])
    refused(boss, db, client, "personal_connection")
    conn = db.scalar(select(Connection).where(Connection.client_id == client, Connection.provider == "google"))
    conn.status = "revoked"
    db.commit()
    assert boss.get(path(client)).json()["reason"] is None
    assert give(boss, db, client).status_code == 200


def test_client_cabinet_is_never_given_away(boss, db, petr):  # noqa: F811
    client = UUID(cid(petr))
    db.add(Site(client_id=client, url=URL))
    db.commit()
    offer = boss.get(path(client)).json()
    assert (offer["reason"], offer["owner"], offer["staff"]) == ("owner_unavailable", None, [])
    r = boss.post(path(client), headers=H, json={"expected_url": URL, "from_user_id": str(uid(db, "petr")),
                                                 "to_user_id": str(uid(db, "ivan"))})
    assert r.json() == {"error": "owner_unavailable"}
    assert owners(db, client) == ["petr"]


@pytest.mark.parametrize("case,code", [
    ("internal", "project_unavailable"), ("deleted", "project_unavailable"), ("deletion", "project_unavailable"),
    ("move", "domain_move_pending"), ("two_owners", "owner_changed"), ("url", "site_changed"),
    ("no_site", "site_changed"), ("disabled", "staff_unavailable"), ("client", "staff_unavailable"),
    ("same_site", "project_exists"), ("limit", "project_limit"), ("team", "team_project"),
    ("team_site", "project_exists"), ("reserved", "project_exists"),
])
def test_refusals_change_nothing(boss, db, world, monkeypatch, case, code):  # noqa: F811
    client, anna, over = world["client"], uid(db, "anna"), {}
    row = db.get(Client, client)
    if case == "internal":
        row.internal = True
    elif case == "deleted":
        row.status = "deleted"
    elif case == "deletion":
        db.add(DeletionRequest(client_id=client, client_ref=str(client), requested_by=uid(db, "olga"), status="new"))
    elif case == "move":
        db.add(PlatformAuditLog(action="domain_move.prepare", object_id=str(uuid4()), actor_role="super_admin",
                                detail={"client_id": str(client), "owner_id": str(uid(db, "olga"))}))
    elif case == "two_owners":
        db.add(Membership(client_id=client, user_id=anna, role="owner"))
    elif case == "url":
        over["expected_url"] = "https://changed.example"
    elif case == "no_site":
        db.delete(db.scalar(select(Site).where(Site.client_id == client)))
    elif case == "disabled":
        db.get(AppUser, anna).disabled_at = now()
    elif case == "client":
        db.get(AppUser, anna).platform_role = "client"
    elif case == "same_site":
        project(db, anna, "https://www.client.example")
    elif case in ("team", "team_site"):  # общий сайт команды: сам проект или такой же адрес у другого владельца
        shared = client if case == "team" else project(db, uid(db, "ivan"), "https://www.client.example")
        db.add(PlatformSetting(key=team_project.SETTING, value=str(shared), updated_by=uid(db, "ivan")))
    elif case == "reserved":  # сотруднику уже готовят переход другого проекта на этот домен
        db.add(PlatformAuditLog(action="domain_move.prepare", object_id=str(uuid4()), actor_role="super_admin", detail={
            "client_id": str(uuid4()), "owner_id": str(anna), "host_stamp": domain_moves.digest("client.example")}))
    elif case == "limit":
        monkeypatch.setattr(projects, "MAX_OWNED", 1)
    access_invites.issue(db, client, "client.example", uid(db, "olga")) if case != "no_site" else None
    db.commit()
    refused(boss, db, client, code, **over)
    problems = {u["login"]: u["problem"] for u in boss.get(path(client)).json()["staff"]}
    if case in ("same_site", "limit", "team_site", "reserved"):
        assert problems["anna"] == code
    if case in ("disabled", "client"):
        assert "anna" not in problems


def test_unknown_people_and_client(boss, db, world):  # noqa: F811
    client = world["client"]
    refused(boss, db, client, "staff_unavailable", to_user_id=str(uuid4()))
    refused(boss, db, client, "owner_changed", from_user_id=str(uuid4()))
    refused(boss, db, client, "owner_changed", to="olga")
    assert boss.get(path(uuid4())).status_code == 404
    assert give(boss, db, uuid4()).status_code == 404


def test_last_project_stays_unless_the_person_left(boss, db, world):  # noqa: F811
    client, olga = world["client"], uid(db, "olga")
    for other in db.scalars(select(Membership).where(Membership.user_id == olga, Membership.client_id != client)):
        db.delete(other)
    db.commit()
    refused(boss, db, client, "last_project")
    # отключенный сотрудник: проекты забирают и последний
    db.get(AppUser, olga).disabled_at = now()
    db.commit()
    assert give(boss, db, client).status_code == 200
    assert owners(db, client) == ["anna"]


def test_projects_of_a_removed_admin_can_be_taken(boss, db, world):  # noqa: F811
    client, olga = world["client"], uid(db, "olga")
    db.rollback()
    assert boss.delete(f"/api/admin/admins/{olga}", headers=H).status_code == 204
    assert boss.get(path(client)).json()["owner"]["login"] == "olga"
    assert give(boss, db, client).status_code == 200
    assert owners(db, client) == ["anna"]


def test_existing_member_becomes_owner_and_others_stay(boss, db, world):  # noqa: F811
    client = world["client"]
    guest = make_user(db, "guest")
    db.add_all([Membership(client_id=client, user_id=uid(db, "anna"), role="member"),
                Membership(client_id=client, user_id=guest.id, role="member")])
    db.commit()
    assert give(boss, db, client).status_code == 200
    assert owners(db, client) == ["anna"]
    assert set(db.scalars(select(Membership.user_id).where(Membership.client_id == client))) == {
        uid(db, "anna"), guest.id}


def test_personal_chat_code_and_support_of_previous_person_stop(boss, db, world):  # noqa: F811
    client, olga = world["client"], uid(db, "olga")
    other = project(db, olga, "https://other.example")

    def chat(client_id, kind, tg, by):
        row = NotifyChat(client_id=client_id, tg_chat_id=tg, chat_type=kind, linked_by=by)
        db.add(row)
        db.flush()
        return row

    personal, group = chat(client, "private", 1, olga), chat(client, "group", -2, olga)
    foreign, elsewhere = chat(client, "private", 3, uid(db, "anna")), chat(other, "private", 1, olga)
    db.add(NotifyMessage(chat_id=personal.id, client_id=client, slot_at=now(), window_from=now(), window_to=now(),
                         text="Сводка", text_sha256="0" * 64, status="pending"))
    db.add(NotifyLinkCode(client_id=client, created_by=olga, purpose="private", code_sha256=b"x" * 32,
                          expires_at=now()))
    ids = [c.id for c in (personal, group, foreign, elsewhere)]
    support.start_session(db, db.get(AppUser, olga), db.get(Client, client), "Проверка")
    db.commit()
    assert give(boss, db, client).status_code == 200
    db.expire_all()
    assert [db.get(NotifyChat, i).status for i in ids] == ["unlinked", "active", "active", "active"]
    assert db.scalar(select(NotifyMessage.status)) == "cancelled"
    assert not db.scalar(select(func.count()).select_from(NotifyLinkCode))
    assert db.scalar(select(SupportSession.ended_at)) is not None
    end = db.scalar(select(PlatformAuditLog).where(PlatformAuditLog.action == "support.end"))
    assert end.detail["reason"] == "project_handoff"


def test_support_of_another_client_continues(boss, db, world):  # noqa: F811
    olga = uid(db, "olga")
    other = project(db, uid(db, "anna"), "https://other.example")
    support.start_session(db, db.get(AppUser, olga), db.get(Client, other), "Проверка")
    db.commit()
    assert give(boss, db, world["client"]).status_code == 200
    assert db.scalar(select(SupportSession.ended_at)) is None


def test_parallel_requests_leave_one_owner(boss, db, world):  # noqa: F811
    client = world["client"]
    bodies = [{"expected_url": URL, "from_user_id": str(uid(db, "olga")), "to_user_id": str(uid(db, to))}
              for to in ("anna", "ivan")]
    db.rollback()
    gate = Barrier(2)

    def send(body):
        gate.wait()
        return boss.post(path(client), json=body, headers=H).status_code

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(send, bodies)) == [200, 409]
    assert len(owners(db, client)) == 1
