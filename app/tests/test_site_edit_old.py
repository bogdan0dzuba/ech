"""Правка старых записей WordPress сотрудником Echo AI (Issue #1590, этап 1): разрешение, поиск по адресу, отказы, возврат.

Сайт поддельный (EditSite), база настоящая. Общие правила правки проверяет test_site_edit.py, на настоящем WordPress
то же проходит test_wp_stand_setup_live.py."""
import hashlib
import threading
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from notify_support import restore_hold
from sqlalchemy import func, select, text, update
from test_person_locks import meet
from test_publisher import SECRET, make_client, new_article, pub
from test_publishing_wordpress import resolve_public
from test_site_edit import PLAIN, SITE, EditSite, editor_for, enable, later, refused, site_of
from test_site_edit import propose as propose_ours

from echo_api import site_edit as se
from echo_api import wp_credentials as wpc
from echo_api import yandex_oauth as y
from echo_api.database import session_factory
from echo_api.main import app
from echo_api.models import (
    AppUser,
    Client,
    DeletionRequest,
    Membership,
    PlatformAuditLog,
    SiteEdit,
    SiteEditEvent,
    SiteEditSetting,
)
from echo_api.publishing.wordpress import WordPressAdapter

H = {"Origin": ORIGIN}
ON = {"enabled": True, "version": se.OLD_VERSION, "site": SITE}
NEW = "Как выбрать кухню: таблица размеров"


class OldSite(EditSite):
    """Плагин Echo AI на месте, отметка стоит: чужие записи (author не 2) можно читать и править."""

    def __init__(self):
        super().__init__()
        self.right = True       # отметка «старые записи» в плагине
        self.plugin = {"plugin": "echo-ai-connect", "version": "1.2.0", "keeps_text": True}
        self.after_read = None  # что сделать на сайте сразу после чтения записи

    def add_old(self, slug="staraya", **kw):
        post = self.add_post(slug=slug, marker=False, **{"title": "Кухни", **kw})
        post["author"] = 1
        return post

    def __call__(self, request):
        path, q = request.url.path, dict(request.url.params)
        if path.endswith("/echo-ai-connect/v1/settings"):
            self.requests.append(request)
            if isinstance(self.plugin, int):
                return httpx.Response(self.plugin, json={"code": "x"})
            return httpx.Response(200, json=self.plugin)
        if path.endswith("/wp/v2/posts") and request.method == "GET" and "slug" in q:
            self.requests.append(request)
            assert q["_fields"] == "id,link" and q["status"] == "publish"
            return httpx.Response(200, json=[{"id": p["id"], "link": p["link"]} for p in self.posts
                                             if p["slug"] == q["slug"] and p["status"] == "publish"])
        if path.endswith("/wp/v2/users/me"):
            self.requests.append(request)
            rights = {"publish_posts": True, "edit_others_posts": self.right}
            return httpx.Response(200, json={} if self.right is None else {"capabilities": rights})
        one = path.rsplit("/", 1)[-1]
        if not self.right and one.isdigit() and any(p["id"] == int(one) and p["author"] != 2 for p in self.posts):
            self.requests.append(request)
            return httpx.Response(403, json={"code": "rest_forbidden_context"})
        answer = super().__call__(request)
        if self.after_read and request.method == "GET" and one.isdigit():
            act, self.after_read = self.after_read, None
            act()
        return answer


@pytest.fixture(autouse=True)
def only_the_text_decides(monkeypatch):
    """Здесь решает принятый текст, отметка в плагине сама ничего не включает. Как включает: test_site_edit_default."""
    monkeypatch.setattr(se, "_old_by_access", lambda db, site_id: False)


@pytest.fixture
def fake():
    return OldSite()


def person(db, name, cid=None, role=None, platform=None):
    user = AppUser(yandex_uid=name, yandex_login=name, display_name="Человек", **({"platform_role": platform} if platform else {}))
    db.add(user)
    db.flush()
    if cid:
        db.add(Membership(user_id=user.id, client_id=cid, role=role))
    db.commit()
    return user.id


class World:
    """Клиент с доступом к WordPress, владелец, сотрудник и одна старая запись."""

    def __init__(self, db, fake, on=True, slug="kuhni"):
        self.db, self.fake = db, fake
        self.cid = make_client(db, slug=slug, site=SITE)
        self.owner = person(db, "owner-" + slug, self.cid, "owner")
        self.staff = person(db, "staff-" + slug, platform="admin")
        self.connect()
        self.post = fake.add_old("staraya-" + slug)
        self.url = self.post["link"]
        if on:
            self.allow()

    def connect(self, username="echo-ai", **kw):
        return wpc.save(self.db, self.cid, None, kw.get("url", SITE), username, PLAIN,
                        wpc.CheckResult(None, can_reconcile=True))

    @property
    def site(self):
        return site_of(self.db, self.cid)

    def allow(self, on=True, user=None, version=se.OLD_VERSION, seen=SITE):
        se.set_old_permission(self.db, client_id=self.cid, site=self.site, user_id=user or self.owner, on=on,
                              version=version, seen=seen)

    def propose(self, url=None, field="title", value=NEW):
        return se.propose(self.db, client_id=self.cid, site=self.site, user_id=self.staff, url=url or self.url,
                          field=field, value=value, editor=editor_for(self.fake))

    def act(self, fn, edit, user=None, staff=True, runner=None, **kw):
        if fn is not se.reject:
            kw.update(editor=editor_for(self.fake), runner=runner or se.InlineRunner())
        if fn is se.approve:
            kw.setdefault("sha", edit.before_sha)
        fn(self.db, client_id=self.cid, site=self.site, user_id=user or self.staff, edit_id=edit.id, staff=staff, **kw)
        return self.fresh(edit)

    def fresh(self, edit):
        self.db.expire_all()
        return self.db.get(SiteEdit, edit.id)

    def done(self, **kw):
        edit = self.act(se.approve, self.propose(**kw))
        assert (edit.status, edit.error) == ("verified", None)
        return edit

    def view(self, staff=True):
        return se.view(self.db, self.cid, self.site, staff=staff)


