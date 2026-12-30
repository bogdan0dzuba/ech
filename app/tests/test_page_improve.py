"""Улучшение страниц без человека (Issue #1605, docs/PAGE-IMPROVE.md): от чисел до страницы и обратно.

Настоящий PostgreSQL, поддельный GitHub и поддельная страница сайта (test_page_edit). Имен клиентов здесь нет.
"""
import re
import threading
import uuid
from datetime import timedelta

import pytest
from fake_github import TOKEN
from helpers import sign_in
from sqlalchemy import delete, func, select, update
from test_page_edit import (
    PATH,
    SEEN,
    SITE,
    TITLE,
    URL,
    Deps,
    H,
    fresh,
    main_file,
    make_env,
    only_the_button_decides,  # noqa: F401 - фикстура для всех тестов файла
    slot,
)
from test_page_edit import propose as human_propose

from echo_api import connections, job_health, page_trials, page_watch, page_watch_gate, repo_access, support
from echo_api import page_edit as pe
from echo_api import page_improve as pi
from echo_api.models import (
    AuditLog,
    Client,
    Membership,
    PageEdit,
    PageEditSetting,
    PageImprove,
    PageTask,
    PageTrial,
    PageWatch,
    PageWatchPage,
    Site,
    SiteIndexPage,
    now,
)
from echo_api.publishing import live_page
from echo_api.publishing import page_file as pf
from echo_api.publishing.github_repo import blob_sha

DESCRIPTION = "Размеры шкафов и техники в одной таблице: измерьте стену и выберите кухню по плану"
BODY = "Размеры шкафов и техники собраны в таблицу: ширина 60 см, глубина 56 см, высота цоколя 10 см. " \
       "Сначала измерьте стену, потом выбирайте кухню и размещайте технику на плане."
FILE = ("---\ntitle: Кухни\ndescription: Старое описание\n---\n\n%s\n\nЧерновик, которого на странице нет.\n\n%s\n"
        % (BODY, BODY.replace("60", "45"))).encode()
OTHERS = [SITE + "/blog/drugaya-%d/" % i for i in range(1, 5)]


class Live(Deps):
    """Страница показывает файл своей ветки вместе с текстом, кроме черновика."""

    def head(self, url):
        self.seen.append(url)
        if url in self.heads:
            return self.heads[url]
        path = PATH.replace("kak-vybrat", url.rstrip("/").rsplit("/", 1)[1])
        if self.built:
            self.shown = dict(self.gh.branches["main"]["files"])
        got = pf.read(self.shown[path], {"title": "title", "description": "description"})
        body = self.shown[path].decode().split("---\n", 2)[2].replace("Черновик, которого на странице нет.", "")
        return live_page.Head(live_page.OK, got["title"].value + " | Сайт", got["description"].value,
                              text=live_page.norm_text(body))


def numbers(e, url, shows, clicks, position=5.0, since=0):
    """Показы и клики страницы за 28 дней; since: сколько дней назад началось окно."""
    e.db.execute(delete(PageWatchPage).where(PageWatchPage.client_id == e.cid, PageWatchPage.url == url))
    e.db.add(PageWatchPage(client_id=e.cid, url=url, bucket="indexed", inspected_at=now(), impressions=shows,
                           clicks=clicks, position=position))
    first = (now() - timedelta(days=since)).date()
    e.db.execute(update(PageWatch).where(PageWatch.client_id == e.cid).values(
        numbers_from=first, numbers_to=first + timedelta(days=27)))
    e.db.commit()


@pytest.fixture
def st(db, monkeypatch):
    monkeypatch.setattr(pi, "READS", 5)  # все страницы раздела за один обход: порядок у каждого сайта свой
    monkeypatch.setattr(pi, "sweep_enabled", lambda: True)  # поток в тестах не запускаем, а кабинет должен видеть его
    e = make_env(db, data=FILE)
    e.deps = Live(e.gh)
    db.add(PageWatch(client_id=e.cid, enabled=True))
    db.commit()
    for url in OTHERS:
        e.gh.foreign_file(PATH.replace("kak-vybrat", url.rstrip("/").rsplit("/", 1)[1]), FILE)
        numbers(e, url, 400, 40, since=31)
    numbers(e, URL, 1000, 5, since=31)
    e.gh.calls.clear()
    return e


def step(e):
    """Обход улучшений и, если правка в пути, обход «Правки страниц»."""
    e.db.rollback()
    e.db.execute(update(PageImprove).values(next_at=None))
    e.db.commit()
    pi.sweep_once(e.deps, e.runner)
    e.db.rollback()


def rows(e, url=URL):
    e.db.rollback()
    e.db.expire_all()
    return list(e.db.scalars(select(PageImprove).where(PageImprove.url == url).order_by(PageImprove.asked_at)))


def in_repo(e):
    """Страница из раздела статей репозитория."""
    return pi._fits(e.db, e.cid, pe.site_of(e.db, e.cid), False)


def answer(e, title=TITLE, description=DESCRIPTION, **kw):
    task = next(t for t in pi.tasks(e.db, e.cid) if t["url"] == URL)
    return pi.accept(e.db, e.cid, [{"id": task["id"], "title": title, "description": description, "sensitive": False,
                                    **kw}])


def ago(e, days):
    """Сдвинуть все, что было с правкой, в прошлое."""
    back = timedelta(days=days)
    e.db.execute(update(PageImprove).values(
        asked_at=PageImprove.asked_at - back, applied_at=PageImprove.applied_at - back,
        ended_at=PageImprove.ended_at - back))
    e.db.execute(update(PageEdit).values(approved_at=PageEdit.approved_at - back, merged_at=PageEdit.merged_at - back,
                                         created_at=PageEdit.created_at - back))
    e.db.execute(update(PageEditSetting).values(changed_at=PageEditSetting.changed_at - back))
    e.db.commit()


def applied(e):
    """Правка на сайте, прошло сорок дней: пора сравнивать."""
    step(e)
    assert answer(e) == {"ready": 1}
    step(e)
    step(e)
    assert rows(e)[0].status == "watching"
    ago(e, 40)
    return rows(e)[0]


# ---------- от чисел до страницы ----------

def test_weak_page_gets_a_new_title_without_a_person(st):
    step(st)
    row = rows(st)[0]
    assert row.status == "asked" and st.gh.writes() == []
    assert answer(st) == {"ready": 1}
    step(st)
    edit = st.db.scalar(select(PageEdit))
    assert edit.auto and edit.approved_by is None and edit.status == "verified" and edit.url == URL
    assert ('title: "%s"' % TITLE).encode() in main_file(st) and BODY.encode() in main_file(st)
    step(st)
    row = rows(st)[0]
    assert (row.status, row.page_text) == ("watching", None) and row.applied_at == edit.verified_at
    assert (row.base["shows"], row.base["clicks"], row.base["site_shows"]) == (1000, 5, 1600)
    assert len(st.db.scalars(select(PageEdit)).all()) == 1  # остальные страницы не слабые, их не трогаем
    journal = st.db.execute(select(AuditLog.action, AuditLog.actor_role, AuditLog.detail).order_by(AuditLog.id)).all()
    mine = [j for j in journal if j.action.startswith("page_") and j.action != "page_edit.permission"]
    assert {j.actor_role for j in mine} == {"system"}
    assert [j.action for j in mine] == ["page_edit.proposed", "page_edit.approved", "page_watch.task",
                                        "page_edit.open", "page_edit.merged", "page_edit.verified",
                                        "page_improve.applied"]
    assert not any(TITLE in str(j.detail) or URL in str(j.detail) for j in journal)


def test_task_has_the_page_text_and_no_numbers(st):
    step(st)
    tasks = pi.tasks(st.db, st.cid)
    task = next(t for t in tasks if t["url"] == URL)
    assert set(task) == {"id", "url", "title", "description", "with_description", "text"}
    assert BODY in task["text"] and "Черновик" not in task["text"]  # чего на странице нет, наружу не идет
    assert (task["title"], task["description"], task["with_description"]) == ("Кухни", "Старое описание", True)
    # какая из страниц слабая, по заданию не понять: просим и для остальных
    assert {t["url"] for t in tasks} == {URL, *OTHERS}


