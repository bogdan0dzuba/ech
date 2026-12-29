"""Улучшение записей WordPress без человека (Issue #1605, docs/PAGE-IMPROVE.md, раздел 2а): от чисел до сайта и обратно.

База настоящая, WordPress и живая страница поддельные (test_site_edit_old). Итог по числам общий с репозиторием, его
проверяет test_page_improve; то же на настоящем WordPress: test_wp_stand_setup_live.
"""
from datetime import timedelta
from types import SimpleNamespace

import pytest
from notify_support import make_published
from sqlalchemy import delete, func, select, update
from test_page_improve import BODY, numbers
from test_page_improve import TITLE as NEW
from test_page_improve import rows as rows_of
from test_publisher import new_article, pub
from test_site_edit import PLAIN, SITE, editor_for, refused
from test_site_edit_old import OldSite, World, only_the_text_decides  # noqa: F401 - фикстура для всего файла

from echo_api import echo_results, page_watch_gate
from echo_api import improve_wp as iw
from echo_api import page_edit as pe
from echo_api import page_improve as pi
from echo_api import site_edit as se
from echo_api import wp_credentials as wpc
from echo_api.database import session_factory
from echo_api.models import (
    Client,
    Membership,
    PageImprove,
    PageTask,
    PageTrial,
    PageWatch,
    PageWatchPage,
    Publication,
    SiteEdit,
    SiteEditEvent,
    SiteEditSetting,
    WpCredential,
    now,
)
from echo_api.publishing import live_page

TEXT = "<p>%s</p>\n<ul><li>Пункт</li></ul>\n<p>%s</p>" % (BODY, BODY.replace("60", "45"))
URL = SITE + "/staraya-kuhni/"
OTHERS = [SITE + "/drugaya-%d/" % i for i in range(1, 4)]


class Site(OldSite):
    """Запись видна посетителю, как ее показала бы тема: заголовок в `<title>`, текст, подвал."""

    def __init__(self):
        super().__init__()
        self.cached = {}  # адрес: старый заголовок, который отдает кеш сайта
        self.heads = {}

    def view(self, p):
        return {**super().view(p), "content": {"raw": p["content"]["raw"], "rendered": p["content"]["raw"]}}

    def head(self, url):
        if url in self.heads:
            return self.heads[url]
        post = next(p for p in self.posts if p["link"] == url)
        title = self.cached.get(url, post["title"]["raw"])
        return live_page.Head(live_page.OK, title + " | Сайт", None, text=live_page.norm_text(
            "Меню " + post["content"]["raw"].replace("<p>", " ").replace("</p>", " ") + " Подвал"))


@pytest.fixture
def fake():
    return Site()


@pytest.fixture
def st(db, fake, monkeypatch):
    monkeypatch.setattr(pi, "READS", 5)
    monkeypatch.setattr(pi, "sweep_enabled", lambda: True)  # поток в тестах не запускаем, а кабинет должен видеть его
    w = World(db, fake)
    w.post["content"]["raw"] = TEXT
    db.add(PageWatch(client_id=w.cid, enabled=True))
    db.commit()
    e = SimpleNamespace(db=db, cid=w.cid, w=w, fake=fake, site=w.site.id,
                        wp=iw.Deps(editor_for(fake), se.InlineRunner(), fake.head))
    for i, url in enumerate(OTHERS, 1):
        fake.add_old("drugaya-%d" % i, content=TEXT)
        numbers(e, url, 400, 40, since=31)
    numbers(e, URL, 1000, 5, since=31)
    fake.requests.clear()
    return e


def rows(e, url=URL):
    return rows_of(e, url)


def step(e):
    e.db.rollback()
    e.db.execute(update(PageImprove).values(next_at=None))
    # обходы редкие
    e.db.execute(update(SiteEditEvent).where(SiteEditEvent.outcome == "sent").values(at=SiteEditEvent.at - se.SETTLE))
    e.db.commit()
    pi.sweep_once(wp=e.wp)
    e.db.rollback()
    e.db.expire_all()


def answer(e, url=URL, title=NEW):
    task = next(t for t in pi.tasks(e.db, e.cid) if t["url"] == url)
    return pi.accept(e.db, e.cid, [{"id": task["id"], "title": title, "description": None, "sensitive": False}])


def edits(e):
    e.db.rollback()
    e.db.expire_all()
    return list(e.db.scalars(select(SiteEdit).order_by(SiteEdit.created_at)))


def sent(e):
    """Новый заголовок записан на сайт."""
    step(e)
    assert answer(e) == {"ready": 1}
    step(e)
    return edits(e)[0]


def held_off(fn, *a):
    with pytest.raises(pe.Refused) as e:
        fn(*a)
    return e.value.code


def ago(e, days):
    back = timedelta(days=days)
    e.db.execute(update(PageImprove).values(asked_at=PageImprove.asked_at - back,
                                            applied_at=PageImprove.applied_at - back,
                                            ended_at=PageImprove.ended_at - back))
    e.db.execute(update(SiteEdit).values(
        applying_at=SiteEdit.applying_at - back, verified_at=SiteEdit.verified_at - back,
        approved_at=SiteEdit.approved_at - back, created_at=SiteEdit.created_at - back))
    e.db.execute(update(SiteEditSetting).values(old_at=SiteEditSetting.old_at - back))
    e.db.execute(update(SiteEditEvent).values(at=SiteEditEvent.at - back))
    e.db.commit()


def judged(e, shows, clicks, act=lambda: None):
    """Прошло сорок дней, числа после правки собраны. act: что случилось на сайте перед сравнением."""
    sent(e)
    step(e)
    assert rows(e)[0].status == "watching"
    ago(e, 40)
    for url in OTHERS:
        numbers(e, url, 400, 40)
    numbers(e, URL, shows, clicks)
    e.db.execute(update(PageWatch).values(numbers_from=(now() - timedelta(days=28)).date(),
                                          numbers_to=now().date()))
    e.db.commit()
    act()
    step(e)


def down_before_return(e):
    """Запись перед сравнением прочитали, а к возврату сайт перестал отвечать."""
    e.fake.after_read = lambda: setattr(e.fake, "fail_one", 500)


# ---------- путь ----------

def test_weak_post_gets_a_new_title_without_a_person(st):
    step(st)
    task = next(t for t in pi.tasks(st.db, st.cid) if t["url"] == URL)
    assert (task["title"], task["description"], task["with_description"]) == ("Кухни", None, False)
    assert task["text"] == pe.PARAGRAPH.join((BODY, BODY.replace("60", "45")))
    assert {t["url"] for t in pi.tasks(st.db, st.cid)} == {URL, *OTHERS} and st.fake.writes == []
    assert answer(st) == {"ready": 1}
    step(st)
    edit = edits(st)[0]
    assert (edit.auto, edit.status, edit.approved_by, edit.publication_id) == (True, "verified", None, None)
    assert st.fake.writes == [{"title": NEW}] and st.w.post["content"]["raw"] == TEXT
    assert st.db.scalar(select(PageTask.status).where(PageTask.kind == "title")) == "in_work"
    step(st)
    row = rows(st)[0]
    assert (row.status, row.wp, row.site_edit_id, row.edit_id) == ("watching", True, edit.id, None)
    assert (row.base["shows"], row.base["clicks"]) == (1000, 5)
    assert st.db.scalar(select(PageTask.status).where(PageTask.kind == "title")) == "done"
    assert len(edits(st)) == 1  # остальные записи не слабые
    assert set(st.db.scalars(select(SiteEditEvent.actor_role).where(SiteEditEvent.edit_id == edit.id))) == {"system"}
    seen = pi.view(st.db, st.cid)
    assert seen["wordpress"] and seen["enabled"] and seen["counts"]["waiting"] == seen["counts"]["total"] == 1
    item = seen["items"][0]
    assert (item["before_title"], item["after_title"], item["url"], item["wordpress"]) == ("Кухни", NEW, URL, True)
    assert item["before_description"] is item["after_description"] is None and item["due_at"]


