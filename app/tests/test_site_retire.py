"""Старая статья WordPress уходит с сайта (Issue #1590, этапы 5 и 6): ее адрес ведет на другую статью или запись в корзине.
Разрешения, предпросмотр, согласие, запись, проверка глазами посетителя, возврат.

Сайт поддельный, база настоящая. Код плагина (retire.php) и весь путь на настоящем WordPress проверяет
test_wp_stand_setup_live.py; общие правила правки старых записей: test_site_edit_old.py."""
import json
from datetime import timedelta
from urllib.parse import urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from notify_support import restore_hold
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from test_publisher import SECRET
from test_publishing_wordpress import resolve_public
from test_site_edit import PLAIN, SITE, actions, later, refused
from test_site_edit_link import LinkSite, sha, trial
from test_site_edit_old import NEW, World

from echo_api import echo_results, improve_wp, page_merge, site_probe
from echo_api import site_edit as se
from echo_api import site_retire as sr
from echo_api import wp_credentials as wpc
from echo_api import yandex_oauth as y
from echo_api.main import app
from echo_api.models import AppUser, PageImprove, SiteEdit, SiteEditSetting, WpCredential, now
from echo_api.publishing.page_links import page_id
from echo_api.publishing.wordpress import EditError, WordPressAdapter

STRONG = SITE + "/kak-vybrat/"
WEAK = "<h2>С чего начать</h2>\n<p>Кухня это мебель, которую выбирают один раз на много лет вперед.</p>\n<h2>Цена</h2>\n<p>Цена зависит от размера.</p>"
TRASHED = ("trash", "Статья в корзине WordPress, ее адрес отвечает ошибкой")


class RetireSite(LinkSite):
    """Плагин 1.9.0 (retire.php) и то, что видит посетитель."""

    def __init__(self):
        super().__init__()
        self.pages = []
        self.moved, self.bin = {}, {}  # номер статьи => номер цели; номер статьи => прежний slug
        self.retire_code = None   # ответ маршрута вместо обычного
        self.before_put = None    # что сделать на сайте прямо перед записью
        self.put_mode = None      # lost: сделал и не ответил; nothing: не сделал и не ответил; mangle: испортил статью
        self.has_trash = self.free = True
        self.cached = {}          # адрес => ответ посетителю вместо настоящего (кеш, чужой плагин)
        self.head = ""            # <head> открытых страниц
        self.puts, self.visits = [], []

    def one(self, number):
        return next(p for p in self.posts if p["id"] == number)

    def goal(self, to):
        found = [p for p in self.posts if p["id"] == to and p["status"] == "publish" and to not in self.moved]
        return found[0]["link"] if found else next((p["link"] for p in self.pages if p["id"] == to), "")

    def state(self, post, to):
        return {"plugin": "echo-ai-connect", "post": post["id"], "status": post["status"], "content_sha256": sha(post["content"]["raw"]),
                "to": self.moved.get(post["id"], 0), "goal": self.goal(to), "incoming": list(self.moved.values()).count(post["id"]),
                "trash": self.has_trash, "free": post["status"] != "trash" or self.free}

    def __call__(self, request):
        path = request.url.path
        if "/echo-ai-connect/v1/retire/" not in path:
            return super().__call__(request)
        self.requests.append(request)
        if request.method == "POST" and self.before_put:
            act, self.before_put = self.before_put, None
            act()
        if self.retire_code:
            return httpx.Response(self.retire_code, json={"code": "x"})
        post = self.one(int(path.rsplit("/", 1)[-1]))
        if request.method == "GET":
            return httpx.Response(200, json=self.state(post, int(request.url.params.get("to", 0))))
        ask, me = json.loads(request.content), post["id"]
        self.puts.append(ask)
        if self.put_mode == "nothing":
            raise httpx.ReadTimeout("не дошло")
        if not ask["undo"] and (ask["content"] != sha(post["content"]["raw"]) or post["status"] != "publish" or me in self.moved):
            return httpx.Response(409, json={"code": "echo_ai_connect_changed"})
        if ask["do"] == "move":
            if ask["undo"] and self.moved.get(me) != ask["to"]:
                return httpx.Response(409, json={"code": "echo_ai_connect_changed"})
            if ask["undo"]:
                del self.moved[me]
            else:
                self.moved[me] = ask["to"]
        elif ask["undo"]:
            post["status"], post["slug"] = "publish", self.bin.pop(me)
        else:
            self.bin[me], post["status"], post["slug"] = post["slug"], "trash", post["slug"] + "__trashed"
        if self.put_mode == "mangle":
            post["content"], self.put_mode = {"raw": "<p>Плагин оптимизации</p>"}, None
        if self.put_mode == "lost":
            raise httpx.ReadTimeout("ответ потерян")
        return httpx.Response(200, json=self.state(post, ask.get("to", 0)))

    def visit(self, url):
        """Ответ посетителю: код и заголовки."""
        if url in self.cached:
            return self.cached[url]
        post = next((p for p in [*self.posts, *self.pages] if urlsplit(p["link"]).path == urlsplit(url).path and p.get("status") != "trash"), None)
        if post is None:
            return 404, ()
        to = self.goal(self.moved[post["id"]]) if post["id"] in self.moved else ""
        return (301, (("location", to),)) if to else (200, ())


