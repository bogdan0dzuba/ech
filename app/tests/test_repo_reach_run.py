"""Дойдет ли правка до сайта (Issue #1584): когда проверяем, что храним и что останавливаем. Настоящий PostgreSQL,
поддельные GitHub и сайт."""
import time
from datetime import datetime, timedelta

import httpx
import pytest
from fake_github import REPO
from helpers import ORIGIN, sign_in
from sqlalchemy import select, text, update
from test_page_edit import (
    SEEN,
    URL,
    again,
    approve,
    make_env,
    only_the_button_decides,  # noqa: F401 - фикстура для всех тестов файла
    propose,
    refused,
)
from test_page_merge import Env as MergeEnv
from test_repo_reach import NOW, Repo, article, deleted, edited
from test_site_repo_publisher import FORMAT, SITE

from echo_api import page_edit as pe
from echo_api import page_merge as pm
from echo_api import repo_access, repo_reach, site_blog
from echo_api import webmaster_sitemap as sm
from echo_api.models import Client, PageEdit, PageMergeItem, RepoAccess, Site, now
from echo_api.publishing import live_page
from echo_api.publishing.repo_reach import NOBODY

H = {"Origin": ORIGIN}


def verdict(db, cid, *, days=0, **parts):
    """Готовый итог проверки, как его записал бы run_one."""
    row = db.scalar(select(RepoAccess).where(RepoAccess.client_id == cid).execution_options(populate_existing=True))
    key = repo_reach._key(row, repo_access.site_of(db, cid).url)
    at = now() - timedelta(days=days)
    row.reach = {**dict.fromkeys(repo_reach.PARTS, "unknown"), "pages": None, "missing": None, "texts": True,
                 "told": [], "key": key, "checked_at": at.isoformat(),
                 "seen": dict.fromkeys(parts, at.isoformat()), **parts}
    row.reach_at = at
    db.commit()


class Deps(repo_reach.Deps):
    """GitHub из test_repo_reach под именем подключенного репозитория; сайт: имя статьи -> заголовок на странице."""

    def __init__(self, repo, site=None, gone=live_page.OK, pages=()):
        super().__init__()
        self.repo, self.site, self.gone, self.pages = repo, site or {}, gone, pages
        self.transport = httpx.MockTransport(self.handle)
        self.during = lambda: None

    def handle(self, request):
        self.during()
        path = request.url.path.replace("/repos/" + REPO, "/repos/acme/site")
        return self.repo.handle(httpx.Request(request.method, request.url.copy_with(path=path)))

    def head(self, url):
        title = self.site.get(url.removeprefix(SITE + "/blog/").strip("/"))
        return live_page.Head(live_page.OK if title else live_page.NOT_READY, title or "")

    def moved(self, url, target):
        return live_page.OK if NOBODY in url else self.gone

    def sitemap(self, origin):
        assert origin == SITE
        if self.pages is None:
            raise sm.SitemapError("site_unreachable")
        return tuple("%s/blog/%s/" % (SITE, p) for p in self.pages) + (SITE + "/", SITE + "/uslugi/kuhni/")


class Notes(list):
    ok = True

    def __call__(self, text):
        self.append(text)
        return self.ok


def lida():
    """Как у Лиды: исходников нет, правка в ветке не видна на сайте, удаленная страница открыта."""
    repo = Repo({})
    edited(repo, "novaya", article("Старый заголовок"), article("Новый текст в шапке"))
    deleted(repo, "lishnyaya")
    return Deps(repo, {"novaya": "Старый заголовок"}, "still_there", ("novaya", "a", "b", "c"))


def healthy():
    repo = Repo({})
    edited(repo, "a", article("Старый заголовок"), article("Новый текст в шапке"))
    deleted(repo, "b")
    return Deps(repo, {"a": "Новый текст в шапке"}, live_page.OK, ("a",))


@pytest.fixture(autouse=True)
def _today(monkeypatch):
    monkeypatch.setattr(repo_reach.rules, "SETTLED", now() - NOW + timedelta(days=3))  # история подделки от NOW


@pytest.fixture
def st(db):
    return make_env(db)


def row_of(db):
    db.rollback()
    return db.scalar(select(RepoAccess).execution_options(populate_existing=True))


# ---------- проверка ----------

