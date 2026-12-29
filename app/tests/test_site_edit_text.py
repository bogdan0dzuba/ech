"""Новый текст старой записи WordPress по тому же адресу (Issue #1590, этап 4): разрешение, чтение, предпросмотр рядом с
прежним, согласие, запись, сверка, возврат.

Сайт поддельный, база настоящая. Разбор текста и код плагина проверяет test_wp_text.py, весь путь на настоящем WordPress
test_wp_stand_setup_live.py. Общее с внутренней ссылкой (номер записи, чужой ответ плагина): test_site_edit_link.py."""
import json
import uuid

import httpx
import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from notify_support import restore_hold
from sqlalchemy import inspect, select, update
from sqlalchemy.exc import IntegrityError
from test_publisher import SECRET
from test_publishing_wordpress import resolve_public
from test_site_edit import editor_for, refused
from test_site_edit_link import LinkSite, sha, trial
from test_site_edit_old import World

from echo_api import site_edit as se
from echo_api import wp_credentials as wpc
from echo_api import yandex_oauth as y
from echo_api.main import app
from echo_api.models import AppUser, Client, SiteEdit, SiteEditEvent, SiteEditSetting
from echo_api.publishing.wordpress import WordPressAdapter

VIDEO = '<iframe src="https://www.youtube.com/embed/1"></iframe>'
FORM = '[contact-form-7 id="5"]'
OLD = "<p>Наша компания давно делает кухни.</p>\n%s\n<p>Звоните нам каждый день.</p>\n<img src=\"https://client.example/a.jpg\">\n%s" % (VIDEO, FORM)
DRAFT = "## Три шага\n\n%s\n\n{{вставка 1}}\n\nКонец." % (
    "Кухню выбирают в три шага: снять размеры, решить, где плита и мойка, и только потом смотреть фасады. " * 6)


class TextSite(LinkSite):
    """Плагин 1.6.0: меняет и возвращает текст, как echo_ai_connect_text_save."""

    def __init__(self):
        super().__init__()
        self.rewrite = True      # отметку сохранили с плагином 1.6.0; None: плагин старый
        self.text_code = None    # ответ маршрута текста вместо обычного
        self.before_text = None  # что сделать на сайте прямо перед записью
        self.text_mode = None    # lost: записал и не ответил; mangle: испортил другое; hidden: страница показывает не то
        self.texts, self.was = [], {}

    def view(self, p):
        shown = {**super().view(p)}
        if self.text_mode == "hidden" and self.was:
            shown["content"] = {**shown["content"], "rendered": "<p>Тема показывает свое</p>"}
        return shown

    def __call__(self, request):
        path = request.url.path
        if "/echo-ai-connect/v1/link/" in path and request.method == "GET":
            answer = super().__call__(request)
            if answer.status_code == 200 and self.rewrite is not None:
                return httpx.Response(200, json={**answer.json(), "rewrite": self.rewrite})
            return answer
        if "/echo-ai-connect/v1/text/" not in path:
            return super().__call__(request)
        self.requests.append(request)
        if self.before_text:
            self.before_text()
        if self.text_code:
            return httpx.Response(self.text_code, json={"code": "x"})
        post = next(p for p in self.posts if p["id"] == int(path.rsplit("/", 1)[-1]))
        ask, now = json.loads(request.content), post["content"]["raw"]
        self.texts.append(ask)
        if sha(now) != ask["before"]:
            return httpx.Response(409, json={"code": "echo_ai_connect_changed"})
        if "was" in ask:
            if ask["after"] not in self.was or sha(ask["was"]) != ask["after"]:
                return httpx.Response(422, json={"code": "echo_ai_connect_bad_text"})
            new, post["modified_gmt"] = ask["was"], self.was.pop(ask["after"])
        else:
            data = now.encode()
            new = "".join(p["text"] if "text" in p else data[p["at"]:p["at"] + p["len"]].decode() for p in ask["parts"])
            assert sha(new) == ask["after"]
            self.was[ask["before"]], post["modified_gmt"] = post["modified_gmt"], self._stamp()
        post["content"] = {"raw": new}
        if self.text_mode in ("client", "site") and "was" not in ask:  # сразу после нас текст изменил клиент или сам сайт
            post["content"] = {"raw": new + "<p>Еще</p>"}
            new = new if self.text_mode == "client" else post["content"]["raw"]
        if self.text_mode == "mangle":
            post["tags"] = [5]
        if self.text_mode == "lost":
            raise httpx.ReadTimeout("ответ потерян")
        return httpx.Response(200, json={"plugin": "echo-ai-connect", "content_sha256": sha(new), "builder": False, "rewrite": True})


