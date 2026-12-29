"""Сводка «Мои сайты» (Issue #1316): следующее действие, состояния сервисов, изоляция и постоянное число запросов."""
import re
import uuid
from collections import Counter
from datetime import timedelta
from pathlib import Path

import pytest
from helpers import sign_in
from notify_support import make_article, make_published
from sqlalchemy import event, insert, select, update
from test_client_stage import make, rec

from echo_api import connections, service_hold
from echo_api import publish_connection as pc
from echo_api import service_package as sp
from echo_api import site_connections as sc
from echo_api import sites_overview as so
from echo_api.google_oauth import SCOPES as GOOGLE_SCOPES
from echo_api.models import (
    AppUser,
    Brief,
    ChannelAutopost,
    Client,
    ClientBlog,
    Connection,
    DeletionRequest,
    Membership,
    NotifyChat,
    NotifyReportMessage,
    Publication,
    ServicePackage,
    Site,
    TgChannel,
    ThreadsChannelAccess,
    VkChannelAccess,
    WeeklyReportPart,
    access_invite,
    access_invite_provider,
    now,
)
from echo_api.yandex_oauth import Tokens

NONE = {"code": "none", "who": "none"}


def facts(**over):
    """Сайт, у которого все готово: каждый тест портит одно."""
    counts = {"articles": Counter(over.pop("articles", {"approved": 1})), "pubs": Counter(over.pop("pubs", {})),
              "needs_human": over.pop("human", 0), "page_wait": over.pop("page", 0),
              "index_wait": over.pop("index", 0)}
    return {"hold": None, "has_site": True, "counts": counts, "link": None, "analytics": NONE, "publish": "connected",
            "paused": None, "brief": None, "package": "ok", "merge": False, "access": "ok",
            "starts": "2026-12-28", "reviewer": "me", **over}


YANDEX = {"code": "connect_yandex", "who": "client"}
AGAIN = {"code": "reconnect_metrika", "who": "client", "reason": "refresh_rejected"}


def setup(reason, urgent=True, by_link=True):
    return {"code": "site_setup", "who": "client", "reason": reason, "urgent": urgent, "by_link": by_link}


@pytest.mark.parametrize(("over", "group", "code", "who"), [
    ({}, "run", "ok", "none"),
    ({"hold": "site_off", "has_site": False}, "stopped", "site_off", "me"),
    ({"hold": "suspended"}, "stopped", "suspended", "team"),
    ({"has_site": False, "analytics": {"code": "add_site", "who": "client"}}, "act", "add_site", "me"),
    ({"pubs": {"failed": 1}, "analytics": YANDEX}, "act", "publish_problem", "team"),
    ({"pubs": {"unknown": 1}}, "act", "publish_problem", "team"),
    ({"pubs": {"awaiting": 1}, "index": 1}, "run", "queue_stopped", "team"),
    ({"pubs": {"awaiting": 2}, "index": 1, "merge": True}, "wait", "wait_merge", "client"),
    ({"pubs": {"pending": 1}, "human": 1}, "act", "publish_problem", "team"),
    ({"analytics": YANDEX}, "act", "ask_access", "me"),
    ({"analytics": YANDEX, "link": "pending"}, "wait", "wait_access", "client"),
    ({"analytics": YANDEX, "link": "waiting"}, "wait", "wait_access", "client"),
    ({"analytics": YANDEX, "link": "failed"}, "act", "ask_access", "me"),
    ({"analytics": YANDEX, "link": "skipped"}, "act", "ask_access", "me"),
    ({"analytics": AGAIN}, "act", "ask_access_again", "me"),
    ({"analytics": AGAIN, "link": "pending"}, "wait", "wait_access", "client"),
    ({"analytics": {"code": "fix_webmaster", "who": "client", "reason": "host_mismatch"}},
     "act", "fix_webmaster", "me"),
    ({"analytics": {"code": "pick_counter", "who": "client"}}, "act", "pick_counter", "me"),
    ({"analytics": setup("check_account")}, "act", "site_setup", "me"),
    ({"analytics": setup("check_account"), "link": "pending"}, "act", "site_setup", "me"),
    ({"analytics": setup("write_consent"), "link": "pending"}, "wait", "wait_access", "client"),
    # право нужно от аккаунта сотрудника: клиент по ссылке его не даст
    ({"analytics": setup("grant_counter_write", by_link=False), "link": "pending"}, "act", "site_setup", "me"),
    ({"analytics": setup("write_consent")}, "act", "site_setup", "me"),
    # счетчик и сайт выбраны: недостающий код не прячет остановку статей
    ({"analytics": setup("install_code", urgent=False), "publish": "error"}, "act", "publish_error", "me"),
    ({"analytics": setup("install_code", urgent=False)}, "act", "site_setup", "me"),
    ({"analytics": {"code": "setup_running", "who": "team"}}, "run", "setup_running", "system"),
    ({"paused": "me", "publish": "error"}, "stopped", "paused", "me"),
    ({"paused": "team"}, "stopped", "paused", "team"),
    ({"publish": "action_required", "brief": "fill_company"}, "act", "publish_action_required", "me"),
    ({"publish": "error"}, "act", "publish_error", "me"),
    ({"brief": "approve_brief", "package": "no_package"}, "act", "approve_brief", "me"),
    ({"package": "no_package"}, "act", "no_package", "team"),
    ({"package": "package_ended"}, "act", "package_ended", "team"),
    ({"package": "package_ended", "articles": {"in_review": 1}}, "act", "review_articles", "me"),
    ({"package": "package_ended", "access": "blocked", "articles": {"in_review": 1}}, "act", "package_ended", "team"),
    ({"package": "no_access", "access": "blocked", "articles": {"in_review": 1}}, "act", "no_access", "team"),
    ({"access": "scheduled", "articles": {"in_review": 1}}, "run", "starts", "none"),
    ({"articles": {"in_review": 2, "approved": 1}, "publish": "developer_pending"}, "act", "review_articles", "me"),
    # согласует вошедший клиент: сотрудник ждет, но свои дела у него раньше
    ({"articles": {"in_review": 2}, "reviewer": "seat"}, "wait", "review_articles", "seat"),
    ({"articles": {"in_review": 2}, "reviewer": "seat", "package": "no_package"}, "act", "no_package", "team"),
    ({"articles": {"in_review": 2}, "reviewer": "seat", "access": "blocked", "package": "no_access"},
     "act", "no_access", "team"),
    ({"articles": {"in_review": 2}, "reviewer": "client"}, "act", "review_articles", "client"),
    ({"publish": "developer_pending"}, "wait", "wait_helper", "client"),
    ({"publish": "team_pending"}, "run", "publish_team_pending", "team"),
    ({"publish": "team_pending", "format": "confirm"}, "act", "publish_action_required", "me"),
    ({"publish": "team_pending", "format": "article", "brief": "fill_company"}, "act", "publish_action_required", "me"),
    ({"analytics": {"code": "check_counter", "who": "client"}}, "act", "check_counter", "me"),
    ({"analytics": {"code": "wait_first_data", "who": "team"}}, "run", "wait_first_data", "system"),
    ({"analytics": {"code": "wait_first_data", "who": "team", "reason": "wm_not_indexed"}}, "run", "wait_first_data",
     "system"),
    ({"articles": {}}, "run", "preparing", "system"),
    ({"publish": None}, "act", "publish_unknown", "me"),  # не прочиталось: это не «работает»
    ({"merge": True}, "wait", "wait_merge", "client"),
    ({"articles": {"revision_requested": 1}}, "run", "revision_requested", "team"),
    ({"articles": {"revision_requested": 1, "approved": 1}}, "run", "ok", "none"),
    ({"articles": {"rejected": 2}}, "run", "nothing_approved", "team"),
    ({"analytics": {"code": "fix_google", "who": "client"}}, "run", "ok", "none"),  # Google необязателен
])
def test_next_step(over, group, code, who):
    got, step = so._next(facts(**over), True)
    assert (got, step["code"], step["who"]) == (group, code, who)


def test_gaps_name_what_the_next_step_hides():
    def gaps(code, **over):
        return [(g["code"], g.get("count")) for g in so._gaps(facts(**over), code)]

    both = {"brief": "approve_brief", "articles": {"in_review": 2}}
    assert gaps("ask_access", **both) == [("approve_brief", None), ("review_articles", 2)]
    assert gaps("approve_brief", **both) == [("review_articles", 2)]  # названное шагом второй раз не говорим
    assert gaps("ask_access", **both, reviewer="seat") == [("approve_brief", None)]  # это дело клиента, не сотрудника
    assert gaps("ok") == []
    assert gaps("no_access", access="blocked", articles={"in_review": 2}) == []  # согласование сервер не примет
    assert gaps("site_off", hold="site_off", **both) == [] and gaps("add_site", has_site=False, **both) == []


