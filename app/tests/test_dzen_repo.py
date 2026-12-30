"""Лента Дзена файлом в репозитории сайта (dzen_repo.py, Issue #1938): разрешение, ровно один файл, слияние, остановки.

Настоящий PostgreSQL, поддельный GitHub, статьи выпускает настоящий публикатор. Имен клиентов здесь нет (решение 83).
"""
import hashlib
from datetime import timedelta
from pathlib import Path
from xml.etree import ElementTree

import pytest
from fake_github import REPO, TOKEN, FakeGitHub
from helpers import ORIGIN, sign_in
from sqlalchemy import delete, select, text, update
from test_publisher import T0, new_article
from test_service_topics import SERVICE, topics
from test_site_repo_publisher import FORMAT, SITE, setup_client
from test_site_repo_publisher import Env as Articles

from echo_api import client_seat, dzen_feed, dzen_repo, dzen_routes, page_edit, repo_access, service_hold
from echo_api.models import (
    AppUser,
    Article,
    AuditLog,
    Client,
    DzenRepoFeed,
    DzenSetup,
    Membership,
    Publication,
    now,
)
from echo_api.publishing import page_call
from echo_api.publishing.content import sha256_text
from echo_api.publishing.github_repo import blob_sha
from echo_api.publishing.media import SCHEME
from echo_api.publishing.repo_format import RepoFormat

FILE = "public/dzen.xml"
FEED = SITE + "/dzen.xml"
URL = "/api/connections/dzen"
H = {"Origin": ORIGIN}
BODY = {"version": dzen_repo.VERSION, "site": "acme.example"}
NEXT = timedelta(hours=7)


class Deps(dzen_repo.Deps):
    """Сайт показывает файл основной ветки, как только он слит (built), и молчит, если так сказано (state)."""

    def __init__(self, gh):
        self.gh, self.transport, self.built, self.state, self.told, self.asked = gh, gh.transport(), True, None, [], []

    def reader(self, url):
        self.asked.append(url)
        if self.state:
            return {"state": self.state, **dzen_feed.NOTHING}
        data = self.gh.branches["main"]["files"].get(FILE) if self.built else None
        if data is None:
            return {"state": dzen_feed.NOT_FOUND, **dzen_feed.NOTHING}
        return dzen_feed.read(data.decode(), "acme.example", now())

    def notify(self, alert):
        self.told.append(alert)
        return True


class Env:
    def __init__(self, db, fmt=FORMAT, folder=True):
        self.db, self.gh = db, FakeGitHub()
        if folder:
            self.gh.foreign_file("public/favicon.svg", b"<svg/>")
        self.cid, _ = setup_client(db, self.gh, fmt=fmt)
        user = AppUser(yandex_uid="77", yandex_login="owner", display_name="Владелец")
        db.add(user)
        db.flush()
        self.uid = user.id
        db.add(Membership(user_id=user.id, client_id=self.cid, role="owner"))
        db.execute(update(Client).where(Client.id == self.cid).values(dzen_url="https://dzen.ru/acme"))
        db.commit()
        self.articles, self.deps, self.at = Articles(db, self.gh), Deps(self.gh), T0
        self.gh.calls.clear()

    def article(self, slug="kak-vybrat", **kw):
        """Статья выходит полным путем: запрос публикатора, слияние владельцем, живая страница."""
        aid = new_article(self.db, self.cid, slug, **kw)
        self.articles.run(days=1)
        self.gh.merge(max(self.gh.prs))
        self.articles.go_live(slug, self.db.get(Article, aid).title)
        self.articles.run(hours=1)
        self.db.expire_all()
        assert self.db.scalar(select(Publication.status).where(Publication.article_id == aid)) == "published"
        self.gh.calls.clear()
        return aid

    def allow(self):
        dzen_repo.allow(self.db, self.cid, self.uid, dzen_repo.place(self.db, self.cid))
        self.row().consent_at = self.at
        self.db.commit()

    def sweep(self, **step):
        """Проход, до которого подошел срок."""
        self.at += timedelta(**step)
        self.db.execute(update(DzenRepoFeed).values(next_at=self.at))
        self.db.commit()
        dzen_repo.sweep_once(at=self.at, deps=self.deps)
        self.db.expire_all()
        return self.row()

    def row(self):
        return self.db.get(DzenRepoFeed, self.cid, populate_existing=True)

    def view(self):
        return dzen_repo.view(self.db, self.cid)

    def file(self):
        return self.gh.branches["main"]["files"].get(FILE)

    def links(self):
        return [i.findtext("link") for i in ElementTree.fromstring(self.file()).findall("./channel/item")]


@pytest.fixture
def e(db):
    return Env(db)


# ---------- основной путь ----------

