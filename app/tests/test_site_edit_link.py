"""Внутренняя ссылка в тексте старой записи WordPress (Issue #1590, этап 2): предпросмотр, согласие, запись, сверка, возврат.

Сайт поддельный, база настоящая. Разрешение, поиск записи и общие отказы проверяет test_site_edit_old.py, подбор места и
код плагина test_wp_links.py, весь путь на настоящем WordPress test_wp_stand_setup_live.py."""
import hashlib
import json
import uuid

import httpx
import pytest
from notify_support import restore_hold
from sqlalchemy import update
from test_site_edit import SITE, refused
from test_site_edit_old import OldSite, World

from echo_api import page_trials
from echo_api import site_edit as se
from echo_api.models import Client, PageTrial, SiteEdit, now
from echo_api.publishing import wp_links as wl

TARGET = SITE + "/dostavka/"
TEXT = ('<p>В цену входят доставка и сборка кухни по городу.</p>\n<iframe src="https://v.example/1"></iframe><script>var a = 1;</script>\n'
        "<p>Быстрая доставка кухни за день.</p>")
LINKED = TEXT.replace("доставка и сборка кухни", '<a href="%s">доставка и сборка кухни</a>' % TARGET)


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


class LinkSite(OldSite):
    """Плагин 1.3.0: сам ставит и убирает ссылку, как echo_ai_connect_link_save."""

    def __init__(self):
        super().__init__()
        self.pages = [{"id": 501, "link": TARGET, "slug": "dostavka", "title": {"rendered": "Доставка &#8212; сборка кухни"}}]
        self.link_code = None   # ответ маршрута ссылки вместо обычного
        self.builder = False
        self.before_link = None  # что сделать на сайте прямо перед записью ссылки
        self.link_mode = None   # lost: записал и не ответил; mangle: заодно испортил другое; hidden: на странице ссылки нет
        self.links = []

    def view(self, p):
        raw = p["content"]["raw"]
        shown = raw.replace("<a ", "<b ") if self.link_mode == "hidden" else raw
        return {**super().view(p), "content": {"raw": raw, "rendered": p.get("rendered", shown)}}

    def __call__(self, request):
        path, q = request.url.path, dict(request.url.params)
        if q.get("_fields") == "id,link,title,content.protected":
            self.requests.append(request)
            rows = self.pages if path.endswith("/pages") else [
                {"id": p["id"], "link": p["link"], "slug": p["slug"], "title": {"rendered": p["title"]["raw"]}} for p in self.posts if p["status"] == "publish"]
            return httpx.Response(200, json=[{k: r[k] for k in ("id", "link", "title", "content") if k in r} for r in rows if r["slug"] == q["slug"]])
        if "/echo-ai-connect/v1/link/" not in path:
            return super().__call__(request)
        self.requests.append(request)
        if self.link_code:
            return httpx.Response(self.link_code, json={"code": "x"})
        post = next(p for p in self.posts if p["id"] == int(path.rsplit("/", 1)[-1]))
        if request.method == "POST":
            if self.before_link:
                self.before_link()
            ask, now = json.loads(request.content), post["content"]["raw"]
            self.links.append(ask)
            start, end = (ask["after"], ask["before"]) if ask["undo"] else (ask["before"], ask["after"])
            if sha(now) != start:
                return httpx.Response(409, json={"code": "echo_ai_connect_changed"})
            at = len(now.encode()[:ask["at"]].decode())
            place = wl.Place(ask["style"], at, ask["words"], "", "")
            new = now
            for spot, piece in (wl.pieces(now, place, ask["url"]) if ask["undo"] else reversed(wl.pieces(now, place, ask["url"]))):
                new = new[:spot] + new[spot + len(piece):] if ask["undo"] else new[:spot] + piece + new[spot:]
            assert sha(new) == end
            post["content"], post["modified_gmt"] = {"raw": new}, self._stamp()
            if self.link_mode == "mangle":
                post["tags"] = [5]
            if self.link_mode == "lost":
                raise httpx.ReadTimeout("ответ потерян")
        return httpx.Response(200, json={"plugin": "echo-ai-connect", "content_sha256": sha(post["content"]["raw"]), "builder": self.builder})


@pytest.fixture
def fake():
    return LinkSite()


@pytest.fixture
def w(db, fake):
    world = World(db, fake)
    world.post["content"] = {"raw": TEXT}
    return world


def offer(w, value=TARGET, **kw):
    return w.propose(field="link", value=value, **kw)


def raw(w):
    return w.post["content"]["raw"]


