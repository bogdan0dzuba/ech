"""Правка вышедших страниц (Issue #1359, docs/PAGE-EDIT.md): согласие, PR, слияние, проверка страницы, откат.

Настоящий PostgreSQL, поддельный GitHub и поддельная страница сайта. Имен клиентов здесь нет (решение 83).
"""
import threading
import uuid
from datetime import timedelta

import pytest
from fake_github import REPO, TOKEN, FakeGitHub
from helpers import ORIGIN, sign_in
from sqlalchemy import select, text, update
from test_publisher import make_client, new_article, pub
from test_site_repo_publisher import FORMAT, PATH, SITE, setup_client

from echo_api import page_edit as pe
from echo_api import page_watch, repo_access, site_blog, support
from echo_api.main import app
from echo_api.models import (
    AppUser,
    AuditLog,
    Client,
    Membership,
    PageEdit,
    PageEditSetting,
    PageTask,
    Publication,
    RepoAccess,
    RepoBlobApproval,
    Site,
    now,
)
from echo_api.publishing import live_page
from echo_api.publishing import page_file as pf
from echo_api.publishing.github_repo import blob_sha

URL = SITE + "/blog/kak-vybrat/"
FILE = """---
title: 'Кухни'
pubDate: 2026-01-01  # дата
description: Старое описание
tags:
  - кухни
---

Текст статьи: "как есть".
""".replace("\n", "\r\n").encode()
TITLE, DESCRIPTION = "Как выбрать кухню: таблица размеров", "Размеры шкафов и техники на одном листе"
H = {"Origin": ORIGIN}


class Deps(pe.Deps):
    """GitHub поддельный, страница показывает файл ветки main (сайт собрался), если не сказано иное."""

    def __init__(self, gh):
        self.gh, self.transport = gh, gh.transport()
        self.heads = {}
        self.built = True
        self.seen = []

    def head(self, url):
        self.seen.append(url)
        if url in self.heads:
            return self.heads[url]
        if self.built:
            self.shown = self.gh.branches["main"]["files"].get(PATH)
        got = pf.read(self.shown, {"title": "title", "description": "description"})
        return live_page.Head(live_page.OK, got["title"].value + " | Сайт",
                              got["description"].value if "description" in got else None)


@pytest.fixture
def st(db):
    return make_env(db)


class Env:
    pass


def make_env(db, on=True, data=FILE):
    e = Env()
    e.db = db
    e.gh = FakeGitHub()
    e.gh.foreign_file(PATH, data)
    e.cid, _ = setup_client(db, e.gh)
    e.site = db.scalar(select(Site.id).where(Site.client_id == e.cid))
    e.user = AppUser(yandex_uid="77", yandex_login="owner", display_name="Владелец")
    db.add(e.user)
    db.flush()
    db.add(Membership(user_id=e.user.id, client_id=e.cid, role="owner"))
    db.commit()
    e.uid = e.user.id
    e.deps = Deps(e.gh)
    e.runner = pe.InlineRunner()
    if on:
        pe.set_permission(db, client_id=e.cid, user_id=e.uid, on=True, version=pe.PERMISSION_VERSION)
    e.gh.calls.clear()
    return e


def slot(db):
    """Снять паузу между чтениями: в тестах время не идет."""
    db.execute(update(RepoAccess).values(last_check_at=None))
    db.commit()


def propose(e, title=TITLE, description=DESCRIPTION, url=URL, sha=None):
    slot(e.db)
    if sha is None:
        sha = blob_sha(e.gh.branches["main"]["files"].get(PATH, b""))
    return pe.propose(e.db, client_id=e.cid, user_id=e.uid, url=url, title=title, description=description, file_sha=sha,
                      deps=e.deps)


def approve(e, edit, sha=None):
    return pe.approve(e.db, client_id=e.cid, user_id=e.uid, edit_id=edit.id, sha=sha or edit.preview_sha, deps=e.deps,
                      runner=e.runner)