def test_the_file_appears_after_the_article_and_reads_as_a_feed(e):
    e.article(body="Польза.</p>\n<p>Позвоните нам.</p>\n<table><thead><tr><th>Шкаф</th><th>Размер</th></tr></thead>"
              "<tbody><tr><td>Низ</td><td>60</td></tr></tbody></table><p>Конец.")
    before = dict(e.gh.branches["main"]["files"])
    assert e.view() == {"state": "offer", "reason": None, "path": FILE, "pull": None, "version": dzen_repo.VERSION}
    e.allow()
    row = e.sweep()
    assert (row.status, row.reason, row.mark, row.base_blob) == ("on", None, None, blob_sha(e.file()))
    after = dict(e.gh.branches["main"]["files"])
    assert set(after) - set(before) == {FILE} and {k: after[k] for k in before} == before
    assert len(e.gh.merges) == 1 and e.gh.prs[max(e.gh.prs)]["head"].startswith("echo/edit-")
    found = dzen_feed.read(e.file().decode(), "acme.example", now())
    assert (found["state"], found["items"], found["bad"]) == ("ok", 1, 0)
    xml = e.file().decode()
    assert e.links() == [SITE + "/blog/kak-vybrat/"]
    assert "Польза." in xml and "<b>Низ</b>: 60" in xml and "Позвоните" not in xml
    assert 'url="https://echo-ai.tech/dzen/1.png"' in xml and "noindex" in xml
    assert e.view()["state"] == "placed" and dzen_repo.feeds(e.db, e.cid)
    assert e.db.scalar(select(AuditLog.detail).where(AuditLog.action == "dzen_repo.merged")) == {"number": 2}
    assert e.sweep().live_at is not None and e.deps.told == []


def test_the_same_articles_write_nothing_and_a_new_one_waits_six_hours(e):
    e.article()
    e.allow()
    e.sweep()
    e.gh.calls.clear()
    for _ in range(3):
        e.sweep(hours=1)
    assert e.gh.calls == [], "без новой статьи к GitHub не обращаемся"
    e.sweep(days=1)
    assert e.gh.calls and e.gh.writes() == [], "раз в сутки смотрим, на месте ли файл"
    e.gh.calls.clear()
    e.sweep(hours=1)
    assert e.gh.calls == []
    e.db.execute(update(DzenRepoFeed).values(merged_at=e.at))
    e.article("vtoraya")
    e.sweep(minutes=30)
    assert len(e.links()) == 1 and e.gh.calls == []
    e.sweep(hours=6)
    assert e.links() == [SITE + "/blog/vtoraya/", SITE + "/blog/kak-vybrat/"]
    assert len(e.gh.merges) == 2


def test_without_permission_nothing_is_written(e):
    e.article()
    assert dzen_repo.sweep_once(at=T0 + timedelta(days=30), deps=e.deps) == 0
    assert e.gh.calls == [] and e.deps.asked == [] and e.row() is None


@pytest.mark.parametrize("change", [
    {"consent_version": "2026-01-01.1"}, {"consent_by": None}])
def test_another_text_or_owner_means_no_permission(e, change):
    e.article()
    e.allow()
    e.db.execute(update(DzenRepoFeed).values(**change))
    e.db.commit()
    assert e.view()["state"] == "offer" and not dzen_repo.feeds(e.db, e.cid)
    assert e.sweep().status == "off" and e.gh.calls == [] and e.file() is None


def test_the_project_was_handed_to_another_person(e):
    e.article()
    e.allow()
    e.db.execute(text("DELETE FROM membership"))
    e.db.commit()
    assert e.sweep().status == "off" and e.gh.calls == []


# ---------- чужой файл ----------

@pytest.mark.parametrize("data", [b"<rss/>", b""])
def test_a_file_that_is_already_there_is_not_touched(e, data):
    e.article()
    e.gh.foreign_file(FILE, data)
    e.allow()
    row = e.sweep()
    assert (row.status, row.reason) == ("stopped", "taken")
    assert e.file() == data and e.gh.writes() == []
    assert e.view()["state"] == "stopped"
    e.gh.calls.clear()
    e.sweep(days=30)
    assert e.gh.calls == [], "дальше только по новому разрешению"


@pytest.mark.parametrize(("state", "status", "reason"), [
    ("ok", "stopped", "taken"), ("broken", "stopped", "taken"), ("no_data", "on", "site_silent")])
def test_the_site_already_serves_a_feed_or_is_silent(e, state, status, reason):
    e.article()
    e.deps.state = state
    e.allow()
    row = e.sweep(days=2)
    assert (row.status, row.reason) == (status, reason) and e.gh.writes() == []
    e.deps.state = None
    e.sweep(days=1)
    assert (e.file() is None) == (status == "stopped")


def test_no_public_folder(db):
    e = Env(db, folder=False)
    e.article()
    e.allow()
    assert e.sweep().reason == "no_folder" and e.gh.writes() == []
    e.gh.foreign_file("public/favicon.svg", b"<svg/>")
    e.allow()
    assert e.sweep(days=1).status == "on" and e.file()


def test_the_file_appeared_while_the_request_was_open(e):
    e.article()
    e.gh.mergeable = None
    e.allow()
    assert e.sweep().status == "open"
    e.gh.foreign_file(FILE, b"<rss/>")
    e.gh.mergeable = True
    row = e.sweep(minutes=5)
    assert (row.status, row.reason, row.mark) == ("stopped", "taken", None)
    assert e.file() == b"<rss/>" and e.gh.prs[2]["state"] == "closed" and e.gh.merges == []


