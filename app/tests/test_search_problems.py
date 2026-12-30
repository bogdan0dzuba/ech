"""Причины, по которым страниц нет в поиске (echo_api.search_problems), и проверка страниц, включенная всем."""
import uuid
from collections import Counter
from datetime import timedelta

import pytest
from sqlalchemy import event, func, select, text, update
from test_google_metrics import genv, ggw  # noqa: F401  (фикстуры)
from test_page_watch import SITE, UNKNOWN, Api, H, cid, go, neighbour, paths, row, site_of  # noqa: F401

from echo_api import alerts, page_watch_gate, wm_texts
from echo_api import connections as conns
from echo_api import page_watch as pw
from echo_api import search_problems as sp
from echo_api import token_health as th
from echo_api.config import get_settings
from echo_api.database import session_factory
from echo_api.models import (
    AuditLog,
    Client,
    Connection,
    PageMergeBatch,
    PageMergeItem,
    PageWatch,
    PageWatchPage,
    SearchProblem,
    Site,
    SiteEdit,
    WmSnapshot,
    now,
)

HOST = "https:example.ru:443"
NOINDEX = {"verdict": "NEUTRAL", "coverage": "Excluded by \u2018noindex\u2019 tag"}
NOT_FOUND = {"verdict": "FAIL", "coverage": "Not found (404)"}


class Box:
    def __init__(self, ok=True):
        self.sent, self.ok = [], ok

    def __call__(self, message):
        self.sent.append(message)
        return self.ok


def known(db, client_id):
    db.expire_all()
    return {(r.engine, r.code): r for r in db.scalars(select(SearchProblem).where(
        SearchProblem.client_id == client_id))}


def opened(db, client_id):
    return {k: r.pages for k, r in known(db, client_id).items() if r.resolved_at is None}


def snap(db, client_id, kind, items, at=None, truncated=False, host=HOST):
    at = at or now()
    old = db.scalar(select(WmSnapshot).where(WmSnapshot.client_id == client_id, WmSnapshot.kind == kind))
    if old is not None:
        db.delete(old)
        db.flush()
    db.add(WmSnapshot(client_id=client_id, host_id=host, kind=kind, attempted_at=at, fetched_at=at, status="ok",
                      truncated=truncated, items=items))
    db.commit()


def problem(code, severity="CRITICAL", state="PRESENT"):
    return {"code": code, "severity": severity, "state": state, "last_state_update": None}


def out(path, why, days=1, event="REMOVED_FROM_SEARCH"):
    return {"url": SITE + path, "event": event, "excluded_url_status": why,
            "event_date": (now() - timedelta(days=days)).isoformat()}


def scan(box=None, at=None, chat=True):
    return sp.run(session_factory(), notify=box or Box(), at=at, ready=lambda: chat)


@pytest.fixture
def own(cid, db):  # noqa: F811
    """Свой проект: в сообщении команде причину Google называем."""
    db.execute(update(Client).where(Client.id == cid).values(internal=True, slug="svoi"))
    db.execute(update(Site).where(Site.client_id == cid).values(webmaster_host_id=HOST))
    db.commit()
    return cid


# ---------- проверка включена всем ----------

def test_check_turns_on_by_itself_and_never_overrides_the_person(cid, web, db, ggw):  # noqa: F811
    db.delete(db.get(PageWatch, cid))
    db.commit()
    assert web.get("/api/site/page-watch").json()["starts_itself"] is True
    assert pw.turn_on(session_factory()) == Counter(turned_on=1)
    r = row(db, cid)
    assert (r.enabled, r.hold_new, r.updated_by) == (True, False, None)
    assert db.scalar(select(AuditLog.actor_role).where(AuditLog.action == "page_watch.auto_on")) == "system"
    assert web.get("/api/site/page-watch").json()["starts_itself"] is False
    assert pw.turn_on(session_factory()) == Counter()

    body = web.put("/api/site/page-watch/settings", headers=H, json={"enabled": False, "hold_new": False}).json()
    assert (body["enabled"], body["starts_itself"]) == (False, False)
    assert pw.turn_on(session_factory()) == Counter() and row(db, cid).enabled is False
    web.put("/api/site/page-watch/settings", headers=H, json={"enabled": True, "hold_new": False})
    assert pw.off_by_hand(db, cid) is False


