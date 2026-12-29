"""Правка вышедших страниц (Issue #1359, docs/PAGE-EDIT.md): согласие, PR, слияние, проверка страницы, откат.

Настоящий PostgreSQL, поддельный GitHub и поддельная страница сайта. Имен клиентов здесь нет (решение 83).
"""
import base64
import json
import re
import threading
import time
import uuid
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fake_github import REPO, TOKEN, FakeGitHub
from helpers import ORIGIN, sign_in
from sqlalchemy import select, text, update
from test_publisher import make_client, new_article, pub, variant
from test_site_repo_publisher import FORMAT, PATH, SITE, setup_client

from echo_api import github_app, page_watch, repo_access, site_blog, support
from echo_api import page_edit as pe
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
from echo_api.publishing import live_page, page_repo
from echo_api.publishing import page_file as pf
from echo_api.publishing.github_repo import GitHubClient, blob_sha
from echo_api.publishing.page_repo import PageRepo, PageRepoError
from echo_api.publishing.repo_format import RepoFormat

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


@pytest.fixture(autouse=True)
def only_the_button_decides(monkeypatch):
    """Здесь решает кнопка и ее тексты, подключение само ничего не включает. Как включает: test_page_edit_default."""
    monkeypatch.setattr(pe, "_by_connection", lambda db, site_id: False)


class Env:
    pass


SEEN = {"repo": REPO, "site_url": SITE}  # что кабинет показал рядом с текстом разрешения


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
        pe.set_permission(db, client_id=e.cid, user_id=e.uid, on=True, version=pe.PERMISSION_VERSION, **SEEN)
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
    refused("consent_outdated", pe.set_permission, db, client_id=e.cid, user_id=e.uid, on=True,
            version="2020-01-01.1", **SEEN)
    refused("consent_outdated", pe.set_permission, db, client_id=e.cid, user_id=e.uid, on=True, version=None, **SEEN)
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
    assert (again(st, edit).status, edit.error) == ("failed", "service_hold") and st.gh.writes() == []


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


# ---------- гонки с кабинетом ----------

def during(st, rx, fn, times=1):
    """Вмешаться, когда проход дошел до этого запроса к GitHub."""
    left = [times]

    def hook(method, path):
        if left[0] and re.search(rx, "%s %s" % (method, path)):
            left[0] -= 1
            with st.deps.factory()() as db:
                fn(db)
                db.commit()
    st.gh.on_request = hook


def second_repo():
    gh = FakeGitHub(repo="acme-web/second")
    gh.repo_id = 7002
    gh.foreign_file(PATH, FILE)
    return gh


def connect_second(st, gh, db):
    repo_access.connect(db, repo_access.Checker(transport=gh.transport()), st.cid, st.uid, "acme-web/second",
                        "github_pat_" + "B2" * 20, consent=True, limit=False,
                        consent_version=repo_access.CONSENT_VERSION)


@pytest.mark.parametrize("rx", [r"GET .*/pulls/1/files$", r"POST .*/pulls$"])
def test_repository_replaced_during_the_pass(st, rx):
    """Снятая правка не оживает, а новый исправный доступ не получает чужой номер PR."""
    edit, second = propose(st), second_repo()
    during(st, rx, lambda db: connect_second(st, second, db))
    approve(st, edit)
    assert (fresh(st, edit).status, edit.error) == ("failed", "repo_changed") and st.gh.merges == []
    st.gh.on_request = None
    st.db.execute(text("UPDATE repo_access SET format = :f, format_confirmed_at = now()"), {"f": json.dumps(FORMAT)})
    st.db.execute(update(PageEdit).values(status="open", pr_number=1, next_at=now()))  # даже если бы ожила
    st.db.commit()
    second.calls.clear()
    st.deps.transport = second.transport()
    assert again(st, edit).status == "open" and second.calls == []
    assert repo_access.state(st.db, st.cid) == "active"


def test_disconnect_during_the_pass(st):
    edit = propose(st)
    during(st, r"GET .*/pulls/1/files$", lambda db: repo_access.revoke(db, st.cid, st.uid))
    approve(st, edit)
    assert (fresh(st, edit).status, edit.error) == ("failed", "disconnected") and st.gh.merges == []


def test_permission_off_while_reading_opens_no_pr(st):
    edit = propose(st)
    during(st, r"GET .*/contents/", lambda db: pe.set_permission(
        db, client_id=st.cid, user_id=st.uid, on=False, version=None))
    approve(st, edit)
    assert (fresh(st, edit).status, edit.error) == ("failed", "permission_off") and st.gh.writes() == []


def test_permission_turned_on_again_does_not_revive_old_approvals(st):
    edit = propose(st)
    st.gh.mergeable_state = "blocked"
    approve(st, edit)
    for on in (False, True):
        pe.set_permission(st.db, client_id=st.cid, user_id=st.uid, on=on, version=pe.PERMISSION_VERSION, **SEEN)
    st.gh.mergeable_state = "clean"
    assert (again(st, edit).status, edit.error) == ("open", "permission_off") and st.gh.merges == []
    st.gh.merge(1)  # владелец слил сам: ведем дальше
    assert again(st, edit).status == "verified"


def test_turning_on_twice_keeps_approvals(st):
    edit = propose(st)
    st.gh.mergeable_state = "blocked"
    approve(st, edit)
    pe.set_permission(st.db, client_id=st.cid, user_id=st.uid, on=True, version=pe.PERMISSION_VERSION, **SEEN)
    st.gh.mergeable_state = "clean"
    assert again(st, edit).status == "verified"