@pytest.mark.parametrize("gone", [False, True])
def test_the_owner_changed_or_removed_our_file(e, gone):
    e.article()
    e.allow()
    e.sweep()
    if gone:
        del e.gh.branches["main"]["files"][FILE]
    else:
        e.gh.foreign_file(FILE, b"<rss>moe</rss>")
    e.article("vtoraya")
    row = e.sweep(days=1)
    assert (row.status, row.reason) == ("stopped", "removed" if gone else "changed")
    assert e.file() == (None if gone else b"<rss>moe</rss>") and e.gh.writes() == []
    e.allow()  # разрешил снова: удаленный ставим заново, измененный теперь как чужой
    row = e.sweep(days=1)
    if gone:
        assert len(e.links()) == 2
        return
    assert (row.status, row.reason) == ("stopped", "taken") and e.file() == b"<rss>moe</rss>"
    del e.gh.branches["main"]["files"][FILE]  # сделал, как просит экран: удалил и разрешил
    e.allow()
    e.sweep(days=1)
    assert len(e.links()) == 2


def test_the_old_feed_is_still_on_the_site_after_the_file_is_gone(e):
    """Файл владелец убрал, а сайт еще не собрался: первые сутки ждем, а не считаем ленту чужой."""
    e.article()
    e.deps.state = "ok"
    e.allow()
    row = e.sweep(hours=1)
    assert (row.status, row.reason) == ("on", "taken") and e.gh.writes() == []
    e.deps.state = None
    assert e.sweep(hours=1).status == "on" and e.file()


@pytest.mark.parametrize("there", [None, b"<rss>moe</rss>"])
def test_a_removed_or_changed_file_is_noticed_without_a_new_article(e, there):
    e.article()
    e.allow()
    e.sweep()
    del e.gh.branches["main"]["files"][FILE]
    if there:
        e.gh.foreign_file(FILE, there)
    assert e.sweep(hours=1).status == "on"
    row = e.sweep(days=1)
    assert (row.status, row.reason) == ("stopped", "changed" if there else "removed") and e.file() == there


# ---------- снятые статьи ----------

def withdraw(e, article_id):
    e.db.execute(update(Article).where(Article.id == article_id).values(withdrawn_at=now()))
    e.db.commit()


def test_a_withdrawn_article_leaves_the_file_even_when_it_was_the_last(e):
    aid = e.article()
    e.allow()
    e.sweep()
    withdraw(e, aid)
    e.sweep(days=1)
    assert e.links() == [] and b"kak-vybrat" not in e.file()
    row = e.sweep(days=1)
    assert row.status == "on" and len(e.gh.merges) == 2, "пустую ленту второй раз не пишем"


def test_a_withdrawn_article_does_not_come_out_of_a_waiting_request(e):
    first = e.article()
    e.article("vtoraya")
    e.gh.protected = True
    e.allow()
    e.sweep()
    withdraw(e, first)
    row = e.sweep(hours=1)
    number = max(e.gh.prs)
    assert (row.status, row.reason, row.pr_number) == ("open", "owner_merges", number)
    e.gh.merge(number)
    e.sweep(hours=1)
    assert e.links() == [SITE + "/blog/vtoraya/"] and e.row().base_blob == blob_sha(e.file())


def test_all_articles_are_withdrawn_before_the_first_file(e):
    aid = e.article()
    e.gh.protected = True
    e.allow()
    e.sweep()
    withdraw(e, aid)
    row = e.sweep(hours=1)
    assert (row.status, row.reason, row.mark) == ("on", "no_articles", None)
    assert e.gh.prs[2]["state"] == "closed" and e.file() is None


@pytest.mark.parametrize("after", [False, True])
def test_the_owner_merges_while_we_refresh_the_request(e, after):
    """Владелец слил запрос до или после нашей дозаписи: файл все равно наш и дальше обновляется."""
    first = e.article()
    e.article("vtoraya")
    e.gh.protected = True
    e.allow()
    e.sweep()
    number, seen = max(e.gh.prs), []
    withdraw(e, first)

    def merge(method, path):
        if not seen and (method == "PUT" and "/contents/" in path if not after
                         else method == "GET" and path.endswith("/pulls/%d/files" % number)):
            seen.append(path)
            e.gh.merge(number)
    e.gh.on_request = merge
    e.sweep(hours=1)
    e.gh.on_request, e.gh.protected = None, False
    assert seen
    e.sweep(minutes=30)
    e.sweep(days=1)
    row = e.sweep(days=1)
    assert row.status == "on" and row.base_blob == blob_sha(e.file()) and e.links() == [SITE + "/blog/vtoraya/"]


# ---------- запрос на слияние ----------

@pytest.mark.parametrize("guard", ["protected", "blocked", "edited"])
def test_the_owner_merges_when_we_may_not(e, guard):
    e.article()
    e.gh.protected = guard == "protected"
    e.gh.mergeable_state = "blocked" if guard == "blocked" else "clean"
    if guard == "edited":
        e.gh.mergeable = None
    e.allow()
    e.sweep()
    if guard == "blocked":  # первый отказ: проверки репозитория могут еще идти
        assert (e.view()["state"], e.view()["reason"]) == ("work", "checks")
        e.sweep(minutes=30)
    if guard == "edited":
        e.gh.owner_edit(2, FILE, b"<rss>moe</rss>")
        e.gh.mergeable = True
        e.sweep(minutes=5)
    assert e.gh.merges == [] and e.file() is None
    assert e.view()["state"] == "wait" and e.view()["pull"] == "https://github.com/%s/pull/2" % REPO
    e.gh.merge(2)
    assert e.sweep(hours=1).status == "on" and e.view()["state"] == "placed"
    if guard == "edited":
        e.article("vtoraya")
        assert e.sweep(days=1).reason == "changed" and e.file() == b"<rss>moe</rss>"


