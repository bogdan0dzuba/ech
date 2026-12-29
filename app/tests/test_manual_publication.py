"""Ручная публикация статьи и список вышедших материалов (Issue #317, B7.5, решение 94).

Служебная часть (content.py) проверяется на поддельной площадке из test_publisher, маршруты кабинета на клиенте
браузера. Главное: публикатор не берет строку, переведенную на ручную публикацию; пауза, снятие и смена текста
останавливают выдачу текста и отметку «вышло» в самом коде; вышедшие материалы без позиций и трафика."""
import base64
import hashlib
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from helpers import seal_baseline, sign_in
from notify_support import HEADERS, client_of
from sqlalchemy import select, text
from test_publisher import (
    SECRET,
    FakeChannel,
    FakeClock,
    Platform,
    Source,
    imp,
    make_client,
    new_article,
    pub,
    publisher,
    variant,
)

from echo_api.main import app
from echo_api.models import Article, ArticleVariant, AuditLog, Site
from echo_api.publishing import content as c
from echo_api.publishing import restore_guard
from echo_api.publishing.attention import DecisionError, check_url, decide

T0 = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)
SITE_URL = "https://kuhni.ru"
ART_URL = "https://kuhni.ru/kak-vybrat/"
BODY_HTML = "<p>v1</p>"


def sha(s):
    return hashlib.sha256(s.encode()).hexdigest()


def take(db, cid, aid, role="client"):
    done = c.take_manual(db, cid, pub(db, aid).id, user_id=None, role=role, now=T0)
    db.commit()
    return done


def actions(db, cid):
    db.expire_all()
    return [a.action for a in db.scalars(select(AuditLog).where(AuditLog.client_id == cid).order_by(AuditLog.id))]


# ---------- служебная часть ----------

def test_site_row_is_not_manual_until_taken_and_publisher_skips_taken_row(db):
    cid = make_client(db)
    aid = new_article(db, cid)
    row = pub(db, aid)
    assert row.mode == "auto"
    with pytest.raises(c.ManualError) as e:
        c.manual_text(db, cid, row.id)
    assert e.value.code == "not_manual"
    assert take(db, cid, aid) is True
    assert pub(db, aid).mode == "manual"
    plat = Platform()
    publisher(Source(site=FakeChannel(plat)), FakeClock(), page_ok=lambda u: True).run_once()
    assert plat.calls == 0 and pub(db, aid).status == "pending"  # автоматика строку не берет
    assert take(db, cid, aid) is False  # повтор нажатия
    assert actions(db, cid).count("manual_taken") == 1


def test_site_manual_flow_text_mark_and_audit(db):
    cid = make_client(db)
    aid = new_article(db, cid)
    take(db, cid, aid)
    row = pub(db, aid)
    m = c.show_manual_text(db, cid, row.id, user_id=None, role="client", now=T0, secret=None)
    assert m.channel == "site" and m.body == BODY_HTML and m.sha256 == sha(BODY_HTML) and m.title
    db.commit()
    assert c.mark_manual_published(db, cid, row.id, url=ART_URL, user_id=None, role="client", now=T0)
    db.commit()
    row = pub(db, aid)
    assert (row.status, row.url, row.published_sha256, row.published_at) == ("published", ART_URL, sha(BODY_HTML), T0)
    assert actions(db, cid)[-3:] == ["manual_taken", "manual_text_shown", "manual_published"]
    # повтор: строка уже не ждет
    with pytest.raises(c.ManualError) as e:
        c.mark_manual_published(db, cid, row.id, url=ART_URL, user_id=None, role="client", now=T0)
    assert e.value.code == "not_pending"


def test_site_url_must_belong_to_client_site_and_be_clean(db):
    cid = make_client(db)
    aid = new_article(db, cid)
    take(db, cid, aid)
    rid = pub(db, aid).id
    for url, code in (("https://evil.example/kak-vybrat/", "foreign_host"), ("http://kuhni.ru/x/", "invalid_url"),
                      ("javascript:alert(1)", "invalid_url"), ("https://u:p@kuhni.ru/x/", "invalid_url"),
                      ("https://kuhni.ru/a b", "invalid_url"), ("https://kuhni.ru:99999/", "invalid_url"),
                      ("https://localhost/x", "invalid_url"), ("", "invalid_url"), (None, "invalid_url")):
        with pytest.raises(c.ManualError) as e:
            c.mark_manual_published(db, cid, rid, url=url, user_id=None, role="client", now=T0)
        assert e.value.code == code, url
        db.rollback()
    assert pub(db, aid).status == "pending"
    # поддомен блога клиента разрешен
    assert c.mark_manual_published(db, cid, rid, url="https://blog.kuhni.ru/kak-vybrat/", user_id=None, role="client",
                                   now=T0)