def test_lifting_the_ban_after_disconnect_is_not_switching_the_check_off(cid, web, db, ggw):  # noqa: F811
    chosen = db.scalar(select(Site.gsc_site_url).where(Site.client_id == cid))
    scopes = db.scalar(select(Connection.scopes).where(Connection.client_id == cid, Connection.provider == "google"))
    conns.revoke(db, cid, provider=conns.GOOGLE)
    web.put("/api/site/page-watch/settings", headers=H, json={"hold_new": False})
    assert pw.turn_on(session_factory()) == Counter()  # Google отключен
    db.execute(update(Connection).where(Connection.provider == "google").values(status="active", scopes=scopes))
    db.execute(update(Site).where(Site.client_id == cid).values(gsc_site_url=chosen))
    db.commit()
    assert pw.turn_on(session_factory()) == Counter(turned_on=1)


@pytest.mark.parametrize("change", [{"status": "needs_action"}, {"scopes": []}])
def test_check_waits_for_working_google(cid, db, change):  # noqa: F811
    db.execute(update(PageWatch).values(enabled=False))
    db.execute(update(Connection).where(Connection.provider == "google").values(**change))
    db.commit()
    assert pw.turn_on(session_factory()) == Counter() and row(db, cid).enabled is False


@pytest.mark.parametrize("held", [{"status": "suspended"}, {"status": "closed"}, {"site_off_at": now()}])
def test_stopped_client_is_not_turned_on(cid, web, db, held):  # noqa: F811
    db.execute(update(PageWatch).values(enabled=False))
    db.execute(update(Client).where(Client.id == cid).values(**held))
    db.commit()
    assert pw.turn_on(session_factory()) == Counter()
    assert pw.view(db, cid)["starts_itself"] is False


def test_broken_client_does_not_stop_others(cid, db, monkeypatch):  # noqa: F811
    db.execute(update(PageWatch).values(enabled=False))
    db.commit()

    def broken(*a):
        raise RuntimeError
    monkeypatch.setattr(pw, "_turn_on", broken)
    counts = pw.turn_on(session_factory())
    assert counts == Counter(client_failed=1) and pw.failed(counts)


def test_daily_pass_turns_the_check_on_and_collects(cid, db, ggw, monkeypatch):  # noqa: F811
    db.execute(update(PageWatch).values(enabled=False, hold_new=False))
    db.commit()
    asked = []
    monkeypatch.setattr(pw, "collect_one", lambda f, c, *a, **k: asked.append(c) or Counter(ok=1))
    assert pw.run(session_factory(), ggw, Api()) == Counter(turned_on=1, ok=1) and asked == [cid]


def test_only_a_persons_switch_off_counts(cid, db):  # noqa: F811
    """Третье поле off: человек сказал «выключить»; None это запись прежнего релиза, поля в ней нет."""
    on, auto = ("page_watch.settings", True, False), ("page_watch.auto_on", None, None)
    off, lifted, old = (("page_watch.settings", False, x) for x in (True, False, None))

    def after(*said):
        db.execute(text("DELETE FROM audit_log"))
        for action, enabled, off in said:
            detail = {} if enabled is None else {"enabled": enabled} | ({} if off is None else {"off": off})
            db.add(AuditLog(client_id=cid, actor_role="client", action=action, detail=detail))
            db.flush()
        return pw.off_by_hand(db, cid)

    for said in ([off], [on, off], [off, lifted], [on, old], [on, old, lifted], [auto, old]):
        assert after(*said) is True, said
    for said in ([], [old], [lifted], [on, lifted], [off, on], [old, on], [auto, lifted]):
        assert after(*said) is False, said


def test_person_may_refuse_before_the_first_pass(cid, web, db):  # noqa: F811
    db.execute(update(PageWatch).values(enabled=False, hold_new=True))
    db.commit()
    web.put("/api/site/page-watch/settings", headers=H, json={"hold_new": False})  # снял запрет
    assert web.get("/api/site/page-watch").json()["starts_itself"] is True
    web.put("/api/site/page-watch/settings", headers=H, json={"enabled": False, "hold_new": False})
    assert web.get("/api/site/page-watch").json()["starts_itself"] is False
    assert pw.turn_on(session_factory()) == Counter()


# ---------- причины Google ----------

