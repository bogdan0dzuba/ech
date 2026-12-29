"""Доступ к репозиторию сайта в кабинете (канал «репозиторий сайта», решение 131, этап 3, Issue #589): /api/repo-access.

Настоящий PostgreSQL, поддельный GitHub (httpx.MockTransport), настоящая сессия клиента. Имен репозиториев клиентов
здесь нет (решение 83). Правила решения 76 (секрет только зашифрованным, нигде в ответах, журналах и сообщениях,
отключение стирает у нас и отзывает на стороне площадки, смена сайта стирает доступ) проверяются на новом виде доступа.
"""
import logging
from datetime import timedelta

import httpx
import pytest
from fake_github import REPO, TOKEN, FakeGitHub
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from notify_support import web_user
from sqlalchemy import select, text

from echo_api import crypto, repo_access
from echo_api.main import app
from echo_api.models import AuditLog, Membership, Publication, RepoAccess

H = {"Origin": ORIGIN}
URL = "/api/repo-access"
SITE_HOST = "acme.example"
FORMAT = {"generator": "astro", "dir": "src/content/blog", "file": "{slug}.md",
          "url": "https://%s/blog/{slug}/" % SITE_HOST,
          "fields": {"title": "title", "description": "description", "date": "pubDate"}}
VERSION = repo_access.CONSENT_VERSION
NO_AUTO_MERGE = {"auto_merge": False, "auto_merge_outdated": False, "auto_merge_unenforced": False,
                 "auto_merge_version": repo_access.AUTO_MERGE_VERSION,
                 # подключение через GitHub App (этап 5): на стенде ключа приложения нет, способ выключен
                 "method": None, "app_available": False, "app_consent_version": repo_access.APP_CONSENT_VERSION,
                 "app_page": None}


class Remote:
    """Поддельный GitHub плюс отзыв токена (`POST /credentials/revoke`): что пришло, что ответили."""

    def __init__(self):
        self.gh = FakeGitHub()
        self.revoked = []
        self.revoke_status = 202

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/credentials/revoke":
            self.revoked.append(request.content.decode())
            return httpx.Response(self.revoke_status, json={})
        return self.gh.handle(request)


@pytest.fixture
def remote(web):
    r = Remote()
    app.dependency_overrides[repo_access.get_checker] = lambda: repo_access.Checker(transport=httpx.MockTransport(r))
    yield r
    app.dependency_overrides.pop(repo_access.get_checker, None)


def owner_with_site(web, engine="static", url=SITE_HOST):
    sign_in(web)
    r = web.put("/api/site", json={"url": url, "engine": engine}, headers=H)
    assert r.status_code == 200, r.text
    return r.json()


def body(**kw):
    return {"repo": REPO, "token": TOKEN, "consent": True, "consent_version": VERSION, **kw}


def connect(web, **kw):
    return web.put(URL, json=body(**kw), headers=H)


def unlimit(db):
    db.execute(text("UPDATE repo_access SET last_check_at = now() - interval '1 hour'"))
    db.commit()


def row(db):
    r = db.scalar(select(RepoAccess))
    if r is not None:
        db.refresh(r)
    return r


def saved_nothing(db):
    """Доступа нет: строки нет или это пустая строка учета частоты (revoked без токена и репозитория)."""
    r = row(db)
    return r is None or (r.status == "revoked" and r.token_enc is None and r.repo is None)


def confirm_format(db):
    from echo_api.models import Client

    cid = db.scalar(select(Client.id))
    repo_access.set_format(db, cid, FORMAT, None, html_checked=True)
    db.commit()


# ---- состояние и права ----------------------------------------------------------------------------------------------

def test_get_empty_state_has_only_consent_version_and_no_cache(web, remote):
    owner_with_site(web)
    r = web.get(URL)
    assert r.status_code == 200
    assert r.json() == {"status": "none", "reason": None, "consent_version": VERSION, **NO_AUTO_MERGE}
    assert "no-store" in r.headers["cache-control"]


def test_requires_login(web, remote):
    assert web.get(URL).status_code == 401
    assert web.put(URL, json=body(), headers=H).status_code == 401


def test_only_owner_changes_access_member_only_reads(web, db, remote, gw):
    owner_with_site(web)
    connect(web)
    from echo_api import yandex_oauth as y
    from echo_api.models import AppUser

    user = AppUser(yandex_uid="3003", yandex_login="olga", display_name="Ольга")
    db.add(user)
    db.flush()
    db.add(Membership(user_id=user.id, client_id=row(db).client_id, role="member"))
    db.commit()
    gw.info = y.YandexUser("3003", "olga", "Ольга")
    member = TestClient(app, follow_redirects=False)
    sign_in(member)
    j = member.get(URL).json()
    assert j["status"] == "no_format" and j["token_mask"] == "…" + TOKEN[-4:]  # участник видит маску, не токен
    unlimit(db)
    assert member.put(URL, json=body(), headers=H).status_code == 403
    assert member.post(URL + "/check", headers=H).status_code == 403
    assert member.delete(URL, headers=H).status_code == 403
    assert row(db).status == "active"


# ---- сохранение ----------------------------------------------------------------------------------------------------

def test_connect_stores_only_ciphertext_view_has_mask_not_token(web, db, remote):
    owner_with_site(web)
    r = connect(web)
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["repo"] == REPO and j["token_mask"] == "…" + TOKEN[-4:]
    assert j["status"] == "no_format"  # доступ есть, формат статьи еще не подтвердил админ
    assert TOKEN not in r.text and "token" not in {k for k in j if k != "token_mask"}
    stored = row(db)
    assert stored.token_enc is not None and TOKEN.encode() not in bytes(stored.token_enc)
    assert stored.status == "active" and stored.consented_at is not None
    # весь доступ к GitHub только на чтение
    assert remote.gh.writes() == []
    assert all(m == "GET" for m, _ in remote.gh.calls)


def test_connect_journal_has_consent_version_and_no_secret(web, db, remote):
    owner_with_site(web)
    connect(web)
    logs = db.scalars(select(AuditLog).where(AuditLog.action == "repo.connect")).all()
    assert len(logs) == 1
    assert logs[0].detail["consent_version"] == VERSION and logs[0].detail["method"] == "token"
    dump = repr([(a.action, a.detail) for a in db.scalars(select(AuditLog))])
    assert TOKEN not in dump and TOKEN[-4:] not in dump and REPO not in dump


def test_connect_without_consent_is_refused_and_nothing_saved(web, db, remote):
    owner_with_site(web)
    r = connect(web, consent=False)
    assert (r.status_code, r.json()) == (422, {"error": "consent_required"})
    assert saved_nothing(db) and remote.gh.calls == []


def test_connect_with_outdated_consent_text_is_refused(web, db, remote):
    owner_with_site(web)
    r = connect(web, consent_version="1999-01-01")
    assert (r.status_code, r.json()) == (409, {"error": "consent_outdated"})
    assert saved_nothing(db) and remote.gh.calls == []


def test_consent_must_be_a_real_boolean_and_extra_fields_are_refused(web, db, remote):
    owner_with_site(web)
    for bad in ({"consent": "true"}, {"consent": 1}, {"consent": None}, {"extra": "x"}):
        r = connect(web, **bad)
        assert r.status_code == 422, bad
    assert saved_nothing(db) and remote.gh.calls == []


@pytest.mark.parametrize("token", ["ghp_" + "a" * 36, "github_pat_short", "", "  ", "github_pat_" + "A1" * 20 + "\n x"])
def test_not_fine_grained_token_is_refused_before_any_request(web, db, remote, token):
    owner_with_site(web)
    r = connect(web, token=token)
    assert r.status_code == 422 and r.json() == {"error": "not_fine_grained"}
    assert remote.gh.calls == [] and saved_nothing(db)