def test_pause_blocks_text_mark_and_take_in_code(db):
    cid = make_client(db)
    aid = new_article(db, cid)
    take(db, cid, aid)
    rid = pub(db, aid).id
    c.set_pause(db, cid, user_id=None, role="client", reason="ремонт сайта", now=T0)
    db.commit()
    with pytest.raises(c.ManualError) as e:
        c.show_manual_text(db, cid, rid, user_id=None, role="client", now=T0, secret=None)
    assert e.value.code == "paused"
    with pytest.raises(c.ManualError) as e:
        c.mark_manual_published(db, cid, rid, url=ART_URL, user_id=None, role="client", now=T0)
    assert e.value.code == "paused"
    aid2 = new_article(db, cid, slug="vtoraya")
    with pytest.raises(c.ManualError) as e:
        c.take_manual(db, cid, pub(db, aid2).id, user_id=None, role="client", now=T0)
    assert e.value.code == "paused"
    db.rollback()
    assert pub(db, aid).status == "pending" and pub(db, aid2).mode == "auto"
    c.clear_pause(db, cid, user_id=None, role="admin", now=T0)
    db.commit()
    assert c.mark_manual_published(db, cid, rid, url=ART_URL, user_id=None, role="client", now=T0)


def test_changed_withdrawn_or_unapproved_article_is_refused(db):
    cid = make_client(db)
    aid = new_article(db, cid)
    take(db, cid, aid)
    rid = pub(db, aid).id
    imp(db, cid, body="v2")  # новый текст сбросил согласование
    for fn in (lambda: c.manual_text(db, cid, rid),
               lambda: c.mark_manual_published(db, cid, rid, url=ART_URL, user_id=None, role="client", now=T0)):
        with pytest.raises(c.ManualError) as e:
            fn()
        assert e.value.code == "not_approved"
    db.rollback()
    art = db.get(Article, aid, populate_existing=True)
    assert c.approve_article(db, cid, aid, art.content_sha256, user_id=None, role="client", now=T0)
    db.commit()
    c.manual_text(db, cid, rid)
    db.execute(text("UPDATE article SET withdrawn_at = now() WHERE id = :a"), {"a": aid})
    db.commit()
    with pytest.raises(c.ManualError) as e:
        c.manual_text(db, cid, rid)
    assert e.value.code == "withdrawn"
    db.rollback()
    db.execute(text("UPDATE article SET withdrawn_at = NULL, html = '<p>подмена</p>' WHERE id = :a"), {"a": aid})
    db.commit()
    with pytest.raises(c.ManualError) as e:
        c.manual_text(db, cid, rid)
    assert e.value.code == "text_changed"


def test_take_refused_when_post_may_have_gone_out_or_in_progress(db):
    cid = make_client(db)
    for i, (field, value) in enumerate((("maybe_posted", True), ("restore_check", True), ("reconcile_first", True),
                                        ("status", "unknown"), ("status", "published"), ("status", "failed"))):
        aid = new_article(db, cid, slug="s%d" % i)
        db.execute(text("UPDATE publication SET %s = :v, attempt_started_at = now(), url = 'https://kuhni.ru/x/', "
                        "published_sha256 = :h WHERE article_id = :a AND channel = 'site'" % field),
                   {"v": value, "a": aid, "h": "0" * 64} if field == "status" and value == "published" else
                   {"v": value, "a": aid, "h": None})
        db.commit()
        with pytest.raises(c.ManualError) as e:
            c.take_manual(db, cid, pub(db, aid).id, user_id=None, role="client", now=T0)
        assert e.value.code == "not_takeable", (field, value)
        db.rollback()
        assert pub(db, aid).mode == "auto"


def test_release_only_before_text_was_shown(db):
    cid = make_client(db)
    aid = new_article(db, cid)
    rid = pub(db, aid).id
    take(db, cid, aid)
    assert c.release_manual(db, cid, rid, user_id=None, role="client", now=T0) is True
    db.commit()
    assert pub(db, aid).mode == "auto"
    take(db, cid, aid)
    c.show_manual_text(db, cid, rid, user_id=None, role="client", now=T0, secret=None)
    db.commit()
    with pytest.raises(c.ManualError) as e:
        c.release_manual(db, cid, rid, user_id=None, role="client", now=T0)
    assert e.value.code == "text_shown"
    db.rollback()
    assert pub(db, aid).mode == "manual"
    # возвращенная строка снова идет автоматике
    aid2 = new_article(db, cid, slug="vtoraya")
    take(db, cid, aid2)
    c.release_manual(db, cid, pub(db, aid2).id, user_id=None, role="client", now=T0)
    db.commit()
    plat = Platform()
    publisher(Source(site=FakeChannel(plat)), FakeClock(), page_ok=lambda u: True).run_once()
    assert pub(db, aid2).status == "published" and pub(db, aid).status == "pending"