def test_waiting_step_names_yandex_reason_only_while_waiting():
    """Причину Вебмастера несет только ожидание первых данных: у прочих шагов сервиса ее нет (№1206, замечание 50)."""
    def reason(code):
        analytics = {"code": code, "who": "team", "reason": "wm_not_indexed"}
        return so._next(facts(analytics=analytics), True)[1].get("reason")

    assert reason("wait_first_data") == "wm_not_indexed"
    assert [reason(code) for code in ("data_stale", "tech_error_webmaster")] == [None, None]


def test_team_step_is_not_clients_action():
    for over in ({"pubs": {"failed": 1}}, {"package": "no_package"}):
        assert so._next(facts(**over), False)[0] == "run"
    assert so._next(facts(articles={"in_review": 3}), False)[1]["count"] == 3


@pytest.mark.parametrize(("states", "want"), [
    (("off", "off"), "off"), (("ok", "off"), "on"), (("ok", "stale"), "on"), (("no_visits", "ok"), "on"),
    (("ok", "reauth"), "act"), (("problem", "waiting"), "act"), (("waiting", "ok"), "wait"), (("ok", "error"), "wait"),
    (("todo", "off"), "act"),
])
def test_source_state(states, want):
    assert so._source(list(states)) == want


@pytest.mark.parametrize(("gsc", "ga4", "want"), [
    ("ok", "todo", "on"), ("todo", "todo", "act"), ("off", "off", "off"), ("todo", "off", "act"),
    ("reauth", "reauth", "act"), ("ok", "problem", "act"),
])
def test_google_state(gsc, ga4, want):
    assert so._google({"gsc": {"state": gsc}, "ga4": {"state": ga4}}) == want


def join(db, user_id, cid, role="owner"):
    db.add(Membership(user_id=user_id, client_id=cid, role=role))
    db.commit()


def me(web, db):
    sign_in(web)
    own = web.get("/api/projects").json()["current"]
    return db.scalar(select(Membership.user_id).where(Membership.client_id == uuid.UUID(own))), own


def link(db, cid, domain, status=None, expires=timedelta(days=1), revoked=False):
    ident, at = uuid.uuid4(), now()
    db.execute(insert(access_invite).values(id=ident, client_id=cid, domain=domain, secret_hash=ident.bytes,
                                            created_at=at - timedelta(days=3), expires_at=at + expires,
                                            revoked_at=at if revoked else None))
    if status:
        db.execute(insert(access_invite_provider).values(invite_id=ident, client_id=cid, provider="yandex",
                                                         status=status))
    db.commit()


def by_id(web):
    r = web.get("/api/projects/overview")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    return {x["id"]: x for x in r.json()["sites"]}


def test_overview_lists_only_memberships_with_state(web, db):
    user, own = me(web, db)
    db.get(AppUser, user).platform_role = "admin"
    foreign = make(db, url="https://foreign.example.test")
    link(db, foreign, "foreign.example.test", "waiting")
    ready = make(db, yandex="active", google="needs_action", metrika_counter_id="11", url="https://ready.example.test")
    asked = make(db, url="https://asked.example.test")
    for cid in (ready, asked):
        join(db, user, cid, "member")
    rec(db, ready, "goals", {"visits": 5})
    link(db, asked, "asked.example.test", "waiting")
    db.add(TgChannel(client_id=ready, chat_id="-1001", status="active"))
    db.commit()

    got = by_id(web)
    assert set(got) == {own, str(ready), str(asked)} and str(foreign) not in got
    assert got[own]["next"] == {"code": "add_site", "who": "me"} and got[own]["services"]["site"] == "off"
    row = got[str(ready)]
    assert row["services"] == {"yandex": "act", "google": "act", "site": "off", "telegram": "on", "vk": "off",
                               "threads": "off"}
    assert row["next"]["code"] == "pick_host" and row["articles"] == {"published": 0, "in_review": 0}
    assert got[str(asked)]["group"] == "wait" and got[str(asked)]["next"] == {
        "code": "wait_access", "who": "client", "reason": "waiting"}
    # ни адреса доступа, ни имен ресурсов в ответе нет
    assert set(row) == {"id", "group", "next", "services", "articles", "package", "visits", "report", "gaps"}
    db.get(AppUser, user).platform_role = "client"
    db.commit()
    assert all("gaps" not in r for r in by_id(web).values())  # дела команды клиенту не отдаются
    assert row["package"] is None and row["visits"] is None


def test_connections_name_what_is_connected(web, db):
    user, own = me(web, db)
    foreign = make(db, url="https://foreign.example.test")
    cid = make(db, yandex="active", google="active", url="https://ready.example.test", metrika_counter_id="11",
               webmaster_host_id="https:ready.example.test:443", gsc_site_url="sc-domain:ready.example.test")
    join(db, user, cid, "member")
    rec(db, cid, "goals", {"visits": 5})
    db.add_all([TgChannel(client_id=cid, chat_id="-1001", status="active", chat_title="Новости", checked_at=now()),
                TgChannel(client_id=foreign, chat_id="-1002", status="active", chat_title="Чужой канал"),
                VkChannelAccess(client_id=cid, status="needs_action", group_id=77, group_name="Окна", token_enc=b"x")])
    db.get(Client, cid).dzen_url = "https://dzen.ru/okna"
    db.get(Client, foreign).dzen_url = "https://dzen.ru/foreign"
    db.commit()
    r = web.get("/api/projects/%s/connections" % cid)
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    items = r.json()["items"]
    # участнику чаты не показаны
    assert [x["key"] for x in items] == ["metrika", "webmaster", "gsc", "ga4", "site", "telegram", "vk", "dzen"]
    fields = {"key", "state", "name", "kind", "checked_at", "checked", "note", "optional", "url", "autopost"}
    assert all(set(x) == fields for x in items)
    got = {x["key"]: x for x in items}
    assert (got["metrika"]["state"], got["metrika"]["name"], got["metrika"]["checked"]) == ("on", "11", "data")
    assert got["webmaster"]["name"] == got["gsc"]["name"] == "ready.example.test"
    assert got["gsc"]["checked"] != "data"  # свежесть чисел Google не отдаем (решение 110)
    named = lambda key: (got[key]["state"], got[key]["name"], got[key]["checked"])  # noqa: E731
    assert named("telegram") == ("on", "Новости", "access") and named("vk") == ("act", "Окна", None)
    assert named("dzen") == ("on", "dzen.ru/okna", None)
    assert got["dzen"]["url"] == "https://dzen.ru/okna"
    assert (got["site"]["state"], got["site"]["kind"]) == ("off", None)  # ожидаемый канал не выдаем за подключенный
    # пустой проект без сайта: ничего не подключено и имен нет
    empty = web.get("/api/projects/%s/connections" % own).json()["items"]
    assert {(x["state"], x["name"], x["url"], x["autopost"]) for x in empty} == {("off", None, None, None)}
    assert empty[-1]["key"] == "notify" and empty[-1]["optional"]
    assert web.get("/api/projects/%s/connections" % foreign).status_code == 404
    assert web.get("/api/projects/%s/connections" % uuid.uuid4()).status_code == 404


@pytest.mark.parametrize(("gsc", "ga4", "states", "optional"), [
    ("ok", "todo", ("on", "off"), (False, True)), ("off", "ok", ("off", "on"), (True, False)),
    ("todo", "todo", ("act", "act"), (False, False)), ("off", "off", ("off", "off"), (False, False)),
    ("ok", "problem", ("on", "act"), (False, False)), ("stale", "off", ("on", "off"), (False, True)),
])
def test_connections_agree_with_overview(db, monkeypatch, gsc, ga4, states, optional):
    """«Все подключено» и раскрытый список считают пару Google одинаково."""
    cid = make(db, url="https://ready.example.test")
    one = lambda s: {"state": s, "reason": None, "checked_at": None, "checked": None}  # noqa: E731
    sources = {"metrika": one("no_visits"), "webmaster": one("stale"), "gsc": one(gsc), "ga4": one(ga4)}
    monkeypatch.setattr(sc.client_stage, "source_states", lambda _db, ids: dict.fromkeys(ids, sources))
    got = {x["key"]: x for x in sc.view(db, cid)}
    assert (got["gsc"]["state"], got["ga4"]["state"]) == states
    assert (got["gsc"]["optional"], got["ga4"]["optional"]) == optional
    total = so._google(sources)
    assert (total == "on") == ("on" in states and "act" not in states) and (total == "act") == ("act" in states)
    assert (got["metrika"]["note"], got["webmaster"]["note"]) == ("no_visits", "stale")
    assert got["gsc"]["note"] is None  # давность чисел Google не отдаем (решение 110)
    monkeypatch.setattr(sc.publish_connection, "states", lambda _db, ids: dict.fromkeys(ids))
    assert sc.view(db, cid)[4] | {"key": ""} == {"key": "", "state": "unknown", "name": None, "kind": None,
                                                "checked_at": None, "checked": None, "note": None, "optional": False,
                                                "url": None, "autopost": None}