def test_google_reasons_open_grow_and_close(cid, web, db, ggw):  # noqa: F811
    site = site_of(*paths(10))
    go(cid, ggw, Api({"/p01/": NOINDEX, "/p02/": NOT_FOUND, "/p03/": NOT_FOUND}), site)
    assert opened(db, cid) == {("google", "noindex"): 1, ("google", "not_found"): 2}
    first = known(db, cid)["google", "not_found"].first_seen
    assert [(p["engine"], p["code"], p["pages"]) for p in web.get("/api/site/page-watch").json()["problems"]] == [
        ("google", "not_found", 2), ("google", "noindex", 1)]

    db.execute(text("UPDATE page_watch_page SET inspected_at = inspected_at - interval '1 day'"))
    db.commit()
    go(cid, ggw, Api({"/p01/": NOINDEX}), site)
    assert opened(db, cid) == {("google", "noindex"): 1}
    gone = known(db, cid)["google", "not_found"]
    assert gone.resolved_at is not None and gone.first_seen == first
    assert len(web.get("/api/site/page-watch").json()["problems"]) == 1


def test_silent_google_closes_nothing(cid, db, ggw):  # noqa: F811
    site = site_of(*paths(10))
    go(cid, ggw, Api({"/p01/": NOT_FOUND}), site)
    db.execute(text("UPDATE page_watch_page SET inspected_at = inspected_at - interval '8 days'"))
    db.commit()
    go(cid, ggw, Api({"/p01/": pw.ga.ApiError("unavailable", 503)}), site)
    assert opened(db, cid) == {("google", "not_found"): 1}


def test_disconnect_and_other_property_erase_google_reasons_only(cid, db, ggw):  # noqa: F811
    other = neighbour(db)
    db.add(SearchProblem(client_id=other, engine="google", code="noindex", subject="x", pages=1, first_seen=now(),
                         last_seen=now()))
    db.add(SearchProblem(client_id=cid, engine="yandex", code="SOFT_404", subject=HOST, first_seen=now(),
                         last_seen=now()))
    db.commit()
    go(cid, ggw, Api({"/p01/": NOT_FOUND}), site_of(*paths(10)))
    conns.revoke(db, cid, provider=conns.GOOGLE)
    assert set(known(db, cid)) == {("yandex", "SOFT_404")} and set(known(db, other)) == {("google", "noindex")}


# ---------- причины Яндекса ----------

def test_yandex_site_problems_follow_the_snapshot(own, web, db):
    snap(db, own, "diagnostics", {"problems": [
        problem("SLOW_AVG_RESPONSE_TIME"), problem("SOFT_404", "POSSIBLE_PROBLEM"),
        problem("NO_REGIONS", "RECOMMENDATION"), problem("FAVICON_ERROR", "POSSIBLE_PROBLEM"),
        problem("DNS_ERROR", "FATAL", "ABSENT"), problem("DUPLICATE_PAGES", state="UNDEFINED")], "bad_codes": 0})
    scan()
    assert opened(db, own) == {("yandex", "SLOW_AVG_RESPONSE_TIME"): None, ("yandex", "SOFT_404"): None}
    shown = web.get("/api/site/page-watch").json()["problems"]
    assert [p["title"] for p in shown] == ["Сайт отвечает медленно", "Несуществующие страницы отвечают как обычные"]

    snap(db, own, "diagnostics", {"problems": [problem("SOFT_404", state=None), problem("SLOW_AVG_RESPONSE_TIME",
                                                                                        state="ABSENT")]})
    scan()
    assert set(opened(db, own)) == {("yandex", "SOFT_404")}  # Яндекс не знает: не закрываем


@pytest.mark.parametrize("kw, items", [
    ({"at": now() - timedelta(days=4)}, {"problems": [], "bad_codes": 0}),  # снимок старый
    ({}, {"problems": [], "bad_codes": 1}),  # часть кодов не разобрали
])
def test_unproven_absence_closes_nothing(own, db, kw, items):
    snap(db, own, "diagnostics", {"problems": [problem("SOFT_404")]})
    scan()
    snap(db, own, "diagnostics", items, **kw)
    scan()
    assert set(opened(db, own)) == {("yandex", "SOFT_404")}


def test_yandex_removed_pages(own, db):
    snap(db, own, "events", {"rows": [
        out("/a/", "LOW_QUALITY"), out("/b/", "LOW_QUALITY", 80), out("/c/", None),
        out("/old/", "LOW_QUALITY", 91), out("/moved/", "REDIRECT_NOTSEARCHABLE"), out("/copy/", "NOT_CANONICAL"),
        out("/back/", "HTTP_ERROR", 5), out("/back", None, 2, "APPEARED_IN_SEARCH"),
        out("/hidden/", "NO_INDEX")]})
    scan()
    assert opened(db, own) == {("yandex", "removed:LOW_QUALITY"): 2, ("yandex", "removed:OTHER"): 1,
                               ("yandex", "removed:NO_INDEX"): 1}
    snap(db, own, "events", {"rows": [out("/a/", "LOW_QUALITY")]}, truncated=True)
    scan()
    assert ("yandex", "removed:OTHER") in opened(db, own)
    snap(db, own, "events", {"rows": [out("/a/", "LOW_QUALITY")]})
    scan()
    assert opened(db, own) == {("yandex", "removed:LOW_QUALITY"): 1}