def test_connect_and_proposals_do_not_deadlock(st):
    """Подключение и предложение берут строки в одном порядке: клиент, сайт, доступ, правка."""
    errors, gate = [], threading.Barrier(2)

    def both(fn):
        def go():
            gate.wait()
            for _ in range(6):
                try:
                    with st.deps.factory()() as db:
                        fn(db)
                        db.commit()
                except (pe.Refused, repo_access.ConnectError):
                    pass
                except Exception as e:  # noqa: BLE001
                    errors.append(repr(e))
        return threading.Thread(target=go)

    def locked(db):
        pe._lock(db, st.site)
        time.sleep(0.05)
        n = uuid.uuid4().hex
        db.add(PageEdit(client_id=st.cid, site_id=st.site, kind="edit", url=URL, slug="a", repo="a/b", path=n,
                        before_title="a", after_title="b", before_tokens={}, after_tokens={}, before_blob="0" * 40,
                        after_blob="1" * 40, preview_sha="", mark=n, status="closed", expires_at=now()))
        db.flush()

    def connect(db):
        db.execute(select(Site.id).where(Site.client_id == st.cid).with_for_update())
        time.sleep(0.05)
        pe.on_access_lost(db, st.cid, st.uid, "repo_changed")
    threads = [both(locked), both(connect)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert errors == []


def test_revoke_takes_the_site_first(st):
    """Отключение не держит доступ, ожидая сайт: connect берет их в обратном порядке."""
    with st.deps.factory()() as held:
        held.execute(select(Site.id).where(Site.client_id == st.cid).with_for_update())

        def revoke():
            with st.deps.factory()() as db:
                repo_access.revoke(db, st.cid, st.uid)
        t = threading.Thread(target=revoke)
        t.start()
        time.sleep(0.4)
        held.execute(text("SET LOCAL lock_timeout = '2s'"))
        held.execute(select(RepoAccess.id).where(RepoAccess.client_id == st.cid).with_for_update())
        held.rollback()
        t.join()
    assert repo_access.state(st.db, st.cid) == "none"


def test_revoke_and_site_change_do_not_deadlock(st):
    """Смена адреса берет клиента, потом сайт. Отключение в том же порядке: пока ждет клиента, сайт не держит."""
    with st.deps.factory()() as held:
        held.execute(select(Client.id).where(Client.id == st.cid).with_for_update())

        def revoke():
            with st.deps.factory()() as db:
                repo_access.revoke(db, st.cid, st.uid)
        t = threading.Thread(target=revoke)
        t.start()
        time.sleep(0.4)
        held.execute(text("SET LOCAL lock_timeout = '2s'"))
        held.execute(select(Site.id).where(Site.client_id == st.cid).with_for_update())
        held.rollback()
        t.join()
    assert repo_access.state(st.db, st.cid) == "none"


def test_permission_is_not_given_to_a_repository_connected_meanwhile(st, monkeypatch):
    pe.set_permission(st.db, client_id=st.cid, user_id=st.uid, on=False, version=None)
    real, second = pe._lock, second_repo()

    def swap(db, site_id):
        monkeypatch.setattr(pe, "_lock", real)
        with st.deps.factory()() as other:
            connect_second(st, second, other)
            repo_access.set_format(other, st.cid, FORMAT, None, html_checked=True)
            other.commit()
        real(db, site_id)
    monkeypatch.setattr(pe, "_lock", swap)
    refused("place_changed", pe.set_permission, st.db, client_id=st.cid, user_id=st.uid, on=True,
            version=pe.PERMISSION_VERSION, **SEEN)
    st.db.rollback()
    assert not pe.enabled(st.db, st.site)


def test_permission_from_an_old_tab_is_not_for_the_new_repository(st):
    """Вкладка открыта с прежним репозиторием; новый к запросу уже подключен (Issue #1563)."""
    old = pe.view(st.db, st.cid)
    assert {k: old[k] for k in SEEN} == SEEN
    connect_second(st, second_repo(), st.db)
    repo_access.set_format(st.db, st.cid, FORMAT, None, html_checked=True)
    ask = dict(client_id=st.cid, user_id=st.uid, on=True, version=pe.PERMISSION_VERSION)
    refused("place_changed", pe.set_permission, st.db, **ask, **SEEN)
    st.db.rollback()
    assert not pe.enabled(st.db, st.site)
    new = pe.view(st.db, st.cid)
    pe.set_permission(st.db, **ask, repo=new["repo"], site_url=new["site_url"])
    assert new["repo"] == "acme-web/second" and pe.enabled(st.db, st.site)


def test_permission_from_an_old_tab_is_not_for_the_new_site(db):
    e = make_env(db, on=False)
    ask = dict(client_id=e.cid, user_id=e.uid, on=True, version=pe.PERMISSION_VERSION)
    refused("place_changed", pe.set_permission, db, **ask, repo=REPO, site_url="https://old.example")
    db.rollback()
    for seen in ({}, {"repo": REPO}, {"site_url": SITE}):  # кабинет прежней сборки
        refused("consent_outdated", pe.set_permission, db, **ask, **seen)
    assert not pe.enabled(db, e.site)
    pe.set_permission(db, client_id=e.cid, user_id=e.uid, on=False, version=None)  # выключить можно из любой вкладки


def test_next_edit_of_the_page_closes_the_previous_one(st):
    one = propose(st)
    st.deps.built = False
    approve(st, one)
    assert fresh(st, one).status == "merged"
    st.deps.built = True
    two = propose(st, title="Еще лучше", description=None)
    approve(st, two)
    assert fresh(st, two).status == "verified"
    assert (fresh(st, one).status, one.error, one.next_at) == ("replaced", None, None)


def test_rollback_of_the_next_edit_revives_the_replaced_one(st):
    """Файл снова такой, каким его сделала первая правка: ее видно на странице и ее можно вернуть кнопкой."""
    one = propose(st)
    st.deps.built = False
    approve(st, one)
    two = propose_next(st, "Еще лучше")
    assert fresh(st, one).status == "replaced"
    back = rollback(st, two)
    assert [fresh(st, x).status for x in (one, two, back)] == ["merged", "rolled_back", "merged"]
    st.deps.built = True
    assert again(st, one).status == "verified"
    assert {v["id"]: v["can_rollback"] for v in pe.view(st.db, st.cid)["edits"]}[str(one.id)]
    rollback(st, one)
    assert main_file(st) == FILE


def propose_next(st, title):
    """Вторая правка той же страницы, пока сайт еще не собрался после первой."""
    got = pf.read(main_file(st), {"title": "title", "description": "description"})
    st.deps.heads[URL] = live_page.Head("ok", got["title"].value, got["description"].value)
    edit = propose(st, title=title, description=None)
    del st.deps.heads[URL]
    approve(st, edit)
    return edit


def test_next_edit_leaves_other_sites_pages_and_live_values_alone(st):
    """Замененной считается только правка этого файла этого сайта, значений которой в нем больше нет."""
    kept = propose(st, title=None)
    st.deps.built, st.deps.shown = False, FILE
    approve(st, kept)
    other = make_client(st.db, slug="page-edit-foreign")
    site = st.db.scalar(select(Site.id).where(Site.client_id == other))

    def copy(**over):
        row = {c.name: getattr(kept, c.name) for c in PageEdit.__table__.columns}
        row.update(id=uuid.uuid4(), after_tokens={"title": '"Давно"'}, next_at=None, status="merged", **over)
        st.db.add(PageEdit(**row))
        st.db.commit()
        return st.db.get(PageEdit, row["id"])
    foreign = copy(client_id=other, site_id=site)
    neighbor = copy(path=PATH.replace("kak-vybrat", "drugaya"))
    gone = copy()
    propose_next(st, "Еще лучше")
    assert [fresh(st, x).status for x in (kept, foreign, neighbor, gone)] == ["merged", "merged", "merged", "replaced"]
    # возврат оживляет только правку этого файла этого сайта
    two = st.db.scalar(select(PageEdit).where(PageEdit.after_title == "Еще лучше"))
    for x in (foreign, neighbor):
        x.status, x.after_blob = "replaced", two.before_blob
    st.db.commit()
    later = copy()  # заменена позже, но файл был другим
    later.status, later.after_blob, later.merged_at = "replaced", "f" * 40, now()
    gone.merged_at = now() - timedelta(days=1)
    st.db.commit()
    rollback(st, two)
    assert [fresh(st, x).status for x in (foreign, neighbor, later, gone)] == ["replaced"] * 3 + ["merged"]


def test_lease_keeps_the_second_pass_out(st):
    edit = propose(st)
    st.runner = Hold()
    approve(st, edit)
    seen = []
    during(st, r"POST .*/pulls$", lambda db: seen.append((pe.advance(edit.id, st.deps), pe.due(db))))
    pe.advance(edit.id, st.deps)
    assert seen == [("busy", [])] and fresh(st, edit).status == "verified" and edit.lease_until is None


def test_file_replaced_between_reading_and_writing(st):
    edit = propose(st)
    st.gh.on_request = lambda method, path: st.gh.branches["main"]["files"].update({PATH: FILE + b"x"}) \
        if method == "POST" and path.endswith("/git/refs") else None
    approve(st, edit)
    assert fresh(st, edit).status in ("failed", "stale") and st.gh.prs == {} and main_file(st) == FILE + b"x"


def test_file_replaced_right_before_the_merge(st):
    """Все проверки PR прошли, файл в main сменился последним: второе чтение прямо перед слиянием это видит."""
    edit = propose(st)
    reached = []

    def hook(method, path):
        if method == "GET" and path.endswith("/rules/branches/main"):
            reached.append(path)
            st.gh.branches["main"]["files"][PATH] = FILE + b"x"
    st.gh.on_request = hook
    approve(st, edit)
    assert reached and (fresh(st, edit).status, edit.error) == ("stale", "changed")
    assert st.gh.merges == [] and main_file(st) == FILE + b"x"


@pytest.mark.parametrize("order", ["site", "erase"])
def test_pass_and_the_client_row_do_not_deadlock(st, monkeypatch, order):
    """Смена адреса и удаление данных держат строку клиента и идут к правкам; проход пишет правку и журнал."""
    edit = propose(st)
    st.gh.mergeable_state = "blocked"
    errors, in_pass, real = [], threading.Event(), pe._audit

    def slow(db, client_id, user_id, event, *a, **kw):
        if event == "open":
            in_pass.set()
            time.sleep(0.6)
        return real(db, client_id, user_id, event, *a, **kw)
    monkeypatch.setattr(pe, "_audit", slow)

    def other():
        in_pass.wait(10)
        try:
            with st.deps.factory()() as db:
                db.execute(select(Client.id).where(Client.id == st.cid).with_for_update())
                if order == "site":
                    db.execute(select(Site.id).where(Site.client_id == st.cid).with_for_update())
                    pe.on_access_lost(db, st.cid, st.uid, "site_changed")
                else:
                    db.execute(text("DELETE FROM page_edit"))
                db.commit()
        except Exception as e:  # noqa: BLE001
            errors.append(repr(e))
    t = threading.Thread(target=other)
    t.start()
    approve(st, edit)
    t.join()
    st.db.expire_all()
    left = st.db.scalar(select(PageEdit.error).where(PageEdit.kind == "edit"))
    assert in_pass.is_set() and errors == [] and st.gh.merges == []
    assert left == ("site_changed" if order == "site" else None)


# ---------- PR, который уже есть, а мы о нем не знаем ----------

def test_lost_pr_is_closed_when_the_file_changed(st):
    edit = propose(st)
    st.gh.fail_after.append(("POST", r"/pulls$", 502))
    approve(st, edit)
    st.gh.fail_after.clear()
    st.gh.foreign_file(PATH, FILE + b"x")
    assert (again(st, edit).status, edit.pr_number) == ("stale", 1) and st.gh.prs[1]["state"] == "closed"


def test_lost_pr_is_shown_when_permission_is_off(st):
    edit = propose(st)
    st.gh.fail_after.append(("POST", r"/pulls$", 502))
    approve(st, edit)
    st.gh.fail_after.clear()
    pe.set_permission(st.db, client_id=st.cid, user_id=st.uid, on=False, version=None)
    assert (again(st, edit).status, edit.error, edit.pr_number) == ("open", "permission_off", 1)
    assert st.gh.merges == []


@pytest.mark.parametrize("block", [{"mergeable_state": "dirty", "mergeable": False}, {"protected": True},
                                   {"mergeable_state": "blocked"}])
def test_changed_file_needs_a_new_preview_even_if_the_pr_is_not_mergeable(st, block):
    edit = propose(st)
    st.gh.mergeable_state = "blocked"
    approve(st, edit)
    for key, value in block.items():
        setattr(st.gh, key, value)
    st.gh.foreign_file(PATH, FILE.replace("Кухни".encode(), "Правка человека".encode()))
    assert (again(st, edit).status, edit.error) == ("stale", "changed") and st.gh.prs[1]["state"] == "closed"


def test_owner_commit_is_not_closed_when_the_file_changed(st):
    edit = propose(st)
    st.gh.mergeable_state = "blocked"
    approve(st, edit)
    st.gh.owner_edit(1, PATH, FILE + b"y")
    st.gh.foreign_file(PATH, FILE + b"x")
    assert (again(st, edit).status, edit.error) == ("open", "edited") and st.gh.prs[1]["state"] == "open"


def test_stale_read_after_the_merge_is_repeated(st):
    edit = propose(st)
    st.gh.protected = True
    approve(st, edit)
    st.gh.merge(1, at=now().isoformat())
    merged = main_file(st)
    st.gh.branches["main"]["files"][PATH] = FILE
    assert (again(st, edit).status, edit.error) == ("open", None) and edit.next_at is not None
    st.gh.branches["main"]["files"][PATH] = merged
    assert again(st, edit).status == "verified"


def test_owner_returned_the_old_file_long_ago(st):
    edit = propose(st)
    st.gh.protected = True
    approve(st, edit)
    st.gh.merge(1)
    st.gh.foreign_file(PATH, FILE)
    assert again(st, edit).status == "diverged"


# ---------- остановки перед возвратом и предложением ----------

def rollback(st, edit):
    return pe.start_rollback(st.db, client_id=st.cid, user_id=st.uid, edit_id=edit.id, deps=st.deps, runner=st.runner)


def test_rollback_respects_stops_and_limits(st, monkeypatch):
    edit = propose(st)
    approve(st, edit)
    after = main_file(st)
    monkeypatch.setattr(pe, "MAX_ACTIVE", 0)
    refused("in_progress", rollback, st, edit)
    monkeypatch.setattr(pe, "MAX_ACTIVE", 3)
    st.db.execute(update(PageEdit).values(repo="acme-web/drugoy"))
    st.db.commit()
    refused("repo_changed", rollback, st, edit)
    st.db.execute(update(PageEdit).values(repo="acme-web/site"))
    st.db.execute(update(Client).values(site_off_at=now()))
    st.db.commit()
    refused("service_hold", rollback, st, edit)
    assert main_file(st) == after


def test_unpaid_project_gets_nothing(st, monkeypatch):
    edit = propose(st)
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    refused("work_unavailable", propose, st)
    refused("work_unavailable", approve, st, edit)
    assert pe.view(st.db, st.cid)["reason"] == "work_unavailable" and st.gh.writes() == []


def test_state_changed_while_reading_for_the_preview(st, monkeypatch):
    during(st, r"GET .*/contents/", lambda db: pe.set_permission(
        db, client_id=st.cid, user_id=st.uid, on=False, version=None))
    refused("permission_off", propose, st)
    assert st.db.scalar(select(PageEdit.id)) is None


def test_repository_replaced_while_reading_for_the_preview(st):
    second = second_repo()

    def swap(db):
        connect_second(st, second, db)
        repo_access.set_format(db, st.cid, FORMAT, None, html_checked=True)
        pe.set_permission(db, client_id=st.cid, user_id=st.uid, on=True, version=pe.PERMISSION_VERSION,
                          **{**SEEN, "repo": "acme-web/second"})
    during(st, r"GET .*/contents/", swap)
    refused("needs_action", propose, st)
    assert st.db.scalar(select(PageEdit.id)) is None


def test_app_connection_to_another_repository_turns_permission_off(st):
    edit, second = propose(st), second_repo()

    class Apps:
        def installation_token(self, *a, **kw):
            return "ghs_" + "A1" * 20

        def forget(self, *a):
            pass
    checker = repo_access.Checker(transport=second.transport(), app=Apps())
    found = github_app.Candidate(1, 7002, "acme-web/second", "acme-web")
    repo_access.connect_app(st.db, checker, st.cid, st.uid, found,
                            consent_version=repo_access.APP_CONSENT_VERSION)
    assert not pe.enabled(st.db, st.site) and (fresh(st, edit).status, edit.error) == ("rejected", "repo_changed")


def test_pages_of_the_previous_site_are_not_read(st):
    st.deps.head(URL)
    st.deps.built = False
    edit = propose(st)
    approve(st, edit)
    assert fresh(st, edit).status == "merged"
    st.db.execute(update(Site).where(Site.id == st.site).values(url="https://new.example"))
    st.db.commit()
    n = len(st.deps.seen)
    assert (again(st, edit).status, edit.error) == ("failed", "site_changed") and len(st.deps.seen) == n


def test_title_the_page_already_shows_is_refused(st):
    """Заголовок страницы задан не этим полем: «проверено» было бы ложным."""
    st.deps.heads[URL] = live_page.Head("ok", "Кухни на заказ в Москве | Сайт", "Старое описание")
    refused("title_not_used", propose, st, title="Кухни на заказ")
    assert propose(st, title="Как выбрать кухню").status == "proposed"


def test_shorter_title_is_allowed(st):
    st.gh.foreign_file(PATH, FILE.replace("Кухни".encode(), "Кухни на заказ: цены".encode()))
    edit = propose(st, title="Кухни на заказ")
    approve(st, edit)
    assert fresh(st, edit).status == "verified"


def test_cyrillic_and_punycode_host_are_one_site():
    fmt = RepoFormat.parse({**FORMAT, "url": "https://xn--e1aybc.example/blog/{slug}/"}, "https://xn--e1aybc.example")
    assert pe.slug_of(fmt, "https://тест.example/blog/kak-vybrat/") == "kak-vybrat"


def test_check_button_is_rate_limited(st):
    edit = propose(st)
    st.gh.protected = True
    approve(st, edit)
    refused("rate_limited", pe.check, st.db, client_id=st.cid, edit_id=edit.id, deps=st.deps, runner=st.runner)


def test_unfinished_edits_are_always_listed(st, monkeypatch):
    first = propose(st)
    st.gh.foreign_file(PATH.replace("kak-vybrat", "drugaya"), FILE)
    st.deps.heads[SITE + "/blog/drugaya/"] = live_page.Head("ok", "Кухни", "Старое описание")
    second = propose(st, url=SITE + "/blog/drugaya/", sha=blob_sha(FILE))
    pe.reject(st.db, client_id=st.cid, user_id=st.uid, edit_id=second.id)
    monkeypatch.setattr(pe, "LIST_LIMIT", 1)
    assert [e["id"] for e in pe.view(st.db, st.cid)["edits"]] == [str(first.id)]


def test_only_the_last_edit_can_be_rolled_back(st):
    one = propose(st)
    approve(st, one)
    two = propose(st, title="Еще лучше", description=None)
    approve(st, two)
    assert fresh(st, two).status == "verified"
    shown = {e["id"]: e["can_rollback"] for e in pe.view(st.db, st.cid)["edits"]}
    assert shown == {str(one.id): False, str(two.id): True}


def test_open_rollback_is_finished_after_permission_is_off(st):
    """Об этом сказано в тексте разрешения: возврат попросил сам владелец."""
    edit = propose(st)
    approve(st, edit)
    st.gh.mergeable_state = "blocked"
    back = rollback(st, edit)
    assert fresh(st, back).status == "open"
    pe.set_permission(st.db, client_id=st.cid, user_id=st.uid, on=False, version=None)
    st.gh.mergeable_state = "clean"
    assert again(st, back).status == "verified" and main_file(st) == FILE


# ---------- адаптер репозитория и живая страница ----------

@pytest.mark.parametrize("app_rules, code", [(True, "merged"), (False, "protected")])
def test_rulesets_block_the_key_but_not_the_app(st, app_rules, code):
    """Как у автослияния статей (решение 1024): проверок ждет сам GitHub, если приложение их не обходит."""
    st.gh.rules = [{"type": "required_status_checks", "ruleset_id": 1, "parameters": {
        "required_status_checks": [{"context": "build"}], "strict_required_status_checks_policy": False}}]
    st.gh.rulesets = {1: "never"}
    repo = PageRepo(GitHubClient(TOKEN, REPO, transport=st.gh.transport()), RepoFormat.parse(FORMAT, SITE),
                    app_rules=app_rules)
    new = FILE.replace("Кухни".encode(), "Кухня".encode())
    number, _ = repo.propose(mark="a" * 32, path=PATH, before_blob=blob_sha(FILE), data=new, title="x", body="x")
    res = repo.merge_edit(number, mark="a" * 32, path=PATH, before_blob=blob_sha(FILE), after_blob=blob_sha(new),
                          title="x", allowed=lambda: True)
    assert (res.merged, bool(st.gh.merges)) == (app_rules, app_rules) and (app_rules or res.code == code)

def repo_of(st):
    return PageRepo(GitHubClient(TOKEN, REPO, transport=st.gh.transport()), RepoFormat.parse(FORMAT, SITE))


def test_other_branches_and_files_are_out_of_reach(st):
    repo = repo_of(st)
    st.gh.commit("feature", PATH, FILE + b"x", "чужая ветка")
    st.gh.prs[5] = {"number": 5, "state": "open", "merged_at": None, "head": "feature", "base": "main", "commits": []}
    for fn in (lambda: repo.pull(5, "a" * 32, PATH),
               lambda: repo.merge_edit(5, mark="a" * 32, path=PATH, before_blob=blob_sha(FILE), after_blob="0" * 40,
                                       title="x", allowed=lambda: True)):
        with pytest.raises(PageRepoError):
            fn()
    repo.withdraw(5, "a" * 32)
    assert st.gh.prs[5]["state"] == "open" and st.gh.merges == []
    with pytest.raises(PageRepoError) as e:
        repo.propose(mark="b" * 32, path=PATH, before_blob="0" * 40, data=b"x", title="x", body="x")
    assert e.value.code == "stale" and st.gh.writes() == []


@pytest.mark.parametrize("answer", [
    {"type": "symlink", "path": PATH, "sha": "0" * 40}, {"type": "file", "path": "src/other.md", "sha": blob_sha(FILE)},
    {"type": "file", "path": PATH, "sha": "0" * 40}])
def test_symlink_and_unreadable_file_are_refused(answer):
    with pytest.raises(PageRepoError) as e:
        page_repo._file(PATH, {"content": base64.b64encode(FILE).decode(), **answer})
    assert e.value.code == "file_unsupported"


def test_mdx_header_is_edited_and_other_files_are_not(st):
    mdx = PATH.replace(".md", ".mdx")
    st.gh.branches["main"]["files"] = {mdx: FILE}
    st.deps.heads[URL] = live_page.Head("ok", "Кухни", "Старое описание")
    approve(st, propose(st, sha=blob_sha(FILE)))
    assert ('title: "%s"' % TITLE).encode() in st.gh.branches["main"]["files"][mdx]
    st.gh.branches["main"]["files"] = {mdx: b"export const meta = { title: 'x' }\n"}  # шапка кодом
    refused("no_header", propose, st, sha="0" * 40)


def test_missing_description_is_added_and_taken_back(db):
    bare = b"\r\n".join(line for line in FILE.split(b"\r\n") if not line.startswith(b"description"))
    e = make_env(db, data=bare)
    slot(db)
    page = pe.read_page(db, client_id=e.cid, url=URL, deps=e.deps)
    assert (page["description"], page["description_editable"]) == (None, True)
    edit = propose(e, title=None)
    assert (edit.before_description, edit.after_description, edit.before_tokens) == (None, DESCRIPTION,
                                                                                    {"description": None})
    approve(e, edit)
    line = ('description: "%s"\r\n' % DESCRIPTION).encode()
    assert fresh(e, edit).status == "verified" and main_file(e).replace(line, b"") == bare
    assert main_file(e).split(b"\r\n")[1:3] == ["title: 'Кухни'".encode(), line.strip()]
    back = rollback(e, edit)
    assert fresh(e, back).status == "verified" and main_file(e) == bare


def test_removed_description_is_checked_on_the_page(st):
    e = PageEdit(kind="rollback", before_title="А", after_title="А", before_description="Наше", after_description=None)
    assert not pe.shows(e, live_page.Head("ok", "А", "наше"))
    assert pe.shows(e, live_page.Head("ok", "А", None)) and pe.shows(e, live_page.Head("ok", "А", "Начало статьи"))


def head_of(html, status=200, url=URL):
    class Fetcher:
        def get(self, asked, limit):
            return SimpleNamespace(status=status, url=url, text=html)
    return live_page.head(URL, fetcher_factory=lambda hosts: Fetcher())


def test_live_head():
    page = """<head><title>Кухни &amp; фасады | Сайт</title><meta name="Description" content="Описание &quot;а&quot;">
    <meta name="description" content="второе">%s</head><body><svg><title>Значок</title></svg></body>"""
    assert head_of(page % "") == live_page.Head("ok", "Кухни & фасады | Сайт", 'Описание "а"')
    assert head_of(page % '<link rel="canonical" href="%s">' % URL).state == "ok"
    assert head_of(page % '<link rel="canonical" href="%s/blog/drugaya/">' % SITE).state == "mismatch"
    assert head_of("", status=404).state == "not_found" and head_of("", status=500).state == "not_ready"
    assert head_of("<p>x</p>") == live_page.Head("ok", "", None)
    assert head_of("", url=SITE + "/").state == "mismatch"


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
    refused("hourly_limit", propose, st)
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


def test_other_publications_keep_their_version(st):
    """Совпали и slug, и версия файла, но это не выход этой статьи на сайт этого клиента."""
    first, second = new_article(st.db, st.cid, variants=[variant("tg")]), new_article(st.db, st.cid, slug="drugaya")
    tg = pub(st.db, first, "tg")
    foreign = pub(st.db, new_article(st.db, make_client(st.db, slug="page-edit-other")))
    other = pub(st.db, second)
    st.db.execute(update(Publication).values(status="published", repo_blob_sha=blob_sha(FILE)))
    st.db.commit()
    edit = propose(st)
    approve(st, edit)
    assert fresh(st, edit).status == "verified"
    for p in (tg, foreign, other):
        assert st.db.scalar(select(Publication.repo_blob_sha).where(Publication.id == p.id)) == blob_sha(FILE)


def test_result_that_differs_from_the_preview_is_not_written(st):
    """Правка тех же байтов дала не согласованную версию (правила изменились между выкатами): PR не открываем."""
    edit = propose(st)
    st.db.execute(update(PageEdit).values(after_blob="1" * 40))
    st.db.commit()
    approve(st, edit)
    assert (fresh(st, edit).status, edit.error) == ("stale", "changed") and st.gh.writes() == []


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
        with e.deps.factory()() as own:
            pe._Pass(own, edit.id, e.deps)._known_file()
            own.commit()
    fresh(e, edit)
    row = db.scalar(select(RepoBlobApproval))
    assert (row.state, row.path, row.base_sha, row.blob_sha, row.decided_by) == (
        "approved", PATH, edit.before_blob, edit.after_blob, e.uid)


def test_queue_item_goes_to_work_and_then_done(st, monkeypatch):
    got = []

    def decide(db, client_id, url, kind, status, user_id, role="client"):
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


def test_queue_item_of_another_client_stays(st):
    other = make_client(st.db, slug="page-edit-queue")
    edit = propose(st)
    st.db.add(PageTask(client_id=other, url=URL, kind="title", status="in_work", decided_by=st.uid))
    st.db.commit()
    approve(st, edit)
    assert fresh(st, edit).status == "verified" and st.db.scalar(select(PageTask.status)) == "in_work"


def test_rollback_does_not_close_the_queue_item(st):
    """Вернули прежний заголовок: пункт очереди «переписать» этим не выполнен."""
    edit = propose(st)
    approve(st, edit)
    st.db.add(PageTask(client_id=st.cid, url=URL, kind="title", status="in_work", decided_by=st.uid))
    st.db.commit()
    back = rollback(st, edit)
    assert fresh(st, back).status == "verified"
    assert st.db.scalar(select(PageTask.status)) == "in_work"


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
    repo_access.set_format(db, cid, FORMAT, None, html_checked=True)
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
    v = web.put(base + "/permission", json={"enabled": True, "version": v["version"], **SEEN}, headers=H).json()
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
        "2026-12-24.1", "bfbaa6c1de74ceed8544813773d29eec059d6a05951b1bd99bb1207087741283")


