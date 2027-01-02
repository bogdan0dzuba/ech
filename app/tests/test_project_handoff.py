"""Передача проекта сотруднику: меняется только владелец, личные доступы прежнего сотрудника не переходят."""
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Barrier
from time import sleep
from uuid import UUID, uuid4

import pytest
from helpers import ORIGIN, state_of
from notify_support import configure_bot, make_chat, make_user
from sqlalchemy import select, text, update
from sqlalchemy.orm import Session
from test_admin_ai_keys import staff_user
from test_client_payments import boss, cid, petr, stale  # noqa: F401
from test_google import genv, ggw  # noqa: F401
from test_notify_report import tgw  # noqa: F401
from test_person_locks import act, meet, paused_at, until_waits
from test_report_topic import GROUP, forum

from echo_api import (
    access_invites,
    api_routes,
    connections,
    domain_moves,
    github_app,
    projects,
    repo_access,
    report_topic,
    site_report,
    site_setup,
    support,
    team_project,
    tg_channel,
    wp_credentials,
)
from echo_api import auth_service as svc
from echo_api.database import session_factory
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
    RepoAccess,
    Site,
    SiteSetup,
    SupportSession,
    WpCredential,
    now,
)
from echo_api.notify import link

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
    """Свои проекты: сайт коллеги открыт только на просмотр и сюда не входит (решение 1442)."""
    return {p["id"] for p in who.get("/api/me").json()["projects"] if p["role"] != "team_viewer"}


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
    assert world["olga"].get("/api/me", headers=header).json()["view_only"] is True  # остался только просмотр
    assert world["anna"].get("/api/me", headers=header).json()["client"]["id"] == str(client)
    site = db.scalar(select(Site).where(Site.client_id == client))
    conn = db.scalar(select(Connection).where(Connection.client_id == client))
    assert (site.url, site.metrika_counter_id) == (URL, 345)
    assert (conn.status, conn.access_token_enc, conn.delegated_domain) == ("active", b"token", "client.example")
    assert not access_invites.statuses(db, client)["active"]
    for log in (PlatformAuditLog, AuditLog):
        event = db.scalar(select(log).where(log.action == "project.handoff"))
        assert event.object_id == str(client)
        assert event.detail == {"from_user_id": str(olga), "to_user_id": str(uid(db, "anna")), "chats_unlinked": 0,
                                "disconnected": [], "site_setup_stopped": False}
    # повтор того же запроса ничего не возвращает прежнему сотруднику
    assert give(boss, db, client).json() == {"error": "owner_changed"}
    assert owners(db, client) == ["anna"]


def test_only_super_admin(boss, db, world, petr):  # noqa: F811
    client = world["client"]
    for who in (world["olga"], world["anna"]):
        assert who.get(path(client)).json() == {"error": "super_admin_only"}
        assert give(who, db, client).json() == {"error": "super_admin_only"}
    assert petr.get(path(client)).json() == {"error": "admin_only"}
    assert boss.get(path(client)).status_code == 200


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
    # роль сняли у другого человека: кабинет клиента от этого не становится проектом сотрудника
    db.add(PlatformAuditLog(action="admin.revoke", object_id=str(uuid4()), actor_role="super_admin", detail={}))
    db.commit()
    r = boss.post(path(client), headers=H, json={"expected_url": URL, "from_user_id": str(uid(db, "petr")),
                                                 "to_user_id": str(uid(db, "ivan"))})
    assert r.json() == {"error": "owner_unavailable"}
    assert owners(db, client) == ["petr"]