def removed_by_us(db, client_id, path, merged=True):
    site_id = db.scalar(select(Site.id).where(Site.client_id == client_id))
    batch = PageMergeBatch(client_id=client_id, site_id=site_id, repo="a/b", mark="m", status="verified",
                           merged_at=now() if merged else None)
    db.add(batch)
    db.flush()
    db.add(PageMergeItem(client_id=client_id, site_id=site_id, batch_id=batch.id, url=SITE + path, slug="ours",
                         repo="a/b", path="ours.md", blob="0" * 40, title="Наша", info={}, preview_sha="0" * 64,
                         status="verified", expires_at=now()))
    db.commit()


def test_pages_we_removed_ourselves_are_not_a_problem(own, db):
    removed_by_us(db, own, "/ours/")
    removed_by_us(db, own, "/theirs/", merged=False)  # запрос не слит: страницу убрали не мы
    snap(db, own, "events", {"rows": [out("/ours", "HTTP_ERROR"), out("/theirs/", "HTTP_ERROR")]})
    scan()
    assert opened(db, own) == {("yandex", "removed:HTTP_ERROR"): 1}


def test_old_wordpress_posts_we_retired_are_not_a_problem(own, db):
    site_id = db.scalar(select(Site.id).where(Site.client_id == own))
    states = {"/trash/": "verified", "/back/": "rolled_back", "/asked/": "proposed"}
    for i, (path, status) in enumerate(states.items()):
        db.add(SiteEdit(client_id=own, site_id=site_id, post_id=i + 1, post_url=SITE + path, field="trash",
                        before_value="Было", after_value="", before_modified="", before_sha="0" * 64, retire={},
                        status=status, expires_at=now()))
    db.commit()
    snap(db, own, "events", {"rows": [out(path, "HTTP_ERROR") for path in states]})
    scan()
    assert opened(db, own) == {("yandex", "removed:HTTP_ERROR"): 2}  # вернули или еще не убрали: это беда сайта


def test_other_webmaster_site_starts_over(own, web, db):
    snap(db, own, "diagnostics", {"problems": [problem("SOFT_404")]})
    scan()
    db.execute(update(Site).where(Site.client_id == own).values(webmaster_host_id="https:new.ru:443"))
    db.commit()
    assert web.get("/api/site/page-watch").json()["problems"] == []
    db.execute(update(Site).where(Site.client_id == own).values(webmaster_host_id=None))
    db.commit()
    scan()
    assert known(db, own) == {}


# ---------- сообщение команде ----------

def test_one_message_per_reason_and_again_when_it_grows_or_returns(own, db):
    box = Box()
    snap(db, own, "events", {"rows": [out("/a%d/" % i, "LOW_QUALITY") for i in range(3)]})
    assert scan(box)["sent"] == 1 and scan(box)["sent"] == 0
    assert len(box.sent) == 1 and "- Яндекс: Страница исключена алгоритмом, страниц 3. Переделать" in box.sent[0]
    snap(db, own, "events", {"rows": [out("/a%d/" % i, "LOW_QUALITY") for i in range(12)]})
    assert scan(box)["sent"] == 0  # выросло меньше чем на 10
    snap(db, own, "events", {"rows": [out("/a%d/" % i, "LOW_QUALITY") for i in range(13)]})
    assert scan(box)["sent"] == 1

    full = {"rows": [out("/a%d/" % i, "LOW_QUALITY") for i in range(13)]}
    snap(db, own, "events", {"rows": []})
    scan(box)
    snap(db, own, "events", full)
    assert scan(box)["sent"] == 0  # вернулась сразу: та же причина
    snap(db, own, "events", {"rows": []})
    scan(box)
    db.execute(update(SearchProblem).values(resolved_at=now() - timedelta(days=8)))
    db.commit()
    snap(db, own, "events", full)
    assert scan(box)["sent"] == 1 and len(box.sent) == 3