# ---------- заголовок для поиска отдельно от заголовка статьи ----------
H1 = "Кухни: полный разбор"


def seo_env(st, seo, shown, key="seo_title", h1=H1):
    """Файл с двумя заголовками. shown: какой ключ сборщик ставит в <title>."""
    data = FILE.replace("title: 'Кухни'".encode(), ("title: '%s'\r\n%s: %s" % (h1, key, seo)).encode())
    st.gh.foreign_file(PATH, data)

    def head(url):
        st.deps.seen.append(url)
        if url in st.deps.heads:
            return st.deps.heads[url]
        got = pf.read(main_file(st), {"title": "title", "description": "description", "shown": shown})
        return live_page.Head(live_page.OK, got["shown"].value + " | Сайт", got["description"].value,
                              h1=got["title"].value)
    st.deps.head = head
    return data


@pytest.mark.parametrize("key", pf.SEARCH_KEYS)
def test_search_title_is_edited_apart_from_the_article_title(st, key):
    data = seo_env(st, "Кухни на заказ, цены", key, key=key)
    slot(st.db)
    got = pe.read_page(st.db, client_id=st.cid, url=URL, deps=st.deps)
    assert (got["title"], got["search_title"]) == ("Кухни на заказ, цены", True)
    edit = propose(st, description=None)
    assert edit.before_title == "Кухни на заказ, цены" and list(edit.after_tokens) == [key]
    assert "Заголовок для поиска, было" in pe._pull_text(edit)[1]
    approve(st, edit)
    assert fresh(st, edit).status == "verified"
    was, becomes = "%s: Кухни на заказ, цены" % key, '%s: "%s"' % (key, TITLE)
    assert main_file(st) == data.replace(was.encode(), becomes.encode())
    rollback(st, edit)
    assert fresh(st, edit).status == "rolled_back" and main_file(st) == data


