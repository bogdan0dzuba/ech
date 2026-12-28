"""Сквозной прогон публикации и безопасной правки на настоящем тестовом WordPress (Issue #367, B12.8, решения 76, 91,
109).

Стенд: scripts/wp-stand/setup.sh up (WordPress 6.4.3, MariaDB, только 127.0.0.1; сайт по https на 8443 через
tls_front.py).
Без стенда все тесты пропускаются, в CI их нет. Запуск (из каталога app, после `setup.sh up` или `setup.sh reseed`):
    WP_STAND_LIVE=1 DATABASE_URL=... ECHO_TESTS_ALLOW_TRUNCATE=1 pytest -q tests/test_wp_stand_live.py
Что идет по настоящему коду: подключение доступа (wp_credentials.connect с проверкой прав и пароля приложения),
публикатор (LiveSource, WordPressChannel, WordPressAdapter), безопасная правка (site_edit: предложение, согласие,
запись, сверка, откат).
Поддельного нет: PostgreSQL настоящая, WordPress настоящий. Чужих сайтов тест не касается: адрес только
localhost, сертификат стенда доверяется только этим тестам (общие списки доверия не меняются).

Каждый тест берет уникальный slug, поэтому повторные запуски на одном стенде не мешают друг другу. Пароль приложения
Автора расходуется только проверкой отзыва (последний тест файла): перед повтором `setup.sh reseed`.
"""
import hashlib
import json
import os
import ssl
import time
import uuid
from urllib.parse import urlsplit

import httpx
import pytest
from sqlalchemy import select
from test_publisher import SECRET, FakeClock, Publisher, make_client, new_article, pub

from echo_api import site_edit as se
from echo_api import wp_credentials as wpc
from echo_api.database import session_factory
from echo_api.models import Publication, Site, SiteEdit, SiteEditEvent, now
from echo_api.publishing.base import ArticlePayload, Image
from echo_api.publishing.live import LiveSource
from echo_api.publishing.wordpress import WordPressAdapter

STAND = os.environ.get("WP_STAND_HTTPS", "https://127.0.0.1:8443")
CERT = os.environ.get("WP_STAND_CERT", "/tmp/wpstand/tls/cert.pem")
CREDS = os.environ.get("WP_STAND_CREDS", "/tmp/wpstand/creds.json")

LIVE = os.environ.get("WP_STAND_LIVE") == "1"
pytestmark = pytest.mark.skipif(not LIVE, reason="нужен тестовый WordPress: WP_STAND_LIVE=1")


def _ctx():
    return ssl.create_default_context(cafile=CERT)


class CountingTransport(httpx.HTTPTransport):
    """Настоящий транспорт, который считает отправленные запросы (доказательство «запроса к сайту не было»)."""
    sent = 0

    def handle_request(self, request):
        CountingTransport.sent += 1
        return super().handle_request(request)


def factory(creds):
    """Настоящий адаптер на стенд: проверка адреса отключена только для localhost (allow_local), сертификат стенда
    доверенный."""
    assert urlsplit(creds.site_url).hostname in ("127.0.0.1", "localhost"), "тест ходит только на стенд"
    return WordPressAdapter(creds, marker_secret=SECRET, allow_local=True, transport=CountingTransport(verify=_ctx()))


def editor():
    return se.Editor(factory)


@pytest.fixture(autouse=True, scope="module")
def live_requirements():
    """Явный живой прогон (WP_STAND_LIVE=1) не может «пройти» без стенда и базы: это ошибка, а не пропуск.
    Только localhost."""
    if not LIVE:
        return
    if urlsplit(STAND).hostname not in ("127.0.0.1", "localhost"):
        pytest.fail("WP_STAND_HTTPS: только localhost, боевые сайты не проверяются", pytrace=False)
    if not os.getenv("DATABASE_URL") or os.environ.get("ECHO_TESTS_ALLOW_TRUNCATE") != "1":
        pytest.fail("WP_STAND_LIVE=1 требует DATABASE_URL тестовой базы и ECHO_TESTS_ALLOW_TRUNCATE=1", pytrace=False)
    if not os.path.exists(CREDS) or not os.path.exists(CERT):
        pytest.fail("стенд не поднят (нет %s или %s): scripts/wp-stand/setup.sh up" % (CREDS, CERT), pytrace=False)


class Creds(dict):
    """Пароли приложений стенда: в трассировке pytest не печатаются."""

    def __repr__(self):
        return "<пароли стенда скрыты>"