def test_lida_is_stopped_before_the_first_edit(st):
    notes, deps = Notes(), lida()
    assert repo_reach.run_one(st.cid, deps, notes) == "bad"
    v = repo_reach.view(st.db, st.cid)
    assert (v["edits"], v["merges"], v["pages"], v["missing"]) == ("stopped", "stopped", 4, 3) and v["checked_at"]
    assert [v[p] for p in repo_reach.PARTS] == ["no"] * 4
    assert len(notes) == 1 and "\nacme.example\n" in notes[0] and all(w in notes[0] for w in repo_reach.WORDS.values())
    assert "/admin/clients/%s" % st.cid in notes[0] and "<h4>acme.example</h4><table" in notes[0].rich
    assert "acme-web" not in notes[0] and "novaya" not in notes[0]
    saved = str(row_of(st.db).reach)
    assert "novaya" not in saved and "заголовок" not in saved.lower()  # ни адресов, ни текстов
    assert {c[0] for c in deps.repo.calls} == {"GET"}
    refused("site_not_updated", propose, st)
    refused("site_not_updated", pe.read_page, st.db, client_id=st.cid, url=URL, deps=st.deps)
    assert not pe.ready(st.db, st.cid) and pe.view(st.db, st.cid)["reach"] == v
    assert repo_reach.run_one(st.cid, deps, notes) == "bad" and len(notes) == 1  # о том же второй раз не говорим


def test_healthy_site_gets_no_obstacles(st):
    notes = Notes()
    assert repo_reach.run_one(st.cid, healthy(), notes) == "saved" and notes == []
    v = repo_reach.view(st.db, st.cid)
    assert (v["edits"], v["merges"], [v[p] for p in repo_reach.PARTS]) == ("ok", "ok", ["yes"] * 4)
    edit = propose(st)
    approve(st, edit)
    st.db.refresh(edit)
    assert edit.status == "verified"


def test_unsent_alert_is_repeated(st):
    notes = Notes()
    notes.ok = False
    assert repo_reach.run_one(st.cid, lida(), notes) == "alert_failed"
    assert repo_reach.edits_stopped(st.db, st.cid)  # итог сохранен и без оповещения
    notes.ok = True
    assert repo_reach.run_one(st.cid, lida(), notes) == "bad" and len(notes) == 2
    assert repo_reach.run_one(st.cid, healthy(), notes) == "saved"
    assert repo_reach.run_one(st.cid, lida(), notes) == "bad" and len(notes) == 3  # починили и сломали снова


@pytest.mark.parametrize("break_it", ["github", "limit", "sitemap", "site"])
def test_failure_is_never_a_refusal(st, break_it):
    deps, notes = lida(), Notes()
    if break_it in ("github", "limit"):
        deps.repo.status = 502 if break_it == "github" else 429
        assert repo_reach.run_one(st.cid, deps, notes) == "later"
        assert row_of(st.db).reach is None and row_of(st.db).reach_at is not None
    elif break_it == "sitemap":
        deps.pages = None
        repo_reach.run_one(st.cid, deps, notes)
        v = repo_reach.view(st.db, st.cid)
        assert (v["sources"], v["pages"], v["missing"]) == ("unknown", None, None)
        return
    else:
        deps.site, deps.gone = {}, live_page.NOT_READY
        repo_reach.run_one(st.cid, deps, notes)
    assert not repo_reach.edits_stopped(st.db, st.cid) and not repo_reach.merges_stopped(st.db, st.cid)


def test_failure_keeps_the_previous_answer(st):
    verdict(st.db, st.cid, updates="no")
    deps = lida()
    deps.repo.status = 502
    assert repo_reach.run_one(st.cid, deps, Notes()) == "later" and repo_reach.edits_stopped(st.db, st.cid)


@pytest.mark.parametrize("state", ["no", "yes", "part"])
def test_silence_does_not_erase_the_answer(st, state):
    """Сайт молчит или изменение ушло из истории: прежний ответ держится KEEP со дня, когда его видели."""
    for days, kept in ((29, state), (31, "unknown")):
        verdict(st.db, st.cid, days=days, updates=state, removals=state)
        quiet = Deps(Repo({}))
        assert repo_reach.run_one(st.cid, quiet, Notes()) in ("saved", "bad")
        found = repo_reach.current(st.db, st.cid)
        assert (found["updates"], found["removals"], found["match"]) == (kept, kept, "unknown")
        if kept == state:  # повтор без ответа срок не продлевает
            assert timedelta(days=28) < now() - datetime.fromisoformat(found["seen"]["updates"])


