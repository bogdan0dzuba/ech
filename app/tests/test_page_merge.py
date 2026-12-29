"""Объединение слабых страниц (Issue #1359, этап 3, docs/PAGE-MERGE.md): список, пачки, живая проверка, возврат.

Настоящий PostgreSQL, поддельный GitHub и поддельный сайт, который собирается из ветки main. Имен клиентов здесь нет.
"""
import hashlib
import json
import uuid
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fake_github import REPO, TOKEN, FakeGitHub
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from sqlalchemy import delete, select, text, update
from test_page_edit import SEEN, only_the_button_decides, refused, slot  # noqa: F401 - фикстура для всего файла
from test_publisher import make_client, new_article, pub
from test_site_repo_publisher import FORMAT, SITE, setup_client

from echo_api import page_edit as pe
from echo_api import page_merge as pm
from echo_api import repo_access, site_blog, support, yandex_oauth
from echo_api.main import app
from echo_api.models import (
    AdminAccess,
    AppUser,
    AuditLog,
    Client,
    Membership,
    PageEditSetting,
    PageMergeBatch,
    PageMergeItem,
    PageTask,
    PageTrial,
    PlatformAuditLog,
    RepoAccess,
    Site,
    SiteIndexPage,
    now,
)
from echo_api.publishing import live_page, redirects
from echo_api.publishing import page_file as pf
from echo_api.publishing.base import Rejected
from echo_api.publishing.github_repo import NO_RULES_PLAN, GitHubClient, mark_line
from echo_api.publishing.merge_repo import Change, MergeRepo
from echo_api.publishing.page_links import page_id
from echo_api.publishing.page_repo import PageRepoError
from echo_api.publishing.repo_format import RepoFormat

DIR = "src/content/blog/"
RULES = "public/_redirects"
H = {"Origin": ORIGIN}
SECTION = "## Что взять с собой\n\nНа замер возьмите рулетку, план квартиры и список техники, которую хотите встроить."


def page(title, body="Обычный текст страницы, в котором нет ничего особенного."):
    return ("---\ntitle: %s\ndescription: Описание\n---\n\n%s\n\n## Источники\n\n- https://example.org/\n"
            % (title, body)).encode()


def url(slug):
    return "%s/blog/%s/" % (SITE, slug)


class Deps(pm.Deps):
    """Сайт собирается из ветки main: страницы есть, пока есть их файлы, переадресации берутся из файла правил."""

    def __init__(self, gh):
        self.gh, self.transport = gh, gh.transport()
        self.built, self.frozen = True, {}
        self.heads, self.moves = {}, {}
        self.seen = []

    def files(self):
        if self.built:
            self.frozen = dict(self.gh.branches["main"]["files"])
        return self.frozen

    def head(self, address):
        self.seen.append(address)
        if address in self.heads:
            return self.heads[address]
        data = self.files().get(DIR + address.rstrip("/").rsplit("/", 1)[1] + ".md")
        if data is None:
            return live_page.Head(live_page.NOT_FOUND)
        title = pf.read(data, {"title": "title"})["title"].value
        return live_page.Head(live_page.OK, title + " | Сайт", h1=title, text=live_page.norm_text(data.decode()))

    def moved(self, address, target):
        self.seen.append(address)
        if address in self.moves:
            return self.moves[address]
        if self.head(address).state == live_page.OK:
            return "still_there"
        to = None
        for line in self.files().get(RULES, b"").decode().splitlines():
            words = line.split()
            if words and words[0] == address[len(SITE):]:
                to = SITE + words[1]
        if to is None:
            return "ok" if target is None else "not_found"
        return "ok" if target is not None and page_id(to) == page_id(target) else "wrong_target"


class Env:
    def __init__(self, db, slugs=("silnaya", "a", "b", "c", "d"), on=True, rules=b"/old/ /new/ 301\n"):
        self.db, self.gh = db, FakeGitHub()
        for slug in slugs:
            self.gh.foreign_file(DIR + slug + ".md", page("Страница " + slug))
        if rules is not None:
            self.gh.foreign_file(RULES, rules)
        self.cid, _ = setup_client(db, self.gh)
        self.site = db.scalar(select(Site.id).where(Site.client_id == self.cid))
        user = AppUser(yandex_uid="77", yandex_login="owner", display_name="Владелец")
        db.add(user)
        db.flush()
        self.uid = user.id
        db.add(Membership(user_id=self.uid, client_id=self.cid, role="owner"))
        db.commit()
        self.deps, self.runner = Deps(self.gh), pe.InlineRunner()
        if on:
            self.allow()
        self.start = self.main()
        self.gh.calls.clear()

    def allow(self, on=True):
        pm.set_permission(self.db, client_id=self.cid, user_id=self.uid, on=on,
                          version=pm.PERMISSION_VERSION if on else None, **SEEN)

    def main(self):
        return dict(self.gh.branches["main"]["files"])

    def propose(self, *rows, **kw):
        slot(self.db)
        pe._LINK_AT.clear()
        rows = [{"url": url(r[0]), "target": url(r[1]) if r[1] else None, "section": r[2] if len(r) > 2 else None}
                for r in rows]
        got = pm.propose(self.db, client_id=self.cid, user_id=self.uid, rows=rows, deps=self.deps, **kw)
        return [r["error"] for r in got]

    def items(self, *slugs):
        self.db.rollback()
        self.db.expire_all()
        q = select(PageMergeItem).where(PageMergeItem.client_id == self.cid).order_by(PageMergeItem.created_at)
        got = {i.slug: i for i in self.db.scalars(q)}
        return [got[s] for s in slugs] if slugs else list(got.values())

    def every(self):
        """Все записи по порядку: у одной страницы их бывает несколько."""
        self.db.rollback()
        self.db.expire_all()
        return list(self.db.scalars(select(PageMergeItem).order_by(PageMergeItem.created_at)))

    def status(self, *slugs):
        return [i.status for i in self.items(*slugs)]

    def approve(self, *slugs, **kw):
        items = [(str(i.id), i.preview_sha) for i in self.items(*slugs) if i.status == "proposed"]
        pm.approve(self.db, client_id=self.cid, user_id=self.uid, items=items, deps=self.deps, runner=self.runner, **kw)

    def go(self, *rows):
        """Предложить, согласовать и довести до конца."""
        assert set(self.propose(*rows)) == {None}
        self.approve(*[r[0] for r in rows])
        self.sweep()

    def back(self, *slugs, **kw):
        ids = [str(i.id) for i in self.items(*slugs)]
        pm.start_rollback(self.db, client_id=self.cid, user_id=self.uid, ids=ids, deps=self.deps, runner=self.runner,
                          **kw)

    def sweep(self, n=4):
        """Следующие обходы, как если бы время ожидания прошло."""
        for _ in range(n):
            self.db.rollback()
            self.db.execute(update(PageMergeBatch).where(PageMergeBatch.next_at.is_not(None)).values(next_at=now()))
            self.db.commit()
            pm.sweep_once(self.deps)

    def batches(self):
        self.db.rollback()
        self.db.expire_all()
        return list(self.db.scalars(select(PageMergeBatch).order_by(PageMergeBatch.created_at)))

    def view(self):
        self.db.rollback()
        self.db.expire_all()
        return pm.view(self.db, self.cid)


@pytest.fixture
def st(db):
    return Env(db)


def rules_of(e):
    return e.main()[RULES].decode()


# ---------- основной путь ----------

def test_one_agreement_and_the_queue_does_the_rest(st):
    assert st.propose(("a", "silnaya"), ("b", "silnaya", SECTION), ("c", None), ("d", "silnaya")) == [None] * 4
    assert st.gh.writes() == [] and st.main() == st.start
    st.approve()
    st.sweep()
    assert st.status() == ["verified"] * 4
    files = st.main()
    assert {p for p in st.start if p not in files} == {DIR + s + ".md" for s in "abcd"}
    assert rules_of(st).startswith("/old/ /new/ 301\n") and sorted(rules_of(st).splitlines()[1:]) == [
        "/blog/%s/ /blog/silnaya/ 301" % s for s in "abd"]
    strong = files[DIR + "silnaya.md"].decode()
    assert strong.count(SECTION) == 1 and strong.index(SECTION) < strong.index("## Источники")
    assert strong.replace(SECTION + "\n\n", "") == st.start[DIR + "silnaya.md"].decode()
    # первая страница каждого вида шла одна, у каждой пачки свой PR с одним коммитом и меткой
    counts = [b["count"] for b in reversed(st.view()["batches"])]
    assert counts[0] == 1 and sum(counts) == 4 and len(st.gh.merges) == len(counts) >= 3
    assert all(len(pr["commits"]) == 1 for pr in st.gh.prs.values())
    journal = [j.action for j in st.db.scalars(select(AuditLog).where(AuditLog.action.like("page_merge.%")))]
    assert {"page_merge.permission", "page_merge.proposed", "page_merge.approved", "page_merge.batch",
            "page_merge.verified"} <= set(journal)
    assert not any("/blog/" in json.dumps(j.detail, ensure_ascii=False) for j in st.db.scalars(select(AuditLog)))


def test_return_restores_every_byte(st):
    st.go(("a", "silnaya", SECTION), ("b", "silnaya"), ("c", None))
    assert st.status() == ["verified"] * 3
    st.back("a", "b", "c")
    st.sweep()
    assert st.status() == ["rolled_back"] * 3 and st.main() == st.start
    refused("wrong_state", st.back, "a")
    assert st.propose(("a", None)) == [None]  # вернули: решение можно принять заново


def test_return_of_one_page_keeps_the_others_and_later_human_edits(st):
    st.go(("a", "silnaya", SECTION), ("b", "silnaya", "Про доставку и сборку отдельно: ее заказывают за неделю."))
    later = st.main()[DIR + "silnaya.md"].replace("Обычный".encode(), "Совсем другой".encode())
    st.gh.foreign_file(DIR + "silnaya.md", later)
    st.gh.foreign_file(RULES, rules_of(st).encode() + b"/x/ /y/ 301\n")
    st.back("a")
    st.sweep()
    assert st.status("a", "b") == ["rolled_back", "verified"]
    strong = st.main()[DIR + "silnaya.md"].decode()
    assert SECTION not in strong and "Про доставку" in strong and "Совсем другой" in strong
    assert "/blog/a/" not in rules_of(st) and "/blog/b/ " in rules_of(st) and "/x/ /y/" in rules_of(st)