def test_worse_numbers_bring_the_old_title_back(st):
    judged(st, 1000, 0)
    assert rows(st)[0].result == "worse"
    step(st)
    step(st)
    row, edit = rows(st)[0], edits(st)[0]
    assert (row.status, row.reason, edit.status) == ("done", "returned", "rolled_back")
    assert st.w.post["title"]["raw"] == "Кухни" and pi.view(st.db, st.cid)["counts"]["returned"] == 1
    ago(st, 400)  # вернули: сами эту запись больше не трогаем
    numbers(st, URL, 1000, 5, since=31)
    step(st)
    assert len(rows(st)) == 1


def test_better_numbers_keep_the_title(st):
    judged(st, 1000, 80)
    row = rows(st)[0]
    assert (row.status, row.result) == ("done", "better") and st.w.post["title"]["raw"] == NEW
    assert pi.view(st.db, st.cid)["counts"]["better"] == 1


def test_title_changed_by_the_client_is_not_overwritten(st):
    """Клиент сменил заголовок, пока возврат ждал сайта."""
    judged(st, 1000, 0, lambda: down_before_return(st))
    st.fake.fail_one = None
    st.fake.edit_by_client(st.w.post, title="Свой заголовок клиента")
    step(st)
    step(st)
    assert (rows(st)[0].status, rows(st)[0].reason, rows(st)[0].result) == ("done", "not_returned", "worse")
    assert st.w.post["title"]["raw"] == "Свой заголовок клиента"


def test_return_waits_for_the_site(st):
    judged(st, 1000, 0, lambda: down_before_return(st))
    step(st)
    assert rows(st)[0].status == "returning"
    st.fake.fail_one = None
    step(st)
    step(st)
    assert rows(st)[0].reason == "returned"


def test_return_with_a_lost_answer_is_checked(st):
    judged(st, 1000, 0, lambda: setattr(st.fake, "fail_update", "timeout_before"))
    assert (edits(st)[0].status, rows(st)[0].status) == ("unknown", "returning")
    st.fake.fail_update = None
    for _ in range(3):  # сверили, вернули, записали итог
        step(st)
    assert rows(st)[0].reason == "returned" and st.w.post["title"]["raw"] == "Кухни"


def test_return_gives_up_in_two_weeks(st):
    judged(st, 1000, 0, lambda: down_before_return(st))
    ago(st, 15)
    step(st)
    assert (rows(st)[0].status, rows(st)[0].reason) == ("done", "not_returned")


# ---------- сайт не показал новый заголовок ----------

def test_cached_page_is_waited_for_and_then_counted(st):
    st.fake.cached[URL] = "Кухни"
    sent(st)
    step(st)
    assert rows(st)[0].status == "applying"
    st.fake.cached.clear()
    step(st)
    assert rows(st)[0].status == "watching"


def test_title_the_visitor_never_sees_is_taken_back(st):
    st.fake.cached[URL] = "Кухни"
    sent(st)
    ago(st, 8)
    step(st)
    row = rows(st)[0]
    assert (row.reason, row.result) in (("not_live", None), ("returned", None))
    for _ in range(2):
        step(st)
    assert (rows(st)[0].status, rows(st)[0].reason) == ("done", "returned") and st.w.post["title"]["raw"] == "Кухни"
    # решать человеку: пункт «Переписать заголовок» снова открыт
    assert st.db.scalar(select(func.count()).select_from(PageTask).where(PageTask.status == "in_work")) == 0
    numbers(st, OTHERS[0], 900, 4, since=31)
    answer(st, OTHERS[0])
    step(st)
    assert len(edits(st)) == 1  # сайт не показывает правок: неделю новых нет
    ago(st, 8)
    numbers(st, OTHERS[0], 900, 4, since=31)
    step(st)
    assert len(edits(st)) == 2


def test_shorter_title_is_not_seen_in_the_old_one(st):
    st.w.post["title"]["raw"] = old = NEW + " и советы мастеров"
    st.fake.cached[URL] = old
    sent(st)
    step(st)
    assert (st.w.post["title"]["raw"], rows(st)[0].status) == (NEW, "applying")
    st.fake.cached.clear()
    step(st)
    assert rows(st)[0].status == "watching"


def test_seo_plugin_sets_the_title_the_post_is_left(st):
    st.fake.heads[URL] = live_page.Head(live_page.OK, "Совсем другой заголовок", None, text=live_page.norm_text(TEXT))
    step(st)
    assert (rows(st)[0].status, rows(st)[0].reason) == ("stopped", "title_not_used") and st.fake.writes == []


def test_wordpress_typography_is_the_same_title(st):
    head = live_page.Head(live_page.OK, "Кухни 60×45 — «лофт» | Сайт")
    assert iw.shows(head, 'Кухни 60x45 - "лофт"') and iw.shows(head, "Кухни 60x45 &#8212; &laquo;лофт&raquo;")
    assert not iw.shows(head, "Кухни 60x46") and not iw.shows(live_page.Head(live_page.NOT_FOUND, head.title), "Кухни")


def test_text_the_visitor_does_not_see_stays_on_the_server(st):
    st.w.post["content"]["raw"] = TEXT + "<p>Только для участников клуба</p><p>Мастер Петров Иван Сергеевич</p>"
    seen = live_page.norm_text(BODY + BODY.replace("60", "45") + "Мастер Петров Иван Сергеевич")
    st.fake.heads[URL] = live_page.Head(live_page.OK, "Кухни | Сайт", None, text=seen)
    step(st)
    task = next(t for t in pi.tasks(st.db, st.cid) if t["url"] == URL)
    assert task["text"] == pe.PARAGRAPH.join((BODY, BODY.replace("60", "45")))


# ---------- разрешение ----------

def test_previous_text_of_the_permission_does_not_allow_it(st):
    st.db.execute(update(SiteEditSetting).values(old_version="2026-12-24.2"))
    st.db.commit()
    step(st)
    assert rows(st) == [] and st.fake.requests == [] and not pi.view(st.db, st.cid)["enabled"]
    edit = st.w.done()  # а сотрудник правит, как и раньше
    at = st.db.get(SiteEditSetting, st.site).old_at
    st.w.allow()  # новый текст принят: согласованное раньше действует, дата прежняя
    assert se.auto_allowed(st.db, st.site) and st.db.get(SiteEditSetting, st.site).old_at == at
    assert not edit.auto


def test_new_owner_of_the_project_decides_again(st):
    st.db.execute(update(Membership).where(Membership.user_id == st.w.owner).values(role="member"))
    st.db.commit()
    step(st)
    assert st.fake.requests == [] and rows(st) == []
    assert held_off(iw.require_on, st.db, st.cid) == "auto_not_allowed"


@pytest.mark.parametrize("how", ["owner", "access", "site"])
def test_permission_taken_back_drops_the_tasks(st, how):
    step(st)
    answer(st, OTHERS[0], NEW)
    if how == "owner":
        st.w.allow(on=False)
    elif how == "access":
        wpc.revoke(st.db, st.cid, st.w.owner)
    else:
        se.on_site_changed(st.db, st.cid, st.w.site, "https://drugoy.example", "wordpress", st.w.owner)
        st.db.commit()
    assert st.db.scalar(select(func.count()).select_from(PageImprove)) == 0 and pi.tasks(st.db, st.cid) == []
    step(st)
    assert st.fake.writes == []


def test_permission_taken_back_before_the_write_stops_it(st):
    step(st)
    answer(st)

    class Later:
        def submit(self, fn):
            st.w.allow(on=False)
            st.w.allow()
            fn()
    st.wp = iw.Deps(st.wp.editor, Later(), st.fake.head)
    step(st)
    assert (edits(st)[0].status, edits(st)[0].error) == ("failed", "permission_off") and st.fake.writes == []


def test_no_return_without_the_permission_but_the_owner_can(st):
    judged(st, 1000, 0, lambda: down_before_return(st))
    st.fake.fail_one = None
    st.w.allow(on=False)
    step(st)
    assert rows(st)[0].status == "returning" and st.w.post["title"]["raw"] == NEW
    edit = st.w.act(se.start_rollback, edits(st)[0], user=st.w.owner, staff=False)
    assert edit.status == "rolled_back"
    step(st)
    assert (rows(st)[0].status, rows(st)[0].reason) == ("done", "returned")