def again(e, edit):
    """Следующий проход, как его сделал бы обход."""
    e.db.execute(update(PageEdit).where(PageEdit.id == edit.id).values(next_at=now()))
    e.db.commit()
    pe.sweep_once(e.deps)
    return fresh(e, edit)


def fresh(e, edit):
    e.db.rollback()
    e.db.refresh(edit)
    return edit


def refused(code, fn, *a, **kw):
    with pytest.raises(pe.Refused) as r:
        fn(*a, **kw)
    assert r.value.code == code


def main_file(e):
    return e.gh.branches["main"]["files"][PATH]


# ---------- основной путь ----------

def test_owner_agrees_and_the_page_shows_the_new_title(st):
    edit = propose(st)
    assert st.gh.writes() == [] and edit.status == "proposed"
    approve(st, edit)
    fresh(st, edit)
    assert edit.status == "verified" and edit.verified_at and edit.pr_number == 1 and edit.next_at is None
    # байты: изменились только две строки шапки, переводы строк, комментарий и порядок прежние
    was, became = FILE.split(b"\r\n"), main_file(st).split(b"\r\n")
    assert [(a.decode(), b.decode()) for a, b in zip(was, became, strict=True) if a != b] == [
        ("title: 'Кухни'", 'title: "%s"' % TITLE), ("description: Старое описание", 'description: "%s"' % DESCRIPTION)]
    assert blob_sha(main_file(st)) == edit.after_blob and len(st.gh.merges) == 1
    pr = st.gh.prs[1]
    assert pr["head"] == "echo/edit-" + edit.mark and list(st.gh.prs) == [1]
    journal = st.db.scalars(select(AuditLog).where(AuditLog.action.like("page_edit.%")).order_by(AuditLog.id)).all()
    assert [j.action.split(".")[1] for j in journal] == ["permission", "proposed", "approved", "open", "merged",
                                                         "verified"]
    assert not any(TITLE in str(j.detail) or URL in str(j.detail) for j in journal)


def test_rollback_returns_the_same_bytes(st):
    edit = propose(st)
    approve(st, edit)
    back = pe.start_rollback(st.db, client_id=st.cid, user_id=st.uid, edit_id=edit.id, deps=st.deps,
                             runner=st.runner)
    assert fresh(st, back).status == "verified" and main_file(st) == FILE
    assert fresh(st, edit).status == "rolled_back"
    refused("wrong_state", pe.start_rollback, st.db, client_id=st.cid, user_id=st.uid, edit_id=edit.id,
            deps=st.deps, runner=st.runner)
    refused("wrong_state", pe.start_rollback, st.db, client_id=st.cid, user_id=st.uid, edit_id=back.id,
            deps=st.deps, runner=st.runner)


def test_rollback_works_after_permission_is_off(st):
    edit = propose(st)
    approve(st, edit)
    pe.set_permission(st.db, client_id=st.cid, user_id=st.uid, on=False, version=None)
    pe.start_rollback(st.db, client_id=st.cid, user_id=st.uid, edit_id=edit.id, deps=st.deps, runner=st.runner)
    assert main_file(st) == FILE


def test_rollback_does_not_overwrite_a_later_human_edit(st):
    edit = propose(st)
    approve(st, edit)
    later = main_file(st).replace(b"\xd0\xa2\xd0\xb5\xd0\xba\xd1\x81\xd1\x82", "Абзац".encode())
    st.gh.foreign_file(PATH, later)
    n = len(st.gh.writes())
    back = pe.start_rollback(st.db, client_id=st.cid, user_id=st.uid, edit_id=edit.id, deps=st.deps,
                             runner=st.runner)
    fresh(st, back)
    assert (back.status, back.error) == ("stale", "changed_since") and main_file(st) == later
    assert len(st.gh.writes()) == n and fresh(st, edit).status == "verified"


def test_title_only_leaves_the_description_line(st):
    edit = propose(st, description="  старое ОПИСАНИЕ ")  # то же самое: не правка
    assert set(edit.after_tokens) == {"title"}
    approve(st, edit)
    assert "description: Старое описание\r\n".encode() in main_file(st)