class Visitor:
    def __init__(self, fake):
        self.fake = fake

    def get(self, url, limit, follow=True):
        self.fake.visits.append(url)
        code, headers = self.fake.visit(url)
        if code is None:
            raise site_probe.ProbeError("network")
        return site_probe.Response(url, code, list(headers), ("<head>%s</head><p>Статья</p>" % self.fake.head).encode(), False, [], 1)


def editor_for(fake):
    def factory(creds):
        return WordPressAdapter(creds, marker_secret=SECRET, transport=httpx.MockTransport(fake), resolver=resolve_public)
    return se.Editor(factory, lambda hosts: Visitor(fake))


class RetireWorld(World):
    """Клиент, у которого отметку поставили с плагином 1.9.0, слабая и сильная статьи."""

    def __init__(self, db, fake, **kw):
        super().__init__(db, fake, **kw)
        self.post["content"] = {"raw": WEAK}
        self.strong = next((p for p in fake.posts if p["link"] == STRONG), None) or fake.add_old("kak-vybrat", title="Как выбрать &amp; купить")

    def connect(self, username="echo-ai", tick=True, **kw):
        return wpc.save(self.db, self.cid, None, SITE, username, PLAIN, wpc.CheckResult(None, can_reconcile=True, can_retire=tick))

    def propose(self, url=None, field="merge", value=None):
        value = value if value is not None else STRONG if field == "merge" else "" if field == "trash" else NEW
        return se.propose(self.db, client_id=self.cid, site=self.site, user_id=self.staff, url=url or self.url,
                          field=field, value=value, editor=editor_for(self.fake))

    def act(self, fn, edit, user=None, staff=True, runner=None, **kw):
        if fn is not se.reject:
            kw.update(editor=editor_for(self.fake), runner=runner or se.InlineRunner())
        if fn is se.approve:
            kw = {"sha": edit.before_sha, "confirm": edit.field == "trash", **kw}
        fn(self.db, client_id=self.cid, site=self.site, user_id=user or self.staff, edit_id=edit.id, staff=staff, **kw)
        return self.fresh(edit)


@pytest.fixture(autouse=True)
def only_the_text_decides(monkeypatch):
    monkeypatch.setattr(se, "_old_by_access", lambda db, site_id: False)


@pytest.fixture
def fake():
    return RetireSite()


@pytest.fixture
def w(db, fake):
    return RetireWorld(db, fake)


def gone(w, field="merge"):
    """Статья ушла."""
    post = w.fake.one(w.post["id"])
    return w.fake.moved == {post["id"]: w.strong["id"]} if field == "merge" else post["status"] == "trash"


def here(w):
    return w.fake.moved == {} and w.fake.one(w.post["id"])["status"] == "publish"


def body(w):
    return {k: v for k, v in w.post.items() if k != "modified_gmt"}


FIELDS = pytest.mark.parametrize("field", ["merge", "trash"])


# ---------- путь целиком ----------

def test_weak_article_leads_to_the_strong_one_and_comes_back(db, w):
    was = body(w)
    edit = w.propose()
    assert (edit.before_value, edit.after_value) == ("Статья «Кухни», слов: 19", "Адрес ведет на «Как выбрать & купить»") and here(w)
    assert w.view()["edits"][0]["retire"] == {"url": STRONG, "title": "Как выбрать & купить", "words": 19,
                                              "headings": ["С чего начать", "Цена"], "linked": None, "visits": None}
    edit = w.act(se.approve, edit)
    assert (edit.status, edit.error) == ("verified", None) and gone(w) and body(w) == was and edit.verified_at is not None
    assert w.fake.puts == [{"do": "move", "undo": False, "to": w.strong["id"], "content": sha(WEAK)}] and w.fake.writes == []
    assert sr.pairs(db, w.site.id) == ({page_id(w.url)}, {page_id(STRONG)})
    assert page_merge.leaving(db, w.site.id) == {page_id(w.url), page_id(STRONG)} and page_merge.missing(db, w.site.id) == {page_id(w.url)}
    edit = w.act(se.start_rollback, edit)
    assert (edit.status, edit.error) == ("rolled_back", None) and here(w) and body(w) == was
    assert page_merge.leaving(db, w.site.id) == set() and page_merge.missing(db, w.site.id) == set()


