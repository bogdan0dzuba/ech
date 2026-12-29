"""Единый статус подключения автоматической публикации и кнопка «Проверить подключение» (/api/publish-connection).

Настоящий PostgreSQL, настоящая сессия клиента, поддельные GitHub, DNS и WordPress. Главное правило: сохраненный адрес
блога подключением не считается, connected только у рабочего канала (publishing.live.site_target).
"""
import json

import httpx
import pytest
from fake_github import REPO, TOKEN, FakeGitHub
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from sqlalchemy import select, text

from echo_api import blog as b
from echo_api import blog_dns as d
from echo_api import client_progress, repo_access, service_hold
from echo_api import publish_connection as pc
from echo_api import wp_credentials as wpc
from echo_api import yandex_oauth as y
from echo_api.main import app
from echo_api.models import AppUser, AuditLog, Client, Membership, Site, now
from echo_api.publishing.live import site_target

H = {"Origin": ORIGIN}
URL = "/api/publish-connection"
SITE_HOST = "acme.example"
FORMAT = {"generator": "astro", "dir": "src/content/blog", "file": "{slug}.md",
          "url": "https://%s/blog/{slug}/" % SITE_HOST,
          "fields": {"title": "title", "description": "description", "date": "pubDate"}}
PLAIN = "abcdEFGH1234ijklMNOP5678"
BLOG_HOST = "blog." + SITE_HOST


class FakeResolver:
    """Все записи блога на месте: владение подтверждается."""

    def lookup(self, name, rtype):
        recs = []
        if rtype == "A":
            recs = [d.Record("A", b.SERVER_IP, BLOG_HOST)]
        elif rtype == "TXT" and name.startswith(d.OWNERSHIP_PREFIX):
            recs = [d.Record("TXT", x) for x in self.txt]
        return {"fake": d.Answer(0, tuple(recs))}

    txt = ()


@pytest.fixture
def remote(web):
    gh = FakeGitHub()
    checker = repo_access.Checker(transport=httpx.MockTransport(gh.handle))
    app.dependency_overrides[repo_access.get_checker] = lambda: checker
    yield gh
    app.dependency_overrides.pop(repo_access.get_checker, None)


@pytest.fixture
def dns():
    r = FakeResolver()
    app.dependency_overrides[b.get_resolver] = lambda: r
    yield r
    app.dependency_overrides.pop(b.get_resolver, None)


def site(web, engine="other", url=SITE_HOST):
    sign_in(web)
    r = web.put("/api/site", json={"url": url, "engine": engine}, headers=H)
    assert r.status_code == 200, r.text


def cid(db):
    return db.scalar(select(Client.id))


def place(db, value, url=None):
    db.execute(text("UPDATE site SET blog_place = :p, blog_url = :u"), {"p": value, "u": url})
    db.commit()


def state(web):
    r = web.get(URL)
    assert r.status_code == 200
    assert "no-store" in r.headers["cache-control"]
    return r.json()


def pair(web):
    j = state(web)
    return j["state"], j["fix"]


def connect_repo(web, db, confirm=True):
    r = web.put("/api/repo-access", json={"repo": REPO, "token": TOKEN, "consent": True,
                                          "consent_version": repo_access.CONSENT_VERSION}, headers=H)
    assert r.status_code == 200, r.text
    if confirm:
        repo_access.set_format(db, cid(db), FORMAT, None, html_checked=True)
        db.commit()


def unlimit(db):
    db.execute(text("UPDATE repo_access SET last_check_at = now() - interval '1 hour'"))
    db.commit()


def connect_wp(db, status="active", reason=None):
    wpc.save(db, cid(db), None, "https://%s" % SITE_HOST, "echo-ai", PLAIN, wpc.CheckResult(None))
    if status != "active":
        db.execute(text("UPDATE wp_credential SET status = :s, reason = :r"), {"s": status, "r": reason})
        db.commit()


def enable_blog(web, db, dns, verify=True):
    r = web.put("/api/blog", json={"host": "blog"}, headers=H)
    assert r.status_code == 200, r.text
    if verify:
        dns.txt = (web.get("/api/blog").json()["records"]["txt"]["value"],)
        assert web.post("/api/blog/check", headers=H).json()["ownership"]["verified"] is True


# ---- отображение статуса ----------------------------------------------------------------------------------------

def test_no_site(web):
    sign_in(web)
    assert state(web) == {"state": "action_required", "kind": None, "reason": "no_site", "fix": "no_site",
                          "handoff": None, "handoff_at": None, "blog_place": None, "blog_url": None,
                          "publisher": "off", "merge": None, "checkable": False, "tilda_ready": False,
                          "format_wait": None, "blog_host": None}