@pytest.mark.parametrize("shown", ["title", "seo_title"])
def test_equal_titles_change_together(st, shown):
    """Какой из двух одинаковых заголовков показывает сайт, не видно: правка доходит при любом."""
    data = seo_env(st, '"%s"' % H1, shown)
    slot(st.db)
    assert pe.read_page(st.db, client_id=st.cid, url=URL, deps=st.deps)["search_title"] is False
    edit = propose(st)
    assert sorted(edit.after_tokens) == ["description", "seo_title", "title"]
    approve(st, edit)
    assert fresh(st, edit).status == "verified"
    assert main_file(st).count(('"%s"' % TITLE).encode()) == 2
    rollback(st, edit)
    assert main_file(st) == data


def test_search_title_the_site_ignores_is_left_alone(st):
    data = seo_env(st, "Совсем другое", "title")
    edit = propose(st, description=None)
    assert list(edit.after_tokens) == ["title"]
    approve(st, edit)
    assert fresh(st, edit).status == "verified" and "seo_title: Совсем другое".encode() in main_file(st)
    assert data != main_file(st)


@pytest.mark.parametrize("seo, h1, shown, names", [
    ("Кухни на заказ", "Кухни", "seo_title", ["seo_title"]),  # заголовок статьи это часть показанного
    ("Кухни", "Кухни на заказ", "title", ["title"]),
])
def test_one_title_inside_the_other(st, seo, h1, shown, names):
    seo_env(st, seo, shown, h1=h1)
    assert list(propose(st, description=None).after_tokens) == names