def test_trash_needs_its_own_yes_and_gives_the_article_back(db, w):
    was = body(w)
    edit = w.propose(field="trash")
    assert edit.after_value == TRASHED[1] and edit.retire["to"] == 0 and edit.retire["url"] == ""
    for answer in (False, None, 1, "true"):
        assert refused(w.act, se.approve, edit, confirm=answer) == "confirm_needed"
    assert here(w) and w.fake.puts == [] and w.fresh(edit).status == "proposed"
    edit = w.act(se.approve, edit)
    assert (edit.status, edit.error) == ("verified", None) and gone(w, "trash")
    assert sr.pairs(db, w.site.id) == ({page_id(w.url)}, set())
    edit = w.act(se.start_rollback, edit)
    assert (edit.status, edit.error) == ("rolled_back", None) and here(w) and body(w) == was
    assert [(p["do"], p["undo"]) for p in w.fake.puts] == [("trash", False), ("trash", True)]
    assert actions(db, edit)[-2:] == [("rollback_write", "sent"), ("rollback", "ok")]


def test_page_can_be_the_strong_one_and_nothing_is_asked_between_the_check_and_the_write(w):
    w.fake.pages = [{"id": 501, "link": SITE + "/kuhni/", "slug": "kuhni", "title": {"rendered": "Кухни на заказ"}}]
    edit = w.propose(value=SITE + "/kuhni/?utm_source=x#cena")
    assert edit.retire["to"] == 501 and edit.retire["url"] == SITE + "/kuhni/"
    w.fake.requests.clear()
    assert w.act(se.approve, edit).status == "verified" and w.fake.moved == {w.post["id"]: 501}
    assert [(r.method, r.url.path.rsplit("/", 2)[-2]) for r in w.fake.requests] == [
        ("GET", "retire"), ("GET", "posts"), ("POST", "retire"), ("GET", "retire"), ("GET", "posts")]


def test_client_is_not_told_that_the_article_that_left_was_improved(db, w):
    w.done(url=STRONG, field="title", value=NEW)
    w.done(field="merge")
    span = (now().date() - timedelta(days=1), now().date() + timedelta(days=1))
    assert echo_results._improved(db, w.cid, w.site, span)["total"] == 1
    items, total = echo_results._done(db, w.cid, w.site, {}, span)
    assert sorted(i["field"] for i in items) == ["merge", "title"] and total == 2


# ---------- разрешение ----------

@FIELDS
def test_without_the_new_permission_the_site_is_not_asked(db, fake, field):
    """Прежние разрешения этим действиям не расширяются: ни текст в кабинете, ни отметка плагина."""
    w = RetireWorld(db, fake)
    row = db.get(SiteEditSetting, w.site.id)

    def code():
        fake.requests.clear()
        got = refused(w.propose, field=field)
        assert fake.requests == [] and fake.visits == [] and w.view()["old"]["retire"] == got
        return got
    for version in ("2026-12-24.2", "2026-12-24.3", "2026-12-29.1"):
        row.old_version = version
        db.commit()
        assert code() == "retire_permission" and w.view()["old"]["current"] is False
    assert w.view()["old"]["text"] is True  # прежнее разрешение действует как было
    w.allow()
    assert w.view()["old"] | {"version": 0} == {"open": True, "enabled": True, "allowed": True, "auto": True, "text": True,
                                                "retire": None, "current": True, "version": 0}
    db.execute(update(WpCredential).values(can_retire=False))
    db.commit()
    assert code() == "retire_tick" and w.propose(field="title").status == "proposed"
    w.allow(False)
    assert code() == "permission_off"


def test_the_tick_alone_is_enough_when_nobody_decided_in_the_cabinet(db, fake, monkeypatch):
    monkeypatch.setattr(se, "_old_by_access", lambda db, site_id: True)
    w = RetireWorld(db, fake, on=False)
    assert w.view()["old"]["retire"] is None and w.propose().status == "proposed"


@pytest.mark.parametrize("off", ["text", "tick"])
def test_permission_taken_back_before_the_yes(db, w, off):
    edit = w.propose()
    if off == "text":
        db.get(SiteEditSetting, w.site.id).old_version = "2026-12-29.1"
    else:
        db.execute(update(WpCredential).values(can_retire=False))
    db.commit()
    assert refused(w.act, se.approve, edit) == "permission_off" and here(w)


def test_owner_has_no_such_action_for_our_posts(db, w):
    for field in se.RETIRE:
        assert refused(se.propose, db, client_id=w.cid, site=w.site, user_id=w.owner, publication_id=w.cid, field=field, value=STRONG,
                       editor=None) == "bad_value"


def test_owner_sees_the_finished_action_without_the_visits_and_returns_it(db, w):
    edit = w.propose()
    assert w.view(staff=False)["edits"] == []
    edit.retire = {**edit.retire, "visits": 7}
    db.commit()
    w.act(se.approve, edit)
    seen = w.view(staff=False)["edits"][0]
    assert (seen["field"], seen["retire"]["visits"], w.view()["edits"][0]["retire"]["visits"]) == ("merge", None, 7)
    assert w.act(se.start_rollback, edit, user=w.owner, staff=False).status == "rolled_back" and here(w)