@pytest.fixture(scope="module")
def pw():
    with open(CREDS, encoding="utf-8") as f:
        return Creds(json.load(f))


class Admin:
    """Прямой REST стенда под администратором: проверяет результат независимо от кода адаптера."""

    def __init__(self, pw):
        self.c = httpx.Client(base_url=STAND + "/wp-json/wp/v2", verify=_ctx(), timeout=30,
                              auth=("admin_test", pw["admin_test"].replace(" ", "")))

    def posts(self, slug):
        r = self.c.get("/posts", params={"slug": slug, "context": "edit", "status": "any"})
        r.raise_for_status()
        return r.json()

    def one(self, post_id):
        r = self.c.get("/posts/%d" % post_id, params={"context": "edit"})
        r.raise_for_status()
        return r.json()

    def create(self, **body):
        r = self.c.post("/posts", json=body)
        assert r.status_code == 201, r.text
        return r.json()

    def update(self, post_id, **body):
        r = self.c.post("/posts/%d" % post_id, json=body)
        assert r.status_code == 200, r.text
        return r.json()


@pytest.fixture
def admin(pw):
    a = Admin(pw)
    yield a
    a.c.close()


def connect_author(db, cid, pw):
    return wpc.connect(db, wpc.Checker(factory), cid, None, STAND, "author_test", pw["author_test"])


def new_client(db, pw):
    cid = make_client(db, slug="stand-" + uuid.uuid4().hex[:8], site=STAND)
    connect_author(db, cid, pw)
    return cid


def run_publisher(clock=None):
    return Publisher(session_factory(), LiveSource(SECRET, adapter_factory=factory), lambda m: True, secret=SECRET,
                     clock=clock or FakeClock()).run_once()


def published(db, pw, admin, **kw):
    """Клиент подключен, статья одобрена и выпущена настоящим публикатором.
    Возвращает (client_id, publication_id, post, slug)."""
    cid = new_client(db, pw)
    slug = "e2e-" + uuid.uuid4().hex[:10]
    aid = new_article(db, cid, slug=slug, **kw)
    run_publisher()
    row = pub(db, aid)
    assert row.status == "published", (row.status, row.last_reason)
    return cid, row.id, admin.one(int(row.external_id)), slug


def site_of(db, cid):
    return db.scalar(select(Site).where(Site.client_id == cid))


def propose(db, cid, pid, field, value):
    return se.propose(db, client_id=cid, site=site_of(db, cid), user_id=None, publication_id=pid, field=field,
                      value=value, basis="manual", editor=editor())


def approve(db, cid, edit):
    se.approve(db, client_id=cid, site=site_of(db, cid), user_id=None, edit_id=edit.id, sha=edit.before_sha,
               editor=editor(), runner=se.InlineRunner())
    db.expire_all()
    return db.get(SiteEdit, edit.id)


def rollback(db, cid, edit):
    se.start_rollback(db, client_id=cid, site=site_of(db, cid), user_id=None, edit_id=edit.id, editor=editor(),
                      runner=se.InlineRunner())
    db.expire_all()
    return db.get(SiteEdit, edit.id)


def enable(db, cid):
    se.set_permission(db, client_id=cid, site=site_of(db, cid), user_id=None, on=True, seen=site_of(db, cid).url)


# ---------- подключение ----------

def test_connect_accepts_author_and_refuses_editor(db, pw, monkeypatch):
    monkeypatch.setattr(wpc, "CHECK_INTERVAL", 0)  # предел обращений к сайту клиента здесь не проверяется
    cid = make_client(db, slug="stand-" + uuid.uuid4().hex[:8], site=STAND)
    with pytest.raises(wpc.ConnectError) as e:
        wpc.connect(db, wpc.Checker(factory), cid, None, STAND, "editor_test", pw["editor_test"])
    left = wpc.get(db, cid)  # строка может быть (счетчик обращений), но действующего доступа нет
    assert e.value.code == "excessive_rights" and (left is None or left.status == "revoked")
    row = connect_author(db, cid, pw)
    assert row.status == "active" and row.can_reconcile is False and row.app_password_uuid
    assert pw["author_test"].replace(" ", "") not in repr(row) and wpc.load(db, cid)[1] is False


# ---------- публикация настоящим публикатором ----------