def test_link_is_put_checked_and_taken_back(w):
    was = json.dumps({**w.post, "modified_gmt": ""})
    edit = offer(w)
    assert (edit.before_value, edit.after_value) == ("В цену входят доставка и сборка кухни по городу.",) * 2 and raw(w) == TEXT
    assert w.view()["edits"][0]["link"] == {"url": TARGET, "title": "Доставка — сборка кухни", "words": "доставка и сборка кухни",
                                            "before": "В цену входят ", "after": " по городу.", "line": False}
    edit = w.act(se.approve, edit)
    assert (edit.status, edit.error, raw(w)) == ("verified", None, LINKED)
    assert w.fake.writes == [] and TEXT[:30] not in json.dumps(w.fake.links, ensure_ascii=False)  # сам текст мы не отправляем
    assert [e["field"] for e in w.view(staff=False)["edits"]] == ["link"]
    edit = w.act(se.start_rollback, edit)
    assert (edit.status, edit.error) == ("rolled_back", None) and json.dumps({**w.post, "modified_gmt": ""}) == was


def test_plugin_is_asked_before_the_last_reading(w):
    """Между сверкой с предпросмотром и записью других запросов к сайту нет."""
    edit = offer(w)
    w.fake.requests.clear()
    w.act(se.approve, edit)
    assert [(r.method, r.url.path.rsplit("/", 2)[-2]) for r in w.fake.requests] == [
        ("GET", "link"), ("GET", "posts"), ("POST", "link"), ("GET", "posts")]


def test_new_paragraph_is_shown_the_way_the_reader_will_see_it(w):
    for _ in range(3):
        edit = offer(w)
        if edit.link["style"] == "html":
            break
        w.act(se.reject, edit)
    link, line = w.view()["edits"][0]["link"], "Читайте также: Доставка — сборка кухни."
    assert link["line"] is True and "Читайте также: " + link["words"] + link["after"] == line == edit.after_value
    w.act(se.approve, edit)
    assert wl.shown(raw(w).replace("</a>", "")) == wl.shown(TEXT).replace(link["before"], link["before"] + " " + line, 1)


def test_rejected_place_is_not_offered_again(w):
    seen = []
    for _ in range(4):
        edit = offer(w)
        seen.append((edit.link["style"], edit.link["words"], edit.link["at"]))
        w.act(se.reject, edit)
    assert [s for s, _, _ in seen] == ["wrap", "wrap", "html", "html"] and len(set(seen)) == 4
    assert refused(offer, w) == "no_more_places" and raw(w) == TEXT
    w.fake.pages.append({"id": 502, "link": SITE + "/kuhni/", "slug": "kuhni", "title": {"rendered": "Сборка кухни"}})
    assert offer(w, SITE + "/kuhni/").status == "proposed"  # отказ относился к другой ссылке


@pytest.mark.parametrize("value,code", [
    ("https://other.example/x/", "target_foreign"), (SITE, "target_home"), (SITE + "/?p=5", "target_query"), ("", "bad_target"),
    (SITE + "/staraya-kuhni/", "same_page"), (SITE + "/net/", "target_not_found"), (SITE + "/uslugi/dostavka/", "target_not_found")])
def test_where_the_link_may_lead(w, value, code):
    assert refused(offer, w, value or " ") == code and w.fake.links == []


def test_draft_and_doubled_target(w):
    w.fake.add_old("chernovik", status="draft")
    assert refused(offer, w, SITE + "/chernovik/") == "target_not_found"
    w.fake.pages.append({**w.fake.pages[0], "link": "http://client.example/dostavka/"})
    assert refused(offer, w) == "ambiguous_target"


def test_page_under_a_password_is_not_a_target(w):
    """Читатель попал бы на форму пароля (#1590)."""
    w.fake.pages[0]["content"] = {"protected": True}
    assert refused(offer, w) == "target_protected"
    w.fake.pages[0]["content"] = {"protected": False}
    assert offer(w).status == "proposed"


@pytest.mark.parametrize("change,code", [
    ({"link_code": 404}, "plugin_old"), ({"link_code": 403}, "plugin_old"), ({"builder": True}, "builder"), ({"link_code": 500}, "site_error")])
def test_plugin_that_cannot_do_it(w, change, code):
    ready = offer(w)
    for name, value in change.items():
        setattr(w.fake, name, value)
    assert refused(offer, w) == code
    edit = w.act(se.approve, ready)
    assert (edit.status, edit.error) == ("failed", "read_server" if code == "site_error" else code) and raw(w) == TEXT


@pytest.mark.parametrize("post,code", [
    ({"content": {"raw": LINKED}}, "already_linked"), ({"rendered": LINKED}, "already_linked"), ({"rendered": "<p>Другое</p>"}, "text_not_used"),
    ({"content": {"raw": "<ul><li>доставка кухни</li></ul>"}}, "no_place"), ({"content": {"raw": TEXT + "<!-- "}}, "unclear_body")])
def test_text_that_does_not_take_a_link(w, post, code):
    w.post.update(post)
    assert refused(offer, w) == code