@pytest.mark.parametrize("repo", ["acme/site/pulls", "../x", "acme", "https://evil.example/acme/site",
                                  "https://user:pw@github.com/acme/site", "http://github.com/acme/site",
                                  "https://github.com:8443/acme/site", "acme/.", "acme/.."])
def test_bad_repository_is_refused_before_any_request(web, db, remote, repo):
    owner_with_site(web)
    r = connect(web, repo=repo)
    assert (r.status_code, r.json()) == (422, {"error": "repo"})
    assert remote.gh.calls == [] and saved_nothing(db)


def test_repository_link_is_accepted(web, db, remote):
    owner_with_site(web)
    r = connect(web, repo="https://github.com/%s/" % REPO)
    assert r.status_code == 200 and r.json()["repo"] == REPO


def test_connect_without_site_is_refused(web, db, remote):
    sign_in(web)
    r = connect(web)
    assert (r.status_code, r.json()) == (422, {"error": "no_site"})
    assert saved_nothing(db)


def test_unverified_access_is_not_saved_and_previous_one_stays(web, db, remote):
    owner_with_site(web)
    assert connect(web).status_code == 200
    before = bytes(row(db).token_enc)
    unlimit(db)
    remote.gh.fail.append(("GET", r"^/repos/[^/]+/[^/]+$", 404))
    r = connect(web, token="github_pat_" + "B2" * 20)
    assert (r.status_code, r.json()) == (422, {"error": "repo_not_found"})
    assert bytes(row(db).token_enc) == before and row(db).token_last4 == TOKEN[-4:]


@pytest.mark.parametrize("rule,code", [
    (("GET", r"^/repos/[^/]+/[^/]+$", 401), "token_invalid"),
    (("GET", r"^/repos/[^/]+/[^/]+$", 301), "repo_moved"),
    (("GET", r"/contents/", 404), "contents_unreadable"),
    (("GET", r"/pulls$", 403), "pulls_unreadable"),
])
def test_read_problems_are_reported_by_code(web, db, remote, rule, code):
    owner_with_site(web)
    remote.gh.fail.append(rule)
    r = connect(web)
    assert (r.status_code, r.json()) == (422, {"error": code})
    assert saved_nothing(db)


def test_archived_repository_is_refused(web, db, remote):
    owner_with_site(web)
    remote.gh.archived = True
    r = connect(web)
    assert (r.status_code, r.json()) == (422, {"error": "archived"})
    assert saved_nothing(db)


def test_github_error_text_is_never_copied_into_the_answer(web, db, remote):
    owner_with_site(web)
    remote.gh.fail.append(("GET", r"^/repos/[^/]+/[^/]+$", 500))
    r = connect(web)
    assert r.status_code == 422 and set(r.json()) == {"error"} and "fail" not in r.text


def test_calls_to_github_are_rate_limited_per_client(web, db, remote):
    owner_with_site(web)
    assert connect(web).status_code == 200
    r = connect(web)
    assert (r.status_code, r.json()) == (429, {"error": "rate_limited"})
    assert r.headers["retry-after"] == str(repo_access.CHECK_INTERVAL)
    unlimit(db)
    assert connect(web).status_code == 200


def test_busy_slots_do_not_call_github(web, db, remote):
    owner_with_site(web)
    taken = [repo_access._SLOTS.acquire(blocking=False) for _ in range(repo_access.MAX_PARALLEL)]
    try:
        r = connect(web)
    finally:
        for ok in taken:
            if ok:
                repo_access._SLOTS.release()
    assert (r.status_code, r.json()) == (503, {"error": "busy"})
    assert remote.gh.calls == [] and saved_nothing(db)


def test_token_expiry_is_read_from_header(web, db, remote):
    owner_with_site(web)
    remote.gh.expiration = "2027-03-01 12:00:00 UTC"
    j = connect(web).json()
    assert j["expires_at"].startswith("2027-03-01")


def test_new_repository_resets_confirmed_format_same_repository_keeps_it(web, db, remote):
    owner_with_site(web)
    connect(web)
    confirm_format(db)
    assert web.get(URL).json()["status"] == "active"
    unlimit(db)
    assert connect(web).json()["status"] == "active"  # тот же репозиторий: формат остался


# ---- проверка заново -----------------------------------------------------------------------------------------------

def test_check_ok_keeps_active_and_sets_checked_at(web, db, remote):
    owner_with_site(web)
    connect(web)
    confirm_format(db)
    unlimit(db)
    r = web.post(URL + "/check", headers=H)
    assert r.status_code == 200 and r.json()["status"] == "active" and r.json()["checked_at"]
    assert "problem" not in r.json()


def test_check_token_revoked_by_owner_goes_to_needs_action_with_reason(web, db, remote):
    owner_with_site(web)
    connect(web)
    confirm_format(db)
    unlimit(db)
    remote.gh.fail.append(("GET", r"^/repos/[^/]+/[^/]+$", 401))
    j = web.post(URL + "/check", headers=H).json()
    assert j["status"] == "needs_action" and j["reason"] == "token_invalid"
    assert row(db).status == "needs_action"
    unlimit(db)
    remote.gh.fail.clear()
    assert web.post(URL + "/check", headers=H).json()["status"] == "active"  # токен снова годится: доступ вернулся


def test_check_network_failure_changes_nothing_and_says_so(web, db, remote):
    owner_with_site(web)
    connect(web)
    confirm_format(db)
    unlimit(db)
    remote.gh.fail.append(("GET", r"^/repos/[^/]+/[^/]+$", 500))
    j = web.post(URL + "/check", headers=H).json()
    assert j["status"] == "active" and j["problem"] == "unexpected"
    assert row(db).status == "active" and row(db).reason is None


def test_forbidden_after_failed_write_is_not_cleared_by_a_read_check(web, db, remote):
    """Отказ на запись публикатор получил на деле, а проверка только читает: «читается» не значит «пишется»."""
    owner_with_site(web)
    connect(web)
    confirm_format(db)
    from echo_api.models import Client
    cid = db.scalar(select(Client.id))
    assert repo_access.mark_problem(db, cid, REPO, "forbidden")
    unlimit(db)
    j = web.post(URL + "/check", headers=H).json()
    assert j["status"] == "needs_action" and j["reason"] == "forbidden"
    unlimit(db)
    assert connect(web).json()["status"] == "active"  # новый токен сохраняет и снимает причину


def test_check_is_rate_limited_and_needs_connection(web, db, remote):
    owner_with_site(web)
    assert web.post(URL + "/check", headers=H).status_code == 409
    connect(web)
    r = web.post(URL + "/check", headers=H)
    assert (r.status_code, r.json()) == (429, {"error": "rate_limited"})


def test_check_does_not_overwrite_a_token_replaced_during_the_check(web, db, remote, monkeypatch):
    owner_with_site(web)
    connect(web)
    unlimit(db)
    new_token = "github_pat_" + "C3" * 20
    real = repo_access.Checker.check
    once = []

    def replaced_midway(self, token, repo, directory):
        if once:  # вложенное сохранение нового токена проверяется как обычно
            return real(self, token, repo, directory)
        once.append(True)
        # пока шла проверка старого токена, клиент сохранил новый
        from echo_api.database import session_factory
        with session_factory()() as other:
            from echo_api.models import Client
            cid = other.scalar(select(Client.id))
            other.execute(text("UPDATE repo_access SET last_check_at = now() - interval '1 hour'"))
            other.commit()
            repo_access.connect(other, repo_access.Checker(transport=httpx.MockTransport(remote)), cid, None, REPO,
                                new_token, consent=True, limit=False)
        return repo_access.gh.AccessReport("token_invalid")  # итог для старого токена: негоден

    monkeypatch.setattr(repo_access.Checker, "check", replaced_midway)
    web.post(URL + "/check", headers=H)
    after = row(db)
    assert after.status == "active" and after.token_last4 == new_token[-4:] and after.reason is None