def test_unclear_or_repeated_search_title_does_not_stop_the_usual_edit(st):
    for bad in ("|\r\n  Кухни", "Одно\r\nseo_title: Другое"):
        seo_env(st, bad, "title")
        edit = propose(st, description=None)
        assert list(edit.after_tokens) == ["title"]
        pe.reject(st.db, client_id=st.cid, user_id=st.uid, edit_id=edit.id)
    seo_env(st, "Не показан", "title")
    st.deps.heads[URL] = live_page.Head("ok", "Третий заголовок", "Старое описание")
    refused("title_not_used", propose, st)


def test_replaced_search_title_edit_is_recognised(st):
    """Следующая правка того же ключа: прежнюю на странице уже не увидеть, ждать ее не надо."""
    seo_env(st, "Кухни на заказ, цены", "seo_title")
    first = propose(st, description=None)
    old = live_page.Head("ok", "Кухни на заказ, цены", "Старое описание")
    st.deps.heads[URL] = old
    approve(st, first)
    assert fresh(st, first).status == "merged"
    st.deps.heads[URL] = live_page.Head("ok", TITLE, "Старое описание")
    second = propose(st, title="Еще лучше", description=None)
    st.deps.heads[URL] = old
    approve(st, second)
    assert (fresh(st, first).status, fresh(st, second).status) == ("replaced", "merged")