def test_texts_are_asked_in_parts_until_the_weak_page_has_one(st, monkeypatch):
    monkeypatch.setattr(pi, "READS", 1)
    order = pi._queue_to_ask(st.db, st.cid, pe.site_of(st.db, st.cid), in_repo(st), [])
    for _ in range(7):
        step(st)
    assert [t["url"] for t in pi.tasks(st.db, st.cid)] == order[:order.index(URL) + 1]


@pytest.mark.parametrize("name,limit", [("ASK_PER_DAY", 2), ("ASK_OPEN", 2)])
def test_limits_of_texts(st, monkeypatch, name, limit):
    monkeypatch.setattr(pi, name, limit)
    step(st)
    assert len(pi.tasks(st.db, st.cid)) == limit


def test_order_of_tasks_does_not_depend_on_the_numbers(st):
    site = pe.site_of(st.db, st.cid)
    before = pi._queue_to_ask(st.db, st.cid, site, in_repo(st), [])
    for url in [URL, *OTHERS]:
        numbers(st, url, 5000 if url == before[-1] else 60, 1)
    assert pi._queue_to_ask(st.db, st.cid, pe.site_of(st.db, st.cid), in_repo(st), []) == before and len(before) == 5


def test_nothing_is_asked_while_no_page_is_weak(st):
    numbers(st, URL, 1000, 100)
    step(st)
    assert pi.tasks(st.db, st.cid) == [] and st.deps.seen == []


def test_page_not_weak_anymore_is_left_alone(st):
    step(st)
    answer(st)
    numbers(st, URL, 1000, 100)
    step(st)
    assert st.db.scalar(select(func.count()).select_from(PageEdit)) == 0 and rows(st)[0].status == "ready"


def test_human_decision_about_the_page_wins(st):
    step(st)
    answer(st)
    st.db.add(PageTask(client_id=st.cid, url=URL, kind="title", status="dismissed", decided_at=now()))
    st.db.commit()
    step(st)
    assert st.gh.writes() == []


# ---------- итог и возврат ----------

def test_worse_returns_the_previous_bytes(st):
    applied(st)
    numbers(st, URL, 300, 1, since=30)
    step(st)
    row = rows(st)[0]
    assert (row.status, row.result, row.reason) == ("returning", "worse", "shows_fell")
    step(st)
    row = rows(st)[0]
    assert (row.status, row.result, row.reason) == ("done", "worse", "returned") and main_file(st) == FILE
    back = st.db.get(PageEdit, row.back_id)
    assert back.auto and back.kind == "rollback" and back.status == "verified"
    item = pi.view(st.db, st.cid)["items"][0]
    assert (item["returned"], item["result"], item["before"]["shows"], item["after"]["shows"]) == (
        True, "worse", 1000, 300)
    ago(st, 400)
    numbers(st, URL, 1000, 5, since=31)
    step(st)
    assert len(rows(st)) == 1  # прежний заголовок оказался лучше: больше не трогаем


def test_better_is_kept_and_says_there_was_nothing_to_compare_with(st):
    applied(st)
    numbers(st, URL, 1000, 60, since=30)
    step(st)
    row = rows(st)[0]
    assert (row.status, row.result, row.reason) == ("done", "better", "no_control")
    step(st)
    assert ('title: "%s"' % TITLE).encode() in main_file(st) and len(st.gh.merges) == 1


def test_numbers_that_include_the_days_before_the_edit_do_not_count(st):
    applied(st)
    numbers(st, URL, 300, 1, since=34)  # правка была 40 дней назад, нужна неделя после нее
    step(st)
    assert rows(st)[0].status == "watching"
    numbers(st, URL, 300, 1, since=33)
    step(st)
    assert rows(st)[0].result == "worse"


def test_no_numbers_for_three_months_is_said_plainly(st):
    applied(st)
    st.db.execute(delete(PageWatchPage).where(PageWatchPage.url == URL))
    st.db.commit()
    step(st)
    assert rows(st)[0].status == "watching"
    ago(st, 60)
    step(st)
    assert (rows(st)[0].status, rows(st)[0].result, rows(st)[0].reason) == ("done", "unknown", "no_numbers")


def test_person_returned_the_title_first(st):
    applied(st)
    edit = st.db.scalar(select(PageEdit))
    pe.start_rollback(st.db, client_id=st.cid, user_id=st.uid, edit_id=edit.id, deps=st.deps, runner=st.runner)
    # страница еще ждет чисел, но прежний заголовок уже вернули: ждать на ней нечего
    assert rows(st)[0].status == "watching"
    assert pi.view(st.db, st.cid)["counts"] == {"total": 1, "better": 0, "returned": 1, "waiting": 0}
    numbers(st, URL, 300, 1, since=30)
    step(st)
    row = rows(st)[0]
    assert (row.status, row.result, row.reason) == ("done", None, "rolled_back") and main_file(st) == FILE
    assert pi.view(st.db, st.cid)["items"][0]["returned"] is True


def test_file_changed_after_us_is_not_overwritten(st):
    applied(st)
    st.gh.foreign_file(PATH, main_file(st) + "Новый абзац владельца\n".encode())
    numbers(st, URL, 300, 1, since=30)
    step(st)
    step(st)
    row = rows(st)[0]
    assert (row.status, row.result, row.reason) == ("done", "worse", "not_returned")
    assert "Новый абзац владельца".encode() in main_file(st) and len(st.gh.merges) == 1


def off(st):
    pe.set_permission(st.db, client_id=st.cid, user_id=st.uid, on=False, version=None)


def test_numbers_are_not_compared_without_the_permission(st):
    applied(st)
    off(st)
    numbers(st, URL, 300, 1, since=30)
    step(st)
    assert (rows(st)[0].status, rows(st)[0].result, rows(st)[0].after) == ("watching", None, None)
    assert pi.view(st.db, st.cid)["items"][0]["due_at"] is None
    pe.set_permission(st.db, client_id=st.cid, user_id=st.uid, on=True, version=pe.PERMISSION_VERSION, **SEEN)
    step(st)
    assert rows(st)[0].result == "worse"  # разрешили снова, пока числа еще сравнимы


def test_comparison_is_given_up_if_the_permission_does_not_come_back(st):
    applied(st)
    off(st)
    ago(st, 51)
    step(st)
    assert (rows(st)[0].status, rows(st)[0].result, rows(st)[0].reason) == ("done", "unknown", "no_permission")


def test_no_return_without_the_permission(st):
    applied(st)
    off(st)  # сняли между выводом и возвратом
    st.db.execute(update(PageImprove).where(PageImprove.url == URL).values(status="returning", result="worse",
                                                                         ended_at=now()))
    st.db.commit()
    step(st)
    row = rows(st)[0]
    assert (row.status, row.result) == ("returning", "worse") and len(st.gh.merges) == 1
    ago(st, 15)
    step(st)
    assert (rows(st)[0].status, rows(st)[0].reason) == ("done", "not_returned") and main_file(st) != FILE


BASE = {"clicks": 5, "shows": 1000, "position": 5.0, "site_shows": 1000}


@pytest.mark.parametrize("after,peers,want", [
    ((60, 1000, 5.0, 1000), None, ("better", "no_control")),
    ((60, 1000, 5.0, 1000), (10, 1000, 10, 1000), ("better", None)),
    ((20, 1000, 5.0, 1000), (10, 1000, 10, 1000), ("better", None)),
    ((20, 1000, 5.0, 1000), (10, 1000, 20, 1000), ("same", None)),  # у остальных слабых доля тоже выросла вдвое
    ((60, 1000, 5.0, 1000), (10, 100, 10, 100), ("better", "no_control")),  # сравнивать не по чему
    ((60, 1000, 3.9, 1000), None, ("same", "position")),  # поднялись в выдаче
    ((60, 1000, None, 1000), None, ("same", "position")),
    ((60, 1000, 4.0, 1000), None, ("better", "no_control")),
    ((7, 1000, 5.0, 1000), None, ("same", None)),  # случайность
    ((1, 499, 5.0, 1000), None, ("worse", "shows_fell")),
    ((1, 500, 5.0, 1000), None, ("same", None)),
    ((5, 300, 5.0, 1000), None, ("same", None)),  # показов меньше, а кликов столько же: и не хуже, и не лучше
    ((1, 300, 5.0, 400), None, ("same", None)),  # просел весь сайт
    ((1, 199, 5.0, 400), None, ("worse", "shows_fell")),
    ((1, 300, 5.0, 199), None, ("same", None)),  # о сайте судить не по чему
    ((1, 40, 5.0, 199), None, ("unknown", "few_shows")),
    ((0, 0, None, 1000), None, ("worse", "shows_fell")),
])
def test_judge(after, peers, want):
    clicks, shows, position, site = after
    assert pi.judge(BASE, {"clicks": clicks, "shows": shows, "position": position, "site_shows": site}, peers) == want