def test_any_branch_rule_leaves_the_merge_to_the_owner(e):
    """Правила, которые статьям через приложение не мешают, для ленты тоже защита: так сказано в разрешении."""
    fmt = RepoFormat.parse(FORMAT, SITE)
    articles = page_edit.Deps().repo(TOKEN, REPO, fmt, app_rules=True)
    ours = e.deps.repo(TOKEN, REPO, fmt, app_rules=True)
    assert (articles._app_rules, ours._app_rules) == (True, False)
    articles.close()
    ours.close()


def test_the_owner_closed_the_request(e):
    e.article()
    e.gh.protected = True
    e.allow()
    e.sweep()
    e.gh.close(2)
    row = e.sweep(hours=1)
    assert (row.status, row.reason) == ("stopped", "pr_closed")
    e.sweep(days=5)
    assert len(e.gh.prs) == 2
    e.gh.protected = False
    e.allow()
    e.sweep(days=1)
    assert len(e.gh.prs) == 3 and e.file()


@pytest.mark.parametrize(("method", "rx"), [("POST", r"/pulls$"), ("PUT", r"/contents/"), ("POST", r"/git/refs$"),
                                            ("PUT", r"/merge$")])
def test_a_lost_answer_does_not_open_a_second_request(e, method, rx):
    e.article()
    e.allow()
    e.gh.fail_after = [(method, rx, 502)]
    row = e.sweep()
    assert (row.next_at, row.reason) == (e.at + dzen_repo.IDLE, None), "сеть подвела: повтор скоро и без слов об отказе"
    e.gh.fail_after = []
    e.sweep(minutes=30)
    e.sweep(minutes=30)
    assert len(e.gh.prs) == 2 and e.file() and e.row().status == "on"


def test_a_new_article_after_a_broken_start_goes_into_the_file(e):
    e.article()
    e.allow()
    e.gh.fail = [("PUT", r"/contents/", 502)]
    first = e.sweep().mark
    e.gh.fail = []
    e.article("vtoraya")
    e.sweep(minutes=30)
    assert len(e.links()) == 2 and first and len(e.gh.merges) == 1


# ---------- выключение и остановки ----------

def test_switching_off_closes_our_request_and_keeps_the_file(e):
    e.article()
    e.gh.protected = True
    e.allow()
    e.sweep()
    dzen_repo.forbid(e.db, e.cid, e.uid)
    e.db.commit()
    row = e.sweep(minutes=5)
    assert (row.status, row.mark, row.consent_at) == ("off", None, None) and e.gh.prs[2]["state"] == "closed"
    e.gh.protected = False
    e.allow()
    e.sweep(days=1)
    data = e.file()
    dzen_repo.forbid(e.db, e.cid, e.uid)
    e.db.commit()
    e.article("vtoraya")
    e.sweep(days=1)
    assert e.file() == data and e.gh.calls == []
    e.allow()
    e.sweep(days=1)
    assert len(e.links()) == 2, "наш файл после нового разрешения обновляем дальше"


@pytest.mark.parametrize("when", ["before", "during"])
def test_our_file_stays_ours_when_it_was_merged_around_the_switch_off(e, when):
    e.article()
    e.gh.protected = True
    e.allow()
    e.sweep()
    if when == "before":
        e.gh.merge(2)
    dzen_repo.forbid(e.db, e.cid, e.uid)
    e.db.commit()
    if when == "during":  # слияние уже ушло, а строку выключили раньше его ответа
        e.gh.merge(2)
    row = e.sweep(minutes=5)
    assert (row.status, row.mark, row.base_blob) == ("off", None, blob_sha(e.file()))
    assert e.view()["state"] == "off", "файл стоит, но не обновляется: это видно"
    e.gh.protected = False
    e.article("vtoraya")
    e.allow()
    e.sweep(days=1)
    assert e.row().status == "on" and len(e.links()) == 2


def test_the_same_file_is_already_in_the_branch(e):
    """Слияние прошло мимо нас (владелец или второй процесс): файл наш, а не чужой."""
    e.article()
    e.gh.mergeable = None
    e.allow()
    e.sweep()
    e.gh.foreign_file(FILE, next(b["files"][FILE] for n, b in e.gh.branches.items() if n.startswith("echo/edit-")))
    row = e.sweep(minutes=5)
    assert (row.status, row.base_blob, row.mark) == ("on", blob_sha(e.file()), None)
    assert e.gh.prs[2]["state"] == "closed"


def test_another_repository_is_not_asked_about_the_old_request(e):
    e.article()
    e.gh.protected = True
    e.allow()
    e.sweep()
    e.db.execute(text("UPDATE repo_access SET repo = 'acme/new-site'"))
    e.db.commit()
    e.gh.calls.clear()
    assert e.sweep(hours=1).status == "off"
    row = e.sweep(minutes=5)
    assert row.mark is None and e.gh.calls == [] and e.view()["state"] == "offer"
    assert e.db.scalar(text("SELECT status FROM repo_access")) == "active"