def test_connections_link_to_where_posts_go(db):
    """Ссылка ведет туда, где читают статьи и анонсы именно этого сайта."""
    one = make(db, url="https://one.example.test", blog_place="path",
               blog_url="https://one.example.test/blog/")
    two = make(db, url="https://two.example.test")
    db.add_all([TgChannel(client_id=one, chat_id="-1001", status="active", chat_title="Первый",
                          chat_username="one_news"),
                TgChannel(client_id=two, chat_id="-1002", status="active", chat_title="Закрытый"),
                VkChannelAccess(client_id=one, status="active", group_id=77, group_name="Окна", token_enc=b"x"),
                ChannelAutopost(client_id=one, channel="tg", enabled=True, target="-1001",
                                site_url="https://one.example.test", since=now()),
                NotifyChat(client_id=one, tg_chat_id=1, chat_type="group", title="Сводки", status="active",
                           kinds=["weekly_report"], consent_at=now()),
                NotifyChat(client_id=one, tg_chat_id=2, chat_type="private", status="active", kinds=[]),
                NotifyChat(client_id=one, tg_chat_id=3, chat_type="group", title="Старая", status="unlinked", kinds=[]),
                NotifyChat(client_id=two, tg_chat_id=4, chat_type="group", title="Чужая", status="blocked", kinds=[])])
    db.commit()
    a, b = ({x["key"]: x for x in sc.view(db, c, True)} for c in (one, two))
    assert (a["telegram"]["url"], a["telegram"]["autopost"]) == ("https://t.me/one_news", True)
    assert (a["vk"]["url"], a["vk"]["autopost"]) == ("https://vk.com/club77", False)
    assert (b["telegram"]["name"], b["telegram"]["url"], b["telegram"]["autopost"]) == ("Закрытый", None, False)
    assert (a["notify"]["state"], a["notify"]["name"]) == ("on", "Сводки")  # молчащий личный чат не назван
    assert (b["notify"]["state"], b["notify"]["name"], b["notify"]["optional"]) == ("act", "Чужая", False)
    assert "notify" not in {x["key"] for x in sc.view(db, one)}


def test_site_address_for_readers(db):
    cid = make(db, url="https://one.example.test")
    site = db.scalar(select(Site).where(Site.client_id == cid))
    assert sc._site_url(db, site, "wordpress") == "https://one.example.test" and sc._site_url(db, site, "tilda") is None
    assert sc._site_url(db, site, "repo") == "https://one.example.test"
    blog = ClientBlog(client_id=cid, host="blog.one.example.test", verify_token="t")
    other = make(db, url="https://two.example.test")
    db.add_all([blog, ClientBlog(client_id=other, host="blog.two.example.test", verify_token="u", verified_at=now())])
    db.commit()
    assert sc._site_url(db, site, "blog") is None  # адрес не подтвержден, страница не откроется
    blog.verified_at = now()
    db.commit()
    assert sc._site_url(db, site, "blog") == "https://blog.one.example.test/"
    site.blog_place, site.blog_url = "path", "https://one.example.test/news/"
    assert sc._site_url(db, site, "blog") == "https://one.example.test/news/"


@pytest.mark.parametrize(("over", "state", "note"), [
    ({}, "on", None), ({"kinds": []}, "act", "silent"), ({"consent_at": None}, "act", "silent"),
    ({"paused_at": now()}, "act", "silent"), ({"status": "stopped"}, "act", "silent"),
    ({"status": "blocked"}, "act", None), ({"status": "unlinked"}, "off", None)])
def test_chat_works_only_when_bot_writes_to_it(db, over, state, note):
    cid = make(db, url="https://one.example.test")
    db.add(NotifyChat(**{"client_id": cid, "tg_chat_id": 1, "chat_type": "group", "title": "Сводки", "status": "active",
                         "kinds": ["weekly_report"], "consent_at": now()} | over))
    db.commit()
    row = sc.view(db, cid, True)[-1]
    assert (row["key"], row["state"], row["note"]) == ("notify", state, note)
    assert row["name"] == (None if state == "off" else "Сводки")


def test_private_chat_of_disabled_person_is_silent(web, db):
    """Вход отключен: в личный чат, привязанный по его коду, бот не пишет, и «работает» о нем не говорим."""
    person, _ = me(web, db)
    cid = make(db, url="https://one.example.test")
    db.add(NotifyChat(client_id=cid, tg_chat_id=1, chat_type="private", status="active", kinds=["weekly_report"],
                      consent_at=now(), linked_by=person))
    db.commit()
    state = lambda: (sc.view(db, cid, True)[-1]["state"], sc.view(db, cid, True)[-1]["note"])  # noqa: E731
    assert state() == ("on", None)
    db.get(AppUser, person).disabled_at = now()
    db.commit()
    assert state() == ("act", "silent")


def test_one_blocked_chat_needs_action_and_private_has_no_name(db):
    cid = make(db, url="https://one.example.test")
    ok = {"client_id": cid, "kinds": ["weekly_report"], "consent_at": now()}
    db.add_all([NotifyChat(tg_chat_id=1, chat_type="private", title="Иван", status="active", **ok),
                NotifyChat(tg_chat_id=2, chat_type="group", title="Сводки", status="blocked", **ok)])
    db.commit()
    row = sc.view(db, cid, True)[-1]
    assert (row["state"], row["note"], set(row["name"].split(", "))) == ("act", None, {"личный чат", "Сводки"})


@pytest.mark.parametrize(("why", "state"), [("site_off", "act"), ("closed", "act"), ("suspended", "on")])
def test_chat_is_silent_while_client_is_stopped(db, why, state):
    """Полная остановка: бот не пишет (`notify/sender.py`), легкая сводкам не мешает."""
    cid = make(db, url="https://one.example.test")
    db.add(NotifyChat(client_id=cid, tg_chat_id=1, chat_type="group", title="Сводки", status="active",
                      kinds=["weekly_report"], consent_at=now()))
    client = db.get(Client, cid)
    if why == "site_off":
        client.site_off_at = now()
    else:
        client.status = why
    db.commit()
    row = sc.view(db, cid, True)[-1]
    assert (row["state"], row["note"]) == (state, "silent" if state == "act" else None)


@pytest.mark.parametrize(("enabled", "site", "autopost"), [
    (True, "https://one.example.test", True), (False, "https://one.example.test", False),
    (True, "https://old.example.test", False)])
def test_autopost_is_permission_for_this_site(db, enabled, site, autopost):
    cid = make(db, url="https://one.example.test")
    db.add_all([TgChannel(client_id=cid, chat_id="-1001", status="active", chat_title="Новости"),
                ChannelAutopost(client_id=cid, channel="tg", enabled=enabled, target="-1001", site_url=site,
                                since=now())])
    db.commit()
    assert {x["key"]: x for x in sc.view(db, cid)}["telegram"]["autopost"] is autopost


@pytest.mark.parametrize(("status", "kind", "state", "url"), [
    ("connected", "repo", "on", "https://one.example.test/blog/"), ("manual", "manual", "on", "https://one.example.test/blog/"),
    ("action_required", "blog", "off", None), ("developer_pending", "blog", "wait", None),
    ("error", "blog", "act", None)])
def test_site_link_only_when_connected(db, monkeypatch, status, kind, state, url):
    cid = make(db, url="https://one.example.test", blog_place="path", blog_url="https://one.example.test/blog/")
    monkeypatch.setattr(sc.publish_connection, "states", lambda _db, ids: dict.fromkeys(ids, status))
    monkeypatch.setattr(sc.publish_connection, "status", lambda _db, _id: {"state": status, "kind": kind})
    row = {x["key"]: x for x in sc.view(db, cid)}["site"]
    assert (row["state"], row["url"]) == (state, url) and row["kind"] == (None if state == "off" else kind)


@pytest.mark.parametrize("name", [None, "", "abc", "a/b?c=dd", "имя_канала", "x" * 33, "good_name\n"])
def test_no_link_from_bad_channel_name(name):
    assert sc._telegram_url(name) is None