# ---------- что нельзя убирать и куда нельзя вести ----------

def test_where_the_address_may_not_lead(w):
    for value, code in (("https://other.example/x/", "target_foreign"), (SITE, "target_home"), (SITE + "/net/", "target_not_found"),
                        (w.url, "same_page"), (w.url + "#b", "same_page"), (" ", "bad_target")):
        assert refused(w.propose, value=value) == code, value
    w.strong["status"] = "draft"
    assert refused(w.propose) == "target_not_found" and w.fake.puts == []


def test_strong_page_the_plugin_will_not_lead_to(w):
    w.fake.pages = [{"id": 501, "link": SITE + "/kuhni/", "slug": "kuhni", "title": {"rendered": "Кухни"}, "content": {"protected": True}}]
    assert refused(w.propose, value=SITE + "/kuhni/") == "target_protected"
    w.fake.goal = lambda to: ""
    assert refused(w.propose) == "target_not_found"


@pytest.mark.parametrize("answer,head,code", [
    ((None, ()), "", "target_not_ready"), ((503, ()), "", "target_not_ready"), ((404, ()), "", "target_closed"),
    (None, '<link rel="canonical" href="https://client.example/drugaya/">', "target_closed"),
    (None, '<meta name="robots" content="noindex">', "target_noindex"), (None, '<meta name="robots" content="none">', "target_noindex"),
    ((200, (("x-robots-tag", "noindex"),)), "", "target_noindex")])
def test_strong_page_closed_for_readers_or_search(w, answer, head, code):
    ready = w.propose()

    def spoil():
        w.fake.head = head
        if answer:
            w.fake.cached[STRONG] = answer
    spoil()
    assert refused(w.propose) == code
    edit = w.act(se.approve, ready)  # согласие ждало, а страницу закрыли
    assert (edit.status, edit.error) == ("failed", code) and here(w) and w.fake.puts == []


def test_no_chains_and_no_edits_of_the_one_that_left(db, w):
    third = w.fake.add_old("tretya")
    w.done(field="merge")
    assert refused(w.propose, url=STRONG, field="merge", value=third["link"]) == "is_target"
    assert refused(w.propose, url=STRONG, field="trash") == "is_target"
    assert refused(w.propose, url=third["link"], value=w.url) == "target_retired"
    for field in ("title", "merge", "trash"):
        assert refused(w.propose, field=field) == "retired"
    assert refused(w.propose, url=third["link"], field="link", value=w.url) == "target_retired"


@pytest.mark.parametrize("field", ["merge", "trash"])
def test_what_waited_for_consent_does_not_point_at_the_one_that_left(w, field):
    """Ссылку предложили, пока статья была на месте, а согласовали, когда ее уже убрали."""
    third = w.fake.add_old("tretya", content="<p>Читайте статью об этом на сайте.</p>")
    link = w.propose(url=third["link"], field="merge", value=w.url)
    title = w.propose(field="title")
    left = w.done(field=field)
    puts = len(w.fake.puts)
    with pytest.raises(se.Refused) as e:
        w.act(se.approve, link)
    assert e.value.code == "target_retired" and w.fresh(link).status == "proposed" and len(w.fake.puts) == puts
    if field == "merge":
        with pytest.raises(se.Refused) as e:
            w.act(se.approve, title)
        assert e.value.code == "retired" and len(w.fake.puts) == puts
    w.act(se.start_rollback, left)
    assert w.act(se.approve, link).status == "verified"  # статья вернулась: предложение снова годится


def test_article_the_owner_took_out_of_the_trash_may_be_linked_again(w):
    """У нас она числится в корзине, а на сайте снова открыта: новому предложению это не помеха."""
    third = w.fake.add_old("tretya", content="<p>Читайте статью об этом на сайте.</p>")
    w.done(field="trash")
    w.post.update(status="publish", slug=w.fake.bin.pop(w.post["id"]))
    link = w.propose(url=third["link"], field="link", value=w.url)
    assert w.act(se.approve, link).status == "verified"


def test_article_that_may_have_left_is_not_edited(w):
    title = w.propose(field="title")
    w.fake.cached[w.url] = (200, ())
    assert w.act(se.approve, w.propose()).status == "unknown"
    assert refused(w.propose, field="title") == "retired" and refused(w.act, se.approve, title) == "retired"


def test_permission_taken_back_while_we_read_the_site(w, monkeypatch):
    facts = sr._facts

    def off(db, *a):
        db.execute(update(SiteEditSetting).values(old_version=None))
        db.commit()
        return facts(db, *a)
    monkeypatch.setattr(sr, "_facts", off)
    assert refused(w.propose) in ("permission_off", "retire_permission") and w.view()["edits"] == []