@pytest.fixture
def w(db, fake):
    return World(db, fake)


# ---------- разрешение ----------

def test_consent_text_is_pinned():
    """Текст согласия меняется только вместе с версией: прежние согласия с новым текстом не действуют."""
    src = (Path(__file__).resolve().parents[2] / "web/src/oldPosts.ts").read_text(encoding="utf-8")
    block = src.split("// old-posts-text:begin\n")[1].split("// old-posts-text:end")[0]
    assert '"%s"' % se.OLD_VERSION in block
    assert (se.OLD_VERSION, hashlib.sha256(block.encode()).hexdigest()) == ("2026-12-30.1",
        "2fa00f1147f36318ffd4a80ffa7ecf827ea25ba575e6b0950fc75f065c0a8196")


def test_without_the_new_permission_nothing_is_offered_and_the_site_is_not_asked(db, fake):
    w = World(db, fake, on=False)
    enable(db, w.cid)  # прежнее разрешение чужих записей не открывает
    fake.requests.clear()
    assert refused(w.propose) == "permission_off" and fake.requests == []
    assert w.view()["old"] == {"open": True, "enabled": False, "allowed": False, "auto": False, "text": False,
                               "retire": "permission_off", "current": False, "version": se.OLD_VERSION}


def test_new_permission_does_not_open_our_posts_for_the_client(db, fake, w):
    """И наоборот: согласие на старые записи не включает правку записей Echo AI, ее согласует владелец."""
    ours = fake.add_post(slug="nasha")
    row = pub(db, new_article(db, w.cid, slug="nasha"))
    row.status, row.external_id, row.url, row.target = "published", str(ours["id"]), ours["link"], "wordpress:client.example"
    db.commit()
    assert refused(propose_ours, db, fake, w.cid, row.id) == "permission_off"
    enable(db, w.cid)
    edit = propose_ours(db, fake, w.cid, row.id)
    for fn in (se.approve, se.reject):
        assert refused(w.act, fn, edit) == "not_found"  # согласует не сотрудник
    edit = w.act(se.approve, edit, user=w.owner, staff=False)
    assert edit.status == "verified" and refused(w.act, se.start_rollback, edit) == "not_found"
    assert [e["old"] for e in w.view()["edits"]] == [] and [e["old"] for e in w.view(staff=False)["edits"]] == [False]


@pytest.mark.parametrize("kw,code", [
    ({"version": "2026-12-23.1"}, "consent_outdated"), ({"version": None}, "consent_outdated"),
    ({"seen": "https://other.example"}, "site_changed"), ({"seen": None}, "site_changed")])
def test_permission_needs_the_current_text_and_the_site_it_was_shown_for(db, fake, kw, code):
    w = World(db, fake, on=False)
    assert refused(w.allow, **kw) == code and not se.old_enabled(db, w.site.id)


def test_permission_needs_working_access(db, fake):
    w = World(db, fake, on=False)
    wpc.revoke(db, w.cid, w.owner)
    assert refused(w.allow) == "no_access"


def test_accepted_text_of_an_older_version_stops_working(db, w):
    db.execute(update(SiteEditSetting).values(old_version="2026-12-01.1"))
    db.commit()
    assert refused(w.propose) == "permission_off" and w.view()["old"]["enabled"] is False


def test_switching_off_drops_offers_and_keeps_our_own_edits(db, fake, w):
    enable(db, w.cid)
    edit = w.propose()
    w.allow(on=False)
    assert (w.fresh(edit).status, w.fresh(edit).error) == ("rejected", "permission_off")
    assert se.enabled(db, w.site.id)
    # и наоборот: выключение прежней функции старых записей не касается
    w.allow()
    edit = w.propose()
    se.set_permission(db, client_id=w.cid, site=w.site, user_id=w.owner, on=False)
    assert w.fresh(edit).status == "proposed" and se.old_allowed(db, w.site.id)