def test_text_that_reaches_us_changed_is_not_touched(w):
    w.fake.after_read = lambda: w.post.update(content={"raw": TEXT + " "})
    assert refused(offer, w) == "text_unclear"


def test_change_right_before_the_write_is_kept(w):
    """Владелец сохранил текст уже после нашей сверки: это видит плагин."""
    edit, theirs = offer(w), TEXT + "<p>Дописано</p>"
    w.fake.before_link = lambda: w.post.update(content={"raw": theirs})
    edit = w.act(se.approve, edit)
    assert (edit.status, edit.error, raw(w)) == ("stale", "changed_on_site", theirs)


def test_change_after_the_link_is_not_overwritten_by_the_return(w):
    edit = w.act(se.approve, offer(w))
    w.fake.before_link = lambda: w.post.update(content={"raw": LINKED + "!"})
    back = w.act(se.start_rollback, edit)
    assert (back.status, back.error, raw(w)) == ("verified", "changed_since", LINKED + "!")
    w.fake.before_link = None
    back = w.act(se.start_rollback, edit)
    assert (back.status, back.error, len(w.fake.links)) == ("verified", "changed_since", 2)


@pytest.mark.parametrize("mode", ["mangle", "hidden"])
def test_link_that_spoiled_something_or_is_not_shown_is_taken_back(w, mode):
    w.fake.link_mode = mode
    edit = w.act(se.approve, offer(w))
    assert (edit.status, edit.error, raw(w)) == ("failed", "mismatch", TEXT)


def test_lost_answer(w):
    w.fake.link_mode = "lost"
    edit = w.act(se.approve, offer(w))
    assert (edit.status, edit.error, raw(w)) == ("verified", "reply_lost", LINKED)
    w.fake.fail_one_after = None
    back = w.act(se.start_rollback, edit)
    assert (back.status, raw(w)) == ("rolled_back", TEXT)


def test_unknown_outcome_is_checked(db, w):
    edit = offer(w)
    db.execute(update(SiteEdit).values(status="unknown", phase="apply"))
    db.commit()
    assert w.act(se.start_check, edit).error == "not_applied"
    for text, status in ((LINKED, "verified"), (TEXT + "x", "unknown")):
        db.execute(update(SiteEdit).values(status="unknown"))
        db.commit()
        w.post["content"] = {"raw": text}
        assert w.act(se.start_check, edit).status == status


def test_builder_added_later_does_not_block_the_return(w):
    edit = w.act(se.approve, offer(w))
    w.fake.builder = True
    assert w.act(se.start_rollback, edit).status == "rolled_back" and raw(w) == TEXT


def trial(db, w, url):
    row = PageTrial(id=uuid.uuid4(), client_id=w.cid, kind="links", status="running", apply_until=now(), pages=[{"url": url, "arm": "control"}])
    db.add(row)
    db.commit()
    assert page_trials.is_control(db, w.cid, url)
    return row


@pytest.mark.parametrize("which", ["source", "target"])
def test_control_pages_of_a_running_trial_are_left_alone(db, w, which):
    edit, url = offer(w), w.url if which == "source" else TARGET
    trial(db, w, url)
    assert refused(offer, w) == "trial_control" and refused(w.act, se.approve, edit) == "trial_control"
    title = "trial_control" if which == "source" else None
    if title:
        assert refused(w.propose) == title
    else:
        assert w.propose().status == "proposed"
    assert raw(w) == TEXT


def test_owner_cannot_ask_for_a_link_in_our_own_post(db, w):
    assert refused(se.propose, db, client_id=w.cid, site=w.site, user_id=w.owner, publication_id=uuid.uuid4(), field="link", value=TARGET,
                   editor=None) == "bad_value"


def test_permission_payment_and_limits_are_the_same(db, w, monkeypatch):
    edit = offer(w)
    assert refused(offer, w) == "already_proposed"
    with monkeypatch.context() as m:
        m.setattr(se, "MAX_PER_DAY", 0)
        assert refused(w.act, se.approve, edit) == "daily_limit"
    w.allow(on=False)
    assert w.fresh(edit).status == "rejected" and refused(offer, w) == "permission_off"
    w.allow()
    edit = offer(w)
    db.execute(update(Client).where(Client.id == w.cid).values(status="suspended"))
    db.commit()
    assert refused(offer, w) == "service_hold" and refused(w.act, se.approve, edit) == "service_hold" and w.fake.links == []


def test_what_was_shown_is_bound_to_the_consent(w):
    edit = offer(w)
    assert edit.before_sha != se.preview_sha(edit.post_id, "link", edit.before_value, edit.after_value, edit.before_state,
                                             {**edit.link, "url": SITE + "/drugaya/"})
    assert refused(w.act, se.approve, edit, sha="0" * 64) == "preview_changed"