@pytest.mark.parametrize("how", ["section", "rule", "link"])
def test_return_does_not_overwrite_what_the_owner_changed(st, how):
    st.go(("a", "silnaya", SECTION))
    if how == "section":
        strong = st.main()[DIR + "silnaya.md"]
        st.gh.foreign_file(DIR + "silnaya.md", strong.replace("рулетку".encode(), "метр".encode()))
    elif how == "rule":
        st.gh.foreign_file(RULES, rules_of(st).replace("/blog/a/ /blog/silnaya/", "/blog/a/ /uslugi/").encode())
    else:  # на месте страницы симлинк: читать и заменять его нельзя
        st.gh.foreign_file(DIR + "a.md", b"../b.md")
        st.gh.modes[DIR + "a.md"] = "120000"
    was = st.main()
    st.back("a")
    st.sweep()
    item, = st.items("a")
    assert st.main() == was and item.status == "verified"
    assert item.error == {"section": "changed_since", "rule": "rule_changed", "link": "changed_since"}[how]
    assert st.view()["items"][0]["can_rollback"]


@pytest.mark.parametrize("path", ["a.md", "a/index.md"])
def test_page_the_owner_put_back_stays_and_only_ours_is_removed(st, path):
    """Владелец сам вернул страницу с новым текстом: ее файл его, снимаем переадресацию и раздел, запись закрыта."""
    st.go(("a", "silnaya", SECTION))
    st.gh.foreign_file(DIR + path, page("Совсем другая статья"))
    if path != "a.md":
        st.deps.heads[url("a")] = live_page.Head(live_page.OK, "Совсем другая статья")
    st.back("a")
    st.sweep()
    now_ = st.main()
    assert st.status("a") == ["rolled_back"] and now_.pop(DIR + path) == page("Совсем другая статья")
    assert now_ == {p: d for p, d in st.start.items() if p != DIR + "a.md"}
    assert st.propose(("a", "silnaya")) == [None]


def test_edited_section_does_not_lock_a_page_the_owner_put_back(st):
    st.go(("a", "silnaya", SECTION))
    st.gh.foreign_file(DIR + "a.md", st.start[DIR + "a.md"].replace("Обычный".encode(), "Новый".encode()))
    st.gh.foreign_file(DIR + "silnaya.md", st.main()[DIR + "silnaya.md"].replace("рулетку".encode(), "метр".encode()))
    strong = st.main()[DIR + "silnaya.md"]
    st.back("a")
    st.sweep()
    assert st.status("a") == ["rolled_back"] and st.main()[DIR + "silnaya.md"] == strong
    assert "/blog/a/" not in rules_of(st)


def test_return_after_a_revert_on_github(st):
    st.go(("a", "silnaya", SECTION))
    for path, data in st.start.items():
        st.gh.foreign_file(path, data)
    st.back("a")
    st.sweep()
    assert st.status("a") == ["rolled_back"] and st.main() == st.start


def test_returning_one_section_does_not_glue_the_strong_page(db):
    e = Env(db, slugs=("a", "b"))
    e.gh.foreign_file(DIR + "silnaya.md", "---\ntitle: Страница silnaya\n---\n\nАбзац без перевода строки.".encode())
    e.go(("a", "silnaya", SECTION), ("b", "silnaya", "Второй перенесенный абзац, он остается на странице."))
    e.back("a")
    e.sweep()
    assert e.main()[DIR + "silnaya.md"].decode().endswith(
        "Абзац без перевода строки.\n\nВторой перенесенный абзац, он остается на странице.\n")


@pytest.mark.parametrize("mode", ["100755", "120000", "160000"])
def test_rules_file_that_is_not_plain_is_never_replaced(st, mode):
    st.gh.modes.update({RULES: mode, DIR + "c.md": mode})
    assert st.propose(("a", "silnaya"), ("b", None), ("c", None)) == ["redirects_unreadable", None, "file_unsupported"]
    st.gh.modes.clear()
    assert st.propose(("a", "silnaya")) == [None]
    st.gh.modes[RULES] = mode
    st.approve("a")
    st.sweep()
    assert st.status("a") == ["stale"] and st.main() == st.start


def test_file_that_stopped_being_plain_before_the_merge(st):
    """Договор назвал файл, которого не было; пока запрос открыт, на его месте появился симлинк."""
    repo = MergeRepo(GitHubClient(TOKEN, st.gh.repo, transport=st.gh.transport()), RepoFormat.parse(FORMAT, SITE))
    st.gh.mergeable_state = "blocked"
    st.gh.branches["main"]["files"].pop(RULES)
    st.gh.foreign_file(".echo-ai.json", json.dumps({"redirects": {"file": RULES, "kind": "netlify"}}).encode())
    st.propose(("a", "silnaya"))
    st.approve()
    st.gh.foreign_file("public", b"/drugoe")
    st.gh.modes["public"] = "120000"
    assert repo.tree().odd(RULES) and not repo.tree().odd("public2/x")
    st.gh.mergeable_state = "clean"
    st.sweep()
    assert st.gh.merges == [] and RULES not in st.main() and st.status("a") == ["stale"]


@pytest.mark.parametrize("protected, merged", [(False, True), (True, False)])
def test_private_repo_on_free_plan(st, protected, merged):
    """403 о бесплатном тарифе не защита, если protected ровно false (решение 1588)."""
    st.gh.branch_json = {"name": "main", "protected": protected, "protection": {"enabled": True}}
    st.gh.rules_refuse = (403, {"message": NO_RULES_PLAN, "status": "403"})
    st.propose(("a", "silnaya"))
    st.approve("a")
    st.sweep()
    assert bool(st.gh.merges) is merged


def test_return_does_not_wait_for_a_stuck_request(st):
    st.go(("a", "silnaya"))
    st.gh.mergeable_state = "blocked"
    st.propose(("b", "silnaya"))
    st.approve("b")
    assert st.status("b") == ["moving"]
    st.back("a")
    assert st.gh.prs[2]["state"] == "closed" and st.status("a", "b") == ["returning", "queued"]
    st.gh.mergeable_state = "clean"
    st.sweep()
    assert st.status("a", "b") == ["rolled_back", "verified"]


def test_request_merged_after_the_access_was_lost_can_be_returned(st):
    st.gh.mergeable_state = "blocked"
    st.propose(("a", "silnaya"))
    st.approve()
    pm.on_access_lost(st.db, st.cid, st.uid, "disconnected")
    st.db.commit()
    st.gh.merge(1)
    st.gh.mergeable_state = "clean"
    assert DIR + "a.md" not in st.main() and st.view()["items"][0]["can_rollback"]
    st.back("a")
    st.sweep()
    assert st.status("a") == ["rolled_back"] and st.main() == st.start


def lost_access(st):
    """Доступ отключили при открытом запросе, затем подключили снова."""
    st.gh.mergeable_state = "blocked"
    st.propose(("a", "silnaya"))
    st.approve()
    pm.on_access_lost(st.db, st.cid, st.uid, "disconnected")
    st.db.commit()
    st.gh.mergeable_state = "clean"
    st.allow()


def test_return_closes_the_request_left_open(st):
    """Иначе владелец слил бы его позже, и страница снова исчезла бы."""
    lost_access(st)
    st.back("a")
    st.sweep()
    assert st.status("a") == ["rolled_back"] and st.gh.prs[1]["state"] == "closed" and st.main() == st.start


def test_page_proposed_again_is_returned_by_its_new_row(st):
    lost_access(st)
    old, = st.items("a")
    old_id = str(old.id)
    st.propose(("a", "silnaya"))
    kw = {"client_id": st.cid, "user_id": st.uid, "deps": st.deps, "runner": st.runner}
    st.approve()
    pm.resume(st.db, **kw)  # прежняя неудача держит очередь, пока человек не продолжит
    st.sweep()
    assert [i.status for i in st.every()] == ["failed", "verified"]
    assert {i["id"]: i["can_rollback"] for i in st.view()["items"]}[old_id] is False
    refused("wrong_state", pm.start_rollback, st.db, ids=[old_id], **kw)


@pytest.mark.parametrize("new", ["proposed", "expired", "queued"])
def test_row_that_has_not_left_does_not_take_the_return_away(st, new):
    """Ж1: владелец слил прежний запрос, страницы на сайте нет, а новая запись на сайт еще не уходила."""
    expired = new == "expired"
    lost_access(st)
    old_id = str(st.items("a")[0].id)
    st.propose(("a", "silnaya"), ("b", "silnaya"))
    st.gh.merge(1)
    if expired:
        st.db.execute(update(PageMergeItem).where(PageMergeItem.status == "proposed").values(
            expires_at=now() - timedelta(hours=1)))
        st.db.commit()
    if new == "queued":
        st.approve("a")  # очередь стоит: прежняя часть не удалась
        assert [i.status for i in st.every()] == ["failed", "queued", "proposed"]
    assert DIR + "a.md" not in st.main()
    assert {i["id"]: i["can_rollback"] for i in st.view()["items"]}[old_id] is True
    pm.start_rollback(st.db, client_id=st.cid, user_id=st.uid, deps=st.deps, runner=st.runner, ids=[old_id])
    st.sweep()
    assert st.main() == st.start
    left = "expired" if expired else "rejected"
    assert sorted((i.slug, i.status) for i in st.every()) == sorted(
        [("a", "rolled_back"), ("a", left), ("b", "expired" if expired else "proposed")])