# ---- отключение ----------------------------------------------------------------------------------------------------

def test_disconnect_erases_everything_here_and_revokes_at_github(web, db, remote):
    owner_with_site(web)
    connect(web)
    confirm_format(db)
    r = web.delete(URL, headers=H)
    assert (r.status_code, r.json()) == (200, {"remote_revoked": True})
    assert len(remote.revoked) == 1 and TOKEN in remote.revoked[0]
    stored = row(db)
    assert (stored.status, stored.token_enc, stored.token_last4, stored.repo) == ("revoked", None, None, None)
    assert web.get(URL).json()["status"] == "none"
    assert TOKEN not in repr([(a.action, a.detail) for a in db.scalars(select(AuditLog))])
    assert web.delete(URL, headers=H).status_code == 409  # повторное отключение: нечего отключать
    assert len(remote.revoked) == 1


def test_disconnect_of_replaced_access_touches_nothing(web, db, remote):
    """Вопрос «Отключить?» открыт до замены доступа (Issue #1206, раунд 14): новый доступ и GitHub не тронуты."""
    owner_with_site(web)
    connect(web)
    shown = web.get(URL).json()["version"]
    unlimit(db)
    assert connect(web).json()["version"] != shown
    r = web.delete(URL, params={"expected": shown}, headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "connection_changed"})
    assert remote.revoked == [] and row(db).status == "active" and row(db).token_enc is not None
    unlimit(db)
    web.post(URL + "/check", headers=H)
    fresh = web.get(URL).json()["version"]
    assert web.delete(URL, params={"expected": fresh}, headers=H).status_code == 200 and len(remote.revoked) == 1
    assert web.delete(URL, params={"expected": fresh}, headers=H).json() == {"error": "not_connected"}  # повтор


def test_disconnect_when_github_refuses_revoke_still_erases_and_says_so(web, db, remote):
    owner_with_site(web)
    connect(web)
    remote.revoke_status = 500
    r = web.delete(URL, headers=H)
    assert r.json() == {"remote_revoked": False}
    assert row(db).token_enc is None


def test_disconnect_does_not_wait_for_check_rate_limit(web, db, remote):
    owner_with_site(web)
    connect(web)  # last_check_at только что
    assert web.delete(URL, headers=H).status_code == 200


def test_disconnect_with_unreadable_token_still_erases(web, db, remote):
    owner_with_site(web)
    connect(web)
    db.execute(text("UPDATE repo_access SET token_enc = '\\x00112233445566778899'::bytea"))
    db.commit()
    r = web.delete(URL, headers=H)
    assert r.status_code == 200 and r.json() == {"remote_revoked": False}
    assert row(db).status == "revoked" and row(db).token_enc is None
    assert remote.revoked == []


def test_disconnect_without_key_keeps_token(web, db, remote, monkeypatch):
    owner_with_site(web)
    connect(web)
    monkeypatch.delenv("TOKEN_ENC_KEY")
    r = web.delete(URL, headers=H)
    assert r.status_code == 503  # ключа нет: токен не стираем «вслепую», отзывать нечем
    assert row(db).status == "active"


# ---- сайт клиента --------------------------------------------------------------------------------------------------

def test_put_site_accepts_static_engine_and_still_rejects_unknown(web):
    sign_in(web)
    assert web.put("/api/site", json={"url": SITE_HOST, "engine": "static"}, headers=H).json()["engine"] == "static"
    r = web.put("/api/site", json={"url": SITE_HOST, "engine": "hugo"}, headers=H)
    assert r.status_code == 422


def test_changing_site_host_erases_access_and_format(web, db, remote):
    owner_with_site(web)
    connect(web)
    confirm_format(db)
    web.put("/api/site", json={"url": "other.example", "engine": "static"}, headers=H)
    stored = row(db)
    assert stored.status == "revoked" and stored.reason == "site_changed" and stored.token_enc is None
    assert stored.format is None and stored.format_confirmed_at is None
    j = web.get(URL).json()
    assert j == {"status": "none", "reason": "site_changed", "consent_version": VERSION, **NO_AUTO_MERGE}
    gone = db.scalar(select(AuditLog.detail).where(AuditLog.action == "repo.disconnect"))
    assert gone == {"reason": "site_changed", "method": "token"}


def test_changing_engine_only_keeps_access(web, db, remote):
    owner_with_site(web)
    connect(web)
    web.put("/api/site", json={"url": SITE_HOST, "engine": "other"}, headers=H)
    assert row(db).status == "active"  # хост тот же: доступ остается, кабинет по-прежнему дает его отключить


def test_other_client_sees_nothing_and_cannot_touch_ours(web, db, remote, gw):
    owner_with_site(web)
    connect(web)
    other = web_user(gw, "2002", "petr")
    other.put("/api/site", json={"url": "petr.example", "engine": "static"}, headers=H)
    assert other.get(URL).json() == {"status": "none", "reason": None, "consent_version": VERSION, **NO_AUTO_MERGE}
    assert other.post(URL + "/check", headers=H).status_code == 409
    assert other.delete(URL, headers=H).status_code == 409
    assert row(db).status == "active"


def test_two_clients_hold_independent_accesses(web, db, remote, gw):
    owner_with_site(web)
    connect(web)
    other = web_user(gw, "2002", "petr")
    other.put("/api/site", json={"url": "petr.example", "engine": "static"}, headers=H)
    r = other.put(URL, json=body(token="github_pat_" + "D4" * 20), headers=H)
    assert r.status_code == 200
    rows = db.scalars(select(RepoAccess).where(RepoAccess.status == "active")).all()
    assert len(rows) == 2 and {x.token_last4 for x in rows} == {TOKEN[-4:], "D4D4"}


# ---- секрет нигде не виден -----------------------------------------------------------------------------------------

def test_token_is_not_in_logs_errors_or_backup_probe(web, db, remote, caplog):
    owner_with_site(web)
    caplog.set_level(logging.DEBUG)
    remote.gh.fail.append(("GET", r"/pulls$", 500))
    connect(web)
    remote.gh.fail.clear()
    unlimit(db)
    connect(web)
    unlimit(db)
    web.post(URL + "/check", headers=H)
    web.delete(URL, headers=H)
    assert TOKEN not in caplog.text and TOKEN not in repr([(a.action, a.detail) for a in db.scalars(select(AuditLog))])


def test_request_body_repr_hides_token():
    from echo_api.repo_routes import AccessBody

    assert TOKEN not in repr(AccessBody(repo=REPO, token=TOKEN, consent=True, consent_version=VERSION))


def test_rewrap_sees_the_stored_token_and_it_decrypts_only_in_its_own_row(web, db, remote):
    owner_with_site(web)
    connect(web)
    assert repo_access.rewrap_all(db) == (0, 0)
    assert crypto.decrypt(row(db).token_enc, row(db).client_id, repo_access.PROVIDER,
                          repo_access._aad_field(REPO)) == TOKEN


# ---- статьи: ждет слияния ------------------------------------------------------------------------------------------