def test_people_do_not_decide_on_automatic_offers(st, monkeypatch):
    step(st)
    answer(st)
    monkeypatch.setattr(iw, "approve", lambda *a: None)
    step(st)
    edit = edits(st)[0]
    assert (edit.status, edit.auto) == ("proposed", True)
    for user, staff in ((st.w.staff, True), (st.w.owner, False)):
        for fn in (se.approve, se.reject):
            assert refused(st.w.act, fn, edit, user=user, staff=staff) in ("not_proposed", "not_found")
        assert st.w.view(staff=staff)["edits"] == []
        seen = se.edit_view(edit, True, staff)
        assert (seen["can_approve"], seen["can_reject"]) == (False, False)
    # и наоборот: движок не берет чужое предложение
    mine = st.w.propose(url=OTHERS[0])
    assert refused(se.approve, st.db, client_id=st.cid, site=st.w.site, user_id=None, edit_id=mine.id,
                   sha=mine.before_sha, editor=st.wp.editor, runner=st.wp.runner, auto=True) == "not_proposed"
    done = st.w.act(se.approve, mine)
    assert refused(se.start_rollback, st.db, client_id=st.cid, site=st.w.site, user_id=None, edit_id=done.id,
                   editor=st.wp.editor, runner=st.wp.runner, auto=True) == "permission_off"


def test_interrupted_offer_goes_again(st, monkeypatch):
    step(st)
    answer(st)
    with monkeypatch.context() as m:
        m.setattr(iw, "approve", lambda *a: None)
        step(st)
    assert rows(st)[0].status == "applying"
    step(st)
    assert [(e.status, e.error) for e in edits(st)] == [("rejected", "withdrawn"), ("verified", None)]


def test_staff_sees_what_was_changed_and_can_bring_it_back(st):
    sent(st)
    seen = st.w.view()["edits"]
    assert [(e["auto"], e["old"], e["can_rollback"]) for e in seen] == [(True, True, True)]
    assert st.w.view(staff=False)["edits"][0]["auto"]
    st.w.act(se.start_rollback, edits(st)[0])
    step(st)
    assert rows(st)[0].status == "stopped" and st.w.post["title"]["raw"] == "Кухни"


def test_support_does_not_learn_which_posts_are_weak(st, web):
    """Ни пометкой, ни журналом: правка сотрудника и правка без согласия для поддержки выглядят одинаково."""
    from echo_api.api_routes import current
    from echo_api.main import app

    sent(st)
    seen = {}
    for support in (None, object()):
        cur = SimpleNamespace(support=support, outsider=support is not None, client=SimpleNamespace(id=st.cid))
        app.dependency_overrides[current] = lambda cur=cur: cur
        try:
            seen[support is None] = web.get("/api/site/edit", headers={"X-Echo-Client": str(st.cid)}).json()
        finally:
            del app.dependency_overrides[current]
    owner, hidden = seen[True], seen[False]
    assert owner["edits"][0]["auto"] is True and hidden["edits"][0]["auto"] is False
    assert {"proposed", "approved"} <= {e["action"] for e in owner["journal"]}
    assert [e["action"] for e in hidden["journal"] if e["edit_id"]] == [
        e["action"] for e in owner["journal"] if e["edit_id"] and e["action"] not in ("proposed", "approved")]
    assert "auto" not in str(hidden["journal"]) and hidden["journal"]


def test_support_journal_does_not_say_who_started(st):
    """Наша статья при выключенной «Безопасной правке» или возврат без человека: по журналу этого не узнать."""
    judged(st, 1000, 0)
    step(st)
    se.set_permission(st.db, client_id=st.cid, site=st.w.site, user_id=st.w.owner, on=True, seen=SITE)
    se.set_permission(st.db, client_id=st.cid, site=st.w.site, user_id=st.w.owner, on=False)
    full = st.w.view(staff=False)
    kinds = {"permission_on", "permission_off", "proposed", "approved", "rollback_start"}
    assert kinds <= {e["action"] for e in full["journal"]}
    left = {e["action"] for e in se.hide_auto(full)["journal"]}
    assert left and not left & (kinds | {"rejected", "limit", "check_start"})


def test_restored_database_does_not_write(st, monkeypatch):
    """В копии могло лежать разрешение, которое владелец потом снял."""
    held = {"on": True}
    monkeypatch.setattr(se.restore_guard, "held_readonly", lambda db: held["on"])
    step(st)
    assert st.fake.requests == [] and rows(st) == []
    held["on"] = False
    step(st)
    answer(st)
    made = iw.propose(st.db, st.cid, rows(st)[0], st.wp)
    held["on"] = True
    assert held_off(iw.approve, st.db, st.cid, *made, URL, st.wp) == "permission_off"
    assert held_off(iw.propose, st.db, st.cid, rows(st)[0], st.wp) == "permission_off"
    held["on"] = False

    class Later:
        def submit(self, fn):
            held["on"] = True
            fn()
    iw.approve(st.db, st.cid, *made, URL, iw.Deps(st.wp.editor, Later(), st.fake.head))
    assert (edits(st)[0].status, edits(st)[0].error) == ("failed", "permission_off") and st.fake.writes == []


@pytest.mark.parametrize("stop", ["hold", "owner"])
def test_return_stopped_at_the_last_moment(st, monkeypatch, stop):
    """Запрет или снятое разрешение, пока возврат ждал очереди; до очереди: возврат не начинаем."""
    edit = sent(st)
    held = {"on": False}
    monkeypatch.setattr(se.restore_guard, "held_readonly", lambda db: held["on"])
    act = {"client_id": st.cid, "site": st.w.site, "user_id": None, "edit_id": edit.id, "editor": st.wp.editor,
           "auto": True}

    def off():
        if stop == "hold":
            held["on"] = True
        else:
            st.w.allow(on=False)

    class Later:
        def submit(self, fn):
            off()
            fn()
    se.start_rollback(st.db, runner=Later(), **act)
    assert (edits(st)[0].status, edits(st)[0].error) == ("verified", "permission_off")
    assert refused(se.start_rollback, st.db, runner=st.wp.runner, **act) == "permission_off"
    assert st.w.post["title"]["raw"] == NEW


def test_offer_for_our_article_goes_with_the_permission(st, monkeypatch):
    post, _ = published(st)
    numbers(st, URL, 400, 40, since=31)
    numbers(st, post["link"], 1000, 5, since=31)
    step(st)
    answer(st, post["link"])
    monkeypatch.setattr(iw, "approve", lambda *a: None)
    step(st)
    assert edits(st)[0].publication_id is not None
    assert not any(e["edit_id"] for e in st.w.view(staff=False)["journal"])  # на сайт еще не писали: владелец не видит
    assert st.w.view(staff=False)["edits"] == []
    se.set_permission(st.db, client_id=st.cid, site=st.w.site, user_id=st.w.owner, on=True, seen=SITE)
    se.set_permission(st.db, client_id=st.cid, site=st.w.site, user_id=st.w.owner, on=False)
    assert edits(st)[0].status == "proposed"  # «Безопасная правка» это другое согласие
    st.w.allow(on=False)
    assert (edits(st)[0].status, edits(st)[0].error) == ("rejected", "permission_off")


# ---------- запись меняли и после нас ----------

def test_title_replaced_by_staff_is_not_our_result(st):
    """Сотрудник поставил свой заголовок через «Править страницы»: рост чисел не наш, и возвращать нечего."""
    sent(st)
    step(st)
    st.w.done(value="Кухни: ширина 60 см, глубина 56 см")
    step(st)
    assert (rows(st)[0].status, rows(st)[0].result, rows(st)[0].reason) == ("done", None, "replaced")
    counts = pi.view(st.db, st.cid)["counts"]
    assert (counts["better"], counts["waiting"], counts["returned"]) == (0, 0, 0)


@pytest.mark.parametrize("field,status,url,ours", [
    ("excerpt", "verified", URL, False), ("title", "rolled_back", URL, False), ("title", "unknown", URL, False),
    ("title", "failed", URL, True), ("link", "verified", URL, True), ("text", "verified", URL, False),
    ("title", "verified", OTHERS[0], True)])