def test_article_moved_without_us_is_not_touched(w):
    """В нашей базе следа нет (восстановили из копии), а на сайте адрес уже ведет."""
    w.fake.moved = {w.post["id"]: w.strong["id"]}
    assert refused(w.propose) == "retired" and refused(w.propose, field="trash") == "retired"


@pytest.mark.parametrize("change,field,code", [
    ({"retire_code": 404}, "merge", "retire_plugin_old"), ({"retire_code": 403}, "trash", "retire_plugin_old"),
    ({"has_trash": False}, "trash", "no_trash"), ({"retire_code": 500}, "trash", "site_error")])
def test_plugin_that_cannot_do_it(w, change, field, code):
    ready = w.propose(field=field)
    for name, value in change.items():
        setattr(w.fake, name, value)
    assert refused(w.propose, field=field) == code
    edit = w.act(se.approve, ready)
    assert (edit.status, edit.error) == ("failed", "read_server" if code == "site_error" else code) and here(w) and w.fake.puts == []


def test_text_that_changes_while_we_read_is_not_offered(w):
    real = RetireSite.state
    w.fake.state = lambda post, to: {**real(w.fake, post, to), "content_sha256": "0" * 64}
    assert refused(w.propose) == "text_unclear" and w.fake.puts == []


def test_site_without_a_trash_can_still_merge(w):
    w.fake.has_trash = False
    assert w.done(field="merge").field == "merge"


@pytest.mark.parametrize("which", ["weak", "strong"])
def test_running_trial_keeps_its_pages(db, w, which):
    edit = w.propose()
    row = trial(db, w, w.url if which == "weak" else STRONG)
    assert refused(w.propose) == "trial_control" and refused(w.act, se.approve, edit) == "trial_control"
    row.pages = [{**row.pages[0], "arm": "test"}]  # на эту страницу ссылки ставили: править можно, убирать нельзя
    db.commit()
    assert refused(w.propose) == "trial_running"
    if which == "strong":
        assert w.propose(field="trash").status == "proposed"
    edit = w.act(se.approve, edit)
    assert (edit.status, edit.error) == ("failed", "trial_running") and here(w) and w.fake.puts == []


# ---------- запись и проверка ----------

@FIELDS
@pytest.mark.parametrize("when", ["before", "right_before"])
def test_article_changed_by_the_client_stays(w, field, when):
    edit = w.propose(field=field)

    def change():
        w.fake.edit_by_client(w.post, content=WEAK + "<p>Дописали.</p>")
    if when == "before":
        change()
    else:
        w.fake.before_put = change
    edit = w.act(se.approve, edit)
    assert (edit.status, edit.error) == ("stale", "changed_on_site") and here(w)


@FIELDS
def test_lost_answer_is_settled_by_reading(w, field):
    w.fake.put_mode = "lost"
    edit = w.act(se.approve, w.propose(field=field))
    assert (edit.status, edit.error) == ("verified", "reply_lost") and gone(w, field)


@FIELDS
def test_request_that_did_not_arrive_waits_for_the_late_one(db, w, field):
    w.fake.put_mode = "nothing"
    edit = w.act(se.approve, w.propose(field=field))
    assert (edit.status, edit.error) == ("unknown", "reply_unconfirmed") and here(w)
    assert w.act(se.start_check, edit).error == "too_early"
    later(db)
    edit = w.act(se.start_check, edit)
    assert (edit.status, edit.error) == ("failed", "not_applied") and here(w)


@pytest.mark.parametrize("code,status,error", [(409, "stale", "changed_on_site"), (422, "failed", "write_refused"), (500, "unknown", "reply_error")])
def test_refusal_of_the_plugin(w, code, status, error):
    edit = w.propose()

    class Refusing(RetireSite):
        def __call__(self, request):
            return httpx.Response(code, json={"code": "x"}) if request.method == "POST" else super().__call__(request)
    w.fake.__class__ = Refusing
    edit = w.act(se.approve, edit)
    assert (edit.status, edit.error) == (status, error) and here(w)


@FIELDS
def test_old_page_in_the_cache_waits_and_then_everything_returns(db, w, field):
    w.fake.cached[w.url] = (200, ())
    edit = w.act(se.approve, w.propose(field=field))
    assert (edit.status, edit.error) == ("unknown", "live_wait") and gone(w, field)
    assert w.act(se.start_check, edit).error == "live_wait" and gone(w, field)
    later(db)
    edit = w.act(se.start_check, edit)
    assert (edit.status, edit.error) == ("failed", "not_seen") and here(w) and edit.rolled_back_at is not None


@FIELDS
@pytest.mark.parametrize("answer", [(403, ()), (503, ()), (None, ())])
def test_site_that_stopped_answering_the_visitor_gets_everything_back(db, w, field, answer):
    """Иначе статья осталась бы убранной без кнопки возврата: он есть только у проверенной правки."""
    edit = w.propose(field=field)
    w.fake.before_put = lambda: w.fake.cached.update({w.url: answer})
    edit = w.act(se.approve, edit)
    assert (edit.status, edit.error) == ("unknown", "live_wait") and gone(w, field)
    later(db)
    edit = w.act(se.start_check, edit)
    assert (edit.status, edit.error) == ("failed", "not_checked") and here(w)