def two_rows(st, merged):
    """Две неудачные записи одной страницы: доступ отключали дважды. merged: страницу убрала вторая."""
    lost_access(st)
    st.gh.mergeable_state = "blocked"
    st.propose(("a", "silnaya"))
    kw = {"client_id": st.cid, "user_id": st.uid, "deps": st.deps, "runner": st.runner}
    st.approve()
    pm.resume(st.db, **kw)
    assert [i.status for i in st.every()] == ["failed", "moving"] and len(st.gh.prs) == 2
    if merged:
        st.gh.merge(2)  # владелец слил сам, а нашу переадресацию убрал
        st.gh.foreign_file(RULES, st.start[RULES])
        st.gh.mergeable_state = "clean"
        st.sweep(1)
    else:
        pm.on_access_lost(st.db, st.cid, st.uid, "disconnected")
        st.db.commit()
        st.gh.mergeable_state = "clean"
        st.allow()
    old, new = st.every()
    assert (old.status, new.status) == ("failed", "failed")
    return str(old.id), str(new.id), kw


def test_two_rows_of_one_removed_page_are_returned_by_the_newer(st):
    """Ж2: у обеих записей есть слитая или возможная часть, раньше общий запрос на возврат давал 500."""
    old, new, kw = two_rows(st, merged=True)
    assert {i["id"]: i["can_rollback"] for i in st.view()["items"]} == {old: False, new: True}
    refused("wrong_state", pm.start_rollback, st.db, ids=[old, new], **kw)
    pm.start_rollback(st.db, ids=[new], **kw)
    st.sweep()
    assert st.main() == st.start and [i.status for i in st.every()] == ["failed", "rolled_back"]


def test_two_unmerged_rows_of_one_page_are_not_returned_at_once(st):
    old, new, kw = two_rows(st, merged=False)
    assert {i["id"]: i["can_rollback"] for i in st.view()["items"]} == {old: True, new: True}
    refused("wrong_state", pm.start_rollback, st.db, ids=[old, new], **kw)
    pm.start_rollback(st.db, ids=[old], runner=SimpleNamespace(submit=lambda f: None),
                      **{k: v for k, v in kw.items() if k != "runner"})
    assert {i["id"]: i["can_rollback"] for i in st.view()["items"]} == {old: False, new: False}
    refused("wrong_state", pm.start_rollback, st.db, ids=[new], **kw)  # возврат по прежней уже идет
    st.sweep()
    assert st.main() == st.start


def test_changed_address_format_loses_the_strong_page(st):
    """Ж3: формат адресов сменили при открытом запросе. Раньше проход падал, и запрос держал возвраты до 14 дней."""
    st.go(("c", "silnaya"))
    st.gh.mergeable_state = "blocked"
    st.propose(("a", "silnaya"))
    st.approve("a")
    row = st.db.scalar(select(RepoAccess).where(RepoAccess.client_id == st.cid))
    row.format = {**row.format, "url": row.format["url"].replace("/blog/", "/stati/")}
    st.db.commit()
    st.gh.mergeable_state = "clean"
    assert pm.advance(st.batches()[-1].id, st.deps) != "error"
    st.sweep()
    item, = st.items("a")
    assert (item.status, item.error) == ("stale", "target_not_found")
    assert DIR + "a.md" in st.main() and st.gh.prs[2]["state"] == "closed"


def test_page_under_a_new_address_format_is_still_listed(st):
    """Файл тот же, адрес другой: раньше второе предложение давало 500."""
    st.propose(("a", None))
    row = st.db.scalar(select(RepoAccess).where(RepoAccess.client_id == st.cid))
    row.format = {**row.format, "url": row.format["url"].replace("/blog/", "/stati/")}
    st.db.commit()
    slot(st.db)
    pe._LINK_AT.clear()
    new = SITE + "/stati/a/"
    got = pm.propose(st.db, client_id=st.cid, user_id=st.uid, deps=st.deps,
                     rows=[{"url": new, "target": None, "section": None}])
    assert got == [{"url": new, "error": "already_listed"}] and len(st.every()) == 1


def test_reading_strong_pages_before_the_merge_is_limited(st, monkeypatch):
    """Медленный сайт: время вышло, запрос ждет следующего прохода, страница на месте."""
    st.gh.mergeable_state = "blocked"
    st.propose(("a", "silnaya"))
    st.approve()
    st.gh.mergeable_state = "clean"
    with monkeypatch.context() as slow:
        slow.setattr(pm, "PLAN_TIME", -1.0)
        st.sweep(2)
    assert st.gh.merges == [] and st.status("a") == ["moving"] and st.batches()[0].error == "target_not_ready"
    st.sweep()
    assert st.status("a") == ["verified"]


def test_withdraw_closes_only_our_own_branch():
    for ref, state, closed in (("echo/merge-m", "open", 1), ("feature", "open", 0), ("echo/merge-m", "closed", 0)):
        repo, calls = answering([("GET", "/pulls/7", 200, {"number": 7, "state": state, "head": {"ref": ref}}),
                                 ("PATCH", "/pulls/7", 200, {})])
        repo.withdraw(7, "m")
        assert len([c for c in calls if c[0] == "PATCH"]) == closed


@pytest.mark.parametrize("rules,want", [
    (b"/old/ /blog/a/ 301\n", "yes"), (b"/old/ %s/blog/a 301\n" % SITE.encode(), "yes"),
    (b"# /old/ /blog/a/ 301\n/old/ /blog/ab/ 301\n", "no"), (b"/old/\n", "no"), (None, "no"),
    (b"/old/ https://chuzhoj.example/blog/a 301\n", "no"), (b"\xff\xfe", "unknown")])
def test_preview_warns_about_old_redirects(db, rules, want):
    """С5: страницу убираем, а прежние адреса сайта ведут на нее."""
    e = Env(db, rules=rules)
    assert e.propose(("a", None), ("b", None)) == [None, None]
    got = {i["url"]: i["info"]["old_redirects"] for i in e.view()["items"]}
    assert got == {url("a"): want, url("b"): "unknown" if want == "unknown" else "no"}


def test_preview_says_how_many_pages_link_to_the_removed_one(db):
    """Убранная без переадресации страница оставляет мертвые ссылки на остальных (решение 1976)."""
    e = Env(db)
    alien = Client(name="Чужой", slug="chuzhoj")
    db.add(alien)
    db.flush()
    other = Site(client_id=alien.id, url=SITE, engine="wordpress")
    db.add(other)
    db.flush()

    def known(slug, links, client=e.cid, site=e.site, kind="page"):
        db.add(SiteIndexPage(client_id=client, site_id=site, url=url(slug), kind=kind, links=links))

    known("a", [url("a"), url("b")])
    known("b", [url("a")])  # уходит вместе с ней, хотя в списке стоит ниже
    known("c", [url("a").replace("https://", "http://www."), url("a") + "#x"])
    known("d", [url("a").rstrip("/")])
    known("e", [url("a")], kind="unreadable")
    known("f", None)
    db.add(SiteIndexPage(client_id=e.cid, site_id=e.site, url=url("staryj"), final_url=url("a"), kind="page",
                         links=[url("a")]))
    known("z", [url("a")], alien.id, other.id)
    db.commit()
    assert e.propose(("a", None), ("b", None)) == [None, None]
    assert {i["url"]: i["info"]["linked_from"] for i in e.view()["items"]} == {url("a"): 2, url("b"): 0}


def test_preview_without_the_index_does_not_say_that_nobody_links(db):
    e = Env(db)
    assert e.propose(("a", None)) == [None]
    assert e.view()["items"][0]["info"]["linked_from"] is None


@pytest.mark.parametrize("how,code", [("file", "target_not_found"), ("page", "target_not_found"),
                                      ("closed", "target_closed"), ("mismatch", "target_mismatch")])
def test_strong_page_is_looked_at_again_before_the_weak_one_goes(st, how, code):
    """Согласие действует до 14 дней: за это время сильную страницу могли убрать."""
    st.propose(("a", "silnaya"))
    if how == "file":
        st.deps.heads[url("silnaya")] = live_page.Head(live_page.OK, "Страница silnaya")  # сайт еще не пересобрался
        del st.gh.branches["main"]["files"][DIR + "silnaya.md"]
    else:
        st.deps.heads[url("silnaya")] = {
            "page": live_page.Head(live_page.NOT_FOUND), "mismatch": live_page.Head(live_page.MISMATCH),
            "closed": live_page.Head(live_page.OK, "Страница silnaya", robots=frozenset({"noindex"}))}[how]
    st.approve()
    assert st.status("a") == ["stale"] and st.items("a")[0].error == code and DIR + "a.md" in st.main()


@pytest.mark.parametrize("how,code", [("file", "target_not_found"), ("page", "target_not_found"),
                                      ("closed", "target_closed"), ("mismatch", "target_mismatch")])
def test_strong_page_lost_while_the_request_waits(st, how, code):
    """Запрос ждет слияния до двух недель: негодная страница выбывает, вторая сильная страница своих не теряет."""
    st.go(("c", "silnaya"))
    st.gh.mergeable_state = "blocked"
    st.propose(("a", "silnaya"), ("b", "d"))
    st.approve("a", "b")
    assert st.status("a", "b") == ["moving", "moving"]
    if how == "file":
        st.deps.heads[url("silnaya")] = live_page.Head(live_page.OK, "Страница silnaya")  # сайт еще не пересобрался
        del st.gh.branches["main"]["files"][DIR + "silnaya.md"]
    else:
        st.deps.heads[url("silnaya")] = {
            "page": live_page.Head(live_page.NOT_FOUND), "mismatch": live_page.Head(live_page.MISMATCH),
            "closed": live_page.Head(live_page.OK, "Страница silnaya", robots=frozenset({"noindex"}))}[how]
    st.gh.mergeable_state = "clean"
    st.sweep()
    assert st.status("a", "b") == ["stale", "verified"] and st.items("a")[0].error == code
    assert DIR + "a.md" in st.main() and DIR + "b.md" not in st.main()