def test_which_later_edits_replace_ours(st, field, status, url, ours):
    sent(st)
    step(st)
    st.w.done(url=url, value="Кухни: ширина 60 см, глубина 56 см")
    later = next(e for e in edits(st) if not e.auto)
    st.db.execute(update(SiteEdit).where(SiteEdit.id == later.id).values(
        field=field, status=status, link={"url": OTHERS[1], "style": "wrap"} if field == "link" else None,
        body={"before": ""} if field == "text" else None))
    st.db.commit()
    assert improve_replaced(st) is not ours


def improve_replaced(e):
    return iw.replaced(e.db, rows(e)[0])


def test_later_edit_of_the_neighbour_does_not_replace_ours(st):
    """Номера записей у двух сайтов совпадают: это разные записи."""
    edit = sent(st)
    neighbour(st, "watching", status_of_edit="verified", post_id=edit.post_id, applying_at=now() + timedelta(hours=1))
    assert not improve_replaced(st)


def test_edit_of_staff_before_ours_does_not_matter(st):
    st.w.done(value="Кухни и шкафы на заказ")
    st.db.execute(update(SiteEdit).values(applying_at=SiteEdit.applying_at - timedelta(days=60)))
    st.db.commit()
    step(st)
    assert answer(st) == {"ready": 1}
    step(st)
    assert not improve_replaced(st)


@pytest.mark.parametrize("title", ["Кухни от хозяина", NEW + " и цены 2026", NEW + " — цены 2026",
                                   NEW + " | цены 2026"])
@pytest.mark.parametrize("clicks", [80, 0])
def test_title_replaced_by_the_client_is_not_our_result(st, clicks, title):
    """Клиент сменил или дописал заголовок в WordPress сам: правки в кабинете нет, видно это только на странице."""
    judged(st, 1000, clicks, lambda: st.fake.edit_by_client(st.w.post, title=title))
    assert rows(st)[0].status == "watching"  # одному чтению не верим
    step(st)
    assert (rows(st)[0].status, rows(st)[0].result, rows(st)[0].reason) == ("done", None, "replaced")
    assert st.w.post["title"]["raw"] == title and len(st.fake.writes) == 1


@pytest.mark.parametrize("head", [live_page.Head(live_page.NOT_FOUND, ""), live_page.Head(live_page.MISMATCH, ""),
                                  live_page.Head(live_page.OK, "Проверка браузера")])
def test_page_that_is_wrong_once_does_not_keep_the_worse_title(st, head):
    """Сайт один раз ответил 404, увел на другую страницу или отдал заглушку: прежний все равно вернем."""
    judged(st, 1000, 0, lambda: st.fake.heads.update({URL: head}))
    assert rows(st)[0].status == "watching" and rows(st)[0].next_at > now() + timedelta(minutes=50)
    st.fake.heads.clear()
    step(st)
    step(st)
    step(st)
    assert (rows(st)[0].result, rows(st)[0].reason, st.w.post["title"]["raw"]) == ("worse", "returned", "Кухни")


@pytest.mark.parametrize("fail", [500, 403, "connect", 404])
def test_growth_is_not_ours_until_the_post_itself_is_read(st, fail):
    """Страница показывает наш заголовок, а саму запись сайт не дал прочитать: итог откладываем на час."""
    judged(st, 1000, 80, lambda: setattr(st.fake, "fail_one", fail))
    row = rows(st)[0]
    assert (row.status, row.result) == ("watching", None) and row.next_at > now() + timedelta(minutes=50)
    st.fake.fail_one = None
    step(st)
    assert (rows(st)[0].status, rows(st)[0].result) == ("done", "better")


def test_page_without_numbers_is_not_opened(st):
    """Страница пропала из чисел Google: сайт не читаем каждый обход."""
    judged(st, 1000, 0, lambda: (st.db.execute(delete(PageWatchPage).where(PageWatchPage.url == URL)), st.db.commit()))
    seen = []
    st.wp = iw.Deps(st.wp.editor, st.wp.runner, lambda url: seen.append(url) or st.fake.head(url))
    step(st)
    assert seen == [] and rows(st)[0].status == "watching"


def test_title_put_back_by_the_client_is_never_changed_again(st):
    judged(st, 1000, 5, lambda: st.fake.edit_by_client(st.w.post, title="Кухни"))
    step(st)
    assert rows(st)[0].reason == "replaced"
    for days in (185, 185):
        ago(st, days)
        numbers(st, URL, 1000, 5, since=31)
        step(st)
        assert [(r.status, r.reason) for r in rows(st)] == [("done", "replaced"), ("stopped", "rolled_back")]


def test_title_put_back_by_the_owner_is_never_changed_again(st):
    """Вернули кнопкой уже после нашего итога: страницу больше не просим."""
    judged(st, 1000, 60)
    assert rows(st)[0].result in ("better", "same")
    iw._start(st.db, se.start_rollback, st.cid, edits(st)[0].id, st.wp)
    assert edits(st)[0].status == "rolled_back"
    ago(st, 185)
    numbers(st, URL, 1000, 5, since=31)
    step(st)
    assert len(rows(st)) == 1


def test_site_that_is_down_is_asked_again_before_the_result(st):
    """Сайт не ответил перед сравнением: чужой заголовок не принимаем за свой, спрашиваем раз в час, не дольше срока."""
    seen = []

    def head(url):
        seen.append(url)
        return live_page.Head(live_page.NOT_READY, "")
    real = st.wp
    judged(st, 1000, 80, lambda: setattr(st, "wp", iw.Deps(real.editor, real.runner, head)))
    row = rows(st)[0]
    assert (row.status, seen) == ("watching", [URL]) and row.next_at > now()
    pi.sweep_once(wp=st.wp)
    assert seen == [URL] and rows(st)[0].status == "watching"  # не дождались ответа: вслепую не сравниваем
    st.wp = real
    step(st)
    assert (rows(st)[0].status, rows(st)[0].result) == ("done", "better")


@pytest.mark.parametrize("what", ["page", "post"])
def test_site_that_stays_down_ends_without_a_result(st, what):
    judged(st, 1000, 80, lambda: st.fake.heads.update({URL: live_page.Head(live_page.NOT_READY, "")})
           if what == "page" else setattr(st.fake, "fail_one", 403))
    st.db.execute(update(PageImprove).values(applied_at=now() - timedelta(days=91)))
    st.db.commit()
    step(st)
    assert (rows(st)[0].status, rows(st)[0].result, rows(st)[0].reason) == ("done", "unknown", "unknown")


def test_page_is_not_opened_without_the_permission(st):
    seen = []

    def off():
        st.w.allow(on=False)
        st.wp = iw.Deps(st.wp.editor, st.wp.runner, lambda url: seen.append(url) or st.fake.head(url))
    judged(st, 1000, 80, off)
    assert seen == [] and rows(st)[0].status == "watching"


def test_page_is_not_opened_before_the_numbers_are_ready(st):
    sent(st)
    step(st)
    other = neighbour(st, "asked")  # у соседа числа уже собраны, у нас нет
    for cid, day in ((other.cid, 60), (st.cid, -31)):
        st.db.execute(update(PageWatch).where(PageWatch.client_id == cid).values(
            numbers_from=(now() + timedelta(days=day)).date()))
        st.db.commit()
    seen = []
    st.wp = iw.Deps(st.wp.editor, st.wp.runner, lambda url: seen.append(url) or st.fake.head(url))
    walk(st)
    assert seen == [] and own(st)[1] == "watching"


def test_site_changed_before_the_result(st):
    judged(st, 1000, 80, lambda: (setattr(st.w.site, "url", "https://drugoy.example"), st.db.commit()))
    assert (rows(st)[0].result, rows(st)[0].reason) == (None, "site_changed")


def test_access_broken_before_the_return_leaves_it_possible(st, monkeypatch):
    """Доступ сломался между началом возврата и открытием сайта: на сайте новый заголовок, вернуть его можно потом."""
    judged(st, 1000, 0, lambda: down_before_return(st))
    st.fake.fail_one = None
    real = st.wp.editor.open

    def broken(db, client_id):
        raise se.Refused("reconnect_needed")
    monkeypatch.setattr(st.wp.editor, "open", broken)
    step(st)
    assert (edits(st)[0].status, edits(st)[0].error) == ("verified", "reconnect_needed")
    assert rows(st)[0].status == "returning" and st.w.post["title"]["raw"] == NEW
    monkeypatch.setattr(st.wp.editor, "open", real)
    step(st)
    step(st)
    assert (rows(st)[0].reason, st.w.post["title"]["raw"]) == ("returned", "Кухни")