@pytest.fixture
def fake():
    return TextSite()


@pytest.fixture
def w(db, fake):
    world = World(db, fake)
    world.post["content"] = {"raw": OLD}
    return world


def offer(w, value=DRAFT, **kw):
    return w.propose(field="text", value=value, **kw)


def read(w, url=None):
    return se.read_text(w.db, client_id=w.cid, site=w.site, url=url or w.url, editor=editor_for(w.fake))


def pair(w, edit, staff=True):
    return se.text_view(w.db, w.cid, w.site, str(edit.id), staff=staff)


def raw(w):
    return w.post["content"]["raw"]


def test_old_text_is_read_and_nothing_is_written(w):
    got = read(w)
    assert (got["title"], got["words"], got["min"]) == ("Кухни", 9, 500)
    assert [b["kind"] for b in got["blocks"]] == ["p", "insert", "p", "insert", "insert"]
    assert [(i["n"], i["must"]) for i in got["inserts"]] == [(1, True), (2, False), (3, True)]
    assert raw(w) == OLD and {r.method for r in w.fake.requests} == {"GET"} and w.view()["edits"] == []


def test_new_text_is_seen_next_to_the_old_one_written_and_taken_back(w):
    was = json.dumps(w.post)
    edit = offer(w)
    assert (edit.before_value, edit.after_value) == ("Прежний текст, слов: 9", "Новый текст, слов: 105") and raw(w) == OLD
    seen = pair(w, edit)
    assert seen["before"][0] == {"kind": "p", "text": "Наша компания давно делает кухни."}
    assert seen["after"][0] == {"kind": "h", "text": "Три шага"} and [b["kind"] for b in seen["after"]] == ["h", "p", "insert", "p", "insert"]
    assert (seen["dropped"], seen["moved"]) == (["картинка (client.example)"], ["форма"])
    edit = w.act(se.approve, edit)
    assert (edit.status, edit.error) == ("verified", None)
    new = raw(w)
    assert VIDEO in new and new.endswith(FORM) and "<h2>Три шага</h2>" in new and "давно делает" not in new and "<img" not in new
    assert w.fake.writes == [] and "youtube" not in json.dumps(w.fake.texts)  # ролик переносит плагин, мы его не шлем
    assert pair(w, edit) == seen
    edit = w.act(se.start_rollback, edit)
    assert (edit.status, edit.error) == ("rolled_back", None) and json.dumps(w.post) == was  # и дата прежняя


def test_list_does_not_carry_the_texts(db, w):
    edit = offer(w)
    listed = w.view()["edits"][0]
    assert "body" not in listed and "давно делает" not in json.dumps(listed, ensure_ascii=False)
    db.expire_all()
    row = db.scalar(select(SiteEdit).where(SiteEdit.id == edit.id))
    assert "body" in inspect(row).unloaded
    events = db.scalars(select(SiteEditEvent)).all()
    assert events and all("давно делает" not in repr(vars(e)) for e in events)


def test_plugin_is_asked_before_the_last_reading(w):
    """Между сверкой с предпросмотром и записью других запросов к сайту нет."""
    edit = offer(w)
    w.fake.requests.clear()
    w.act(se.approve, edit)
    assert [(r.method, r.url.path.rsplit("/", 2)[-2]) for r in w.fake.requests] == [
        ("GET", "link"), ("GET", "posts"), ("POST", "text"), ("GET", "posts")]


# ---------- разрешение ----------