def test_the_request_is_closed_when_the_access_comes_back(e):
    e.article()
    e.gh.protected = True
    e.allow()
    e.sweep()
    dzen_repo.forbid(e.db, e.cid, e.uid)
    before = e.db.scalar(text("SELECT status FROM repo_access"))
    repo_access.mark_problem(e.db, e.cid, REPO, "token_invalid")
    e.db.commit()
    assert e.sweep(minutes=5).mark is not None
    e.db.execute(text("UPDATE repo_access SET status = :s, reason = NULL"), {"s": before})
    e.db.commit()
    assert e.sweep(hours=1).mark is None and e.gh.prs[2]["state"] == "closed"


def test_switched_off_between_the_checks_and_the_merge(e):
    e.article()
    e.allow()

    def off(method, path):
        if method == "GET" and path.endswith("/pulls/2/files"):
            with dzen_repo.session_factory()() as other:
                dzen_repo.forbid(other, e.cid, None)
                other.commit()
    e.gh.on_request = off
    e.sweep()
    e.gh.on_request = None
    assert e.gh.merges == [] and e.file() is None and e.row().status == "off"
    e.sweep(minutes=5)
    assert e.gh.prs[2]["state"] == "closed"


def once(e, method, tail, act):
    """Один раз вмешаться перед запросом к GitHub."""
    done = []

    def look(m, path):
        if not done and m == method and path.endswith(tail):
            done.append(path)
            with dzen_repo.session_factory()() as other:
                act(other)
                other.commit()
    e.gh.on_request = look
    return done


@pytest.mark.parametrize("opened", [False, True])
def test_switched_off_before_the_first_write(e, opened):
    first = e.article()
    e.article("vtoraya")
    e.allow()
    if opened:
        e.gh.protected = True
        e.sweep()
        withdraw(e, first)  # состав сменился: запрос надо дописать
    e.gh.calls.clear()
    done = once(e, "GET", "/pulls/%d" % max(e.gh.prs) if opened else "/contents/public",
                lambda db: dzen_repo.forbid(db, e.cid, None))
    row = e.sweep(hours=1)
    assert done and e.gh.writes() == [] and row.status == "off"


def test_the_project_was_stopped_just_before_the_first_write(e, monkeypatch):
    e.article()
    e.allow()
    done = once(e, "GET", "/contents/public",
                lambda db: monkeypatch.setattr(service_hold, "service_hold", lambda *a, **kw: "suspended"))
    row = e.sweep()
    assert done and e.gh.writes() == [] and row.mark is None


@pytest.mark.parametrize("change", ["again", "merged", "stopped"])
def test_the_pass_does_not_write_over_a_newer_state(e, change):
    """Пока шла сеть, разрешение сняли и дали заново или файл остановили: итог старого прохода не о нем."""
    e.article()
    e.gh.mergeable = None
    e.allow()
    e.sweep()
    e.gh.mergeable = True

    def act(db):
        if change == "stopped":
            db.execute(update(DzenRepoFeed).values(status="stopped", reason="pr_closed"))
            return
        dzen_repo.forbid(db, e.cid, None)
        db.flush()
        dzen_repo.allow(db, e.cid, e.uid, dzen_repo.place(db, e.cid))
    late = change != "again"
    done = once(e, "PUT" if late else "GET", "/merge" if late else "/pulls/2/files", act)
    row = e.sweep(minutes=5)
    assert done and row.base_blob is None and row.status == ("stopped" if change == "stopped" else "open")
    assert len(e.gh.merges) == late
    if change != "stopped":
        assert e.sweep(minutes=5).base_blob == blob_sha(e.file()), "следующий проход видит, что запрос слит"


def test_the_file_appears_between_our_look_and_our_write(e):
    e.article()
    e.allow()
    done = once(e, "GET", "/contents/public", lambda db: e.gh.foreign_file(FILE, b"<rss/>"))
    e.deps.state = dzen_feed.NOT_FOUND  # сайт с новым файлом еще не собрался
    row = e.sweep()
    assert done and e.gh.prs.keys() == {1} and (row.reason, row.next_at) == (None, e.at + dzen_repo.IDLE)
    assert e.sweep(minutes=30).reason == "taken" and e.file() == b"<rss/>"


@pytest.mark.parametrize("why", ["hold", "network", "refused"])
def test_the_request_is_closed_later_when_it_cannot_be_now(e, monkeypatch, why):
    e.article()
    e.gh.protected = True
    e.allow()
    e.sweep()
    dzen_repo.forbid(e.db, e.cid, e.uid)
    e.db.commit()
    e.gh.calls.clear()
    with monkeypatch.context() as m:
        if why == "hold":
            m.setattr(service_hold, "service_hold", lambda *a, **kw: "suspended")
        else:
            e.gh.fail = [("GET", r"/pulls/2$", 502 if why == "network" else 422)]
        row = e.sweep(minutes=5)
        assert row.mark is not None and e.gh.writes() == []
        wait = {"hold": dzen_repo.HOUR, "network": dzen_repo.IDLE, "refused": dzen_repo.DAY}[why]
        assert row.next_at == e.at + wait
    e.gh.fail = []
    assert e.sweep(hours=1).mark is None and e.gh.prs[2]["state"] == "closed"