def test_access_broken_before_the_check_keeps_the_outcome_unknown(st, monkeypatch):
    sent(st)
    st.db.execute(update(SiteEdit).values(status="unknown"))
    st.db.commit()

    def broken(db, client_id):
        raise se.Refused("reconnect_needed")
    monkeypatch.setattr(st.wp.editor, "open", broken)
    step(st)
    assert (edits(st)[0].status, edits(st)[0].error) == ("unknown", "reconnect_needed")


@pytest.mark.parametrize("seen,whole", [
    ("Кухни", True), ("Кухни | Сайт", True), ("Кухни – Сайт", True), ("Кухни « Сайт", True), ("Кухни :: Сайт", True),
    ("Сайт » Кухни", True), ("Сайт - Кухни", True), ("Сайт: Кухни", False), ("Кухни на заказ в Туле недорого", False),
    ("Кухни-столовые", False), ("Белые кухни | Сайт", False), ("Кухнищи | Сайт", False)])
def test_title_of_the_post_must_stand_whole(seen, whole):
    assert iw._whole(live_page.Head(live_page.OK, seen), "Кухни") is whole


def test_title_of_a_seo_plugin_with_the_same_word_is_left(st):
    head = st.fake.head(URL)
    st.fake.heads[URL] = live_page.Head(live_page.OK, "Кухни на заказ в Туле недорого", None, text=head.text)
    step(st)
    assert rows(st)[0].reason == "title_not_used" and st.fake.writes == []


def test_client_is_not_told_to_approve_our_own_offer(st, monkeypatch):
    post, _ = published(st)
    numbers(st, URL, 400, 40, since=31)
    numbers(st, post["link"], 1000, 5, since=31)
    step(st)
    answer(st, post["link"])
    monkeypatch.setattr(iw, "approve", lambda *a: None)
    step(st)
    assert edits(st)[0].status == "proposed"
    assert echo_results._planned(st.db, st.cid, now().date())["edits_waiting"] == 0


# ---------- какие записи ----------

def published(e, slug="nasha", **kw):
    """Статья Echo AI на этом сайте."""
    post = e.fake.add_post(slug=slug, title="Кухни", content=TEXT, **kw)
    row = pub(e.db, new_article(e.db, e.cid, slug=slug))
    row.status, row.external_id, row.url = "published", str(post["id"]), post["link"]
    row.target = "wordpress:client.example"
    e.db.commit()
    return post, row


def test_our_own_article_is_improved_too(st):
    post, row = published(st)
    numbers(st, URL, 400, 40, since=31)
    numbers(st, post["link"], 1000, 5, since=31)
    step(st)
    assert answer(st, post["link"]) == {"ready": 1}
    step(st)
    edit = edits(st)[0]
    assert (edit.publication_id, edit.auto, edit.status, post["title"]["raw"]) == (row.id, True, "verified", NEW)
    assert not se.enabled(st.db, st.site)  # «Безопасная правка» выключена: ее согласие на другое
    assert [e["id"] for e in st.w.view(staff=False)["edits"]] == [str(edit.id)] and st.w.view()["edits"] == []


def test_our_article_that_is_no_longer_published_is_left_alone(st):
    post, row = published(st)
    row.status = "unknown"
    st.db.commit()
    numbers(st, post["link"], 1000, 5, since=31)
    step(st)
    assert rows(st, post["link"])[0].reason == "not_ours"


def test_article_of_two_projects_is_left_alone(st):
    post, row = published(st)
    other = World(st.db, st.fake, slug="other")
    second = pub(st.db, new_article(st.db, other.cid, slug="nasha"))
    second.status, second.external_id, second.url, second.target = "published", row.external_id, row.url, row.target
    st.db.commit()
    numbers(st, post["link"], 1000, 5, since=31)
    step(st)
    assert rows(st, post["link"])[0].reason == "other_project"


def ours_ready(st):
    """Для слабой статьи Echo AI текст готов."""
    post, _ = published(st)
    numbers(st, URL, 400, 40, since=31)
    numbers(st, post["link"], 1000, 5, since=31)
    step(st)
    answer(st, post["link"])
    return post


@pytest.mark.parametrize("right", [False, None])
def test_mark_taken_off_on_the_site_stops_our_article_too(st, right):
    """Свою статью WordPress дал бы изменить и без отметки, а у нас она числится, пока доступ не проверят. None: сайт не
    ответил о правах. Отметку вернули: правка идет дальше, паузы на неделю нет."""
    post = ours_ready(st)
    st.fake.right = right
    step(st)
    assert edits(st) == [] and st.fake.writes == [] and rows(st, post["link"])[0].status == "ready"
    st.fake.right = True
    step(st)
    assert post["title"]["raw"] == NEW


@pytest.mark.parametrize("right,error", [(False, "no_right"), (None, "read_unexpected")])
def test_mark_taken_off_just_before_the_write(st, right, error):
    post = ours_ready(st)

    class Later:
        def submit(self, fn):
            st.fake.right = right
            fn()
    st.wp = iw.Deps(st.wp.editor, Later(), st.fake.head)
    step(st)
    assert (edits(st)[0].status, edits(st)[0].error) == ("failed", error) and st.fake.writes == []
    assert post["title"]["raw"] == "Кухни"


def test_title_of_our_article_goes_back_without_the_mark(st):
    post = ours_ready(st)
    step(st)
    assert post["title"]["raw"] == NEW
    st.fake.right = False
    iw._start(st.db, se.start_rollback, st.cid, edits(st)[0].id, st.wp)
    assert post["title"]["raw"] == "Кухни"


def test_plugin_removed_before_the_write_of_our_article(st):
    """Без плагина WordPress вырезал бы из статьи видео: проверяем и перед самой записью."""
    post, _ = published(st)
    numbers(st, URL, 400, 40, since=31)
    numbers(st, post["link"], 1000, 5, since=31)
    step(st)
    answer(st, post["link"])

    class Later:
        def submit(self, fn):
            st.fake.plugin = 404
            fn()
    st.wp = iw.Deps(st.wp.editor, Later(), st.fake.head)
    step(st)
    assert (edits(st)[0].status, edits(st)[0].error) == ("failed", "plugin_needed") and st.fake.writes == []


def test_answer_and_the_permission_share_the_lock(st):
    """Ответ и снятие разрешения идут под одним замком сайта: текст не ляжет после снятия."""
    step(st)
    row = rows(st)[0]
    st.db.refresh(row)
    assert pi._claim(st.db, row, "asked")
    with session_factory()() as other:
        assert not other.scalar(select(func.pg_try_advisory_xact_lock(se.LOCK_KEY, func.hashtext(str(st.site)))))
    st.db.rollback()


@pytest.mark.parametrize("change,reason", [
    ({"title": {"raw": "Кухни<br>лофт"}}, "has_markup"), ({"password": "x"}, "protected"),
    ({"type": "page"}, "not_a_post"), ({"status": "draft"}, "post_not_found"),
    ({"content": {"raw": "<p>Коротко</p>"}}, "short_text"),
    ({"title": {"raw": "Отзыв Ивана Петрова о ремонте кухни"}}, "personal")])
def test_posts_that_are_left_alone(st, change, reason):
    st.w.post.update(change)
    step(st)
    assert (rows(st)[0].status, rows(st)[0].reason) == ("stopped", reason) and st.fake.writes == []
    assert len(pi.tasks(st.db, st.cid)) == len(OTHERS)


def test_page_with_a_person_in_the_address_is_left_alone(st, monkeypatch):
    """Адрес страницы уходит вместе с заданием: «/врачи/иванов-иван/» за границу не отдаем."""
    step(st)
    row = rows(st)[0]
    row.url = SITE + "/врачи/иванов-иван/"
    st.db.commit()
    assert len(pi.tasks(st.db, st.cid)) == len(OTHERS)
    row.url = URL
    st.db.commit()
    assert len(pi.tasks(st.db, st.cid)) == len(OTHERS) + 1