@pytest.mark.parametrize("version", ["2026-12-24.2", "2026-12-24.3"])
def test_earlier_consent_did_not_speak_of_a_new_text(db, w, version, monkeypatch):
    """Прежний текст обещал: остальной текст записи не меняется."""
    monkeypatch.setattr(se, "_old_by_access", lambda db, site_id: False)
    w.allow()
    ready = offer(w)
    db.execute(update(SiteEditSetting).values(old_version=version))
    db.commit()
    assert w.view()["old"]["allowed"] is True and w.view()["old"]["text"] is False
    assert w.view()["old"]["auto"] is (version != "2026-12-24.2")
    assert refused(offer, w) == refused(read, w) == "text_permission" and refused(w.act, se.approve, ready) == "permission_off"
    assert w.propose(field="excerpt").status == "proposed"  # остальные правки идут как шли
    old_at = db.scalar(select(SiteEditSetting.old_at))
    w.allow()
    assert w.view()["old"]["text"] is True and db.scalar(select(SiteEditSetting.old_at)) == old_at
    assert w.act(se.approve, ready).status == "verified"


def test_tick_of_the_plugin_decides_when_the_person_did_not(db, w):
    for version, on in ((None, True), (se.NO_CHOICE, True), ("2026-12-24.3", False), (se.OLD_VERSION, True)):
        db.execute(update(SiteEditSetting).values(old_version=version, old_at=None))
        db.commit()
        assert se.old_allowed(db, w.site.id) and se.text_allowed(db, w.site.id) is on, version


def test_switched_off_means_nothing_is_read_or_written(w):
    ready = offer(w)
    w.allow(on=False)
    w.fake.requests.clear()
    assert refused(offer, w) == refused(read, w) == "permission_off" and w.fresh(ready).status == "rejected"
    assert w.fake.requests == []


def test_permission_taken_back_while_the_site_answers(w):
    edit = offer(w)
    w.fake.after_read = lambda: w.allow(on=False)
    edit = w.act(se.approve, edit)
    assert (edit.status, edit.error, raw(w)) == ("failed", "permission_off", OLD)


# ---------- отказы ----------

@pytest.mark.parametrize("change,code", [
    ({"rewrite": None}, "text_plugin_old"), ({"rewrite": "yes"}, "text_plugin_old"), ({"link_code": 404}, "text_plugin_old"), ({"rewrite": False}, "text_off"),
    ({"builder": True}, "builder"), ({"link_code": 500}, "site_error")])
def test_plugin_that_cannot_do_it(w, change, code):
    ready = offer(w)
    for name, value in change.items():
        setattr(w.fake, name, value)
    assert refused(offer, w) == refused(read, w) == code
    edit = w.act(se.approve, ready)
    assert (edit.status, edit.error) == ("failed", "read_server" if code == "site_error" else code) and raw(w) == OLD


@pytest.mark.parametrize("post,code", [
    ({"rendered": "<p>Другое</p>"}, "text_not_used"), ({"content": {"raw": VIDEO}}, "no_text"),
    ({"content": {"raw": "<!-- wp:cover --><p>%s</p><!-- /wp:cover --><p>Да.</p>" % DRAFT}}, "text_in_blocks"),
    ({"content": {"raw": OLD + "<!-- "}}, "unclear_body")])
def test_posts_that_are_not_rewritten(w, post, code):
    w.post.update(post)
    assert refused(offer, w) == refused(read, w) == code and w.fake.texts == []


@pytest.mark.parametrize("draft,code", [
    ("Коротко", "draft_short"), (DRAFT + "\n\n![](https://x.example/a.jpg)", "draft_images"), (DRAFT + "\n\n{{вставка 7}}", "insert_unknown"),
    (DRAFT + " {{вставка 2}}", "insert_place"), ("", "draft_short")])
def test_bad_draft_is_a_mistake_of_the_person(w, draft, code):
    with pytest.raises(se.Refused) as e:
        offer(w, draft)
    assert (e.value.code, e.value.status) == (code, 422)


def test_text_that_reaches_us_changed_is_not_touched(w):
    w.fake.after_read = lambda: w.post.update(content={"raw": OLD + " "})
    assert refused(offer, w) == "text_unclear"