def test_only_human_roles_and_row_scope(db):
    cid = make_client(db)
    other = make_client(db, "drugoy", site="https://drugoy.ru")
    aid = new_article(db, cid)
    take(db, cid, aid)
    rid = pub(db, aid).id
    for fn in (lambda: c.take_manual(db, cid, rid, user_id=None, role="system", now=T0),
               lambda: c.release_manual(db, cid, rid, user_id=None, role="system", now=T0),
               lambda: c.show_manual_text(db, cid, rid, user_id=None, role="system", now=T0, secret=None),
               lambda: c.mark_manual_published(db, cid, rid, url=ART_URL, user_id=None, role="system", now=T0)):
        with pytest.raises(c.ManualError) as e:
            fn()
        assert e.value.code == "forbidden"
    with pytest.raises(c.ManualError) as e:  # строка чужого клиента
        c.manual_text(db, other, rid)
    assert e.value.code == "not_found"


def test_channel_variant_manual_text_needs_site_published_secret_and_pause(db):
    cid = make_client(db)
    aid = new_article(db, cid, variants=[variant("dzen")])
    var = db.scalar(select(ArticleVariant).where(ArticleVariant.article_id == aid))
    c.approve_variant(db, cid, aid, "dzen", var.content_sha256, user_id=None, role="client", now=T0)
    db.commit()
    rid = pub(db, aid, "dzen").id
    with pytest.raises(c.ManualError) as e:
        c.manual_text(db, cid, rid, secret=SECRET)
    assert e.value.code == "site_not_published"
    row = pub(db, aid)
    row.status, row.url, row.attempt_started_at = "published", ART_URL, T0
    db.commit()
    with pytest.raises(c.ManualError) as e:
        c.manual_text(db, cid, rid, secret=None)
    assert e.value.code == "secret_missing"
    shown = c.manual_text(db, cid, rid, secret=SECRET)
    assert "utm_source=dzen" in shown
    c.set_pause(db, cid, user_id=None, role="admin", reason="x", now=T0)
    db.commit()
    with pytest.raises(c.ManualError) as e:
        c.mark_manual_published(db, cid, rid, url="https://dzen.ru/a/xyz", user_id=None, role="client", now=T0,
                                secret=SECRET)
    assert e.value.code == "paused"
    db.rollback()
    c.clear_pause(db, cid, user_id=None, role="admin", now=T0)
    assert c.mark_manual_published(db, cid, rid, url="https://dzen.ru/a/xyz", user_id=None, role="client", now=T0,
                                   secret=SECRET)
    db.commit()
    assert pub(db, aid, "dzen").published_sha256 == sha(shown)
    with pytest.raises(c.ManualError) as e:  # канал: take только для сайта
        c.take_manual(db, cid, rid, user_id=None, role="client", now=T0)
    assert e.value.code == "not_site"


# ---------- кабинет ----------

URL = "/api/articles"


@pytest.fixture
def unsealed(web, gw, db):
    """Клиент браузера с сайтом, но без исходного среза показателей."""
    sign_in(web)
    cl = client_of(db, "ivan")
    db.add(Site(client_id=cl.id, url=SITE_URL, engine="other"))
    db.commit()
    return web, cl


@pytest.fixture
def owner(unsealed, db):
    web, cl = unsealed
    seal_baseline(db, cl.id)  # без запечатанного исходного среза строку сайта не взять (решение 85)
    return web, cl


def api_article(db, cl, slug="kak-vybrat", approve=True):
    item = c.ImportedArticle(slug=slug, title="Как выбрать кухню", html=BODY_HTML, meta_description="Описание",
                             content_sha256=sha(slug + BODY_HTML), merge_sha="a" * 40)
    aid = c.import_article(db, cl.id, item, now=T0).article_id
    if approve:
        art = db.get(Article, aid, populate_existing=True)
        assert c.approve_article(db, cl.id, aid, art.content_sha256, user_id=None, role="client", now=T0)
    db.commit()
    return aid


def post(web, aid, step, channel="site", **body):
    return web.post(f"{URL}/{aid}/manual/{channel}/{step}", json=body, headers=HEADERS)


def test_requires_login_and_owner_only_for_changes(owner, db):
    web, cl = owner
    aid = api_article(db, cl)
    anon = TestClient(app)
    assert anon.get(f"{URL}/{aid}/manual").status_code == 401
    assert anon.get("/api/published").status_code == 401
    for step in ("take", "release", "text", "published"):
        assert anon.post(f"{URL}/{aid}/manual/site/{step}", json={"url": ART_URL}, headers=HEADERS).status_code == 401
    db.execute(text("UPDATE membership SET role = 'member'"))
    db.commit()
    assert web.get(f"{URL}/{aid}/manual").status_code == 200
    assert web.get("/api/published").status_code == 200
    for step in ("take", "release", "text", "published"):
        assert post(web, aid, step, url=ART_URL).status_code == 403
    assert pub(db, aid).mode == "auto"