@pytest.mark.parametrize(("value", "name"), [
    (None, None), ("", None), ("sc-domain:okna.example", "okna.example"),
    ("https://okna.example/blog/", "okna.example"), ("https://[bad", None)])
def test_search_console_name(value, name):
    assert sc._gsc(value) == name


def test_last_report_by_bot(web, db):
    user, _ = me(web, db)
    cid, other = make(db, url="https://one.example.test"), make(db, url="https://two.example.test")
    join(db, user, cid)
    join(db, user, other, "member")
    chats = {}
    for client in (cid, other):
        chats[client] = NotifyChat(client_id=client, tg_chat_id=len(chats) + 9, chat_type="private", status="active",
                                   kinds=["weekly_report"], consent_at=now())
        db.add(chats[client])
    db.commit()
    monday = sp.today() - timedelta(days=sp.today().weekday())

    def sent(client, weeks_ago, status, at=None):
        db.add(NotifyReportMessage(client_id=client, chat_id=chats[client].id, text="т", text_sha256="0" * 64,
                                   week_start=monday - timedelta(weeks=weeks_ago), status=status, send_started_at=at,
                                   expires_at=now()))
        db.commit()
    row = lambda: by_id(web)[str(cid)]["report"]  # noqa: E731
    week = lambda n: (monday - timedelta(weeks=n)).isoformat()  # noqa: E731
    assert row() == {"auto": True, "sent_at": None, "week_start": None, "problem": None}
    at = now() - timedelta(days=9)
    sent(cid, 3, "sent", at - timedelta(days=7))
    sent(cid, 2, "sent", at)
    sent(other, 1, "failed", now())
    assert row() == {"auto": True, "sent_at": at.isoformat(), "week_start": week(2), "problem": None}
    assert by_id(web)[str(other)]["report"] is None  # участнику переписку бота с владельцем не показываем
    db.get(AppUser, user).platform_role = "admin"  # сотруднику дата нужна и там, где он участник
    db.commit()
    assert by_id(web)[str(other)]["report"]["problem"] == "failed"
    sent(cid, 1, "unknown", now())
    assert (row()["problem"], row()["week_start"]) == ("unknown", week(2))  # могло дойти: «не дошел» не говорим
    sent(cid, 0, "sent", now())
    assert (row()["problem"], row()["week_start"]) == (None, week(0))
    second = NotifyChat(client_id=cid, tg_chat_id=77, chat_type="group", status="active", kinds=["weekly_report"],
                        consent_at=now())
    db.add(second)
    db.commit()
    lost = NotifyReportMessage(client_id=cid, chat_id=second.id, text="т", text_sha256="0" * 64, week_start=monday,
                               status="cancelled", error="expired", expires_at=now())
    db.add(lost)
    db.commit()
    assert (row()["problem"], row()["week_start"]) == ("failed", week(0))  # во второй чат та же неделя не ушла
    for status, want in (("blocked", "failed"), ("unlinked", None), ("stopped", None)):
        second.status = status
        db.commit()
        assert row()["problem"] == want, status
    second.status = "active"
    for error, want in (("paused", None), ("kind_removed", None), ("stopped", None), ("unlinked", None),
                        ("service_hold", None), ("chat_not_allowed", None),
                        (None, "failed"), ("topic_closed", "failed"), ("expired", "failed")):
        lost.error = error  # человек поставил паузу и снял ее: чат снова слушает, но сбоя не было
        db.commit()
        assert row()["problem"] == want, error
    lost.status, lost.error = "unknown", None
    db.commit()
    assert row()["problem"] == "unknown"  # та же неделя: в первый чат ушло, про второй ответа нет
    lost.status, second.status = "failed", "unlinked"
    db.commit()
    assert row()["problem"] is None
    for field, value in (("paused_at", now()), ("consent_at", None), ("kinds", ["published"]), ("status", "stopped")):
        before = getattr(chats[cid], field)
        setattr(chats[cid], field, value)
        db.commit()
        assert row()["auto"] is False, field
        setattr(chats[cid], field, before)
        db.commit()


@pytest.mark.parametrize("case", [
    {"domain": "other.example.test", "status": "waiting"},
    {"domain": "asked.example.test", "status": "waiting", "expires": -timedelta(hours=1)},
    {"domain": "asked.example.test", "status": "waiting", "revoked": True},
    {"domain": "asked.example.test", "status": "failed"},
])
def test_dead_link_is_not_waiting(web, db, case):
    user, _ = me(web, db)
    db.get(AppUser, user).platform_role = "admin"  # клиенту ссылка состояния не меняет: проверять нужно сотрудника
    cid = make(db, url="https://asked.example.test")
    join(db, user, cid)
    link(db, cid, **case)
    row = by_id(web)[str(cid)]
    assert row["group"] == "act" and row["next"]["code"] == "ask_access"


def test_brief_and_package_steps(web, db, monkeypatch):
    user, _ = me(web, db)
    cid = make(db, url="https://ready.example.test")
    join(db, user, cid)
    db.get(AppUser, user).platform_role = "admin"
    db.commit()
    monkeypatch.setattr(so.pc, "states", lambda _db, ids, *_: dict.fromkeys(ids, "connected"))
    monkeypatch.setattr(so.stage_mod, "next_action", lambda *_: NONE)
    step = lambda: by_id(web)[str(cid)]["next"]["code"]  # noqa: E731
    assert step() == "fill_company"
    row = Brief(client_id=cid, data={k: "Окна и двери" for k in so.brief_mod.REQUIRED})
    db.add(row)
    db.commit()
    assert step() == "approve_brief"
    row.data = {**row.data, so.brief_mod.REQUIRED[-1]: "перевод на карту 4276 1234 5678 9014"}
    db.commit()
    assert step() == "fix_company"
    row.data = {k: "Окна и двери" for k in so.brief_mod.REQUIRED}
    db.commit()
    row.approved_sha = so.brief_mod.public_state(db, cid, row)["full_sha"]
    db.commit()
    assert step() == "no_package"
    start = sp.today()
    pack = ServicePackage(client_id=cid, kind="free", plan_title="Старт", articles_per_month=4, term_months=1,
                          started_on=start)
    db.add(pack)
    db.commit()
    assert step() == "preparing"
    pack.started_on = start - timedelta(days=90)  # срок пакета прошел: статьи больше не пишутся
    db.commit()
    assert step() == "package_ended"
    client = db.get(Client, cid)  # исключение из тарифа: месяц стратегии задан вручную
    client.strategy_month_override, client.strategy_month_override_reason = 1, "проверка"
    client.strategy_month_override_at = now()
    db.commit()
    assert step() == "preparing"


LONG = {"title": "Старт", "kind": "paid", "started_on": "2026-01-01", "ends_on": "2999-01-01", "days_left": 9999}


def working(db, monkeypatch, user, role="admin", **site):
    """Сайт человека, где до статей все готово: дальше факты берутся из базы."""
    cid = make(db, **site)
    join(db, user, cid)
    db.get(AppUser, user).platform_role = role
    db.commit()
    monkeypatch.setattr(so.pc, "states", lambda _db, ids, *_: dict.fromkeys(ids, "connected"))
    monkeypatch.setattr(so.stage_mod, "next_action", lambda *_: NONE)
    monkeypatch.setattr(so, "_brief", lambda *_: None)
    monkeypatch.setattr(so.client_overview, "plans", lambda _db, ids: dict.fromkeys(ids, LONG))
    return cid


@pytest.mark.parametrize(("code", "by", "reason", "who"), [
    ("review_review_left", "team", "topics", "team"), ("review_waits_pages", "team", "pages", "me"),
    ("review_waits_pages", "system", None, None), ("topics_none", "team", None, None),
    ("awaiting_delivery", "system", None, None), ("slug_random", "team", "folder", "team"),
    ("review_no_new_topics", "team", "no_topics", "team"), ("review_limit", "team", "limit", "team")])
def test_silent_stop_before_first_article(web, db, monkeypatch, code, by, reason, who):
    """Подготовка ждет человека: сотрудник видит причину, клиент прежние слова. Ожидание системы не остановка."""
    user, _ = me(web, db)
    cid = working(db, monkeypatch, user)
    steps = [{"key": "plan", "done": False, "state": "wait", "who": "team", "code": "review_error"},
             {"key": "strategy", "done": False, "state": "blocked", "who": by, "code": code}]
    monkeypatch.setattr(so.client_progress, "build", lambda *a, **kw: {"steps": steps})
    row = by_id(web)[str(cid)]
    if reason is None:
        assert (row["group"], row["next"]["code"]) == ("run", "preparing")
    else:
        assert row["group"] == "act" and row["next"] == {"code": "prepare_stuck", "who": who, "reason": reason}
    db.get(AppUser, user).platform_role = "client"
    db.commit()
    assert by_id(web)[str(cid)]["next"]["code"] == "preparing"