def test_publisher_publishes_one_post_and_second_run_adds_nothing(db, pw, admin):
    cid, rid, post, slug = published(db, pw, admin)
    row = db.get(Publication, rid)
    assert row.url.startswith(STAND) and row.target == "wordpress:127.0.0.1"
    found = admin.posts(slug)
    assert len(found) == 1 and found[0]["status"] == "publish" and found[0]["id"] == post["id"]
    raw = found[0]["content"]["raw"]
    head = raw.split("-->")[0]
    assert raw.startswith("<!-- ref:") and "echo-" not in head  # в маркере только токен
    page = httpx.get(row.url, verify=_ctx(), timeout=30)
    assert page.status_code == 200 and "noindex" in page.text.lower()
    run_publisher(FakeClock())  # повторный проход: дубля нет
    assert len(admin.posts(slug)) == 1


def test_publisher_does_not_touch_foreign_post_with_same_slug(db, pw, admin):
    """Чужая запись с тем же slug цела: наша получает slug-2 и свой маркер (решение 19, без записи на чужом)."""
    cid = new_client(db, pw)
    slug = "e2e-" + uuid.uuid4().hex[:10]
    foreign = admin.create(title="Чужая запись", slug=slug, status="publish", content="<p>чужой текст</p>")
    aid = new_article(db, cid, slug=slug)
    run_publisher()
    row = pub(db, aid)
    assert row.status == "published" and row.url.rstrip("/").endswith(slug + "-2")
    after = admin.one(foreign["id"])
    assert after["title"]["raw"] == "Чужая запись" and after["content"]["raw"] == "<p>чужой текст</p>"
    assert after["modified_gmt"] == foreign["modified_gmt"]


# ---------- раздел для статей ----------

def run_one(db, cid, slug):
    aid = new_article(db, cid, slug=slug)
    run_publisher()
    return pub(db, aid)


@pytest.fixture
def stati(admin):
    """Раздел «Статьи» на стенде, убирается после теста."""
    r = admin.c.post("/categories", json={"name": "Статьи & обзоры", "slug": "stati"})
    assert r.status_code == 201, r.text
    yield r.json()["id"]
    admin.c.delete("/categories/%d" % r.json()["id"], params={"force": "true"})


def test_article_goes_to_the_section_found_on_connect(db, pw, admin, stati):
    """Раздел статей нашли сами при подключении: запись в нем и видна в списке раздела; без выбора все как раньше."""
    cid = new_client(db, pw)
    row = wpc.get(db, cid)
    assert (row.section_source, row.section_id, row.section_name) == ("auto", stati, "Статьи & обзоры")
    slug = "stand-section-" + uuid.uuid4().hex[:8]
    assert run_one(db, cid, slug).status == "published"
    assert admin.posts(slug)[0]["categories"] == [stati]
    page = httpx.get(STAND + "/category/stati/", verify=_ctx(), timeout=30)
    marker = admin.posts(slug)[0]["content"]["raw"].split("-->")[0]
    assert page.status_code == 200 and marker in page.text  # метка есть только у этой записи

    wpc.set_section(db, cid, None, None)  # сотрудник выбрал рубрику по умолчанию
    slug = "stand-default-" + uuid.uuid4().hex[:8]
    assert run_one(db, cid, slug).status == "published"
    assert admin.posts(slug)[0]["categories"] == [1]


def test_deleted_section_stops_the_article_before_the_post(db, pw, admin, stati):
    cid = new_client(db, pw)
    assert admin.c.delete("/categories/%d" % stati, params={"force": "true"}).status_code == 200
    slug = "stand-gone-" + uuid.uuid4().hex[:8]
    row = run_one(db, cid, slug)
    assert row.status == "failed" and "раздела для статей на сайте больше нет" in row.last_reason
    assert admin.posts(slug) == []


def test_section_deleted_after_the_check_is_noticed(db, pw, admin, stati, monkeypatch):
    """Issue 1488: раздел удалили между проверкой и записью. Запись вышла без рубрики, решает человек."""
    cid, real = new_client(db, pw), WordPressAdapter._require_section

    def deleted(self, section_id):
        real(self, section_id)
        assert admin.c.delete("/categories/%d" % stati, params={"force": "true"}).status_code == 200

    monkeypatch.setattr(WordPressAdapter, "_require_section", deleted)
    slug = "stand-race-" + uuid.uuid4().hex[:8]
    row = run_one(db, cid, slug)
    assert (row.status, row.needs_human) == ("unknown", True) and "без раздела" in row.last_reason
    post, = admin.posts(slug)
    assert post["categories"] == [] and row.external_id == str(post["id"])