def test_undone_mark_is_not_offered_back_to_automation(owner, db):
    """Отметили «вышло», не открывая текста, и отметку отменили: вернуть строку автоматике кабинет не предлагает."""
    web, cl = owner
    aid = api_article(db, cl)
    assert post(web, aid, "take").json() == {"taken": True}
    assert post(web, aid, "published", url=ART_URL).json() == {"published": True}
    c.undo_manual_published(db, cl.id, pub(db, aid).id, reason="не тот адрес", user_id=None, now=T0)
    db.commit()
    assert web.get(f"{URL}/{aid}/manual").json()["rows"][0]["can_release"] is False
    assert post(web, aid, "release").json() == {"error": "text_shown"}


def test_manual_cabinet_flow_and_published_list(owner, db):
    web, cl = owner
    aid = api_article(db, cl)
    st = web.get(f"{URL}/{aid}/manual").json()
    assert st["paused"] is False
    assert [r["channel"] for r in st["rows"]] == ["site"]
    assert st["rows"][0] | {} == {"channel": "site", "mode": "auto", "status": "pending", "url": None,
                                  "published_at": None, "ready": False, "can_take": True, "can_release": False,
                                  "reason": None}
    assert post(web, aid, "text").json() == {"error": "not_manual"}  # автоматику без решения не отдаем
    assert post(web, aid, "take").json() == {"taken": True}
    row = web.get(f"{URL}/{aid}/manual").json()["rows"][0]
    assert row["mode"] == "manual" and row["ready"] and row["can_release"] and not row["can_take"]
    t = post(web, aid, "text").json()
    assert t == {"channel": "site", "title": "Как выбрать кухню", "meta_description": "Описание", "body": BODY_HTML,
                 "format": "html"}
    assert not web.get(f"{URL}/{aid}/manual").json()["rows"][0]["can_release"]  # текст выдан
    assert post(web, aid, "release").json() == {"error": "text_shown"}
    assert web.get("/api/published").json() == {"site_host": "kuhni.ru", "items": []}
    r = post(web, aid, "published", url="https://evil.example/x/")
    assert (r.status_code, r.json()) == (400, {"error": "foreign_host"})
    assert post(web, aid, "published", url=ART_URL).json() == {"published": True}
    assert post(web, aid, "published", url=ART_URL).json() == {"error": "not_pending"}
    lst = web.get("/api/published").json()
    assert lst["site_host"] == "kuhni.ru" and len(lst["items"]) == 1
    it = lst["items"][0]
    assert it["url"] == ART_URL and it["channel"] == "site" and it["manual"] is True and it["host"] == "kuhni.ru"
    assert it["title"] == "Как выбрать кухню" and it["published_at"] and it["withdrawn"] is False
    assert set(it) == {"article_id", "title", "channel", "manual", "published_at", "url", "host", "withdrawn", "blog"}
    assert it["blog"] is False  # вручную отмеченная строка не блог: у нее нет назначения (решение 120)
    assert actions(db, cl.id)[-3:] == ["manual_taken", "manual_text_shown", "manual_published"]
    # статья со статусом «вышла» в карточке
    assert web.get(f"{URL}/{aid}").json()["status"] == "published"


def test_section_answer_end_to_end_client_places_page_and_server_checks_host(owner, db):
    """Ответ клиента «в разделе сайта» на движке без канала (случай Лиды, решение 768): статья согласована, карточка
    называет ручную публикацию, клиент берет текст, ставит страницу сам и вносит адрес; сервер сверяет хост сайта и
    отмечает вышедшей. Страницу сервер не открывает и раздел адреса не сверяет (хвост Ж6 решения 768)."""
    web, cl = owner
    put = web.put("/api/site/blog-place", json={"place": "path", "url": "kuhni.ru/blog/"}, headers=HEADERS)
    assert put.status_code == 200
    aid = api_article(db, cl)
    card = web.get(f"{URL}/{aid}").json()
    assert card["status"] == "approved"
    assert card["publish_target"]["reason"] == "manual_section" and card["publish_target"]["ready"] is False
    assert post(web, aid, "take").json() == {"taken": True}
    assert post(web, aid, "text").json()["body"] == BODY_HTML
    assert post(web, aid, "published", url="https://evil.example/blog/x/").json() == {"error": "foreign_host"}
    assert post(web, aid, "published", url="https://www.kuhni.ru/blog/kak-vybrat/").json() == {"published": True}
    item = web.get("/api/published").json()["items"][0]
    assert item["url"] == "https://www.kuhni.ru/blog/kak-vybrat/" and item["manual"] is True
    assert web.get(f"{URL}/{aid}").json()["status"] == "published"