def test_consent_given_before_a_break_is_not_revived(db, w):
    """Согласовали, правка стоит в очереди; владелец выключил и включил снова: прежнее согласие не действует."""
    edit = w.propose()

    class Later:
        def submit(self, fn):
            w.allow(on=False)
            w.allow()
            fn()
    edit = w.act(se.approve, edit, runner=Later())
    assert (edit.status, edit.error) == ("failed", "permission_off") and w.fake.writes == []


def test_second_yes_does_not_move_the_date(db, w):
    at = db.get(SiteEditSetting, w.site.id).old_at
    w.allow()
    assert db.get(SiteEditSetting, w.site.id, populate_existing=True).old_at == at
    assert db.scalar(select(func.count()).select_from(SiteEditEvent).where(SiteEditEvent.action == "old_on")) == 1


def test_new_owner_of_the_project_decides_again(db, w):
    db.execute(update(Membership).where(Membership.user_id == w.owner).values(role="member"))
    second = person(db, "second", w.cid, "owner")
    assert refused(w.propose) == "permission_off"
    w.allow(user=second)
    assert w.propose().status == "proposed"


@pytest.mark.parametrize("change", ["revoke", "login", "folder", "site"])
def test_other_access_or_site_takes_the_permission_back(db, fake, w, change):
    edit = w.propose()
    if change == "revoke":
        wpc.revoke(db, w.cid, w.owner)
        w.connect()
    elif change == "login":
        w.connect(username="drugoy")
    elif change == "folder":
        w.connect(url=SITE + "/blog")
    else:
        se.on_site_changed(db, w.cid, w.site, "https://drugoy.example", "wordpress", w.owner)
        db.commit()
    assert not se.old_enabled(db, w.site.id) and w.fresh(edit).status == "rejected"
    assert refused(w.propose) == "permission_off" and fake.writes == []


def test_new_password_of_the_same_user_keeps_the_permission(db, w):
    edit = w.propose()
    w.connect()
    assert se.old_allowed(db, w.site.id) and w.fresh(edit).status == "proposed"


# ---------- поиск записи по адресу ----------

@pytest.mark.parametrize("raw", [
    "https://client.example/staraya-kuhni", "client.example/staraya-kuhni/", "http://www.client.example/staraya-kuhni/",
    "  https://client.example/staraya-kuhni/?utm_source=ya#h2 "])
def test_address_as_people_paste_it(w, raw):
    edit = w.propose(url=raw)
    assert (edit.post_id, edit.post_url, edit.publication_id) == (w.post["id"], w.url, None)
    assert (edit.before_value, edit.after_value, edit.status) == ("Кухни", NEW, "proposed") and w.fake.writes == []


def test_cyrillic_address_and_html_ending(w):
    post = w.fake.add_old("кухня", link=SITE + "/%d0%ba%d1%83%d1%85%d0%bd%d1%8f.html")
    assert w.propose(url=SITE + "/кухня.html").post_id == post["id"]
    assert w.propose(url=SITE + "/%D0%BA%D1%83%D1%85%D0%BD%D1%8F.html", field="excerpt").post_id == post["id"]


@pytest.mark.parametrize("url,code", [
    ("https://other.example/staraya-kuhni/", "foreign_site"), ("https://client.example.evil.example/x/", "foreign_site"),
    ("https://client.example@evil.example/staraya-kuhni/", "foreign_site"), ("ftp://client.example/x/", "foreign_site"),
    ("https://client.example:8443/staraya-kuhni/", "foreign_site"), ("https://client.example/", "not_a_post"),
    ("https://[bad/x", "bad_url"), ("", "bad_url"), ("https://client.example/a b", "bad_url"),
    ("https://client.example/" + "x" * 1000, "bad_url"), ("https://client.example:99999/x", "bad_url")])
def test_wrong_address_is_refused_before_the_site(w, url, code):
    w.fake.requests.clear()
    assert refused(w.propose, url=url or " ") == code and w.fake.requests == []


def test_page_draft_translation_and_unknown_address_are_refused(w):
    fake = w.fake
    fake.add_old("chernovik", status="draft")
    fake.add_old("perevod", link=SITE + "/en/perevod/")
    fake.add_old("prosto", link=SITE + "/?p=77")
    fake.add_old("yazyk", link=SITE + "/yazyk/?lang=en")  # путь тот же, а запись это перевод
    for path in ("/chernovik/", "/perevod/", "/o-nas/", "/novosti/staraya-kuhni/", "/prosto/", "/yazyk/"):
        assert refused(w.propose, url=SITE + path) == "post_not_found", path
    fake.add_old("dvoynik")
    fake.add_old("dvoynik", link=SITE + "/en/dvoynik/")
    assert refused(w.propose, url=SITE + "/dvoynik/") == "ambiguous"
    assert fake.writes == []


@pytest.mark.parametrize("change,code", [
    ({"password": "x"}, "protected"), ({"type": "page"}, "not_a_post"), ({"status": "private"}, "not_published"),
    ({"link": SITE + "/drugoy/"}, "post_not_found")])