def test_real_progress_codes_and_failure(web, db, monkeypatch):
    """Коды остановок настоящие, а сбой расчета не роняет список."""
    source = Path(so.__file__).parent
    text = "".join((source / f).read_text() for f in ("strategy_steps.py", "topics_input.py", "generation_input.py"))
    for code in so._STUCK:
        bare = code.removeprefix("input_") if code.startswith("input_") else code.replace("review_", "", 1)
        assert '"%s"' % bare in text, code
    user, _ = me(web, db)
    cid = working(db, monkeypatch, user)
    assert by_id(web)[str(cid)]["next"]["code"] == "preparing"  # настоящий расчет: ждем бриф и темы
    monkeypatch.setattr(so.client_progress, "build", lambda *a, **kw: 1 / 0)
    assert by_id(web)[str(cid)]["next"]["code"] == "preparing"


def test_stopped_sites_name_the_reason(web, db, monkeypatch):
    user, _ = me(web, db)
    cid = working(db, monkeypatch, user)
    client = db.get(Client, cid)
    got = lambda: (lambda r: (r["group"], r["next"]["code"], r["next"]["who"]))(by_id(web)[str(cid)])  # noqa: E731
    assert got() == ("run", "preparing", "system")
    client.publishing_paused_at, client.publishing_paused_role, client.publishing_paused_by = now(), "client", user
    db.commit()
    assert got() == ("stopped", "paused", "me")
    client.publishing_paused_by = db.scalar(select(Membership.user_id).where(Membership.client_id == cid,
                                                                            Membership.user_id != user))
    db.commit()
    assert got() == ("stopped", "paused", "client")  # чужую паузу сервер снять не даст: paused_by_other
    client.publishing_paused_role = "admin"
    db.commit()
    assert got() == ("stopped", "paused", "team")
    db.add(DeletionRequest(client_id=cid, client_ref=str(cid), status="new"))
    db.commit()
    assert got() == ("stopped", "deletion_request", "team")
    client.site_off_at = now()
    db.commit()
    assert got() == ("stopped", "site_off", "me")
    client.site_off_at, client.status = None, "closed"
    db.commit()
    assert got() == ("stopped", "closed", "team")


def test_article_facts_come_from_database(web, db, monkeypatch):
    user, _ = me(web, db)
    cid = working(db, monkeypatch, user)
    client = db.get(Client, cid)
    row = lambda: by_id(web)[str(cid)]  # noqa: E731
    make_published(db, client, "Вышла", now())
    db.commit()
    assert row()["next"]["code"] == "ok" and row()["articles"]["published"] == 1
    make_article(db, client, "На согласовании", status="in_review")
    db.commit()
    assert row()["next"] == {"code": "review_articles", "who": "me", "count": 1} and row()["articles"]["in_review"] == 1
    sent = make_published(db, client, "Ждет", now())
    pub = db.scalar(select(Publication).where(Publication.article_id == sent.id))
    pub.status, pub.target = "failed", "wordpress"
    db.commit()
    assert row()["group"] == "act" and row()["next"]["code"] == "publish_problem"
    db.get(AppUser, user).platform_role = "client"  # сбой публикации разбираем мы, а не клиент
    db.commit()
    assert row()["group"] == "run" and row()["next"]["code"] == "publish_problem"
    db.add(VkChannelAccess(client_id=cid, status="needs_action", group_id=77, token_enc=b"x"))
    db.commit()
    assert (row()["services"]["vk"], row()["services"]["threads"]) == ("act", "off")
    db.add(ThreadsChannelAccess(client_id=cid, status="needs_action", reason="token_invalid", user_id="7",
                                username="one", token_enc=b"x", refreshed_at=now(), expires_at=now()))
    db.commit()
    assert (row()["services"]["vk"], row()["services"]["threads"]) == ("act", "act")


def test_code_on_site_does_not_hide_the_stopped_article(web, db, monkeypatch):
    """Аналитика работает, на сайте не хватает кода: готовая статья и план месяца важнее. Без аналитики наоборот."""
    user, _ = me(web, db)
    cid = working(db, monkeypatch, user)
    make_article(db, db.get(Client, cid), "Готова", status="approved")
    db.commit()
    monkeypatch.setattr(so, "_queue", lambda *_: ("act", {"code": "manual_ready", "who": "me"}))
    for urgent, code in ((False, "manual_ready"), (True, "site_setup")):
        monkeypatch.setattr(so.stage_mod, "next_action", lambda *_, u=urgent: setup("install_code", urgent=u))
        assert by_id(web)[str(cid)]["next"]["code"] == code
    monkeypatch.setattr(so, "_queue", lambda *_: None)
    monkeypatch.setattr(so.strategy_service, "awaits_approval", lambda *_: True)
    for urgent, code in ((False, "approve_plan"), (True, "site_setup")):
        monkeypatch.setattr(so.stage_mod, "next_action", lambda *_, u=urgent: setup("install_code", urgent=u))
        assert by_id(web)[str(cid)]["next"]["code"] == code


def test_open_google_choice_is_a_step_for_the_employee(web, db, monkeypatch):
    """Google работает, но что-то выбрать не удалось: «Все работает» без оговорки было бы неправдой."""
    user, _ = me(web, db)
    cid = working(db, monkeypatch, user, url="https://shop.example.test")
    make_published(db, db.get(Client, cid), "Вышла", now())
    connections.save_tokens(db, cid, user, "", Tokens("a", "r", 9999999999, " ".join(GOOGLE_SCOPES)), provider="google")
    row = db.scalar(select(Site).where(Site.client_id == cid))
    got = lambda: (lambda r: (r["group"], r["next"]["code"], r["next"].get("reason")))(by_id(web)[str(cid)])  # noqa: E731
    for gsc, reason in (("sc-domain:shop.example.test", None), ("https://shop.example.test/a/", "google_choice"),
                        (None, "google_choice")):
        row.gsc_site_url, row.ga4_property_id = gsc, "111"
        db.commit()
        assert got() == ("run", "ok", reason)
    db.get(AppUser, user).platform_role = "client"
    db.commit()
    assert got()[2] is None


def test_site_absent_in_google_is_a_step_for_the_employee(web, db, monkeypatch):
    """Клиент вошел в Google по ссылке, а сайта там нет: сотрудник это видит, группа сайта не меняется."""
    user, _ = me(web, db)
    cid = working(db, monkeypatch, user, url="https://shop.example.test")
    make_published(db, db.get(Client, cid), "Вышла", now())
    link(db, cid, "shop.example.test", expires=timedelta(days=-1))
    invite = db.scalar(select(access_invite.c.id).where(access_invite.c.client_id == cid))
    db.execute(insert(access_invite_provider).values(invite_id=invite, client_id=cid, provider="google",
                                                     status="missing"))
    db.commit()
    got = lambda: (lambda r: (r["group"], r["next"]["code"], r["next"].get("reason")))(by_id(web)[str(cid)])  # noqa: E731
    assert got() == ("run", "ok", "google_missing")
    db.execute(update(access_invite_provider).values(reason="saved"))  # прежний аккаунт: сайт в Google есть
    db.commit()
    assert got()[2] is None
    db.execute(update(access_invite_provider).values(reason=None))
    db.get(AppUser, user).platform_role = "client"
    db.commit()
    assert got()[2] is None  # самому клиенту такого шага не показываем


def test_pr_under_index_hold_is_not_a_merge_for_the_client(web, db, monkeypatch):
    """PR, который держит запрет новых статей (решение 1344), сольем сами: клиента о слиянии не просим."""
    user, _ = me(web, db)
    cid = working(db, monkeypatch, user)
    sent = make_published(db, db.get(Client, cid), "Ждет", now())
    pub = db.scalar(select(Publication).where(Publication.article_id == sent.id))
    pub.status, pub.target, pub.last_reason = "awaiting", "repo:github:o/r/blog", "awaiting_merge"
    db.commit()
    assert by_id(web)[str(cid)]["next"]["code"] == "wait_merge"
    pub.last_reason = "index_share_hold"
    db.commit()
    assert by_id(web)[str(cid)]["next"]["code"] != "wait_merge"