@pytest.mark.parametrize("what", ["hold", "restore", "channel", "access"])
def test_nothing_is_written_while_the_project_is_stopped(e, monkeypatch, what):
    e.article()
    e.allow()
    if what == "hold":
        monkeypatch.setattr(service_hold, "service_hold", lambda *a, **kw: "suspended")
    elif what == "restore":
        monkeypatch.setattr(page_edit.restore_guard, "held_readonly", lambda db: True)
    elif what == "channel":
        e.db.execute(update(Client).values(dzen_url=None))
    else:
        repo_access.mark_problem(e.db, e.cid, REPO, "token_invalid")
    e.db.commit()
    row = e.sweep()
    assert row.status == "on" and e.gh.calls == [] and e.file() is None
    assert e.view() is None or e.view()["reason"] == {"access": "no_access", "channel": None}.get(what, "paused")


def test_disconnecting_the_repository_ends_the_permission(e):
    e.article()
    e.allow()
    e.sweep()
    repo_access.revoke(e.db, e.cid, None)
    row = e.row()
    assert row.status == "off" and row.base_blob and e.view() is None


def test_one_broken_project_does_not_stop_the_sweep(e, monkeypatch):
    e.article()
    e.allow()
    monkeypatch.setattr(dzen_repo, "build", lambda *a, **kw: 1 / 0)
    with pytest.raises(dzen_repo.job_health.AllFailed, match="ZeroDivisionError"):
        e.sweep()
    assert e.row().next_at == e.at + timedelta(hours=1)


# ---------- живой сайт ----------

def test_the_site_does_not_serve_the_file_for_two_days(e):
    e.article()
    e.deps.built = False
    e.allow()
    e.sweep()
    assert e.sweep(hours=47).reason is None and e.deps.told == []
    e.sweep(hours=2)
    e.sweep(hours=6)
    assert e.view()["reason"] == "not_live" and len(e.deps.told) == 1
    e.deps.built = True
    row = e.sweep(hours=6)
    assert row.reason is None and row.live_at == e.at


# ---------- состав ----------

def test_what_goes_into_the_feed(e):
    ids = [e.article("s-%d" % i) for i in range(7)]
    e.db.execute(update(Article).where(Article.id == ids[6]).values(approved_sha256="0" * 64))
    assert e.view()["state"] == "offer"
    e.db.execute(update(Article).where(Article.id == ids[0]).values(withdrawn_at=now()))
    e.db.execute(update(Article).where(Article.id == ids[1]).values(segment="Клиники"))
    e.db.execute(update(Publication).where(Publication.article_id == ids[2]).values(last_reason="owner_edited"))
    e.db.execute(update(Article).where(Article.id == ids[3]).values(html="<p>подменили</p>"))
    pictures = '<p>Схема.</p><img src="%splan.png" alt="План">' % SCHEME
    e.db.execute(update(Article).where(Article.id == ids[5]).values(html=pictures, html_sha256=sha256_text(pictures)))
    e.db.execute(update(Publication).where(Publication.article_id == ids[4]).values(
        feed_call_text="Больше на acme.example"))
    e.db.commit()
    e.allow()
    e.sweep()
    assert e.links() == [SITE + "/blog/s-4/"]
    xml = e.file().decode()
    assert "/dzen/5.png" in xml, "номер картинки не зависит от снятых статей"
    assert '<p>Больше на <a href="https://acme.example">acme.example</a></p><p>Источник' in xml


def test_a_service_page_is_an_offer_and_stays_out_of_the_feed(e):
    """Тема с полем service: страница с ценой и призывом заказать, в Дзен она не идет (решение 2159)."""
    offer = e.article()  # «как выбрать», запрос темы SERVICE
    e.article("kak-hranit")
    e.allow()
    e.sweep()
    assert set(e.links()) == {SITE + "/blog/kak-vybrat/", SITE + "/blog/kak-hranit/"}, "без набора обе статьи"
    art = e.db.get(Article, offer)
    pub = e.db.scalar(select(Publication).where(Publication.article_id == offer))
    assert page_call._in_feed(e.db, art, pub, "repo")
    topics(e.db, e.cid, SERVICE, at=art.created_at - timedelta(days=1))
    e.sweep(hours=7)
    assert e.links() == [SITE + "/blog/kak-hranit/"]
    assert not page_call._in_feed(e.db, art, pub, "repo"), "подписи для Дзена у нее нет"
    assert page_call._in_feed(e.db, art, pub, "plugin"), "плагин признака не видит (Issue #2171)"


def test_no_articles_no_file(e):
    e.allow()
    row = e.sweep()
    assert row.reason == "no_articles" and e.gh.calls == []