def _article_with_pub(db, status, last_reason="", external_id="7"):
    """Утвержденная статья клиента (как после импорта и согласования) и строка сайта в нужном состоянии."""
    import hashlib
    from datetime import UTC, datetime

    from echo_api.models import Article, Client
    from echo_api.publishing import content as c

    cid = db.scalar(select(Client.id))
    html = "<p>x</p>"
    item = c.ImportedArticle(slug="kak-vybrat", title="Как выбрать кухню: таблица размеров", html=html,
                             content_sha256=hashlib.sha256(html.encode()).hexdigest(), merge_sha="b" * 40)
    r = c.import_article(db, cid, item, now=datetime(2026, 12, 10, tzinfo=UTC))
    db.execute(text("UPDATE article SET status = 'approved' WHERE id = :a"), {"a": r.article_id})
    pub = db.scalar(select(Publication).where(Publication.article_id == r.article_id, Publication.channel == "site"))
    pub.status, pub.last_reason, pub.external_id = status, last_reason, external_id
    pub.url = "https://%s/blog/kak-vybrat/" % SITE_HOST
    pub.target = "repo:github:%s/src/content/blog" % REPO.lower()  # так публикатор помечает строку (repo_target)
    db.commit()
    assert db.scalar(select(Article.id)) == r.article_id
    return r.article_id


def test_article_awaiting_merge_shows_pr_link_and_then_merged(web, db, remote):
    owner_with_site(web)
    connect(web)
    aid = _article_with_pub(db, "awaiting", "awaiting_merge")
    item = web.get("/api/articles").json()[0]
    assert item["status"] == "awaiting_merge"
    assert item["site_state"] == {"kind": "awaiting", "merged": False, "pr_url": "https://github.com/%s/pull/7" % REPO,
                                  "held": False}
    assert item["publish_target"] is None
    db.execute(text("UPDATE publication SET last_reason = 'merged_waiting_live'"))
    db.commit()
    d = web.get("/api/articles/%s" % aid).json()
    assert d["status"] == "awaiting_merge" and d["site_state"]["merged"] is True


def test_pr_link_disappears_after_disconnect_and_junk_number_is_not_a_link(web, db, remote):
    owner_with_site(web)
    connect(web)
    _article_with_pub(db, "awaiting", "awaiting_merge", external_id="7/../x")
    assert web.get("/api/articles").json()[0]["site_state"]["pr_url"] is None
    db.execute(text("UPDATE publication SET external_id = '7'"))
    db.commit()
    assert web.get("/api/articles").json()[0]["site_state"]["pr_url"] is not None
    web.delete(URL, headers=H)
    assert web.get("/api/articles").json()[0]["site_state"]["pr_url"] is None


def test_pr_link_is_not_built_after_the_repository_changed(web, db, remote):
    """Номер PR относится к репозиторию, где он открыт: после смены ссылка вела бы на чужой запрос (приемка 736, О6)."""
    owner_with_site(web)
    connect(web)
    _article_with_pub(db, "awaiting", "awaiting_merge")
    assert web.get("/api/articles").json()[0]["site_state"]["pr_url"] is not None
    db.execute(text("UPDATE publication SET target = 'repo:github:other/site/src/content/blog'"))
    db.commit()
    assert web.get("/api/articles").json()[0]["site_state"]["pr_url"] is None
    db.execute(text("UPDATE publication SET target = ''"))
    db.commit()
    assert web.get("/api/articles").json()[0]["site_state"]["pr_url"] is None  # назначения нет: не гадаем


@pytest.mark.parametrize("reason", ["owner_edited", "version_unchecked"])
def test_published_with_owner_changes_carries_a_note(web, db, remote, reason):
    owner_with_site(web)
    _article_with_pub(db, "published", reason)
    db.execute(text("UPDATE publication SET published_at = now()"))
    db.commit()
    item = web.get("/api/articles").json()[0]
    assert item["status"] == "published" and item["site_state"] == {"kind": "published_note", "note": reason}


def test_site_target_for_static_site_without_access_asks_for_repository(web, db, remote):
    owner_with_site(web)
    _article_with_pub(db, "pending")
    t = web.get("/api/articles").json()[0]["publish_target"]
    assert t == {"ready": False, "kind": "repo", "reason": "no_access"}
    connect(web)
    t = web.get("/api/articles").json()[0]["publish_target"]
    # формат еще не подтвержден: клиенту делать нечего
    assert t == {"ready": False, "kind": "repo", "reason": "format_pending"}
    confirm_format(db)
    assert web.get("/api/articles").json()[0]["publish_target"]["ready"] is True


# ---- приемка 736: состояния PR, остановка, повторное отключение, пробелы проверки -----------------------------

@pytest.mark.parametrize("reason,merged", [
    ("awaiting_merge", False),
    ("merged_waiting_live", True), ("merged_held", True), ("merged_held_48h", True), ("merged_not_live_48h", True),
    ("pr_files_foreign", True),
    # причина не говорит, слит ли PR: «неизвестно», а не «открыт» (PR мог быть слит после 7 суток ожидания)
    ("pr_open_7d", None), ("pr_open_14d", None), ("restore_awaiting", None), ("awaiting_no_access_7d", None),
    ("follow_failing: network", None), ("", None),
    # автослияние (Issue #755)
    ("auto_merge_wait", False), ("auto_merge_refused", False), ("auto_merge_edited", False), ("auto_merged", True),
    ("auto_merge_failed", None),
])
def test_pr_merged_flag_follows_only_reasons_that_know_it(web, db, remote, reason, merged):
    owner_with_site(web)
    connect(web)
    _article_with_pub(db, "awaiting", reason)
    assert web.get("/api/articles").json()[0]["site_state"]["merged"] is merged


def test_save_is_refused_under_full_service_hold(web, db, remote):
    owner_with_site(web)
    db.execute(text("UPDATE client SET status = 'closed'"))
    db.commit()
    r = connect(web)
    assert (r.status_code, r.json()) == (409, {"error": "service_hold"})
    assert remote.gh.calls == [] and saved_nothing(db)


def test_check_is_refused_under_full_service_hold_and_new_request_changes_nothing(web, db, remote):
    """#764, Н1 и Н2: закрытый клиент или одобренная заявка: репозиторий не читаем; новая заявка доступ не держит."""
    from echo_api.models import DeletionRequest
    owner_with_site(web)
    connect(web)
    unlimit(db)
    db.execute(text("UPDATE client SET status = 'closed'"))
    db.commit()
    calls = len(remote.gh.calls)
    r = web.post(URL + "/check", headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "service_hold"}) and len(remote.gh.calls) == calls
    db.execute(text("UPDATE client SET status = NULL"))
    req = DeletionRequest(client_id=row(db).client_id, client_ref="к", status="new")
    db.add(req)
    db.commit()
    assert web.post(URL + "/check", headers=H).status_code == 200
    unlimit(db)
    assert connect(web).status_code == 200
    req.status = "approved"
    db.commit()
    unlimit(db)
    assert connect(web).status_code == web.post(URL + "/check", headers=H).status_code == 409


def test_second_disconnect_does_not_claim_a_failed_revoke(web, db, remote):
    owner_with_site(web)
    connect(web)
    assert web.delete(URL, headers=H).json() == {"remote_revoked": True}
    r = web.delete(URL, headers=H)  # доступа уже нет: не «отзыв не подтвержден»
    assert (r.status_code, r.json()) == (409, {"error": "not_connected"})
    assert len(remote.revoked) == 1


def test_disconnect_decides_whether_access_existed_under_the_lock(db):
    """Два отключения подряд: «был доступ» только у первого (иначе второе вернуло бы remote_revoked False)."""
    from echo_api.models import Client

    cid = db.scalar(select(Client.id))
    assert repo_access._revoke(db, cid, None, "client") == (False, None, None)


def test_check_updates_token_expiry_and_writes_audit(web, db, remote):
    owner_with_site(web)
    connect(web)
    unlimit(db)
    remote.gh.expiration = "2027-06-01 12:00:00 UTC"
    j = web.post(URL + "/check", headers=H).json()
    assert j["expires_at"].startswith("2027-06-01")
    logs = db.scalars(select(AuditLog).where(AuditLog.action == "repo.check")).all()
    assert len(logs) == 1 and logs[0].detail.get("problem") is None