def test_failed_send_is_repeated_and_no_chat_marks_nothing(own, db):
    snap(db, own, "diagnostics", {"problems": [problem("SOFT_404")]})
    assert scan(Box(), chat=False)["no_chat"] == 1
    assert scan(Box(ok=False))["send_failed"] == 1
    box = Box()
    assert scan(box)["sent"] == 1 and len(box.sent) == 1


def google_reason(db, client_id, code="not_found", pages=4):
    subject = db.scalar(select(Site.gsc_site_url).where(Site.client_id == client_id))
    db.add(SearchProblem(client_id=client_id, engine="google", code=code, subject=subject, pages=pages,
                         first_seen=now(), last_seen=now()))
    db.commit()


def test_google_of_a_client_is_not_named_in_telegram(own, db):
    snap(db, own, "diagnostics", {"problems": [problem("SOFT_404")]})
    google_reason(db, own)
    box = Box()
    db.execute(update(Client).where(Client.id == own).values(internal=False))
    db.commit()
    assert scan(box)["sent"] == 1
    assert "Новая находка по страницам сайта" in box.sent[0] and "Яндекс: Несуществующие" in box.sent[0]
    for said in (str(box.sent[0]), box.sent[0].rich):
        assert "Google" not in said and "404)" not in said and "страниц 4" not in said


def test_own_site_names_the_google_reason(own, db):
    google_reason(db, own)
    box = Box()
    scan(box)
    assert "- Google: Страница из карты сайта не найдена (404), страниц 4. Вернуть страницу" in box.sent[0]


def test_message_is_a_table_for_each_site_with_its_own_link(own, db):
    other = clone(db, "c-1234abcd")
    db.execute(update(Site).where(Site.client_id == other).values(url="https://www.xn--e1afmkfd.xn--p1ai/"))
    db.commit()
    google_reason(db, own)
    snap(db, other, "diagnostics", {"problems": [problem("NO_SITEMAPS"), problem("SOFT_404")]})
    box = Box()
    scan(box)
    plain, rich = str(box.sent[0]), box.sent[0].rich
    assert rich.count("<table") == 2 and "<h4>example.ru</h4>" in rich and "<h4>пример.рф</h4>" in rich
    assert "<td>4</td><td>Вернуть страницу" in rich and "Добавить карту сайта" in rich
    assert "настроить ответ 404" in rich  # короткого совета нет: полный текст причины
    for client_id in (own, other):
        link = "%s/admin/clients/%s/search" % (get_settings().app_origin, client_id)
        assert link in plain and '<a href="%s">' % link in rich
    assert "svoi" not in plain and "c-1234abcd" not in plain


def test_table_has_a_row_limit_and_own_site_has_no_finding_row():
    codes = ["not_found", "noindex", "redirect", "blocked", "canonical", "not_crawled", "crawled_not_indexed"]
    rows = sp._rows(True, [SearchProblem(engine="google", code=c, pages=1) for c in codes])
    assert len(rows) == sp.PROBLEMS_IN_TABLE + 1 and rows[-1] == ("И еще причин: 1", "-", "Весь список в кабинете")
    assert not any("находка" in what for what, *_ in rows)


def test_project_without_a_readable_address_is_named_by_its_mark():
    assert [sp.site_name(url, "metka") for url in (None, "", "https://[", "https://localhost/")] == ["metka"] * 4
    assert sp.site_name("https://www.Example.ru/x", "metka") == "example.ru"


def test_every_short_advice_has_a_known_reason():
    google = set(sp.GOOGLE_TEXTS)
    assert google <= set(sp.NEXT)
    for code in set(sp.NEXT) - google:
        table = wm_texts.REASON_TEXTS if code.startswith(sp.REMOVED) else wm_texts.PROBLEM_TEXTS
        assert code.removeprefix(sp.REMOVED) in table, code


@pytest.mark.parametrize("pages, total, says", [(2, 5, False), (3, 30, True), (3, 31, False), (40, 400, True)])
def test_few_waiting_pages_are_normal_life(pages, total, says):
    r = SearchProblem(engine="google", code="not_crawled", pages=pages)
    assert sp.due(r, total) is says
    assert sp.due(SearchProblem(engine="google", code="noindex", pages=1), total) is True


@pytest.mark.parametrize("hidden", [{"hidden": True}, {"test": True}, {"archived_at": now()}, {"status": "suspended"}])
def test_projects_the_team_chat_must_not_see(own, db, hidden):
    snap(db, own, "diagnostics", {"problems": [problem("SOFT_404")]})
    db.execute(update(Client).where(Client.id == own).values(**hidden))
    db.commit()
    box = Box()
    scan(box)
    assert box.sent == []