def test_silent_site_holds_the_merge_but_keeps_the_request(st):
    st.gh.mergeable_state = "blocked"
    st.propose(("a", "silnaya"))
    st.approve()
    st.sweep(6)
    st.deps.heads[url("silnaya")] = live_page.Head(live_page.NOT_READY)
    st.gh.mergeable_state = "clean"
    st.sweep(3)
    assert st.status("a") == ["moving"] and st.gh.merges == [] and len(st.gh.prs) == 1
    assert st.batches()[0].error == "target_not_ready"
    del st.deps.heads[url("silnaya")]
    st.sweep()
    assert st.status("a") == ["verified"]


def test_branch_that_moved_while_the_site_was_read_is_planned_again(st, monkeypatch):
    st.gh.mergeable_state = "blocked"
    st.propose(("a", "silnaya"))
    st.approve()
    st.gh.mergeable_state = "clean"
    real, seen = pm._Pass._lost_target, []

    def slow(self):
        if not seen:
            st.gh.foreign_file(DIR + "a.md", page("Другой текст"))
        seen.append(1)
        return real(self)

    monkeypatch.setattr(pm._Pass, "_lost_target", slow)
    st.sweep()
    assert st.status("a") == ["stale"] and st.items("a")[0].error == "changed" and DIR + "a.md" in st.main()


def test_strong_page_closed_after_the_merge_stops_the_queue(st):
    st.deps.moves[url("a")] = "still_there"
    st.propose(("a", "silnaya"))
    st.approve()
    del st.deps.moves[url("a")]
    st.deps.heads[url("silnaya")] = live_page.Head(live_page.OK, "Страница silnaya", robots=frozenset({"noindex"}))
    st.sweep(5)
    assert st.status("a") == ["moving"] and st.view()["paused"]["error"] == "target_closed"


def test_new_way_of_redirects_starts_with_one_page(st):
    """Способ проверен через _redirects, а сайт перешел на другой файл: снова одна страница, остальные ждут."""
    st.go(("a", "silnaya"))
    del st.gh.branches["main"]["files"][RULES]
    st.gh.foreign_file(".htaccess", b"")
    st.deps.moves.update({url(s): "ok" for s in "bc"} | {url("d"): "ok"})
    st.propose(("d", None))
    st.approve("d")
    st.sweep()
    st.gh.mergeable_state = "blocked"
    st.propose(("b", "silnaya"), ("c", "silnaya"))
    st.approve("b", "c")
    assert st.status("b", "c") == ["moving", "queued"]
    st.gh.mergeable_state = "clean"
    st.sweep()
    assert st.status("b", "c") == ["verified", "verified"]


def test_silent_site_is_waited_for_but_not_forever(st):
    st.propose(("a", "silnaya"))
    st.deps.heads[url("silnaya")] = live_page.Head(live_page.NOT_READY)
    st.approve()
    assert st.status("a") == ["moving"] and st.batches()[0].error == "target_not_ready"
    st.sweep(6)
    assert st.status("a") == ["stale"] and st.gh.writes() == []


def test_return_done_by_hand_is_only_checked(st):
    st.go(("a", "silnaya"))
    st.gh.foreign_file(DIR + "a.md", st.start[DIR + "a.md"])
    st.gh.foreign_file(RULES, st.start[RULES])
    n = len(st.gh.prs)
    st.back("a")
    st.sweep()
    assert st.status("a") == ["rolled_back"] and len(st.gh.prs) == n


# ---------- список ----------

def test_rows_that_cannot_be_merged(st):
    st.gh.foreign_file(DIR + "e.md", page("Е"))
    st.gh.foreign_file(DIR + "e/index.md", page("Е"))
    st.deps.heads[url("d")] = live_page.Head(live_page.OK, "Совсем другой заголовок")
    st.deps.heads[SITE + "/uslugi/"] = live_page.Head(live_page.OK, "Услуги", robots=frozenset({"noindex"}))
    st.deps.heads[SITE + "/cena/"] = live_page.Head(live_page.NOT_FOUND)
    assert st.propose(("a", "a"), ("net", "silnaya"), ("e", None), ("d", None), ("a", "silnaya"), ("a", None),
                      ("silnaya", None), ("b", "a")) == [
        "same_page", "file_not_found", "file_ambiguous", "title_not_used", None, "already_listed", "is_target",
        "target_is_weak"]
    slot(st.db)
    pe._LINK_AT.clear()
    rows = [{"url": u, "target": t, "section": s} for u, t, s in (
        (SITE + "/", None, None), ("https://chuzhoj.example/blog/b/", None, None), (url("b"), SITE + "/", None),
        (url("b"), SITE + "/uslugi/", None), (url("b"), SITE + "/cena/", None),
        (url("b"), "https://chuzhoj.example/x/", None), (url("b"), None, SECTION), (url("b"), url("c"), "<script>"),
        (url("b"), url("c"), "## Только заголовок"))]
    got = pm.propose(st.db, client_id=st.cid, user_id=st.uid, rows=rows, deps=st.deps)
    assert [r["error"] for r in got] == [
        "not_in_format", "not_in_format", "bad_target", "target_closed", "target_not_found", "bad_target",
        "section_needs_target", "bad_section", "bad_section"]
    assert st.gh.writes() == [] and len(st.items()) == 1


def test_section_needs_a_file_but_a_plain_redirect_does_not(st):
    st.deps.heads[SITE + "/uslugi/"] = live_page.Head(live_page.OK, "Услуги", h1="Услуги")
    slot(st.db)
    rows = [{"url": url("a"), "target": SITE + "/uslugi/", "section": SECTION},
            {"url": url("a"), "target": SITE + "/uslugi/", "section": None}]
    got = pm.propose(st.db, client_id=st.cid, user_id=st.uid, rows=rows, deps=st.deps)
    assert [r["error"] for r in got] == ["target_no_file", None]


def test_preview_tells_what_is_lost(st):
    st.gh.foreign_file(DIR + "a.md", page("Страница a", "Раз два три.\n\n## Первое\n\nТекст.\n\n### Второе\n\nТекст."))
    st.propose(("a", "silnaya"))
    item = st.view()["items"][0]
    assert item["info"]["heads"] == ["Первое", "Второе", "Источники"] and item["info"]["words"] > 5
    assert item["info"]["visited"] is None and item["target_title"] == "Страница silnaya"
    assert item["title"] == "Страница a" and not item["can_rollback"]


@pytest.mark.parametrize("rules,contract,code", [
    (None, None, "no_redirects"),
    (b"", b"{", "redirects_contract"),
    (b"", b'{"redirects": {"file": "../x.json", "kind": "json"}}', "redirects_contract"),
    (b"/blog/a/ /elsewhere/ 302\n", None, "rule_exists"),
    (b"/z/ /blog/a/ 301\n", None, "rule_exists"),
])
def test_redirect_must_be_possible(db, rules, contract, code):
    e = Env(db, rules=rules)
    if contract is not None:
        e.gh.foreign_file(redirects.CONTRACT, contract)
    assert e.propose(("a", "silnaya"), ("a", None)) == [code, None]  # убрать страницу можно и без переадресаций


def test_redirects_file_named_by_the_contract_is_created(db):
    e = Env(db, rules=None)
    e.gh.foreign_file(redirects.CONTRACT, json.dumps(
        {"echo_ai": 1, "format": {}, "redirects": {"file": "seo/redirects.json", "kind": "json"}}).encode())
    assert e.propose(("a", "silnaya")) == [None]
    e.deps.moves[url("a")] = "ok"
    e.approve()
    e.sweep()
    assert json.loads(e.main()["seo/redirects.json"]) == {"/blog/a/": "/blog/silnaya/"}
    assert e.status() == ["verified"]


def trial(e, *pages):
    e.db.add(PageTrial(client_id=e.cid, kind="links", status="running", apply_until=now() + timedelta(days=9),
                       pages=[{"url": url(s), "arm": arm, "pair": 1, "read": False} for s, arm in pages]))
    e.db.commit()


def test_pages_of_a_running_trial_are_not_touched(st):
    trial(st, ("a", "link"), ("b", "control"))
    assert st.propose(("a", "silnaya"), ("b", None), ("c", "a"), ("d", "silnaya")) == [
        "trial_running", "trial_running", "trial_running", None]


def test_trial_started_after_the_proposal_or_the_agreement_wins(st):
    st.propose(("a", "silnaya"), ("b", "silnaya"))
    trial(st, ("b", "link"))
    refused("trial_running", st.approve)
    assert st.status() == ["proposed"] * 2 and st.main() == st.start
    st.db.execute(update(PageTrial).values(status="stopped", finished_at=now()))
    st.db.commit()
    st.gh.mergeable_state = "blocked"
    st.approve()
    st.db.execute(update(PageTrial).values(status="running", finished_at=None))
    st.db.commit()
    st.gh.mergeable_state = "clean"
    st.sweep()
    assert st.status("b")[0] == "stale" and DIR + "b.md" in st.main()


def test_trial_does_not_take_pages_that_are_leaving(st):
    st.propose(("a", "silnaya"))
    assert pm.leaving(st.db, st.site) == {page_id(url("a")), page_id(url("silnaya"))}


def test_page_with_a_link_of_the_running_trial_stays(st):
    """Источник ссылки: уберем его, и у проверяемой страницы пропадет то, что проверяем."""
    st.propose(("b", None))
    trial(st, ("a", "link"))
    st.db.add(pe.PageEdit(client_id=st.cid, site_id=st.site, url=url("b"), slug="b", repo=REPO, path=DIR + "b.md",
                          before_title="Страница b", after_title="Страница b", before_tokens={}, after_tokens={},
                          before_blob="0" * 40, after_blob="1" * 40, preview_sha="2" * 64, mark="m",
                          status="verified", expires_at=now(), links=[{"url": url("a"), "text": "x", "abs": False}]))
    st.db.commit()
    refused("trial_running", st.approve)
    pm.reject(st.db, client_id=st.cid, user_id=st.uid, ids=[str(st.items("b")[0].id)])
    assert st.propose(("b", None), ("c", "b")) == ["trial_running", None]  # вести на источник можно
    st.db.execute(update(PageTrial).values(status="stopped", finished_at=now()))
    st.db.commit()
    pm.reject(st.db, client_id=st.cid, user_id=st.uid, ids=[str(st.items("c")[0].id)])
    assert st.propose(("b", None)) == [None]