def test_approved_article_that_will_not_go_out_is_not_ok(web, db, monkeypatch):
    """1320-Д1: согласованная статья стоит, строка называет причину, как карточка клиента, а не «Все работает»."""
    user, _ = me(web, db)
    cid = working(db, monkeypatch, user)
    client = db.get(Client, cid)
    make_published(db, client, "Вышла раньше", now())
    db.commit()
    row = lambda: (lambda r: (r["group"], r["next"]))(by_id(web)[str(cid)])  # noqa: E731
    stopped = lambda group, why: (group, {"code": "queue_stopped", "who": "team", "reason": why})  # noqa: E731
    publisher = lambda state: monkeypatch.setattr(so.pc, "publisher_state", lambda _db: state)  # noqa: E731
    states = lambda state: monkeypatch.setattr(so.pc, "states", lambda _db, ids, *_: dict.fromkeys(ids, state))  # noqa: E731
    publisher("on")
    assert row()[1]["code"] == "ok"
    article = make_article(db, client, "Готова", status="approved")
    db.commit()
    assert row() == stopped("act", "no_publication")
    pub = Publication(client_id=cid, article_id=article.id, channel="site", status="pending", mode="manual",
                      idempotency_key="k1")
    db.add(pub)
    db.commit()
    assert row() == stopped("act", "no_publication")  # текст не тот, что согласован: публикатор ее не возьмет
    article.approved_sha256 = article.content_sha256
    db.commit()
    assert row() == ("act", {"code": "manual_ready", "who": "me"})
    monkeypatch.setattr(so.stage_mod, "next_action", lambda *_: {"code": "wait_first_data", "who": "team"})
    assert row()[1]["code"] == "manual_ready"  # ожидание данных готовую статью не прячет
    article.publish_after = now() + timedelta(days=9)
    db.commit()
    assert row()[1]["code"] == "wait_first_data"  # а дата в календаре ждать может
    monkeypatch.setattr(so.stage_mod, "next_action", lambda *_: NONE)
    day = article.publish_after.astimezone(sp.MSK).date().isoformat()
    dated = ("run", {"code": "scheduled", "who": "none", "date": day})
    assert row() == dated
    publisher("off")
    assert row() == stopped("run", "publisher_off")  # даты не обещаем, пока публикатор не работает
    states("manual")
    assert row() == dated  # раздел сайта: статью ставит человек, публикатор ни при чем
    article.publish_after = None
    pub.mode = "auto"
    db.commit()
    assert row() == ("act", {"code": "manual_ready", "who": "me"})
    states("connected")
    monkeypatch.setattr(so.client_progress, "queue_state", lambda *_: ("starts", sp.today()))
    assert row() == stopped("run", "publisher_off")
    publisher("on")
    assert row() == ("run", {"code": "starts", "who": "none", "date": sp.today().isoformat()})
    for state, want in (("go", ("run", "queued")), ("baseline_wait", ("run", "queued")),
                        ("limit_zero", ("act", "queue_stopped")), ("restore_hold", ("run", "queue_stopped")),
                        ("index_share_hold", ("run", "queue_stopped"))):
        monkeypatch.setattr(so.client_progress, "queue_state", lambda *_, s=state: (s, None))
        group, step = row()
        assert (group, step["code"]) == want
    monkeypatch.setattr(so.client_progress, "queue_state", lambda *_: ("index_share_hold", None))
    why = {"why": "share", "next_check": "2026-12-30"}
    monkeypatch.setattr(so.release_stop, "index_detail", lambda *_: why)
    monkeypatch.setattr(so.release_stop, "reason", lambda *_: "index")
    assert row()[1] == {"code": "queue_stopped", "who": "team", "reason": "index_share_hold", "index": why}
    monkeypatch.setattr(so.release_stop, "reason", lambda *_: "merge")  # запрет уже сняли: причину не выдумываем
    assert "index" not in row()[1]
    publisher("hold")
    assert row() == stopped("run", "restore_hold")
    publisher("on")
    monkeypatch.setattr(so.client_progress, "queue_state", lambda *_: ("limit_zero", None))
    db.get(AppUser, user).platform_role = "client"
    db.commit()
    assert row() == stopped("run", "limit_zero")  # остановку снимает команда, а не клиент


@pytest.mark.parametrize(("start", "last", "left", "want"), [
    ("2026-12-01", "2026-12-31", 11, False), ("2026-12-01", "2026-12-31", 10, True),
    ("2026-01-01", "2026-12-31", 15, False), ("2026-01-01", "2026-12-31", 14, True),
    ("2026-12-01", "2026-12-07", 3, False), ("2026-12-01", "2026-12-07", 2, True),
    ("2026-12-01", "2026-12-31", -5, True),
])
def test_renew_in_advance(start, last, left, want):
    assert so._renew({"started_on": start, "ends_on": last, "days_left": left}) is want


def test_ending_tariff_calls_the_employee(web, db, monkeypatch):
    user, _ = me(web, db)
    plans = so.client_overview.plans
    cid = working(db, monkeypatch, user)
    monkeypatch.setattr(so.client_overview, "plans", plans)
    last = sp.today() + timedelta(days=4)
    pack = ServicePackage(client_id=cid, kind="paid", plan_title="Старт", articles_per_month=4, term_months=3,
                          started_on=last - timedelta(days=80), ends_on=last, price_minor=990000, note="скидка")
    db.add(pack)
    db.commit()
    row = lambda: by_id(web)[str(cid)]  # noqa: E731
    got = row()
    assert (got["group"], got["next"]) == ("act", {"code": "renew_package", "who": "team"})
    # цены и условий словами в ответе нет: сводку читает и тот, у кого нет раздела «Финансы»
    assert got["package"] == {"title": "Старт", "kind": "paid", "started_on": pack.started_on.isoformat(),
                              "ends_on": last.isoformat(), "days_left": 5, "renew": True, "awaits_first_article": False}
    db.get(Client, cid).publishing_paused_at = now()
    db.get(Client, cid).publishing_paused_role = "admin"
    db.commit()
    assert row()["next"]["code"] == "paused"  # остановку продление не прячет
    db.get(Client, cid).publishing_paused_at = db.get(Client, cid).publishing_paused_role = None
    db.get(AppUser, user).platform_role = "client"
    db.commit()
    assert row()["group"] == "run" and row()["package"]["renew"] is True


def test_visits_come_from_the_last_built_week(web, db):
    user, own = me(web, db)
    other = make(db, url="https://other.example.test")
    last = so.weekly_report.last_complete_week(sp.today())

    def week(cid, start, visits, part="summary_yandex", google=False):
        change = {"now": visits, "before": 100, "delta": 0, "pct": 12.5, "reason": None}
        db.add(WeeklyReportPart(client_id=cid, week_start=start, part=part, google=google, status="ok",
                                rules_version=1, built_at=now(),
                                body={"sources": [{"key": "search", "changes": {"clicks": {"now": 7}}},
                                                  {"key": "goals", "changes": {"visits_no_robots": change}}]}))
        db.commit()

    week(uuid.UUID(own), last - timedelta(days=14), 1)
    week(other, last, 777)
    assert by_id(web)[own]["visits"] is None  # старая неделя это не «как дела сейчас», чужая не видна
    week(uuid.UUID(own), last - timedelta(days=7), 0)
    assert by_id(web)[own]["visits"]["count"] == 0  # настоящий нуль это число
    week(uuid.UUID(own), last, 340)
    week(uuid.UUID(own), last, 9999, "summary_google", True)
    assert by_id(web)[own]["visits"] == {"week_start": last.isoformat(), "count": 340, "before": 100, "pct": 12.5}


def test_visits_of_the_former_address_are_not_shown(web, db):
    """1323-С2: адрес сайта сменили, собранная неделя о прежнем. www, путь и порт адрес не меняют."""
    user, _ = me(web, db)
    cid = make(db, url="https://www.new.example.test:8443/shop")
    join(db, user, cid)
    last = so.weekly_report.last_complete_week(sp.today())
    header = WeeklyReportPart(client_id=cid, week_start=last, part="header", google=False, status="ok",
                              rules_version=1, built_at=now(), body={"site": "https://old.example.test"})
    db.add_all([header, WeeklyReportPart(
        client_id=cid, week_start=last, part="summary_yandex", google=False, status="ok", rules_version=1,
        built_at=now(), body={"sources": [{"key": "goals", "changes": {"visits_no_robots": {"now": 5}}}]})])
    db.commit()
    visits = lambda: by_id(web)[str(cid)]["visits"]  # noqa: E731
    assert visits() is None
    for same in ("https://new.example.test/", None, "https://[битый"):  # не с чем сравнить: число не прячем
        header.body = {"site": same}
        db.commit()
        assert visits()["count"] == 5
    header.week_start = last - timedelta(days=7)  # прошлая неделя о прежнем адресе свежую не прячет
    header.body = {"site": "https://old.example.test"}
    db.commit()
    assert visits()["count"] == 5
    header.week_start, header.body = last, {"site": "https://xn--e1afmkfd.example.test"}
    db.scalar(select(Site).where(Site.client_id == cid)).url = "https://пример.example.test"
    db.commit()
    assert visits()["count"] == 5