# ---------- безопасная правка ----------

def test_safe_edit_title_then_excerpt_then_rollback(db, pw, admin):
    cid, rid, post, slug = published(db, pw, admin)
    enable(db, cid)
    before_raw, before_modified = post["content"]["raw"], post["modified_gmt"]

    # заголовок: символы, которые WordPress для роли Автор переписывает (амперсанд, кавычки): сверка идет по смыслу
    edit = propose(db, cid, rid, "title", 'Кухни «Север» & «Юг»: размеры и цены')
    assert edit.status == "proposed" and edit.before_value == post["title"]["raw"]
    assert admin.one(post["id"])["modified_gmt"] == before_modified  # предложение сайт не меняет
    done = approve(db, cid, edit)
    assert done.status == "verified", (done.status, done.error)
    cur = admin.one(post["id"])
    assert se._same(cur["title"]["raw"], 'Кухни «Север» & «Юг»: размеры и цены')
    # остальное в записи нетронуто
    assert cur["content"]["raw"] == before_raw and cur["slug"] == post["slug"] and cur["status"] == "publish"
    assert cur["link"] == post["link"] and cur["categories"] == post["categories"] and cur["author"] == post["author"]

    # краткое описание
    ex = approve(db, cid, propose(db, cid, rid, "excerpt", "Таблица размеров кухонь и как выбрать гарнитур."))
    assert ex.status == "verified", (ex.status, ex.error)
    assert se._same(admin.one(post["id"])["excerpt"]["raw"], "Таблица размеров кухонь и как выбрать гарнитур.")

    # откат возвращает прежнее значение, текст статьи по-прежнему тот же
    back = rollback(db, cid, ex)
    assert back.status == "rolled_back", (back.status, back.error)
    assert admin.one(post["id"])["excerpt"]["raw"] == ex.before_value
    back = rollback(db, cid, done)
    assert back.status == "rolled_back", (back.status, back.error)
    final = admin.one(post["id"])
    assert final["title"]["raw"] == post["title"]["raw"] and final["content"]["raw"] == before_raw


def test_safe_edit_without_permission_makes_no_request_to_site(db, pw, admin):
    cid, rid, post, slug = published(db, pw, admin)
    before = admin.one(post["id"])["modified_gmt"]
    sent = CountingTransport.sent
    with pytest.raises(se.Refused) as e:
        propose(db, cid, rid, "title", "Новый заголовок")
    assert e.value.code == "permission_off" and CountingTransport.sent == sent  # ни чтения, ни записи
    assert admin.one(post["id"])["modified_gmt"] == before


def test_safe_edit_refuses_post_changed_by_client_meanwhile(db, pw, admin):
    """Клиент поправил запись в админке между предложением и согласием: нашу правку не пишем поверх (stale)."""
    cid, rid, post, slug = published(db, pw, admin)
    enable(db, cid)
    edit = propose(db, cid, rid, "title", "Заголовок от Echo AI")
    admin.update(post["id"], title="Заголовок клиента")
    done = approve(db, cid, edit)
    assert done.status == "stale" and done.error == "changed_on_site"
    assert admin.one(post["id"])["title"]["raw"] == "Заголовок клиента"


def test_safe_edit_refuses_when_client_edited_other_part_of_post(db, pw, admin):
    """Поле то же, но запись правили (текст): метка изменения записи на сайте другая, предпросмотр устарел."""
    cid, rid, post, slug = published(db, pw, admin)
    enable(db, cid)
    edit = propose(db, cid, rid, "title", "Заголовок от Echo AI")
    # метка изменения WordPress точна до секунды: без паузы правка в ту же секунду метку не меняет
    # (тест тогда ничего не доказывает)
    time.sleep(1.1)
    changed = admin.update(post["id"], content=post["content"]["raw"] + "<p>Абзац клиента</p>")
    assert changed["modified_gmt"] != post["modified_gmt"]
    done = approve(db, cid, edit)
    assert done.status == "stale" and done.error == "changed_on_site"
    cur = admin.one(post["id"])
    assert cur["title"]["raw"] == post["title"]["raw"] and "Абзац клиента" in cur["content"]["raw"]