def test_invisible_marks_from_an_editor_are_removed(w):
    edit = offer(w, DRAFT.replace("Конец.", "Ко\u200bнец\x00.\u2028Еще"))
    assert "<p>Конец.\nЕще</p>" in edit.body["after"]


def test_same_limits_and_stops_as_for_other_edits(db, w, monkeypatch):
    edit = offer(w)
    assert refused(offer, w) == "already_proposed"
    with monkeypatch.context() as m:
        m.setattr(se, "MAX_PER_DAY", 0)
        assert refused(w.act, se.approve, edit) == "daily_limit"
    with monkeypatch.context() as m:
        m.setattr(se, "MAX_PROPOSALS_PER_HOUR", 3)
        read(w)
        assert refused(read, w) == "rate_limited"
    assert refused(w.act, se.approve, edit, sha="0" * 64) == "preview_changed"
    trial(db, w, w.url)
    assert refused(offer, w) == refused(read, w) == "trial_control"
    db.execute(update(Client).where(Client.id == w.cid).values(status="suspended"))
    db.commit()
    assert refused(offer, w) == refused(read, w) == refused(w.act, se.approve, edit) == "service_hold" and w.fake.texts == []


def test_only_staff_rewrites_and_only_old_posts(db, w):
    assert refused(se.propose, db, client_id=w.cid, site=w.site, user_id=w.owner, publication_id=uuid.uuid4(), field="text",
                   value=DRAFT, editor=None) == "bad_value"
    ours = w.fake.add_post(slug="nasha")
    assert refused(read, w, ours["link"]) == "our_post"


def test_consent_is_bound_to_the_shown_text(w):
    first = offer(w)
    w.act(se.reject, first)
    second = offer(w, DRAFT.replace("Конец", "Финал"))
    assert first.after_value == second.after_value and first.before_sha != second.before_sha


# ---------- чужие изменения и сбои ----------

def test_change_after_the_preview_or_right_before_the_write_is_kept(w):
    theirs = OLD + "<p>Дописано</p>"
    edit = offer(w)
    w.fake.before_text = lambda: w.post.update(content={"raw": theirs})
    edit = w.act(se.approve, edit)
    assert (edit.status, edit.error, raw(w)) == ("stale", "changed_on_site", theirs)
    w.fake.before_text = None
    edit = offer(w)
    w.post["content"] = {"raw": OLD}
    edit = w.act(se.approve, edit)
    assert (edit.status, edit.error, raw(w), len(w.fake.texts)) == ("stale", "changed_on_site", OLD, 1)


def test_change_after_our_text_is_not_overwritten_by_the_return(w):
    edit = w.act(se.approve, offer(w))
    theirs = raw(w) + "!"
    w.fake.before_text = lambda: w.post.update(content={"raw": theirs})
    for _ in range(2):
        back = w.act(se.start_rollback, edit)
        assert (back.status, back.error, raw(w)) == ("verified", "changed_since", theirs)
        w.fake.before_text = None
    assert len(w.fake.texts) == 2


@pytest.mark.parametrize("mode", ["mangle", "hidden"])
def test_text_that_spoiled_something_or_is_not_shown_is_taken_back(w, mode):
    w.fake.text_mode = mode
    edit = w.act(se.approve, offer(w))
    assert (edit.status, edit.error, raw(w)) == ("failed", "mismatch", OLD)


def test_text_changed_right_after_the_write(w):
    """Клиент дописал статью, пока мы сверяли: его слова не затираем. Дописал сам сайт (плагин в ответе это показал):
    возвращаем прежнее."""
    w.fake.text_mode = "client"
    edit = w.act(se.approve, offer(w))
    assert (edit.status, edit.error, len(w.fake.texts)) == ("unknown", "diverged", 1) and raw(w).endswith("<p>Еще</p>")
    w.post["content"], w.fake.text_mode = {"raw": OLD}, "site"
    edit = w.act(se.approve, offer(w))
    assert (edit.status, edit.error, raw(w)) == ("failed", "mismatch", OLD)