def test_article_for_a_person_is_not_hidden_by_the_queue(web, db, monkeypatch):
    """1320-Д7, Д8: ручная статья рядом с автоматической видна, а пока сервер ее не выдаст, названа причина."""
    user, _ = me(web, db)
    cid = working(db, monkeypatch, user)
    client = db.get(Client, cid)
    make_published(db, client, "Вышла раньше", now())  # срез «до» уже не требуется
    pubs = []
    for i, mode in enumerate(("auto", "manual")):
        article = make_article(db, client, "Готова %d" % i, status="approved", approved=True)
        pubs.append(Publication(client_id=cid, article_id=article.id, channel="site", status="pending", mode=mode,
                                idempotency_key="k%d" % i))
    db.add_all(pubs)
    db.commit()
    row = lambda: (lambda r: (r["group"], r["next"]["code"], r["next"].get("reason")))(by_id(web)[str(cid)])  # noqa: E731
    monkeypatch.setattr(so.pc, "publisher_state", lambda _db: "off")
    assert row() == ("act", "manual_ready", None)
    make_article(db, client, "Без строки", status="approved")
    db.commit()
    assert row() == ("act", "manual_ready", None)
    pubs[1].mode = "auto"
    db.commit()
    assert row() == ("act", "queue_stopped", "no_publication")
    for pub in pubs:
        pub.mode = "manual"
    db.query(so.client_progress.Article).filter_by(title="Без строки").delete()
    db.commit()
    monkeypatch.setattr(so.client_progress.site_baseline, "publish_gate", lambda *_: "baseline_missing")
    # взятой до переезда статье срез снимет выдача текста (Issue #401), без чисел его снимает человек
    for plan, want in (("seal", "manual_ready"), ("start", "manual_ready"), ("manual", "queue_stopped")):
        monkeypatch.setattr(so.client_progress.site_baseline, "manual_state", lambda *_, p=plan: p)
        assert row() == ("act", want, None if want == "manual_ready" else "baseline_missing")
    monkeypatch.setattr(so.client_progress.site_baseline, "auto_plan", lambda *_: ("wait", {}))
    pubs[0].mode = "auto"  # рядом статья публикатора: причина взятой не теряется, пока он сам не снимет срез
    db.commit()
    assert row() == ("act", "queue_stopped", "baseline_missing")  # ждет чисел для среза
    monkeypatch.setattr(so.client_progress.site_baseline, "auto_plan", lambda *_: ("seal", {}))
    assert row() == ("act", "queue_stopped", "baseline_missing")
    monkeypatch.setattr(so.pc, "publisher_state", lambda _db: "on")
    assert row() == ("run", "queued", None)
    monkeypatch.setattr(so.client_progress.restore_guard, "held_readonly", lambda _db: True)
    assert row() == ("run", "queue_stopped", "restore_hold")


def test_plan_that_waits_for_the_owner(web, db, monkeypatch):
    """1320-Д3: владелец сам согласует планы, без него новых статей не будет."""
    user, _ = me(web, db)
    cid = working(db, monkeypatch, user)
    row = lambda: (lambda r: (r["group"], r["next"]))(by_id(web)[str(cid)])  # noqa: E731
    seen = []
    monkeypatch.setattr(so.strategy_service, "awaits_approval", lambda _db, c: seen.append(c) or c == cid)
    assert row() == ("act", {"code": "approve_plan", "who": "me"}) and seen == [cid]
    make_article(db, db.get(Client, cid), "Стоит", status="approved")
    monkeypatch.setattr(so.pc, "publisher_state", lambda _db: "on")
    db.commit()
    assert row()[1]["code"] == "queue_stopped"  # готовая статья, которая стоит, важнее


def test_joined_client_reviews_and_the_employee_waits(web, db, monkeypatch):
    """Issue #1671: клиент вошел в кабинет сотрудника. Статьи согласует он, остальное по сайту ведет сотрудник."""
    user, _ = me(web, db)
    boss = AppUser(platform_role="admin", display_name="Ольга", yandex_login="boss-of-site", yandex_uid="9009")
    db.add(boss)
    db.flush()
    cid = working(db, monkeypatch, boss.id)
    db.query(Membership).filter(Membership.client_id == cid, Membership.user_id != boss.id).delete()  # владелец из make
    join(db, user, cid, "member")
    make_article(db, db.get(Client, cid), "Ждет", status="in_review")
    db.commit()
    waits = lambda: so.build(db, db.get(AppUser, boss.id))[0]  # noqa: E731
    step = lambda: (lambda r: (r["group"], r["next"]["code"], r["next"]["who"]))(by_id(web)[str(cid)])  # noqa: E731
    row = waits()
    assert (row["group"], row["next"]["code"], row["next"]["who"]) == ("wait", "review_articles", "seat")
    assert row["gaps"] == []
    assert step() == ("act", "review_articles", "me") and "gaps" not in by_id(web)[str(cid)]

    monkeypatch.setattr(so.strategy_service, "awaits_approval", lambda _db, c: c == cid)
    assert waits()["next"] == {"code": "approve_plan", "who": "me"}  # план согласует сотрудник, он важнее ожидания
    assert step() == ("act", "review_articles", "me")
    db.query(so.client_progress.Article).filter_by(client_id=cid).update({"status": "rejected"})
    db.commit()
    assert step() == ("run", "managed", "team")  # чужие дела клиенту не поручаем

    with monkeypatch.context() as held:
        held.setattr(so, "_holds", lambda _db, clients: dict.fromkeys(clients, "site_off"))
        assert (step(), waits()["next"]) == (("stopped", "site_off", "team"), {"code": "site_off", "who": "me"})

    db.get(AppUser, user).disabled_at = now()  # отключенный не согласует: дело снова у сотрудника
    db.query(so.client_progress.Article).filter_by(client_id=cid).update({"status": "in_review"})
    db.commit()
    monkeypatch.setattr(so.strategy_service, "awaits_approval", lambda *_: False)
    row = waits()
    assert (row["group"], row["next"]) == ("act", {"code": "review_articles", "who": "me", "count": 1})


def test_no_access_when_paid_work_is_enforced(web, db, monkeypatch):
    """1320-Д2: допуск включен, оплаты нет. Причину сводка не называет."""
    user, _ = me(web, db)
    cid = working(db, monkeypatch, user)
    db.add(ServicePackage(client_id=cid, kind="paid", plan_title="Старт", articles_per_month=4, term_months=1,
                          started_on=sp.today(), price_minor=990000))
    db.commit()
    code = lambda: by_id(web)[str(cid)]["next"]["code"]  # noqa: E731
    assert code() == "preparing"
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    assert code() == "no_access"
    make_article(db, db.get(Client, cid), "На согласовании", status="in_review")
    db.commit()
    assert code() == "no_access"  # 1323-Д1: согласовать сервер не даст
    monkeypatch.setattr(so.work_access, "project_state", lambda *_: "finishing")
    assert code() == "review_articles"  # остаток оплаченного пакета согласуют и выпускают
    monkeypatch.setattr(so.work_access, "project_state", lambda *_: "scheduled")
    assert by_id(web)[str(cid)]["next"] == {"code": "starts", "who": "none", "date": LONG["started_on"]}


def test_nothing_is_offered_before_the_package_starts(web, db, monkeypatch):
    """1323-Д7: «готовим первые статьи» и согласование плана до начала оплаченного пакета тоже рано."""
    user, _ = me(web, db)
    cid = working(db, monkeypatch, user)
    monkeypatch.setattr(so.strategy_service, "awaits_approval", lambda *_: True)
    code = lambda: by_id(web)[str(cid)]["next"]["code"]  # noqa: E731
    assert code() == "approve_plan"
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    monkeypatch.setattr(so.work_access, "project_state", lambda *_: "scheduled")
    assert code() == "starts"