def test_record_itself_is_checked_too(w, change, code):
    """Список мог быть из кеша: решает сама запись."""
    listed = [{"id": w.post["id"], "link": w.url}]
    real = w.fake.__class__.__call__
    w.fake.__class__ = type("Cached", (OldSite,), {"__call__": lambda self, r: httpx.Response(200, json=listed)
                                                   if "slug" in r.url.params else real(self, r)})
    w.post.update(change)
    assert refused(w.propose) == code


def test_post_of_another_project_is_refused(db, fake, w):
    other = make_client(db, slug="other", site=SITE)
    row = pub(db, new_article(db, other, slug="staraya-kuhni"))
    row.status, row.external_id, row.url, row.target = "published", str(w.post["id"]), w.url, "wordpress:client.example"
    db.commit()
    assert refused(w.propose) == "other_project"


def test_access_without_the_tick_is_named_before_the_preview(db, w):
    w.fake.right = False
    assert refused(w.propose) == "no_right"
    assert db.scalar(select(func.count()).select_from(SiteEdit)) == 0 and w.fake.writes == []


@pytest.mark.parametrize("plugin", [404, 403, {"plugin": "echo-ai-connect", "version": "1.1.1"},
                                    {"plugin": "echo-ai-connect", "keeps_text": "1"}, {"plugin": "x", "keeps_text": True}, []])
def test_no_edit_until_the_plugin_promises_to_keep_the_text(w, plugin):
    edit, w.fake.plugin = w.propose(), plugin
    assert refused(w.propose, field="excerpt") == "plugin_needed"
    edit = w.act(se.approve, edit)  # плагин убрали после предпросмотра
    assert (edit.status, edit.error) == ("failed", "plugin_needed") and w.fake.writes == []


def test_plugin_answer_that_was_lost_stops_the_edit(w):
    edit, w.fake.plugin = w.propose(), 500
    assert refused(w.propose, field="excerpt") == "site_error"
    assert w.act(se.approve, edit).error == "read_server" and w.fake.writes == []


@pytest.mark.parametrize("field,was", [
    ("title", "Кухни<br>лофт"), ("title", "Цена < 100 и > 5"), ("excerpt", '<iframe src="https://v.example/1"></iframe>Видео')])
def test_value_that_wordpress_would_not_take_back_is_refused(db, w, field, was):
    """При возврате WordPress вычистил бы разметку: прежнего на сайте не осталось бы. Соседнее поле править можно."""
    w.post[field] = {"raw": was}
    other = "excerpt" if field == "title" else "title"
    assert refused(w.propose, field=field) == "has_markup"
    assert db.scalar(select(func.count()).select_from(SiteEdit)) == 0 and w.fake.writes == []
    edit = w.done(field=other)
    assert w.act(se.start_rollback, edit).status == "rolled_back" and w.post[field] == {"raw": was}


def test_markup_in_the_title_of_our_own_post_is_still_editable(db, fake, w):
    """Отказ has_markup только для старых записей: свою запись Echo AI исправляет, как и раньше."""
    enable(db, w.cid)
    ours = fake.add_post(slug="nasha", title="Цена < 100")
    row = pub(db, new_article(db, w.cid, slug="nasha"))
    row.status, row.external_id, row.url, row.target = "published", str(ours["id"]), ours["link"], "wordpress:client.example"
    db.commit()
    assert propose_ours(db, fake, w.cid, row.id).status == "proposed"


# ---------- правка и возврат ----------

def test_title_and_description_are_changed_and_returned(db, w):
    was = dict(w.post)
    title = w.done()
    short = w.done(field="excerpt", value="Размеры шкафов на одном листе")
    assert w.fake.writes == [{"title": NEW}, {"excerpt": "Размеры шкафов на одном листе"}]
    for edit in (short, title):
        assert w.act(se.start_rollback, edit).status == "rolled_back"
    assert {**w.post, "modified_gmt": ""} == {**was, "modified_gmt": ""}  # остальные поля те же
    roles = {(e.action, e.actor_role) for e in db.scalars(select(SiteEditEvent))}
    assert {("old_on", "client"), ("proposed", "admin"), ("approved", "admin"), ("rollback_start", "admin"),
            ("write", "system")} <= roles
    log = db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action == "site_edit.approved")).all()
    assert [r.actor_user_id for r in log] == [w.staff] * 2
    text = str([r.detail for r in log]) + str([e.detail for e in db.scalars(select(SiteEditEvent))])
    assert "client.example" not in text and "Кухни" not in text and NEW not in text


@pytest.mark.parametrize("field,value", [("content", {"raw": "другой текст"}), ("title", {"raw": "Другой"}),
                                         ("excerpt", {"raw": "другое"}), ("tags", [5]), ("sticky", True)])
def test_change_in_the_same_second_stops_the_write(w, field, value):
    edit = w.propose()
    w.post[field] = value  # modified_gmt прежняя: правка владельца в ту же секунду
    edit = w.act(se.approve, edit)
    assert (edit.status, edit.error) == ("stale", "changed_on_site") and w.fake.writes == []


@pytest.mark.parametrize("change,code", [({"password": "x"}, "protected"), ({"status": "draft"}, "not_published"),
                                         ({"link": SITE + "/novyy/"}, "address_changed")])