def test_access_row_is_free_while_github_answers(st, monkeypatch):
    token = repo_access.token_for

    def slow(row, **kw):
        with repo_reach.Deps().factory()() as other:
            other.execute(text("SET LOCAL lock_timeout = '500ms'"))
            repo_access.get(other, st.cid, lock=True)
        return token(row, **kw)
    monkeypatch.setattr(repo_access, "token_for", slow)
    assert repo_reach.run_one(st.cid, healthy(), Notes()) == "saved"


def test_slow_site_stops_at_its_limit(st, monkeypatch):
    monkeypatch.setattr(repo_reach, "SITE_BUDGET", 0.0)
    deps = lida()
    deps.head = deps.moved = lambda *a: pytest.fail("срок сайта вышел")
    assert repo_reach.run_one(st.cid, deps, Notes()) == "bad"  # исходники видны и без сайта
    v = repo_reach.view(st.db, st.cid)
    assert (v["sources"], v["updates"], v["removals"]) == ("no", "unknown", "unknown")


def test_without_permission_texts_and_history_are_not_read(db):
    e = make_env(db, on=False)
    deps = lida()
    assert repo_reach.run_one(e.cid, deps, Notes()) == "bad"
    assert not [c for c in deps.repo.calls if "/contents/" in c[1] or "/commits" in c[1]]
    assert not repo_reach._due(db, e.cid)
    pe.set_permission(db, client_id=e.cid, user_id=e.uid, on=True, version=pe.PERMISSION_VERSION, **SEEN)
    assert repo_reach._due(db, e.cid)


def test_merge_permission_is_enough_to_read(db):
    e = MergeEnv(db)
    assert repo_reach._texts_allowed(db, e.cid)
    e.allow(on=False)
    assert not repo_reach._texts_allowed(db, e.cid)


@pytest.mark.parametrize("change", ["format", "site", "repo"])
def test_answer_belongs_to_one_repository_format_and_site(st, change):
    verdict(st.db, st.cid, updates="no", removals="no")
    assert repo_reach.edits_stopped(st.db, st.cid) and repo_reach.merges_stopped(st.db, st.cid)
    if change == "format":
        repo_access.set_format(st.db, st.cid, {**FORMAT, "url": SITE + "/stati/{slug}/"}, None, html_checked=True)
    elif change == "site":
        st.db.execute(update(Site).values(url=SITE + "/ru"))
    else:
        st.db.execute(update(RepoAccess).values(repo="acme-web/drugoy"))
    st.db.commit()
    st.db.expire_all()
    assert repo_reach.current(st.db, st.cid) is None and repo_reach._due(st.db, st.cid)
    assert not repo_reach.edits_stopped(st.db, st.cid) and not repo_reach.merges_stopped(st.db, st.cid)


def test_access_changed_during_the_check(st):
    deps = lida()

    def replace():
        with deps.factory()() as other:
            other.execute(update(RepoAccess).values(repo="acme-web/drugoy"))
            other.commit()
    deps.during = replace
    assert repo_reach.run_one(st.cid, deps, Notes()) == "changed" and row_of(st.db).reach is None


def test_disconnect_erases_the_answer(st):
    verdict(st.db, st.cid, updates="no")
    repo_access.disconnect(st.db, repo_access.Checker(transport=st.gh.transport()), st.cid, None)
    row = row_of(st.db)
    assert (row.status, row.reach, row.reach_at) == ("revoked", None, None)


@pytest.mark.parametrize("why", ["held", "broken", "own_blog", "consent"])
def test_nothing_to_check(st, why, monkeypatch):
    if why in ("own_blog", "consent"):
        monkeypatch.setattr(repo_access, "consent_valid", lambda *a: why == "own_blog")
    if why == "held":
        st.db.execute(update(Client).values(status="closed"))
    elif why == "broken":
        st.db.execute(update(RepoAccess).values(status="needs_action"))
    elif why == "own_blog":
        verdict(st.db, st.cid, updates="no", removals="no")
        st.db.execute(update(RepoAccess).values(method="app", token_enc=None, token_last4=None, installation_id=1,
                                                repository_id=site_blog.REPO_ID))
    st.db.commit()
    deps = lida()
    assert repo_reach.run_one(st.cid, deps, Notes()) == "skipped" and deps.repo.calls == []
    if why == "held":
        assert repo_reach.run_all(time.monotonic() + 60, deps, Notes()) == {}
    if why == "own_blog":  # выкладка наша: ее состояние со стороны не судим
        v = repo_reach.view(st.db, st.cid)
        assert (v["edits"], v["merges"]) == ("ok", "ok")