def test_the_dzen_signature_is_ours_when_dzen_took_the_feed(e):
    e.article()
    e.allow()
    e.sweep()
    e.db.add(DzenSetup(client_id=e.cid, host="acme.example", feed_status="accepted", feed_status_at=now()))
    e.db.commit()
    assert page_call.feed(e.db, e.cid) == "repo" and not page_call.shared(e.db, e.cid)
    art, pub = e.db.execute(select(Article, Publication).join(
        Publication, Publication.article_id == Article.id)).first()
    assert page_call._in_feed(e.db, art, pub, "repo") and not page_call._in_feed(e.db, art, pub, "")
    art.segment = "Клиники"
    assert not page_call._in_feed(e.db, art, pub, "repo")
    e.db.rollback()
    dzen_repo.forbid(e.db, e.cid, e.uid)
    e.db.commit()
    assert page_call.feed(e.db, e.cid) == "" and page_call.shared(e.db, e.cid)


@pytest.mark.parametrize(("change", "path"), [
    ({}, FILE), ({"dir": "apps/web/src/content/blog"}, "apps/web/public/dzen.xml"), ({"dir": "content/blog"}, None),
    ({"generator": "custom", "body": "markdown"}, None)])
def test_where_the_file_goes(change, path):
    assert dzen_repo.file_path(RepoFormat.parse({**FORMAT, **change}, SITE)) == path


# ---------- кабинет ----------

@pytest.fixture
def cabinet(web, db, e):
    """Вошедший человек становится владельцем проекта e."""
    sign_in(web)
    uid = db.scalar(select(Membership.user_id).where(Membership.user_id != e.uid))
    db.execute(delete(Membership))
    db.add(Membership(user_id=uid, client_id=e.cid, role="owner"))
    db.commit()
    e.uid = uid
    return web


def test_cabinet_switches_the_feed_on_and_off(cabinet, e):
    e.article()
    assert cabinet.get(URL).json()["repo"]["state"] == "offer"
    r = cabinet.put(URL + "/repo", json=BODY, headers=H)
    assert r.status_code == 200 and r.json()["repo"]["state"] == "work"
    assert cabinet.put(URL + "/repo", json=BODY, headers=H).status_code == 200
    e.sweep()
    assert cabinet.get(URL).json()["repo"]["state"] == "placed"
    assert cabinet.delete(URL + "/repo", headers=H).json()["repo"]["state"] == "off"
    e.db.expire_all()
    assert list(e.db.scalars(select(AuditLog.action).where(
        AuditLog.action.like("dzen_repo.%"), AuditLog.actor_role == "client").order_by(AuditLog.created_at))) \
        == ["dzen_repo.on", "dzen_repo.off"]


@pytest.mark.parametrize(("body", "code"), [
    ({**BODY, "version": "old"}, "consent_outdated"), ({**BODY, "site": "other.example"}, "site_changed")])
def test_cabinet_refuses_another_text_or_site(cabinet, e, body, code):
    r = cabinet.put(URL + "/repo", json=body, headers=H)
    assert (r.status_code, r.json()["error"]) == (409, code) and e.row() is None


def test_cabinet_refuses_where_we_cannot_place_the_file(cabinet, e):
    e.db.execute(text("UPDATE repo_access SET format = jsonb_set(format, '{dir}', '\"content/blog\"')"))
    e.db.commit()
    assert cabinet.get(URL).json()["repo"] is None
    assert cabinet.put(URL + "/repo", json=BODY, headers=H).json()["error"] == "no_access"
    e.db.execute(update(Client).values(dzen_url=None))
    e.db.commit()
    assert cabinet.put(URL + "/repo", json=BODY, headers=H).json()["error"] == "no_channel"


def test_only_the_owner_allows(cabinet, e):
    e.db.execute(update(Membership).values(role="member"))
    e.db.commit()
    assert cabinet.get(URL).json()["repo"]["state"] == "offer"
    assert cabinet.put(URL + "/repo", json=BODY, headers=H).status_code == 403
    assert cabinet.delete(URL + "/repo", headers=H).status_code == 403
    assert e.row() is None


def seat(e, staff: bool):
    """Кабинет ведет сотрудник, клиент в него вошел. staff: за экраном сотрудник, иначе клиент."""
    member = AppUser(yandex_uid="78", yandex_login="second", display_name="Второй",
                     platform_role="client" if staff else "admin")
    e.db.add(member)
    e.db.flush()
    e.db.execute(update(AppUser).where(AppUser.id == e.uid).values(platform_role="admin" if staff else "client"))
    e.db.execute(update(Membership).where(Membership.user_id == e.uid).values(role="owner" if staff else "member"))
    e.db.add(Membership(user_id=member.id, client_id=e.cid, role="member" if staff else "owner"))
    e.db.commit()
    return member.id


def test_the_client_in_the_seat_decides_and_not_the_staff(cabinet, e):
    e.article()
    client = seat(e, staff=True)
    cabinet.headers["X-Echo-Project"] = str(e.cid)
    r = cabinet.put(URL + "/repo", json=BODY, headers=H)
    assert (r.status_code, r.json()["error"]) == (403, "client_decides") and e.row() is None
    e.uid = client
    e.allow()
    assert e.sweep().status == "on" and e.file()
    assert cabinet.delete(URL + "/repo", headers=H).json()["repo"]["state"] == "off", "выключить может и сотрудник"