@FIELDS
@pytest.mark.parametrize("answer,code", [((403, ()), "page_not_ready"), ((None, ()), "page_not_ready"), ((404, ()), "page_not_shown"),
                                         ((301, (("location", SITE + "/drugoe/"),)), "page_not_shown")])
def test_article_the_visitor_cannot_open_now_is_left_alone(w, field, answer, code):
    ready = w.propose(field=field)
    w.fake.cached[w.url] = answer
    assert refused(w.propose, field=field) == code
    edit = w.act(se.approve, ready)
    assert (edit.status, edit.error) == ("failed", code) and here(w) and w.fake.puts == []


@FIELDS
def test_plugin_said_done_but_the_reading_is_from_a_cache(db, w, field):
    edit, real = w.propose(field=field), RetireSite.state
    old = real(w.fake, w.post, w.strong["id"])

    class Cached(RetireSite):
        def __call__(self, request):
            answer = super().__call__(request)
            return httpx.Response(200, json=old) if "/retire/" in request.url.path and request.method == "GET" else answer
    w.fake.__class__ = Cached
    edit = w.act(se.approve, edit)
    assert (edit.status, edit.error) == ("unknown", "read_stale") and gone(w, field)
    assert sr.pairs(db, w.site.id)[0] == {page_id(w.url)}
    w.fake.__class__ = RetireSite
    assert w.act(se.start_check, edit).status == "verified" and w.act(se.start_rollback, edit).status == "rolled_back"


@FIELDS
def test_cache_that_renewed_itself_makes_it_done(db, w, field):
    w.fake.cached[w.url] = (200, ())
    edit = w.act(se.approve, w.propose(field=field))
    w.fake.cached.clear()
    assert w.act(se.start_check, edit).status == "verified" and gone(w, field)


@pytest.mark.parametrize("answer,code", [
    ((302, (("location", STRONG),)), None), ((301, (("location", SITE + "/drugoe/"),)), None), ((410, ()), None),
    ((200, ()), "live_wait"), ((503, ()), "live_wait"), ((None, ()), "live_wait")])
def test_trashed_article_is_gone_even_if_the_site_offers_a_similar_page(w, answer, code):
    """Похожую страницу по пропавшему адресу предлагает сам WordPress: статьи там все равно нет."""
    edit = w.propose(field="trash")
    w.fake.before_put = lambda: w.fake.cached.update({w.url: answer})
    edit = w.act(se.approve, edit)
    assert (edit.status, edit.error) == ("unknown" if code else "verified", code)


@pytest.mark.parametrize("answer", [(302, (("location", STRONG),)), (301, (("location", SITE + "/drugoe/"),)), (404, ())])
def test_redirect_must_be_permanent_and_lead_where_agreed(db, w, answer):
    edit = w.propose()
    w.fake.before_put = lambda: w.fake.cached.update({w.url: answer})
    edit = w.act(se.approve, edit)
    assert (edit.status, edit.error) == ("unknown", "live_wait")
    later(db)
    edit = w.act(se.start_check, edit)
    assert (edit.status, edit.error) == ("failed", "not_seen") and here(w)


def test_article_spoiled_on_the_way_gets_its_address_back(db, w):
    w.fake.put_mode = "mangle"
    edit = w.act(se.approve, w.propose())
    assert (edit.status, edit.error) == ("failed", "mismatch") and here(w)
    assert ("auto_rollback", "sent") in actions(db, edit) and actions(db, edit)[-1] == ("auto_rollback", "ok")


def test_auto_return_that_failed_is_not_called_done(db, w):
    edit = w.propose()
    w.fake.put_mode = "mangle"

    class Stuck(RetireSite):
        def __call__(self, request):
            if request.method == "POST" and json.loads(request.content).get("undo"):
                raise httpx.ReadTimeout("не дошло")
            return super().__call__(request)
    w.fake.__class__ = Stuck
    edit = w.act(se.approve, edit)
    assert (edit.status, edit.error) == ("unknown", "rollback_unverified") and gone(w)


def test_somebody_led_the_address_elsewhere_after_us(w):
    w.fake.put_mode = "lost"
    edit = w.propose()
    third = w.fake.add_old("tretya")
    real = RetireSite.state
    w.fake.state = lambda post, to: {**real(w.fake, post, to), "to": third["id"] if w.fake.moved else 0}
    edit = w.act(se.approve, edit)
    assert (edit.status, edit.error) == ("unknown", "diverged")