def test_new_owner_decides_anew(st):
    """Проект передали: согласованное при прежнем владельце на сайт не идет."""
    st.gh.mergeable_state = "blocked"
    st.propose(("a", "silnaya"), ("b", "silnaya"))
    st.approve()
    st.db.execute(update(Membership).where(Membership.user_id == st.uid).values(role="member"))
    st.db.commit()
    st.gh.mergeable_state = "clean"
    st.sweep()
    assert sorted(st.status()) == ["closed", "queued"] and st.main() == st.start and not st.view()["enabled"]
    refused("permission_off", st.propose, ("c", None))


def test_own_articles_and_own_blog_are_refused(st, monkeypatch):
    pub(st.db, new_article(st.db, st.cid, slug="a")).status = "published"
    st.db.commit()
    assert st.propose(("a", None)) == ["our_article"]
    monkeypatch.setattr(site_blog, "REPO_ID", st.db.scalar(select(RepoAccess.repository_id)))
    refused("own_blog", st.propose, ("b", None))
    assert st.view()["reason"] == "own_blog"


# ---------- согласие и разрешение ----------

def test_nothing_without_the_separate_permission(db):
    e = Env(db, on=False)
    pe.set_permission(db, client_id=e.cid, user_id=e.uid, on=True, version=pe.PERMISSION_VERSION, **SEEN)
    refused("permission_off", e.propose, ("a", None))
    refused("consent_outdated", pm.set_permission, db, client_id=e.cid, user_id=e.uid, on=True,
            version="2020-01-01.1", **SEEN)
    assert e.gh.calls == [] and not e.view()["enabled"]
    e.allow()
    assert e.view()["enabled"] and pe.enabled(db, e.site)


def test_permission_is_only_for_the_shown_repository_and_site(db):
    e = Env(db, on=False)
    ask = dict(client_id=e.cid, user_id=e.uid, on=True, version=pm.PERMISSION_VERSION)
    for seen in ({**SEEN, "repo": "acme-web/other"}, {**SEEN, "site_url": "https://other.example"}):
        refused("place_changed", pm.set_permission, db, **ask, **seen)
        db.rollback()
    for seen in ({}, {"repo": REPO}, {"site_url": SITE}):  # кабинет прежней сборки
        refused("consent_outdated", pm.set_permission, db, **ask, **seen)
    assert not pm.enabled(db, e.site)
    view = e.view()
    assert {k: view[k] for k in SEEN} == SEEN
    pm.set_permission(db, **ask, **SEEN)
    assert pm.enabled(db, e.site)


@pytest.mark.parametrize("module", [pe, pm])
def test_shown_place_keeps_letter_case_and_is_compared_exactly(db, module):
    """Заглавные буквы в имени репозитория кабинет получает как есть, и с ними разрешение включается."""
    e = Env(db, on=False)
    db.execute(update(RepoAccess).where(RepoAccess.client_id == e.cid).values(repo="Acme-Web/Site"))
    db.commit()
    shown = {k: module.view(db, e.cid)[k] for k in SEEN}
    assert shown == {"repo": "Acme-Web/Site", "site_url": SITE}
    ask = dict(client_id=e.cid, user_id=e.uid, on=True, version=module.PERMISSION_VERSION)
    for other in ({"repo": "acme-web/site"}, {"site_url": SITE + "/"}, {"site_url": SITE.upper()}):
        refused("place_changed", module.set_permission, db, **ask, **{**shown, **other})
        db.rollback()
    module.set_permission(db, **ask, **shown)
    assert module.enabled(db, e.site)


@pytest.mark.parametrize("module", [pe, pm])
def test_address_saved_while_the_permission_waited(db, monkeypatch, module):
    """Пока ждали строку сайта, в другом окне сохранили другой адрес на том же хосте: доступ цел, разрешения нет."""
    e, real = Env(db, on=False), module._lock

    def swap(session, site_id):
        with e.deps.factory()() as other:
            other.execute(update(Site).where(Site.id == site_id).values(url=SITE + "/new"))
            other.commit()
        real(session, site_id)
    monkeypatch.setattr(module, "_lock", swap)
    refused("place_changed", module.set_permission, db, client_id=e.cid, user_id=e.uid, on=True,
            version=module.PERMISSION_VERSION, **SEEN)
    db.rollback()
    assert not module.enabled(db, e.site)


def test_agreement_is_for_exactly_what_was_shown(st):
    st.propose(("a", "silnaya"), ("b", "silnaya"))
    a, b = st.items("a", "b")

    def agree(*items):
        pm.approve(st.db, client_id=st.cid, user_id=st.uid, items=list(items), deps=st.deps, runner=st.runner)

    refused("preview_changed", agree, (str(a.id), a.preview_sha), (str(b.id), a.preview_sha))
    refused("bad_list", agree, (str(a.id), a.preview_sha), (str(a.id), a.preview_sha))
    refused("not_found", agree, (str(a.id), a.preview_sha), (str(st.cid), b.preview_sha))
    refused("not_found", agree, ("x", "y"))
    assert st.status() == ["proposed"] * 2 and st.gh.writes() == []
    st.db.execute(update(PageMergeItem).where(PageMergeItem.id == b.id).values(expires_at=now() - timedelta(hours=1)))
    st.db.commit()
    refused("expired", agree, (str(a.id), a.preview_sha), (str(b.id), b.preview_sha))
    assert st.status("a", "b") == ["proposed", "expired"]


def test_preview_covers_every_visible_field(st):
    st.propose(("a", "silnaya", SECTION))
    item, = st.items("a")
    base = pm.preview_sha(item)
    for name, value in (("url", "u"), ("repo", "r"), ("path", "p"), ("blob", "b"), ("title", "t"),
                        ("target_url", None), ("target_title", "x"), ("section", None)):
        was = getattr(item, name)
        setattr(item, name, value)
        assert pm.preview_sha(item) != base, name
        setattr(item, name, was)
    st.db.rollback()


def test_turning_permission_off_stops_the_queue_for_good(st):
    st.gh.mergeable_state = "blocked"  # проверки сборки еще идут
    st.propose(("a", "silnaya"), ("b", "silnaya"))
    st.approve()
    assert sorted(st.status()) == ["moving", "queued"]
    assert st.batches()[0].next_at > now()
    st.allow(False)
    assert st.batches()[0].next_at <= now()  # запрос закроет ближайший обход, а не через часы
    st.allow()
    st.gh.mergeable_state = "clean"
    st.sweep()
    assert sorted(st.status()) == ["closed", "rejected"] and st.main() == st.start and st.gh.merges == []
    assert [p["state"] for p in st.gh.prs.values()] == ["closed"]  # открытым наш PR не остается


def test_permission_is_reread_right_before_the_merge(st):
    st.propose(("a", "silnaya"))

    def off(method, path):
        if method == "GET" and path.endswith("/rules/branches/main") or path.endswith("/branches/main"):
            st.gh.on_request = None
            st.db.execute(update(PageEditSetting).values(merge_version=None))
            st.db.commit()

    st.gh.on_request = off
    st.approve()
    assert st.gh.on_request is None and st.gh.merges == [] and st.main() == st.start


def test_staff_needs_the_current_owner(st):
    kw = {"staff": True}
    assert st.propose(("a", "silnaya"), **kw) == [None]
    st.db.execute(update(Membership).where(Membership.user_id == st.uid).values(role="member"))
    st.db.commit()
    refused("staff_not_allowed", st.approve, **kw)
    refused("staff_not_allowed", st.propose, ("b", None), **kw)
    st.db.execute(update(Membership).where(Membership.user_id == st.uid).values(role="owner"))
    st.db.commit()
    st.approve(**kw)
    st.sweep()
    st.db.execute(update(Membership).where(Membership.user_id == st.uid).values(role="member"))
    st.db.commit()
    refused("staff_not_allowed", st.back, "a", **kw)
    st.back("a")  # владельцу для возврата разрешение не нужно
    st.sweep()
    assert st.main() == st.start


@pytest.mark.parametrize("reason", ["disconnected", "site_changed"])
def test_losing_access_drops_everything_that_waits(st, reason):
    st.go(("c", "silnaya"))
    st.gh.mergeable_state = "blocked"
    st.propose(("a", "silnaya"), ("b", "silnaya"), ("d", None))
    st.approve("a", "b")
    st.db.rollback()
    pm.on_access_lost(st.db, st.cid, st.uid, reason)
    st.db.commit()
    assert st.status("a", "b") == ["failed"] * 2 and st.status("d", "c") == ["rejected", "verified"]
    assert {i.error for i in st.items("a", "b", "d")} == {reason} and not pm.enabled(st.db, st.site)
    st.gh.mergeable_state = "clean"
    st.sweep()
    assert DIR + "a.md" in st.main()


def test_rejected_pages_leave_the_queue(st):
    st.gh.mergeable_state = "blocked"
    st.propose(("a", "silnaya"), ("b", "silnaya"))
    st.approve()
    queued = [i for i in st.items() if i.status == "queued"]
    moving = [i for i in st.items() if i.status == "moving"]

    def drop(items):
        pm.reject(st.db, client_id=st.cid, user_id=st.uid, ids=[str(i.id) for i in items])

    refused("not_proposed", drop, moving)
    drop(queued)
    st.gh.mergeable_state = "clean"
    st.sweep()
    assert sorted(st.status()) == ["rejected", "verified"] and len(st.gh.merges) == 1


# ---------- очередь и пачки ----------

def many(db, n):
    slugs = ["p%02d" % i for i in range(n)]
    e = Env(db, slugs=("silnaya", *slugs))
    for i in range(0, n, pm.MAX_ROWS):
        assert set(e.propose(*((s, "silnaya") for s in slugs[i:i + pm.MAX_ROWS]))) == {None}
    return e, slugs