# ---------- согласие и разрешение ----------

def test_without_permission_nothing_is_read_or_written(db):
    e = make_env(db, on=False)
    refused("permission_off", propose, e)
    refused("permission_off", pe.read_page, db, client_id=e.cid, url=URL, deps=e.deps)
    refused("consent_outdated", pe.set_permission, db, client_id=e.cid, user_id=e.uid, on=True, version="2020-01-01.1")
    refused("consent_outdated", pe.set_permission, db, client_id=e.cid, user_id=e.uid, on=True, version=None)
    db.add(PageEditSetting(site_id=e.site, client_id=e.cid, enabled=True, version="2020-01-01.1"))  # прежний текст
    db.commit()
    refused("permission_off", propose, e)
    assert e.gh.calls == [] and e.deps.seen == []


def test_article_auto_merge_consent_is_not_enough(db):
    e = make_env(db, on=False)
    repo_access.set_auto_merge(db, e.cid, e.uid, True, repo_access.AUTO_MERGE_VERSION)
    refused("permission_off", propose, e)


def test_proposal_without_approval_never_becomes_a_pr(st):
    edit = propose(st)
    assert pe.sweep_once(st.deps) == 0 and pe.advance(edit.id, st.deps) == "busy"
    refused("preview_changed", approve, st, edit, "0" * 64)
    assert fresh(st, edit).status == "proposed" and st.gh.writes() == []


def test_permission_off_cancels_proposals_and_stops_an_open_pr(st):
    edit = propose(st)
    st.gh.mergeable_state = "blocked"
    approve(st, edit)
    assert (fresh(st, edit).status, edit.error) == ("open", "refused")
    other = st.db  # второе предложение по другой странице
    st.gh.foreign_file(PATH.replace("kak-vybrat", "drugaya"), FILE)
    st.deps.heads[SITE + "/blog/drugaya/"] = live_page.Head("ok", "Кухни", "Старое описание")
    second = propose(st, url=SITE + "/blog/drugaya/", sha=blob_sha(FILE))
    pe.set_permission(other, client_id=st.cid, user_id=st.uid, on=False, version=None)
    assert (fresh(st, second).status, second.error) == ("rejected", "permission_off")
    st.gh.mergeable_state = "clean"
    assert (again(st, edit).status, edit.error) == ("open", "permission_off")
    assert st.gh.merges == [] and main_file(st) == FILE


def test_permission_is_checked_right_before_the_merge(st):
    edit = propose(st)

    def turn_off(method, path):
        if method == "GET" and path.endswith("/pulls/1/files"):
            with st.deps.factory()() as db:
                db.execute(update(PageEditSetting).values(enabled=False))
                db.commit()
    st.gh.on_request = turn_off
    approve(st, edit)
    assert fresh(st, edit).status == "open" and st.gh.merges == [] and main_file(st) == FILE


def test_approval_is_bound_to_the_file_version(st):
    edit = propose(st)
    st.gh.foreign_file(PATH, FILE + b"x")
    approve(st, edit)
    assert (fresh(st, edit).status, edit.error) == ("stale", "changed") and st.gh.writes() == []


def test_file_changed_between_pr_and_merge_is_not_merged(st):
    edit = propose(st)
    st.gh.mergeable_state = "blocked"
    approve(st, edit)
    st.gh.mergeable_state = "clean"
    st.gh.foreign_file(PATH, FILE + b"x")
    assert (again(st, edit).status, edit.error) == ("stale", "changed")
    assert st.gh.merges == [] and main_file(st) == FILE + b"x"
    assert st.gh.prs[1]["state"] == "closed"  # свой запрос закрыт, новая правка не упрется в него
    assert propose(st).status == "proposed"


def test_form_saw_another_version(st):
    refused("stale", propose, st, sha="0" * 40)