@pytest.mark.parametrize("case,code", [
    ("internal", "project_unavailable"), ("deleted", "project_unavailable"), ("deletion", "project_unavailable"),
    ("move", "domain_move_pending"), ("two_owners", "owner_changed"), ("url", "site_changed"),
    ("no_site", "site_changed"), ("disabled", "staff_unavailable"), ("client", "staff_unavailable"),
    ("same_site", "project_exists"), ("limit", "project_limit"), ("team", "team_project"),
    ("team_site", "project_exists"), ("reserved", "project_exists"), ("approved", "project_unavailable"),
    ("reserved_place", "project_limit"),
])
def test_refusals_change_nothing(boss, db, world, monkeypatch, case, code):  # noqa: F811
    client, anna, over = world["client"], uid(db, "anna"), {}
    row = db.get(Client, client)
    if case == "internal":
        row.internal = True
    elif case == "deleted":
        row.status = "deleted"
    elif case in ("deletion", "approved"):
        db.add(DeletionRequest(client_id=client, client_ref=str(client), requested_by=uid(db, "olga"),
                               status="new" if case == "deletion" else case))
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
    elif case == "reserved_place":  # подготовленный переход занимает место, хотя проекта еще нет
        db.add(PlatformAuditLog(action="domain_move.prepare", object_id=str(uuid4()), actor_role="super_admin", detail={
            "client_id": str(uuid4()), "owner_id": str(anna), "host_stamp": domain_moves.digest("new.example")}))
        monkeypatch.setattr(projects, "MAX_OWNED", 2)
    elif case == "limit":
        monkeypatch.setattr(projects, "MAX_OWNED", 1)
    access_invites.issue(db, client, "client.example", uid(db, "olga")) if case != "no_site" else None
    db.commit()
    refused(boss, db, client, code, **over)
    problems = {u["login"]: u["problem"] for u in boss.get(path(client)).json()["staff"]}
    if case in ("same_site", "limit", "team_site", "reserved", "reserved_place"):
        assert problems["anna"] == code
    if case in ("disabled", "client"):
        assert "anna" not in problems


def test_finished_request_and_guest_places_do_not_stop(boss, db, world, monkeypatch):  # noqa: F811
    """Отклоненная заявка на удаление не держит проект, участие в чужом проекте места у получателя не занимает."""
    client, anna = world["client"], uid(db, "anna")
    db.add(DeletionRequest(client_id=client, client_ref=str(client), requested_by=uid(db, "olga"), status="declined"))
    other = project(db, uid(db, "ivan"), "https://other.example")
    db.add(Membership(client_id=other, user_id=anna, role="member"))
    db.commit()
    monkeypatch.setattr(projects, "MAX_OWNED", 2)
    assert give(boss, db, client).status_code == 200


def test_request_about_another_client_does_not_stop(boss, db, world):  # noqa: F811
    other = project(db, uid(db, "ivan"), "https://other.example")
    db.add(DeletionRequest(client_id=other, client_ref=str(other), requested_by=uid(db, "ivan"), status="new"))
    db.commit()
    assert give(boss, db, world["client"]).status_code == 200