def test_judge_clicks_share_fell():
    base = {"clicks": 100, "shows": 1000, "position": 5.0, "site_shows": 1000}
    after = {"clicks": 40, "shows": 1000, "position": 5.0, "site_shows": 1000}
    assert pi.judge(base, after, None) == ("worse", "ctr_fell")
    assert pi.judge(base, after, (100, 1000, 40, 1000)) == ("same", None)  # упала у всех
    # мало показов до правки: падение вдвое может быть случайным
    assert pi.judge({**BASE, "shows": 99, "clicks": 1}, {**BASE, "shows": 49, "clicks": 0}, None) == (
        "unknown", "few_shows")
    # нажатий не было и нет, а показов стало вдвое меньше
    assert pi.judge({**BASE, "clicks": 0}, {**BASE, "clicks": 0, "shows": 300}, None) == ("worse", "shows_fell")


def test_pages_changed_meanwhile_do_not_take_part_in_the_comparison(st):
    for url in OTHERS[:2]:
        numbers(st, url, 400, 1, since=31)
    row = applied(st)
    assert sorted(p[1:] for p in row.base["peers"]) == [[1, 400], [1, 400]]
    for url in OTHERS[:2]:
        numbers(st, url, 500, 3, since=30)
    numbers(st, URL, 1000, 60, since=30)
    edit = st.db.scalar(select(PageEdit))
    st.db.add(PageEdit(client_id=st.cid, site_id=st.site, url=OTHERS[0], slug="d", repo="r/r", path="p",
                       before_title="а", after_title="б", before_tokens={}, after_tokens={}, before_blob="0" * 40,
                       after_blob="1" * 40, preview_sha="2" * 64, mark="m", status="verified",
                       merged_at=edit.merged_at + timedelta(days=1), expires_at=now()))
    st.db.commit()
    step(st)
    row = rows(st)[0]
    assert (row.after["peers"], row.result, row.reason) == (1, "better", "no_control")


# ---------- разрешение и остановки ----------

@pytest.mark.parametrize("version", ["2026-12-23.1", "2026-12-22.2"])
def test_earlier_permissions_do_not_allow_edits_without_a_person(st, version):
    step(st)
    answer(st)
    st.db.execute(update(PageEditSetting).values(version=version))
    st.db.commit()
    seen = len(st.deps.seen)
    step(st)
    assert st.gh.writes() == [] and rows(st)[0].status == "ready" and len(st.deps.seen) == seen
    for fn, kw in ((pe.propose, {"title": TITLE, "description": None, "file_sha": "0" * 40}), (pe.read_page, {})):
        with pytest.raises(pe.Refused) as r:
            fn(st.db, client_id=st.cid, url=URL, deps=st.deps, auto=True, **({**kw, "user_id": None} if kw else kw))
        assert r.value.code == "auto_not_allowed"


def test_new_owner_of_the_project_allows_anew(st):
    step(st)
    answer(st)
    st.db.execute(update(Membership).values(role="member"))
    st.db.commit()
    step(st)
    assert st.gh.writes() == [] and pi.view(st.db, st.cid)["enabled"] is False


def test_permission_taken_back_before_the_merge(st):
    step(st)
    answer(st)
    st.gh.mergeable_state = "blocked"
    step(st)
    edit = st.db.scalar(select(PageEdit))
    assert edit.status == "open"
    st.db.execute(update(PageEditSetting).values(version="2026-12-23.1"))  # правки только с согласия сотрудника
    st.db.commit()
    st.gh.mergeable_state = "clean"
    st.db.execute(update(PageEdit).values(next_at=now()))
    st.db.commit()
    pe.sweep_once(st.deps)
    assert (fresh(st, edit).status, edit.error) == ("open", "permission_off") and st.gh.merges == []


def test_person_cannot_agree_to_our_edit_and_we_cannot_agree_to_theirs(st):
    ours = pe.propose(st.db, client_id=st.cid, user_id=None, url=URL, title=TITLE, description=None,
                      file_sha=pe.read_page(st.db, client_id=st.cid, url=URL, deps=st.deps, auto=True)["file_sha"],
                      deps=st.deps, auto=True)
    kw = {"client_id": st.cid, "deps": st.deps, "runner": st.runner}
    assert pe.view(st.db, st.cid)["edits"][0]["can_approve"] is False
    with pytest.raises(pe.Refused):
        pe.approve(st.db, user_id=st.uid, edit_id=ours.id, sha=ours.preview_sha, **kw)
    pe.reject(st.db, client_id=st.cid, user_id=st.uid, edit_id=ours.id)
    theirs = human_propose(st)
    with pytest.raises(pe.Refused):
        pe.approve(st.db, user_id=None, edit_id=theirs.id, sha=theirs.preview_sha, auto=True, **kw)
    pe.approve(st.db, user_id=st.uid, edit_id=theirs.id, sha=theirs.preview_sha, **kw)
    with pytest.raises(pe.Refused) as r:  # и чужую правку сами не возвращаем
        pe.start_rollback(st.db, user_id=None, edit_id=theirs.id, auto=True, **kw)
    assert r.value.code == "auto_not_allowed"


def test_interrupted_pass_goes_on(st, monkeypatch):
    """Служба остановилась между предложением и отправкой: правка не остается висеть и уходит со второго раза."""
    step(st)
    answer(st)

    def crash(*a, **kw):
        raise RuntimeError
    with monkeypatch.context() as m:
        m.setattr(pe, "approve", crash)
        with pytest.raises(job_health.AllFailed, match="RuntimeError"):  # не получилось ни у одного проекта
            step(st)
    assert rows(st)[0].status == "applying" and st.db.scalar(select(PageEdit.status)) == "proposed"
    step(st)
    assert sorted(st.db.scalars(select(PageEdit.status))) == ["rejected", "verified"]
    assert rows(st)[0].status == "applying"


def two_ready(st):
    numbers(st, OTHERS[0], 900, 4, since=31)
    step(st)
    for _ in range(2):
        step(st)
    for task in pi.tasks(st.db, st.cid):
        pi.accept(st.db, st.cid, [{"id": task["id"], "title": TITLE, "description": None, "sensitive": False}])


def test_one_page_at_a_time_until_the_site_shows_it(st):
    two_ready(st)
    st.deps.built = False
    st.deps.shown = dict(st.gh.branches["main"]["files"])
    for _ in range(3):
        step(st)
    assert [(e.url, e.status) for e in st.db.scalars(select(PageEdit))] == [(URL, "merged")]
    st.deps.built = True
    st.db.execute(update(PageEdit).values(next_at=now()))
    st.db.commit()
    pe.sweep_once(st.deps)
    step(st)
    assert sorted(st.db.scalars(select(PageEdit.url))) == sorted([URL, OTHERS[0]])


def test_day_limit(st, monkeypatch):
    monkeypatch.setattr(pi, "PER_DAY", 1)
    two_ready(st)
    for _ in range(3):
        step(st)
    assert len(st.gh.merges) == 1
    ago(st, 1)
    step(st)
    assert len(st.gh.merges) == 2


def test_failed_edit_stops_the_site_for_a_week(st):
    two_ready(st)
    st.gh.mergeable_state = "blocked"
    step(st)
    st.gh.prs[1]["state"] = "closed"  # владелец закрыл запрос
    st.gh.mergeable_state = "clean"
    st.db.execute(update(PageEdit).values(next_at=now()))
    st.db.commit()
    pe.sweep_once(st.deps)
    step(st)
    step(st)
    assert (rows(st)[0].status, rows(st)[0].reason) == ("stopped", "closed") and len(st.gh.prs) == 1
    ago(st, 7)
    step(st)
    assert len(st.gh.prs) == 2