def test_batches_and_the_daily_limit(db):
    e, _ = many(db, 45)
    e.approve()
    e.sweep()
    assert [b["count"] for b in reversed(e.view()["batches"])] == [1, 20, 19]
    assert sorted(set(e.status())) == ["queued", "verified"] and e.status().count("queued") == 5
    e.db.execute(update(PageMergeBatch).values(created_at=now() - timedelta(hours=25)))
    e.db.commit()
    e.sweep()
    assert set(e.status()) == {"verified"}
    assert len(rules_of(e).splitlines()) == 46


def test_request_that_waited_for_a_day_still_counts(db):
    """Сборка сутки не давала слить: слитое сегодня входит в сегодняшний предел, когда бы часть ни собрали."""
    e, slugs = many(db, 70)
    e.approve(slugs[0])
    e.sweep()
    e.gh.mergeable_state = "blocked"
    e.approve(*slugs[1:])
    e.db.execute(update(PageMergeBatch).values(created_at=now() - timedelta(hours=25),
                                               merged_at=now() - timedelta(hours=25)).where(
        PageMergeBatch.merged_at.is_not(None)))
    e.db.execute(update(PageMergeBatch).values(created_at=now() - timedelta(hours=25)))
    e.db.commit()
    e.gh.mergeable_state, e.gh.merged_at = "clean", now().strftime("%Y-%m-%dT%H:%M:%SZ")
    before = set(e.main())
    e.sweep(8)
    assert len(before - set(e.main())) == pm.MAX_PER_DAY


def test_first_page_of_every_kind_goes_alone(st):
    st.propose(("a", "silnaya"), ("b", "silnaya"), ("c", None))
    st.deps.files()
    st.deps.built = False  # сборка сайта встала: он показывает прежние страницы
    st.approve()
    st.sweep(2)
    assert sorted(st.status()) == ["moving", "queued", "queued"] and len(st.gh.merges) == 1
    st.deps.built = True
    st.sweep()
    assert st.status() == ["verified"] * 3


def test_an_unproven_kind_does_not_join_a_proven_batch(st):
    st.go(("a", "silnaya"))
    st.propose(("b", "silnaya"), ("c", None), ("d", "silnaya"))
    st.gh.mergeable_state = "blocked"
    st.approve("b", "c", "d")
    assert st.status("b", "c", "d") == ["moving", "queued", "moving"]


def test_daily_limit_holds_an_unproven_kind_too(st, monkeypatch):
    monkeypatch.setattr(pm, "MAX_PER_DAY", 1)
    st.go(("a", "silnaya"))
    st.propose(("c", None))
    st.approve("c")
    st.sweep()
    assert st.status("a", "c") == ["verified", "queued"]


def test_first_failure_does_not_poll_the_whole_batch(st):
    st.go(("a", "silnaya"))
    st.deps.moves.update({url(s): "still_there" for s in "bcd"})
    st.propose(("b", "silnaya"), ("c", "silnaya"), ("d", "silnaya"))
    st.deps.seen.clear()
    st.approve("b", "c", "d")
    st.sweep(1)
    checks = st.batches()[-1].tries
    old = [u for u in st.deps.seen if u != url("silnaya")]
    assert 1 <= checks < pm.STRICT_TRIES + 1 and len(old) == checks
    st.sweep(5)
    assert set(st.deps.seen) == {url(s) for s in ("silnaya", "b", "c", "d")}


def test_page_with_an_unfinished_edit_waits(st):
    st.db.add(pe.PageEdit(client_id=st.cid, site_id=st.site, url=url("a"), slug="a", repo=REPO, path=DIR + "a.md",
                          before_title="Страница a", after_title="Новый", before_tokens={}, after_tokens={},
                          before_blob="0" * 40, after_blob="1" * 40, preview_sha="2" * 64, mark="m",
                          status="proposed", expires_at=now() + timedelta(days=1)))
    st.db.commit()
    assert st.propose(("a", "silnaya"), ("b", "silnaya")) == ["already_open", None]


def test_agreement_does_not_follow_the_site_to_another_repository(st):
    st.go(("a", "silnaya"))
    st.propose(("b", "silnaya"))
    st.db.execute(update(PageMergeItem).values(repo="drugoj/sajt"))
    st.db.commit()
    refused("repo_changed", st.approve, "b")
    refused("repo_changed", st.back, "a")


def test_trial_started_while_the_request_is_open_closes_it(st):
    st.gh.mergeable_state = "blocked"
    st.propose(("a", "silnaya"))
    st.approve()
    trial(st, ("silnaya", "control"))
    st.gh.mergeable_state = "clean"
    st.sweep()
    assert st.gh.merges == [] and st.main() == st.start and st.gh.prs[1]["state"] == "closed"
    assert st.status("a") == ["closed"] and st.batches()[0].error == "trial_running"


def test_batch_dropped_during_the_live_check_stays_dropped(st):
    st.propose(("a", "silnaya"))
    real = st.deps.moved

    def moved(address, target):
        st.db.rollback()
        pe._lock(st.db, st.site)  # как on_access_lost
        st.db.execute(update(PageMergeBatch).values(status="closed", error="no_access"))
        st.db.execute(update(PageMergeItem).values(status="failed", error="no_access"))
        st.db.commit()
        return "ok"

    st.deps.moved = moved
    st.approve()
    st.deps.moved = real
    assert st.batches()[0].status == "closed" and st.items("a")[0].error == "no_access"
    assert st.db.scalar(select(AuditLog.id).where(AuditLog.action == "page_merge.verified")) is None


def test_late_reading_after_the_merge_is_not_someone_elses_edit(st, monkeypatch):
    """GitHub сразу после слияния может отдать прежнее дерево: ждем, а не объявляем пачку чужой."""
    old = MergeRepo(GitHubClient(TOKEN, st.gh.repo, transport=st.gh.transport()), RepoFormat.parse(FORMAT, SITE)).tree()
    real, late = MergeRepo.tree, []

    def tree(self):
        if st.gh.merges and not late:
            late.append(1)
            return old
        return real(self)

    monkeypatch.setattr(MergeRepo, "tree", tree)
    monkeypatch.setattr(pe, "READ_LAG", timedelta(days=9999))  # дата слияния у поддельного GitHub постоянная
    st.go(("a", "silnaya"))
    assert late and st.status("a") == ["verified"]


def test_owner_merged_without_our_redirect(st):
    st.gh.mergeable_state = "blocked"
    st.propose(("a", "silnaya"))
    st.approve()
    st.gh.owner_edit(1, RULES, b"/old/ /new/ 301\n")
    st.gh.merge(1)
    st.sweep()
    assert st.batches()[0].status == "diverged" and st.status("a") == ["failed"]
    st.gh.mergeable_state = "clean"
    st.back("a")  # файл убран, вернуть его можно
    st.sweep()
    assert st.status("a") == ["rolled_back"] and DIR + "a.md" in st.main()


def test_pages_of_the_previous_site_are_not_read(st):
    st.deps.moves[url("a")] = "still_there"
    st.propose(("a", "silnaya"))
    st.approve()
    st.db.execute(update(Site).where(Site.id == st.site).values(url="https://drugoj.example"))
    st.db.commit()
    st.deps.seen.clear()
    st.sweep()
    assert st.deps.seen == [] and st.batches()[0].error == "site_changed" and st.status("a") == ["failed"]


def test_a_page_that_did_not_come_out_stops_the_queue(st):
    st.deps.moves[url("a")] = "not_permanent"
    st.propose(("a", "silnaya"))
    st.approve()
    st.propose(("b", "silnaya"))
    st.approve("b")
    st.sweep(6)
    view = st.view()
    assert view["paused"]["error"] == "not_permanent" and st.status("a", "b") == ["moving", "queued"]
    assert len(st.gh.merges) == 1 and st.items("a")[0].error == "not_permanent"
    # человек возвращает страницу, пачка закрывается, очередь ждет, пока он не продолжит
    st.back("a")
    st.sweep()
    assert st.status("a", "b") == ["rolled_back", "queued"] and st.main() == st.start
    assert st.view()["paused"]["error"] == "returned"
    pm.resume(st.db, client_id=st.cid, user_id=st.uid, deps=st.deps, runner=st.runner)
    st.sweep()
    assert st.status("b") == ["verified"] and st.view()["paused"] is None
    refused("wrong_state", pm.resume, st.db, client_id=st.cid, user_id=st.uid, deps=st.deps, runner=st.runner)


def test_old_address_without_the_redirect_is_named(st):
    st.deps.moves[url("a")] = "not_found"
    st.propose(("a", "silnaya"))
    st.approve()
    st.sweep(5)
    assert st.view()["paused"]["error"] == "no_redirect"


@pytest.mark.parametrize("head,code", [
    (live_page.Head(live_page.NOT_FOUND), "target_not_found"),
    (live_page.Head(live_page.OK, "Страница silnaya", text="без раздела"), "section_not_shown")])
def test_the_strong_page_is_checked_too(st, head, code):
    st.propose(("a", "silnaya", SECTION))
    st.deps.moves[url("a")] = "still_there"  # слито, сборка сайта еще идет
    st.approve()
    del st.deps.moves[url("a")]
    st.deps.heads[url("silnaya")] = head
    st.sweep(5)
    assert st.status("a") == ["moving"] and st.items("a")[0].error == code
    del st.deps.heads[url("silnaya")]
    st.sweep()
    assert st.status("a") == ["verified"]


def test_live_check_gives_up_after_two_weeks(st):
    st.deps.moves[url("a")] = "still_there"
    st.propose(("a", "silnaya"))
    st.approve()
    st.db.execute(update(PageMergeBatch).values(merged_at=now() - timedelta(days=15)))
    st.db.commit()
    st.sweep(1)
    batch, = st.batches()
    assert batch.status == "merged" and batch.next_at is None
    st.deps.moves.clear()
    st.db.execute(update(PageMergeBatch).values(checked_at=None))
    st.db.commit()
    pm.check(st.db, client_id=st.cid, deps=st.deps, runner=st.runner)  # кнопка «Проверить» работает и позже
    assert st.status("a") == ["verified"]