def test_expired_proposal(st):
    edit = propose(st)
    st.db.execute(update(PageEdit).values(expires_at=now() - timedelta(seconds=1)))
    st.db.commit()
    assert pe.view(st.db, st.cid)["edits"][0]["status"] == "expired"
    refused("expired", approve, st, edit)
    assert propose(st).status == "proposed"  # место на странице свободно


# ---------- PR владельца и защита ветки ----------

def test_owner_commit_in_the_pr_means_owner_merges(st):
    edit = propose(st)
    st.gh.mergeable_state = "blocked"
    approve(st, edit)
    st.gh.mergeable_state = "clean"
    theirs = FILE.replace("'Кухни'".encode(), "'Кухни от владельца'".encode())
    st.gh.owner_edit(1, PATH, theirs)
    assert (again(st, edit).status, edit.error) == ("open", "edited") and st.gh.merges == []
    st.gh.merge(1)
    assert (again(st, edit).status, edit.error) == ("diverged", "edited")
    assert main_file(st) == theirs


def test_owner_merges_and_then_edits_the_text(st):
    edit = propose(st)
    st.gh.protected = True
    approve(st, edit)
    assert (fresh(st, edit).status, edit.error) == ("open", "protected") and st.gh.merges == []
    st.gh.merge(1)
    st.gh.foreign_file(PATH, main_file(st) + "Еще абзац".encode())
    assert again(st, edit).status == "verified"


def test_owner_closes_the_pr(st):
    edit = propose(st)
    st.gh.protected = True
    approve(st, edit)
    st.gh.close(1)
    assert again(st, edit).status == "closed" and again(st, edit).status == "closed"
    assert main_file(st) == FILE and propose(st).status == "proposed"


def test_old_pr_is_left_to_the_owner(st):
    edit = propose(st)
    st.gh.protected = True
    approve(st, edit)
    st.gh.protected = False
    st.db.execute(update(PageEdit).values(approved_at=now() - timedelta(days=15)))
    st.db.commit()
    assert (again(st, edit).status, edit.error, edit.next_at) == ("open", "pr_old", None) and st.gh.merges == []


# ---------- границы: чужое не правится ----------

@pytest.mark.parametrize("url", [
    SITE, SITE + "/", SITE + "/blog/", SITE + "/blog", SITE + "/about/", SITE + "/blog/a/b/",
    SITE + "/blog/../secret/", SITE + "/blog/%2e%2e/", SITE + "/blog/KAK-VYBRAT/", "https://other.example/blog/kak-vybrat/",
    "https://acme.example.evil.test/blog/kak-vybrat/", "https://user@acme.example/blog/kak-vybrat/",
    "https://acme.example:8443/blog/kak-vybrat/", "http://acme.example/blog/kak-vybrat/", URL + "?a=1",
    "https://[/blog/kak-vybrat/", "", "blog/kak-vybrat",
])
def test_only_pages_of_the_article_format_are_editable(st, url):
    refused("not_in_format", propose, st, url=url, sha=blob_sha(FILE))
    assert st.gh.calls == [] and st.deps.seen == []


@pytest.mark.parametrize("url", [URL, URL[:-1], URL + "#a", "https://ACME.example/blog/kak-vybrat/"])
def test_same_page_spellings(st, url):
    assert propose(st, url=url).url == URL


def test_page_without_file_or_with_two_files(st):
    refused("file_not_found", propose, st, url=SITE + "/blog/net-takoy/", sha=blob_sha(FILE))
    st.gh.foreign_file(PATH.replace(".md", ".mdx"), FILE)
    refused("file_ambiguous", propose, st)


def test_live_page_must_show_what_the_file_says(st):
    head = live_page.Head
    for state, code in ((head("not_found"), "page_not_found"), (head("not_ready"), "page_not_ready"),
                        (head("mismatch"), "page_mismatch"), (head("ok", "Другой заголовок"), "title_not_used"),
                        (head("ok", "Кухни", "Описание темы"), "description_not_used"),
                        (head("ok", "Кухни", None), "description_not_used")):
        st.deps.heads[URL] = state
        refused(code, propose, st)
    assert st.gh.writes() == []
    seen = pe_read(st)
    assert seen["title"] == "Кухни" and seen["description_editable"] is False
    assert propose(st, description=None).status == "proposed"