def test_builder_mark_in_the_search_title_is_kept(st):
    """Метка сборщика: на странице стоит заголовок статьи, правим его. Слово из метки на странице ничего не меняет."""
    seo_env(st, '"{{title}}"', "title", h1="Title: что писать")
    edit = propose(st, description=None)
    assert list(edit.after_tokens) == ["title"]
    approve(st, edit)
    assert fresh(st, edit).status == "verified" and b'seo_title: "{{title}}"' in main_file(st)
    st.gh.foreign_file(PATH, FILE.replace("title: 'Кухни'".encode(), 'title: Кухни\r\nseo_title: "{{title}}"'.encode()))
    st.deps.heads[URL] = live_page.Head("ok", "Title", "Старое описание")
    refused("title_not_used", propose, st, title="Новый")


def test_search_title_edit_survives_the_next_edit_of_the_file(st):
    """Следующая правка меняет описание: заголовок для поиска в файле прежний, его правку заменять нельзя."""
    seo_env(st, "Кухни на заказ, цены", "seo_title")
    first = propose(st, description=None)
    st.deps.heads[URL] = live_page.Head("ok", "Кухни на заказ, цены", "Старое описание")
    approve(st, first)
    st.deps.heads[URL] = live_page.Head("ok", TITLE, "Старое описание")
    second = propose(st, title=None)
    st.deps.heads[URL] = live_page.Head("ok", "Кухни на заказ, цены", "Старое описание")
    approve(st, second)
    assert (fresh(st, first).status, fresh(st, second).status) == ("merged", "merged")
    del st.deps.heads[URL]
    again(st, first)
    assert (again(st, second).status, fresh(st, first).status) == ("verified", "verified")