# ---------- суточный обход ----------

def test_daily_run_checks_when_it_is_time(st):
    def run(deadline=60.0):
        return dict(repo_reach.run_all(time.monotonic() + deadline, healthy(), Notes()))
    assert run(-1) == {"not_collected": 1}
    assert run() == {"saved": 1} and run() == {}
    for parts, days, due in (({"updates": "no"}, 0.8, False), ({"updates": "no"}, 0.9, True),
                             ({}, 6.9, False), ({}, 7.1, True),
                             ({**dict.fromkeys(repo_reach.PARTS, "yes"), "updates": "part"}, 7.1, True),
                             (dict.fromkeys(repo_reach.PARTS, "yes"), 29, False),
                             (dict.fromkeys(repo_reach.PARTS, "yes"), 31, True),
                             ({"texts": False, "sources": "yes"}, 0, True)):
        verdict(st.db, st.cid, days=days, **parts)
        assert (run() == {"saved": 1}) is due, (parts, days)


def test_failed_check_does_not_hold_the_others_back(st):
    """Время попытки пишется и при сбое: следующий прогон начнет с тех, до кого не дошли."""
    deps = lida()
    deps.repo.status = 502
    assert dict(repo_reach.run_all(time.monotonic() + 60, deps, Notes())) == {"later": 1}
    assert row_of(st.db).reach_at is not None and repo_reach._due(st.db, st.cid)


def test_one_client_does_not_stop_the_run(st, monkeypatch):
    monkeypatch.setattr(repo_reach, "run_one", lambda *a: 1 / 0)
    assert dict(repo_reach.run_all(time.monotonic() + 60, healthy(), Notes())) == {"client_failed": 1}
    repo_reach._quietly(st.cid)


# ---------- что останавливаем ----------

def test_queue_stands_and_rollback_does_not(st):
    edit = propose(st)
    approve(st, edit)
    second = propose(st, title="Совсем другой заголовок страницы")
    st.db.execute(update(PageEdit).where(PageEdit.id == edit.id).values(
        verified_at=now() - repo_reach.SHOWN - timedelta(hours=1)))
    verdict(st.db, st.cid, updates="no")
    refused("site_not_updated", approve, st, second)
    pe.reject(st.db, client_id=st.cid, user_id=st.uid, edit_id=second.id)
    back = pe.start_rollback(st.db, client_id=st.cid, user_id=st.uid, edit_id=edit.id, deps=st.deps, runner=st.runner)
    st.db.refresh(back)
    assert back.status == "verified"  # возврат прежнего не держим


def test_queued_edit_waits_until_the_site_updates(st):
    edit = propose(st)
    st.db.execute(update(PageEdit).values(status="opening", error=pe.QUEUED, approved_at=now(), next_at=now()))
    verdict(st.db, st.cid, updates="no")
    assert (again(st, edit).status, edit.error) == ("opening", pe.QUEUED) and st.gh.writes() == []
    verdict(st.db, st.cid, updates="yes")
    assert again(st, edit).status == "verified"


def test_our_edit_shown_by_the_site_beats_the_check(st):
    approve(st, propose(st))
    assert not repo_reach.one_by_one(st.db, st.cid)
    verdict(st.db, st.cid, updates="no", removals="no")
    assert not repo_reach.edits_stopped(st.db, st.cid)
    assert repo_reach.merges_stopped(st.db, st.cid)  # показанная правка не говорит, что сайт снимает страницы
    st.db.execute(update(PageEdit).values(repo="acme-web/drugoy"))
    st.db.commit()
    assert repo_reach.edits_stopped(st.db, st.cid)


def test_edit_of_another_section_proves_nothing(st):
    approve(st, propose(st))
    repo_access.set_format(st.db, st.cid, {**FORMAT, "url": SITE + "/stati/{slug}/"}, None, html_checked=True)
    st.db.expire_all()
    verdict(st.db, st.cid, updates="no")
    assert repo_reach.edits_stopped(st.db, st.cid)