def test_cabinet_pause_blocks_actions_and_state_says_so(owner, db):
    web, cl = owner
    aid = api_article(db, cl)
    assert web.post("/api/publishing/pause", json={"reason": "ремонт"}, headers=HEADERS).status_code == 200
    st = web.get(f"{URL}/{aid}/manual").json()
    assert st["paused"] is True and st["rows"][0]["can_take"] is False and st["rows"][0]["reason"] == "paused"
    assert post(web, aid, "take").json() == {"error": "paused"}
    assert web.post("/api/publishing/resume", headers=HEADERS).status_code == 200
    assert post(web, aid, "take").json() == {"taken": True}
    assert web.post("/api/publishing/pause", json={"reason": "снова"}, headers=HEADERS).status_code == 200
    assert post(web, aid, "text").json() == {"error": "paused"}
    assert post(web, aid, "published", url=ART_URL).json() == {"error": "paused"}
    assert pub(db, aid).status == "pending"


def test_cabinet_isolation_and_bad_ids(owner, db):
    web, cl = owner
    aid = api_article(db, cl)
    assert web.get(f"{URL}/не-uuid/manual").status_code == 404
    assert post(web, aid, "take", channel="tg").status_code == 404  # tg автоматический: ручных действий нет
    assert post(web, aid, "take", channel="dzen").status_code == 404  # строки нет
    other = make_client(db, "drugoy", site="https://drugoy.ru")
    oid = new_article(db, other)
    assert web.get(f"{URL}/{oid}/manual").status_code == 404
    assert post(web, oid, "take").status_code == 404
    assert pub(db, oid).mode == "auto"
    assert web.get("/api/published").json()["items"] == []  # чужое не видно


def test_cabinet_channel_rows_are_listed_with_reason(owner, db):
    web, cl = owner
    item = c.ImportedArticle(slug="kak-vybrat", title="Как выбрать кухню", html=BODY_HTML, content_sha256=sha("x"),
                             merge_sha="a" * 40, variants=(variant("dzen"), variant("tg")))
    aid = c.import_article(db, cl.id, item, now=T0).article_id
    art = db.get(Article, aid, populate_existing=True)
    c.approve_article(db, cl.id, aid, art.content_sha256, user_id=None, role="client", now=T0)
    db.commit()
    rows = web.get(f"{URL}/{aid}/manual").json()["rows"]
    assert [r["channel"] for r in rows] == ["site", "dzen"]  # tg автоматический, в ручной части его нет
    dz = rows[1]
    assert dz["mode"] == "manual" and dz["ready"] is False
    assert dz["reason"] in ("variant_not_approved", "site_not_published")
    assert post(web, aid, "text", channel="dzen").status_code == 409


def test_withdrawn_flag_in_published_list(owner, db):
    web, cl = owner
    aid = api_article(db, cl)
    post(web, aid, "take")
    post(web, aid, "published", url=ART_URL)
    db.execute(text("UPDATE article SET withdrawn_at = :t WHERE id = :a"), {"t": T0 + timedelta(days=1), "a": aid})
    db.commit()
    assert web.get("/api/published").json()["items"][0]["withdrawn"] is True


def test_support_mode_reads_state_but_cannot_take_copy_or_mark(web, db, gw, monkeypatch):
    from test_support_mode import go, setup_two

    admin, petr, cid = setup_two(web, gw, monkeypatch)
    cl = client_of(db, "petr")
    db.add(Site(client_id=cl.id, url=SITE_URL, engine="other"))
    db.commit()
    seal_baseline(db, cl.id)
    aid = api_article(db, cl)
    admin.post("/api/support/start", json=go(cid), headers=HEADERS)
    assert admin.get(f"{URL}/{aid}/manual").status_code == 200  # поддержка видит состояние, не текст
    for step in ("take", "text", "published", "release"):
        r = post(admin, aid, step, url=ART_URL)
        assert (r.status_code, r.json()) == (403, {"error": "support_read_only"}), step
    assert admin.get("/api/published").json() == {"error": "support_forbidden"}
    assert pub(db, aid).mode == "auto"
    assert "manual_text_shown" not in actions(db, cl.id)


# ---------- приемка «документы» PR 419: срез, запрет после восстановления, хеш, площадка ----------

def test_take_waits_for_numbers_then_seals_baseline_itself(unsealed, db):
    from echo_api import site_baseline, site_health

    web, cl = unsealed
    aid = api_article(db, cl)
    for _ in range(2):
        r = post(web, aid, "take")
        assert (r.status_code, r.json()) == (409, {"error": "baseline_wait"})
    assert actions(db, cl.id).count(site_baseline.WAITING) == 1  # отказ не стирает начало ожидания скорости
    site_health.record(db, cl.id, "speed", SITE_URL, {"perf_mobile": 60, "perf_desktop": 80})
    db.commit()
    assert post(web, aid, "take").json() == {"taken": True}
    assert site_baseline.publish_gate(db, cl.id) is None