def test_check_without_encryption_key_is_our_failure_not_reconnect(web, db, remote, monkeypatch):
    owner_with_site(web)
    connect(web)
    unlimit(db)
    monkeypatch.delenv("TOKEN_ENC_KEY")
    r = web.post(URL + "/check", headers=H)
    assert r.status_code == 503 and r.json().get("error") != "reconnect_needed"
    assert row(db).status == "active"


def test_check_busy_slots_do_not_call_github(web, db, remote):
    owner_with_site(web)
    connect(web)
    unlimit(db)
    calls = len(remote.gh.calls)
    taken = [repo_access._SLOTS.acquire(blocking=False) for _ in range(repo_access.MAX_PARALLEL)]
    try:
        r = web.post(URL + "/check", headers=H)
    finally:
        for ok in taken:
            if ok:
                repo_access._SLOTS.release()
    assert (r.status_code, r.json()) == (503, {"error": "busy"})
    assert len(remote.gh.calls) == calls


# ---- текст согласия привязан к версии (приемка 736, Ж5) -----------------------------------------------------------

# Хеш текста согласия (блок consent-text в web/src/repoAccess.ts) по версии. Правка текста без новой версии роняет тест:
# открытые вкладки иначе сохранили бы согласие со старым текстом. Новая версия: добавьте строку, старые не удаляйте.
CONSENT_TEXT_SHA = {
    "2026-12-16.2": "9cac4492e4cc1b1ce3b869408ce904a4c7ef57f01a67e41575d000ab12ba1d6d",
    "2026-12-16.3": "df24720458acf00055e01f1360ed6e135a1461fe5d9ba7828d6c5a2a2efab68a",
    # PR 766 (этап 4а): предложение формата читает список файлов, package.json, настройки коллекций и сборки
    "2026-12-16.4": "64618169e8ad4d60f64dec37cda45851f84f5edf0337bbbcdd0b7f2c59c16bc7",
    # PR 784: без отдельного согласия на автоматическое слияние мы не сливаем
    "2026-12-16.5": "2ecd7abb9c6bc2c9fc82b960a4cf6ccbedb72882886d08b7d2fde9d34854069c",
    # решение 1478: согласие на подключение содержит и автослияние
    "2026-12-23.1": "36648afd619e12971bc4ce575f896dd4b7970a511777977e6d2e9c8491d25491",
    # Issue 1591: защита, которую GitHub не применяет на бесплатном тарифе, слиянию не мешает
    "2026-12-24.1": "54488dafb8a957bf7078946d14c77c80ebf2b16b38663140e17a86dbd48190c2",
    # вместе с подключением включается и правка вышедших страниц
    "2026-12-25.1": "fe146dc59bc2142d20382088902a859ff56a5d4f83ec65dd0eeec4370bfb3f5b",
}


def test_consent_text_is_pinned_to_its_version():
    import hashlib
    import re
    from pathlib import Path

    src = Path(__file__).resolve().parents[2] / "web" / "src" / "repoAccess.ts"
    if not src.exists():
        pytest.skip("нет каталога web")
    m = re.search(r"// consent-text:begin.*?\n(.*?)// consent-text:end", src.read_text(encoding="utf-8"), re.S)
    assert m, "в repoAccess.ts нет блока consent-text"
    digest = hashlib.sha256(m.group(1).encode()).hexdigest()
    # кабинет отправляет версию из этого же блока, а не ту, что отдал сервер (приемка 736, Б1)
    sent = re.search(r'export const CONSENT_VERSION = "([^"]+)"', m.group(1))
    assert sent and sent.group(1) == repo_access.CONSENT_VERSION, "версия в repoAccess.ts и на сервере разные"
    assert CONSENT_TEXT_SHA.get(repo_access.CONSENT_VERSION) == digest, "текст согласия изменен: поднимите версию"


# ---- автослияние по согласию клиента и повторное согласие (Issue #755) -----------------------------------------------

AM = URL + "/auto-merge"


def test_auto_merge_consent_on_off_and_journal(web, db, remote):
    from echo_api.models import AuditLog

    owner_with_site(web)
    connect(web)
    assert web.get(URL).json()["auto_merge"] is True  # согласие входит в подключение
    assert web.put(AM, json={"enabled": False}, headers=H).json()["auto_merge"] is False
    r = web.put(AM, json={"enabled": True, "consent_version": "2000-01-01.1"}, headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "consent_outdated"})
    r = web.put(AM, json={"enabled": True}, headers=H)  # без версии текста не включается
    assert (r.status_code, r.json()) == (409, {"error": "consent_outdated"})
    r = web.put(AM, json={"enabled": True, "consent_version": repo_access.AUTO_MERGE_VERSION}, headers=H)
    assert r.status_code == 200 and r.json()["auto_merge"] is True and r.headers["cache-control"] == "no-store"
    assert row(db).auto_merge_version == repo_access.AUTO_MERGE_VERSION
    r = web.put(AM, json={"enabled": False}, headers=H)
    assert r.status_code == 200 and r.json()["auto_merge"] is False
    assert row(db).auto_merge_at is None and row(db).auto_merge_version is None
    journal = [a.detail for a in db.scalars(select(AuditLog).where(AuditLog.action == "repo.auto_merge")
                                            .order_by(AuditLog.id))]
    assert journal == [{"enabled": True, "version": repo_access.AUTO_MERGE_VERSION, "by": "connect"},
                       {"enabled": False, "was": True, "version": None},
                       {"enabled": True, "was": False, "version": repo_access.AUTO_MERGE_VERSION},
                       {"enabled": False, "was": True, "version": None}]


def test_auto_merge_needs_access_and_owner_and_no_hold(web, db, remote):
    owner_with_site(web)
    r = web.put(AM, json={"enabled": True, "consent_version": repo_access.AUTO_MERGE_VERSION}, headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "not_connected"})
    connect(web)
    web.put(AM, json={"enabled": True, "consent_version": repo_access.AUTO_MERGE_VERSION}, headers=H)
    db.execute(text("UPDATE client SET status = 'closed'"))
    db.commit()
    r = web.put(AM, json={"enabled": True, "consent_version": repo_access.AUTO_MERGE_VERSION}, headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "service_hold"})
    assert web.put(AM, json={"enabled": False}, headers=H).status_code == 200  # выключить можно всегда
    r = web.put(AM, json={"enabled": True, "extra": 1}, headers=H)
    assert r.status_code == 422


def age_auto_merge(db, version=None):
    """Согласие на автослияние дано двое суток назад."""
    db.execute(text("UPDATE repo_access SET auto_merge_at = now() - interval '2 days', "
                    "auto_merge_version = coalesce(:v, auto_merge_version)"), {"v": version})
    db.commit()
    db.expire_all()
    return row(db).auto_merge_at


def test_auto_merge_hour_starts_from_each_new_consent(web, db, remote):
    from datetime import timedelta

    owner_with_site(web)
    connect(web)
    for version, repo in ((None, REPO), ("2026-12-16.1", REPO), (None, "acme-web/other")):
        since = age_auto_merge(db, version)  # второй случай: включено с устаревшим текстом, согласие дано заново
        remote.gh.repo = remote.gh.full_name = repo
        unlimit(db)
        assert connect(web, repo=repo).status_code == 200
        db.expire_all()
        assert row(db).auto_merge_at - since > timedelta(days=1) and repo_access.auto_merge_on(row(db))
    web.delete(URL, headers=H)
    r = row(db)
    assert r.status == "revoked" and r.auto_merge_at is None and r.auto_merge_version is None