def test_project_of_an_unfinished_domain_move_is_silent(own, db, monkeypatch):
    snap(db, own, "diagnostics", {"problems": [problem("SOFT_404")]})
    monkeypatch.setattr("echo_api.domain_moves.unissued_ids", lambda _db: {own: "pending"})
    box = Box()
    scan(box)
    assert box.sent == []


def test_long_list_is_split_and_nothing_is_marked_unsent(own, db, monkeypatch):
    monkeypatch.setattr(alerts, "MAX_TEXT", 420)
    monkeypatch.setattr(sp, "MESSAGES_MAX", 2)
    items = [sp.Found(uuid.uuid4(), "site%d.ru" % i, [("x" * 100, "1", "y")], []) for i in range(5)]
    batches = sp._batches(items)
    assert [x for b in batches for x in b] == items and len(batches) > 2
    assert all(len(sp.message(b)) <= 420 for b in batches)


def three(db, own, monkeypatch):
    """Три проекта, каждому свое сообщение."""
    ids = [own, *(clone(db, "drug%d" % i) for i in range(2))]
    for client_id in ids:
        snap(db, client_id, "diagnostics", {"problems": [problem("SOFT_404")]})
    monkeypatch.setattr(alerts, "MAX_TEXT", 300)
    return ids


def clone(db, slug):
    c = Client(id=uuid.uuid4(), name=slug, slug=slug)
    db.add(c)
    db.flush()
    db.add(Site(client_id=c.id, url=SITE, engine="wordpress", gsc_site_url="sc-domain:example.ru",
                webmaster_host_id=HOST))
    db.commit()
    return c.id


def told(db):
    db.expire_all()
    return db.scalar(select(func.count()).select_from(SearchProblem).where(SearchProblem.alerted_at.is_not(None)))


def test_messages_have_a_limit_a_deadline_and_stop_on_refusal(own, db, monkeypatch):
    three(db, own, monkeypatch)
    late = sp.run(session_factory(), notify=Box(), ready=lambda: True, stop_at=0.0)
    assert (late["sent"], late["deferred"], told(db)) == (0, 3, 0)
    refuse = Box(ok=False)
    assert scan(refuse)["send_failed"] == 1 and len(refuse.sent) == 1 and told(db) == 0
    monkeypatch.setattr(sp, "MESSAGES_MAX", 2)
    box = Box()
    counts = scan(box)
    assert (counts["sent"], counts["deferred"], len(box.sent), told(db)) == (2, 1, 2, 2)
    assert scan(box)["sent"] == 1 and told(db) == 3


def test_reasons_of_two_projects_with_the_same_site_never_mix(own, web, db, ggw):  # noqa: F811
    other = clone(db, "sosed-2")
    db.add(PageWatchPage(client_id=other, url=SITE + "/x/", bucket="noindex", inspected_at=now()))
    subject = "sc-domain:example.ru"
    db.execute(update(Site).values(gsc_site_url=subject))
    db.commit()
    snap(db, other, "diagnostics", {"problems": [problem("DNS_ERROR", "FATAL")]})
    snap(db, other, "events", {"rows": [out("/x/", "LOW_QUALITY")]})
    google_reason(db, other, "canonical", 5)
    theirs = {("google", "canonical"): 5, ("yandex", "DNS_ERROR"): None, ("yandex", "removed:LOW_QUALITY"): 1}

    sp.google_step(db, own, subject, now(), pw.FRESH)
    db.commit()
    assert known(db, own) == {} and opened(db, other) == {("google", "canonical"): 5}
    scan()
    assert known(db, own) == {} and opened(db, other) == theirs
    assert web.get("/api/site/page-watch").json()["problems"] == []
    # соседа чистая карта и пустой снимок не закрывают
    db.add(PageWatchPage(client_id=own, url=SITE + "/x/", bucket="indexed", inspected_at=now()))
    db.commit()
    sp.google_step(db, own, subject, now(), pw.FRESH)
    db.commit()
    snap(db, own, "diagnostics", {"problems": []})
    snap(db, own, "events", {"rows": []})
    scan()
    assert opened(db, other) == theirs


def test_page_removed_by_us_on_another_site_still_counts(own, db):
    other = clone(db, "sosed-2")
    removed_by_us(db, other, "/ours/")
    snap(db, own, "events", {"rows": [out("/ours/", "HTTP_ERROR")]})
    scan()
    assert opened(db, own) == {("yandex", "removed:HTTP_ERROR"): 1}