def test_requires_login(web):
    assert web.get(URL).status_code == 401
    assert web.put(URL + "/handoff", json={"mode": "agent"}, headers=H).status_code == 401
    assert web.post(URL + "/check", headers=H).status_code == 401


def test_place_unknown_and_no_access_need_client_action(web, db):
    site(web)
    j = state(web)
    assert (j["state"], j["fix"], j["kind"]) == ("action_required", "place_unknown", "blog")
    place(db, "subdomain")
    assert pair(web) == ("action_required", "no_access")


def test_blog_address_alone_is_manual_never_connected(web, db):
    site(web)
    place(db, "path", "https://%s/blog/" % SITE_HOST)
    j = state(web)
    assert j["state"] == "manual" and j["state"] != "connected"
    assert (j["blog_place"], j["blog_url"]) == ("path", "https://%s/blog/" % SITE_HOST)


def test_handoff_moves_waiting_state_to_developer_pending(web, db):
    site(web)
    for mode in ("agent", "developer"):
        assert web.put(URL + "/handoff", json={"mode": mode}, headers=H).json()["state"] == "developer_pending"
    j = web.put(URL + "/handoff", json={"mode": "later"}, headers=H).json()
    assert (j["state"], j["handoff"]) == ("action_required", "later") and j["handoff_at"]
    j = web.put(URL + "/handoff", json={"mode": None}, headers=H).json()
    assert (j["state"], j["handoff"], j["handoff_at"]) == ("action_required", None, None)


def test_handoff_on_manual_section_waits_for_helper_never_connected(web, db, remote):
    """Раздел сайта, куда сами не ставим: передача помощнику = «ждем подключения»,
    «позже» и сброс = ручная публикация."""
    site(web)
    place(db, "path", "https://%s/blog/" % SITE_HOST)
    assert state(web)["state"] == "manual"
    web.put(URL + "/handoff", json={"mode": "agent"}, headers=H)
    j = state(web)
    assert (j["state"], j["reason"]) == ("developer_pending", "manual_section")
    web.put(URL + "/handoff", json={"mode": "later"}, headers=H)
    assert state(web)["state"] == "manual"


def test_dns_pending_for_unconfirmed_subdomain_blog(web, db, dns):
    site(web)
    enable_blog(web, db, dns, verify=False)
    assert pair(web) == ("action_required", "dns_pending") and state(web)["blog_host"] is None
    web.put(URL + "/handoff", json={"mode": "developer"}, headers=H)
    assert pair(web) == ("developer_pending", "dns_pending")


def test_connected_blog(web, db, dns):
    site(web)
    enable_blog(web, db, dns)
    j = state(web)
    assert (j["state"], j["kind"], j["fix"], j["blog_host"]) == ("connected", "blog", None, BLOG_HOST)


def test_site_became_wordpress_after_blog(web, db, dns):
    """№1206, замечания 54 и 55: статьи идут в блог, пока нет доступа WordPress, потом на сайт."""
    site(web)
    enable_blog(web, db, dns)
    db.execute(text("UPDATE site SET engine = 'wordpress'"))
    db.commit()
    j = state(web)
    assert (j["state"], j["kind"], j["blog_host"]) == ("connected", "blog", BLOG_HOST)
    connect_wp(db)
    j = state(web)
    assert (j["state"], j["kind"], j["blog_host"]) == ("connected", "wordpress", BLOG_HOST)
    db.execute(text("UPDATE client_blog SET enabled = false"))
    db.commit()
    assert state(web)["blog_host"] is None  # выключенный блог не работает