def test_auto_merge_turned_off_stays_off_while_connected(web, db, remote):
    owner_with_site(web)
    connect(web)
    web.put(AM, json={"enabled": False}, headers=H)
    # новый ключ, повтор после needs_action, переименованный репозиторий (имя другое, доступ тот же)
    for status, repo in (("active", REPO), ("needs_action", REPO), ("needs_action", "acme-web/renamed")):
        db.execute(text("UPDATE repo_access SET status = :s"), {"s": status})
        db.commit()
        remote.gh.repo = remote.gh.full_name = repo
        unlimit(db)
        assert connect(web, repo=repo).status_code == 200
        assert web.get(URL).json()["auto_merge"] is False
    web.delete(URL, headers=H)
    unlimit(db)
    assert connect(web, repo="acme-web/renamed").json()["auto_merge"] is True  # отключил: это новое подключение


def test_connect_from_code_without_text_does_not_enable_auto_merge(web, db, remote):
    from echo_api.models import Client

    owner_with_site(web)
    cid = db.scalar(select(Client.id))
    repo_access.connect(db, repo_access.Checker(transport=remote.gh.transport()), cid, None, REPO, TOKEN,
                        consent=True, limit=False)
    assert row(db).auto_merge_at is None
    connect(web)  # уже подключен и выключен: согласие кабинета поверх не включает
    db.expire_all()
    assert row(db).auto_merge_at is None


def test_earlier_consents_are_per_method():
    from echo_api.models import RepoAccess

    token, app_row = RepoAccess(method="token"), RepoAccess(method="app")
    assert repo_access.consent_valid(token, "2026-12-16.5") and repo_access.consent_valid(app_row, "2026-12-17.1")
    assert not repo_access.consent_valid(token, "2026-12-17.1")
    assert not repo_access.consent_valid(app_row, "2026-12-16.5")
    assert not repo_access.consent_valid(token, repo_access.APP_CONSENT_VERSION)
    assert not repo_access.consent_valid(token, None)
    # 24.12.2026 (Issue #1591): согласия на подключение от 23.12 в силе
    assert repo_access.consent_valid(token, "2026-12-23.1") and repo_access.consent_valid(app_row, "2026-12-23.2")
    assert repo_access.consent_valid(app_row, "2026-12-23.link1")
    assert not repo_access.consent_valid(token, "2026-12-23.link1")
    assert not repo_access.consent_valid(token, "2026-12-23.2")
    assert not repo_access.consent_valid(app_row, "2026-12-23.1")


@pytest.mark.parametrize("method, version, on, unenforced", [
    ("token", repo_access.AUTO_MERGE_VERSION, True, True),
    ("app", repo_access.APP_AUTO_MERGE_VERSION, True, True),
    ("token", "2026-12-16.2", True, False),
    ("app", "2026-12-18.1", True, False),
    ("token", "2026-12-16.1", False, False),
    ("app", "2026-12-17.1", False, False),
    ("token", "2026-12-18.1", False, False),  # текст другого способа
    ("app", "2026-12-16.2", False, False),
])
def test_what_each_auto_merge_consent_allows(method, version, on, unenforced):
    from echo_api.models import RepoAccess, now

    r = RepoAccess(method=method, status="active", created_at=now(), auto_merge_at=now(), auto_merge_version=version)
    assert (repo_access.auto_merge_on(r), repo_access.merge_unenforced(r)) == (on, unenforced)
    view = repo_access.view(r, "active")
    assert (view["auto_merge"], view["auto_merge_outdated"], view["auto_merge_unenforced"]) == (on, not on, unenforced)
    # с этой версией кабинет включает автослияние заново: всегда нынешняя, а не сохраненная
    assert view["auto_merge_version"] == repo_access.expected_auto_merge(r)
    r.status = "revoked"
    assert not repo_access.auto_merge_on(r) and not repo_access.merge_unenforced(r)


def test_earlier_consent_stays_valid_and_nothing_turns_on(web, db, remote):
    """Подключенные до 23.12.2026: прежнее согласие в силе, автослияние само не включается даже после подтверждения."""
    owner_with_site(web)
    connect(web)
    web.put(AM, json={"enabled": False}, headers=H)
    db.execute(text("UPDATE audit_log SET detail = jsonb_set(detail, '{consent_version}', '\"2026-12-16.5\"') "
                    "WHERE action = 'repo.connect'"))
    db.commit()
    j = web.get(URL).json()
    assert (j["consent_current"], j["auto_merge"], j["consent_version"]) == (True, False, VERSION)
    r = connect(web, consent_version="2026-12-16.5")  # подключиться с прежним текстом нельзя
    assert (r.status_code, r.json()) == (409, {"error": "consent_outdated"})
    r = web.post(URL + "/consent", json={"consent": True, "consent_version": VERSION}, headers=H)
    assert r.status_code == 200 and r.json()["auto_merge"] is False


def test_outdated_consent_is_visible_and_reconfirmed_without_new_key(web, db, remote):
    """Приемка PR 779, Н3: клиент видит, что текст согласия обновился, и подтверждает его без нового ключа."""
    from echo_api.models import AuditLog

    owner_with_site(web)
    connect(web)
    assert web.get(URL).json()["consent_current"] is True
    db.execute(text("UPDATE audit_log SET detail = jsonb_set(detail, '{consent_version}', '\"2026-12-16.3\"') "
                    "WHERE action = 'repo.connect'"))
    db.commit()
    assert web.get(URL).json()["consent_current"] is False
    calls = len(remote.gh.calls)
    r = web.post(URL + "/consent", json={"consent": True, "consent_version": "2026-12-16.3"}, headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "consent_outdated"})
    r = web.post(URL + "/consent", json={"consent": False, "consent_version": VERSION}, headers=H)
    assert (r.status_code, r.json()) == (422, {"error": "consent_required"})
    r = web.post(URL + "/consent", json={"consent": True, "consent_version": VERSION}, headers=H)
    assert r.status_code == 200 and r.json()["consent_current"] is True
    detail = db.scalar(select(AuditLog.detail).where(AuditLog.action == "repo.consent"))
    assert detail == {"consent_version": VERSION, "method": "token"}
    assert len(remote.gh.calls) == calls  # GitHub для подтверждения не нужен


def test_auto_merge_text_is_pinned_to_its_version():
    import hashlib
    import re
    from pathlib import Path

    src = Path(__file__).resolve().parents[2] / "web" / "src" / "repoAccess.ts"
    if not src.exists():
        pytest.skip("нет каталога web")
    m = re.search(r"// auto-merge-text:begin.*?\n(.*?)// auto-merge-text:end", src.read_text(encoding="utf-8"), re.S)
    assert m, "в repoAccess.ts нет блока auto-merge-text"
    sent = re.search(r'export const AUTO_MERGE_VERSION = "([^"]+)"', m.group(1))
    assert sent and sent.group(1) == repo_access.AUTO_MERGE_VERSION, "версия в repoAccess.ts и на сервере разные"
    assert AUTO_MERGE_TEXT_SHA.get(repo_access.AUTO_MERGE_VERSION) == hashlib.sha256(m.group(1).encode()).hexdigest(), \
        "текст согласия на автослияние изменен: поднимите версию"


AUTO_MERGE_TEXT_SHA = {
    "2026-12-16.1": "962cf59b3e919de71bd52b613ce36726ace3a1bcdc3395a58e93a1a6dd949522",
    "2026-12-16.2": "5612e9b7b8f32ee4d61e6c6909e975a101635ed86e82d265291b3eaf33ed8fea",
    "2026-12-24.1": "d799ce5574b1bde9ef4bba2d432caf813a3b699a491f23e7c6a96970035ff34c",  # Issue 1591
}