def test_database_from_a_copy_writes_nothing(db, w):
    w.fake.cached[w.url] = (200, ())
    edit = w.propose()
    w.fake.after_read = lambda: restore_hold(db)
    stopped = w.act(se.approve, edit)
    assert (stopped.status, stopped.error) == ("failed", "restore_hold") and here(w)
    restore_hold(db, None)
    edit = w.act(se.approve, w.propose())
    later(db)
    w.fake.after_read = lambda: restore_hold(db)
    edit = w.act(se.start_check, edit)
    assert (edit.status, edit.error) == ("unknown", "restore_hold") and gone(w)


# ---------- возврат ----------

@pytest.mark.parametrize("change,code", [
    ({"retire_code": 404}, "retire_gone"), ({"retire_code": 500}, "read_server"), ({"free": False}, "address_taken")])
def test_return_that_cannot_happen_says_why(w, change, code):
    edit = w.done(field="trash") if code == "address_taken" else w.done(field="merge")
    puts = len(w.fake.puts)
    for name, value in change.items():
        setattr(w.fake, name, value)
    edit = w.act(se.start_rollback, edit)
    assert (edit.status, edit.error) == ("verified", code) and len(w.fake.puts) == puts and gone(w, edit.field)


def test_address_that_leads_elsewhere_now_is_not_ours_to_change(w):
    edit = w.done(field="merge")
    w.fake.moved[w.post["id"]] = w.fake.add_old("tretya")["id"]
    edit = w.act(se.start_rollback, edit)
    assert (edit.status, edit.error) == ("verified", "changed_since") and len(w.fake.puts) == 1


@pytest.mark.parametrize("code", ["restore_hold", "permission_off"])
def test_return_is_stopped_while_it_waited(db, w, code):
    edit = w.done(field="trash")

    class Late(RetireSite):
        def __call__(self, request):
            answer = super().__call__(request)
            if "/retire/" in request.url.path and request.method == "GET":
                restore_hold(db) if code == "restore_hold" else w.allow(False)
            return answer
    w.fake.__class__ = Late
    edit = w.act(se.start_rollback, edit)
    assert (edit.status, edit.error) == ("verified", code) and gone(w, "trash") and len(w.fake.puts) == 1


@FIELDS
def test_already_returned_by_the_client(w, field):
    edit = w.done(field=field)
    w.fake.moved.clear()
    w.post["status"] = "publish"
    edit = w.act(se.start_rollback, edit)
    assert (edit.status, edit.error) == ("rolled_back", "already") and w.fake.puts[-1]["undo"] is False


def test_return_works_after_the_new_text_was_refused_but_not_without_any_permission(db, w):
    """Возврат ничего нового не просит: хватает разрешения на старые записи."""
    edit = w.done(field="merge")
    db.execute(update(WpCredential).values(can_retire=False))
    db.get(SiteEditSetting, w.site.id).old_version = "2026-12-29.1"
    db.commit()
    assert w.act(se.start_rollback, edit).status == "rolled_back" and here(w)


def test_returned_article_still_in_the_cache_or_at_a_new_address(w):
    edit = w.done(field="merge")
    w.fake.cached[w.url] = (301, (("location", STRONG),))
    edit = w.act(se.start_rollback, edit)
    assert (edit.status, edit.error) == ("rolled_back", "live_late") and here(w)
    w.fake.cached.clear()
    edit = w.done(field="trash")
    w.post["link"] = w.url[:-1] + "-2/"
    edit = w.act(se.start_rollback, edit)
    assert (edit.status, edit.error) == ("rolled_back", "new_address")


@FIELDS
def test_return_with_an_unknown_end(db, w, field):
    edit = w.done(field=field)
    w.fake.put_mode = "nothing"
    edit = w.act(se.start_rollback, edit)
    assert (edit.status, edit.error) == ("unknown", "rollback_unverified")
    assert w.act(se.start_check, edit).error == "rollback_early"
    later(db)
    edit = w.act(se.start_check, edit)
    assert (edit.status, edit.error) == ("verified", None)  # не дошло: статья там, куда ее убрали, вернуть можно еще раз
    w.fake.put_mode = "lost"
    assert w.act(se.start_rollback, edit).status == "rolled_back" and here(w)


# ---------- границы ----------

def test_numbers_of_an_article_that_left_are_not_the_result_of_our_title(db, w):
    title = w.done(field="title", value=NEW)
    row = PageImprove(site_edit_id=title.id)
    assert improve_wp.replaced(db, row) is False
    since = title.applying_at
    w.done(field="merge")
    assert improve_wp.replaced(db, row) is True and improve_wp.touched(db, w.site.id, since) == {page_id(w.url), page_id(STRONG)}
    w.fake.add_old("lishnyaya")
    w.done(url=SITE + "/lishnyaya/", field="trash")
    assert page_id("") not in improve_wp.touched(db, w.site.id, since)