def test_changed_weak_page_drops_out_and_the_rest_goes(db):
    e, slugs = many(db, 6)
    e.approve(slugs[0])
    e.sweep()
    e.gh.foreign_file(DIR + "p03.md", page("Страница p03", "Владелец дописал текст."))
    e.approve(*slugs[1:])
    e.sweep()
    assert e.status("p03") == ["stale"] and e.items("p03")[0].error == "changed" and DIR + "p03.md" in e.main()
    assert e.status("p01", "p02", "p04", "p05") == ["verified"] * 4


def test_file_changed_while_the_request_was_open(st):
    st.gh.mergeable_state = "blocked"
    st.propose(("a", "silnaya", SECTION))
    st.approve()
    st.gh.foreign_file(DIR + "silnaya.md", page("Страница silnaya", "Владелец переписал сильную страницу целиком."))
    st.gh.mergeable_state = "clean"
    st.sweep()
    strong = st.main()[DIR + "silnaya.md"].decode()
    assert "Владелец переписал" in strong and SECTION in strong and st.status("a") == ["verified"]
    assert [p["state"] for p in st.gh.prs.values()] == ["closed", "closed"] and len(st.gh.merges) == 1
    assert st.gh.prs[1]["merged_at"] is None


def test_owner_closed_the_request(st):
    st.gh.mergeable_state = "blocked"
    st.propose(("a", "silnaya"), ("b", "silnaya"))
    st.approve()
    st.gh.close(1)
    st.gh.mergeable_state = "clean"
    st.sweep()
    assert sorted(st.status()) == ["closed", "queued"] and st.main() == st.start
    assert st.view()["paused"]["error"] == "closed"


def test_owner_commit_in_the_request_is_not_merged_by_us(st):
    st.gh.mergeable_state = "blocked"
    st.propose(("a", "silnaya"))
    st.approve()
    st.gh.owner_edit(1, DIR + "a.md", page("Страница a", "Оставляем."))
    st.gh.mergeable_state = "clean"
    st.sweep()
    assert st.gh.merges == [] and st.batches()[0].error == "edited" and st.status("a") == ["moving"]
    st.gh.merge(1)
    st.db.execute(text("update page_merge_batch set created_at = created_at - interval '2 hours'"))
    st.db.commit()
    st.sweep()
    assert st.batches()[0].status == "diverged" and st.status("a") == ["failed"] and DIR + "a.md" in st.main()


def test_extra_file_in_our_commit_is_not_merged(st):
    """Подмена содержимого ветки с нашей меткой: список файлов и версии сверяются."""
    st.gh.mergeable_state = "blocked"
    st.propose(("a", "silnaya"))
    st.approve()
    pr = st.gh.prs[1]
    pr["commits"][0]["files"].append("package.json")
    st.gh.branches[pr["head"]]["files"]["package.json"] = b"{}"
    st.gh.mergeable_state = "clean"
    st.sweep()
    assert st.gh.merges == [] and "package.json" not in st.main()
    pr["commits"][0]["files"].remove("package.json")
    st.gh.branches[pr["head"]]["files"][RULES] = b"/blog/a/ https://chuzhoj.example/ 301\n"
    st.sweep()
    assert st.gh.merges == []


@pytest.mark.parametrize("rx,method", [
    ("/git/trees$", "POST"), ("/git/commits$", "POST"), ("/git/refs$", "POST"), ("/pulls$", "POST"),
    (r"/pulls/1/merge$", "PUT"), ("/git/trees/", "GET"), ("/git/blobs/", "GET")])
@pytest.mark.parametrize("lost", [False, True])
def test_a_broken_call_is_repeated_without_a_second_request(st, rx, method, lost):
    assert st.propose(("a", "silnaya", SECTION)) == [None]
    (st.gh.fail_after if lost else st.gh.fail).append((method, rx, 502))
    st.approve()
    assert st.status("a") == ["moving"]
    st.gh.fail.clear()
    st.gh.fail_after.clear()
    st.sweep()
    assert st.status("a") == ["verified"] and len(st.gh.merges) == 1 and len(st.gh.prs) == 1


def test_github_refusal_pauses_the_queue_and_keeps_the_agreement(st):
    st.propose(("a", "silnaya"))
    st.gh.fail.append(("POST", "/git/refs$", 403))
    st.approve()
    st.sweep(1)
    assert st.status("a") == ["queued"] and st.batches()[0].status in ("failed", "stale")
    assert st.main() == st.start


def test_stopped_service_does_not_write(st, monkeypatch):
    st.propose(("a", "silnaya"))
    monkeypatch.setattr(pm, "_stopped", lambda db, cid: "service_hold")
    refused("service_hold", st.propose, ("b", None))
    refused("service_hold", st.approve)
    monkeypatch.undo()
    st.approve()
    st.sweep()
    monkeypatch.setattr(pm, "_stopped", lambda db, cid: "service_hold")
    refused("service_hold", st.back, "a")


def test_agreement_waits_out_a_stop_but_not_forever(st, monkeypatch):
    st.propose(("a", "silnaya"))
    runner, st.runner = st.runner, SimpleNamespace(submit=lambda fn: None)
    st.approve()
    st.runner = runner
    monkeypatch.setattr(pm, "_stopped", lambda db, cid: "work_unavailable")
    st.sweep()
    assert st.status("a") == ["queued"] and st.gh.writes() == []
    monkeypatch.undo()
    st.db.execute(update(PageMergeItem).values(approved_at=now() - timedelta(days=15)))
    st.db.commit()
    st.sweep()
    assert st.status("a") == ["expired"] and st.main() == st.start


def test_old_open_request_is_closed(st):
    st.gh.mergeable_state = "blocked"
    st.propose(("a", "silnaya"))
    st.approve()
    st.db.execute(update(PageMergeBatch).values(created_at=now() - timedelta(days=15)))
    st.db.commit()
    st.sweep()
    assert st.status("a") == ["closed"] and st.gh.prs[1]["state"] == "closed" and st.main() == st.start


def test_two_passes_do_not_work_on_one_batch(st):
    st.gh.mergeable_state = "blocked"
    st.propose(("a", "silnaya"))
    st.approve()
    batch, = st.batches()
    st.db.execute(update(PageMergeBatch).values(lease_until=now() + timedelta(minutes=5), next_at=now()))
    st.db.commit()
    st.gh.mergeable_state = "clean"
    assert pm.advance(batch.id, st.deps) == "busy" and st.gh.merges == []


def test_queue_item_of_the_page_watch_is_closed_and_reopened(st):
    st.db.add(PageTask(client_id=st.cid, url=url("a").rstrip("/"), kind="merge", status="in_work", target_url=None))
    st.db.commit()
    st.go(("a", "silnaya"))
    st.db.expire_all()
    assert st.db.scalar(select(PageTask.status)) == "done"
    st.back("a")
    st.sweep()
    assert st.db.scalar(select(PageTask.status)) is None


# ---------- репозиторий ----------

def test_symlinks_executables_and_big_trees_are_not_ours(st):
    repo = MergeRepo(GitHubClient(TOKEN, st.gh.repo, transport=st.gh.transport()), RepoFormat.parse(FORMAT, SITE))
    assert DIR + "a.md" in repo.tree().files
    st.gh.tree_truncated = True
    with pytest.raises(PageRepoError) as e:
        repo.tree()
    assert e.value.code == "repo_too_big"
    with pytest.raises(PageRepoError):
        repo.blob("0" * 40)


def answering(answers):
    """Репозиторий, которому GitHub отвечает как в answers: [(метод, конец пути, код, тело)]."""
    calls = []

    def handle(request):
        path = request.url.path
        calls.append((request.method, path))
        for method, end, code, body in answers:
            if request.method == method and path.endswith(end):
                return httpx.Response(code, json=body)
        return httpx.Response(404, json={"message": "Not Found"})

    client = GitHubClient(TOKEN, REPO, transport=httpx.MockTransport(handle))
    return MergeRepo(client, RepoFormat.parse(FORMAT, SITE)), calls


def test_only_plain_files_count():
    rows = [{"path": p, "type": t, "mode": m, "sha": "a" * 40} for p, t, m in (
        ("a.md", "blob", "100644"), ("link.md", "blob", "120000"), ("run.md", "blob", "100755"),
        ("dir", "tree", "040000"), ("sub", "commit", "160000"))]
    repo, _ = answering([("GET", "/git/trees/" + "c" * 40, 200, {"tree": rows, "truncated": False})])
    assert set(repo._tree("main", "c" * 40).files) == {"a.md"}


def test_file_that_is_not_the_named_version_is_not_used():
    repo, _ = answering([("GET", "/git/blobs/" + "a" * 40, 200, {"content": "0KLQtdC60YHRgg=="})])
    with pytest.raises(PageRepoError) as e:
        repo.blob("a" * 40)
    assert e.value.code == "file_unsupported"


def test_nothing_is_written_without_the_base_tree():
    """Коммит без base_tree стер бы весь остальной репозиторий."""
    sha = "a" * 40
    repo, calls = answering([("GET", "/git/commits/" + sha, 200, {"sha": sha, "tree": {}}),
                             ("POST", "/git/trees", 201, {"sha": sha})])
    with pytest.raises(PageRepoError):
        repo.commit(mark="m", commit=sha, changes=[Change("a.md", sha, None)], title="t")
    assert [c for c in calls if c[0] == "POST"] == []


def test_foreign_branch_with_our_name_is_not_ours():
    files = [{"filename": "a.md"}]
    for message, ok in (("t\n\n" + mark_line("m"), True), ("чужой коммит", False)):
        repo, _ = answering([("GET", "main...echo/merge-m", 200, {
            "commits": [{"sha": "a" * 40, "commit": {"message": message}}], "files": files})])
        if ok:
            repo._branch_ours("echo/merge-m", "main", ["a.md"], "m")
        else:
            with pytest.raises(Rejected):
                repo._branch_ours("echo/merge-m", "main", ["a.md"], "m")