def pe_read(e):
    slot(e.db)
    return pe.read_page(e.db, client_id=e.cid, url=URL, deps=e.deps)


def test_bad_values_and_no_change(st):
    refused("bad_value", propose, st, title='a "b"')
    refused("bad_value", propose, st, description="")
    refused("no_change", propose, st, title="«Кухни»".strip("«»"), description=None)
    refused("no_change", propose, st, title=None, description=None)


def test_another_client_cannot_touch_the_edit(st):
    edit = propose(st)
    other = make_client(st.db, slug="other", site="https://other.example")
    for fn, kw in ((pe.approve, {"sha": edit.preview_sha, "deps": st.deps, "runner": st.runner, "user_id": st.uid}),
                   (pe.reject, {"user_id": st.uid}),
                   (pe.start_rollback, {"deps": st.deps, "runner": st.runner, "user_id": st.uid}),
                   (pe.check, {"deps": st.deps, "runner": st.runner})):
        refused("not_found", fn, st.db, client_id=other, edit_id=edit.id, **kw)
    assert pe.view(st.db, other)["edits"] == [] and pe.view(st.db, other)["available"] is False
    refused("not_found", pe.reject, st.db, client_id=st.cid, user_id=st.uid, edit_id="../x")


# ---------- доступ, остановка, другой репозиторий ----------

def test_disconnect_turns_permission_off(st):
    waiting = propose(st)
    repo_access.revoke(st.db, st.cid, st.uid)
    assert not pe.enabled(st.db, st.site) and fresh(st, waiting).status == "rejected"
    refused("no_access", approve_raw, st, waiting)


def approve_raw(e, edit):
    e.db.execute(update(PageEdit).where(PageEdit.id == edit.id).values(status="proposed"))
    e.db.execute(update(PageEditSetting).values(enabled=True, version=pe.PERMISSION_VERSION))
    e.db.commit()
    return approve(e, edit)


def test_another_repository_stops_edits_of_the_previous_one(st):
    edit = propose(st)
    st.gh.protected = True
    approve(st, edit)
    second = FakeGitHub(repo="acme-web/second")
    second.repo_id = 7002
    second.foreign_file(PATH, FILE)
    repo_access.connect(st.db, repo_access.Checker(transport=second.transport()), st.cid, st.uid, "acme-web/second",
                        "github_pat_" + "B2" * 20, consent=True, limit=False,
                        consent_version=repo_access.CONSENT_VERSION)
    assert (fresh(st, edit).status, edit.error) == ("failed", "repo_changed") and not pe.enabled(st.db, st.site)
    second.calls.clear()
    assert pe.advance(edit.id, st.deps) == "busy" and second.calls == []


def test_new_token_for_the_same_repository_keeps_the_permission(st):
    repo_access.connect(st.db, repo_access.Checker(transport=st.gh.transport()), st.cid, st.uid, "acme-web/site",
                        "github_pat_" + "B2" * 20, consent=True, limit=False,
                        consent_version=repo_access.CONSENT_VERSION)
    assert pe.enabled(st.db, st.site)


def test_site_change_turns_permission_off(st):
    edit = propose(st)
    st.gh.protected = True
    approve(st, edit)
    assert repo_access.on_site_changed(st.db, st.cid, "https://new.example", st.uid)
    st.db.commit()
    assert (fresh(st, edit).status, edit.error) == ("failed", "site_changed") and not pe.enabled(st.db, st.site)