def test_post_hidden_or_moved_after_the_preview_is_not_touched(w, change, code):
    edit, undo = w.propose(), w.done(field="excerpt", value="Описание")
    w.post.update(change)
    assert w.act(se.approve, edit).error == code
    back = w.act(se.start_rollback, undo)
    assert (back.status, back.error) == ("verified", code) and len(w.fake.writes) == 1


def test_site_that_spoiled_the_text_gets_its_title_back(w):
    w.fake.fail_update = "mangle_once"
    edit = w.act(se.approve, w.propose())
    assert (edit.status, edit.error) == ("failed", "mismatch") and w.post["title"] == {"raw": "Кухни"}


def test_return_needs_the_plugin_and_the_permission(db, w):
    edit = w.done()
    plugin, w.fake.plugin = w.fake.plugin, 404
    back = w.act(se.start_rollback, edit)
    assert (back.status, back.error) == ("verified", "plugin_needed") and len(w.fake.writes) == 1
    w.fake.plugin = plugin
    w.allow(on=False)
    assert refused(w.act, se.start_rollback, edit) == "permission_off"
    # владелец вернет и после выключения: это его запись
    assert w.act(se.start_rollback, edit, user=w.owner, staff=False).status == "rolled_back"


def test_lost_answer_is_checked_by_staff(w):
    w.fake.fail_update = "timeout_after"
    edit = w.act(se.approve, w.propose())
    assert (edit.status, edit.error) == ("verified", "reply_lost")
    offer, w.fake.fail_update = w.propose(field="excerpt", value="Описание"), "timeout_before"
    edit = w.act(se.approve, offer)
    assert (edit.status, edit.error) == ("unknown", "reply_unconfirmed")
    w.fake.fail_update = None
    later(w.db)
    assert w.act(se.start_check, edit).error == "not_applied"


def test_owner_does_not_decide_on_offers_and_sees_only_what_reached_the_site(db, w):
    edit = w.propose()
    for fn in (se.approve, se.reject):
        assert refused(w.act, fn, edit, user=w.owner, staff=False) == "not_found"
    assert w.view(staff=False)["edits"] == [] and [e["can_approve"] for e in w.view()["edits"]] == [True]
    assert w.act(se.reject, edit).error == "staff"
    w.done()
    shown = w.view(staff=False)
    assert [(e["old"], e["publication_id"], e["status"]) for e in shown["edits"]] == [(True, None, "verified")]
    assert {e["actor"] for e in shown["journal"]} == {"client", "system"}


def test_limits_are_shared_with_our_own_edits(db, w, monkeypatch):
    monkeypatch.setattr(se, "MAX_PER_DAY", 1)
    edit = w.propose()
    assert refused(w.propose) == "already_proposed"
    w.done(field="excerpt", value="Описание")
    assert refused(w.act, se.approve, edit) == "daily_limit"


def test_stopped_client_is_not_edited(db, w):
    edit, undo = w.propose(), w.done(field="excerpt", value="Описание")
    w.fake.writes.clear()
    db.execute(update(Client).where(Client.id == w.cid).values(status="suspended"))
    db.commit()
    for call in (w.propose, lambda: w.act(se.approve, edit), lambda: w.act(se.start_rollback, undo)):
        assert refused(call) == "service_hold"
    assert w.fake.writes == []


@pytest.mark.parametrize("reason", ["db_identity_changed", "run_gap", "other_base", "no_row"])
def test_restored_database_stops_edits_by_button(db, w, reason):
    """База из копии (Issue #1811): снятое потом разрешение и сделанные правки она не помнит. Опознание чужое, а
    публикатор еще не запускался, или строки запрета нет: то же самое."""
    edit, undo, lost = w.propose(), w.done(field="excerpt", value="Описание"), unsure(w)
    w.fake.requests.clear()
    if reason == "other_base":
        db.execute(text("UPDATE publisher_guard SET db_identity = 'x'"))
        db.commit()
    elif reason == "no_row":
        db.execute(text("DELETE FROM publisher_guard"))
        db.commit()
    else:
        restore_hold(db, reason)
    calls = (lambda: w.propose(field="excerpt", value="Другое"), lambda: w.act(se.approve, edit),
             lambda: w.act(se.start_rollback, undo), lambda: w.act(se.start_check, lost),
             lambda: w.act(se.start_rollback, undo, user=w.owner, staff=False))
    for call in calls:
        assert refused(call) == "restore_hold"
    assert w.fake.requests == [] and w.fresh(edit).status == "proposed" and w.fresh(undo).status == "verified"
    assert w.view()["edits"] and w.act(se.reject, edit).status == "rejected"  # экран и отказ сайта не касаются
    if reason in ("db_identity_changed", "run_gap"):
        restore_hold(db, None)
        assert w.act(se.start_rollback, undo).status == "rolled_back"


def unsure(w):
    """Правка с неизвестным исходом на другой записи."""
    offer, w.fake.fail_update = w.propose(url=w.fake.add_old("drugaya")["link"]), "timeout_before"
    edit = w.act(se.approve, offer)
    w.fake.fail_update = None
    assert edit.status == "unknown"
    return edit