def test_two_bad_results_in_a_row_stop_the_site(st):
    two_ready(st)
    for _ in range(4):
        step(st)
    st.db.execute(update(PageImprove).where(PageImprove.status == "watching").values(
        status="done", result="worse", ended_at=now()))
    st.db.commit()
    assert pi._paused(st.db, st.site, False)
    st.db.execute(update(PageImprove).where(PageImprove.url == URL).values(result="same"))
    st.db.commit()
    ago(st, 1)
    assert not pi._paused(st.db, st.site, False)
    st.db.execute(update(PageImprove).where(PageImprove.url == URL).values(result="worse"))
    st.db.commit()
    assert pi._paused(st.db, st.site, False)
    ago(st, 27)  # всего четыре недели
    assert not pi._paused(st.db, st.site, False)


def test_link_trial_pages_are_left_alone(st):
    at = now()
    st.db.add(PageTrial(client_id=st.cid, kind="links", status="running", started_at=at,
                        apply_until=at + timedelta(days=14),
                        pages=[{"url": URL, "arm": "link"}, {"url": OTHERS[0], "arm": "control"}]))
    st.db.commit()
    assert page_trials.running(st.db, st.cid) is not None
    step(st)
    assert pi.tasks(st.db, st.cid) == []


def test_recently_changed_page_waits(st):
    step(st)
    answer(st)
    edit = human_propose(st, title="Кухни: размеры шкафов и техники")
    pe.approve(st.db, client_id=st.cid, user_id=st.uid, edit_id=edit.id, sha=edit.preview_sha, deps=st.deps,
               runner=st.runner)
    st.db.execute(delete(PageTask))
    st.db.commit()
    step(st)
    assert len(st.gh.merges) == 1 and rows(st)[0].status == "ready"
    ago(st, 36)
    step(st)
    row = rows(st)[0]  # файл уже другой: старый текст писали не для него
    assert (row.status, row.reason) == ("stopped", "stale") and len(st.gh.merges) == 1
    step(st)
    assert len(rows(st)) == 1
    ago(st, 15)
    step(st)
    assert [r.status for r in rows(st)] == ["stopped", "asked"]


def test_site_that_does_not_take_edits_is_not_asked_again_every_time(st):
    st.gh.foreign_file(PATH, b"no header")
    step(st)
    row = rows(st)[0]
    assert (row.status, row.reason, row.title) == ("stopped", "no_header", None)
    n = len(st.gh.calls)
    step(st)
    assert len(st.gh.calls) == n


def test_text_that_did_not_come(st):
    step(st)
    ago(st, 15)
    step(st)
    row = rows(st)[0]
    assert (row.status, row.reason, row.page_text) == ("stopped", "no_text", None)


# ---------- проверка текста ----------

@pytest.mark.parametrize("title,description,code", [
    ("Как выбрать кухню за 7 шагов: размеры", None, "new_number"),
    ("Как выбрать кухню 60 на 56: размеры", None, None),
    ("Лучшая кухня: таблица размеров", None, "new_claim"),
    ("Кухня с гарантией: таблица размеров", None, "new_claim"),
    (TITLE, "Размеры шкафов и техники бесплатно на одном листе, чтобы выбрать кухню", "new_claim"),
    ("Кухни", None, "bad_length"),
    ("Кухни " * 13, None, "bad_length"),
    (TITLE, "Коротко", "bad_length"),
    (TITLE, "Размеры и техника " * 12, "bad_length"),
    ("Ремонт ванной комнаты своими руками", None, "other_topic"),
    ("Кухни рыцарей средневековой Бургундии", None, "other_topic"),
    ("Кухни <b>размеры</b> и техника", None, "bad_value"),
    (None, None, "bad_value"),
    (["Как выбрать кухню"], None, "bad_value"),
])
def test_text_is_checked_against_the_page(st, title, description, code):
    step(st)
    assert answer(st, title, description) == ({"ready": 1} if code is None else {code: 1})
    row = rows(st)[0]
    assert (row.status, row.reason, row.page_text) == (("ready", None, None) if code is None else
                                                       ("stopped", code, None))


@pytest.mark.parametrize("value", [True, None, "нет", 0])
def test_sensitive_page_waits_for_a_person(st, value):
    step(st)
    assert answer(st, sensitive=value) == {"sensitive": 1}
    ago(st, 400)
    step(st)
    assert [(r.status, r.reason) for r in rows(st)] == [("stopped", "sensitive")] and st.gh.writes() == []


def test_foreign_repeated_and_broken_answers_change_nothing(st):
    step(st)
    task = pi.tasks(st.db, st.cid)[0]
    good = {"id": task["id"], "title": TITLE, "description": None, "sensitive": False}
    assert pi.accept(st.db, st.uid, [good]) == {"unknown": 1}  # другой проект
    assert pi.accept(st.db, st.cid, [{"id": "нет"}, {}, good, good]) == {"unknown": 3, "ready": 1}


def test_description_the_site_does_not_use_is_not_changed(st):
    head = st.deps.head(URL)
    st.deps.heads[URL] = live_page.Head(live_page.OK, head.title, "Другое описание", text=head.text)
    step(st)
    task = next(t for t in pi.tasks(st.db, st.cid) if t["url"] == URL)
    assert task["with_description"] is False
    answer(st)
    del st.deps.heads[URL]
    step(st)
    assert "Старое описание".encode() in main_file(st) and TITLE.encode() in main_file(st)


# ---------- данные Google и доступы ----------

def test_google_off_erases_the_numbers_and_the_verdict(st):
    applied(st)
    numbers(st, URL, 1000, 60, since=30)
    step(st)
    assert rows(st)[0].result == "better"
    connections.erase_google_data(st.db, st.cid)
    st.db.commit()
    row = rows(st)[0]
    assert (row.base, row.after, row.result, row.reason) == (None, None, None, "numbers_erased")
    item = pi.view(st.db, st.cid)["items"][0]
    assert item["after_title"] == TITLE and item["before"] is item["after"] is item["result"] is None


def test_google_off_while_we_wait_for_the_numbers(st):
    applied(st)
    page_watch.configure(st.db, st.cid, False, False, st.uid)
    step(st)
    row = rows(st)[0]
    assert (row.status, row.result, row.reason, row.base) == ("done", None, "numbers_erased", None)


def test_google_off_during_the_pass_leaves_no_numbers(st):
    """Числа стерли, пока читали страницу: правка не уходит и прежние числа не записываются."""
    step(st)
    answer(st)
    read = st.deps.head

    def head(url):
        with st.deps.factory()() as db:
            page_watch_gate.forget(db, st.cid, enabled=False)
            db.commit()
        return read(url)
    st.deps.head = head
    step(st)
    assert rows(st)[0].base is None and rows(st)[0].status == "ready" and st.gh.writes() == []
    assert st.db.scalar(select(PageEdit.status)) == "rejected"