def test_member_is_told_about_the_stop_without_the_reason(web, db, monkeypatch):
    """1323-Д1, решения 1079 и 1084: участнику только остановка, владельцу еще и закончившийся тариф."""
    user, _ = me(web, db)
    cid = working(db, monkeypatch, user, role="client")
    member = db.scalar(select(Membership).where(Membership.client_id == cid, Membership.user_id == user))
    code = lambda: by_id(web)[str(cid)]["next"]["code"]  # noqa: E731
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    for plan in ({}, {cid: {**LONG, "ends_on": "2026-01-02", "days_left": -300}}):
        monkeypatch.setattr(so.client_overview, "plans", lambda _db, ids, p=plan: p)
        member.role = "owner"
        db.commit()
        assert code() == ("package_ended" if plan else "no_package")
        member.role = "member"
        db.commit()
        assert code() == "no_access"
        assert by_id(web)[str(cid)]["package"] is None
        db.get(AppUser, user).platform_role = "admin"  # 1323-Д8: сотруднику причину называем и без владения
        db.commit()
        assert code() == ("package_ended" if plan else "no_package")
        db.get(AppUser, user).platform_role = "client"
        db.commit()


def test_member_does_not_see_the_start_date(web, db, monkeypatch):
    """1323-Д6: пакет оплачен, но не начался. Участнику без даты, владельцу с датой."""
    user, _ = me(web, db)
    cid = working(db, monkeypatch, user, role="client")
    make_article(db, db.get(Client, cid), "На согласовании", status="in_review")
    member = db.scalar(select(Membership).where(Membership.client_id == cid, Membership.user_id == user))
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    monkeypatch.setattr(so.work_access, "project_state", lambda *_: "scheduled")
    row = lambda: by_id(web)[str(cid)]  # noqa: E731
    member.role = "owner"
    db.commit()
    assert row()["next"]["code"] == "starts" and row()["package"]["started_on"] == LONG["started_on"]
    member.role = "member"
    db.commit()
    assert row()["next"] == {"code": "no_access", "who": "team"} and row()["package"] is None
    monkeypatch.setattr(so.work_access, "project_state", lambda *_: "enabled")
    assert row()["next"]["code"] == "review_articles" and row()["package"] is not None


def test_link_state_separates_created_from_opened(web, db):
    """№1206: пока клиент не входил, мы знаем только, что ссылка создана, и не пишем «отправлена»."""
    user, _ = me(web, db)
    db.get(AppUser, user).platform_role = "admin"
    late, p = now() - timedelta(minutes=1), access_invite_provider
    cases = {"pending": {}, "opened": {"google": ("waiting", None)}, "waiting": {"yandex": ("waiting", None)},
             "expired": {"yandex": ("waiting", late)}}
    ids = {}
    for want, steps in cases.items():
        cid = ids[want] = make(db, url=f"https://{want}.example.test")
        join(db, user, cid, "member")
        link(db, cid, want + ".example.test")
        invite = db.scalar(select(access_invite.c.id).where(access_invite.c.client_id == cid))
        for provider, (status, until) in steps.items():
            db.execute(insert(p).values(invite_id=invite, client_id=cid, provider=provider, status=status,
                                        state_expires_at=until))
    db.commit()
    got = by_id(web)
    for want, cid in ids.items():
        assert got[str(cid)]["next"] == {"code": "wait_access", "who": "client", "reason": want}


def test_link_older_than_the_disconnect_is_not_waited_for(web, db):
    """Яндекс отключили после выпуска ссылки: по ней он не вернется, сотруднику нужна новая."""
    user, _ = me(web, db)
    db.get(AppUser, user).platform_role = "admin"
    cid = make(db, yandex="revoked", url="https://cut.example.test")
    join(db, user, cid, "member")
    link(db, cid, "cut.example.test", "waiting")
    for shift, code in ((timedelta(days=-4), "wait_access"), (timedelta(0), "ask_access")):
        db.execute(update(Connection).where(Connection.client_id == cid).values(revoked_at=now() + shift))
        db.commit()
        assert by_id(web)[str(cid)]["next"]["code"] == code


def test_client_connects_yandex_himself_even_with_a_link(web, db):
    user, _ = me(web, db)
    cid = make(db, url="https://asked.example.test")
    join(db, user, cid)
    link(db, cid, "asked.example.test", "waiting")
    assert by_id(web)[str(cid)]["next"] == {"code": "ask_access", "who": "me"}
    db.get(AppUser, user).platform_role = "admin"
    db.commit()
    assert by_id(web)[str(cid)]["next"]["code"] == "wait_access"


def test_unreadable_site_address_does_not_break_the_list(web, db):
    user, _ = me(web, db)
    db.get(AppUser, user).platform_role = "admin"
    cid = make(db, url="https://[")
    join(db, user, cid)
    link(db, cid, "asked.example.test", "waiting")
    assert by_id(web)[str(cid)]["next"]["code"] == "ask_access"


def test_query_count_does_not_grow(web, db):
    user, _ = me(web, db)

    def add(n):
        for i in range(n):
            url = f"https://q{n}-{i}.example.test"
            cid = make(db, yandex="active", url=url, engine="tilda", blog_place="subdomain")
            join(db, user, cid)
            db.add(ClientBlog(client_id=cid, host=f"blog.q{n}-{i}.example.test", verify_token="t", enabled=True))
        db.commit()

    def queries():
        seen = []
        engine = db.get_bind()
        hook = lambda *a: seen.append(a[2])  # noqa: E731
        event.listen(engine, "before_cursor_execute", hook)
        try:
            assert so.build(db, db.get(AppUser, user))
        finally:
            event.remove(engine, "before_cursor_execute", hook)
        return len(seen)

    add(2)
    few = queries()
    add(20)
    assert queries() == few
    assert db.scalar(select(Client.id).limit(1)) and db.scalar(select(Site.id).limit(1))


def test_one_site_is_the_same_row(web, db):
    """«Обзор» и «Подключения» берут ту же строку, что «Мои сайты». Чужой сайт не отдается."""
    user, own = me(web, db)
    cid = make(db, yandex="active", url="https://one.example.test")
    join(db, user, cid, "member")
    foreign = make(db, url="https://foreign.example.test")
    db.commit()
    for pid in (own, str(cid)):
        assert web.get(f"/api/projects/{pid}/overview").json()["sites"] == [by_id(web)[pid]]
    assert web.get(f"/api/projects/{foreign}/overview").status_code == 404


def test_blog_waits_for_domain_record(web, db, monkeypatch):
    """Блог заведен, нет записи домена: причину называем, а «некуда публиковать» остается только без блога."""
    user, _ = me(web, db)
    ids = {}
    for name, blog in (("dns", {}), ("ready", {"verified_at": now()}), ("none", None)):
        cid = ids[name] = make(db, yandex="active", metrika_counter_id="11",
                               webmaster_host_id=f"https:{name}.example.test:443",
                               url=f"https://{name}.example.test", engine="tilda", blog_place="subdomain")
        join(db, user, cid)
        rec(db, cid, "goals", {"visits": 5})
        if blog is not None:
            db.add(ClientBlog(client_id=cid, host=f"blog.{name}.example.test", verify_token=name, enabled=True, **blog))
    db.commit()

    def rows():
        r = web.get("/api/projects/overview")
        assert r.status_code == 200, r.text
        return {s["id"]: s["next"] for s in r.json()["sites"]}

    got = rows()
    assert got[str(ids["dns"])] == {"code": "publish_action_required", "who": "me", "reason": "dns_pending"}
    assert got[str(ids["none"])] == {"code": "publish_action_required", "who": "me"}
    assert got[str(ids["ready"])]["code"] != "publish_action_required"
    # статус одного сайта не прочитался: остальные строки на месте
    real = pc.status

    def broken(session, cid, *rest):
        if cid == ids["none"]:
            raise RuntimeError("сбой")
        return real(session, cid, *rest)

    monkeypatch.setattr(pc, "status", broken)
    assert rows()[str(ids["dns"])]["reason"] == "dns_pending"


def test_requires_login(web):
    assert web.get("/api/projects/overview").status_code == 401


def test_web_names_every_code():
    """У каждого следующего действия есть текст в кабинете: иначе человек увидит «Нет данных о следующем шаге»."""
    root = Path(__file__).resolve().parents[2]
    source = (root / "app/echo_api/sites_overview.py").read_text(encoding="utf-8")
    codes = set(re.findall(r'step\((?:ours|"\w+"), "(\w+[a-z])", ', source))
    codes |= set(re.findall(r'"code": "(\w+)"', source)) | {"scheduled", "starts", "no_package", "package_ended",
                                                               "no_access"}
    codes |= {*so._SYSTEM, *service_hold.REASONS, "ask_access", "ask_access_again", "fix_metrika", "fix_webmaster",
              "pick_counter", "pick_host", "publish_action_required", "publish_error", "fill_company", "fix_company",
              "approve_brief", "confirm_company", "complete_company"}
    assert "review_articles" in codes and "site_off" in codes
    web = (root / "web/src/screens/siteNext.ts").read_text(encoding="utf-8")
    assert len(codes) > 25
    assert not {c for c in codes if f"    {c}: () =>" not in web}
