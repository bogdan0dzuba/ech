"""Безопасная правка сайта клиента (Issue #365, решение 109): адаптер и ядро против поддельного WordPress.

Сайт поддельный (повторяет REST записи WordPress), база настоящая (PostgreSQL). Настоящих запросов нет.
Главные утверждения: нет разрешения = нет запроса к сайту; прежнее значение сохранено до записи; после записи сверка,
иначе откат; откат возвращает прежнее; предел останавливает; чужие записи не правятся; в журнале нет секретов."""
import base64
import json
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from test_publisher import SECRET, make_client, make_user, new_article, pub
from test_publishing_wordpress import FakeWordPress, mark, resolve_public

from echo_api import site_edit as se
from echo_api import wp_credentials as wpc
from echo_api.models import AppUser, Client, Publication, Site, SiteEdit, SiteEditEvent, SiteEditSetting, now
from echo_api.publishing.channels import WordPressChannel, wordpress_target
from echo_api.publishing.wordpress import EditError, WordPressAdapter, WordPressCredentials

SITE = "https://client.example"
PLAIN = "abcdEFGH1234ijklMNOP5678"
AUTHOR_CAPS = {"edit_posts": True, "publish_posts": True, "edit_published_posts": True}
KEY = "echo-%s-%s"


class EditSite(FakeWordPress):
    """Поддельный WordPress с записями в context=edit: GET и POST /posts/<id>. Режимы сбоев задают тесты."""

    def __init__(self):
        super().__init__()
        self.expect_auth = ("echo-ai", PLAIN)
        self.caps = dict(AUTHOR_CAPS)
        self.fail_update = None   # None | 'timeout_after' | 'timeout_before' | 'connect' | 'ignore' | 'mangle' | 'mangle_once' | http-код
        self.fail_one = None      # None | 'connect' | http-код | 'html' | 'nodata' (GET записи)
        self.fail_one_after = None  # то же, но только после первой записи (проверка после правки)
        self.tick = 0
        self.writes = []          # тела POST записей
        self.reads = 0

    def add_post(self, slug="kak-vybrat", title="Как выбрать кухню", excerpt="", content="<p>Текст статьи</p>",
                 status="publish", marker=True, link=None):
        pid = len(self.posts) + 10
        raw = (mark(KEY % (slug, slug)) + "\n" if marker else "") + content
        post = {"id": pid, "slug": slug, "status": status, "content": {"raw": raw}, "author": 2, "meta": {}, "type": "post",
                "link": link or "%s/%s/" % (SITE, slug), "title": {"raw": title}, "excerpt": {"raw": excerpt},
                "categories": [1], "modified_gmt": self._stamp()}
        self.posts.append(post)
        return post

    def _stamp(self):
        self.tick += 1
        return "2026-12-15T10:%02d:%02d" % (self.tick // 60, self.tick % 60)

    def edit_by_client(self, post, **fields):
        """Клиент поправил запись в админке WordPress."""
        for k, v in fields.items():
            post[k] = {"raw": v}
        post["modified_gmt"] = self._stamp()

    def view(self, p):
        return {"id": p["id"], "status": p["status"], "type": p["type"], "link": p["link"], "slug": p["slug"],
                "modified_gmt": p["modified_gmt"], "title": {"raw": p["title"]["raw"], "rendered": p["title"]["raw"]},
                "excerpt": {"raw": p["excerpt"]["raw"]}, "content": {"raw": p["content"]["raw"]},
                "categories": p["categories"], "author": p["author"], "tags": p.get("tags", []),
                "featured_media": p.get("featured_media", 0), "password": p.get("password", ""),
                "sticky": p.get("sticky", False), "date_gmt": p.get("date_gmt", "2026-12-01T10:00:00")}

    def __call__(self, request):
        m = re.fullmatch(r".*/wp-json/wp/v2/posts/(\d+)", request.url.path)
        if not m:
            return super().__call__(request)
        self.requests.append(request)
        user, _, pw = base64.b64decode(request.headers.get("authorization", "Basic ")[6:]).decode().partition(":")
        if (user, pw) != self.expect_auth:
            return httpx.Response(401, json={"code": "incorrect_password"})
        post = next((p for p in self.posts if p["id"] == int(m.group(1))), None)
        if post is None:
            return httpx.Response(404, json={"code": "rest_post_invalid_id"})
        if request.method == "GET":
            return self._get_one(post)
        return self._update(request, post)

    def _get_one(self, post):
        self.reads += 1
        for mode in (self.fail_one, self.fail_one_after if self.writes else None):
            if mode == "connect":
                raise httpx.ConnectError("boom")
            if isinstance(mode, int):
                return httpx.Response(mode, json={"code": "x"})
            if mode == "html":
                return httpx.Response(200, text="<html>WAF</html>")
            if mode == "nodata":  # ответ без полей context=edit
                return httpx.Response(200, json={"id": post["id"], "title": {"rendered": "x"}})
        return httpx.Response(200, json=self.view(post))

    def _update(self, request, post):
        data = json.loads(request.content)
        self.writes.append(data)
        mode = self.fail_update
        if mode == "connect":
            raise httpx.ConnectError("refused")
        if mode == "timeout_before":
            raise httpx.ReadTimeout("slow")
        if isinstance(mode, int):
            return httpx.Response(mode, json={"code": "rest_cannot_edit", "message": "secret " + PLAIN})
        if mode != "ignore":
            for k, v in data.items():
                if k in ("title", "excerpt"):
                    post[k] = {"raw": v}
            if mode == "recat":  # плагин заодно меняет рубрики
                post["categories"] = [1, 7]
            if mode == "reslug":
                post["slug"] = post["slug"] + "-2"
            if mode == "tags":  # плагин заодно ставит метки
                post["tags"] = [5]
            if mode == "password":  # плагин закрывает запись паролем
                post["password"] = "x"
            if mode in ("mangle", "mangle_once"):  # сайт заодно портит текст записи
                post["content"] = {"raw": post["content"]["raw"] + "<p>лишнее</p>"}
                if mode == "mangle_once":
                    self.fail_update = None
            post["modified_gmt"] = self._stamp()
        if mode == "timeout_after":
            raise httpx.ReadTimeout("правка принята, ответ потерян")
        return httpx.Response(200, json=self.view(post))

    def posted(self):
        return [r for r in self.requests if r.method == "POST"]


@pytest.fixture
def fake():
    return EditSite()


def editor_for(fake):
    def factory(creds):
        return WordPressAdapter(creds, marker_secret=SECRET, transport=httpx.MockTransport(fake), resolver=resolve_public)
    return se.Editor(factory)


class Hold:
    """Работа не стартует (поток завис или стоит в очереди): слот процесса возвращаем сами."""

    def submit(self, fn):
        se.release_job()


def setup_client(db, fake, slug="kuhni", **post):
    """Клиент на WordPress с действующим доступом и одной опубликованной нами записью."""
    cid = make_client(db, slug=slug, site=SITE)
    wpc.save(db, cid, None, SITE, "echo-ai", PLAIN, wpc.CheckResult(None))
    p = fake.add_post(slug="kak-vybrat-" + slug, **post)
    aid = new_article(db, cid, slug="kak-vybrat-" + slug)
    row = pub(db, aid)
    row.status, row.external_id, row.url, row.target, row.published_at = (
        "published", str(p["id"]), p["link"], "wordpress:client.example", now())
    db.commit()
    return cid, row.id, p


def site_of(db, cid):
    return db.scalar(select(Site).where(Site.client_id == cid))


def enable(db, cid, user=None):
    se.set_permission(db, client_id=cid, site=site_of(db, cid), user_id=user, on=True, seen=SITE)


def propose(db, fake, cid, pid, field="title", value="Как выбрать кухню: таблица размеров", **kw):
    return se.propose(db, client_id=cid, site=site_of(db, cid), user_id=None, publication_id=pid, field=field, value=value,
                      basis=kw.pop("basis", "manual"), editor=editor_for(fake))


def approve(db, fake, cid, edit, runner=None, sha=None):
    r = se.approve(db, client_id=cid, site=site_of(db, cid), user_id=None, edit_id=edit.id, sha=sha or edit.before_sha,
                   editor=editor_for(fake), runner=runner or se.InlineRunner())
    return r


def reload(db, edit):
    db.expire_all()
    return db.get(SiteEdit, edit.id)


def actions(db, edit):
    db.expire_all()
    return [(e.action, e.outcome) for e in db.scalars(select(SiteEditEvent).where(SiteEditEvent.edit_id == edit.id)
                                                      .order_by(SiteEditEvent.id))]


def refused(fn, *a, **kw):
    with pytest.raises(se.Refused) as e:
        fn(*a, **kw)
    return e.value.code


def later(db):
    """Прошло SETTLE с последней записи на сайт: запоздавший запрос уже не ляжет."""
    db.execute(update(SiteEditEvent).where(SiteEditEvent.outcome == "sent").values(at=SiteEditEvent.at - se.SETTLE))
    db.commit()


def ready(db, fake, **post):
    """Клиент с включенной функцией и готовым предложением."""
    cid, pid, p = setup_client(db, fake, **post)
    enable(db, cid)
    edit = propose(db, fake, cid, pid)
    return cid, pid, p, edit


# ---------- сверка ссылки записи с ссылкой публикации ----------

@pytest.mark.parametrize("a,b,same", [
    ("https://client.example/x/", "https://client.example/x", True),
    ("https://CLIENT.example/x/", "https://client.example/x/", True),
    ("http://client.example/x/", "http://client.example/x/", False),   # только https, даже если обе ссылки одинаковы
    ("http://client.example/x/", "https://client.example/x/", False),
    ("https://client.example:8443/x/", "https://client.example/x/", False),
    ("https://other.example/x/", "https://client.example/x/", False),
    ("https://client.example/x/?p=1", "https://client.example/x/", False),
    ("", "https://client.example/x/", False),
])
def test_same_url_requires_https_host_port_path(a, b, same):
    assert se._same_url(a, b) is same


# ---------- адаптер: чтение и правка одной записи ----------

def make_adapter(fake):
    creds = WordPressCredentials(SITE, "echo-ai", PLAIN)
    return WordPressAdapter(creds, marker_secret=SECRET, transport=httpx.MockTransport(fake), resolver=resolve_public)


def test_adapter_read_post_parses_state_without_sending_body(fake):
    p = fake.add_post(excerpt="Описание")
    st = make_adapter(fake).read_post(p["id"])
    assert (st.post_id, st.status, st.type, st.title, st.excerpt) == (p["id"], "publish", "post", "Как выбрать кухню", "Описание")
    assert st.has_marker and st.categories == (1,) and len(st.content_sha256) == 64
    req = fake.requests[-1]
    assert req.method == "GET" and not req.content and req.url.params["context"] == "edit"


def test_adapter_post_without_our_marker_is_reported(fake):
    p = fake.add_post(marker=False)
    assert make_adapter(fake).read_post(p["id"]).has_marker is False


def test_adapter_update_sends_exactly_one_field(fake):
    p = fake.add_post()
    make_adapter(fake).update_post(p["id"], "title", "Новый заголовок")
    assert fake.writes == [{"title": "Новый заголовок"}]
    make_adapter(fake).update_post(p["id"], "excerpt", "Описание")
    assert fake.writes[-1] == {"excerpt": "Описание"}


@pytest.mark.parametrize("field", ["content", "status", "slug", "categories", "author", "", None])
def test_adapter_update_refuses_other_fields_without_request(fake, field):
    p = fake.add_post()
    with pytest.raises(ValueError):
        make_adapter(fake).update_post(p["id"], field, "x")
    assert fake.requests == []


@pytest.mark.parametrize("bad", [0, -1, "10", None, True, 1.5])
def test_adapter_post_id_must_be_positive_int(fake, bad):
    with pytest.raises(ValueError):
        make_adapter(fake).read_post(bad)
    with pytest.raises(ValueError):
        make_adapter(fake).update_post(bad, "title", "x")
    assert fake.requests == []


@pytest.mark.parametrize("mode,code", [(401, "auth"), (403, "forbidden"), (404, "not_found"), (429, "rate_limited"),
                                      (500, "server"), ("connect", "network"), ("html", "unexpected"), ("nodata", "unexpected")])
def test_adapter_read_errors_have_codes_and_no_secrets(fake, mode, code):
    p = fake.add_post()
    fake.fail_one = mode
    with pytest.raises(EditError) as e:
        make_adapter(fake).read_post(p["id"])
    assert e.value.code == code and e.value.sent is False
    assert PLAIN not in repr(e.value) and PLAIN not in str(e.value) and e.value.__cause__ is None


def test_adapter_write_sent_flag(fake):
    p = fake.add_post()
    for mode, code, sent in [("connect", "network", False), ("timeout_before", "no_reply", True), (403, "forbidden", False),
                             (500, "server", True)]:
        fake.fail_update = mode
        with pytest.raises(EditError) as e:
            make_adapter(fake).update_post(p["id"], "title", "x")
        assert (e.value.code, e.value.sent) == (code, sent), mode
        assert PLAIN not in repr(e.value) and e.value.__cause__ is None and e.value.__context__ is None


def test_adapter_blocks_internal_address_before_any_request(fake):
    p = fake.add_post()
    adapter = WordPressAdapter(WordPressCredentials(SITE, "echo-ai", PLAIN), marker_secret=SECRET,
                               transport=httpx.MockTransport(fake), resolver=lambda h, port: ["10.0.0.5"])
    with pytest.raises(EditError) as e:
        adapter.read_post(p["id"])
    assert e.value.code == "blocked" and fake.requests == []


# ---------- нет разрешения: нет запросов к сайту ----------

def test_default_is_off_and_nothing_touches_the_site(db, fake):
    cid, pid, p = setup_client(db, fake)
    assert se.view(db, cid, site_of(db, cid))["enabled"] is False
    assert refused(propose, db, fake, cid, pid) == "permission_off"
    assert fake.requests == [] and db.scalar(select(func.count()).select_from(SiteEdit)) == 0


def test_permission_needs_wordpress_and_active_access(db, fake):
    cid = make_client(db, slug="noaccess", site=SITE)
    assert refused(se.set_permission, db, client_id=cid, site=site_of(db, cid), user_id=None, on=True, seen=SITE) == "no_access"
    db.execute(text("UPDATE site SET engine = 'tilda'"))
    db.commit()
    db.expire_all()
    assert refused(se.set_permission, db, client_id=cid, site=site_of(db, cid), user_id=None, on=True, seen=SITE) == "not_wordpress"
    assert refused(se.set_permission, db, client_id=cid, site=None, user_id=None, on=True, seen=SITE) == "no_site"
    assert fake.requests == []


def test_approval_after_permission_withdrawn_sends_nothing(db, fake):
    cid, pid, p, edit = ready(db, fake)
    n = len(fake.requests)
    se.set_permission(db, client_id=cid, site=site_of(db, cid), user_id=None, on=False)
    assert reload(db, edit).status == "rejected" and reload(db, edit).error == "permission_off"  # предложение снято
    assert refused(approve, db, fake, cid, edit) == "not_proposed"
    assert len(fake.requests) == n and fake.writes == []


def test_permission_off_between_approval_and_write_stops_before_write(db, fake):
    cid, pid, p, edit = ready(db, fake)
    approve(db, fake, cid, edit, runner=Hold())  # занято, поток не пошел
    se.set_permission(db, client_id=cid, site=site_of(db, cid), user_id=None, on=False)
    se._job_slots.acquire()
    se.run_apply(edit.id, editor_for(fake))
    e = reload(db, edit)
    assert e.status == "failed" and e.error == "permission_off" and fake.writes == []


def test_enable_and_disable_are_journaled(db, fake):
    cid, pid, p = setup_client(db, fake)
    enable(db, cid)
    se.set_permission(db, client_id=cid, site=site_of(db, cid), user_id=None, on=False)
    se.set_permission(db, client_id=cid, site=site_of(db, cid), user_id=None, on=False)  # повтор ничего не пишет
    ev = [(e.action, e.edit_id) for e in db.scalars(select(SiteEditEvent).order_by(SiteEditEvent.id))]
    assert ev == [("permission_on", None), ("permission_off", None)]


# ---------- предложение: предпросмотр ничего не меняет ----------

def test_proposal_reads_once_and_changes_nothing(db, fake):
    cid, pid, p = setup_client(db, fake, title="Кухни", excerpt="")
    enable(db, cid)
    before = json.dumps(p, sort_keys=True)
    edit = propose(db, fake, cid, pid, field="title", value="  Как выбрать   кухню: таблица размеров  ")
    assert [r.method for r in fake.requests] == ["GET"] and fake.writes == []
    assert json.dumps(p, sort_keys=True) == before
    assert (edit.status, edit.before_value, edit.after_value, edit.field) == (
        "proposed", "Кухни", "Как выбрать кухню: таблица размеров", "title")
    assert edit.before_modified == p["modified_gmt"] and edit.post_id == p["id"]
    assert edit.before_sha == se.preview_sha(p["id"], "title", "Кухни", edit.after_value, edit.before_state)
    assert actions(db, edit) == [("proposed", "ok")]


@pytest.mark.parametrize("field,value", [
    ("title", ""), ("title", "   "), ("title", "<b>Жирный</b>"), ("title", "a" * 201), ("excerpt", "a" * 501),
    ("title", "Текст\x00с нулем"), ("title", "Текст‮с разворотом"), ("title", "\ud800"), ("title", None), ("title", 5),
    ("content", "x"), ("status", "draft"), ("slug", "x"), ("", "x"),
])
def test_bad_values_and_fields_are_refused_before_site(db, fake, field, value):
    cid, pid, p = setup_client(db, fake)
    enable(db, cid)
    assert refused(propose, db, fake, cid, pid, field=field, value=value) == "bad_value"
    assert fake.requests == []


def test_value_limits_accept_exact_boundaries(db, fake):
    assert se.normalize_value("title", "a" * 200) == "a" * 200
    assert se.normalize_value("excerpt", "б" * 500) == "б" * 500
    assert se.normalize_value("title", "A &amp; B") == "A &amp; B"  # сущности остаются как есть
    assert se.normalize_value("title", "строка\nвторая\tтретья") == "строка вторая третья"


def test_no_change_is_refused_after_read(db, fake):
    cid, pid, p = setup_client(db, fake, title="Кухни &amp; ванные")
    enable(db, cid)
    assert refused(propose, db, fake, cid, pid, value="Кухни & ванные") == "no_change"
    assert db.scalar(select(func.count()).select_from(SiteEdit)) == 0


def test_one_open_proposal_per_post_and_field(db, fake):
    cid, pid, p, edit = ready(db, fake)
    assert refused(propose, db, fake, cid, pid, value="Другой заголовок") == "already_proposed"
    other = propose(db, fake, cid, pid, field="excerpt", value="Описание статьи")
    assert other.status == "proposed"


def test_basis_must_be_a_known_plan_item_else_manual(db, fake):
    cid, pid, p = setup_client(db, fake)
    enable(db, cid)
    assert propose(db, fake, cid, pid, basis="title_length").basis == "title_length"
    assert propose(db, fake, cid, pid, field="excerpt", value="Описание", basis="robots; DROP TABLE").basis == "manual"


# ---------- только записи, опубликованные нами ----------

def test_post_without_our_marker_is_refused(db, fake):
    cid, pid, p = setup_client(db, fake, marker=False)
    enable(db, cid)
    assert refused(propose, db, fake, cid, pid) == "not_ours"


def test_post_not_published_or_not_a_post_or_other_url_is_refused(db, fake):
    cid, pid, p = setup_client(db, fake)
    enable(db, cid)
    p["status"] = "draft"
    assert refused(propose, db, fake, cid, pid) == "not_published"
    p["status"], p["type"] = "publish", "page"
    assert refused(propose, db, fake, cid, pid) == "not_ours"
    p["type"], p["link"] = "post", "https://other.example/kak-vybrat/"
    assert refused(propose, db, fake, cid, pid) == "not_ours"


def test_publication_must_be_published_site_row_of_this_client_and_installation(db, fake):
    cid, pid, p = setup_client(db, fake)
    enable(db, cid)
    row = db.get(Publication, pid)
    row.status = "pending"
    db.commit()
    assert refused(propose, db, fake, cid, pid) == "not_eligible"
    row.status, row.external_id = "published", "abc"
    db.commit()
    assert refused(propose, db, fake, cid, pid) == "not_eligible"
    row.external_id, row.target = str(p["id"]), "wordpress:client.example/news"  # другая установка на том же хосте
    db.commit()
    assert refused(propose, db, fake, cid, pid) == "not_eligible"
    assert refused(propose, db, fake, cid, "not-a-uuid") == "not_found"
    assert refused(propose, db, fake, cid, uuid.uuid4()) == "not_found"
    assert fake.requests == []


def test_other_clients_publication_is_not_found_and_not_read(db, fake):
    cid, pid, p = setup_client(db, fake, slug="a")
    fake2 = EditSite()
    cid2, pid2, p2 = setup_client(db, fake2, slug="b")
    enable(db, cid2)
    assert refused(propose, db, fake2, cid2, pid) == "not_found"  # чужая строка publication
    assert fake2.requests == []


def test_eligible_lists_only_own_published_site_rows(db, fake):
    cid, pid, p = setup_client(db, fake, slug="a")
    cid2, pid2, p2 = setup_client(db, fake, slug="b")
    listing = se.eligible(db, cid, site_of(db, cid))
    assert [x["publication_id"] for x in listing] == [str(pid)] and listing[0]["post_id"] == p["id"]
    assert [x["publication_id"] for x in se.eligible(db, cid2, site_of(db, cid2))] == [str(pid2)]
    assert wordpress_target(SITE + "/Blog/") == "wordpress:client.example/Blog"
    assert WordPressChannel(object(), SITE + "/Blog").target() == wordpress_target(SITE + "/Blog")


# ---------- запись: прежнее сохранено, после записи сверка ----------

def test_approved_edit_is_written_verified_and_journaled(db, fake):
    cid, pid, p, edit = ready(db, fake, title="Кухни", excerpt="Старое")
    content_before = p["content"]["raw"]
    approve(db, fake, cid, edit)
    e = reload(db, edit)
    assert e.status == "verified" and e.error is None and e.verified_at and e.applying_at and e.approved_at
    assert fake.writes == [{"title": "Как выбрать кухню: таблица размеров"}]  # одно поле, одно обращение
    assert p["title"]["raw"] == "Как выбрать кухню: таблица размеров" and p["excerpt"]["raw"] == "Старое"
    assert p["content"]["raw"] == content_before and p["status"] == "publish" and p["categories"] == [1]
    assert e.snapshot["title"] == "Кухни" and e.snapshot["status"] == "publish" and len(e.snapshot["content_sha256"]) == 64
    assert e.before_value == "Кухни"  # прежнее значение у нас
    assert [a for a, _ in actions(db, edit)] == ["proposed", "approved", "read_before", "write", "verify"]
    assert [r.method for r in fake.requests] == ["GET", "GET", "POST", "GET"]


def test_previous_value_is_stored_before_the_write_is_sent(db, fake, monkeypatch):
    cid, pid, p, edit = ready(db, fake, title="Кухни")
    seen = {}
    orig = fake._update

    def spy(request, post):
        db.expire_all()
        row = db.get(SiteEdit, edit.id)
        seen.update(status=row.status, snapshot=row.snapshot, before=row.before_value)
        return orig(request, post)

    monkeypatch.setattr(fake, "_update", spy)
    approve(db, fake, cid, edit)
    assert seen["status"] == "applying" and seen["snapshot"]["title"] == "Кухни" and seen["before"] == "Кухни"


def test_excerpt_edit_works_the_same(db, fake):
    cid, pid, p = setup_client(db, fake, excerpt="")
    enable(db, cid)
    edit = propose(db, fake, cid, pid, field="excerpt", value="Как выбрать кухню: размеры, материалы и цены.")
    approve(db, fake, cid, edit)
    assert reload(db, edit).status == "verified" and fake.writes == [{"excerpt": "Как выбрать кухню: размеры, материалы и цены."}]


def test_wrong_preview_hash_refuses_without_requests(db, fake):
    cid, pid, p, edit = ready(db, fake)
    n = len(fake.requests)
    for bad in ("x", "0" * 64, edit.before_sha.upper()):
        assert refused(approve, db, fake, cid, edit, sha=bad) == "preview_changed"
    assert refused(se.approve, db, client_id=cid, site=site_of(db, cid), user_id=None, edit_id=edit.id, sha=None,
                   editor=editor_for(fake), runner=se.InlineRunner()) == "preview_changed"
    assert len(fake.requests) == n and reload(db, edit).status == "proposed"


def test_record_changed_on_site_after_preview_is_not_overwritten(db, fake):
    cid, pid, p, edit = ready(db, fake, title="Кухни")
    fake.edit_by_client(p, title="Кухни на заказ")  # клиент поправил запись после предпросмотра
    approve(db, fake, cid, edit)
    e = reload(db, edit)
    assert e.status == "stale" and e.error == "changed_on_site" and fake.writes == []
    assert p["title"]["raw"] == "Кухни на заказ"


def test_modified_stamp_alone_makes_the_preview_stale(db, fake):
    cid, pid, p, edit = ready(db, fake)
    p["modified_gmt"] = fake._stamp()  # поменяли что-то другое в записи
    approve(db, fake, cid, edit)
    assert reload(db, edit).status == "stale" and fake.writes == []


def test_record_turned_foreign_between_preview_and_write_is_not_touched(db, fake):
    cid, pid, p, edit = ready(db, fake)
    p["content"] = {"raw": "<p>Клиент переписал без нашей метки</p>"}
    approve(db, fake, cid, edit)
    e = reload(db, edit)
    assert e.status == "failed" and e.error == "not_ours" and fake.writes == []


def test_write_refused_by_site_keeps_site_untouched(db, fake):
    cid, pid, p, edit = ready(db, fake, title="Кухни")
    fake.fail_update = 403
    approve(db, fake, cid, edit)
    e = reload(db, edit)
    assert e.status == "failed" and e.error == "write_forbidden" and p["title"]["raw"] == "Кухни"
    assert PLAIN not in json.dumps([e.error, [a for a in actions(db, edit)]])


def test_reply_lost_but_applied_is_verified_by_reading_back(db, fake):
    cid, pid, p, edit = ready(db, fake, title="Кухни")
    fake.fail_update = "timeout_after"
    approve(db, fake, cid, edit)
    e = reload(db, edit)
    assert e.status == "verified" and e.error == "reply_lost" and p["title"]["raw"] == edit.after_value


def test_reply_lost_and_not_applied_is_unknown_then_check_says_not_applied(db, fake):
    cid, pid, p, edit = ready(db, fake, title="Кухни")
    fake.fail_update = "timeout_before"
    approve(db, fake, cid, edit)
    e = reload(db, edit)
    assert e.status == "unknown" and e.error == "reply_unconfirmed" and p["title"]["raw"] == "Кухни"
    fake.fail_update = None
    later(db)
    se.start_check(db, client_id=cid, site=site_of(db, cid), user_id=None, edit_id=edit.id, editor=editor_for(fake),
                   runner=se.InlineRunner())
    e = reload(db, edit)
    assert e.status == "failed" and e.error == "not_applied"


class LateWriteSite(EditSite):
    """Запрос дошел, но сайт дорабатывает его после ответа клиенту: запись ложится позже проверочного чтения."""
    pending = None

    def _update(self, request, post):
        self.pending = (post, json.loads(request.content))
        self.writes.append(self.pending[1])
        raise httpx.ReadTimeout("ответ потерян")

    def land(self):
        post, data = self.pending
        for k, v in data.items():
            post[k] = {"raw": v}
        post["modified_gmt"] = self._stamp()


def test_late_write_after_lost_reply_is_unknown_and_check_finds_it(db):
    fake = LateWriteSite()
    cid, pid, p, edit = ready(db, fake, title="Кухни")
    approve(db, fake, cid, edit)
    e = reload(db, edit)
    assert e.status == "unknown" and e.error == "reply_unconfirmed"
    se.start_check(db, client_id=cid, site=site_of(db, cid), user_id=None, edit_id=edit.id, editor=editor_for(fake),
                   runner=se.InlineRunner())
    e = reload(db, edit)
    assert e.status == "unknown" and e.error == "too_early"  # нажали раньше срока: «не выполнено» не говорим (#488)
    fake.land()  # запись легла на сайт позже
    se.start_check(db, client_id=cid, site=site_of(db, cid), user_id=None, edit_id=edit.id, editor=editor_for(fake),
                   runner=se.InlineRunner())
    assert reload(db, edit).status == "verified"  # теперь есть и откат кнопкой


def test_late_rollback_after_lost_reply_is_not_called_done(db):
    """Возврат дошел, но ложится позже: сверка раньше срока не говорит «выполнено» про нашу правку."""
    fake = LateWriteSite()
    cid, pid, p, edit = ready(db, fake, title="Кухни")
    approve(db, fake, cid, edit)
    fake.land()
    args = {"client_id": cid, "site": site_of(db, cid), "user_id": None, "edit_id": edit.id, "editor": editor_for(fake),
            "runner": se.InlineRunner()}
    se.start_check(db, **args)
    assert reload(db, edit).status == "verified"
    se.start_rollback(db, **args)
    assert reload(db, edit).status == "unknown"
    se.start_check(db, **args)
    e = reload(db, edit)
    assert (e.status, e.error) == ("unknown", "rollback_early")
    fake.land()
    se.start_check(db, **args)
    assert reload(db, edit).status == "rolled_back" and p["title"]["raw"] == "Кухни"


def test_rollback_that_never_came_leaves_the_edit_after_the_wait(db):
    fake = LateWriteSite()
    cid, pid, p, edit = ready(db, fake, title="Кухни")
    approve(db, fake, cid, edit)
    fake.land()
    args = {"client_id": cid, "site": site_of(db, cid), "user_id": None, "edit_id": edit.id, "editor": editor_for(fake),
            "runner": se.InlineRunner()}
    se.start_check(db, **args)
    se.start_rollback(db, **args)
    later(db)
    se.start_check(db, **args)
    assert reload(db, edit).status == "verified"  # возврат можно повторить


def test_fresh_write_of_another_edit_does_not_delay_the_answer(db):
    fake = LateWriteSite()
    cid, pid, p, edit = ready(db, fake, title="Кухни")
    approve(db, fake, cid, edit)
    later(db)
    other = SiteEdit(**{c.key: getattr(edit, c.key) for c in SiteEdit.__table__.columns if c.key != "id"} | {"status": "failed"})
    db.add(other)
    db.flush()
    db.add(SiteEditEvent(client_id=cid, site_id=edit.site_id, edit_id=other.id, actor_role="system", action="write", outcome="sent", detail={}))
    db.commit()
    se.start_check(db, client_id=cid, site=site_of(db, cid), user_id=None, edit_id=edit.id, editor=editor_for(fake),
                   runner=se.InlineRunner())
    assert reload(db, edit).error == "not_applied"


@pytest.mark.parametrize("status", [400, 408, 500, 502])
def test_error_answer_to_the_write_is_not_called_silence(db, fake, status):
    """Сайт ответил ошибкой, а не промолчал: исход тоже неизвестен, но слова другие (#488)."""
    cid, pid, p, edit = ready(db, fake, title="Кухни")
    fake.fail_update = status
    approve(db, fake, cid, edit)
    e = reload(db, edit)
    assert (e.status, e.error) == ("unknown", "reply_error")
    later(db)
    se.start_check(db, client_id=cid, site=site_of(db, cid), user_id=None, edit_id=edit.id, editor=editor_for(fake),
                   runner=se.InlineRunner())
    assert reload(db, edit).error == "not_applied"


def test_site_says_ok_but_value_not_changed_is_failed(db, fake):
    cid, pid, p, edit = ready(db, fake, title="Кухни")
    fake.fail_update = "ignore"
    approve(db, fake, cid, edit)
    e = reload(db, edit)
    assert e.status == "failed" and e.error == "not_applied"


def test_collateral_change_triggers_automatic_rollback(db, fake):
    cid, pid, p, edit = ready(db, fake, title="Кухни")
    fake.fail_update = "mangle_once"  # первая запись портит текст, вторая (откат) чистая
    approve(db, fake, cid, edit)
    e = reload(db, edit)
    assert e.status == "failed" and e.error == "mismatch" and e.rolled_back_at
    assert p["title"]["raw"] == "Кухни"  # поле возвращено
    assert [a for a, _ in actions(db, edit)][-3:] == ["verify", "auto_rollback", "auto_rollback"]
    assert [w for w in fake.writes] == [{"title": edit.after_value}, {"title": "Кухни"}]


def test_collateral_change_that_persists_after_field_rollback_is_still_failed(db, fake):
    cid, pid, p, edit = ready(db, fake, title="Кухни")
    fake.fail_update = "mangle"  # и откат портит текст, но поле возвращает прежним
    approve(db, fake, cid, edit)
    e = reload(db, edit)
    assert e.status == "failed" and e.error == "mismatch" and p["title"]["raw"] == "Кухни"


def test_rollback_that_cannot_be_confirmed_is_unknown(db, fake):
    cid, pid, p, edit = ready(db, fake, title="Кухни")
    fake.fail_update = "mangle_once"
    orig = fake._update
    state = {"n": 0}

    def flaky(request, post):
        state["n"] += 1
        if state["n"] == 2:  # откат: сайт молча не применил
            fake.writes.append(json.loads(request.content))
            return httpx.Response(200, json=fake.view(post))
        return orig(request, post)

    fake._update = flaky
    approve(db, fake, cid, edit)
    e = reload(db, edit)
    assert e.status == "unknown" and e.error == "rollback_unverified"
    args = {"client_id": cid, "site": site_of(db, cid), "user_id": None, "edit_id": edit.id, "editor": editor_for(fake),
            "runner": se.InlineRunner()}
    se.start_check(db, **args)
    assert reload(db, edit).error == "rollback_early"  # возврат только что ушел, на сайте еще наше значение
    later(db)
    db.add(SiteEditEvent(client_id=cid, site_id=edit.site_id, edit_id=edit.id, actor_role="system", action="auto_rollback",
                         outcome="refused", detail={}))  # до записи не дошло: ждать нечего
    db.commit()
    se.start_check(db, **args)
    assert reload(db, edit).status == "verified"


def test_unreadable_verification_leaves_unknown_then_check_resolves(db, fake):
    cid, pid, p, edit = ready(db, fake, title="Кухни")
    fake.fail_one_after = 500
    approve(db, fake, cid, edit)
    e = reload(db, edit)
    assert e.status == "unknown" and e.error == "verify_server" and p["title"]["raw"] == edit.after_value
    fake.fail_one_after = None
    se.start_check(db, client_id=cid, site=site_of(db, cid), user_id=None, edit_id=edit.id, editor=editor_for(fake),
                   runner=se.InlineRunner())
    assert reload(db, edit).status == "verified"


def test_check_not_applied_and_diverged(db, fake):
    cid, pid, p, edit = ready(db, fake, title="Кухни")
    fake.fail_one_after = 500
    fake.fail_update = "timeout_before"
    approve(db, fake, cid, edit)
    assert reload(db, edit).status == "unknown"
    fake.fail_one_after = None
    later(db)
    se.start_check(db, client_id=cid, site=site_of(db, cid), user_id=None, edit_id=edit.id, editor=editor_for(fake),
                   runner=se.InlineRunner())
    e = reload(db, edit)
    assert e.status == "failed" and e.error == "not_applied"
    # иное значение: остается unknown
    db.execute(text("UPDATE site_edit SET status = 'unknown', error = NULL WHERE id = :i"), {"i": edit.id})
    db.commit()
    fake.edit_by_client(p, title="Третье значение")
    se.start_check(db, client_id=cid, site=site_of(db, cid), user_id=None, edit_id=edit.id, editor=editor_for(fake),
                   runner=se.InlineRunner())
    e = reload(db, edit)
    assert e.status == "unknown" and e.error == "diverged"


def test_check_only_for_unknown_and_rollback_only_for_verified(db, fake):
    cid, pid, p, edit = ready(db, fake)
    for fn in (se.start_check, se.start_rollback):
        assert refused(fn, db, client_id=cid, site=site_of(db, cid), user_id=None, edit_id=edit.id,
                       editor=editor_for(fake), runner=se.InlineRunner()) == "wrong_state"
    assert fake.writes == []


# ---------- откат ----------

def rollback(db, fake, cid, edit):
    return se.start_rollback(db, client_id=cid, site=site_of(db, cid), user_id=None, edit_id=edit.id, editor=editor_for(fake),
                             runner=se.InlineRunner())


def test_rollback_restores_previous_value(db, fake):
    cid, pid, p, edit = ready(db, fake, title="Кухни")
    approve(db, fake, cid, edit)
    assert p["title"]["raw"] == edit.after_value
    rollback(db, fake, cid, edit)
    e = reload(db, edit)
    assert e.status == "rolled_back" and e.rolled_back_at and p["title"]["raw"] == "Кухни"
    assert fake.writes[-1] == {"title": "Кухни"}


def test_rollback_does_not_overwrite_later_changes_by_the_client(db, fake):
    cid, pid, p, edit = ready(db, fake, title="Кухни")
    approve(db, fake, cid, edit)
    fake.edit_by_client(p, title="Мой заголовок")
    n = len(fake.writes)
    rollback(db, fake, cid, edit)
    e = reload(db, edit)
    assert e.status == "verified" and e.error == "changed_since" and len(fake.writes) == n
    assert p["title"]["raw"] == "Мой заголовок"


def test_rollback_works_after_permission_is_withdrawn(db, fake):
    cid, pid, p, edit = ready(db, fake, title="Кухни")
    approve(db, fake, cid, edit)
    se.set_permission(db, client_id=cid, site=site_of(db, cid), user_id=None, on=False)
    rollback(db, fake, cid, edit)
    assert reload(db, edit).status == "rolled_back" and p["title"]["raw"] == "Кухни"


def test_rollback_when_value_already_restored_by_client(db, fake):
    cid, pid, p, edit = ready(db, fake, title="Кухни")
    approve(db, fake, cid, edit)
    fake.edit_by_client(p, title="Кухни")
    n = len(fake.writes)
    rollback(db, fake, cid, edit)
    e = reload(db, edit)
    assert e.status == "rolled_back" and e.error == "already" and len(fake.writes) == n


def test_rollback_write_refused_returns_to_verified(db, fake):
    cid, pid, p, edit = ready(db, fake, title="Кухни")
    approve(db, fake, cid, edit)
    fake.fail_update = 403
    rollback(db, fake, cid, edit)
    e = reload(db, edit)
    assert e.status == "verified" and e.error == "rollback_forbidden" and p["title"]["raw"] == edit.after_value


def test_rollback_reply_lost_then_check_finishes(db, fake):
    cid, pid, p, edit = ready(db, fake, title="Кухни")
    approve(db, fake, cid, edit)
    fake.fail_update = "timeout_after"
    rollback(db, fake, cid, edit)
    assert reload(db, edit).status == "rolled_back"  # сверка после записи увидела прежнее значение


def test_rollback_of_a_foreign_record_is_refused(db, fake):
    cid, pid, p, edit = ready(db, fake, title="Кухни")
    approve(db, fake, cid, edit)
    p["content"] = {"raw": "<p>чужое</p>"}
    n = len(fake.writes)
    rollback(db, fake, cid, edit)
    assert reload(db, edit).status == "verified" and reload(db, edit).error == "not_ours" and len(fake.writes) == n


# ---------- пределы и порядок ----------

def test_daily_limit_stops_the_sixth_write(db, fake):
    cid, pid, p = setup_client(db, fake, title="Кухни")
    enable(db, cid)
    for i in range(se.MAX_PER_DAY):
        edit = propose(db, fake, cid, pid, value="Заголовок номер %d" % i)
        approve(db, fake, cid, edit)
        assert reload(db, edit).status == "verified"
    edit = propose(db, fake, cid, pid, value="Шестой заголовок")
    writes = len(fake.writes)
    assert refused(approve, db, fake, cid, edit) == "daily_limit"
    assert len(fake.writes) == writes and reload(db, edit).status == "proposed"
    assert ("limit", "refused") in actions(db, edit)
    db.execute(text("UPDATE site_edit SET applying_at = now() - interval '25 hours' WHERE applying_at IS NOT NULL"))
    db.commit()
    approve(db, fake, cid, edit)  # через сутки предел снят
    assert reload(db, edit).status == "verified"


def test_failed_attempts_count_toward_the_daily_limit(db, fake):
    cid, pid, p = setup_client(db, fake, title="Кухни")
    enable(db, cid)
    fake.fail_update = 403
    for i in range(se.MAX_PER_DAY):
        edit = propose(db, fake, cid, pid, value="Заголовок %d" % i)
        approve(db, fake, cid, edit)
        assert reload(db, edit).status == "failed"
    edit = propose(db, fake, cid, pid, value="Еще один")
    assert refused(approve, db, fake, cid, edit) == "daily_limit"


def test_proposals_per_hour_and_open_limits(db, fake, monkeypatch):
    cid, pid, p = setup_client(db, fake)
    enable(db, cid)
    monkeypatch.setattr(se, "MAX_PROPOSALS_PER_HOUR", 2)
    propose(db, fake, cid, pid, value="Один")
    propose(db, fake, cid, pid, field="excerpt", value="Два")
    n = len(fake.requests)
    assert refused(propose, db, fake, cid, pid, value="Три") == "rate_limited"
    assert len(fake.requests) == n  # предел сработал до чтения сайта
    monkeypatch.setattr(se, "MAX_PROPOSALS_PER_HOUR", 100)
    monkeypatch.setattr(se, "MAX_OPEN", 2)
    assert refused(propose, db, fake, cid, pid, value="Три") == "too_many_open"


def test_one_action_per_site_at_a_time(db, fake):
    cid, pid, p = setup_client(db, fake)
    enable(db, cid)
    first = propose(db, fake, cid, pid, value="Первый")
    second = propose(db, fake, cid, pid, field="excerpt", value="Второй")
    approve(db, fake, cid, first, runner=Hold())  # первый занял сайт, поток не пошел
    assert reload(db, first).status == "applying"
    assert refused(approve, db, fake, cid, second) == "in_progress"
    assert refused(se.start_rollback, db, client_id=cid, site=site_of(db, cid), user_id=None, edit_id=first.id,
                   editor=editor_for(fake), runner=se.InlineRunner()) == "wrong_state"
    assert fake.writes == []
    with pytest.raises(IntegrityError):  # и база не даст второй раз
        db.execute(text("UPDATE site_edit SET status = 'applying' WHERE id = :i"), {"i": second.id})
        db.commit()
    db.rollback()


def test_parallel_approvals_write_only_once_per_site(db, fake):
    cid, pid, p = setup_client(db, fake)
    enable(db, cid)
    edits = [propose(db, fake, cid, pid, value="Первый"), propose(db, fake, cid, pid, field="excerpt", value="Второй")]
    outcomes, barrier = [], threading.Barrier(2)

    def go(edit):
        from echo_api.database import session_factory
        with session_factory()() as s:
            barrier.wait()
            try:
                se.approve(s, client_id=cid, site=site_of(s, cid), user_id=None, edit_id=edit.id, sha=edit.before_sha,
                           editor=editor_for(fake), runner=Hold())
                outcomes.append("ok")
            except se.Refused as e:
                outcomes.append(e.code)

    threads = [threading.Thread(target=go, args=(e,)) for e in edits]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(outcomes) == ["in_progress", "ok"]


def test_expired_proposal_cannot_be_approved(db, fake):
    cid, pid, p, edit = ready(db, fake)
    db.execute(text("UPDATE site_edit SET expires_at = now() - interval '1 minute'"))
    db.commit()
    n = len(fake.requests)
    assert refused(approve, db, fake, cid, edit) == "expired"
    assert reload(db, edit).status == "expired" and len(fake.requests) == n


def test_interrupted_action_becomes_unknown_after_timeout(db, fake):
    cid, pid, p, edit = ready(db, fake)
    approve(db, fake, cid, edit, runner=Hold())
    db.execute(text("UPDATE site_edit SET updated_at = now() - interval '20 minutes'"))
    db.commit()
    se.view(db, cid, site_of(db, cid))
    e = reload(db, edit)
    assert e.status == "unknown" and e.error == "interrupted" and ("interrupted", "error") in actions(db, edit)


def test_reject_closes_the_proposal_without_site_calls(db, fake):
    cid, pid, p, edit = ready(db, fake)
    n = len(fake.requests)
    se.reject(db, client_id=cid, site=site_of(db, cid), user_id=None, edit_id=edit.id)
    assert reload(db, edit).status == "rejected" and len(fake.requests) == n
    assert refused(se.reject, db, client_id=cid, site=site_of(db, cid), user_id=None, edit_id=edit.id) == "not_proposed"
    assert refused(approve, db, fake, cid, edit) == "not_proposed"


def test_pool_refusing_work_does_not_leave_edit_applying(db, fake):
    class Broken:
        def submit(self, fn):
            raise RuntimeError("пул закрыт")

    cid, pid, p, edit = ready(db, fake)
    approve(db, fake, cid, edit, runner=Broken())
    e = reload(db, edit)
    assert e.status == "failed" and e.error == "not_started" and fake.writes == []
    assert se._job_slots.acquire(blocking=False)  # слот возвращен
    se._job_slots.release()


def test_unexpected_crash_in_job_leaves_unknown_not_applying(db, fake, monkeypatch):
    cid, pid, p, edit = ready(db, fake)
    monkeypatch.setattr(se, "_verdict", lambda *a: (_ for _ in ()).throw(RuntimeError("boom")))
    approve(db, fake, cid, edit)
    e = reload(db, edit)
    assert e.status == "unknown" and e.error == "internal"


def test_no_access_at_job_time_fails_without_site_calls(db, fake):
    cid, pid, p, edit = ready(db, fake)
    approve(db, fake, cid, edit, runner=Hold())
    wpc.revoke(db, cid, None)
    se._job_slots.acquire()
    n = len(fake.requests)
    se.run_apply(edit.id, editor_for(fake))
    e = reload(db, edit)
    assert e.status == "failed" and e.error == "no_access" and len(fake.requests) == n


# ---------- журнал, изоляция, схема ----------

def test_journal_and_rows_contain_no_secrets(db, fake):
    cid, pid, p, edit = ready(db, fake, title="Кухни")
    fake.fail_update = 403  # сайт отвечает текстом с паролем
    approve(db, fake, cid, edit)
    dump = json.dumps(se.view(db, cid, site_of(db, cid)), ensure_ascii=False)
    dump += db.execute(text("SELECT string_agg(row_to_json(e)::text, ' ') FROM site_edit_event e")).scalar() or ""
    dump += db.execute(text("SELECT string_agg(row_to_json(e)::text, ' ') FROM site_edit e")).scalar() or ""
    assert PLAIN not in dump and "client.example" not in db.execute(
        text("SELECT string_agg(detail::text, ' ') FROM site_edit_event")).scalar()


def test_edits_are_isolated_between_clients(db, fake):
    cid, pid, p, edit = ready(db, fake)
    f2 = EditSite()
    cid2, pid2, p2 = setup_client(db, f2, slug="other")
    enable(db, cid2)
    s2 = site_of(db, cid2)
    assert refused(se.reject, db, client_id=cid2, site=s2, user_id=None, edit_id=edit.id) == "not_found"
    assert refused(approve, db, f2, cid2, edit) == "not_found"
    assert se.view(db, cid2, s2)["edits"] == [] and se.view(db, cid2, s2)["journal"][0]["action"] == "permission_on"
    assert f2.requests == [] and fake.writes == []


def test_schema_binds_rows_to_the_same_client_and_site(db, fake):
    cid, pid, p = setup_client(db, fake, slug="a")
    cid2, pid2, p2 = setup_client(db, fake, slug="b")
    s1 = site_of(db, cid)
    with pytest.raises(IntegrityError):  # сайт одного клиента, строка другого
        db.add(SiteEditSetting(site_id=s1.id, client_id=cid2, enabled=True))
        db.commit()
    db.rollback()
    with pytest.raises(IntegrityError):
        db.execute(text("""INSERT INTO site_edit (id, client_id, site_id, publication_id, post_id, post_url, field,
            before_value, after_value, before_modified, before_sha, status, created_at, expires_at, updated_at)
            VALUES (gen_random_uuid(), :c, :s, :p, 1, 'u', 'title', 'a', 'b', 'm', 's', 'proposed', now(), now(), now())"""),
                   {"c": cid2, "s": s1.id, "p": pid2})
        db.commit()
    db.rollback()
    with pytest.raises(IntegrityError):  # недопустимые поле и состояние
        db.execute(text("""INSERT INTO site_edit (id, client_id, site_id, publication_id, post_id, post_url, field,
            before_value, after_value, before_modified, before_sha, status, created_at, expires_at, updated_at)
            VALUES (gen_random_uuid(), :c, :s, :p, 1, 'u', 'content', 'a', 'b', 'm', 's', 'proposed', now(), now(), now())"""),
                   {"c": cid, "s": s1.id, "p": pid})
        db.commit()
    db.rollback()


def test_deleting_the_client_removes_edits_and_journal(db, fake):
    cid, pid, p, edit = ready(db, fake)
    approve(db, fake, cid, edit)
    db.execute(text("DELETE FROM client WHERE id = :c"), {"c": cid})  # одним оператором, как удаление клиента
    db.commit()
    assert db.scalar(select(func.count()).select_from(SiteEdit)) == 0
    assert db.scalar(select(func.count()).select_from(SiteEditEvent)) == 0
    assert db.scalar(select(func.count()).select_from(SiteEditSetting)) == 0
    assert db.get(Client, cid) is None


def test_publication_rows_and_publisher_state_are_never_changed(db, fake):
    cid, pid, p, edit = ready(db, fake, title="Кухни")
    snap = db.execute(text("SELECT row_to_json(p)::text FROM publication p")).scalar()
    approve(db, fake, cid, edit)
    rollback(db, fake, cid, edit)
    assert db.execute(text("SELECT row_to_json(p)::text FROM publication p")).scalar() == snap


# ---------- пункты плана оптимизации ----------

def plan_with(fits=True):
    return {"items": [{"id": "title_length", "adapter": {"fits": fits, "available": False, "note": "старое"}},
                      {"id": "jsonld_invalid", "adapter": {"fits": True, "available": False, "note": "старое"}},
                      {"id": "robots", "adapter": {"fits": False, "available": False, "note": None}}]}


def test_plan_overlay_marks_only_editable_items_and_only_when_enabled(db, fake):
    cid, pid, p = setup_client(db, fake)
    s = site_of(db, cid)
    plan = plan_with()
    assert se.overlay_plan(db, cid, s, plan) is plan  # выключено: план как есть
    enable(db, cid)
    out = se.overlay_plan(db, cid, s, plan)
    avail = {i["id"]: i["adapter"]["available"] for i in out["items"]}
    assert avail == {"title_length": True, "jsonld_invalid": False, "robots": False}
    assert plan["items"][0]["adapter"]["available"] is False  # сохраненный план не изменен
    assert se.overlay_plan(db, cid, s, None) is None
    db.execute(text("UPDATE site SET engine = 'tilda'"))
    db.commit()
    db.expire_all()
    assert se.overlay_plan(db, cid, site_of(db, cid), plan) is plan


# ---------- добавлено по мутациям: защита второго рубежа ----------

def test_permission_row_off_without_rejecting_proposals_still_blocks_approval(db, fake):
    cid, pid, p, edit = ready(db, fake)
    db.execute(text("UPDATE site_edit_setting SET enabled = false"))  # состояние, которого API не создает: страховка
    db.commit()
    n = len(fake.requests)
    assert refused(approve, db, fake, cid, edit) == "permission_off"
    assert len(fake.requests) == n and reload(db, edit).status == "proposed"


def test_value_changed_without_new_modified_stamp_is_still_stale(db, fake):
    cid, pid, p, edit = ready(db, fake, title="Кухни")
    p["title"] = {"raw": "Подмена без смены метки"}  # метка изменения не сдвинулась (кеш, часы)
    approve(db, fake, cid, edit)
    assert reload(db, edit).status == "stale" and fake.writes == []


@pytest.mark.parametrize("mode", ["recat", "reslug", "tags", "password"])
def test_side_effect_on_categories_or_slug_triggers_rollback(db, fake, mode):
    cid, pid, p, edit = ready(db, fake, title="Кухни")
    fake.fail_update = mode
    approve(db, fake, cid, edit)
    e = reload(db, edit)
    assert e.status == "failed" and e.error == "mismatch" and p["title"]["raw"] == "Кухни"


def test_pool_failure_returns_the_slot(db, fake):
    class Broken:
        def submit(self, fn):
            raise RuntimeError("пул закрыт")

    cid, pid, p, edit = ready(db, fake)
    free = se._job_slots._value
    approve(db, fake, cid, edit, runner=Broken())
    assert se._job_slots._value == free


def test_check_after_interrupted_rollback_marks_rolled_back(db, fake):
    cid, pid, p, edit = ready(db, fake, title="Кухни")
    approve(db, fake, cid, edit)
    fake.edit_by_client(p, title="Кухни")  # откат дошел до сайта, ответ потерян
    db.execute(text("UPDATE site_edit SET status = 'unknown', phase = 'rollback'"))
    db.commit()
    se.start_check(db, client_id=cid, site=site_of(db, cid), user_id=None, edit_id=edit.id, editor=editor_for(fake),
                   runner=se.InlineRunner())
    e = reload(db, edit)
    assert e.status == "rolled_back" and e.rolled_back_at


def test_access_revoked_after_preview_blocks_approval(db, fake):
    cid, pid, p, edit = ready(db, fake)
    wpc.revoke(db, cid, None)
    n = len(fake.requests)
    assert refused(approve, db, fake, cid, edit) == "no_access"
    assert len(fake.requests) == n and fake.writes == []


def test_readers_are_limited_per_process(db, fake):
    cid, pid, p = setup_client(db, fake)
    enable(db, cid)
    taken = 0
    while se._read_slots.acquire(blocking=False):
        taken += 1
    try:
        assert refused(propose, db, fake, cid, pid) == "busy"
        assert fake.requests == []
    finally:
        for _ in range(taken):
            se._read_slots.release()


def test_plan_items_that_fit_the_adapter_are_exactly_the_editable_ones():
    from echo_api import site_plan as sp
    assert se.EDIT_ITEMS == sp.ADAPTER_FITS  # план не обещает правку, которой нет, и не прячет ту, что есть


# ---------- правки по приемке «сломай» PR 468 (SHA 1cd03b8) ----------

class RaceSite(EditSite):
    def _update(self, request, post):
        resp = super()._update(request, post)
        if len(self.writes) == 1:  # сразу после нашей записи человек в админке WordPress меняет заголовок
            self.edit_by_client(post, title="Правка редактора клиента")
        return resp


def test_auto_rollback_does_not_overwrite_a_concurrent_human_edit(db):
    fake = RaceSite()
    cid, pid, p, edit = ready(db, fake, title="Кухни")
    approve(db, fake, cid, edit)
    e = reload(db, edit)
    assert p["title"]["raw"] == "Правка редактора клиента" and len(fake.writes) == 1
    assert e.status == "unknown" and e.error == "diverged"


def test_auto_rollback_with_field_already_previous_writes_nothing(db, fake):
    cid, pid, p, edit = ready(db, fake, title="Кухни")
    fake.fail_update = "mangle"
    before = edit.before_value

    def undo_by_site(request, post, orig=fake._update):
        resp = orig(request, post)
        post["title"] = {"raw": before}  # поле вернулось к прежнему само, а текст тронут
        return resp

    fake._update = undo_by_site
    approve(db, fake, cid, edit)
    e = reload(db, edit)
    assert e.status == "failed" and e.error == "mismatch" and len(fake.writes) == 1


def test_rollback_writes_count_against_limits(db, fake):
    cid, pid, p, edit = ready(db, fake, title="Кухни")
    approve(db, fake, cid, edit)
    assert reload(db, edit).status == "verified"
    fake.fail_update = "ignore"  # сайт отвечает 200, но поле не меняет (кеш, плагин)
    kw = dict(client_id=cid, user_id=None, edit_id=edit.id, editor=editor_for(fake), runner=se.InlineRunner())
    for _ in range(se.MAX_ROLLBACKS_PER_EDIT):
        se.start_rollback(db, site=site_of(db, cid), **kw)
        assert reload(db, edit).status == "unknown"
        later(db)
        se.start_check(db, site=site_of(db, cid), **kw)
        assert reload(db, edit).status == "verified"
    n = len(fake.writes)
    with pytest.raises(se.Refused) as ei:
        se.start_rollback(db, site=site_of(db, cid), **kw)
    assert ei.value.code == "rollback_limit" and ei.value.status == 429
    assert len(fake.writes) == n and n <= se.MAX_PER_DAY and reload(db, edit).status == "verified"


class SlowSite(EditSite):
    def __init__(self, n):
        super().__init__()
        self.barrier = threading.Barrier(n, timeout=20)

    def _get_one(self, post):
        try:
            self.barrier.wait()
        except threading.BrokenBarrierError:
            pass
        return super()._get_one(post)


def test_hourly_proposal_limit_holds_under_parallel_proposals(db, monkeypatch):
    n = 4
    fake = SlowSite(n)
    cid, pid0, p0 = setup_client(db, fake)
    enable(db, cid)
    monkeypatch.setattr(se, "MAX_PROPOSALS_PER_HOUR", 1)
    pids = []
    for i in range(n):
        p = fake.add_post(slug="post-%d" % i)
        aid = new_article(db, cid, slug="post-%d" % i)
        row = pub(db, aid)
        row.status, row.external_id, row.url, row.target, row.published_at = (
            "published", str(p["id"]), p["link"], "wordpress:client.example", now())
        db.commit()
        pids.append(row.id)
    out = []

    def go(pid):
        from echo_api.database import session_factory
        with session_factory()() as s:
            try:
                se.propose(s, client_id=cid, site=site_of(s, cid), user_id=None, publication_id=pid, field="title",
                           value="Новый заголовок", basis="manual", editor=editor_for(fake))
                out.append("ok")
            except se.Refused as e:
                out.append(e.code)

    ts = [threading.Thread(target=go, args=(pid,)) for pid in pids]
    [t.start() for t in ts]
    [t.join() for t in ts]
    created = db.scalar(select(func.count()).select_from(SiteEdit).where(SiteEdit.client_id == cid))
    assert created <= 1 and out.count("ok") <= 1, out
    assert fake.reads == 1, out  # сайт прочитан один раз: предел и отметка о чтении идут подряд (#488)
    assert not se._reading and se._read_slots._value == se.MAX_READERS  # места возвращены


class StaleReadSite(EditSite):
    def _get_one(self, post):
        if self.writes and getattr(self, "cached", None):
            self.reads += 1
            return httpx.Response(200, json=self.cached)
        r = super()._get_one(post)
        self.cached = self.view(post)
        return r


def test_stale_read_after_acknowledged_write_is_unknown_and_check_resolves_it(db):
    fake = StaleReadSite()
    cid, pid, p, edit = ready(db, fake, title="Кухни")
    approve(db, fake, cid, edit)
    e = reload(db, edit)
    assert p["title"]["raw"] == edit.after_value and e.status == "unknown" and e.error == "read_stale"
    fake.cached = None  # кеш обновился
    se.start_check(db, client_id=cid, site=site_of(db, cid), user_id=None, edit_id=edit.id, editor=editor_for(fake),
                   runner=se.InlineRunner())
    assert reload(db, edit).status == "verified"


def test_write_ignored_by_site_with_old_value_in_reply_is_still_failed(db, fake):
    cid, pid, p, edit = ready(db, fake, title="Кухни")
    fake.fail_update = "ignore"
    approve(db, fake, cid, edit)
    e = reload(db, edit)
    assert e.status == "failed" and e.error == "not_applied"


def test_check_after_permission_off_reads_but_never_writes(db, fake):
    cid, pid, p, edit = ready(db, fake, title="Кухни")
    fake.fail_one_after = "connect"
    approve(db, fake, cid, edit)
    assert reload(db, edit).status == "unknown"
    se.set_permission(db, client_id=cid, site=site_of(db, cid), user_id=None, on=False)
    fake.fail_one_after = None
    writes = len(fake.writes)
    se.start_check(db, client_id=cid, site=site_of(db, cid), user_id=None, edit_id=edit.id, editor=editor_for(fake),
                   runner=se.InlineRunner())
    assert reload(db, edit).status == "verified" and len(fake.writes) == writes


def test_on_site_changed_turns_permission_off_and_rejects_open_proposals(db, fake):
    cid, pid, p, edit = ready(db, fake, title="Кухни")
    site = site_of(db, cid)
    assert se.on_site_changed(db, cid, site, "https://" + "client.example", "wordpress", None) is False  # тот же сайт
    assert se.enabled(db, site.id) and reload(db, edit).status == "proposed"
    assert se.on_site_changed(db, cid, site, "https://other.example", "wordpress", None) is True
    db.commit()
    assert not se.enabled(db, site.id)
    e = reload(db, edit)
    assert e.status == "rejected" and e.error == "site_changed"


def test_on_site_changed_when_engine_is_no_longer_wordpress(db, fake):
    cid, pid, p, edit = ready(db, fake, title="Кухни")
    site = site_of(db, cid)
    assert se.on_site_changed(db, cid, site, site.url, "tilda", None) is True
    db.commit()
    assert not se.enabled(db, site.id) and reload(db, edit).status == "rejected"


def test_one_site_is_read_once_at_a_time_and_does_not_hold_the_others(db, fake, monkeypatch):
    cid, pid, p = setup_client(db, fake)
    enable(db, cid)
    other_site = EditSite()
    cid2, pid2, _ = setup_client(db, other_site, slug="shkafy")
    enable(db, cid2)
    with se._reader(site_of(db, cid).id):  # чтение этого сайта уже идет
        reads = fake.reads
        assert refused(propose, db, fake, cid, pid) == "busy" and fake.reads == reads
        assert propose(db, other_site, cid2, pid2).status == "proposed"
    assert propose(db, fake, cid, pid).status == "proposed"


class OtherProcessSite(EditSite):
    """Пока идет чтение, другой процесс успевает создать предложение по другой записи (его чтения в _reading нет)."""
    hook = None

    def _get_one(self, post):
        hook, self.hook = self.hook, None
        if hook:
            hook()
        return super()._get_one(post)


def test_hourly_limit_is_rechecked_under_the_lock_before_inserting(db, monkeypatch):
    fake = OtherProcessSite()
    cid, pid, p = setup_client(db, fake)
    enable(db, cid)
    p2 = fake.add_post(slug="vtoraya")
    row = pub(db, new_article(db, cid, slug="vtoraya"))
    row.status, row.external_id, row.url, row.target, row.published_at = (
        "published", str(p2["id"]), p2["link"], "wordpress:client.example", now())
    db.commit()
    monkeypatch.setattr(se, "MAX_PROPOSALS_PER_HOUR", 1)

    def other():
        se._reading.clear()
        from echo_api.database import session_factory
        with session_factory()() as s:
            se.propose(s, client_id=cid, site=site_of(s, cid), user_id=None, publication_id=row.id, field="title",
                       value="Другой заголовок", basis="manual", editor=editor_for(fake))

    fake.hook = other
    with pytest.raises(se.Refused) as ei:
        se.propose(db, client_id=cid, site=site_of(db, cid), user_id=None, publication_id=pid, field="title",
                   value="Новый заголовок", basis="manual", editor=editor_for(fake))
    assert ei.value.code == "rate_limited"
    assert db.scalar(select(func.count()).select_from(SiteEdit).where(SiteEdit.client_id == cid)) == 1


class FilterSite(EditSite):
    """Фильтр темы дописывает текст к заголовку при сохранении."""

    def _update(self, request, post):
        resp = super()._update(request, post)
        if len(self.writes) == 1:  # только на нашу запись, возврат прежнего значения проходит как есть
            post["title"] = {"raw": post["title"]["raw"] + " | Сайт"}
            return httpx.Response(200, json=self.view(post))
        return resp


def test_value_changed_by_site_filter_is_rolled_back_automatically(db):
    fake = FilterSite()
    cid, pid, p, edit = ready(db, fake, title="Кухни")
    before = edit.before_value
    approve(db, fake, cid, edit)
    e = reload(db, edit)
    assert e.status == "failed" and e.error == "mismatch" and p["title"]["raw"] == before
    assert len(fake.writes) == 2  # наша запись и возврат прежнего значения


def test_reads_without_a_proposal_count_toward_the_hourly_limit(db, fake, monkeypatch):
    cid, pid, p = setup_client(db, fake)
    enable(db, cid)
    monkeypatch.setattr(se, "MAX_PROPOSALS_PER_HOUR", 3)
    kw = dict(client_id=cid, user_id=None, publication_id=pid, field="title", basis="manual", editor=editor_for(fake))
    for _ in range(3):  # то же значение: предложения нет, но сайт прочитан
        with pytest.raises(se.Refused) as ei:
            se.propose(db, site=site_of(db, cid), value=p["title"]["raw"], **kw)
        assert ei.value.code == "no_change"
    reads = fake.reads
    with pytest.raises(se.Refused) as ei:
        se.propose(db, site=site_of(db, cid), value=p["title"]["raw"], **kw)
    assert ei.value.code == "rate_limited" and fake.reads == reads
    assert db.scalar(select(func.count()).select_from(SiteEdit)) == 0
    view = se.view(db, cid, site_of(db, cid))
    assert all(ev["action"] != "proposal_read" for ev in view["journal"])


# ---------- сохранение сайта и удаление данных в ту же секунду (человек, клиент, сайт, затем замок и сами правки) ----------

def waits(bind, job):
    """Дождаться, пока действие встанет на блокировке (или закончится, если ждать ему нечего)."""
    until = time.monotonic() + 10
    while not job.done():
        with Session(bind=bind) as s:
            if s.scalar(text("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                             "AND wait_event_type = 'Lock'")):
                return
        assert time.monotonic() < until
        time.sleep(0.02)


@pytest.mark.parametrize("held", ["person", "client"])
@pytest.mark.parametrize("act", ["on", "off", "propose", "reject", "approve", "rollback", "check", "view", "write", "read"])
def test_saving_the_site_does_not_deadlock(db, fake, act, held):
    cid, pid, p, edit = ready(db, fake, title="Кухни")
    user = make_user(db)
    if act == "on":
        se.set_permission(db, client_id=cid, site=site_of(db, cid), user_id=user, on=False)
    if act in ("rollback", "check"):
        fake.fail_one_after = 500 if act == "check" else None
        approve(db, fake, cid, edit)
        fake.fail_one_after = None
    if act == "write":
        approve(db, fake, cid, edit, runner=Hold())
        se._job_slots.acquire()
    if act == "propose":  # устаревшее предложение и оборванная запись: перед чтением сайта их закрывает уборка
        db.add(SiteEdit(client_id=cid, site_id=edit.site_id, publication_id=pid, post_id=edit.post_id, post_url=edit.post_url,
                        field="excerpt", before_value="", after_value="Коротко", before_modified=edit.before_modified,
                        before_sha="0" * 64, status="applying", expires_at=now()))
        db.commit()
        db.execute(text("UPDATE site_edit SET expires_at = now() - interval '1 day', updated_at = now() - interval '1 day'"))
        db.commit()
    bind, eid, sha = db.get_bind(), edit.id, edit.before_sha
    db.rollback()
    kw = dict(client_id=cid, user_id=user)
    work = dict(edit_id=eid, editor=editor_for(fake), runner=Hold(), **kw)
    jobs = {
        "on": lambda s, site: se.set_permission(s, site=site, on=True, seen=SITE, **kw),
        "off": lambda s, site: se.set_permission(s, site=site, on=False, **kw),
        "propose": lambda s, site: se.propose(s, site=site, publication_id=pid, field="excerpt", value="Размеры и цены",
                                              basis="manual", editor=editor_for(fake), **kw),
        "reject": lambda s, site: se.reject(s, site=site, edit_id=eid, **kw),
        "approve": lambda s, site: se.approve(s, site=site, sha=sha, **work),
        "rollback": lambda s, site: se.start_rollback(s, site=site, **work),
        "check": lambda s, site: se.start_check(s, site=site, **work),
        "view": lambda s, site: se.view(s, cid, site),
        "write": lambda s, site: se.run_apply(eid, editor_for(fake)),
        "read": lambda s, site: se._note_read(s, cid, site.id),
    }

    def run():
        with Session(bind=bind) as s:
            try:
                jobs[act](s, site_of(s, cid))
            except se.Refused:
                pass  # сайт сменился, отказ законный; 500 дает только взаимная блокировка

    with ThreadPoolExecutor(1) as pool, Session(bind=bind) as save:
        save.execute(select(AppUser.id).where(AppUser.id == user).with_for_update())
        if held == "client":
            save.execute(select(Client.id).where(Client.id == cid).with_for_update())
        job = pool.submit(run)
        waits(bind, job)
        save.execute(select(Client.id).where(Client.id == cid).with_for_update())
        site = save.scalar(select(Site).where(Site.client_id == cid).with_for_update())
        se.on_site_changed(save, cid, site, "https://drugoi.example", "wordpress", user)
        site.url = "https://drugoi.example"
        save.execute(select(SiteEdit.id).where(SiteEdit.client_id == cid).with_for_update())  # удаление стирает и правки
        save.commit()
        job.result(timeout=15)
    if act == "write":  # поток сбой не бросает, а записывает
        db.expire_all()
        want = {"person": ("verified", None), "client": ("failed", "permission_off")}[held]  # человека поток не ждет
        assert (db.get(SiteEdit, eid).status, db.get(SiteEdit, eid).error) == want


@pytest.mark.parametrize("meanwhile, code", [
    ("UPDATE site SET url = 'https://drugoi.example'", "site_changed"),
    ("UPDATE site SET engine = 'tilda'", "not_wordpress"),
    ("UPDATE wp_credential SET status = 'needs_action'", "no_access"),
])
def test_permission_is_not_given_to_what_changed_meanwhile(db, fake, meanwhile, code):
    """Пока включение ждало сохранения сайта, сайт или доступ стали другими: согласие было не на это."""
    cid, pid, p = setup_client(db, fake)
    bind = db.get_bind()

    def run():
        with Session(bind=bind) as s:
            return refused(se.set_permission, s, client_id=cid, site=site_of(s, cid), user_id=None, on=True, seen=SITE)

    with ThreadPoolExecutor(1) as pool, Session(bind=bind) as save:
        save.execute(select(Client.id).where(Client.id == cid).with_for_update())
        job = pool.submit(run)
        waits(bind, job)
        save.execute(text(meanwhile))
        save.commit()
        assert job.result(timeout=15) == code
    db.rollback()
    assert not se.enabled(db, site_of(db, cid).id)


@pytest.mark.parametrize("action, status, end", [("approve", "proposed", "verified"), ("rollback", "verified", "rolled_back"),
                                                 ("check", "unknown", "verified")])
def test_background_work_does_not_touch_the_session_of_the_request(db, fake, action, status, end):
    """Маршрут перечитывает правку, пока поток начинает работу. Поток не читает ее через сеанс запроса: иначе
    соединение вернется в пул с открытой транзакцией, а работа может не начаться (Issue #1720)."""
    cid, pid, p, edit = ready(db, fake)
    if status != "proposed":
        approve(db, fake, cid, edit)
        edit = reload(db, edit)
        edit.status = status
        db.commit()
    jobs = []

    class Later:
        submit = staticmethod(jobs.append)

    kw = {"sha": edit.before_sha} if action == "approve" else {}
    fn = {"approve": se.approve, "rollback": se.start_rollback, "check": se.start_check}[action]
    row = fn(db, client_id=cid, site=site_of(db, cid), user_id=None, edit_id=edit.id, editor=editor_for(fake), runner=Later(), **kw)
    db.commit()
    db.expire(row)  # то же состояние, что внутри refresh маршрута
    with ThreadPoolExecutor(1) as pool:
        pool.submit(jobs.pop()).result(30)
    assert not db.in_transaction()
    assert reload(db, row).status == end