def test_snapshot_of_the_previous_webmaster_site_is_ignored(own, db):
    snap(db, own, "diagnostics", {"problems": [problem("SOFT_404")]}, host="https:old.ru:443")
    scan()
    assert known(db, own) == {}


def test_growing_coverage_is_not_a_growing_problem(own, db, ggw, monkeypatch):  # noqa: F811
    """Карта больше суточного предела: число растет, потому что проверяем дальше, а сайт прежний."""
    monkeypatch.setattr(pw, "DAILY_LIMIT", 16)
    monkeypatch.setattr(pw, "MIN_GAP", timedelta(0))
    box, all_of_them = Box(), paths(80)
    site = site_of(*all_of_them)
    for _ in range(6):
        go(own, ggw, Api({p: UNKNOWN for p in all_of_them}), site)
        scan(box)
    assert opened(db, own) == {("google", "not_crawled"): 80} and len(box.sent) == 1
    assert known(db, own)["google", "not_crawled"].alerted_pages == 80


def test_disconnect_waits_for_the_mark_instead_of_deadlock(own, db):
    """Отметки об отправке и стирание при отключении Google берут строку проверки страниц первой."""
    google_reason(db, own, "noindex", 1)
    google_reason(db, own, "redirect", 9)
    seen = []

    def spy(conn, cursor, statement, *rest):
        seen.append(statement)
    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", spy)
    try:
        assert scan()["sent"] == 1
    finally:
        event.remove(engine, "before_cursor_execute", spy)
    writes = [i for i, q in enumerate(seen) if q.startswith("UPDATE search_problem")]
    locks = [i for i, q in enumerate(seen) if "FROM page_watch \n" in q and "FOR UPDATE" in q]
    assert len(writes) == 2 and len(locks) == 2 and locks[1] < writes[0]


def test_every_google_state_has_words():
    assert set(sp.GOOGLE_TEXTS) == set(pw.BUCKETS) - {"indexed", "other"}
    assert set(sp.WAITING) == set(page_watch_gate.STUCK_BUCKETS)


def test_service_reports_and_survives_failure(monkeypatch, capsys):
    sent = []
    monkeypatch.setattr(alerts, "send", sent.append)
    monkeypatch.setattr(sp, "run", lambda *a, **k: Counter(sent=2))
    assert th._search_problems(session_factory, 0.0) is False
    assert "итог причин поиска: sent=2" in capsys.readouterr().out
    monkeypatch.setattr(sp, "run", lambda *a, **k: Counter(client_failed=1))
    assert th._search_problems(session_factory, 0.0) is True and len(sent) == 1

    def broken(*a, **k):
        raise RuntimeError
    monkeypatch.setattr(sp, "run", broken)
    assert th._search_problems(session_factory, 0.0) is True and len(sent) == 2


def test_busy_lock_and_broken_client(own, db, monkeypatch):
    with session_factory().kw["bind"].connect() as held:
        held.execute(text("SELECT pg_advisory_lock(:k)"), {"k": sp.LOCK_KEY})
        assert scan() == Counter(busy=1)
        held.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": sp.LOCK_KEY})
    real, broken = sp.yandex_step, []

    def step(session, client_id, at):
        if not broken:
            broken.append(client_id)
            raise RuntimeError
        return real(session, client_id, at)
    other = neighbour(db)
    snap(db, other, "diagnostics", {"problems": [problem("SOFT_404")]})
    snap(db, own, "diagnostics", {"problems": [problem("SOFT_404")]})
    monkeypatch.setattr(sp, "yandex_step", step)
    counts = scan()
    assert counts["client_failed"] == 1 and sp.failed(counts)
    assert db.scalar(select(func.count()).select_from(SearchProblem)) == 1


def test_old_tab_lifts_the_ban_without_switching_the_check_off(cid, web, db):  # noqa: F811
    """Вкладка открыта с вечера, ночью проверка включилась сама: «Снять запрет» ее не выключает и числа не стирает."""
    db.execute(update(PageWatch).values(enabled=True, hold_new=True))
    db.add(PageWatchPage(client_id=cid, url=SITE + "/x/", bucket="indexed", inspected_at=now()))
    db.commit()
    got = web.put("/api/site/page-watch/settings", headers=H, json={"hold_new": False}).json()
    assert got["enabled"] is True and got["gate"]["hold_new"] is False
    assert db.scalar(select(func.count()).select_from(PageWatchPage)) == 1
    db.execute(update(PageWatch).values(enabled=False, hold_new=False))
    db.commit()
    for _ in range(2):  # и при выключенной проверке это не отказ от нее, даже если запрета уже нет
        web.put("/api/site/page-watch/settings", headers=H, json={"hold_new": False})
        db.rollback()
        assert pw.off_by_hand(db, cid) is False