def test_stopped_client_gets_nothing(st, monkeypatch):
    edit = propose(st)
    st.db.execute(update(Client).where(Client.id == st.cid).values(site_off_at=now()))
    st.db.commit()
    for fn in (lambda: propose(st), lambda: approve(st, edit)):
        with pytest.raises(pe.Refused) as r:
            fn()
        assert r.value.code == "service_hold"
    st.db.execute(update(PageEdit).values(status="opening", next_at=now()))
    st.db.commit()
    n = len(st.gh.calls)
    assert (again(st, edit).status, edit.error) == ("failed", "service_hold") and len(st.gh.calls) == n


def test_restored_database_writes_nothing(st):
    edit = propose(st)
    st.db.execute(text("UPDATE publisher_guard SET hold_since = now(), hold_reason = 'manual' WHERE id = 1"))
    st.db.commit()
    refused("restore_hold", approve, st, edit)
    assert st.gh.writes() == []


# ---------- сбои и повторы ----------

@pytest.mark.parametrize("method, rx", [
    ("POST", r"/git/refs$"), ("PUT", r"/contents/"), ("POST", r"/pulls$"), ("PUT", r"/merge$"),
])
@pytest.mark.parametrize("lost", [False, True])
def test_github_failure_is_retried_without_a_second_pr(st, method, rx, lost):
    edit = propose(st)
    (st.gh.fail_after if lost else st.gh.fail).append((method, rx, 502))
    approve(st, edit)
    fresh(st, edit)
    assert edit.status in ("opening", "open") and edit.next_at is not None
    st.gh.fail.clear()
    st.gh.fail_after.clear()
    again(st, edit)
    again(st, edit)
    assert edit.status == "verified" and len(st.gh.prs) == 1 and blob_sha(main_file(st)) == edit.after_blob


def test_github_is_down_for_long(st):
    edit = propose(st)
    st.gh.fail.append(("GET", ".*", 503))
    approve(st, edit)
    for _ in range(pe.OPEN_TRIES):
        again(st, edit)
    assert (edit.status, edit.error) == ("failed", "github_unavailable") and st.gh.writes() == []


def test_revoked_token_asks_for_reconnect(st):
    edit = propose(st)
    st.gh.fail.append(("GET", ".*", 401))
    approve(st, edit)
    assert (fresh(st, edit).status, edit.error) == ("failed", "token_invalid")
    assert repo_access.state(st.db, st.cid) == "needs_action"


def test_site_not_rebuilt_yet_then_alert(st):
    st.deps.head(URL)
    st.deps.built = False
    edit = propose(st)
    approve(st, edit)
    st.db.execute(update(PageEdit).values(merged_at=now()))  # поддельный GitHub ставит время слияния из прошлого
    st.db.commit()
    assert (again(st, edit).status, edit.error) == ("merged", None) and edit.next_at is not None
    st.db.execute(update(PageEdit).values(merged_at=now() - timedelta(hours=49)))
    st.db.commit()
    assert (again(st, edit).status, edit.error) == ("merged", "not_live")
    st.db.execute(update(PageEdit).values(merged_at=now() - timedelta(days=15)))
    st.db.commit()
    assert (again(st, edit).error, edit.next_at) == ("not_live", None)
    st.deps.built = True
    st.db.execute(update(PageEdit).values(checked_at=None))
    st.db.commit()
    pe.check(st.db, client_id=st.cid, edit_id=edit.id, deps=st.deps, runner=st.runner)
    assert fresh(st, edit).status == "verified"


def test_shorter_title_is_not_confused_with_the_old_one(st):
    e = PageEdit(before_title="Кухни: размеры", after_title="Кухни", before_description=None, after_description=None)
    assert not pe.shows(e, live_page.Head("ok", "Кухни: размеры | Сайт"))
    assert pe.shows(e, live_page.Head("ok", "Кухни | Сайт"))