@pytest.mark.parametrize("when", ["queue", "read", "lock"])
def test_hold_turned_on_while_the_action_waits_or_reads(db, w, when, monkeypatch):
    """Запрет включили после нажатия: до записи на сайт действие не доходит, вернуть и согласовать можно потом."""
    undo = w.done(field="excerpt", value="Описание")
    edit = w.propose()
    w.fake.writes.clear()
    lock = se._lock

    def hold_then_lock(db_, *args):
        monkeypatch.setattr(se, "_lock", lock)
        restore_hold(db)
        lock(db_, *args)

    class Later:
        def submit(self, fn):
            if when == "queue":
                restore_hold(db)
            elif when == "lock":  # запись прочитана, действие ждет замок сайта перед самой записью
                monkeypatch.setattr(se, "_lock", hold_then_lock)
            else:
                w.fake.after_read = lambda: restore_hold(db)
            fn()

    for fn, one, status in ((se.approve, edit, "failed"), (se.start_rollback, undo, "verified")):
        got = w.act(fn, one, runner=Later())
        assert (got.status, got.error) == (status, "restore_hold") and w.fake.writes == []
        restore_hold(db, None)


def test_deletion_request_stops_edits(db, w):
    edit = w.propose()
    db.add(DeletionRequest(client_id=w.cid, client_ref=str(w.cid)))
    db.commit()
    assert refused(w.propose) == "service_hold" and refused(w.act, se.approve, edit) == "service_hold"


def test_edits_of_another_client_are_not_reachable(db, fake, w):
    other = World(db, fake, slug="shkafy")
    edit = w.propose()
    for fn in (se.approve, se.reject, se.start_rollback, se.start_check):
        assert refused(other.act, fn, edit) == "not_found"
    assert other.view()["edits"] == []
    other.allow(on=False)
    assert se.old_allowed(db, w.site.id) and w.fresh(edit).status == "proposed"


def test_two_offers_at_once_leave_one(db, fake, w):
    from sqlalchemy.orm import Session
    codes = []

    def go():
        with Session(db.get_bind()) as s:
            try:
                se.propose(s, client_id=w.cid, site=site_of(s, w.cid), user_id=w.staff, url=w.url, field="title", value=NEW,
                           editor=editor_for(fake))
                codes.append("ok")
            except se.Refused as e:
                codes.append(e.code)
    threads = [threading.Thread(target=go) for _ in range(3)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert codes.count("ok") == 1 and set(codes) <= {"ok", "already_proposed", "busy"}


# ---------- маршруты ----------

def test_routes(web, db, gw, fake):
    def factory(creds):
        return WordPressAdapter(creds, marker_secret=SECRET, transport=httpx.MockTransport(fake), resolver=resolve_public)
    app.dependency_overrides[wpc.get_checker] = lambda: wpc.Checker(factory)
    app.dependency_overrides[se.get_editor] = lambda: se.Editor(factory)
    app.dependency_overrides[se.get_runner] = lambda: se.InlineRunner()
    try:
        _routes(web, db, gw, fake)
    finally:
        for dep in (wpc.get_checker, se.get_editor, se.get_runner):
            app.dependency_overrides.pop(dep, None)


def _routes(web, db, gw, fake):
    fake.caps = {**fake.caps, "edit_others_posts": True}
    sign_in(web)
    assert web.put("/api/site", json={"url": "client.example", "engine": "wordpress"}, headers=H).status_code == 200
    access = {"username": "echo-ai", "app_password": "abcd EFGH 1234 ijkl MNOP 5678", "path": ""}
    assert web.put("/api/connections/wordpress", json=access, headers=H).status_code == 200
    cid = web.get("/api/me").json()["client"]["id"]
    post, base = fake.add_old(), "/api/admin/clients/%s/site-edit" % cid
    assert web.get(base).status_code == 403 and web.put("/api/site/edit/old-posts", json=ON).status_code == 403
    bad = web.put("/api/site/edit/old-posts", json={**ON, "version": "x"}, headers=H)
    assert (bad.status_code, bad.json()) == (409, {"error": "consent_outdated"})

    gw.info = y.YandexUser("7007", "sotrudnik", "Сотрудник")
    staff = TestClient(app, follow_redirects=False)
    sign_in(staff)
    db.execute(update(AppUser).where(AppUser.yandex_uid == "7007").values(platform_role="super_admin"))
    db.commit()
    offer = {"url": post["link"], "field": "title", "value": NEW}
    r = staff.post(base + "/proposals", json=offer, headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "permission_off"})
    ok = web.put("/api/site/edit/old-posts", json=ON, headers=H)
    assert ok.status_code == 200 and ok.json()["old"] == {
        "open": True, "enabled": True, "allowed": True, "auto": True, "text": True,
        "retire": "retire_tick", "current": True, "version": se.OLD_VERSION}
    assert staff.post(base + "/proposals", json=offer).status_code == 403  # без Origin
    seen = staff.post(base + "/proposals", json=offer, headers=H).json()
    edit = seen["edits"][0]
    assert seen["old"]["allowed"] and (edit["before"], edit["after"], edit["can_approve"]) == ("Кухни", NEW, True)
    assert web.post("/api/site/edit/%s/approve" % edit["id"], json={"before_sha": edit["before_sha"]},
                    headers=H).status_code == 404
    r = staff.post("%s/%s/approve" % (base, edit["id"]), json={"before_sha": "0" * 64}, headers=H)
    assert r.json() == {"error": "preview_changed"}
    r = staff.post("%s/%s/approve" % (base, edit["id"]), json={"before_sha": edit["before_sha"]}, headers=H)
    assert r.json()["edits"][0]["status"] == "verified" and post["title"] == {"raw": NEW}
    r = staff.post("%s/%s/check" % (base, edit["id"]), headers=H)
    assert r.json() == {"error": "wrong_state"}
    r = staff.post("%s/%s/rollback" % (base, edit["id"]), headers=H)
    assert r.json()["edits"][0]["status"] == "rolled_back" and post["title"] == {"raw": "Кухни"}
    again = staff.post(base + "/proposals", json=offer, headers=H).json()["edits"][0]
    r = staff.post("%s/%s/reject" % (base, again["id"]), headers=H)
    assert r.json()["edits"][0]["status"] == "rejected"
    assert staff.get("/api/admin/clients/nope/site-edit").status_code == 404
    off = web.put("/api/site/edit/old-posts", json={"enabled": False}, headers=H)
    assert off.json()["old"]["enabled"] is False