def test_lost_answer(w):
    w.fake.text_mode = "lost"
    edit = w.act(se.approve, offer(w))
    assert (edit.status, edit.error) == ("verified", "reply_lost") and VIDEO in raw(w)
    assert w.act(se.start_rollback, edit).status == "rolled_back" and raw(w) == OLD


def test_plugin_refused_the_text(w):
    w.fake.text_code = 422
    edit = w.act(se.approve, offer(w))
    assert (edit.status, edit.error, raw(w)) == ("failed", "write_refused", OLD)


def test_plugin_refused_the_return(w):
    edit = w.act(se.approve, offer(w))
    w.fake.text_code = 422
    back = w.act(se.start_rollback, edit)
    assert (back.status, back.error) == ("verified", "rollback_refused") and raw(w) != OLD
    w.fake.text_code, w.fake.rewrite = None, False
    back = w.act(se.start_rollback, edit)
    assert (back.status, back.error) == ("verified", "text_off")


def test_builder_added_later_does_not_block_the_return(w):
    edit = w.act(se.approve, offer(w))
    w.fake.builder = True
    assert w.act(se.start_rollback, edit).status == "rolled_back" and raw(w) == OLD


def test_unknown_outcome_is_checked(db, w):
    edit = offer(w)
    after = edit.body["after"]
    for text, status in ((OLD, "failed"), (after, "verified"), (OLD + "x", "unknown")):
        db.execute(update(SiteEdit).values(status="unknown", phase="apply"))
        db.commit()
        w.post["content"] = {"raw": text}
        assert w.act(se.start_check, edit).status == status


def test_check_takes_back_a_text_that_the_page_does_not_show(w):
    w.fake.text_mode = "hidden"
    edit = offer(w)
    w.fake.before_text = lambda: setattr(w.fake, "fail_one", 500)
    edit = w.act(se.approve, edit)
    assert (edit.status, edit.error) == ("unknown", "verify_server")
    w.fake.before_text = w.fake.fail_one = None
    edit = w.act(se.start_check, edit)
    assert (edit.status, edit.error, raw(w)) == ("failed", "mismatch", OLD)


def test_restored_database_stops_the_new_text_too(w):
    """После восстановления базы из копии (Issue #1811): ни чтения, ни записи, ни возврата, ни уборки при сверке."""
    done, waits = w.act(se.approve, offer(w)), offer(w, DRAFT.replace("Конец", "Финал"))
    now = raw(w)
    restore_hold(w.db)
    for call in (lambda: read(w), lambda: offer(w), lambda: w.act(se.approve, waits), lambda: w.act(se.start_rollback, done)):
        assert refused(call) == "restore_hold"
    restore_hold(w.db, None)
    w.db.execute(update(SiteEdit).where(SiteEdit.id == done.id).values(status="unknown", phase="apply"))
    w.db.commit()
    w.fake.text_mode, w.fake.after_read = "hidden", lambda: restore_hold(w.db)
    edit = w.act(se.start_check, done)
    assert (edit.status, edit.error, raw(w)) == ("unknown", "restore_hold", now)


def test_two_rewrites_are_returned_one_by_one(w):
    first = w.act(se.approve, offer(w))
    middle = raw(w)
    second = w.act(se.approve, offer(w, DRAFT.replace("Конец", "Финал")))
    back = w.act(se.start_rollback, first)
    assert (back.status, back.error) == ("verified", "changed_since")
    assert w.act(se.start_rollback, second).status == "rolled_back" and raw(w) == middle
    assert w.act(se.start_rollback, first).status == "rolled_back" and raw(w) == OLD


# ---------- кто видит тексты ----------

def test_owner_sees_only_what_went_to_the_site_and_only_own(db, fake, w):
    edit = offer(w)
    other = World(db, TextSite(), slug="shkafy")
    assert refused(pair, w, edit, staff=False) == "not_found" and refused(pair, other, edit) == "not_found"
    edit = w.act(se.approve, edit)
    assert pair(w, edit, staff=False) == pair(w, edit) and refused(pair, other, edit) == "not_found"
    title = w.act(se.approve, w.propose())
    assert refused(pair, w, title) == "not_found"
    for bad in ("x", str(uuid.uuid4())):
        assert refused(se.text_view, db, w.cid, w.site, bad) == "not_found"