@pytest.mark.parametrize("title, search, page, names", [
    # по странице не понять, какой ключ показан: оба
    ("Кухни", "Кухни | Сайт", "Кухни | Сайт", ["title", "seo_title"]),
    ("Кухни | Сайт", "Кухни", "Кухни | Сайт", ["title", "seo_title"]),
    ("Кухни", "Кухни — Сайт", "Кухни - Сайт", ["title", "seo_title"]),
    ("Кухни", "Сайт | Кухни", "Сайт | Кухни", ["title", "seo_title"]),
    ("Кухни", "Сайт — Кухни", "Сайт — Кухни", ["title", "seo_title"]),
    # другой заголовок, а не название сайта
    ("Кухни", "Кухни на заказ", "Кухни на заказ | Сайт", ["seo_title"]),
    ("Кухни", "Кухни: цены и сроки", "Кухни: цены и сроки", ["seo_title"]),
    ("Кухни", "Купить кухни", "Купить кухни | Сайт", ["seo_title"]),
    # ключ это название сайта, а не заголовок
    ("Кухни", "ВентПром Москва", "Кухни | ВентПром Москва", ["title"]),
    ("Кухни", "ВентПром", "Совсем другое | ВентПром", []),
    # заголовок статьи это слово из названия сайта, а страница начинается с ключа
    ("Кухни", "Как выбрать фасады", "Как выбрать фасады | Кухни Москвы", ["seo_title"]),
    # «ключ | заголовок статьи»: где тут название сайта, не понять
    ("Кухни", "ВентПром", "ВентПром: Кухни", []),
    ("Сайт", "Купить шкаф", "Купить шкаф | Сайт", []),
    # после более длинного стоит еще и свой хвост: показан он
    ("Кухни", "Кухни — цены и сроки", "Кухни — цены и сроки | Сайт", ["seo_title"]),
    ("Кухни — цены и сроки", "Кухни", "Кухни — цены и сроки | Сайт", ["title"]),
    ("Кухни", "Кухни на заказ | Сайт", "Кухни на заказ | Сайт", ["seo_title"]),
    ("Кухни", "Кухни и фасады", "Кухни | Сайт", ["title"]),
    ("Кухни на заказ", "Кухни", "Кухни на заказ недорого", ["title"]),
    ("Кухни", "Кухни", "Кухни Москвы", ["title", "seo_title"]),
    # показанного ключа нет
    ("Кухни", "—", "Другое - тоже", []),
    ("Кухни", "Фасады", "Другое", []),
])
def test_which_title_key_the_page_shows(title, search, page, names):
    def field(value):
        return pf.Field(value, pf.token_of(value), 0, 0)
    assert list(pe._title_names({"title": field(title)}, {"seo_title": field(search)}, page)) == names