def test_person_in_the_address_stops_the_page(st, monkeypatch):
    monkeypatch.setattr(pi.labels, "in_url", lambda url, keep: url == URL)
    step(st)
    assert (rows(st)[0].status, rows(st)[0].reason) == ("stopped", "personal")


def test_address_that_is_not_a_post_is_read_twice_a_year(st):
    numbers(st, SITE + "/o-nas/", 10, 0, since=31)
    numbers(st, SITE + "/?p=5", 10, 0, since=31)
    step(st)
    assert rows(st, SITE + "/?p=5") == [] and rows(st, SITE + "/o-nas/")[0].reason == "post_not_found"
    ago(st, 15)
    step(st)  # ответов не было: задания сняты
    ago(st, 15)
    step(st)
    assert len(rows(st)) == 2 and len(rows(st, SITE + "/o-nas/")) == 1
    ago(st, 170)
    step(st)
    ago(st, 15)
    numbers(st, SITE + "/o-nas/", 10, 0, since=31)
    step(st)
    assert len(rows(st, SITE + "/o-nas/")) == 2


def test_post_changed_after_the_request_is_not_touched(st):
    step(st)
    answer(st)
    st.fake.edit_by_client(st.w.post, excerpt="Новое")
    step(st)
    assert (rows(st)[0].status, rows(st)[0].reason) == ("stopped", "stale") and st.fake.writes == []


def test_pages_of_the_link_trial_are_left_alone(st):
    st.db.add(PageTrial(client_id=st.cid, kind="links", status="running", started_at=now(),
                        apply_until=now() + timedelta(days=14), pages=[{"url": URL, "arm": "control"}]))
    st.db.commit()
    step(st)
    assert rows(st) == [] and refused(st.w.propose) == "trial_control"
    assert held_off(iw.read, st.db, st.cid, URL, st.wp) == "trial_control"  # проверку начали посреди обхода


def test_post_edited_by_staff_is_not_measured_nor_changed(st):
    """Сотрудник недавно менял запись или ставил на нее ссылку: сравнить стало бы не с чем."""
    st.w.done(value="Кухни: размеры и планировка")
    step(st)
    assert rows(st) == []
    ago(st, 36)
    step(st)
    assert rows(st)[0].status == "asked"


def test_link_trial_started_after_the_offer(st):
    step(st)
    answer(st)
    made = iw.propose(st.db, st.cid, rows(st)[0], st.wp)
    st.db.add(PageTrial(client_id=st.cid, kind="links", status="running", started_at=now(),
                        apply_until=now() + timedelta(days=14), pages=[{"url": URL, "arm": "control"}]))
    st.db.commit()
    assert held_off(iw.approve, st.db, st.cid, *made, URL, st.wp) == "trial_control" and st.fake.writes == []


def test_target_of_a_new_link_is_touched_too(st):
    st.w.done(url=OTHERS[0])
    st.db.execute(update(SiteEdit).values(field="link", link={"url": URL}))
    st.db.commit()
    assert iw.touched(st.db, st.site, now() - timedelta(days=35)) == {pi.page_id(URL), pi.page_id(OTHERS[0])}


# ---------- остановки ----------

@pytest.mark.parametrize("breaks,code", [
    (lambda f: setattr(f, "plugin", 404), "plugin_needed"), (lambda f: setattr(f, "right", False), "no_right"),
    (lambda f: setattr(f, "fail_one", 500), "site_error")])
def test_broken_site_is_asked_once_an_hour(st, breaks, code):
    plugin = st.fake.plugin
    breaks(st.fake)
    step(st)
    found = list(st.db.scalars(select(PageImprove)))
    assert [r.reason for r in found] == [code]
    n = len(st.fake.requests)
    step(st)
    assert len(st.fake.requests) == n
    st.fake.plugin, st.fake.right, st.fake.fail_one = plugin, True, None
    ago(st, 2)
    step(st)
    assert len(pi.tasks(st.db, st.cid)) == len(OTHERS) + 1  # дело было в сайте: через сутки просим и эту запись


def test_no_access_and_closed_page(st):
    st.fake.heads[URL] = live_page.Head(live_page.NOT_READY, "")
    step(st)
    assert rows(st)[0].reason == "page_" + live_page.NOT_READY
    for state_, status in ((live_page.NOT_READY, 502), ("closed", 409)):  # не ответил сайт или закрыта сама страница
        st.fake.heads[URL] = live_page.Head(state_, "")
        with pytest.raises(pe.Refused) as e:
            iw.read(st.db, st.cid, URL, st.wp)
        assert e.value.status == status
    st.db.execute(delete(WpCredential))
    st.db.commit()
    assert held_off(iw.require_on, st.db, st.cid) == "no_access"


def test_broken_site_is_not_read_for_every_ready_post(st):
    numbers(st, OTHERS[0], 900, 4, since=31)
    step(st)
    answer(st)
    answer(st, OTHERS[0])
    st.fake.fail_one = 500
    step(st)
    assert [r.next_at is not None for r in rows(st) + rows(st, OTHERS[0])] == [True, True]
    n = len(st.fake.requests)
    pi.sweep_once(wp=st.wp)
    assert len(st.fake.requests) == n


def test_cut_edit_of_staff_does_not_hold_the_site(st):
    step(st)
    answer(st)
    other = st.w.done(url=OTHERS[0])
    st.db.execute(update(SiteEdit).values(status="applying", updated_at=now() - timedelta(hours=1)))
    st.db.commit()
    step(st)
    assert st.w.fresh(other).status == "unknown" and edits(st)[-1].auto


def test_unclear_return_by_the_owner_is_waited_for(st):
    """Владелец вернул прежнее, ответ потерян: сравнивать рано, после «Проверить» сравним."""
    judged_by = {"status": "unknown", "error": "verify_x"}

    def lost():
        st.db.execute(update(SiteEdit).values(**judged_by))
        st.db.commit()
    judged(st, 1000, 0, lost)
    assert rows(st)[0].status == "watching"
    st.db.execute(update(SiteEdit).values(status="verified", error=None))
    st.db.commit()
    step(st)
    assert rows(st)[0].result == "worse"


def test_return_in_progress_is_not_judged(st):
    judged(st, 1000, 0, lambda: (st.db.execute(update(SiteEdit).values(status="rolling_back", updated_at=now())),
                                 st.db.commit()))
    assert rows(st)[0].status == "watching"


def test_unclear_return_is_not_waited_forever(st):
    judged(st, 1000, 0, lambda: (st.db.execute(update(SiteEdit).values(status="unknown")), st.db.commit()))
    ago(st, 60)
    step(st)
    assert (rows(st)[0].status, rows(st)[0].result, rows(st)[0].reason) == ("done", None, "unknown")


@pytest.mark.parametrize("state", ["applying", "returning"])
def test_edit_left_on_the_previous_site(st, state):
    if state == "applying":
        st.fake.cached[URL] = "Кухни"
        sent(st)
    else:
        judged(st, 1000, 0, lambda: down_before_return(st))
    st.w.site.url = "https://drugoy.example"
    st.db.commit()
    seen = []
    st.wp = iw.Deps(st.wp.editor, st.wp.runner, lambda url: seen.append(url) or st.fake.head(url))
    n = len(st.fake.requests)
    step(st)
    want = ("stopped", "site_changed") if state == "applying" else ("done", "not_returned")
    assert (rows(st)[0].status, rows(st)[0].reason) == want and seen == [] and len(st.fake.requests) == n


def test_text_for_the_post_is_dropped_when_the_repository_takes_over(st, monkeypatch):
    step(st)
    answer(st)
    monkeypatch.setattr(pe, "enabled", lambda db, site_id: True)
    step(st)
    assert st.db.scalar(select(func.count()).select_from(PageImprove).where(PageImprove.wp)) == 0
    st.db.add(PageImprove(client_id=st.cid, site_id=st.site, url=URL, status="asked", file_sha="", before_title="",
                          with_description=False))
    st.db.commit()
    st.w.allow(on=False)  # это разрешение на записи: тексты для репозитория остаются
    assert rows(st)[0].status == "asked"


def test_mark_in_the_plugin_is_needed(st):
    st.db.execute(update(WpCredential).values(can_reconcile=False))
    st.db.commit()
    step(st)
    assert st.fake.requests == [] and rows(st) == []