def test_table_keeps_the_text_together_with_its_kind(db, w):
    edit = offer(w)
    for values in ({"body": None}, {"field": "title"}):
        with pytest.raises(IntegrityError):
            db.execute(update(SiteEdit).where(SiteEdit.id == edit.id).values(**values))
        db.rollback()


def test_routes(web, db, gw, fake, monkeypatch):
    def factory(creds):
        return WordPressAdapter(creds, marker_secret=SECRET, transport=httpx.MockTransport(fake), resolver=resolve_public)
    deps = {wpc.get_checker: lambda: wpc.Checker(factory), se.get_editor: lambda: se.Editor(factory), se.get_runner: se.InlineRunner}
    app.dependency_overrides.update(deps)
    try:
        _routes(web, db, gw, fake, monkeypatch)
    finally:
        for dep in deps:
            app.dependency_overrides.pop(dep, None)


def _routes(web, db, gw, fake, monkeypatch):
    head = {"Origin": ORIGIN}
    fake.caps = {**fake.caps, "edit_others_posts": True}
    sign_in(web)
    assert web.put("/api/site", json={"url": "client.example", "engine": "wordpress"}, headers=head).status_code == 200
    access = {"username": "echo-ai", "app_password": "abcd EFGH 1234 ijkl MNOP 5678", "path": ""}
    assert web.put("/api/connections/wordpress", json=access, headers=head).status_code == 200
    cid = web.get("/api/me").json()["client"]["id"]
    post, base = fake.add_old(content=OLD), "/api/admin/clients/%s/site-edit" % cid
    assert web.put("/api/site/edit/old-posts", json={"enabled": True, "version": se.OLD_VERSION, "site": "https://client.example"},
                   headers=head).json()["old"]["text"] is True
    ask = {"url": post["link"]}
    assert web.post(base + "/text", json=ask, headers=head).status_code == 403

    gw.info = y.YandexUser("7007", "sotrudnik", "Сотрудник")
    staff = TestClient(app, follow_redirects=False)
    sign_in(staff)
    db.execute(update(AppUser).where(AppUser.yandex_uid == "7007").values(platform_role="super_admin"))
    db.commit()
    assert staff.post(base + "/text", json=ask).status_code == 403  # без Origin
    r = staff.post(base + "/text", json=ask, headers=head)
    assert r.status_code == 200 and r.json()["words"] == 9 and r.headers["cache-control"] == "no-store"
    assert staff.post("/api/admin/clients/nope/site-edit/text", json=ask, headers=head).status_code == 404
    r = staff.post(base + "/proposals", json={**ask, "field": "text", "value": "мало"}, headers=head)
    assert (r.status_code, r.json()) == (422, {"error": "draft_short"})
    edit = staff.post(base + "/proposals", json={**ask, "field": "text", "value": DRAFT}, headers=head).json()["edits"][0]
    url = "/%s/text" % edit["id"]
    assert staff.get(base + url).json()["after"][0]["text"] == "Три шага"
    assert web.get(base + url).status_code == 403 and web.get("/api/site/edit" + url).json() == {"error": "not_found"}
    r = staff.post("%s/%s/approve" % (base, edit["id"]), json={"before_sha": edit["before_sha"]}, headers=head)
    assert r.json()["edits"][0]["status"] == "verified"
    r = web.get("/api/site/edit" + url)
    assert r.status_code == 200 and r.json() == staff.get(base + url).json()
    r = web.post("/api/site/edit/%s/rollback" % edit["id"], headers=head)
    assert r.status_code == 202 and post["content"] == {"raw": OLD}
    assert staff.post(base + "/proposals", json={**ask, "field": "title", "value": "x" * 3000}, headers=head).json() == {"error": "bad_value"}
    monkeypatch.setattr(se, "MAX_PROPOSALS_PER_HOUR", 0)
    r = staff.post(base + "/text", json=ask, headers=head)
    assert (r.status_code, r.json()["error"], r.headers["retry-after"]) == (429, "rate_limited", "600")