@pytest.mark.parametrize("problems, want", [
    (["caa_critical"], ("error", "blog_dns", None)),
    (["aaaa_present", "target_caa_blocks"], ("error", "blog_dns", None)),  # есть что исправить клиенту
    ([], ("error", "blog_dns", None)),
    (["target_caa_blocks"], ("team_pending", None, "blog_address")),
    (["cname_target_missing", "cname_target_wrong"], ("team_pending", None, "blog_address")),
])
def test_blog_that_cannot_open_is_not_connected(web, db, dns, problems, want):
    """Раунд 9 (#1206): владение подтверждено, а адрес не откроется. Успеха нет ни в статусе, ни в списках; публикатор
    при этом выбирает блог, как раньше (решение 1411)."""
    site(web)
    enable_blog(web, db, dns)
    cid = db.scalar(select(Site.client_id))
    db.execute(text("UPDATE client_blog SET dns_status='problem', dns_problems=CAST(:p AS jsonb)"),
               {"p": json.dumps(problems)})
    db.commit()
    j = state(web)
    assert (j["state"], j["fix"], j["reason"]) == want and j["kind"] == "blog" and j["checkable"]
    assert pc.states(db, [cid]) == {cid: want[0]}
    step = client_progress._publish_channel(True, j)
    assert not step["done"] and "не откроется" in step["text"]
    assert step["who"] == ("client" if want[0] == "error" else "team")
    assert site_target(db, cid)["ready"]
    for fine in ("'ok'", "NULL"):  # помехи нет или резолверы не ответили
        db.execute(text("UPDATE client_blog SET dns_status=%s, dns_problems='[]'" % fine))
        db.commit()
        assert pair(web) == ("connected", None)


def test_check_says_blog_cannot_open(web, db, dns, monkeypatch):
    """«Проверить подключение» с записью CAA, которая не даст сертификат: доступ не «работает»."""
    site(web)
    enable_blog(web, db, dns)
    real = dns.lookup
    caa = {"fake": d.Answer(0, (d.Record("CAA", (128, "newtag", "x"), BLOG_HOST),))}
    monkeypatch.setattr(dns, "lookup", lambda name, rtype: caa if rtype == "CAA" else real(name, rtype))
    db.execute(text("UPDATE client_blog SET dns_checked_at = NULL"))
    db.commit()
    j = web.post(URL + "/check", headers=H).json()
    assert (j["state"], j["fix"], j["check"]["ran"], j["check"]["error"]) == ("error", "blog_dns", True, None)


def test_connected_wordpress_and_errors(web, db):
    site(web, engine="wordpress")
    connect_wp(db)
    assert state(web)["state"] == "connected" and state(web)["kind"] == "wordpress"
    db.execute(text("UPDATE wp_credential SET status='needs_action', reason='credentials'"))
    db.commit()
    j = state(web)
    assert (j["state"], j["fix"], j["kind"]) == ("error", "credentials", "wordpress")
    db.execute(text("UPDATE wp_credential SET reason = NULL"))
    db.commit()
    assert pair(web) == ("error", "wp_needs_attention")


def test_wordpress_with_other_engine_is_error(web, db):
    site(web, engine="tilda")
    connect_wp(db)
    assert pair(web) == ("error", "engine_changed")
    db.execute(text("UPDATE site SET engine = 'unknown'"))
    db.commit()
    assert pair(web) == ("error", "engine_unknown")


def test_repo_states(web, db, remote):
    site(web, engine="static")
    connect_repo(web, db, confirm=False)
    j = state(web)
    assert (j["state"], j["kind"], j["reason"], j["fix"]) == ("team_pending", "repo", "format_pending", None)
    repo_access.set_format(db, cid(db), FORMAT, None, html_checked=True)
    db.commit()
    assert pair(web) == ("connected", None)
    db.execute(text("UPDATE repo_access SET status='needs_action', reason='token_invalid'"))
    db.commit()
    assert pair(web) == ("error", "token_invalid")
    db.execute(text("UPDATE repo_access SET reason = NULL"))
    db.commit()
    assert pair(web) == ("error", "repo_needs_action")


def test_repo_conflicts_with_subdomain_answer(web, db, remote):
    site(web, engine="static")
    connect_repo(web, db)
    place(db, "subdomain")
    assert pair(web) == ("error", "place_conflict")


def test_tilda_server_pending_then_connected(web, db, monkeypatch):
    site(web, engine="tilda")
    place(db, "path", "https://%s/blog/" % SITE_HOST)
    db.execute(text("UPDATE site SET tilda_project_id='5001', tilda_feed_url='https://tilda.cc/projects/feeds/?projectid=5001'"))
    db.commit()
    monkeypatch.delenv("ECHO_TILDA_SERVER", raising=False)
    j = state(web)
    assert (j["state"], j["kind"], j["reason"]) == ("team_pending", "tilda", "server_pending")
    monkeypatch.setenv("ECHO_TILDA_SERVER", "on")
    j = state(web)
    assert (j["state"], j["kind"]) == ("connected", "tilda")
    place(db, "subdomain")
    assert pair(web) == ("error", "place_conflict")


# ---- передача ---------------------------------------------------------------------------------------------------