def test_longest_shown_search_title_wins_and_its_twins_follow():
    def field(value):
        return pf.Field(value, pf.token_of(value), 0, 0)
    extra = {"seo_title": field("Кухни на заказ"), "meta_title": field("Кухни на заказ, цены"),
             "metaTitle": field("Кухни на заказ, цены")}
    shown = pe._title_names({"title": field("Разбор")}, extra, "Кухни на заказ, цены | Сайт")
    assert shown == ("meta_title", "metaTitle")
    assert pe._title_names({"title": field("Разбор")}, {"seo_title": field(" ")}, "Кухни") == ()
    extra = {"seo_title": field("Разбор"), "meta_title": field("Разбор на заказ")}
    assert pe._title_names({"title": field("Разбор")}, extra, "Разбор на заказ | Сайт") == ("meta_title",)
    data = FILE.replace("title: 'Кухни'".encode(), "seo_title: 'Кухни'".encode())
    assert pf.search_titles(data, {"title": "seo_title"}) == {}


def test_title_with_the_site_name_in_the_search_key_reaches_the_page(st):
    """Приемка PR 1552: сборщик показывает title с хвостом, ключ поиска содержит тот же хвост."""
    data = seo_env(st, "'%s | Сайт'" % H1, "title")
    edit = propose(st, description=None)
    assert sorted(edit.after_tokens) == ["seo_title", "title"]
    approve(st, edit)
    assert fresh(st, edit).status == "verified"
    rollback(st, edit)
    assert main_file(st) == data


def got_description(st):
    return pf.read(main_file(st), {"d": "description"})["d"].value


def test_both_titles_with_different_texts_are_shown_before_consent(st):
    """Прежний заголовок для поиска не переписывается молча: он в форме, карточке и запросе, у возврата тоже."""
    old = "%s — д'Артаньян" % H1
    data = seo_env(st, "'%s'" % old.replace("'", "''"), "seo_title")
    st.deps.heads[URL] = live_page.Head(live_page.OK, old, got_description(st), h1=H1)  # сборщик без хвоста сайта
    got = pe.read_page(st.db, client_id=st.cid, url=URL, deps=st.deps)
    assert (got["title"], got["search_title"], got["other_titles"]) == (H1, False, [old])
    edit = propose(st, description=None)
    new = edit.after_title
    del st.deps.heads[URL]
    assert pe.edit_view(edit, current_repo=edit.repo)["other_titles"] == [{"before": old, "after": new}]
    assert "Заголовок для поиска, было: %s" % pe._quote(old) in pe._pull_text(edit)[1]
    approve(st, edit)
    assert fresh(st, edit).status == "verified"
    back = rollback(st, edit)
    assert main_file(st) == data
    back = back or st.db.scalars(pe.select(pe.PageEdit).where(pe.PageEdit.kind == "rollback")).one()
    assert pe.edit_view(back, current_repo=back.repo)["other_titles"] == [{"before": new, "after": old}]


def test_equal_titles_are_shown_once(st):
    seo_env(st, "'%s'" % H1, "seo_title")
    assert pe.read_page(st.db, client_id=st.cid, url=URL, deps=st.deps)["other_titles"] == []
    edit = propose(st, description=None)
    assert "seo_title" in edit.after_tokens
    assert pe.edit_view(edit, current_repo=edit.repo)["other_titles"] == []


def test_card_names_the_search_title(st):
    seo_env(st, "Кухни на заказ, цены", "seo_title")
    edit = propose(st, description=None)
    assert pe.edit_view(edit, current_repo=edit.repo)["search_title"] is True
    pe.reject(st.db, client_id=st.cid, user_id=st.uid, edit_id=edit.id)
    only = propose(st, title=None)
    assert pe.edit_view(only, current_repo=only.repo)["search_title"] is False