def test_refusal_of_one_client_does_not_stop_another(own, db):
    other = clone(db, "sosed-2")
    db.add(AuditLog(client_id=other, actor_role="client", action="page_watch.settings",
                    detail={"enabled": False, "off": True}))
    db.commit()
    assert (pw.off_by_hand(db, other), pw.off_by_hand(db, own)) == (True, False)


def test_new_site_starts_the_reasons_anew(own, db):
    db.add(SearchProblem(client_id=own, engine="google", code="noindex", subject="sc-domain:old.ru", pages=1,
                         first_seen=now(), last_seen=now()))
    db.commit()
    sp.google_step(db, own, "sc-domain:example.ru", now(), pw.FRESH)
    db.commit()
    assert known(db, own) == {}


@pytest.mark.parametrize("pages", [[], [("/x/", 30)]])
def test_no_fresh_answers_close_nothing_and_open_nothing(own, db, pages):
    """Карта пуста или ответы старые: ни новых причин, ни закрытых."""
    google_reason(db, own, "redirect", 4)
    for path, days in pages:
        old = now() - timedelta(days=days)
        db.add(PageWatchPage(client_id=own, url=SITE + path, bucket="noindex", inspected_at=old))
    db.commit()
    subject = db.scalar(select(Site.gsc_site_url).where(Site.client_id == own))
    sp.google_step(db, own, subject, now(), pw.FRESH)
    db.commit()
    assert opened(db, own) == {("google", "redirect"): 4}


def test_one_silent_page_does_not_mute_growth(own, db):
    db.add(PageWatchPage(client_id=own, url=SITE + "/silent/", tried_at=now()))
    google_reason(db, own, "not_found", 3)
    box = Box()
    scan(box)
    assert known(db, own)["google", "not_found"].alerted_pages == 3
    db.execute(update(SearchProblem).values(pages=49))
    db.commit()
    scan(box)
    assert len(box.sent) == 2


def test_partly_answered_map_is_not_a_base_for_growth(own, db):
    """Google в этот день не ответил по 2 из 21 адреса: число еще вырастет само."""
    for i in range(21):
        db.add(PageWatchPage(client_id=own, url=SITE + "/p%d/" % i, tried_at=now(),
                             **({"bucket": "not_found", "inspected_at": now()} if i > 1 else {})))
    google_reason(db, own, "not_found", 19)
    scan()
    assert known(db, own)["google", "not_found"].alerted_pages is None
    db.execute(update(PageWatchPage).where(PageWatchPage.url == SITE + "/p1/").values(
        bucket="indexed", inspected_at=now()))
    db.commit()
    scan()
    assert known(db, own)["google", "not_found"].alerted_pages == 19


def test_twentieth_part_of_the_map_may_stay_silent_and_only_of_this_client(own, db):
    """Сосед с непроверенной картой чужую базу для роста не отменяет, а своя карта с двумя молчащими из 40 годится."""
    other = clone(db, "sosed-2")
    for i in range(40):
        db.add(PageWatchPage(client_id=other, url=SITE + "/p%d/" % i))
        known = {"bucket": "indexed", "inspected_at": now()} if i > 1 else {}
        db.add(PageWatchPage(client_id=own, url=SITE + "/p%d/" % i, **known))
    db.commit()
    assert sp._whole_map(db, own) is True and sp._whole_map(db, other) is False
    db.execute(update(PageWatchPage).where(PageWatchPage.client_id == own, PageWatchPage.url == SITE + "/p2/").values(
        bucket=None, inspected_at=None))
    db.commit()
    assert sp._whole_map(db, own) is False


def test_every_site_of_one_message_is_marked(own, db, monkeypatch):
    ids = three(db, own, monkeypatch)
    monkeypatch.undo()
    box = Box()
    scan(box)
    assert len(box.sent) == 1 and told(db) == len(ids)
    scan(box)
    assert len(box.sent) == 1


def test_daily_service_passes_its_deadline(monkeypatch):
    got = {}
    monkeypatch.setattr(sp, "run", lambda *a, **k: got.update(k) or Counter())
    th._search_problems(session_factory, 100.0)
    assert got["stop_at"] == 100.0 + th.HARD_STOP