def test_one_at_a_time_and_three_a_day(st, monkeypatch):
    for url in OTHERS:
        numbers(st, url, 900, 4, since=31)
    step(st)
    for url in (URL, *OTHERS):
        assert answer(st, url) == {"ready": 1}
    st.fake.cached[URL] = "Кухни"
    step(st)
    step(st)
    assert len(edits(st)) == 1  # сайт еще не показал первую
    st.fake.cached.clear()
    for _ in range(6):
        step(st)
    assert len(edits(st)) == pi.PER_DAY
    st.db.execute(update(SiteEdit).values(applying_at=SiteEdit.applying_at - timedelta(days=2)))
    st.db.commit()
    step(st)
    assert len(edits(st)) == 4


def test_edits_of_staff_use_the_same_day(st):
    for i in range(se.MAX_PER_DAY):
        st.w.done(url=OTHERS[0], value="Заголовок номер %d для кухни" % i)
    step(st)
    answer(st)
    step(st)
    assert not any(e.auto for e in edits(st))


def test_failed_write_pauses_the_site_for_a_week(st):
    numbers(st, OTHERS[0], 900, 4, since=31)
    step(st)
    answer(st, OTHERS[0])
    st.fake.fail_update = 500
    answer(st)
    step(st)
    step(st)
    for _ in range(3):
        step(st)
    assert (rows(st)[0].status, rows(st)[0].reason) == ("stopped", edits(st)[0].error) and len(edits(st)) == 1
    st.fake.fail_update = None
    ago(st, 8)
    for url in (URL, OTHERS[0]):
        numbers(st, url, 900, 4, since=31)
    step(st)
    assert len(edits(st)) == 2


def test_lost_answer_is_checked_on_the_site(st):
    st.fake.fail_one_after = 500
    edit = sent(st)
    assert edit.status == "unknown"
    st.fake.fail_one_after = None
    step(st)
    step(st)
    assert rows(st)[0].status == "watching" and edits(st)[0].status == "verified"


def test_unknown_result_is_not_checked_forever(st):
    st.fake.fail_one_after = 500
    sent(st)
    step(st)
    assert rows(st)[0].status == "applying"
    ago(st, 3)
    step(st)
    assert (rows(st)[0].status, rows(st)[0].reason) == ("stopped", "unknown")


def test_action_cut_by_a_restart_is_checked(st):
    edit = sent(st)
    st.db.execute(update(SiteEdit).values(status="applying", updated_at=now() - timedelta(hours=1)))
    st.db.commit()
    step(st)
    step(st)
    assert edits(st)[0].status == "verified" and rows(st)[0].status == "watching" and edit.auto


def test_numbers_are_erased_with_google(st):
    sent(st)
    step(st)
    page_watch_gate.forget(st.db, st.cid)
    st.db.commit()
    assert rows(st)[0].base is None
    ago(st, 40)
    step(st)
    assert rows(st)[0].reason == "numbers_erased" and st.w.post["title"]["raw"] == NEW


def test_stopped_service_reads_nothing(st, monkeypatch):
    monkeypatch.setattr(se.service_hold, "service_hold", lambda db, cid: "deletion_request")
    step(st)
    assert st.fake.requests == [] and rows(st) == []


def test_two_projects_do_not_mix(db, fake, st):
    other = World(db, fake, slug="other")
    step(st)
    assert pi.tasks(db, other.cid) == [] and pi.view(db, other.cid)["items"] == []
    task = pi.tasks(db, st.cid)[0]
    got = pi.accept(db, other.cid, [{"id": task["id"], "title": NEW, "description": None, "sensitive": False}])
    assert got == {"unknown": 1}


def neighbour(e, status="asked", status_of_edit="proposed", **kw):
    """Соседний проект с записями по тем же адресам: у него идет свое. Обход его не касается (walk)."""
    other = World(e.db, Site(), slug="sosed")
    e.db.execute(update(SiteEditSetting).where(SiteEditSetting.site_id == other.site.id).values(
        old_version=se.OLD_VERSIONS[0]))
    e.db.add(PageWatch(client_id=other.cid, enabled=True))
    for i, url in enumerate((URL, *OTHERS)):
        edit = SiteEdit(client_id=other.cid, site_id=other.site.id, post_url=url, field="title", before_value="Было",
                        after_value=NEW, before_modified="", before_sha="x", auto=True, status=status_of_edit,
                        expires_at=now() + timedelta(days=1),
                        **{"post_id": 900 + i, "applying_at": now(), "approved_at": now(), "verified_at": now(), **kw})
        e.db.add_all([edit, PageTask(client_id=other.cid, url=url, kind="title", status="in_work")])
        e.db.flush()
        e.db.add(PageImprove(client_id=other.cid, site_id=other.site.id, url=url, status=status, file_sha="",
                             before_title="Было", title=NEW, with_description=False, wp=True, page_text=BODY,
                             site_edit_id=None if status in ("asked", "ready") else edit.id,
                             reason="personal" if status == "stopped" else None,
                             ended_at=now() if status in ("stopped", "done") else None,
                             result="worse" if status == "done" else None))
    e.db.commit()
    return other


def state(e, other):
    e.db.rollback()
    e.db.expire_all()
    return [[tuple(getattr(r, c.name) for c in m.__table__.columns)
             for r in e.db.scalars(select(m).where(m.client_id == other.cid).order_by(*m.__table__.primary_key))]
            for m in (PageImprove, SiteEdit, PageTask, SiteEditSetting, SiteEditEvent)]


def walk(e):
    """Обход одного проекта."""
    e.db.rollback()
    e.db.execute(update(PageImprove).where(PageImprove.client_id == e.cid).values(next_at=None))
    # обходы редкие
    e.db.execute(update(SiteEditEvent).where(SiteEditEvent.outcome == "sent").values(at=SiteEditEvent.at - se.SETTLE))
    e.db.commit()
    pi.one_site(e.db, e.cid, wp=e.wp)
    e.db.rollback()
    e.db.expire_all()


def own(e):
    """Записи нашего проекта: статус правки, строка, пункт очереди."""
    e.db.rollback()
    e.db.expire_all()
    edit = e.db.scalar(select(SiteEdit).where(SiteEdit.client_id == e.cid))
    row = e.db.scalar(select(PageImprove).where(PageImprove.client_id == e.cid, PageImprove.url == URL))
    task = e.db.scalar(select(PageTask.status).where(PageTask.client_id == e.cid, PageTask.url == URL))
    return edit and edit.status, row.status, task


@pytest.mark.parametrize("status", ["asked", "ready", "applying", "watching", "returning", "stopped", "done"])
def test_neighbour_with_the_same_addresses_changes_nothing(st, status):
    """Правки, паузы, пределы и очередь соседа не видны нашему проекту, а наш обход не трогает его строки."""
    other = neighbour(st, status)
    if status == "applying":  # у соседа на сайте идет действие
        st.db.execute(update(SiteEdit).where(SiteEdit.site_id == other.site.id, SiteEdit.post_url == URL)
                      .values(status="applying"))
        st.db.commit()
    was = state(st, other)
    walk(st)
    assert own(st) == (None, "asked", None)
    assert (se.old_enabled(st.db, st.site), iw.touched(st.db, st.site, now() - timedelta(days=9))) == (True, set())
    assert answer(st) == {"ready": 1}
    walk(st)
    assert own(st) == ("verified", "applying", "in_work")
    assert pi.view(st.db, st.cid)["counts"]["total"] == 0  # правка в пути еще не считается
    walk(st)
    assert own(st) == ("verified", "watching", "done")
    seen = pi.view(st.db, st.cid)
    assert (seen["counts"]["total"], seen["personal"], seen["preparing"], len(seen["items"])) == (1, 0, len(OTHERS), 1)
    st.w.allow(on=False)  # снятое у нас разрешение задания соседа не удаляет
    assert pi.view(st.db, st.cid)["preparing"] == 0 and state(st, other) == was