def test_handoff_invalid_and_extra_fields(web, db):
    site(web)
    assert web.put(URL + "/handoff", json={"mode": "robot"}, headers=H).status_code == 422
    assert web.put(URL + "/handoff", json={"mode": "agent", "x": 1}, headers=H).status_code == 422
    assert state(web)["handoff"] is None


def test_handoff_without_site_is_409(web):
    sign_in(web)
    r = web.put(URL + "/handoff", json={"mode": "agent"}, headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "no_site"})


def test_handoff_journal_and_not_owner(web, db, gw):
    site(web)
    web.put(URL + "/handoff", json={"mode": "agent"}, headers=H)
    log = db.scalar(select(AuditLog).where(AuditLog.action == "publish.handoff"))
    assert log.detail == {"mode": "agent"} and log.client_id == cid(db)
    user = AppUser(yandex_uid="3003", yandex_login="olga", display_name="Ольга")
    db.add(user)
    db.flush()
    db.add(Membership(user_id=user.id, client_id=cid(db), role="member"))
    db.commit()
    gw.info = y.YandexUser("3003", "olga", "Ольга")
    member = TestClient(app, follow_redirects=False)
    sign_in(member)
    assert member.get(URL).json()["handoff"] == "agent"  # участник читает
    assert member.put(URL + "/handoff", json={"mode": None}, headers=H).status_code == 403
    assert member.post(URL + "/check", headers=H).status_code == 403
    assert state(web)["handoff"] == "agent"


def test_handoff_refused_under_full_service_hold(web, db, monkeypatch):
    site(web)
    with monkeypatch.context() as held:
        held.setattr(service_hold, "is_held", lambda *a, **k: True)
        r = web.put(URL + "/handoff", json={"mode": "agent"}, headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "service_hold"})
    assert state(web)["handoff"] is None


def test_other_client_is_isolated(web, db):
    site(web)
    other = Client(name="Чужой", slug="other")
    db.add(other)
    db.flush()
    db.add(Site(client_id=other.id, url="https://other.example", engine="other", blog_place="subdomain",
                publish_handoff="agent", publish_handoff_at=now()))
    db.commit()
    j = state(web)
    assert j["handoff"] is None and j["blog_place"] is None
    assert web.put(URL + "/handoff", json={"mode": "later"}, headers=H).json()["handoff"] == "later"
    assert db.scalar(select(Site.publish_handoff).where(Site.client_id == other.id)) == "agent"


# ---- проверка подключения -----------------------------------------------------------------------------------------

def test_check_without_access_runs_nothing(web, db):
    site(web)
    j = web.post(URL + "/check", headers=H).json()
    assert j["check"] == {"ran": False, "kind": None, "error": None, "problem": None}
    assert j["state"] == "action_required"


def test_check_repo_ok_rate_limited_and_token_revoked(web, db, remote):
    site(web, engine="static")
    connect_repo(web, db)
    unlimit(db)
    j = web.post(URL + "/check", headers=H).json()
    assert j["check"] == {"ran": True, "kind": "repo", "error": None, "problem": None} and j["state"] == "connected"
    r = web.post(URL + "/check", headers=H)  # сразу второй раз: ограничение частоты не роняет ответ
    assert r.status_code == 200
    assert r.json()["check"]["error"] == "rate_limited" and r.json()["check"]["ran"] is False
    assert r.json()["state"] == "connected"
    unlimit(db)
    remote.fail.append(("GET", r"^/repos/[^/]+/[^/]+$", 401))
    j = web.post(URL + "/check", headers=H).json()
    assert (j["state"], j["fix"]) == ("error", "token_invalid") and j["check"]["ran"] is True
    unlimit(db)
    remote.fail.clear()
    assert web.post(URL + "/check", headers=H).json()["state"] == "connected"


def test_check_repo_transient_problem(web, db, remote):
    site(web, engine="static")
    connect_repo(web, db)
    unlimit(db)
    remote.fail.append(("GET", r"^/repos/[^/]+/[^/]+$", 500))
    j = web.post(URL + "/check", headers=H).json()
    assert j["check"]["problem"] == "unexpected" and j["state"] == "connected"


def test_check_blog_verifies_ownership(web, db, dns):
    site(web)
    enable_blog(web, db, dns, verify=False)
    assert pair(web) == ("action_required", "dns_pending")
    dns.txt = (web.get("/api/blog").json()["records"]["txt"]["value"],)
    db.execute(text("UPDATE client_blog SET dns_checked_at = NULL"))
    db.commit()
    j = web.post(URL + "/check", headers=H).json()
    assert j["check"] == {"ran": True, "kind": "blog", "error": None, "problem": None}
    assert j["state"] == "connected"
    j = web.post(URL + "/check", headers=H).json()  # частота: 200 с ошибкой в check
    assert j["check"]["error"] == "rate_limited" and j["state"] == "connected"