def test_site_take_and_text_need_sealed_baseline_like_publisher(db):
    cid = make_client(db, baseline=False)
    aid = new_article(db, cid)
    rid = pub(db, aid).id
    with pytest.raises(c.ManualError) as e:
        c.take_manual(db, cid, rid, user_id=None, role="client", now=T0)
    assert e.value.code == "baseline_wait"
    db.rollback()
    seal_baseline(db, cid)
    take(db, cid, aid)
    assert pub(db, aid).mode == "manual"


def test_cabinet_shows_baseline_reason_and_refuses_take(unsealed, db):
    web, cl = unsealed
    aid = api_article(db, cl)
    row = web.get(f"{URL}/{aid}/manual").json()["rows"][0]
    assert row["can_take"] is True and row["reason"] is None  # первое нажатие начинает ожидание чисел
    assert post(web, aid, "take").json() == {"error": "baseline_wait"}
    row = web.get(f"{URL}/{aid}/manual").json()["rows"][0]
    assert row["can_take"] is False and row["reason"] == "baseline_wait"
    assert pub(db, aid).mode == "auto"


def test_restore_hold_stops_take_text_and_mark_for_site_and_channels(db):
    cid = make_client(db)
    aid = new_article(db, cid, variants=[variant("dzen")])
    var = db.scalar(select(ArticleVariant).where(ArticleVariant.article_id == aid))
    c.approve_variant(db, cid, aid, "dzen", var.content_sha256, user_id=None, role="client", now=T0)
    take(db, cid, aid)
    row = pub(db, aid)
    row.status, row.url, row.attempt_started_at = "published", ART_URL, T0
    db.commit()
    dz = pub(db, aid, "dzen").id
    aid2 = new_article(db, cid, slug="vtoraya")
    restore_guard.hold(db, T0 + timedelta(hours=1), window_from=T0)
    db.commit()
    for fn in (lambda: c.take_manual(db, cid, pub(db, aid2).id, user_id=None, role="client", now=T0),
               lambda: c.manual_text(db, cid, dz, secret=SECRET),
               lambda: c.mark_manual_published(db, cid, dz, url="https://dzen.ru/a/xyz", user_id=None, role="client",
                                               now=T0, secret=SECRET)):
        with pytest.raises(c.ManualError) as e:
            fn()
        assert e.value.code in ("restore_hold", "not_pending")
        db.rollback()
    assert pub(db, aid2).mode == "auto"
    _not_out(db, cid, dz)  # статья вышла до запрета, пост мог выйти вместе с ней: сначала ответ человека (Issue #426)
    _imported_after_hold(db)
    restore_guard.release(db, T0 + timedelta(hours=2), user_id=None, note="проверка по BACKUP.md выполнена",
                          confirmed=True, without_ext=True)  # импорт статей релиза после запрета уже был (Issue #622)
    db.commit()
    assert c.manual_text(db, cid, dz, secret=SECRET)


def test_take_checks_text_hash(db):
    cid = make_client(db)
    aid = new_article(db, cid)
    db.execute(text("UPDATE article SET html = '<p>подмена</p>' WHERE id = :a"), {"a": aid})
    db.commit()
    with pytest.raises(c.ManualError) as e:
        c.take_manual(db, cid, pub(db, aid).id, user_id=None, role="client", now=T0)
    assert e.value.code == "text_changed"
    db.rollback()
    assert pub(db, aid).mode == "auto"


def test_channel_post_url_must_be_on_channel_platform(db):
    cid = make_client(db)
    aid = new_article(db, cid, variants=[variant("dzen")])
    var = db.scalar(select(ArticleVariant).where(ArticleVariant.article_id == aid))
    c.approve_variant(db, cid, aid, "dzen", var.content_sha256, user_id=None, role="client", now=T0)
    row = pub(db, aid)
    row.status, row.url, row.attempt_started_at = "published", ART_URL, T0
    db.commit()
    dz = pub(db, aid, "dzen").id
    for url in ("https://evil.example/a/xyz", "https://vk.com/wall1", "https://notdzen.ru/a", "https://dzen.ru.evil.example/a"):
        with pytest.raises(c.ManualError) as e:
            c.mark_manual_published(db, cid, dz, url=url, user_id=None, role="client", now=T0, secret=SECRET)
        assert e.value.code == "foreign_host", url
        db.rollback()
    assert c.mark_manual_published(db, cid, dz, url="https://m.dzen.ru/a/xyz", user_id=None, role="client", now=T0,
                                   secret=SECRET)