def test_safe_edit_rollback_does_not_overwrite_later_client_change(db, pw, admin):
    cid, rid, post, slug = published(db, pw, admin)
    enable(db, cid)
    done = approve(db, cid, propose(db, cid, rid, "title", "Заголовок от Echo AI"))
    assert done.status == "verified"
    admin.update(post["id"], title="Заголовок клиента позже")
    back = rollback(db, cid, done)
    assert back.status == "verified" and back.error == "changed_since"
    assert admin.one(post["id"])["title"]["raw"] == "Заголовок клиента позже"


def test_safe_edit_refuses_foreign_post_and_never_writes(db, pw, admin):
    """Чужая запись правке не подлежит, даже если строка публикации указывает на нее. На настоящем WordPress Автор чужую
    запись не читает вовсе (403): отказ приходит как site_error forbidden, до записи дело не доходит."""
    cid = new_client(db, pw)
    slug = "e2e-" + uuid.uuid4().hex[:10]
    foreign = admin.create(title="Чужая запись", slug=slug, status="publish", content="<p>без нашего маркера</p>")
    aid = new_article(db, cid, slug=slug + "-art")
    row = pub(db, aid)
    row.status, row.external_id, row.url, row.target, row.published_at = (
        "published", str(foreign["id"]), foreign["link"], "wordpress:127.0.0.1", now())
    db.commit()
    enable(db, cid)
    with pytest.raises(se.Refused) as e:
        propose(db, cid, row.id, "title", "Чужое не правим")
    assert e.value.code == "site_error" and e.value.extra.get("reason") == "forbidden"
    after = admin.one(foreign["id"])
    assert after["title"]["raw"] == "Чужая запись" and after["modified_gmt"] == foreign["modified_gmt"]


def test_safe_edit_refuses_own_post_without_our_marker(db, pw, admin):
    """Запись самого Автора, но не созданная публикатором (нет маркера): читается, но правке не подлежит (not_ours)."""
    cid = new_client(db, pw)
    slug = "e2e-" + uuid.uuid4().hex[:10]
    auth = (("author_test", pw["author_test"].replace(" ", "")))
    r = httpx.post(STAND + "/wp-json/wp/v2/posts", auth=auth, verify=_ctx(), timeout=30,
                   json={"title": "Запись автора", "slug": slug, "status": "publish", "content": "<p>вручную</p>"})
    assert r.status_code == 201, r.text
    mine = r.json()
    aid = new_article(db, cid, slug=slug + "-art")
    row = pub(db, aid)
    row.status, row.external_id, row.url, row.target, row.published_at = (
        "published", str(mine["id"]), mine["link"], "wordpress:127.0.0.1", now())
    db.commit()
    enable(db, cid)
    with pytest.raises(se.Refused) as e:
        propose(db, cid, row.id, "title", "Чужое не правим")
    assert e.value.code == "not_ours"
    assert admin.one(mine["id"])["title"]["raw"] == "Запись автора"


def test_safe_edit_journal_has_no_secrets(db, pw, admin):
    cid, rid, post, slug = published(db, pw, admin)
    enable(db, cid)
    approve(db, cid, propose(db, cid, rid, "title", "Заголовок без секретов в журнале"))
    plain = pw["author_test"].replace(" ", "")
    events = [(e.action, e.outcome, e.detail) for e in db.scalars(select(SiteEditEvent))]
    blob = json.dumps(events, ensure_ascii=False, default=str)
    assert plain not in blob and pw["author_test"] not in blob and STAND not in blob


# ---------- картинки статьи (решение 812) ----------

def _png(color, size=(800, 600)):
    import io

    from PIL import Image as PilImage

    buf = io.BytesIO()
    PilImage.new("RGB", size, color).save(buf, "PNG")
    return buf.getvalue()


def import_with_images(db, cid, slug, schema, hero):
    from echo_api.publishing import content as c

    def row(name, role, data, alt):
        return c.ImportedMedia(name=name, role=role, alt=alt, mime="image/png", width=800, height=600, size=len(data),
                               sha256=hashlib.sha256(data).hexdigest(), data=data)

    html = ('<p>Первый абзац статьи про картинки на тестовом сайте, достаточно длинный для проверки.</p>'
            '<p><img src="echo-media:schema.png" alt="Схема подачи воздуха в цехе" width="800" height="600" '
            'loading="lazy"></p>')
    item = c.ImportedArticle(slug=slug, title="Картинки на стенде " + slug, html=html,
                             content_sha256=hashlib.sha256((slug + "img").encode()).hexdigest(), merge_sha="a" * 40,
                             media=(row("schema.png", "inline", schema, "Схема подачи воздуха в цехе"),
                                    row("hero.png", "cover", hero, "Приточная вентиляция в цехе")))
    r = c.import_article(db, cid, item, now=now())
    db.commit()
    from test_publisher import approve as approve_article

    approve_article(db, cid, r.article_id)
    return r.article_id