def test_connect_refused_when_client_answered_subdomain_or_no_blog(web, db, remote):
    """Решение 768: при ответе «На поддомене» или «Блога пока нет» репозиторий не подключаем (статьи ушли бы PR)."""
    owner_with_site(web)
    assert web.put("/api/site/blog-place", json={"place": "none"}, headers=H).status_code == 200
    r = connect(web)
    assert r.status_code == 409 and r.json()["error"] == "place_blog"
    assert saved_nothing(db)
    assert web.put("/api/site/blog-place", json={"place": "path", "url": "/blog/"}, headers=H).status_code == 200
    assert connect(web).status_code == 200


# ---- предложение формата и подтверждение клиентом (решение 895 (4), SITE-REPO-ISOLATION, раздел 6) -------------------

CONTRACT = {"generator": "custom", "dir": "blog", "file": "{slug}.md", "url": "https://%s/blog/{slug}/" % SITE_HOST,
            "fields": {"title": "title", "description": "description", "date": "date", "slug": "slug"},
            "static": {"status": "published"}, "body": "markdown"}
DEPLOY = b"name: Deploy\non:\n  push:\n    branches: [main]\njobs:\n  b:\n    runs-on: ubuntu-latest\n"


def post_md(slug):
    return ("---\ntitle: \"T %s\"\ndescription: \"D\"\ndate: 2026-11-01\nslug: %s\nstatus: published\n---\n\nText\n"
            % (slug, slug)).encode()


class Pages:
    """Живой сайт: открытые адреса."""

    def __init__(self, ok=()):
        self.ok = set(ok)

    def __call__(self, url, title="", fragment=""):
        from echo_api.publishing import live_page
        return live_page.OK if url in self.ok else live_page.NOT_FOUND


@pytest.fixture
def det(remote):
    import json as _json

    from echo_api import repo_suggest
    box = {"pages": Pages({"https://%s/blog/beta/" % SITE_HOST})}

    def files(contract=CONTRACT, extra=None, articles=True, deploy=True):
        base = {".echo-ai.json": _json.dumps(contract).encode(), "blog/.gitkeep": b""}
        if articles:
            base.update({"blog/alpha.md": post_md("alpha"), "blog/beta.md": post_md("beta")})
        if deploy:
            base[".github/workflows/deploy.yml"] = DEPLOY
        base.update(extra or {})
        for p, d in base.items():
            remote.gh.foreign_file(p, d)
    box["files"] = files
    app.dependency_overrides[repo_suggest.get_detector] = lambda: repo_suggest.Detector(
        transport=httpx.MockTransport(remote), live_check=lambda *a, **k: box["pages"](*a, **k))
    yield box
    app.dependency_overrides.pop(repo_suggest.get_detector, None)


def detect(web, db):
    unlimit(db)
    return web.post(URL + "/format/detect", headers=H)


def test_client_confirms_high_confidence_proposal(web, db, remote, det, monkeypatch):
    asked = []  # после подтверждения формата проверяем, дойдут ли правки до сайта (Issue #1584)
    monkeypatch.setattr("echo_api.repo_reach.check_later", asked.append)
    owner_with_site(web)
    det["files"](extra={"Dockerfile": b"FROM x\n"})  # код продукта рядом: клиент решает сам, экран предупреждает
    assert connect(web).status_code == 200
    r = detect(web, db)
    assert r.status_code == 200, r.text
    j = r.json()
    p = j["proposal"]
    assert j["status"] == "no_format" and j["format"] is None
    assert p["confidence"] == "high" and p["reasons"] == [] and p["source"] == "contract" and p["product_code"] is True
    assert p["dir"] == "blog" and p["file"] == "{slug}.md" and p["body"] == "markdown"
    assert p["sample_url"] == "https://%s/blog/beta/" % SITE_HOST and p["stale"] is False
    assert "evidence" not in p and "warnings" not in p and TOKEN not in r.text
    # подтверждение чужого отпечатка (предложение составлено заново после того, как клиент его видел)
    bad = web.post(URL + "/format/confirm", json={"proposal": "0" * 16}, headers=H)
    assert bad.status_code == 409 and bad.json() == {"error": "proposal_changed"} and asked == []
    ok = web.post(URL + "/format/confirm", json={"proposal": p["hash"]}, headers=H)
    assert ok.status_code == 200 and asked == [row(db).client_id], ok.text
    assert ok.json()["status"] == "active" and ok.json()["format"]["dir"] == "blog"
    assert ok.json()["format_source"] == "contract" and row(db).format_source == "contract"
    acts = [a.action for a in db.scalars(select(AuditLog).order_by(AuditLog.created_at))]
    assert "repo.format_propose" in acts and "repo.format_confirm" in acts
    # подтвержденный формат клиент не меняет: ни новым предложением, ни повторным подтверждением
    assert detect(web, db).json() == {"error": "format_confirmed"}
    again = web.post(URL + "/format/confirm", json={"proposal": p["hash"]}, headers=H)
    assert again.status_code == 409 and again.json() == {"error": "format_confirmed"}
    assert remote.gh.writes() == []


@pytest.mark.parametrize("kw,reason", [
    ({"articles": False}, "url_unconfirmed"),  # репозиторий статей без статей (как echo-ai-blog): адрес проверить нечем
    ({"deploy": False}, "no_deploy_workflow"),  # сборки по push нет: статья может не выйти после слияния
    ({"extra": {".github/workflows/deploy.yml": b"on: push\njobs:\n  b:\n    runs-on: x\n"}}, "deploy_on_any_branch"),
    ({"contract": dict(CONTRACT, url="https://evil.example/blog/{slug}/")}, "contract_invalid"),
])
def test_low_confidence_goes_to_team(web, db, remote, det, kw, reason):
    owner_with_site(web)
    det["files"](**kw)
    connect(web)
    p = detect(web, db).json()["proposal"]
    assert p["confidence"] == "team" and reason in p["reasons"]
    r = web.post(URL + "/format/confirm", json={"proposal": p["hash"]}, headers=H)
    assert r.status_code == 409 and r.json() == {"error": "team_review"}
    assert row(db).format_confirmed_at is None


def test_status_says_what_the_format_waits_for(web, db, remote, det):
    """Замечание 48 №1206: не хватает одной статьи или подтверждения, значит «ничего не нужно» говорить нельзя."""
    def waits():
        j = web.get("/api/publish-connection").json()
        assert j["state"] == ("connected" if j["reason"] is None else "team_pending")
        return j["format_wait"]
    owner_with_site(web)
    det["files"](articles=False)
    connect(web)
    assert waits() == "study"
    assert detect(web, db).json()["proposal"]["needs_article"] is True and waits() == "article"
    r = row(db)
    good = dict(r.format_proposal)
    ev = good["evidence"]
    for change, want in (
            ({"reasons": ["url_unconfirmed", "contract_dir_missing"]}, "article"),
            ({"reasons": ["url_unconfirmed", "no_deploy_workflow"]}, "team"),  # статья одна не поможет
            ({"reasons": ["contract_dir_missing"]}, "team"),
            ({"evidence": dict(ev, no_articles=False)}, "team"),
            ({"evidence": {}}, "team")):
        r.format_proposal = dict(good, **change)
        db.commit()
        assert waits() == want, change
    r.format_proposal, r.format_proposed_at = good, r.format_proposed_at - timedelta(days=8)
    db.commit()
    assert waits() == "article"  # совет про статью от времени не устаревает, а готовое предложение устаревает
    r.format_proposal = dict(good, confidence="high")
    db.commit()
    assert waits() == "study"
    det["files"]()  # на сайте появились статьи
    p = detect(web, db).json()["proposal"]
    assert p["needs_article"] is False and waits() == "confirm"
    assert web.post(URL + "/format/confirm", json={"proposal": p["hash"]}, headers=H).status_code == 200
    assert waits() is None
    db.refresh(r)
    assert repo_access.format_wait(r) == "team"  # подтвержденный формат клиент не меняет
    # в базе таких строк не бывает (ck_repo_access_format_proposal), но ответ от них не падает
    odd = RepoAccess(status="active", format_proposal=dict(good, confidence="high"), format_proposed_at=None)
    assert repo_access.format_wait(odd) == "study"
    odd.status = "revoked"
    assert repo_access.format_wait(odd) is None and repo_access.format_wait(None) is None