def test_rename_is_a_deletion_and_a_new_file():
    repo, _ = answering([("GET", "/pulls/1/files", 200, [
        {"filename": "b.md", "previous_filename": "a.md", "status": "renamed", "sha": "b" * 40},
        {"filename": "c.md", "status": "removed", "sha": "c" * 40}])])
    assert repo._files(1) == {"a.md": None, "b.md": "b" * 40, "c.md": None}


# ---------- маршруты ----------

BASE = "/api/site/page-merge"
SOME = "6f1c9a52-8a0e-4a55-9d0b-0a7d3c1f2b11"
CALLS = (("POST", "/proposals", {"rows": [{"url": url("a"), "target": url("silnaya")}]}),
         ("POST", "/approve", {"items": [{"id": SOME, "preview_sha": ""}]}), ("POST", "/reject", {"ids": [SOME]}),
         ("POST", "/rollback", {"ids": [SOME]}), ("POST", "/resume", None), ("POST", "/check", None))


@pytest.fixture
def cabinet(web, gw, db):
    """(владелец, сотрудник, окружение)."""
    sign_in(web)
    db.execute(update(AppUser).values(platform_role="admin"))
    db.add(AdminAccess(user_id=db.scalar(select(AppUser.id)), section="clients"))
    db.commit()
    gw.info = yandex_oauth.YandexUser("4004", "petr", "Петр")
    staff, web = web, TestClient(app, follow_redirects=False)
    sign_in(web, "code-3")
    assert web.put("/api/site", json={"url": SITE, "engine": "static"}, headers=H).status_code == 200
    e = SimpleNamespace(cid=uuid.UUID(web.get("/api/me").json()["client"]["id"]), gh=FakeGitHub(), db=db)
    for slug in ("silnaya", "a", "b"):
        e.gh.foreign_file(DIR + slug + ".md", page("Страница " + slug))
    e.gh.foreign_file(RULES, b"")
    e.deps, e.runner = Deps(e.gh), pe.InlineRunner()
    repo_access.connect(db, repo_access.Checker(transport=e.gh.transport()), e.cid, None, REPO, TOKEN, consent=True,
                        limit=False, consent_version=repo_access.CONSENT_VERSION)
    repo_access.set_format(db, e.cid, FORMAT, None, html_checked=True)
    e.sweep = lambda: Env.sweep(e)
    app.dependency_overrides[pm.get_deps] = lambda: e.deps
    app.dependency_overrides[pm.get_runner] = lambda: e.runner
    pe._LINK_AT.clear()
    yield web, staff, e
    app.dependency_overrides.pop(pm.get_deps, None)
    app.dependency_overrides.pop(pm.get_runner, None)


def permit(web, on=True):
    r = web.put(BASE + "/permission", headers=H,
                json={"enabled": on, "version": pm.PERMISSION_VERSION if on else None, **SEEN})
    assert r.status_code == 200
    return r.json()


def test_cabinet_walks_the_whole_path(cabinet):
    web, _, e = cabinet
    v = web.get(BASE).json()
    assert (v["available"], v["enabled"], v["items"], v["batches"]) == (True, False, [], [])
    assert web.post(BASE + "/proposals", json=CALLS[0][2], headers=H).json() == {
        "error": "permission_off"}
    assert permit(web)["enabled"]
    r = web.post(BASE + "/proposals", headers=H, json={"rows": [*CALLS[0][2]["rows"], {"url": url("net")}]})
    assert r.status_code == 200, r.text
    assert [x["error"] for x in r.json()["results"]] == [None, "file_not_found"]
    item, = r.json()["items"]
    r = web.post(BASE + "/proposals", headers=H, json=CALLS[0][2])
    assert r.status_code == 503 and r.headers["Retry-After"] == "3"  # страницы читаются не чаще раза в 3 секунды
    r = web.post(BASE + "/approve", headers=H, json={"items": [{"id": item["id"], "preview_sha": item["preview_sha"]}]})
    assert r.status_code == 200 and "results" not in r.json()
    e.sweep()
    got = web.get(BASE).json()
    assert got["items"][0]["status"] == "verified" and got["items"][0]["can_rollback"]
    assert got["batches"][0]["pr_url"].endswith("/acme-web/site/pull/1") and got["batches"][0]["count"] == 1
    assert web.post(BASE + "/rollback", headers=H, json={"ids": [item["id"]]}).status_code == 200
    e.sweep()
    assert DIR + "a.md" in e.gh.branches["main"]["files"]
    assert web.post(BASE + "/check", headers=H).json() == {"error": "wrong_state"}
    assert web.post(BASE + "/reject", headers=H, json={"ids": [item["id"]]}).json() == {"error": "not_proposed"}
    assert permit(web, False)["enabled"] is False
    assert web.post(BASE + "/resume", headers=H).json() == {"error": "permission_off"}
    assert web.post(BASE + "/proposals", headers=H, json={"rows": []}).status_code == 422


def test_member_only_reads(cabinet, db):
    web, _, e = cabinet
    db.execute(update(Membership).where(Membership.client_id == e.cid).values(role="member"))
    db.commit()
    e.gh.calls.clear()
    assert web.get(BASE).status_code == 200
    for method, path, body in (("PUT", "/permission", {"enabled": False}), *CALLS):
        assert web.request(method, BASE + path, json=body, headers=H).status_code == 403, path
        assert web.request(method, BASE + path, json=body).status_code == 403  # без Origin
    assert e.gh.calls == [] and BASE in support.ALLOWED_GET


def test_staff_works_only_with_the_owners_permission(cabinet, db):
    web, staff, e = cabinet
    base = "/api/admin/clients/%s/page-merge" % e.cid
    e.gh.calls.clear()
    for method, path, body in CALLS[:1]:
        assert staff.request(method, base + path, json=body, headers=H).json() == {"error": "staff_not_allowed"}
    assert e.gh.calls == []
    assert staff.put(base + "/permission", json={"enabled": True}, headers=H).status_code in (404, 405)
    permit(web)
    r = staff.post(base + "/proposals", json=CALLS[0][2], headers=H)
    assert r.status_code == 200 and r.headers["Cache-Control"] == "no-store", r.text
    item, = r.json()["items"]
    body = {"items": [{"id": item["id"], "preview_sha": item["preview_sha"]}]}
    assert staff.post(base + "/approve", json=body, headers=H).status_code == 200
    e.sweep()
    assert staff.get(base).json()["items"][0]["status"] == "verified"
    db.expire_all()
    mine = db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action.like("page_merge.%"))
                      .order_by(PlatformAuditLog.id)).all()
    assert [m.action for m in mine] == ["page_merge.proposed", "page_merge.approved"]
    assert "/blog/" not in str([m.detail for m in mine])
    permit(web, False)
    assert staff.post(base + "/rollback", json={"ids": [item["id"]]}, headers=H).json() == {
        "error": "staff_not_allowed"}
    assert staff.get("/api/admin/clients/%s/page-merge" % SOME).status_code == 404
    for method, path, body in (("GET", "", None), *CALLS):
        assert web.request(method, base + path, json=body, headers=H).status_code == 403, path
    db.execute(delete(AdminAccess))
    db.commit()
    for method, path, body in (("GET", "", None), *CALLS):
        assert staff.request(method, base + path, json=body, headers=H).status_code == 403, path


def test_other_projects_pages_are_invisible(st):
    st.propose(("a", "silnaya"))
    item, = st.items("a")
    other = make_client(st.db, slug="page-merge-foreign", site="https://drugoj.example")
    kw = {"client_id": other, "user_id": st.uid}
    refused("not_found", pm.reject, st.db, ids=[str(item.id)], **kw)
    refused("not_found", pm.start_rollback, st.db, ids=[str(item.id)], deps=st.deps, runner=st.runner, **kw)
    refused("not_found", pm.approve, st.db, items=[(str(item.id), item.preview_sha)], deps=st.deps, runner=st.runner,
            **kw)
    assert pm.view(st.db, other)["items"] == [] and st.status("a") == ["proposed"]


def test_consent_text_is_pinned():
    """Текст согласия меняется только вместе с версией: прежние согласия с новым текстом не действуют."""
    src = (Path(__file__).resolve().parents[2] / "web/src/pageMerge.ts").read_text(encoding="utf-8")
    block = src.split("// page-merge-text:begin\n")[1].split("// page-merge-text:end")[0]
    assert pm.PERMISSION_VERSION in src
    assert (pm.PERMISSION_VERSION, hashlib.sha256(block.encode()).hexdigest()) == (
        "2026-12-23.2", "e6fdf26df7af4ba2657c10b2811718dd6fd9c2287288bd38ee0e3fa0cbb5afcd")


def test_same_file_in_other_project_does_not_block_or_lose_its_proposal(st):
    assert st.propose(("a", "silnaya")) == [None]
    foreign, = st.items("a")
    other = make_client(st.db, slug="other-merge", site="https://other.example")
    foreign.site_id = st.db.scalar(select(Site.id).where(Site.client_id == other))
    foreign.client_id = other
    foreign.url = "https://other.example/blog/a/"
    foreign.target_url = "https://other.example/blog/silnaya/"
    st.db.commit()
    # taken в _save не должен занять такой же путь у нас.
    st.go(("a", "silnaya"))
    own, = st.items("a")
    assert own.path == foreign.path and own.status == "verified"
    foreign.status = "moving"
    previous = PageMergeItem(client_id=other, site_id=foreign.site_id, status="failed", url=foreign.url,
                             slug=foreign.slug, repo=foreign.repo, path=foreign.path, blob=foreign.blob,
                             title=foreign.title, info={}, preview_sha=foreign.preview_sha,
                             expires_at=foreign.expires_at)
    st.db.add(previous)
    st.db.commit()
    assert own.id not in pm._replaced(st.db, st.site)
    assert previous.id in pm._replaced(st.db, foreign.site_id)
    assert previous.id not in pm._replaced(st.db, st.site)
    foreign.status = "proposed"
    st.db.commit()
    st.back("a")
    st.db.refresh(foreign)
    assert foreign.status == "proposed"