def test_failure_in_the_middle_leaves_everything(boss, db, world, monkeypatch):  # noqa: F811
    """Отключение сервиса и смена владельца в одной транзакции: сбой после отключения ничего не меняет."""
    client, olga = world["client"], uid(db, "olga")
    db.add(Connection(client_id=client, provider="google", provider_uid="", status="active", created_by=olga,
                      access_token_enc=b"personal"))
    db.get(AppUser, olga).disabled_at = now()
    db.commit()
    monkeypatch.setattr(support, "end_open", lambda *a, **k: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        give(boss, db, client, disconnect=["google"])
    assert owners(db, client) == ["olga"]
    conn = db.scalar(select(Connection).where(Connection.client_id == client, Connection.provider == "google"))
    assert (conn.status, conn.access_token_enc) == ("active", b"personal")


def test_extra_field_is_refused(boss, db, world):  # noqa: F811
    assert give(boss, db, world["client"], force=True).status_code == 422
    assert give(boss, db, world["client"], disconnect=["github"]).status_code == 422
    assert owners(db, world["client"]) == ["olga"]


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


def take_role(web, person):
    """Снять права, хотя за человеком остались сайты: суперадмин подтвердил весь их список."""
    kept = [p["id"] for x in web.get("/api/admin/admins").json()["items"] if x["id"] == str(person)
            for p in x["projects"]]
    assert web.delete(f"/api/admin/admins/{person}", params={"keep": kept}, headers=H).status_code == 204


@pytest.mark.parametrize("left", ["disabled", "revoked"])
def test_services_of_a_person_who_left_are_disconnected(boss, db, world, left):  # noqa: F811
    """Отключенный сам свой Google уже не отключит. Передача стирает его токен, но только с ведома передающего."""
    client, olga = world["client"], uid(db, "olga")
    db.add(Connection(client_id=client, provider="google", provider_uid="", status="active", created_by=olga,
                      access_token_enc=b"personal", refresh_token_enc=b"personal"))
    db.commit()
    refused(boss, db, client, "personal_connection", disconnect=["google"])  # действующий отключает сам
    if left == "disabled":
        db.get(AppUser, olga).disabled_at = now()
        db.commit()
    else:
        db.rollback()
        take_role(boss, olga)
    offer = boss.get(path(client)).json()
    assert (offer["reason"], offer["personal"]) == (None, ["google"])
    for seen in ([], ["yandex"], ["google", "yandex"]):
        refused(boss, db, client, "personal_connection", disconnect=seen)
    assert give(boss, db, client, disconnect=["google"]).status_code == 200
    db.expire_all()
    google, yandex = (db.scalar(select(Connection).where(Connection.client_id == client, Connection.provider == p))
                      for p in ("google", "yandex"))
    assert (google.status, google.access_token_enc, google.refresh_token_enc) == ("revoked", None, None)
    assert (yandex.status, yandex.access_token_enc) == ("active", b"token")
    event = db.scalar(select(AuditLog).where(AuditLog.action == "project.handoff"))
    assert event.detail["disconnected"] == ["google"]


def test_projects_of_a_removed_admin_can_be_taken(boss, db, world):  # noqa: F811
    client, olga = world["client"], uid(db, "olga")
    for own in db.scalars(select(Membership).where(Membership.user_id == olga, Membership.client_id != client)):
        db.delete(own)
    db.commit()
    take_role(boss, olga)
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
    stopped = chat(client, "private", 4, olga)
    stopped.status = "stopped"
    for n, (owner_client, used) in enumerate([(client, None), (client, now()), (other, None)]):
        db.add(NotifyLinkCode(client_id=owner_client, created_by=olga, purpose="private", code_sha256=bytes([n]) * 32,
                              expires_at=now(), used_at=used))
    ids = [c.id for c in (personal, group, foreign, elsewhere, stopped)]
    support.start_session(db, db.get(AppUser, olga), db.get(Client, client), "Проверка")
    db.commit()
    assert give(boss, db, client).status_code == 200
    db.expire_all()
    assert [db.get(NotifyChat, i).status for i in ids] == ["unlinked", "active", "active", "active",
                                                            "unlinked"]
    assert db.scalar(select(NotifyMessage.status)) == "cancelled"
    assert {(c.client_id, c.used_at is None) for c in db.scalars(select(NotifyLinkCode))} == {
        (client, False), (other, True)}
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


def waiting(db):
    db.rollback()
    return db.scalar(text("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                          "AND wait_event_type = 'Lock'"))


@pytest.mark.parametrize("case,code", [("person", "project_limit"), ("client", "project_unavailable"),
                                       ("connection", "personal_connection"), ("site", "site_changed"),
                                       ("member", "owner_changed")])
def test_change_in_progress_is_waited_for_and_seen(boss, db, world, monkeypatch, case, code):  # noqa: F811
    """Чужая транзакция уже меняет строку. Передача ждет ее и решает по новому состоянию."""
    client, anna = world["client"], uid(db, "anna")
    monkeypatch.setattr(projects, "MAX_OWNED", 2)
    with session_factory()() as other, ThreadPoolExecutor(1) as pool:
        if case == "person":  # projects.create: строка человека, потом проект
            other.scalar(select(AppUser.id).where(AppUser.id == anna).with_for_update())
            row = Client(name="Новый", slug="c-" + uuid4().hex[:8])
            other.add(row)
            other.flush()
            other.add(Membership(client_id=row.id, user_id=anna, role="owner"))
        elif case == "client":
            other.get(Client, client).status = "deleted"
        elif case == "connection":
            other.scalar(select(Connection).where(Connection.client_id == client)).delegated_domain = None
        elif case == "site":
            other.scalar(select(Site).where(Site.client_id == client)).url = "https://changed.example"
        elif case == "member":
            other.get(Membership, (uid(other, "olga"), client)).role = "member"
        other.flush()
        answer = pool.submit(give, boss, db, client)
        with session_factory()() as watch:
            for _ in range(100):
                if waiting(watch):
                    break
                sleep(0.05)
            else:
                other.rollback()
                pytest.fail("передача не ждет чужую транзакцию")
        other.commit()
        assert answer.result().json() == {"error": code}


@pytest.mark.parametrize("case", ["telegram", "collector", "journal"])
def test_neighbour_in_progress_does_not_deadlock(boss, db, world, case):  # noqa: F811
    """Сосед держит свою строку и потом вставляет запись со ссылкой на клиента и человека: ждет только передача."""
    client, olga = world["client"], uid(db, "olga")
    db.add(NotifyChat(client_id=client, tg_chat_id=1, chat_type="private", linked_by=olga))
    db.commit()
    held = {"telegram": select(NotifyChat).where(NotifyChat.client_id == client).with_for_update(),
            "collector": select(Connection).where(Connection.client_id == client).with_for_update(),
            "journal": select(Site).where(Site.client_id == client).with_for_update()}[case]
    with session_factory()() as other, ThreadPoolExecutor(1) as pool:
        other.scalar(held)
        answer = pool.submit(give, boss, db, client)
        with session_factory()() as watch:
            assert any(waiting(watch) or sleep(0.05) for _ in range(100))
        other.add(AuditLog(client_id=client, actor_user_id=olga, actor_role="client", action="notify.settings"))
        other.commit()
        assert answer.result().status_code == 200


def test_site_setup_of_the_previous_person_stops(boss, db, world):  # noqa: F811
    """Разрешение менять сайт и аккаунт давал прежний сотрудник: сервер больше ничего не ставит, новый нажмет сам."""
    client, olga = world["client"], uid(db, "olga")
    site = db.scalar(select(Site).where(Site.client_id == client))
    db.add(SiteSetup(site_id=site.id, client_id=client, host="client.example", status="active", consent_at=now(),
                     consent_by=olga, consent_version="1", consent_source="owner",
                     consent_actions=["install_wordpress"], next_at=now()))
    db.commit()
    assert give(boss, db, client).status_code == 200
    db.expire_all()
    setup = db.scalar(select(SiteSetup).where(SiteSetup.client_id == client))
    assert (setup.status, setup.consent_by, setup.consent_actions, setup.next_at) == ("off", None, [], None)
    event = db.scalar(select(AuditLog).where(AuditLog.action == "project.handoff"))
    assert event.detail["site_setup_stopped"] is True
    with pytest.raises(site_setup.Refused, match="owner_only"):  # нажатие прежнего сотрудника дождалось передачи
        site_setup.start(db, client, user_id=olga, actions=["install_wordpress"], version=site_setup.CONSENT_VERSION)
    assert site_setup.setup_of(db, client).status == "off"
    site_setup.start(db, client, user_id=uid(db, "anna"), actions=["install_wordpress"],
                     version=site_setup.CONSENT_VERSION)
    assert site_setup.setup_of(db, client).status == "active"


def test_waits_for_a_telegram_code_being_issued(boss, db, world):  # noqa: F811
    """Код, который как раз выдают прежнему владельцу, передача дожидается и гасит."""
    client = world["client"]
    with session_factory()() as other, ThreadPoolExecutor(1) as pool:
        link.lock_client(other, client)
        answer = pool.submit(give, boss, db, client)
        with session_factory()() as watch:
            waited = any(waiting(watch) or sleep(0.05) for _ in range(100))
        link.issue(other, client, other.get(AppUser, uid(other, "olga")), "private", "@bot")
        other.commit()
        assert waited and answer.result().status_code == 200
    db.expire_all()
    assert not db.scalar(select(NotifyLinkCode.id))


@pytest.mark.parametrize("provider", ["yandex", "google"])
def test_answer_that_came_after_the_handoff_is_not_saved(boss, db, world, gw, genv, ggw, monkeypatch,  # noqa: F811
                                                         provider):
    """Сотрудник нажал «Подключить», и пока сервис отвечал, проект передали: его личный токен новому не достается."""
    client, gate = world["client"], gw if provider == "yandex" else ggw
    gw.scope = "login:info metrika:read webmaster:hostinfo"
    r = world["olga"].post(f"/api/connections/{provider}/start", headers={**H, projects.HEADER: str(client)})
    assert r.status_code == 200, r.text
    real = gate.exchange_code

    def slow(*a, **k):
        assert give(boss, db, client).status_code == 200
        return real(*a, **k)
    monkeypatch.setattr(gate, "exchange_code", slow)
    back = world["olga"].get(f"/auth/{provider}/callback", params={"code": "c", "state": state_of(r.json()["url"])})
    assert "connect_error=oauth_failed" in back.headers["location"]
    db.expire_all()
    rows = list(db.scalars(select(Connection).where(Connection.client_id == client)))
    assert [(c.provider, c.access_token_enc, c.delegated_domain) for c in rows] == [
        ("yandex", b"token", "client.example")]


def test_login_does_not_save_tokens_into_a_given_project(boss, db, world, gw, monkeypatch):  # noqa: F811
    client, olga = world["client"], uid(db, "olga")
    for own in db.scalars(select(Membership).where(Membership.user_id == olga, Membership.client_id != client)):
        db.delete(own)
    db.scalar(select(Connection).where(Connection.client_id == client)).status = "needs_action"
    db.commit()
    row = db.get(Client, client)
    monkeypatch.setattr(svc, "client_for_user", lambda *a, **k: (row, "owner"))  # прочитано до передачи
    db.get(Membership, (olga, client)).user_id = uid(db, "anna")
    db.commit()
    gw.scope, gw.info = "login:info metrika:read webmaster:hostinfo", type(gw.info)("1", "olga", "Ольга")
    monkeypatch.setattr(connections, "save_tokens", lambda *a, **k: pytest.fail("токен сохранен"))
    from echo_api.auth_routes import _store_login_tokens
    assert _store_login_tokens(db, db.get(AppUser, olga), gw.info, gw.exchange_code("c")) is True


def test_owner_is_checked_again_after_the_service_answered(db, world):
    client, olga, anna = world["client"], uid(db, "olga"), uid(db, "anna")
    assert svc.lock_owner(db, olga, client)
    assert not svc.lock_owner(db, anna, client)
    db.add(Membership(client_id=client, user_id=anna, role="member"))
    db.get(AppUser, olga).disabled_at = now()
    db.commit()
    assert not svc.lock_owner(db, anna, client)
    assert not svc.lock_owner(db, olga, client)


def test_telegram_code_only_for_the_current_owner(boss, db, world):  # noqa: F811
    """Запрос кода прошел проверку роли и ждал передачу: код прежнему сотруднику не выдается."""
    client, olga = world["client"], db.get(AppUser, uid(db, "olga"))
    assert link.issue(db, client, olga, "private", "@bot")["code"]
    db.rollback()
    assert give(boss, db, client).status_code == 200
    with pytest.raises(link.LinkError, match="owner_only"):
        link.issue(db, client, db.get(AppUser, uid(db, "olga")), "private", "@bot")


def test_wordpress_and_github_finished_after_the_handoff_are_not_saved(boss, db, world, monkeypatch):  # noqa: F811
    """Сайт или GitHub отвечал, пока проект передавали: доступ, введенный прежним сотрудником, не сохраняется."""
    from echo_api import repo_access
    from echo_api import wp_credentials as wpc
    client, olga, dropped = world["client"], uid(db, "olga"), []

    class Slow:
        def check(self, *a):
            assert not dropped
            return wpc.CheckResult(None) if len(a) == 2 else repo_access.gh.AccessReport(None, base_branch="main")

        def discard(self, client_id, creds):
            dropped.append(creds.username)
    assert give(boss, db, client).status_code == 200
    with pytest.raises(wpc.ConnectError) as wp:
        wpc.connect(db, Slow(), client, olga, URL, "echo-ai", "abcd efgh ijkl mnop qrst uvwx", limit=False, issued=True)
    with pytest.raises(repo_access.ConnectError) as repo:
        monkeypatch.setattr(repo_access, "_directory", lambda *a: "")
        dropped.clear()
        repo_access.connect(db, Slow(), client, olga, "owner/site", "github_pat_" + "A1" * 20, consent=True,
                            limit=False)
    assert (wp.value.code, wp.value.status, repo.value.code, repo.value.status) == ("owner_only", 403) * 2
    # строки учета попыток пустые: доступа в них нет
    assert set(db.scalars(select(WpCredential.status))) | set(db.scalars(select(RepoAccess.status))) == {"revoked"}


def test_github_app_and_issued_password_after_the_handoff_are_not_saved(boss, db, world):  # noqa: F811
    """Приложение GitHub и пароль, который WordPress выдал нам сам: ответ пришел после передачи, пароль отзываем."""
    client, olga, dropped = world["client"], uid(db, "olga"), []
    assert give(boss, db, client).status_code == 200
    report = repo_access.gh.AccessReport(None, base_branch="main")

    class Apps:
        class app:
            installation_token = staticmethod(lambda *a, **k: "ghs_x")

        check = staticmethod(lambda *a, **k: report)

        def __getattr__(self, name):
            return lambda *a, **k: report

    class WordPress:
        check = staticmethod(lambda client_id, creds: wp_credentials.CheckResult(None))
        discard = staticmethod(lambda client_id, creds: dropped.append(creds.username))

        def __getattr__(self, name):
            return lambda *a, **k: None

    with pytest.raises(repo_access.ConnectError) as e:
        repo_access.connect_app(db, Apps(), client, olga, github_app.Candidate(1, 2, "owner/site", "owner"),
                                consent_version=repo_access.APP_CONSENT_VERSION)
    assert e.value.code == "owner_only" and db.scalar(select(RepoAccess.status)) == "revoked"
    with pytest.raises(wp_credentials.ConnectError):
        wp_credentials.connect(db, WordPress(), client, olga, URL, "echo-ai", "abcd efgh ijkl mnop qrst uvwx",
                               limit=False, issued=True)
    assert dropped == ["echo-ai"] and db.scalar(select(WpCredential.status)) == "revoked"


CHANNEL = -1001234567890


@pytest.fixture
def channel_bot(db):
    from notify_support import FakeTelegram, configure_bot
    configure_bot(db, FakeTelegram())


def found_channel(db, client, user):
    """Код выдан и опубликован в канале, владелец его еще не подтвердил. Возвращает метку найденного канала."""
    assert tg_channel.redeem(db, tg_channel.issue_code(db, client, user), CHANNEL, "Канал", None)
    db.commit()
    found_at = tg_channel.view(db, tg_channel.get(db, client))["pending"]["found_at"]
    db.rollback()
    return found_at


class Answers(tg_channel.Checker):
    """Telegram разрешает публиковать; before выполняется, пока он «отвечает»."""

    def __init__(self, before=lambda: None):
        super().__init__()
        self.before = before

    def check(self, token, chat_id):
        self.before()
        return tg_channel.Report(None, chat_id=chat_id, chat_title="Канал")


def confirm_channel(db, client, user, found_at, checker=None):
    return tg_channel.confirm(db, checker or Answers(), client, user, found_at, consent=True,
                              consent_version=tg_channel.CONSENT_VERSION)


def test_channel_confirmed_after_the_handoff_is_not_connected(boss, db, world, channel_bot):  # noqa: F811
    """Telegram отвечал, пока проект передавали: канал прежнего сотрудника новому владельцу не достается."""
    client, olga = world["client"], uid(db, "olga")
    found_at = found_channel(db, client, olga)

    def give_now():
        assert give(boss, db, client).status_code == 200

    with session_factory()() as other, pytest.raises(tg_channel.ConnectError) as refusal:
        confirm_channel(other, client, olga, found_at, Answers(give_now))
    assert (refusal.value.code, refusal.value.status) == ("owner_only", 403)
    db.expire_all()
    row = tg_channel.get(db, client)
    assert (row.status, row.chat_id, row.found_chat_id) == ("revoked", None, None)


def test_channel_code_of_the_previous_owner_stops(boss, db, world, channel_bot):  # noqa: F811
    client, olga, anna = world["client"], uid(db, "olga"), uid(db, "anna")
    other = project(db, olga, "https://other.example")
    code, kept = tg_channel.issue_code(db, client, olga), tg_channel.issue_code(db, other, olga)
    assert give(boss, db, client).status_code == 200
    assert tg_channel.redeem(db, kept, CHANNEL, "Канал", None)  # другой проект того же сотрудника передача не трогает
    db.rollback()
    assert not tg_channel.redeem(db, code, CHANNEL, "Канал", None)  # опубликован уже после передачи
    db.rollback()
    with pytest.raises(tg_channel.ConnectError) as refusal:  # запрос прошел проверку роли до передачи
        tg_channel.issue_code(db, client, olga)
    assert (refusal.value.code, refusal.value.status) == ("owner_only", 403)
    assert tg_channel.issue_code(db, client, anna)  # новому владельцу интервал прежнего кода не мешает


def test_found_channel_is_forgotten_and_connected_one_stays(boss, db, world, channel_bot):  # noqa: F811
    client, olga = world["client"], uid(db, "olga")
    confirm_channel(db, client, olga, found_channel(db, client, olga))
    db.execute(text("UPDATE tg_channel SET last_check_at = NULL"))
    db.commit()
    found_at = found_channel(db, client, olga)  # подключение другого канала начато, но не закончено
    assert give(boss, db, client).status_code == 200
    db.expire_all()
    row = tg_channel.get(db, client)
    assert (row.status, row.chat_id, row.found_chat_id, row.code_expires_at) == ("active", str(CHANNEL), None, None)
    db.rollback()
    with pytest.raises(tg_channel.ConnectError, match="code_expired"):
        confirm_channel(db, client, uid(db, "anna"), found_at)


def test_waiting_activity_mark_leaves_membership_free(world, db):
    """Issue #1750: соседний запрос уже записал отметку; дождавшийся UPDATE не меняет строку и не держит ее."""
    cid, olga, bind = world["client"], uid(db, "olga"), db.get_bind()
    db.rollback()
    with Session(bind=bind) as first, Session(bind=bind) as second, Session(bind=bind) as see, \
            ThreadPoolExecutor(1) as pool:
        first.execute(update(Membership).where(Membership.client_id == cid).values(last_active_at=now()))
        job = pool.submit(api_routes.mark_active, second, olga, cid)
        until_waits(db, job)
        first.commit()
        job.result(10)
        free = see.scalar(select(Membership.user_id).where(Membership.client_id == cid)
                          .with_for_update(skip_locked=True))
        assert free == olga, "строка членства осталась заблокированной"


def test_owner_request_after_pause_meets_handoff_without_deadlock(boss, world, db):  # noqa: F811
    """Issue #1750: два запроса владельца сразу после паузы и передача проекта в тот же миг."""
    client, bind, olga = world["client"], db.get_bind(), world["olga"]
    body = {"expected_url": URL, "from_user_id": str(uid(db, "olga")), "to_user_id": str(uid(db, "anna"))}
    db.rollback()
    headers = {**H, projects.HEADER: str(client)}
    # первый запрос владельца изображает сессия first: отметку записал и еще не зафиксировал
    with Session(bind=bind) as first, ThreadPoolExecutor(2) as pool, \
            paused_at(r"FROM app_user WHERE app_user.id = \S+ FOR NO KEY UPDATE$") as (reached, go):
        first.execute(update(Membership).where(Membership.client_id == client).values(last_active_at=now()))
        second = pool.submit(lambda: olga.delete("/api/connections/vk", headers=headers))
        until_waits(db, second)
        first.commit()
        assert reached.wait(10), "запрос владельца не дошел до замка человека"
        give = pool.submit(lambda: boss.post(path(client), headers=H, json=body))
        until_waits(db, give)
        go.set()
        # передача ничего не ждет и проходит первой; запрос прежнего владельца не падает (409: сообщества у клиента нет)
        assert give.result(20).status_code == 200
        assert second.result(20).status_code < 500, second.result().text


@pytest.mark.parametrize("work", ["topic", "ask"])
def test_writing_to_the_chat_and_handing_the_project_over(world, boss, db, tgw, work):  # noqa: F811
    """Владелец меняет тему отчета или шлет просьбу в группу клиента, а проект в эту секунду передают (Issue #2134)."""
    cid, olga = world["client"], uid(db, "olga")
    configure_bot(db, tgw)
    chat = make_chat(db, db.get(Client, cid), GROUP, chat_type="supergroup", tg_thread_id=5).id
    tgw.on("getChat", forum())
    moment = datetime.now(UTC)

    def topic(s):  # общий чат группы: сообщение в тему не нужно
        link = "https://t.me/c/1234567890/%d" % report_topic.GENERAL
        return report_topic.choose(s, cid, s.get(AppUser, olga), chat, link, moment, tgw.transport)["thread_id"] is None

    def ask(s):  # порядок строк client_asks_send.send
        return svc.lock_owner(s, olga, cid) and site_report._chat_to_write(s, cid, chat, moment).id == chat

    wrote, given = meet(db, act(db, {"topic": topic, "ask": ask}[work]), r"FROM client .*FOR NO KEY UPDATE$",
                        lambda: give(boss, db, cid))
    assert (wrote, given.status_code) == (True, 200), given.text