@pytest.mark.parametrize(("url", "code"), [
    *[(u, "not_material") for u in (
        "https://dzen.ru/", "https://dzen.ru/my_channel", "https://dzen.ru/studio", "https://dzen.ru/a/",
        "https://dzen.ru/b/", "https://dzen.ru/shorts/", "https://dzen.ru/video/watch/", "https://dzen.ru/video/abc",
        "https://dzen.ru/d/abc", "https://dzen.ru/id/abc", "https://dzen.ru/b/xyz/other", "https://dzen.ru/a/xyz/other",
        "https://zen.yandex.ru/")],
    *[(u, "foreign_host") for u in (
        "https://evil.dzen.ru/a/xyz", "https://dzen.ru:443/a/xyz", "https://dzen.ru.evil.example/a/xyz",
        "https://yandex.ru/a/xyz")],
])
def test_dzen_requires_material_address_in_both_confirmation_paths(url, code):
    with pytest.raises(DecisionError) as e:
        check_url(None, None, "dzen", url)
    assert (e.value.code, e.value.status) == (code, 400)
    assert c.channel_url_error("dzen", url) == code


@pytest.mark.parametrize("url", [
    "https://dzen.ru/a/abc123", "https://www.dzen.ru/a/abc123", "https://zen.yandex.ru/a/abc123",
    "https://DZEN.ru/b/abc123/", "https://dzen.ru/shorts/abc123", "https://dzen.ru/video/watch/abc123",
])
def test_dzen_material_addresses_are_accepted(url):
    assert check_url(None, None, "dzen", url) == url


@pytest.mark.parametrize("url", ["https://dzen.ru/a/abc123?from=channel",
                                  "https://dzen.ru/b/aX4jPP-Vg1CfPOkZ",
                                  "https://m.dzen.ru/b/aX4jPP-Vg1CfPOkZ"])
def test_dzen_invalid_address_does_not_mark_or_release_manual_row(db, url):
    cid = make_client(db)
    aid = new_article(db, cid, variants=[variant("dzen")])
    var = db.scalar(select(ArticleVariant).where(ArticleVariant.article_id == aid))
    c.approve_variant(db, cid, aid, "dzen", var.content_sha256, user_id=None, role="client", now=T0)
    row = pub(db, aid)
    row.status, row.url, row.attempt_started_at = "published", ART_URL, T0
    db.commit()
    rid = pub(db, aid, "dzen").id
    for invalid_url in ("https://dzen.ru/", "https://dzen.ru/b/", "https://dzen.ru/b/xyz/other"):
        with pytest.raises(c.ManualError) as e:
            c.mark_manual_published(db, cid, rid, url=invalid_url, user_id=None, role="client",
                                    now=T0, secret=SECRET)
        assert e.value.code == "not_material"
        db.rollback()
    assert pub(db, aid, "dzen").status == "pending"
    assert check_url(db, cid, "dzen", url) == url
    assert c.mark_manual_published(db, cid, rid, url=url, user_id=None, role="client", now=T0, secret=SECRET)
    db.commit()
    with pytest.raises(c.ManualError) as e:
        c.mark_manual_published(db, cid, rid, url=url, user_id=None, role="client", now=T0, secret=SECRET)
    assert e.value.code == "not_pending"


# ---------- приемка «сломай» PR 419: адреса и дата ----------

def test_site_url_rejects_backslash_fragment_utm_long_and_non_ascii_host(db):
    cid = make_client(db)
    aid = new_article(db, cid)
    take(db, cid, aid)
    rid = pub(db, aid).id
    bad = ("https://evil.example\\.kuhni.ru/kak-vybrat/", "https://kuhni.ru/kak-vybrat/#utm", "https://kuhni.ru/a?utm_source=x",
           "https://kuhni.ru/" + "a" * 400, "https://кухни.ru/x/", "https://kuhni.ru/a\\b")
    for url in bad:
        with pytest.raises(c.ManualError) as e:
            c.mark_manual_published(db, cid, rid, url=url, user_id=None, role="client", now=T0)
        assert e.value.code in ("invalid_url", "foreign_host"), url
        db.rollback()
    assert pub(db, aid).status == "pending"
    assert c.mark_manual_published(db, cid, rid, url="https://kuhni.ru/?p=123", user_id=None, role="client", now=T0)
    # опубликованный адрес годится для анонсов каналов
    from echo_api.publishing.marker import article_link
    assert article_link(pub(db, aid).url, "tg", "0" * 24).startswith("https://kuhni.ru/?p=123&utm_source=tg")


def test_marker_rejects_backslash_in_article_url():
    from echo_api.publishing.marker import VariantError, article_link

    with pytest.raises(VariantError):
        article_link("https://evil.example\\.kuhni.ru/x/", "tg", "0" * 24)


def test_manual_path_waits_for_publish_after(db):
    cid = make_client(db)
    aid = new_article(db, cid, publish_after=datetime(2099, 1, 1, tzinfo=UTC))
    rid = pub(db, aid).id
    with pytest.raises(c.ManualError) as e:
        c.take_manual(db, cid, rid, user_id=None, role="client", now=T0)
    assert e.value.code == "not_due"
    db.rollback()
    db.execute(text("UPDATE article SET publish_after = :t WHERE id = :a"),
               {"t": datetime(2020, 1, 1, tzinfo=UTC), "a": aid})
    db.commit()
    assert c.take_manual(db, cid, rid, user_id=None, role="client", now=T0)