def test_the_client_in_the_seat_allows_and_switches_off(cabinet, e):
    e.article()
    seat(e, staff=False)
    assert cabinet.put(URL + "/repo", json=BODY, headers=H).json()["repo"]["state"] == "work"
    assert e.sweep().consent_by == e.uid and e.file()
    assert cabinet.put(URL, json={"url": "https://dzen.ru/acme2"}, headers=H).status_code == 403, "канал не его"
    assert cabinet.delete(URL + "/repo", headers=H).json()["repo"]["state"] == "off"


@pytest.mark.parametrize("staff", [True, False])
def test_the_seat_changes_while_the_request_waits(cabinet, e, monkeypatch, staff):
    """Клиент вошел или потерял вход, пока запрос ждал блокировку: решает нынешнее состояние."""
    if not staff:
        seat(e, staff=False)
    real = dzen_routes.permits

    def late(on, cur, db):
        real(on, cur, db)
        if staff:
            seat(e, staff=True)
        else:
            e.db.execute(delete(Membership).where(Membership.user_id == e.uid))
            e.db.commit()
    monkeypatch.setattr(dzen_routes, "permits", late)
    r = cabinet.put(URL + "/repo", json=BODY, headers=H)
    assert (r.status_code, r.json()["error"]) == (403, "client_decides" if staff else "owner_only") and e.row() is None


def test_the_login_is_closed_while_the_client_switches_off(cabinet, e, monkeypatch):
    seat(e, staff=False)
    e.allow()
    real = dzen_routes.permits

    def late(on, cur, db):
        real(on, cur, db)
        e.db.execute(delete(Membership).where(Membership.user_id == e.uid))
        e.db.commit()
    monkeypatch.setattr(dzen_routes, "permits", late)
    assert cabinet.delete(URL + "/repo", headers=H).status_code == 403 and e.row().status == "on"


def test_a_disabled_client_pauses_the_permission_and_a_closed_login_ends_it(e):
    e.article()
    staff = seat(e, staff=False)
    e.allow()
    e.db.execute(update(AppUser).where(AppUser.id == e.uid).values(disabled_at=now()))
    e.db.commit()
    assert e.sweep().consent_by == e.uid and e.gh.calls == [] and not dzen_repo.feeds(e.db, e.cid)
    e.db.execute(update(AppUser).where(AppUser.id == e.uid).values(disabled_at=None))
    e.db.commit()
    assert e.sweep(hours=1).status == "on" and e.file()
    assert client_seat.close(e.db, e.db.get(AppUser, staff), e.cid, e.uid)
    e.db.commit()
    assert (e.row().status, e.row().consent_by) == ("off", None), "новый вход прежнее разрешение не вернет"


def test_closing_the_login_keeps_the_permission_of_the_staff(e):
    e.article()
    client = seat(e, staff=True)
    e.allow()
    assert client_seat.close(e.db, e.db.get(AppUser, e.uid), e.cid, client)
    e.db.commit()
    assert e.row().status == "on"


def test_cabinet_refuses_a_stopped_project(cabinet, e, monkeypatch):
    monkeypatch.setattr(service_hold, "is_held", lambda db, cid, level=None: level is None)
    r = cabinet.put(URL + "/repo", json=BODY, headers=H)
    assert (r.status_code, r.json()["error"]) == (409, "service_hold") and e.row() is None


def test_a_cyrillic_domain_gets_no_feed(e, monkeypatch):
    for host in ("https://пример.рф/dzen.xml", "https://xn--e1afmkfd.xn--p1ai/dzen.xml"):
        monkeypatch.setattr(dzen_feed, "place", lambda db, cid, host=host: (host, False, None))
        assert dzen_repo.place(e.db, e.cid) is None


def test_the_file_is_gone_before_our_update_is_merged(e):
    """Ждали свою прежнюю версию, а файла уже нет: удалил владелец, поверх этого не сливаем."""
    e.article()
    e.allow()
    e.sweep()
    e.article("vtoraya")
    e.gh.mergeable = None
    assert e.sweep(days=1).status == "open"
    del e.gh.branches["main"]["files"][FILE]
    e.gh.mergeable = True
    row = e.sweep(minutes=5)
    assert (row.status, row.reason) == ("stopped", "removed") and e.file() is None


def test_consent_text_is_pinned():
    """Текст разрешения меняется только вместе с версией: прежние разрешения с новым текстом не действуют."""
    src = (Path(__file__).resolve().parents[2] / "web/src/dzenRepo.ts").read_text(encoding="utf-8")
    block = src.split("// dzen-repo-text:begin\n")[1].split("// dzen-repo-text:end")[0]
    assert dzen_repo.VERSION in block
    assert (dzen_repo.VERSION, hashlib.sha256(block.encode()).hexdigest()) == ("2026-12-29.1",
        "b2454f8bc3aa007c53f040f4f0812440c45a05a698a5c85aca052c98c7e9b733")


def test_the_site_serves_the_pictures_of_the_plugin():
    """Сборка сайта в CI видит только каталог site, поэтому там копия (как обложки, test_covers)."""
    root = Path(__file__).resolve().parents[2]
    for n in range(1, dzen_repo.PICTURES + 1):
        ours = root / "app/echo_api/assets/wp-plugin/echo-ai-connect" / ("dzen-%d.png" % n)
        assert (root / "site/static/dzen" / ("%d.png" % n)).read_bytes() == ours.read_bytes()