def test_two_passes_at_once(st):
    step(st)
    answer(st)
    out = []
    threads = [threading.Thread(target=lambda: out.append(pi.sweep_once(Live(st.gh), st.runner))) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert len(out) == 3 and st.db.scalar(select(func.count()).select_from(PageEdit)) == 1


def test_lost_access_drops_the_texts(st):
    step(st)
    answer(st)
    repo_access.revoke(st.db, st.cid, st.uid)
    st.db.commit()
    assert st.db.scalar(select(func.count()).select_from(PageImprove)) == 0


def test_permission_off_drops_the_texts_and_new_permission_asks_at_once(st):
    step(st)
    task = pi.tasks(st.db, st.cid)[0]
    pe.set_permission(st.db, client_id=st.cid, user_id=st.uid, on=False, version=None)
    assert pi.tasks(st.db, st.cid) == [] and st.db.scalar(select(func.count()).select_from(PageImprove)) == 0
    assert pi.accept(st.db, st.cid, [{"id": task["id"], "title": TITLE, "sensitive": False}]) == {"unknown": 1}
    pe.set_permission(st.db, client_id=st.cid, user_id=st.uid, on=True, version=pe.PERMISSION_VERSION, **SEEN)
    step(st)
    assert rows(st)[0].status == "asked"


def test_new_owner_has_not_allowed_yet(st):
    """Проект передали: текст страниц не отдаем и ответ не берем, пока новый владелец не разрешил."""
    step(st)
    task = next(t for t in pi.tasks(st.db, st.cid) if t["url"] == URL)
    st.db.execute(update(PageEditSetting).values(changed_by=None))
    st.db.commit()
    assert pi.tasks(st.db, st.cid) == []
    assert pi.accept(st.db, st.cid, [{"id": task["id"], "title": TITLE, "sensitive": False}]) == {"auto_not_allowed": 1}
    assert rows(st)[0].status == "asked"


def test_old_numbers_do_not_start_an_edit(st):
    """Доступ Google сломался без отключения: числа лежат, но слабых страниц по ним не называем."""
    step(st)
    answer(st)
    late = pi.page_watch.LAG_DAYS + 27 + 8
    numbers(st, URL, 1000, 5, since=late)
    step(st)
    assert st.gh.writes() == [] and rows(st)[0].status == "ready"
    numbers(st, URL, 1000, 5, since=late - 1)
    step(st)
    assert len(st.gh.prs) == 1


def test_verdict_without_a_reason_is_erased_as_erased(st):
    applied(st)
    numbers(st, URL, 1000, 6, since=30)
    step(st)
    assert (rows(st)[0].result, rows(st)[0].reason) == ("same", None)
    connections.erase_google_data(st.db, st.cid)
    st.db.commit()
    assert (rows(st)[0].result, rows(st)[0].reason) == (None, "numbers_erased")


def test_page_that_does_not_open_does_not_hold_the_others(st):
    for url in OTHERS:
        numbers(st, url, 900, 4, since=31)
    first = pi._queue_to_ask(st.db, st.cid, pe.site_of(st.db, st.cid), in_repo(st), [])[0]
    st.deps.heads[first] = live_page.Head(live_page.NOT_READY)
    step(st)
    assert [r.reason for r in st.db.scalars(select(PageImprove))] == [pi.NOT_READY]
    step(st)  # сайт мог лечь целиком: остальные страницы в этот час не перебираем
    assert st.db.scalar(select(func.count()).select_from(PageImprove)) == 1
    st.db.execute(update(PageImprove).values(asked_at=now() - pi.RETRY))
    st.db.commit()
    step(st)
    assert len(pi.tasks(st.db, st.cid)) == len(OTHERS)


def test_byte_the_database_does_not_keep(st, monkeypatch):
    """Байт NUL в тексте страницы не роняет обход: база его не хранит."""
    monkeypatch.setattr(pe, "_article_text", lambda page, head: "Другой\0 текст " + "слово " * 100)
    step(st)
    got = pi.tasks(st.db, st.cid)
    assert len(got) == len(OTHERS) + 1 and all("\0" not in t["text"] for t in got)


def test_edit_merged_after_we_stopped_waiting_is_compared_too(st):
    step(st)
    answer(st)
    st.deps.built = False
    st.deps.shown = dict(st.gh.branches["main"]["files"])
    step(st)
    st.db.execute(update(PageEdit).values(error="not_live", next_at=None))
    st.db.commit()
    step(st)
    assert (rows(st)[0].status, rows(st)[0].reason) == ("stopped", "not_live")
    step(st)
    assert rows(st)[0].status == "stopped"  # сайт все еще показывает прежнее
    st.deps.built = True
    st.db.execute(update(PageEdit).values(checked_at=None))
    st.db.commit()
    pe.check(st.db, client_id=st.cid, edit_id=rows(st)[0].edit_id, deps=st.deps, runner=st.runner)
    step(st)
    row = rows(st)[0]
    assert (row.status, row.reason, row.ended_at) == ("watching", None, None) and row.applied_at is not None


def weak(st):
    st.db.rollback()
    return pi.weak_pages(st.db, st.cid, pe.site_of(st.db, st.cid))


def test_edit_that_did_not_come_out_gives_the_page_back_to_the_queue(st):
    step(st)
    answer(st)
    st.gh.mergeable_state = "blocked"
    step(st)
    task = select(PageTask.status).where(PageTask.client_id == st.cid, PageTask.kind == "title")
    assert st.db.scalar(task) == "in_work"
    st.db.execute(update(PageEdit).values(status="closed", error=None, next_at=None))
    st.db.commit()
    step(st)
    assert st.db.scalar(task) is None and weak(st) == [URL]


def test_improved_page_may_be_improved_again_in_half_a_year(st):
    applied(st)
    numbers(st, URL, 1000, 60, since=30)
    step(st)
    assert st.db.scalar(select(PageTask.status)) == "done"
    numbers(st, URL, 1000, 5, since=31)
    step(st)
    assert weak(st) == [URL] and len(rows(st)) == 1
    ago(st, 181)
    step(st)
    assert [r.status for r in rows(st)] == ["done", "asked"]
    st.db.execute(update(PageTask).values(decided_by=st.uid))  # а решение человека остается
    st.db.commit()
    assert weak(st) == []


def test_page_a_person_returned_is_not_touched_again(st):
    applied(st)
    edit = st.db.scalar(select(PageEdit))
    pe.start_rollback(st.db, client_id=st.cid, user_id=st.uid, edit_id=edit.id, deps=st.deps, runner=st.runner)
    step(st)
    ago(st, 400)
    numbers(st, URL, 1000, 5, since=31)
    step(st)
    assert [(r.status, r.reason) for r in rows(st)] == [("done", "rolled_back")]


# ---------- кабинет ----------

def test_route_shows_what_was_done(st, web):
    applied(st)
    numbers(st, URL, 1000, 60, since=30)
    step(st)
    st.user.yandex_uid = "1001"
    st.db.commit()
    sign_in(web)
    body = web.get("/api/site/page-improve", headers=H).json()
    assert body["enabled"] is True and body["numbers"] is True and body["preparing"] == 0
    item = body["items"][0]
    assert (item["url"], item["before_title"], item["after_title"], item["result"], item["returned"]) == (
        URL, "Кухни", TITLE, "better", False)
    assert item["before"] == {"shows": 1000, "clicks": 5, "position": 5.0, "from": item["before"]["from"],
                              "to": item["before"]["to"]}
    assert "peers" not in str(body)
    assert "/api/site/page-improve" not in support.ALLOWED_GET
    assert web.get("/api/site/page-edit", headers=H).json()["edits"][0]["auto"] is True


def test_date_of_the_result_is_promised_only_while_we_wait(st):
    step(st)
    answer(st)
    step(st)
    step(st)
    got = pi.view(st.db, st.cid)
    item = got["items"][0]
    assert got["preparing"] == len(OTHERS) and item["status"] == "watching" and item["due_at"] > item["applied_at"]


def test_date_of_the_result_is_not_promised_while_everything_is_off(st, monkeypatch):
    step(st)
    answer(st)
    step(st)
    step(st)
    monkeypatch.setattr(pi, "sweep_enabled", lambda: False)
    got = pi.view(st.db, st.cid)
    assert (got["enabled"], got["running"], got["items"][0]["due_at"]) == (True, False, None)


@pytest.mark.parametrize("days,counted", [(6, False), (7, True)])
def test_numbers_count_from_the_seventh_day(st, days, counted):
    moment = now() - timedelta(days=40)
    st.db.execute(update(PageWatch).values(numbers_from=moment.date() + timedelta(days=days), numbers_to=now().date()))
    st.db.commit()
    assert (pi._after(pi._numbers(st.db, st.cid), URL, moment) is not None) is counted


def test_repository_that_does_not_answer_is_not_a_reason_to_skip_the_page(st, monkeypatch):
    """Временный отказ: страницу не запоминаем как негодную, следующий обход просит текст снова."""
    def busy(*a, **kw):
        raise pe.Refused("in_progress", 409)
    with monkeypatch.context() as m:
        m.setattr(pe, "read_page", busy)
        step(st)
    assert st.db.scalar(select(func.count()).select_from(PageImprove)) == 0
    step(st)
    assert rows(st)[0].status == "asked"


def test_pull_request_does_not_tell_about_the_numbers(st):
    step(st)
    answer(st)
    step(st)
    body = st.gh.prs[1]["body"]
    assert pe.ALLOWED in body and "согласи" not in body
    assert not re.search(r"показ|клик|поиск|1000", body)
    assert TOKEN not in body and SEEN["site_url"] in body


def test_other_project_is_not_touched(st, db):
    step(st)
    answer(st)
    assert db.scalar(select(func.count()).select_from(Site)) >= 1
    assert pi.view(db, st.uid) == {"enabled": False, "running": True, "numbers": False, "preparing": 0, "items": [],
                                   "personal": 0, "wordpress": False,
                                   "counts": {"total": 0, "better": 0, "returned": 0, "waiting": 0}}
    assert pi.tasks(db, st.uid) == []


def test_support_does_not_learn_which_pages_are_weak(st, web):
    """Правка без согласия значит, что страница слабая по числам Google: поддержке этого не говорим (решение 110)."""
    from echo_api.api_routes import current
    from echo_api.main import app

    applied(st)
    st.user.yandex_uid = "1001"
    st.db.commit()
    sign_in(web)
    assert web.get("/api/site/page-edit", headers=H).json()["edits"][0]["auto"] is True
    cur = type("Cur", (), {"support": object(), "outsider": True, "client": type("Client", (), {"id": st.cid})})
    app.dependency_overrides[current] = lambda: cur
    try:
        assert web.get("/api/site/page-edit", headers=H).json()["edits"][0]["auto"] is False
    finally:
        del app.dependency_overrides[current]


def test_human_edit_is_described_the_same_way(st):
    """По описанию запроса не понять, какую страницу сервер счел слабой: у правки человека фраза та же."""
    human_propose(st, title=TITLE)
    edit = st.db.scalar(select(PageEdit))
    title, body = pe._pull_text(edit)
    edit.auto = True
    assert pe._pull_text(edit) == (title, body) and pe.ALLOWED in body
    st.db.rollback()


@pytest.mark.parametrize("result,clicks", [("same", 6), ("better", 60)])
def test_page_a_person_returned_after_the_verdict_is_not_touched_again(st, result, clicks):
    applied(st)
    numbers(st, URL, 1000, clicks, since=30)
    step(st)
    assert rows(st)[0].result == result
    edit = st.db.scalar(select(PageEdit))
    pe.start_rollback(st.db, client_id=st.cid, user_id=st.uid, edit_id=edit.id, deps=st.deps, runner=st.runner)
    assert main_file(st) == FILE
    # возвращенная страница не считается удачной, даже если ее итог был «нажимают чаще»
    assert pi.view(st.db, st.cid)["counts"] == {"total": 1, "better": 0, "returned": 1, "waiting": 0}
    ago(st, 400)
    numbers(st, URL, 1000, 5, since=31)
    step(st)
    assert len(rows(st)) == 1


def test_our_return_that_failed_is_not_repeated(st):
    applied(st)
    st.db.execute(update(PageImprove).where(PageImprove.url == URL).values(
        status="done", result=None, reason="not_returned", ended_at=now()))
    st.db.commit()
    ago(st, 400)
    numbers(st, URL, 1000, 5, since=31)
    step(st)
    assert len(rows(st)) == 1


def test_edit_that_changed_nothing_does_not_wait_half_a_year(st):
    step(st)
    answer(st)
    st.gh.mergeable_state = "blocked"
    step(st)
    st.db.execute(update(PageEdit).values(status="failed", error="permission_off", next_at=None))
    st.db.commit()
    step(st)
    assert (rows(st)[0].status, rows(st)[0].reason) == ("stopped", "permission_off")
    ago(st, 13)
    step(st)
    assert len(rows(st)) == 1
    ago(st, 2)
    step(st)
    assert len(rows(st)) == 2


def test_hidden_end_of_a_paragraph_is_not_sent(st):
    """Первые двести знаков абзаца страница показывает, а хвоста на ней нет: наружу абзац не идет."""
    first, other = BODY.replace("60", "45"), BODY + " " + BODY
    file = FILE.replace(first.encode(), (other + " Заметка редактора: закупка.").encode(), 1)
    shown, other = other, (BODY + " Мойку ставьте ближе к окну. ") * 2
    assert len(shown) > live_page.MAX_FRAGMENT
    st.gh.foreign_file(PATH, file.replace(BODY.encode(), other.encode(), 1))
    st.deps.heads[URL] = live_page.Head(live_page.OK, "Кухни", "Старое описание",
                                        text=live_page.norm_text(shown + " " + other))
    step(st)
    assert next(t["text"] for t in pi.tasks(st.db, st.cid) if t["url"] == URL) == other.strip()


@pytest.mark.parametrize("item", [None, 5, "x", [], {"id": []}])
def test_answer_that_is_not_an_answer(st, item):
    step(st)
    task = next(t for t in pi.tasks(st.db, st.cid) if t["url"] == URL)
    good = {"id": task["id"], "title": TITLE, "description": DESCRIPTION, "sensitive": False}
    assert pi.accept(st.db, st.cid, [item, good]) == {"unknown": 1, "ready": 1}


def test_answer_meets_the_permission_taken_back(st, monkeypatch):
    """Разрешение сняли, пока ответ ждал замок: строки уже нет, остальные ответы разбираются."""
    step(st)
    items = [{"id": t["id"], "title": TITLE, "description": None, "sensitive": False} for t in pi.tasks(st.db, st.cid)]
    lock, seen = pe._lock, []

    def late(db, site_id):
        if not seen:
            seen.append(1)
            with st.deps.factory()() as other:
                pe.set_permission(other, client_id=st.cid, user_id=st.uid, on=False, version=None)
        return lock(db, site_id)
    monkeypatch.setattr(pe, "_lock", lambda db, site_id: lock(db, site_id) if seen else late(db, site_id))
    assert pi.accept(st.db, st.cid, items[:2]) == {"unknown": 2}


def test_edit_merged_much_later_is_not_compared(st):
    step(st)
    answer(st)
    step(st)
    st.db.execute(update(PageImprove).where(PageImprove.url == URL).values(
        status="stopped", reason="pr_old", ended_at=now()))
    st.db.execute(update(PageEdit).values(
        status="verified", approved_at=now() - pi.RECENT - timedelta(days=1), merged_at=now(), verified_at=now()))
    st.db.commit()
    step(st)
    row = rows(st)[0]
    assert (row.status, row.result, row.reason) == ("done", "unknown", "late") and row.applied_at is not None


def test_counts_cover_the_pages_the_list_does_not_show(st, monkeypatch):
    applied(st)
    numbers(st, URL, 1000, 60, since=30)
    step(st)
    monkeypatch.setattr(pi, "LIST_LIMIT", 0)
    got = pi.view(st.db, st.cid)
    assert got["items"] == [] and got["counts"] == {"total": 1, "better": 1, "returned": 0, "waiting": 0}


def test_permission_taken_back_while_we_read_the_page(st):
    read = st.deps.head

    def head(url):
        with st.deps.factory()() as db:
            pe.set_permission(db, client_id=st.cid, user_id=st.uid, on=False, version=None)
        return read(url)
    st.deps.head = head
    step(st)
    assert st.db.scalar(select(func.count()).select_from(PageImprove)) == 0


def test_pages_outside_the_articles_and_pages_being_merged_are_not_asked(st, monkeypatch):
    numbers(st, SITE + "/uslugi/", 900, 4, since=31)
    monkeypatch.setattr(pi.page_merge, "leaving", lambda db, site_id: {pi.page_id(OTHERS[0])})
    step(st)
    urls = {r.url for r in st.db.scalars(select(PageImprove))}
    assert urls == {URL, *OTHERS[1:]}


def test_google_off_waits_for_the_row_we_are_writing(st):
    """Строку проверки страниц держим, пока пишем числа: отключение Google ждет и стирает уже записанное."""
    applied(st)
    row = rows(st)[0]
    assert pi._claim(st.db, row, "watching")
    done = threading.Event()

    def erase():
        with st.deps.factory()() as db:
            db.execute(update(PageWatch).where(PageWatch.client_id == st.cid).values(enabled=False))
            db.commit()
        done.set()
    t = threading.Thread(target=erase)
    t.start()
    assert not done.wait(0.7)
    st.db.rollback()
    t.join(10)
    assert done.is_set()


def test_edits_of_a_person_do_not_use_up_our_day(st, monkeypatch):
    """Свой предел считает только правки без человека, а общий предел правок сайта действует и на них."""
    monkeypatch.setattr(pi, "PER_DAY", 1)
    step(st)
    answer(st)
    human_edit(st)
    monkeypatch.setattr(pe, "MAX_PER_DAY", 1)
    step(st)
    assert st.db.scalar(select(func.count()).select_from(PageEdit).where(PageEdit.auto)) == 0
    monkeypatch.setattr(pe, "MAX_PER_DAY", 10)
    step(st)
    assert st.db.scalar(select(func.count()).select_from(PageEdit).where(PageEdit.auto)) == 1


def human_edit(st):
    """Человек сегодня поправил другую страницу."""
    path = PATH.replace("kak-vybrat", "drugaya-1")
    slot(st.db)
    edit = pe.propose(st.db, client_id=st.cid, user_id=st.uid, url=OTHERS[0], title=TITLE, description=None,
                      file_sha=blob_sha(st.gh.branches["main"]["files"][path]), deps=st.deps)
    pe.approve(st.db, client_id=st.cid, user_id=st.uid, edit_id=edit.id, sha=edit.preview_sha, deps=st.deps,
               runner=st.runner)
    assert st.db.get(PageEdit, edit.id, populate_existing=True).status == "verified"


def test_page_waiting_for_the_owner_stays_out_of_the_queue(st):
    """Ждать запрос перестали, но он открыт: страница не возвращается в очередь «Переписать заголовок»."""
    step(st)
    answer(st)
    st.gh.mergeable_state = "blocked"
    step(st)
    st.db.execute(update(PageEdit).values(error="pr_old", next_at=None))
    st.db.commit()
    step(st)
    assert (rows(st)[0].status, rows(st)[0].reason) == ("stopped", "pr_old")
    assert st.db.scalar(select(PageTask.status).where(PageTask.kind == "title")) == "in_work"


def test_return_finished_by_a_person_is_ours_too(st):
    applied(st)
    edit = st.db.scalar(select(PageEdit))
    pe.start_rollback(st.db, client_id=st.cid, user_id=st.uid, edit_id=edit.id, deps=st.deps, runner=st.runner)
    st.db.execute(update(PageImprove).where(PageImprove.url == URL).values(status="returning", result="worse",
                                                                         ended_at=now()))
    st.db.commit()
    step(st)
    step(st)
    assert (rows(st)[0].status, rows(st)[0].reason) == ("done", "returned")


def test_google_off_keeps_the_marks_of_returned_pages(st):
    applied(st)
    for reason in ("returned", "not_returned"):
        st.db.execute(update(PageImprove).where(PageImprove.url == URL).values(
            status="done", result="worse", reason=reason, ended_at=now()))
        page_watch_gate.forget(st.db, st.cid, enabled=False)
        st.db.commit()
        assert (rows(st)[0].result, rows(st)[0].reason) == (None, reason)


def test_title_of_a_closed_page_does_not_move_it_up(st):
    site = pe.site_of(st.db, st.cid)
    order = pi._queue_to_ask(st.db, st.cid, site, in_repo(st), [])
    page = SiteIndexPage(client_id=st.cid, site_id=st.site, url=order[-1], kind="page", title="Мало", noindex=True)
    st.db.add(page)
    st.db.commit()
    assert pi._queue_to_ask(st.db, st.cid, site, in_repo(st), []) == order
    page.noindex = False
    st.db.commit()
    assert pi._queue_to_ask(st.db, st.cid, site, in_repo(st), [])[0] == order[-1]


@pytest.mark.parametrize("moment,left", [("head", []), ("approve", ["rejected"])])
def test_permission_narrowed_while_we_work(st, monkeypatch, moment, left):
    """Во время обхода действует уже прежний текст: правку согласует человек, наша не записывается и не уходит."""
    step(st)
    answer(st)
    target = st.deps if moment == "head" else pe
    was = getattr(target, moment)

    def narrowed(*a, **kw):
        with st.deps.factory()() as db:
            db.execute(update(PageEditSetting).values(version="2026-12-23.1"))
            db.commit()
        return was(*a, **kw)
    monkeypatch.setattr(target, moment, narrowed)
    step(st)
    assert st.db.scalars(select(PageEdit.status)).all() == left and st.gh.writes() == []


def neighbour(st):
    """Второй проект с теми же адресами страниц и строками во всех состояниях: их видно, если в запросе потеряли
    отбор по клиенту или сайту. Возвращает снимок его строк."""
    db = st.db
    human_propose(st, title=TITLE)
    sample = db.scalar(select(PageEdit))
    base = {c.name: getattr(sample, c.name) for c in PageEdit.__table__.columns}
    db.execute(delete(PageEdit))
    client = Client(slug="sosed", name="Сосед")
    db.add(client)
    db.flush()
    site = Site(client_id=client.id, url=SITE)
    db.add(site)
    db.flush()
    mine = {"client_id": client.id, "site_id": site.id}
    db.add(PageEditSetting(**mine, enabled=True, version=pe.PERMISSION_VERSION, changed_at=now()))
    db.add(PageWatch(client_id=client.id, enabled=True, numbers_from=(now() - timedelta(days=60)).date(),
                     numbers_to=(now() - timedelta(days=33)).date()))
    states = {URL: ("watching", None, "verified"), OTHERS[0]: ("applying", None, "opening"),
              OTHERS[1]: ("returning", None, "rolled_back"), OTHERS[2]: ("stopped", "pr_old", "verified"),
              OTHERS[3]: ("done", None, "verified")}
    for url, (status, reason, edit_status) in states.items():
        db.add(PageWatchPage(client_id=client.id, url=url, bucket="indexed", inspected_at=now(), impressions=90000,
                             clicks=80000, position=1.0))
        db.add(SiteIndexPage(**mine, url=url, kind="page", title="Мало" if url == OTHERS[2] else "Х" * 40))
        db.add(PageTask(client_id=client.id, url=url, kind="title", status="in_work", decided_at=now()))
        edit = PageEdit(**{**base, **mine, "id": uuid.uuid4(), "url": url, "auto": True, "status": edit_status,
                           "path": PATH + str(len(url)) + url[-2], "approved_at": now(), "merged_at": now(),
                           "verified_at": now(), "preview_sha": uuid.uuid4().hex * 2})
        db.add(edit)
        db.flush()
        db.add(PageImprove(**mine, url=url, status=status, reason=reason, edit_id=edit.id, file_sha="0" * 40,
                           before_title="Кухни", with_description=True, title=TITLE, applied_at=now(),
                           ended_at=None if status in ("watching", "applying") else now(),
                           result="worse" if status in ("done", "returning") else None))
    for i, status in enumerate(("asked", "asked", "ready")):
        db.add(PageImprove(**mine, url=SITE + "/blog/esche-%d/" % i, status=status, file_sha="0" * 40,
                           before_title="Кухни", with_description=True, page_text=BODY,
                           title=TITLE if status == "ready" else None,
                           asked_at=now() - timedelta(days=20 * i)))
    db.commit()

    def snapshot():
        db.rollback()
        db.expire_all()
        return {m.__name__: sorted(repr(tuple(r)) for r in db.execute(
            select(*m.__table__.columns).where(m.client_id == client.id)))
            for m in (PageImprove, PageEdit, PageTask, PageWatch, PageWatchPage, SiteIndexPage, PageEditSetting)}
    return snapshot


def test_two_projects_with_the_same_pages_do_not_mix(st, monkeypatch):
    """Весь путь одного проекта рядом с другим: чужие строки не меняются и ни на что не влияют."""
    monkeypatch.setattr(pi, "ASK_OPEN", 5)
    order = pi._queue_to_ask(st.db, st.cid, pe.site_of(st.db, st.cid), in_repo(st), [])
    snapshot = neighbour(st)
    was = snapshot()

    def one():
        st.db.execute(update(PageImprove).where(PageImprove.client_id == st.cid).values(next_at=None))
        st.db.commit()
        pi.one_site(st.db, st.cid, st.deps, st.runner)
        assert snapshot() == was

    def mine():
        return st.db.scalar(select(PageImprove).where(PageImprove.client_id == st.cid, PageImprove.url == URL))
    slot(st.db)
    assert pi._queue_to_ask(st.db, st.cid, pe.site_of(st.db, st.cid), in_repo(st), []) == order
    one()
    assert {t["url"] for t in pi.tasks(st.db, st.cid)} == {URL, *OTHERS}
    answer(st)
    one()
    assert mine().status == "applying"
    one()
    assert (mine().status, mine().base["shows"], mine().base["site_shows"]) == ("watching", 1000, 1600)
    got = pi.view(st.db, st.cid)
    assert (got["preparing"], len(got["items"]), got["counts"]) == (
        len(OTHERS), 1, {"total": 1, "better": 0, "returned": 0, "waiting": 1})
    back = timedelta(days=40)
    st.db.execute(update(PageImprove).where(PageImprove.client_id == st.cid).values(
        applied_at=PageImprove.applied_at - back))
    numbers(st, URL, 300, 1, since=30)
    one()
    one()
    assert (mine().status, mine().result, mine().reason) == ("done", "worse", "returned") and main_file(st) == FILE
    assert snapshot() == was
    off(st)
    assert pi.tasks(st.db, st.cid) == [] and snapshot() == was
    page_watch_gate.forget(st.db, st.cid, enabled=False)
    st.db.commit()
    assert mine().result is None and snapshot() == was


def test_neighbour_does_not_open_our_queue_or_numbers(st):
    """Отметка «в работе» без имени держит страницу, если правили ее не мы: правка соседа по тому же адресу не наша."""
    snapshot = neighbour(st)
    was = snapshot()
    st.db.add(PageTask(client_id=st.cid, url=URL, kind="title", status="in_work", decided_at=now()))
    st.db.commit()
    assert URL not in pi.weak_pages(st.db, st.cid, pe.site_of(st.db, st.cid))
    page_watch_gate.forget(st.db, st.cid, enabled=False)
    st.db.commit()
    assert pi.view(st.db, st.cid)["numbers"] is False and snapshot() == was


def test_failed_edit_does_not_touch_the_neighbour(st, monkeypatch):
    """Наша правка не прошла согласие, потом сорвалась: чужие предложение, правка в пути и отметка на месте."""
    snapshot = neighbour(st)
    sample = st.db.scalar(select(PageEdit).where(PageEdit.status == "opening"))
    extra = {c.name: getattr(sample, c.name) for c in PageEdit.__table__.columns}
    st.db.add(PageEdit(**{**extra, "id": uuid.uuid4(), "status": "proposed", "url": SITE + "/blog/esche-2/",
                          "path": PATH + "esche", "approved_at": None, "merged_at": None, "verified_at": None,
                          "preview_sha": uuid.uuid4().hex * 2}))
    st.db.commit()
    was = snapshot()
    slot(st.db)
    pi.one_site(st.db, st.cid, st.deps, st.runner)
    answer(st)
    approve = pe.approve

    def busy(*a, **kw):
        raise pe.Refused("too_many_open")
    monkeypatch.setattr(pe, "approve", busy)
    pi.one_site(st.db, st.cid, st.deps, st.runner)
    row = st.db.scalar(select(PageImprove).where(PageImprove.client_id == st.cid, PageImprove.url == URL))
    assert (row.status, row.edit_id) == ("ready", None) and row.next_at > now() and snapshot() == was
    monkeypatch.setattr(pe, "approve", approve)
    st.gh.mergeable_state = "blocked"
    st.db.execute(update(PageImprove).where(PageImprove.client_id == st.cid).values(next_at=None))
    st.db.commit()
    pi.one_site(st.db, st.cid, st.deps, st.runner)
    st.db.execute(update(PageEdit).where(PageEdit.client_id == st.cid).values(
        status="closed", error=None, next_at=None))
    st.db.commit()
    pi.one_site(st.db, st.cid, st.deps, st.runner)
    st.db.expire_all()
    assert row.status == "stopped" and snapshot() == was


@pytest.mark.parametrize("code,status,left", [
    ("no_access", 409, ("ready", None)), ("github", 502, ("ready", None)), ("stale", 409, ("stopped", "stale"))])
def test_text_waits_only_for_refusals_that_pass_by_themselves(st, monkeypatch, code, status, left):
    step(st)
    answer(st)

    def refuse(*a, **kw):
        raise pe.Refused(code, status)
    monkeypatch.setattr(pe, "propose", refuse)
    step(st)
    row = rows(st)[0]
    assert (row.status, row.reason) == left and (row.next_at is not None) == (left[0] == "ready")


@pytest.mark.parametrize("code,status,days,left", [
    ("github", 502, 0, ("returning", None)), ("github", 502, 15, ("done", "not_returned")),
    ("changed", 409, 0, ("done", "not_returned"))])
def test_return_is_repeated_only_while_it_can_succeed(st, monkeypatch, code, status, days, left):
    applied(st)
    st.db.execute(update(PageImprove).where(PageImprove.url == URL).values(
        status="returning", result="worse", ended_at=now() - timedelta(days=days)))
    st.db.commit()

    def refuse(*a, **kw):
        raise pe.Refused(code, status)
    monkeypatch.setattr(pe, "start_rollback", refuse)
    step(st)
    row = rows(st)[0]
    assert (row.status, row.reason) == left and row.result == "worse"
    assert (row.next_at is not None) == (left[0] == "returning")


def test_proposal_of_a_person_is_not_withdrawn(st):
    edit = human_propose(st)
    step(st)
    assert fresh(st, edit).status == "proposed"


def test_page_with_little_text_is_left_to_a_person(st):
    st.gh.foreign_file(PATH, FILE.split(b"---\n\n")[0] + b"---\n\n" + BODY.encode() + b"\n")
    step(st)
    assert (rows(st)[0].status, rows(st)[0].reason) == ("stopped", "short_text")


def test_only_our_own_mark_leaves_the_queue_with_the_edit(st):
    """Правка сорвалась: снимаем одну отметку «в работе», которую поставили сами."""
    step(st)
    answer(st)
    st.gh.mergeable_state = "blocked"
    step(st)
    for url, kind, status in ((URL, "links", "in_work"), (OTHERS[0], "title", "in_work")):
        st.db.add(PageTask(client_id=st.cid, url=url, kind=kind, status=status, decided_at=now()))
    st.db.execute(update(PageEdit).values(status="closed", error=None, next_at=None))
    st.db.commit()
    step(st)
    assert st.db.execute(select(PageTask.url, PageTask.kind).order_by(PageTask.kind)).all() == [
        (URL, "links"), (OTHERS[0], "title")]


@pytest.mark.parametrize("title,code", [
    ("как выбрать кухню по размерам стены", "no_change"),  # те же слова
    ("Техника и шкафы: таблица глубины и ширины", "other_topic"),  # слова со страницы, а тема другая
])
def test_new_title_differs_but_keeps_the_topic(title, code):
    row = PageImprove(before_title="Как выбрать кухню по размерам стены", with_description=True,
                      page_text=BODY + " Техника, шкафы, глубина, ширина.")
    with pytest.raises(pe.Refused) as r:
        pi.check_text(row, title, None)
    assert r.value.code == code


# ---- общий выключатель на сервере (Issue #1635) --------------------------------------------------------------------

@pytest.mark.parametrize("name,off", [("ECHO_PAGE_IMPROVE", (False, True, True)),
                                      ("ECHO_PAGE_EDIT_SWEEP", (False, False, False))])
def test_server_switch_stops_the_sweeps(monkeypatch, name, off):
    from echo_api import page_merge

    class Quiet:
        def __init__(self, **kw):
            pass

        def start(self):
            pass

        def is_alive(self):
            return False

    modules = (pi, pe, page_merge)
    for m in modules:
        monkeypatch.setattr(m, "_sweeper", None)
        monkeypatch.setattr(m.threading, "Thread", Quiet)
    for n in ("ECHO_PAGE_IMPROVE", "ECHO_PAGE_EDIT_SWEEP"):
        monkeypatch.delenv(n, raising=False)
    assert tuple(m.start_sweeper() for m in modules) == (True, True, True)
    monkeypatch.setenv(name, "off")
    assert tuple(m.start_sweeper() for m in modules) == off