def test_site_row_taken_before_hold_gets_no_text_and_no_mark_during_hold(db):
    """Приемка «документы» PR 419, Д5: строка сайта уже `manual` (взята до копии базы), запрет после восстановления."""
    cid = make_client(db)
    aid = new_article(db, cid)
    take(db, cid, aid)
    rid = pub(db, aid).id
    restore_guard.hold(db, T0 + timedelta(hours=1), window_from=T0)
    db.commit()
    for fn in (lambda: c.show_manual_text(db, cid, rid, user_id=None, role="client", now=T0, secret=None),
               lambda: c.mark_manual_published(db, cid, rid, url=ART_URL, user_id=None, role="client", now=T0)):
        with pytest.raises(c.ManualError) as e:
            fn()
        assert e.value.code in ("restore_hold", "not_pending")
        db.rollback()
    assert "manual_text_shown" not in actions(db, cid)
    _not_out(db, cid, rid)
    _imported_after_hold(db)
    restore_guard.release(db, T0 + timedelta(hours=2), user_id=None, note="проверка по BACKUP.md выполнена",
                          confirmed=True, without_ext=True)  # импорт статей релиза после запрета уже был (Issue #622)
    db.commit()
    assert c.manual_text(db, cid, rid)


def test_site_row_taken_then_site_address_changed_needs_new_baseline(db):
    cid = make_client(db)
    aid = new_article(db, cid)
    take(db, cid, aid)
    rid = pub(db, aid).id
    db.execute(text("UPDATE site SET url = 'https://novyj.ru' WHERE client_id = :c"), {"c": cid})
    db.commit()
    for fn in (lambda: c.manual_text(db, cid, rid),
               lambda: c.mark_manual_published(db, cid, rid, url="https://novyj.ru/x/", user_id=None, role="client",
                                               now=T0)):
        with pytest.raises(c.ManualError) as e:
            fn()
        assert e.value.code in ("baseline_missing", "baseline_unsealed")
        db.rollback()


def test_published_list_marks_blog_rows(owner, db):
    """Решение 120: строка блога на поддомене помечена `blog`. Issue #620: в «Вышедших» она только после живой проверки
    страницы (до нее строка awaiting и в список не попадает)."""
    from test_publisher import SECRET, FakeClock, publisher
    from test_publishing_blog import confirm

    from echo_api.models import ClientBlog, Site, now
    from echo_api.publishing.live import LiveSource

    web, cl = owner
    db.scalar(select(Site).where(Site.client_id == cl.id)).engine = "tilda"
    db.add(ClientBlog(client_id=cl.id, host="blog.kuhni.ru", verify_token="a" * 32, verified_at=now(), description="",
                      metrika_id=None))
    db.commit()
    api_article(db, cl)
    publisher(LiveSource(SECRET), FakeClock(now())).run_once()
    assert web.get("/api/published").json()["items"] == []  # передана в блог, страницы еще нет: не «вышла»
    confirm(db)
    items = web.get("/api/published").json()["items"]
    assert len(items) == 1 and items[0]["blog"] is True and items[0]["manual"] is False
    assert items[0]["url"] == "https://blog.kuhni.ru/kak-vybrat/" and items[0]["host"] == "blog.kuhni.ru"


def _not_out(db, cid, pub_id):
    decide(db, cid, pub_id, "not_published", user_id=None, role="admin", now=T0 + timedelta(hours=1), confirmed=True)
    db.commit()


def _imported_after_hold(db):
    """Снятие запрета только после полного импорта, начатого после включения (Issue #622, решение 1259)."""
    st = restore_guard.state(db)
    restore_guard.record_import(db, "release", sha="a" * 40, commit_time=None, missing=0, rc=0,
                                started_at=st.hold_since, finished_at=st.hold_since)


def test_channel_address_of_dzen_channel_page_gets_400_not_material(owner, db, monkeypatch):
    web, cl = owner
    monkeypatch.setenv("ECHO_MARKER_SECRET", base64.urlsafe_b64encode(SECRET).decode())
    aid = new_article(db, cl.id, variants=[variant("dzen")])
    var = db.scalar(select(ArticleVariant).where(ArticleVariant.article_id == aid))
    c.approve_variant(db, cl.id, aid, "dzen", var.content_sha256, user_id=None, role="client", now=T0)
    row = pub(db, aid)
    row.status, row.url, row.attempt_started_at = "published", ART_URL, T0
    db.commit()
    r = post(web, aid, "published", channel="dzen", url="https://dzen.ru/my_channel")
    assert (r.status_code, r.json()) == (400, {"error": "not_material"})