def test_failed_edit_leaves_the_queue_of_the_neighbour(st):
    """Правка не дошла: в очередь возвращается наш пункт, а не пункт соседа и не то, что взял в работу человек."""
    other = neighbour(st)
    person_took = [PageTask(client_id=st.cid, url=URL, kind="links", status="in_work"),
                   PageTask(client_id=st.cid, url=OTHERS[0], kind="title", status="in_work"),
                   PageTask(client_id=st.cid, url=OTHERS[1], kind="title", status="in_work", decided_by=st.w.staff)]
    st.db.add_all(person_took)
    st.db.commit()
    was = state(st, other)
    walk(st)
    answer(st)
    st.fake.fail_update = 500
    for _ in range(3):
        walk(st)
    assert own(st)[:2] == ("failed", "stopped")
    left = set(st.db.execute(select(PageTask.url, PageTask.kind).where(PageTask.client_id == st.cid)))
    assert left == {(URL, "links"), (OTHERS[0], "title"), (OTHERS[1], "title")} and state(st, other) == was


def test_site_error_does_not_delay_the_neighbour(st):
    other = neighbour(st, "ready")
    was = state(st, other)
    walk(st)
    answer(st)
    st.fake.plugin = 404
    walk(st)
    row = st.db.scalar(select(PageImprove).where(PageImprove.client_id == st.cid, PageImprove.url == URL))
    assert (row.status, row.next_at is not None) == ("ready", True) and state(st, other) == was


def test_task_taken_by_a_person_stays_theirs(st):
    """Человек сам взял страницу в работу: сорванная правка отметку не снимает, вышедшая чужих пунктов не закрывает."""
    row = PageImprove(client_id=st.cid, site_id=st.site, url=URL, status="applying", title=NEW, wp=True)
    st.db.add_all([PageTask(client_id=st.cid, url=URL, kind="title", status="in_work", decided_by=st.w.staff),
                   PageTask(client_id=st.cid, url=URL, kind="links", status="in_work"),
                   PageTask(client_id=st.cid, url=OTHERS[0], kind="title", status="dismissed")])
    st.db.commit()
    pi._reopen(st.db, row)
    iw.task_done(st.db, st.cid, OTHERS[0])
    kept = set(st.db.execute(select(PageTask.url, PageTask.kind, PageTask.status)))
    assert kept == {(URL, "title", "in_work"), (URL, "links", "in_work"), (OTHERS[0], "title", "dismissed")}
    iw.task_done(st.db, st.cid, URL)
    kept = set(st.db.execute(select(PageTask.url, PageTask.kind, PageTask.status)))
    assert kept == {(URL, "title", "done"), (URL, "links", "in_work"), (OTHERS[0], "title", "dismissed")}
    st.db.rollback()


def test_offer_left_by_a_cut_sweep_is_ours_to_withdraw(st, monkeypatch):
    """Обход оборвался между предложением и согласием: снимаем свое предложение, соседское остается."""
    other = neighbour(st, "ready")
    was = state(st, other)
    walk(st)
    answer(st)
    monkeypatch.setattr(iw, "approve", lambda *a: None)
    walk(st)
    assert own(st)[:2] == ("proposed", "applying")
    monkeypatch.undo()
    monkeypatch.setattr(pi, "_paused", lambda *a: True)
    walk(st)
    assert own(st)[:2] == ("rejected", "ready") and state(st, other) == was


def test_permission_of_the_neighbour_is_not_ours(st):
    other = World(st.db, Site(), slug="bez", on=False)
    assert (se.old_enabled(st.db, st.site), se.old_enabled(st.db, other.site.id)) == (True, False)


@pytest.mark.parametrize("status", se.ACTIVE_STATES)
def test_edit_in_progress_is_waited_for(st, status):
    """Запись на сайт еще идет: правку не хороним и вторую не ставим."""
    edit = sent(st)
    st.db.execute(update(SiteEdit).where(SiteEdit.id == edit.id).values(status=status, updated_at=now()))
    st.db.commit()
    step(st)
    assert (edits(st)[0].status, rows(st)[0].status, len(edits(st))) == (status, "applying", 1)


def test_old_title_put_back_by_a_person_before_we_saw_ours(st):
    """Причина rolled_back, даже если на сайте прежнее уже стояло: такую запись больше не трогаем."""
    edit = sent(st)
    st.db.execute(update(SiteEdit).where(SiteEdit.id == edit.id).values(status="rolled_back", error="already"))
    st.db.commit()
    step(st)
    assert (rows(st)[0].status, rows(st)[0].reason) == ("stopped", "rolled_back")


def test_return_is_repeated_once_an_hour(st):
    judged(st, 1000, 0, lambda: down_before_return(st))
    step(st)
    n = len(st.fake.requests)
    assert rows(st)[0].status == "returning" and rows(st)[0].next_at > now()
    pi.sweep_once(wp=st.wp)
    assert len(st.fake.requests) == n and rows(st)[0].status == "returning"


def test_three_edits_of_staff_leave_room_for_ours(st):
    """Свой предел в сутки меньше общего: в него идут только правки без человека."""
    for i in range(pi.PER_DAY):
        st.w.done(url=OTHERS[0], value="Заголовок номер %d для кухни" % i)
    assert not iw.busy(st.db, st.site, pi.PER_DAY)
    st.db.execute(update(SiteEdit).values(auto=True))
    assert iw.busy(st.db, st.site, pi.PER_DAY)


def test_failed_edit_is_not_one_that_reached_the_site(st):
    """Вышедшей считается сверенная правка без человека: по ней решают, когда страницу можно менять снова."""
    st.w.done(url=OTHERS[0], value="Кухни на заказ: рука человека")
    sent(st)
    edit = next(e for e in edits(st) if e.auto)
    assert iw.edited(st.db, st.site) == [(edit.id, False)]
    st.db.execute(update(SiteEdit).values(verified_at=None, status="failed"))
    assert iw.edited(st.db, st.site) == []


def test_pause_is_seen_behind_many_edits_in_wait(st):
    """Правок в ожидании чисел много, а сорванная одна: пауза все равно есть."""
    edit = sent(st)
    st.db.execute(delete(PageImprove))
    for i in range(25):
        st.db.add(PageImprove(client_id=st.cid, site_id=st.site, url=SITE + "/n%d/" % i, status="watching", title=NEW,
                              wp=True, site_edit_id=edit.id, file_sha="", before_title="", with_description=False))
    st.db.flush()
    assert not pi._paused(st.db, st.site, True)
    st.db.add(PageImprove(client_id=st.cid, site_id=st.site, url=URL, status="stopped", title=NEW, wp=True, file_sha="",
                          before_title="", with_description=False, site_edit_id=edit.id, ended_at=now()))
    st.db.flush()
    assert pi._paused(st.db, st.site, True)


def test_publication_of_another_channel_is_not_ours(st):
    """Номер записи совпал с номером сообщения в другом канале или у соседа: записью Echo AI это ее не делает."""
    post, row = published(st)
    mark = SimpleNamespace(post_id=post["id"], has_marker=True, type="post", status="publish", link=post["link"])
    assert se._own_pub(st.db, st.cid, mark).id == row.id
    for change in ({"external_id": str(post["id"] + 1)}, {"url": None}):
        was = {k: getattr(row, k) for k in change}
        for k, v in change.items():
            setattr(row, k, v)
        st.db.flush()
        assert refused(lambda: se._own_pub(st.db, st.cid, mark)) == "not_ours"
        for k, v in was.items():
            setattr(row, k, v)
    st.db.flush()
    other = World(st.db, st.fake, slug="other")
    assert refused(lambda: se._own_pub(st.db, other.cid, mark)) == "not_ours"
    row.external_id = str(post["id"] + 1)
    post_in_tg = make_published(st.db, st.db.get(Client, st.cid), "Анонс", now(), url=post["link"], channel="tg")
    st.db.scalar(select(Publication).where(Publication.article_id == post_in_tg.id)).external_id = str(post["id"])
    st.db.flush()
    assert refused(lambda: se._own_pub(st.db, st.cid, mark)) == "not_ours"


def test_repository_path_is_stronger_when_both_are_allowed(st, monkeypatch):
    monkeypatch.setattr(pe, "enabled", lambda db, site_id: True)
    assert not pi._by_wp(st.db, st.w.site)
    assert PLAIN not in str(pi.view(st.db, st.cid))