def test_check_wordpress_with_fake_checker(web, db):
    site(web, engine="wordpress")
    connect_wp(db)

    class Fake:
        def check(self, client_id, creds):
            return wpc.CheckResult("credentials")

    app.dependency_overrides[wpc.get_checker] = lambda: Fake()
    try:
        db.execute(text("UPDATE wp_credential SET checked_at = now() - interval '1 hour'"))
        db.commit()
        j = web.post(URL + "/check", headers=H).json()
    finally:
        app.dependency_overrides.pop(wpc.get_checker, None)
    assert j["check"]["ran"] is True and (j["state"], j["fix"]) == ("error", "credentials")
    assert j["check"]["problem"] is None  # отказ постоянный, его называет статус


def test_check_wordpress_temporary_failure_is_not_a_success(web, db):
    """Сайт не ответил: доступ не проверен, статус прежний, кабинет не говорит «доступ работает»."""
    site(web, engine="wordpress")
    connect_wp(db)

    class Fake:
        def check(self, client_id, creds):
            return wpc.CheckResult("network")

    app.dependency_overrides[wpc.get_checker] = lambda: Fake()
    try:
        db.execute(text("UPDATE wp_credential SET checked_at = now() - interval '1 hour'"))
        db.commit()
        j = web.post(URL + "/check", headers=H).json()
    finally:
        app.dependency_overrides.pop(wpc.get_checker, None)
    assert j["check"] == {"ran": True, "kind": "wordpress", "error": None, "problem": "network"}
    assert j["state"] == "connected"


# ---- что мешает статьям выходить самим и есть ли что проверять (поручение владельца 18.12, пункты 5 и 8) --------

def guard(db, last_run=None, hold=False):
    db.execute(text("DELETE FROM publisher_guard"))
    db.execute(text("INSERT INTO publisher_guard (id, db_identity, last_run_at, hold_since, hold_reason, alert_pending,"
                    " release_note, updated_at) VALUES (1, 'x', :l, :h, '', false, '', now())"),
               {"l": last_run, "h": now() if hold else None})
    db.commit()


def test_publisher_state_on_off_hold(web, db):
    from datetime import timedelta
    site(web)
    assert state(web)["publisher"] == "off"  # публикатор ни разу не запускался
    guard(db, last_run=now() - timedelta(minutes=5))
    assert state(web)["publisher"] == "on"
    guard(db, last_run=now() - timedelta(minutes=31))
    assert state(web)["publisher"] == "off"  # таймер стоит дольше 30 минут
    guard(db, last_run=None)
    assert state(web)["publisher"] == "off"
    guard(db, last_run=now(), hold=True)
    assert state(web)["publisher"] == "hold"  # запрет после восстановления базы главнее свежего запуска


def test_merge_only_for_repo_and_follows_consent(web, db, remote):
    site(web, engine="static")
    assert state(web)["merge"] is None  # доступа к репозиторию нет: и слияния нет
    connect_repo(web, db)
    j = state(web)
    assert (j["state"], j["kind"], j["merge"]) == ("connected", "repo", "auto")  # согласие входит в подключение
    repo_access.set_auto_merge(db, cid(db), None, False)
    assert state(web)["merge"] == "manual"


def test_checkable_only_with_saved_access(web, db, dns, remote):
    site(web)
    assert state(web)["checkable"] is False  # ничего не сохранено: кнопки «Проверить подключение» нет
    place(db, "path", "https://%s/blog/" % SITE_HOST)
    assert state(web)["checkable"] is False  # ручная публикация: проверять нечего
    web.put(URL + "/handoff", json={"mode": "agent"}, headers=H)
    assert state(web)["checkable"] is False  # передали агенту, а доступа еще нет
    place(db, None)
    enable_blog(web, db, dns, verify=False)
    assert state(web)["checkable"] is True  # блог на поддомене: проверка записи домена


def test_checkable_repo_and_wordpress(web, db, remote):
    site(web, engine="static")
    connect_repo(web, db, confirm=False)
    assert state(web)["checkable"] is True
    web.delete("/api/repo-access", headers=H)
    assert state(web)["checkable"] is False
    db.execute(text("UPDATE site SET engine = 'wordpress'"))
    db.commit()
    connect_wp(db)
    assert state(web)["checkable"] is True