# ---------- найдено самопроверкой ----------

def during(fake, tail, act):
    """Сделать act, пока сайт отвечает на запрос с таким концом пути."""
    real = type(fake).__call__
    done = []

    def call(request):
        answer = real(fake, request)
        if request.url.path.endswith(tail) and not done:
            done.append(1)
            act()
        return answer
    return call


def with_site(w, call, fn, edit, **kw):
    fn(w.db, client_id=w.cid, site=w.site, user_id=w.staff, edit_id=edit.id, staff=True, runner=se.InlineRunner(),
       editor=editor_for(call), **kw)
    return w.fresh(edit)


def test_our_article_is_not_an_old_post(db, fake, w):
    """Ее согласует владелец: ни по строке публикации, ни по метке в тексте сотрудник ее не берет."""
    ours = fake.add_post(slug="nasha")
    assert refused(w.propose, ours["link"]) == "our_post"  # метка есть, публикации нет
    bare = fake.add_old("nasha-bez-metki")
    row = pub(db, new_article(db, w.cid, slug="nasha"))
    row.status, row.external_id, row.url, row.target = "published", str(bare["id"]), bare["link"], "wordpress:client.example"
    db.commit()
    assert refused(w.propose, bare["link"]) == "our_post"


@pytest.mark.parametrize("target", ["wordpress:client.example", "wordpress:www.client.example"])
def test_post_of_another_client_is_seen_with_and_without_www(db, fake, w, target):
    other = make_client(db, slug="sosed", site="https://www.client.example")
    row = pub(db, new_article(db, other, slug="chuzhaya"))
    row.status, row.external_id, row.url, row.target = "published", str(w.post["id"]), w.url, target
    db.commit()
    assert refused(w.propose) == "other_project"


def owner_writes(w):
    w.post["title"], w.post["modified_gmt"] = {"raw": "Написал владелец"}, "2026-12-24T12:00:00"


def test_owner_change_while_we_ask_the_plugin_is_not_overwritten(w, fake):
    edit = w.propose()
    call = during(fake, "/v1/settings", lambda: owner_writes(w))
    assert with_site(w, call, se.approve, edit, sha=edit.before_sha).status == "stale"
    assert w.post["title"]["raw"] == "Написал владелец"
    w.post["title"] = {"raw": "Кухни"}
    edit = w.done()
    call = during(fake, "/v1/settings", lambda: owner_writes(w))
    edit = with_site(w, call, se.start_rollback, edit)
    assert (edit.status, edit.error, w.post["title"]["raw"]) == ("verified", "changed_since", "Написал владелец")


def writes(fake):
    return [r for r in fake.requests if r.method == "POST"]


@pytest.mark.parametrize("off", ["switch", "access"])
def test_permission_withdrawn_during_the_last_read_stops_the_write(w, fake, off):
    def withdraw():
        with session_factory()() as other:
            if off == "switch":
                se.set_old_permission(other, client_id=w.cid, site=site_of(other, w.cid), user_id=w.owner, on=False)
            else:
                wpc.revoke(other, w.cid, w.owner)
                other.commit()
    tail = "/posts/%d" % w.post["id"]
    edit = w.propose()
    edit = with_site(w, during(fake, tail, withdraw), se.approve, edit, sha=edit.before_sha)
    assert (edit.status, edit.error) == ("failed", "permission_off") and writes(fake) == []
    if off == "access":
        w.connect()
    w.allow()
    edit = w.done()
    before = len(writes(fake))
    edit = with_site(w, during(fake, tail, withdraw), se.start_rollback, edit)
    assert (edit.status, edit.error, len(writes(fake))) == ("verified", "permission_off", before)