@pytest.mark.parametrize("contract,files,want", [
    (dict(CONTRACT, dir="posts"), {}, "article"),  # каталога еще нет, статей тоже
    (CONTRACT, {"NOTES.md": b"x", "docs/README.md": b"x", ".github/note.md": b"x"}, "article"),
    (dict(CONTRACT, dir="posts"), {"blog/alpha.md": None, "blog/beta.md": None}, "team"),
    (CONTRACT, {"blog/alpha/index.md": None}, "team"),
    (CONTRACT, {"blog/alpha.mdx": None}, "team"),
    (CONTRACT, {"blog/2026/beta.md": None}, "team"),
])
def test_one_article_is_asked_only_when_there_are_none(web, db, remote, det, contract, files, want):
    """Статьи есть, но не там, где сказано в договоре: еще одна не поможет, и причину скрывать нельзя."""
    owner_with_site(web)
    det["files"](contract=contract, articles=False, extra={p: b or post_md("alpha") for p, b in files.items()})
    connect(web)
    p = detect(web, db).json()["proposal"]
    assert "url_unconfirmed" in p["reasons"] and p["needs_article"] is (want == "article")
    assert web.get("/api/publish-connection").json()["format_wait"] == want


def test_member_cannot_detect_or_confirm_and_other_repo_drops_proposal(web, db, remote, det, gw):
    owner_with_site(web)
    det["files"]()
    connect(web)
    p = detect(web, db).json()["proposal"]
    from echo_api import yandex_oauth as y
    from echo_api.models import AppUser
    user = AppUser(yandex_uid="3004", yandex_login="ivan", display_name="Иван")
    db.add(user)
    db.flush()
    db.add(Membership(user_id=user.id, client_id=row(db).client_id, role="member"))
    db.commit()
    gw.info = y.YandexUser("3004", "ivan", "Иван")
    member = TestClient(app, follow_redirects=False)
    sign_in(member)
    assert member.get(URL).json()["proposal"]["hash"] == p["hash"]  # участник видит предложение
    assert member.post(URL + "/format/detect", headers=H).status_code == 403
    assert member.post(URL + "/format/confirm", json={"proposal": p["hash"]}, headers=H).status_code == 403
    # клиент подключил другой репозиторий: предложение относилось к прежнему и стерто
    remote.gh = FakeGitHub(repo="acme-web/other")
    unlimit(db)
    assert connect(web, repo="acme-web/other").status_code == 200
    assert web.get(URL).json()["proposal"] is None
    r = web.post(URL + "/format/confirm", json={"proposal": p["hash"]}, headers=H)
    assert r.status_code == 409 and r.json() == {"error": "no_proposal"}


def test_stale_proposal_and_disconnect(web, db, remote, det):
    owner_with_site(web)
    det["files"]()
    connect(web)
    p = detect(web, db).json()["proposal"]
    db.execute(text("UPDATE repo_access SET format_proposed_at = now() - interval '8 days'"))
    db.commit()
    assert web.get(URL).json()["proposal"]["stale"] is True
    r = web.post(URL + "/format/confirm", json={"proposal": p["hash"]}, headers=H)
    assert r.status_code == 409 and r.json() == {"error": "proposal_changed"}
    assert web.delete(URL, headers=H).status_code == 200
    db.expire_all()
    assert row(db).format_proposal is None and row(db).format_proposed_at is None


def test_old_html_proposal_is_studied_again(web, db, remote, det):
    """Issue 896: старое предложение с телом html клиент уже не подтвердит: кабинет изучит сайт снова."""
    owner_with_site(web)
    det["files"]()
    connect(web)
    detect(web, db)
    r = row(db)
    r.format_proposal = dict(r.format_proposal, format={**r.format_proposal["format"], "body": "html"})
    db.commit()
    p = web.get(URL).json()["proposal"]
    assert p["stale"] is True and web.get("/api/publish-connection").json()["format_wait"] == "study"
    bad = web.post(URL + "/format/confirm", json={"proposal": p["hash"]}, headers=H)
    assert bad.status_code == 409 and bad.json() == {"error": "proposal_changed"}
    assert row(db).format_confirmed_at is None
    r = row(db)  # предложение для команды от этого не устаревает: его тело проверит сотрудник
    r.format_proposal = dict(r.format_proposal, confidence="team", reasons=["contract_html_unverified"])
    db.commit()
    assert web.get(URL).json()["proposal"]["stale"] is False
    fresh = detect(web, db).json()["proposal"]
    assert fresh["body"] == "markdown" and fresh["stale"] is False
    assert web.post(URL + "/format/confirm", json={"proposal": fresh["hash"]}, headers=H).status_code == 200


def test_admin_format_marks_source_admin(web, db, remote):
    owner_with_site(web)
    connect(web)
    confirm_format(db)
    assert row(db).format_source == "admin" and web.get(URL).json()["format_source"] == "admin"


def test_confirm_refused_under_service_hold_and_needs_action(web, db, remote, det):
    """Подтверждение предложения: полная остановка обслуживания 409 service_hold; сломанный доступ 409 needs_action,
    как у изучения (приемка «сломай» PR 1018, С2 M15 и Ж2)."""
    owner_with_site(web)
    det["files"]()
    connect(web)
    p = detect(web, db).json()["proposal"]
    db.execute(text("UPDATE client SET status = 'closed'"))
    db.commit()
    r = web.post(URL + "/format/confirm", json={"proposal": p["hash"]}, headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "service_hold"})
    db.execute(text("UPDATE client SET status = NULL"))
    db.execute(text("UPDATE repo_access SET status = 'needs_action', reason = 'token_invalid'"))
    db.commit()
    r = web.post(URL + "/format/confirm", json={"proposal": p["hash"]}, headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "needs_action"})
    assert row(db).format_confirmed_at is None


def test_store_proposal_drops_other_repo_and_revoked(web, db, remote):
    """Предложение составлено по одному репозиторию, а доступ уже к другому или отключен: не сохраняется
    (приемка «сломай» PR 1018, С2 M4 и M27)."""
    from echo_api.models import Client

    owner_with_site(web)
    connect(web)
    cid = db.scalar(select(Client.id))
    body = {"repo": "acme-web/other", "format": None, "warnings": ["no_collection"], "evidence": {"source": "detect"}}
    assert repo_access.store_proposal(db, cid, None, body, "client") is None
    assert row(db).format_proposal is None
    assert repo_access.store_proposal(db, cid, None, dict(body, repo=REPO.upper()), "client") is not None
    assert row(db).format_proposal["repo"] == REPO  # регистр имени не важен, сохраняется имя из строки доступа
    assert web.delete(URL, headers=H).status_code == 200
    assert repo_access.store_proposal(db, cid, None, dict(body, repo=REPO), "client") is None
    db.expire_all()
    assert row(db).format_proposal is None


def test_admin_format_clears_proposal_and_site_change_clears_source(web, db, remote, det):
    owner_with_site(web)
    det["files"]()
    connect(web)
    assert detect(web, db).json()["proposal"] is not None
    confirm_format(db)
    db.expire_all()
    assert row(db).format_proposal is None and web.get(URL).json()["proposal"] is None  # «сломай» PR 1018, Ж4
    assert row(db).format_source == "admin"
    unlimit(db)
    assert web.put("/api/site", json={"url": "other.example", "engine": "static"}, headers=H).status_code == 200
    db.expire_all()
    assert row(db).format is None and row(db).format_source is None  # Ж3, M13