def test_opened_edit_is_not_merged_when_the_answer_turns_bad(st, monkeypatch):
    st.gh.mergeable = None
    edit = propose(st)
    approve(st, edit)
    assert again(st, edit).status == "open" and st.gh.merges == []
    st.gh.mergeable = True
    verdict(st.db, st.cid, updates="no")
    assert (again(st, edit).status, edit.error) == ("open", "site_not_updated") and st.gh.merges == []
    verdict(st.db, st.cid, updates="part")
    assert repo_reach.one_by_one(st.db, st.cid)  # показывает не все правки: очередь идет по одной
    said = [False, True]
    with monkeypatch.context() as m:  # отказ записан, пока GitHub готовил слияние
        m.setattr(repo_reach, "edits_stopped", lambda *a: said.pop(0))
        assert again(st, edit).status == "open" and st.gh.merges == [] and said == []
    assert again(st, edit).status == "verified"


def test_edit_of_another_client_proves_nothing(st):
    approve(st, propose(st))
    verdict(st.db, st.cid, updates="no")
    other = Client(slug="drugoy", name="Другой")
    st.db.add(other)
    st.db.flush()
    site = Site(client_id=other.id, url="https://drugoy.example", engine="static")
    st.db.add(site)
    st.db.flush()
    st.db.execute(update(PageEdit).values(client_id=other.id, site_id=site.id))
    st.db.commit()
    assert repo_reach.edits_stopped(st.db, st.cid)


def test_merge_waits_until_the_site_removes_pages(db):
    e = MergeEnv(db)
    assert e.propose(("a", "silnaya"), ("b", "silnaya")) == [None] * 2
    verdict(db, e.cid, removals="no")
    refused("site_keeps_pages", e.approve)
    refused("site_keeps_pages", e.propose, ("c", None))
    db.execute(update(PageMergeItem).values(status="queued", approved_at=now()))
    db.commit()
    e.sweep()
    assert e.status() == ["queued"] * 2 and e.gh.writes() == []
    assert e.view()["reach"]["merges"] == "stopped" and e.view()["reason"] is None
    verdict(db, e.cid, removals="unknown", updates="no")  # про удаление неизвестно: первая страница и так идет одна
    e.sweep()
    assert e.status() == ["verified"] * 2
    db.execute(update(PageMergeItem).values(verified_at=now() - timedelta(days=31)))
    verdict(db, e.cid, removals="no")
    e.back("a")
    e.sweep()
    assert e.status("a") == ["rolled_back"]  # возврат не держим


def test_opened_merge_waits_and_lets_a_return_pass(db):
    """Запрос на удаление уже открыт, а сайт, как выяснилось, страниц не снимает: не сливаем, возврату не мешаем."""
    e = MergeEnv(db)
    e.go(("a", "silnaya"))
    assert e.propose(("b", "silnaya")) == [None]
    e.gh.mergeable = None
    e.approve()
    e.sweep()
    db.execute(update(PageMergeItem).values(verified_at=now() - timedelta(days=31)))
    verdict(db, e.cid, removals="no")
    e.gh.mergeable, merged = True, len(e.gh.merges)
    e.sweep()
    assert e.status("a", "b") == ["verified", "moving"] and len(e.gh.merges) == merged
    assert e.view()["batches"][0]["error"] == "site_keeps_pages"
    e.back("a")
    e.sweep()
    e.sweep()
    assert e.status("a", "b") == ["rolled_back", "queued"]
    verdict(db, e.cid, removals="yes")
    e.sweep()
    assert e.status("b") == ["verified"]


# ---------- кто запускает ----------

def test_actions_that_start_the_check(web, db, monkeypatch):
    asked = []
    monkeypatch.setattr(repo_reach, "check_later", asked.append)
    sign_in(web)
    assert web.put("/api/site", json={"url": SITE, "engine": "static"}, headers=H).status_code == 200
    cid = db.scalar(select(Client.id))
    from fake_github import TOKEN, FakeGitHub
    gh = FakeGitHub()
    repo_access.connect(db, repo_access.Checker(transport=gh.transport()), cid, None, REPO, TOKEN, consent=True,
                        limit=False, consent_version=repo_access.CONSENT_VERSION)
    repo_access.set_format(db, cid, FORMAT, None, html_checked=True)
    for path, version in (("page-edit", pe.PERMISSION_VERSION), ("page-merge", pm.PERMISSION_VERSION)):
        address = "/api/site/%s/permission" % path
        assert web.put(address, json={"enabled": True, "version": "2020-01-01.1", **SEEN}, headers=H).status_code == 409
        assert asked == []
        assert web.put(address, json={"enabled": True, "version": version, **SEEN}, headers=H).status_code == 200
        assert asked == [cid]
        assert web.put(address, json={"enabled": False}, headers=H).status_code == 200
        assert asked.pop() == cid and asked == []