def test_clients_are_isolated(db, fake):
    w, other = RetireWorld(db, fake), RetireWorld(db, fake, slug="okna")
    edit = w.done(field="merge")
    assert refused(other.act, se.start_rollback, edit) == "not_found" and gone(w)
    assert other.view()["edits"] == [] and sr.pairs(db, other.site.id) == (set(), set())


def test_daily_limit_is_shared_with_other_edits(w, monkeypatch):
    edit = w.propose(field="trash")
    monkeypatch.setattr(se, "MAX_PER_DAY", 0)
    assert refused(w.act, se.approve, edit) == "daily_limit" and here(w)


@pytest.mark.parametrize("field,retire", [("merge", None), ("trash", None), ("title", {"to": 0, "url": ""})])
def test_table_keeps_the_parts_together(db, w, field, retire):
    edit = w.propose()
    with pytest.raises(IntegrityError):
        db.execute(update(SiteEdit).where(SiteEdit.id == edit.id).values(field=field, retire=retire))
    db.rollback()


@pytest.mark.parametrize("change", [{"post": 5}, {"plugin": "x"}, {"to": "7"}, {"trash": 1}, {"status": None}, {"incoming": True}, {"goal": None}])
def test_foreign_answer_is_not_taken_for_the_plugin(w, change):
    real = RetireSite.state
    w.fake.state = lambda post, to: {**real(w.fake, post, to), **change}
    assert refused(w.propose) == "site_error" and w.fake.puts == []


def test_adapter_says_whether_the_request_could_arrive(w):
    adapter = editor_for(w.fake)._factory(wpc.WordPressCredentials(SITE, "echo-ai", PLAIN))
    for mode, code, sent in (("nothing", "no_reply", True), (None, "conflict", False)):
        w.fake.put_mode = mode
        with pytest.raises(EditError) as e:
            adapter.put_retire(w.post["id"], "trash", content="0" * 64)
        assert (e.value.code, e.value.sent) == (code, sent)


def test_routes_pass_the_confirmation(web, db, gw, fake, monkeypatch):
    head = {"Origin": ORIGIN}
    monkeypatch.setitem(app.dependency_overrides, se.get_editor, lambda: editor_for(fake))
    monkeypatch.setitem(app.dependency_overrides, se.get_runner, se.InlineRunner)
    monkeypatch.setitem(app.dependency_overrides, wpc.get_checker, lambda: wpc.Checker(editor_for(fake)._factory))
    fake.caps = {**fake.caps, "edit_others_posts": True, "echo_ai_connect_retire": True}
    sign_in(web)
    assert web.put("/api/site", json={"url": "client.example", "engine": "wordpress"}, headers=head).status_code == 200
    access = {"username": "echo-ai", "app_password": PLAIN, "path": ""}
    assert web.put("/api/connections/wordpress", json=access, headers=head).json()["can_retire"] is True
    for tick in (False, True):
        fake.caps["echo_ai_connect_retire"] = tick
        db.execute(update(WpCredential).values(last_check_at=None))
        db.commit()
        assert web.post("/api/connections/wordpress/check", headers=head).json()["can_retire"] is tick
    post, base = fake.add_old(content=WEAK), "/api/admin/clients/%s/site-edit" % web.get("/api/me").json()["client"]["id"]
    old = web.put("/api/site/edit/old-posts", json={"enabled": True, "version": se.OLD_VERSION, "site": SITE}, headers=head).json()["old"]
    assert old["retire"] is None and old["current"] is True
    gw.info = y.YandexUser("7007", "sotrudnik", "Сотрудник")
    staff = TestClient(app, follow_redirects=False)
    sign_in(staff)
    db.execute(update(AppUser).where(AppUser.yandex_uid == "7007").values(platform_role="super_admin"))
    db.commit()
    ask = {"url": post["link"], "field": "trash", "value": ""}
    assert web.post(base + "/proposals", json=ask, headers=head).status_code == 403
    edit = staff.post(base + "/proposals", json=ask, headers=head).json()["edits"][0]
    url, yes = "%s/%s/approve" % (base, edit["id"]), {"before_sha": edit["before_sha"]}
    r = staff.post(url, json=yes, headers=head)
    assert (r.status_code, r.json()) == (422, {"error": "confirm_needed"}) and post["status"] == "publish"
    r = staff.post(url, json={**yes, "confirm": True}, headers=head)
    assert r.json()["edits"][0]["status"] == "verified" and post["status"] == "trash"
    r = web.post("/api/site/edit/%s/rollback" % edit["id"], headers=head)
    assert r.status_code == 202 and post["status"] == "publish"


def test_what_the_access_check_learned_is_kept(db, w):
    row = db.query(WpCredential).filter_by(client_id=w.cid).one()
    assert row.can_retire and wpc.view(row)["can_retire"] is True
    w.connect(tick=False)
    db.expire_all()
    assert wpc.view(row)["can_retire"] is False and w.view()["old"]["retire"] == "retire_tick"
