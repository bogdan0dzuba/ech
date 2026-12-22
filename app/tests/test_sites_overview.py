"""Сводка «Мои сайты» (Issue #1316): следующее действие, состояния сервисов, изоляция и постоянное число запросов."""
import re
import uuid
from collections import Counter
from datetime import timedelta
from pathlib import Path

import pytest
from helpers import sign_in
from sqlalchemy import event, insert, select
from test_client_stage import make, rec

from echo_api import service_hold
from echo_api import service_package as sp
from echo_api import sites_overview as so
from echo_api.models import (
    AppUser,
    Brief,
    Client,
    Membership,
    ServicePackage,
    Site,
    TgChannel,
    access_invite,
    access_invite_provider,
    now,
)

NONE = {"code": "none", "who": "none"}


def facts(**over):
    """Сайт, у которого все готово: каждый тест портит одно."""
    counts = {"articles": Counter(over.pop("articles", {"approved": 1})), "pubs": Counter(over.pop("pubs", {})),
              "needs_human": over.pop("human", 0), "page_wait": 0}
    return {"hold": None, "has_site": True, "counts": counts, "link": None, "analytics": NONE, "publish": "connected",
            "paused": None, "brief": None, "no_package": False, **over}


YANDEX = {"code": "connect_yandex", "who": "client"}
AGAIN = {"code": "reconnect_metrika", "who": "client", "reason": "refresh_rejected"}


@pytest.mark.parametrize(("over", "group", "code", "who"), [
    ({}, "run", "ok", "none"),
    ({"hold": "site_off", "has_site": False}, "stopped", "site_off", "me"),
    ({"hold": "suspended"}, "stopped", "suspended", "team"),
    ({"has_site": False, "analytics": {"code": "add_site", "who": "client"}}, "act", "add_site", "me"),
    ({"pubs": {"failed": 1}, "analytics": YANDEX}, "act", "publish_problem", "team"),
    ({"pubs": {"unknown": 1}}, "act", "publish_problem", "team"),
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
    ({"paused": "client", "publish": "error"}, "stopped", "paused", "me"),
    ({"paused": "admin"}, "stopped", "paused", "team"),
    ({"publish": "action_required", "brief": "fill_company"}, "act", "publish_action_required", "me"),
    ({"publish": "error"}, "act", "publish_error", "me"),
    ({"brief": "approve_brief", "no_package": True}, "act", "approve_brief", "me"),
    ({"no_package": True}, "act", "no_package", "team"),
    ({"articles": {"in_review": 2, "approved": 1}, "publish": "developer_pending"}, "act", "review_articles", "me"),
    ({"publish": "developer_pending"}, "wait", "wait_helper", "client"),
    ({"publish": "team_pending"}, "run", "publish_team_pending", "team"),
    ({"analytics": {"code": "check_counter", "who": "client"}}, "act", "check_counter", "me"),
    ({"analytics": {"code": "wait_first_data", "who": "team"}}, "run", "wait_first_data", "system"),
    ({"articles": {}}, "run", "preparing", "system"),
    ({"publish": None}, "run", "ok", "none"),  # статус публикации не прочитался: действия не выдумываем
    ({"analytics": {"code": "fix_google", "who": "client"}}, "run", "ok", "none"),  # Google необязателен
])
def test_next_step(over, group, code, who):
    got, step = so._next(facts(**over), True)
    assert (got, step["code"], step["who"]) == (group, code, who)


def test_team_step_is_not_clients_action():
    for over in ({"pubs": {"failed": 1}}, {"no_package": True}):
        assert so._next(facts(**over), False)[0] == "run"
    assert so._next(facts(articles={"in_review": 3}), False)[1]["count"] == 3


@pytest.mark.parametrize(("states", "want"), [
    (("off", "off"), "off"), (("ok", "off"), "on"), (("ok", "stale"), "on"), (("no_visits", "ok"), "on"),
    (("ok", "reauth"), "act"), (("problem", "waiting"), "act"), (("waiting", "ok"), "wait"), (("ok", "error"), "wait"),
    (("todo", "off"), "wait"),
])
def test_source_state(states, want):
    assert so._source(list(states)) == want


@pytest.mark.parametrize(("gsc", "ga4", "want"), [
    ("ok", "todo", "on"), ("todo", "todo", "wait"), ("off", "off", "off"), ("todo", "off", "wait"),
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
    foreign = make(db, yandex="active")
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
    assert row["services"] == {"yandex": "wait", "google": "act", "site": "off", "telegram": "on", "vk": "off"}
    assert row["next"]["code"] == "pick_host" and row["articles"] == {"published": 0, "in_review": 0, "ready": 0}
    assert got[str(asked)]["group"] == "wait" and got[str(asked)]["next"] == {"code": "wait_access", "who": "client"}
    # ни адреса доступа, ни имен ресурсов в ответе нет
    assert set(row) == {"id", "group", "next", "services", "articles"}


@pytest.mark.parametrize("case", [
    {"domain": "other.example.test", "status": "waiting"},
    {"domain": "asked.example.test", "status": "waiting", "expires": -timedelta(hours=1)},
    {"domain": "asked.example.test", "status": "waiting", "revoked": True},
    {"domain": "asked.example.test", "status": "failed"},
])
def test_dead_link_is_not_waiting(web, db, case):
    user, _ = me(web, db)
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
    monkeypatch.setattr(so.pc, "states", lambda _db, ids: dict.fromkeys(ids, "connected"))
    monkeypatch.setattr(so.stage_mod, "next_action", lambda *_: NONE)
    step = lambda: by_id(web)[str(cid)]["next"]["code"]  # noqa: E731
    assert step() == "fill_company"
    row = Brief(client_id=cid, data={k: "Окна и двери" for k in so.brief_mod.REQUIRED})
    db.add(row)
    db.commit()
    assert step() == "approve_brief"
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
    assert step() == "no_package"


def test_query_count_does_not_grow(web, db):
    user, _ = me(web, db)

    def add(n):
        for _ in range(n):
            join(db, user, make(db, yandex="active"))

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


def test_requires_login(web):
    assert web.get("/api/projects/overview").status_code == 401


def test_web_names_every_code():
    """У каждого следующего действия есть текст в кабинете: иначе человек увидит «Нет данных о следующем шаге»."""
    root = Path(__file__).resolve().parents[2]
    source = (root / "app/echo_api/sites_overview.py").read_text(encoding="utf-8")
    codes = set(re.findall(r'step\((?:ours|"\w+"), "(\w+[a-z])", ', source))
    codes |= {*so._SYSTEM, *service_hold.REASONS, "ask_access", "ask_access_again", "fix_metrika", "fix_webmaster",
              "pick_counter", "pick_host", "publish_action_required", "publish_error", "fill_company", "fix_company",
              "approve_brief"}
    assert "review_articles" in codes and "site_off" in codes
    web = (root / "web/src/screens/siteNext.ts").read_text(encoding="utf-8")
    assert len(codes) > 25
    assert not {c for c in codes if f"    {c}: () =>" not in web}