def test_article_with_images_publishes_cover_and_inline_on_real_wordpress(db, pw, admin):
    cid = new_client(db, pw)
    slug = "img-" + uuid.uuid4().hex[:10]
    schema, hero = _png((200, 30, 30)), _png((20, 90, 200))
    aid = import_with_images(db, cid, slug, schema, hero)
    run_publisher()
    row = pub(db, aid)
    assert row.status == "published", (row.status, row.last_reason)
    post = admin.one(int(row.external_id))
    assert "echo-media:" not in post["content"]["raw"] and post["status"] == "publish"
    media_ids = {m["id"]: m for m in admin.c.get("/media", params={"per_page": 100, "context": "edit"}).json()}
    cover = media_ids[post["featured_media"]]
    assert cover["alt_text"] == "Приточная вентиляция в цехе" and cover["source_url"].endswith("%s-hero.png" % slug)
    inline = next(m for m in media_ids.values() if m["source_url"].endswith("%s-schema.png" % slug))
    assert inline["source_url"] in post["content"]["raw"] and inline["alt_text"] == "Схема подачи воздуха в цехе"
    assert httpx.get(inline["source_url"], verify=_ctx()).content == schema          # байты на сайте те же
    assert httpx.get(cover["source_url"], verify=_ctx()).content == hero
    # публичная страница (то, что видит читатель): обложка и картинка в тексте стоят в разметке, адреса открываются
    page = httpx.get(row.url, verify=_ctx(), timeout=30)
    assert page.status_code == 200 and "echo-media:" not in page.text
    body = page.text
    assert "%s-hero" % slug in body and "%s-schema" % slug in body            # обложка (миниатюра) и картинка в тексте
    assert 'alt="Приточная вентиляция в цехе"' in body and 'alt="Схема подачи воздуха в цехе"' in body
    import re
    srcs = re.findall(r'<img[^>]+src="([^"]+)"', body)
    assert len(srcs) >= 2
    for src in srcs:
        got = httpx.get(src if src.startswith("http") else STAND + src, verify=_ctx(), timeout=30)
        assert got.status_code == 200 and got.headers["content-type"].startswith("image/"), src


def test_images_are_not_uploaded_twice_after_post_was_removed(db, pw, admin):
    creds = wpc.load(db, new_client(db, pw))[0]
    schema = _png((10, 200, 10))
    img = Image(name="schema.png", role="inline", mime="image/png", width=800, height=600,
                sha256=hashlib.sha256(schema).hexdigest(), alt="Схема подачи воздуха в цехе", data=schema)
    slug = "rep-" + uuid.uuid4().hex[:10]
    art = ArticlePayload(key="echo-%s-1" % uuid.uuid4().hex[:8], slug=slug, title="Повтор " + slug,
                         html='<p><img src="echo-media:schema.png" alt="Схема подачи воздуха в цехе"></p>',
                         images=(img,))
    with factory(creds) as ad:
        first = ad.publish(art)
        admin.c.delete("/posts/%s" % first.external_id, params={"force": True}).raise_for_status()
        ad.publish(art)
    found = [m for m in admin.c.get("/media", params={"per_page": 100, "search": slug}).json()
             if m["source_url"].endswith("%s-schema.png" % slug)]
    assert len(found) == 1


# ---------- отключение (расходует пароль Автора: последним) ----------

def test_zz_disconnect_revokes_password_on_site(db, pw):
    """Отключение в кабинете: у нас стерто, на сайте пароль приложения отозван (порядок маршрута: сначала стереть,
    затем отозвать)."""
    cid = new_client(db, pw)
    creds, uuid_ = wpc.load(db, cid)[0], wpc.get(db, cid).app_password_uuid
    erased = wpc.revoke(db, cid, None)
    assert erased is not None and wpc.get(db, cid).status == "revoked"
    assert wpc.Checker(factory).revoke(cid, erased[0], erased[1]) is True and uuid_ == erased[1]
    with factory(creds) as a:
        assert not a.check_access().ok