def test_two_passes_at_once_make_one_merge(st):
    edit = propose(st)
    st.runner = Hold()
    approve(st, edit)
    gate = threading.Barrier(2)

    def go():
        gate.wait()
        pe.advance(edit.id, st.deps)
    threads = [threading.Thread(target=go) for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert fresh(st, edit).status == "verified" and len(st.gh.merges) == 1 and len(st.gh.prs) == 1


class Hold:
    def submit(self, fn):
        pass


def test_double_approve_is_one_approval(st):
    edit = propose(st)
    st.runner = Hold()
    approve(st, edit)
    refused("not_proposed", approve, st, edit)


# ---------- пределы ----------

def test_one_open_edit_per_page(st):
    propose(st)
    refused("already_open", propose, st)


def test_limits(st, monkeypatch):
    edit = propose(st)
    monkeypatch.setattr(pe, "MAX_PER_DAY", 0)
    refused("daily_limit", approve, st, edit)
    monkeypatch.setattr(pe, "MAX_PER_DAY", 10)
    monkeypatch.setattr(pe, "MAX_ACTIVE", 0)
    refused("in_progress", approve, st, edit)
    monkeypatch.setattr(pe, "MAX_OPEN", 1)
    refused("too_many_open", propose, st)
    monkeypatch.setattr(pe, "MAX_PER_HOUR", 1)
    refused("rate_limited", propose, st)
    assert st.gh.writes() == []


def test_reads_are_rate_limited(st):
    pe_read(st)
    refused("rate_limited", pe.read_page, st.db, client_id=st.cid, url=URL, deps=st.deps)


# ---------- стык со статьями, блогом и очередью ----------

def test_our_publication_knows_the_new_file_version(st):
    aid = new_article(st.db, st.cid)
    p = pub(st.db, aid)
    p.status, p.repo_blob_sha = "published", blob_sha(FILE)
    st.db.commit()
    edit = propose(st)
    approve(st, edit)
    st.db.expire_all()
    assert st.db.scalar(select(Publication.repo_blob_sha).where(Publication.id == p.id)) == fresh(st, edit).after_blob


def test_own_blog_delivery_accepts_the_agreed_version(db, monkeypatch):
    e = make_env(db)
    monkeypatch.setattr(site_blog, "REPO_ID", 7001)
    monkeypatch.setattr(site_blog, "blog_path", lambda path: True)
    edit = propose(e)
    approve(e, edit)
    assert db.scalar(select(RepoBlobApproval)) is None  # репозиторий клиента: выкладываем не мы
    db.execute(update(RepoAccess).values(method="app", installation_id=1, repository_id=7001, token_enc=None,
                                         token_last4=None))
    db.commit()
    for _ in range(2):  # повтор прохода ничего не ломает
        pe._Pass(db, edit.id, e.deps)._known_file()
        db.commit()
    fresh(e, edit)
    row = db.scalar(select(RepoBlobApproval))
    assert (row.state, row.path, row.base_sha, row.blob_sha, row.decided_by) == (
        "approved", PATH, edit.before_blob, edit.after_blob, e.uid)


def test_queue_item_goes_to_work_and_then_done(st, monkeypatch):
    got = []

    def decide(db, client_id, url, kind, status, user_id):
        got.append(url)
        if not url.endswith("vybrat"):
            raise page_watch.WatchError("not_in_queue", 409)
        db.add(PageTask(client_id=client_id, url=url, kind=kind, status=status, decided_by=user_id))
        db.commit()
    monkeypatch.setattr(page_watch, "decide", decide)
    approve(st, propose(st))
    st.db.expire_all()
    task = st.db.scalar(select(PageTask))
    assert got == [URL, URL[:-1]] and (task.url, task.kind, task.status) == (URL[:-1], "title", "done")


# ---------- кабинет ----------

@pytest.fixture
def cabinet(web, db, gw):
    gh = FakeGitHub()
    gh.foreign_file(PATH, FILE)
    deps = Deps(gh)
    app.dependency_overrides[pe.get_deps] = lambda: deps
    app.dependency_overrides[pe.get_runner] = lambda: pe.InlineRunner()
    sign_in(web)
    assert web.put("/api/site", json={"url": SITE, "engine": "static"}, headers=H).status_code == 200
    cid = uuid.UUID(web.get("/api/me").json()["client"]["id"])
    repo_access.connect(db, repo_access.Checker(transport=gh.transport()), cid, None, REPO, TOKEN, consent=True,
                        limit=False, consent_version=repo_access.CONSENT_VERSION)
    repo_access.set_format(db, cid, FORMAT, None)
    slot(db)
    yield web, gh, cid
    app.dependency_overrides.pop(pe.get_deps, None)
    app.dependency_overrides.pop(pe.get_runner, None)


def test_cabinet_flow(cabinet, db):
    web, gh, cid = cabinet
    base = "/api/site/page-edit"
    v = web.get(base).json()
    assert (v["available"], v["enabled"], v["url_pattern"]) == (True, False, FORMAT["url"]) and v["edits"] == []
    assert web.post(base + "/read", json={"url": URL}, headers=H).json() == {"error": "permission_off"}
    assert web.put(base + "/permission", json={"enabled": True, "version": "x"}, headers=H).status_code == 409
    v = web.put(base + "/permission", json={"enabled": True, "version": v["version"]}, headers=H).json()
    assert v["enabled"] is True
    page = web.post(base + "/read", json={"url": URL}, headers=H).json()
    assert (page["title"], page["description"], page["description_editable"]) == ("Кухни", "Старое описание", True)
    r = web.post(base + "/proposals", json={"url": URL, "title": TITLE, "file_sha": page["file_sha"]}, headers=H)
    assert r.status_code == 429 and r.headers["Retry-After"] == "10"
    slot(db)
    v = web.post(base + "/proposals", json={"url": URL, "title": TITLE, "file_sha": page["file_sha"]}, headers=H).json()
    edit = v["edits"][0]
    assert edit["can_approve"] and edit["before_title"] == "Кухни" and edit["pr_url"] is None
    v = web.post(base + "/%s/approve" % edit["id"], json={"preview_sha": edit["preview_sha"]}, headers=H).json()
    done = v["edits"][0]
    assert done["status"] == "verified" and done["can_rollback"] and done["pr_url"].endswith("/acme-web/site/pull/1")
    v = web.post(base + "/%s/rollback" % edit["id"], headers=H).json()
    assert [x["status"] for x in v["edits"]] == ["verified", "rolled_back"]
    assert gh.branches["main"]["files"][PATH] == FILE


def test_member_only_reads(cabinet, db):
    web, gh, cid = cabinet
    db.execute(update(Membership).where(Membership.client_id == cid).values(role="member"))
    db.commit()
    gh.calls.clear()
    base = "/api/site/page-edit"
    assert web.get(base).status_code == 200
    some = str(uuid.uuid4())
    for method, path, body in (("PUT", "/permission", {"enabled": False}), ("POST", "/read", {"url": URL}),
                               ("POST", "/proposals", {"url": URL, "title": "x", "file_sha": "0"}),
                               ("POST", "/%s/approve" % some, {"preview_sha": "0"}),
                               ("POST", "/%s/reject" % some, None),
                               ("POST", "/%s/rollback" % some, None), ("POST", "/%s/check" % some, None)):
        assert web.request(method, base + path, json=body, headers=H).status_code == 403, path
        assert web.request(method, base + path, json=body).status_code == 403  # без Origin
    assert gh.calls == []


def test_support_reads_only():
    assert "/api/site/page-edit" in support.ALLOWED_GET


def test_consent_text_is_pinned():
    """Текст согласия меняется только вместе с версией: прежние согласия с новым текстом не действуют."""
    import hashlib
    from pathlib import Path

    src = (Path(__file__).resolve().parents[2] / "web/src/pageEdit.ts").read_text(encoding="utf-8")
    block = src.split("// page-edit-text:begin\n")[1].split("// page-edit-text:end")[0]
    assert pe.PERMISSION_VERSION in src
    assert (pe.PERMISSION_VERSION, hashlib.sha256(block.encode()).hexdigest()) == (
        "2026-12-22.1", "8338aaaa89077feed74ad13dd6395c00bc58f5d547241948087548910a01e3c6")