def off_switch(w, s):
    se.set_old_permission(s, client_id=w.cid, site=site_of(s, w.cid), user_id=w.owner, on=False)


def off_access(w, s):
    wpc.revoke(s, w.cid, w.owner)


def off_login(w, s):
    wpc.save(s, w.cid, None, SITE, "drugoy", PLAIN, wpc.CheckResult(None, can_reconcile=True))


def in_own_session(work):
    def run():
        with session_factory()() as s:
            return work(s)
    return run


@pytest.mark.parametrize("off", [off_switch, off_access, off_login])
def test_permission_is_not_withdrawn_between_its_check_and_the_write(db, w, fake, off):
    """Разрешение проверено, запись вот-вот начнется: снятие ждет, и после «снято» на сайт ничего не уходит."""
    edit, jobs = w.propose(), []
    w.act(se.approve, edit, runner=type("Later", (), {"submit": lambda self, fn: jobs.append(fn)})())
    meet(db, jobs[0], r"^UPDATE site_edit SET .*snapshot", in_own_session(lambda s: off(w, s)))
    assert w.fresh(edit).status == "verified" and len(writes(fake)) == 1
    log = db.scalars(select(SiteEditEvent.action).order_by(SiteEditEvent.id)).all()
    assert log.index("write") < log.index("old_off")


@pytest.mark.parametrize("off", [off_switch, off_access, off_login])
def test_offer_saved_while_the_permission_goes_away_does_not_stay_open(db, w, fake, off):
    offer = in_own_session(lambda s: se.propose(s, client_id=w.cid, site=site_of(s, w.cid), user_id=w.staff, url=w.url,
                                                field="title", value=NEW, editor=editor_for(fake)))
    meet(db, offer, r"^INSERT INTO site_edit ", in_own_session(lambda s: off(w, s)))
    db.expire_all()
    assert db.scalars(select(SiteEdit.status)).all() == ["rejected"]


def test_permission_withdrawn_while_the_preview_is_read_leaves_no_offer(db, w, fake):
    fake.after_read = in_own_session(lambda s: off_switch(w, s))
    assert refused(w.propose) == "permission_off"
    assert db.scalar(select(func.count()).select_from(SiteEdit)) == 0


def test_without_permission_staff_does_not_even_read_and_the_owner_still_can(w, fake):
    edit = w.done()
    w.db.execute(update(SiteEdit).where(SiteEdit.id == edit.id).values(status="unknown", phase="apply"))
    w.db.commit()
    w.allow(on=False)
    fake.requests.clear()
    assert refused(w.act, se.start_check, edit) == "permission_off" and fake.requests == []
    assert w.view()["edits"][0]["can_check"] is False and w.view(staff=False)["edits"][0]["can_check"] is True
    assert w.act(se.start_check, edit, user=w.owner, staff=False).status == "verified"
    assert w.view()["edits"][0]["can_rollback"] is False and w.view(staff=False)["edits"][0]["can_rollback"] is True


def test_owner_does_not_see_what_never_reached_the_site(w, fake):
    edit = w.propose()
    fake.plugin = 404
    assert w.act(se.approve, edit).error == "plugin_needed"
    fake.plugin = {"plugin": "echo-ai-connect", "version": "1.2.0", "keeps_text": True}
    w.propose(field="excerpt")
    w.allow(on=False)  # предложение снято: владелец о нем не знал
    seen = w.view(staff=False)
    assert seen["edits"] == [] and [e["action"] for e in seen["journal"]] == ["old_off", "old_on"]
    assert len(w.view()["edits"]) == 2


@pytest.mark.parametrize("tail,code", [
    ("?lang=en", "query_address"), ("?p=999", "query_address"), ("?preview=true&utm_source=x", "query_address"), ("?lang=", "query_address")])
def test_other_parameters_are_refused(w, tail, code):
    assert refused(w.propose, w.url + tail) == code


def test_default_port_and_ad_marks_are_the_same_address(w):
    url = w.url.replace("client.example", "client.example:443") + "?yclid=1&utm_term=&gclid=2"
    assert w.propose(url).post_url == w.url


def test_too_long_address_of_the_post_is_a_clear_refusal(w, fake):
    post = fake.add_old("dlinnaya")
    post["link"] = SITE + "/" + "%D0%B6" * 170 + "/dlinnaya/"
    assert refused(w.propose, SITE + "/" + "ж" * 170 + "/dlinnaya/") == "bad_url"


def test_offers_of_staff_do_not_wait_for_the_client_in_results(w):
    from datetime import date

    from echo_api import echo_results
    w.propose()
    assert echo_results._planned(w.db, w.cid, date(2026, 12, 24))["edits_waiting"] == 0


def test_results_count_old_posts_by_address(db, w, fake):
    from datetime import date

    from echo_api import echo_results
    w.done()
    w.done(field="excerpt")  # та же страница
    w.done(url=fake.add_old("vtoraya")["link"])
    assert echo_results._improved(db, w.cid, w.site, (date(2020, 1, 1), date(2100, 1, 1)))["total"] == 2