def test_check_takes_back_a_link_that_the_page_does_not_show(w):
    """Проверка после записи оборвалась; «Проверить» не называет готовой ссылку, которой на странице нет."""
    w.fake.link_mode, w.fake.fail_one = "hidden", None
    edit = offer(w)
    w.fake.before_link = lambda: setattr(w.fake, "fail_one", 500)
    edit = w.act(se.approve, edit)
    assert (edit.status, edit.error, raw(w)) == ("unknown", "verify_server", LINKED)
    w.fake.before_link = w.fake.fail_one = None
    edit = w.act(se.start_check, edit)
    assert (edit.status, edit.error, raw(w)) == ("failed", "mismatch", TEXT)


def test_check_does_not_remove_a_link_after_database_restore(w):
    """Запрет включили, пока «Проверить» читала запись: ссылку не трогаем, после снятия проверка доводит дело."""
    w.fake.link_mode, w.fake.fail_one = "hidden", None
    edit = offer(w)
    w.fake.before_link = lambda: setattr(w.fake, "fail_one", 500)
    edit = w.act(se.approve, edit)
    w.fake.before_link = w.fake.fail_one = None
    w.fake.after_read = lambda: restore_hold(w.db)
    edit = w.act(se.start_check, edit)
    assert (edit.status, edit.error, raw(w)) == ("unknown", "restore_hold", LINKED)
    restore_hold(w.db, None)
    assert w.act(se.start_check, edit).status == "failed" and raw(w) == TEXT


def test_place_the_plugin_refused_is_not_offered_again(w):
    edit = offer(w)
    real = w.fake.__class__.__call__
    w.fake.__class__ = type("Strict", (LinkSite,), {"__call__": lambda self, r: httpx.Response(422, json={"code": "x"})
                                                    if r.method == "POST" and "/link/" in r.url.path else real(self, r)})
    edit = w.act(se.approve, edit)
    assert (edit.status, edit.error, raw(w)) == ("failed", "write_refused", TEXT)
    assert offer(w).link["at"] != edit.link["at"]


def test_rejected_title_does_not_disturb_the_link(w):
    w.act(se.reject, w.propose(field="title", value="Новый заголовок"))
    assert offer(w).status == "proposed"


def test_refusal_concerns_only_this_post_and_only_a_human_decision(db, fake, w):
    first = offer(w)
    w.act(se.reject, first)
    other = World(db, LinkSite(), slug="shkafy")  # у другого клиента запись с тем же номером
    other.post["content"] = {"raw": TEXT}
    second = fake.add_old("vtoraya", content=TEXT)
    assert other.post["id"] == w.post["id"] and offer(other).link["at"] == first.link["at"] == offer(w, url=second["link"]).link["at"]
    edit = offer(w)
    w.allow(on=False)  # снято вместе с разрешением: от места никто не отказывался
    w.allow()
    assert offer(w).link["at"] == edit.link["at"] != first.link["at"]


@pytest.mark.parametrize("answer", [{}, [], {"plugin": "x", "content_sha256": sha(TEXT), "builder": False},
                                    {"plugin": "echo-ai-connect", "content_sha256": 1, "builder": False},
                                    {"plugin": "echo-ai-connect", "content_sha256": sha(TEXT), "builder": "no"}, None])
def test_foreign_answer_is_not_taken_for_the_plugin(w, answer):
    """Чужая форма ответа и обрыв связи: отказ до предпросмотра, а после отправки записи исход решает чтение."""
    ready, real = offer(w), LinkSite.__call__

    def reply(self, r):
        if "/link/" not in r.url.path:
            return real(self, r)
        if answer is None:
            raise httpx.ConnectError("boom")
        return httpx.Response(200, json=answer)
    w.fake.__class__ = type("Foreign", (LinkSite,), {"__call__": reply})
    assert refused(offer, w) == "site_error"
    w.fake.__class__ = type("Late", (LinkSite,), {"__call__": lambda self, r: reply(self, r) if r.method == "POST" else real(self, r)})
    edit = w.act(se.approve, ready)
    assert (edit.status, edit.error) == (("failed", "write_network") if answer is None else ("unknown", "reply_error"))


@pytest.mark.parametrize("answer", [{}, [1], [{"id": 1, "link": 1, "title": {"rendered": "x"}}], [{"id": 1, "link": TARGET, "title": "x"}],
                                    [{"id": True, "link": TARGET, "title": {"rendered": "x"}}], None])
def test_foreign_list_of_pages_is_refused(w, answer):
    real = LinkSite.__call__

    def reply(self, r):
        if r.url.params.get("_fields") != "id,link,title,content.protected":
            return real(self, r)
        if answer is None:
            raise httpx.ConnectError("boom")
        return httpx.Response(200, json=answer)
    w.fake.__class__ = type("Foreign", (LinkSite,), {"__call__": reply})
    assert refused(offer, w) == "site_error"
