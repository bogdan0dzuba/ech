"""API статей кабинета /api/articles: список, карточка, решение. Изоляция клиентов, роли, журнал."""
import hashlib
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from helpers import sign_in
from notify_support import HEADERS, client_of, web_user
from sqlalchemy import select, text

from echo_api.articles_routes import blocks_of
from echo_api.main import app
from echo_api.models import Article, AuditLog, Publication
from echo_api.publishing import content as c

URL = "/api/articles"
T0 = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)
MERGE = "a" * 40
HTML = "<h2>Размеры</h2><p>Стандартная <b>высота</b> столешницы.</p><ul><li>85 см</li><li>90 см</li></ul><h3>Итог</h3>"


def sha(s):
    return hashlib.sha256(s.encode()).hexdigest()


def add_article(db, client, slug="kak-vybrat", html=HTML, title="Как выбрать кухню: таблица размеров",
                description=""):
    r = c.import_article(db, client.id, c.ImportedArticle(slug=slug, title=title, html=html, meta_description=description,
                                                         content_sha256=sha(slug + html + description),
                                                         merge_sha=MERGE), now=T0)
    db.commit()
    return r.article_id


def decide(web, aid, decision, comment=None, sha=...):
    """Решение с версией из карточки (обязательна). sha=None: поле не передается."""
    if sha is ...:
        sha = web.get(f"{URL}/{aid}").json()["content_sha256"]
    body = {"decision": decision}
    if comment is not None:
        body["comment"] = comment
    if sha is not None:
        body["content_sha256"] = sha
    return web.post(f"{URL}/{aid}/decision", json=body, headers=HEADERS)


@pytest.fixture
def owner(web, gw, db):
    sign_in(web)
    return web, client_of(db, "ivan")


def actions(db, client):
    db.expire_all()
    return [a.action for a in db.scalars(select(AuditLog).where(AuditLog.client_id == client.id).order_by(AuditLog.id))]


def test_requires_login_and_decision_owner_only(owner, db):
    web, client = owner
    aid = add_article(db, client)
    anon = TestClient(app)
    assert anon.get(URL).status_code == 401
    assert anon.get(f"{URL}/{aid}").status_code == 401
    body = {"decision": "approve", "content_sha256": "x"}
    assert anon.post(f"{URL}/{aid}/decision", json=body, headers=HEADERS).status_code == 401
    db.execute(text("UPDATE membership SET role = 'member'"))
    db.commit()
    assert web.get(URL).status_code == 200  # читать может любой участник
    assert web.get(f"{URL}/{aid}").status_code == 200
    r = decide(web, aid, "approve")
    assert (r.status_code, r.json()) == (403, {"error": "owner_only"})
    assert db.get(Article, aid, populate_existing=True).status == "in_review"


def test_empty_list_is_empty_not_fake(owner):
    web, _ = owner
    assert web.get(URL).json() == []


def test_list_and_detail_shape(owner, db):
    web, client = owner
    aid = add_article(db, client)
    items = web.get(URL).json()
    assert items == [{"id": str(aid), "slug": "kak-vybrat", "title": "Как выбрать кухню: таблица размеров",
                      "status": "in_review", "publish_at": None, "updated_at": items[0]["updated_at"]}]
    d = web.get(f"{URL}/{aid}").json()
    assert d["blocks"] == [
        {"type": "h2", "text": "Размеры"},
        {"type": "p", "text": "Стандартная высота столешницы."},
        {"type": "ul", "text": ["85 см", "90 см"]},
        {"type": "h3", "text": "Итог"},
    ]
    assert {"id", "slug", "title", "status", "publish_at", "updated_at", "meta_description", "blocks",
            "client_comment"} <= set(d)
    assert d["client_comment"] is None and d["publish_at"] is None


def test_other_client_article_is_404(owner, db, gw):
    web, client = owner
    aid = add_article(db, client)
    other = web_user(gw, "2002", "petr")
    assert other.get(URL).json() == []
    body = {"decision": "approve", "content_sha256": "x"}
    for r in (other.get(f"{URL}/{aid}"), other.post(f"{URL}/{aid}/decision", json=body, headers=HEADERS)):
        assert (r.status_code, r.json()) == (404, {"error": "not_found"})
    assert web.get(f"{URL}/not-a-uuid").status_code == 404
    assert db.get(Article, aid, populate_existing=True).status == "in_review"


def test_approve_then_repeat_and_audit(owner, db):
    web, client = owner
    aid = add_article(db, client)
    r = decide(web, aid, "approve")
    assert r.status_code == 200 and r.json()["status"] == "approved"
    art = db.get(Article, aid, populate_existing=True)
    assert art.approved_sha256 == art.content_sha256 and art.approved_by is not None
    again = decide(web, aid, "approve")
    assert again.status_code == 200
    assert actions(db, client).count("article_approved") == 1


def test_scheduled_published_failed_statuses(owner, db):
    web, client = owner
    aid = add_article(db, client)
    decide(web, aid, "approve")
    pub = db.scalar(select(Publication).where(Publication.article_id == aid))
    art = db.get(Article, aid, populate_existing=True)
    art.publish_after = T0 + timedelta(days=1)
    db.commit()
    d = web.get(f"{URL}/{aid}").json()
    assert d["status"] == "scheduled" and d["publish_at"].startswith("2026-12-11")
    pub.status, pub.published_at = "published", T0 + timedelta(days=1, hours=1)
    db.commit()
    d = web.get(f"{URL}/{aid}").json()
    assert d["status"] == "published" and d["publish_at"].startswith("2026-12-11T10")
    pub.status = "failed"
    db.commit()
    assert web.get(f"{URL}/{aid}").json()["status"] == "failed"


def test_request_revision_and_reject_need_comment(owner, db):
    web, client = owner
    aid = add_article(db, client)
    for d, note in (("request_revision", None), ("reject", "  ")):
        r = decide(web, aid, d, note)
        assert (r.status_code, r.json()) == (400, {"error": "comment_required"})
    assert decide(web, aid, "reject", "я" * 2001).json() == {"error": "comment_too_long"}
    assert decide(web, aid, "reject", "a\x00b").json() == {"error": "invalid_comment"}  # NUL: 400, не 500
    assert decide(web, aid, "reject", "a\x07b").json() == {"error": "invalid_comment"}
    raw = web.get(f"{URL}/{aid}").json()["content_sha256"]
    sur = web.post(f"{URL}/{aid}/decision", headers={**HEADERS, "Content-Type": "application/json"},
                   content=('{"decision": "reject", "content_sha256": "%s", "comment": "x\\ud800y"}' % raw).encode())
    assert (sur.status_code, sur.json()) == (400, {"error": "invalid_comment"})  # одиночный суррогат: 400, не 500
    assert decide(web, aid, "bogus").status_code == 422
    assert db.get(Article, aid, populate_existing=True).status == "in_review"

    r = decide(web, aid, "request_revision", "Добавьте\nцены\tсейчас")  # перевод строки и табуляция разрешены
    assert r.status_code == 200
    assert (r.json()["status"], r.json()["client_comment"]) == ("revision_requested", "Добавьте\nцены\tсейчас")
    r = decide(web, aid, "reject", "Не подходит")
    assert (r.json()["status"], r.json()["client_comment"]) == ("rejected", "Не подходит")
    # отклоненную не согласовать и не вернуть на правки
    for d, note in (("approve", None), ("request_revision", "x")):
        r = decide(web, aid, d, note)
        assert (r.status_code, r.json()) == (409, {"error": "not_decidable"})
    log = actions(db, client)
    assert "article_revision_requested" in log and "article_rejected" in log
    detail = [a.detail for a in db.scalars(select(AuditLog).where(AuditLog.action == "article_rejected"))]
    assert "Не подходит" not in str(detail)  # текст комментария в журнал не пишется


def test_revision_after_approval_resets_approval(owner, db):
    web, client = owner
    aid = add_article(db, client)
    decide(web, aid, "approve")
    r = decide(web, aid, "request_revision", "Правки")
    assert r.json()["status"] == "revision_requested"
    art = db.get(Article, aid, populate_existing=True)
    assert art.approved_sha256 is None and art.approved_at is None and art.approved_by is None


def test_decision_refused_after_publication_started(owner, db):
    web, client = owner
    aid = add_article(db, client)
    decide(web, aid, "approve")
    pub = db.scalar(select(Publication).where(Publication.article_id == aid))
    pub.status = "published"
    db.commit()
    for d in ("reject", "request_revision"):
        r = decide(web, aid, d, "поздно")
        assert (r.status_code, r.json()) == (409, {"error": "not_decidable"})
    assert db.get(Article, aid, populate_existing=True).status == "approved"


def test_stale_version_refused_and_matching_accepted(owner, db):
    web, client = owner
    aid = add_article(db, client)
    seen = web.get(f"{URL}/{aid}").json()["content_sha256"]
    c.import_article(db, client.id, c.ImportedArticle(slug="kak-vybrat", title="Как выбрать кухню: таблица размеров",
                                                     html="<p>новая версия</p>", content_sha256=sha("new"),
                                                     merge_sha=MERGE), now=T0)
    db.commit()
    r = web.post(f"{URL}/{aid}/decision", json={"decision": "approve", "content_sha256": seen}, headers=HEADERS)
    assert (r.status_code, r.json()) == (409, {"error": "stale_version"})
    now_sha = web.get(f"{URL}/{aid}").json()["content_sha256"]
    ok = web.post(f"{URL}/{aid}/decision", json={"decision": "approve", "content_sha256": now_sha}, headers=HEADERS)
    assert ok.status_code == 200 and ok.json()["status"] == "approved"


def test_version_is_required(owner, db):
    web, client = owner
    aid = add_article(db, client)
    for sha_value in (None, ""):
        r = decide(web, aid, "approve", sha=sha_value)
        assert (r.status_code, r.json()) == (400, {"error": "version_required"})
    r = decide(web, aid, "approve", sha="0" * 64)
    assert (r.status_code, r.json()) == (409, {"error": "stale_version"})
    assert db.get(Article, aid, populate_existing=True).status == "in_review"
    assert "article_approved" not in actions(db, client)


def test_import_between_check_and_write_is_stale(owner, db, monkeypatch):
    """Импорт подменил текст после проверки версии, до записи: ответ stale_version, согласования нет."""
    web, client = owner
    aid = add_article(db, client)
    seen = web.get(f"{URL}/{aid}").json()["content_sha256"]
    real = c.approve_article

    def racing(dbs, cid, art_id, expected, **kw):
        c.import_article(dbs, cid, c.ImportedArticle(slug="kak-vybrat", title="Как выбрать кухню: таблица размеров",
                                                    html="<p>другой</p>", content_sha256=sha("race"),
                                                    merge_sha=MERGE), now=T0)
        dbs.commit()  # как отдельный сеанс импорта: изменение уже зафиксировано
        return real(dbs, cid, art_id, expected, **kw)

    monkeypatch.setattr(c, "approve_article", racing)
    r = decide(web, aid, "approve", sha=seen)
    assert (r.status_code, r.json()) == (409, {"error": "stale_version"})
    db.expire_all()
    assert db.get(Article, aid).approved_sha256 is None


def test_meta_description_from_import_and_reset_on_change(owner, db):
    web, client = owner
    aid = add_article(db, client)
    assert web.get(f"{URL}/{aid}").json()["meta_description"] == ""  # нет данных, не выдумываем
    add_article(db, client, description="Таблица размеров кухонь и расчет высоты столешницы.")
    d = web.get(f"{URL}/{aid}").json()
    assert d["meta_description"].startswith("Таблица размеров")
    assert decide(web, aid, "approve").json()["status"] == "approved"
    add_article(db, client, description="Другое описание статьи для поиска.")  # новая версия файла
    d = web.get(f"{URL}/{aid}").json()
    assert d["status"] == "in_review" and d["meta_description"].startswith("Другое")


def test_meta_description_limit():
    import pytest as _pytest
    with _pytest.raises(c.ContentError):
        c.ImportedArticle(slug="a-b", title="t", html="<p>x</p>", meta_description="я" * 301,
                          content_sha256=sha("a"), merge_sha=MERGE)


def test_decision_needs_origin(owner, db):
    web, client = owner
    aid = add_article(db, client)
    assert web.post(f"{URL}/{aid}/decision", json={"decision": "approve", "content_sha256": "x"}).status_code == 403


def test_nested_lists_keep_all_text():
    html = "<ul><li>Первый<ul><li>Вложенный</li></ul></li><li>Второй</li></ul><p>после</p>"
    assert blocks_of(html) == [{"type": "ul", "text": ["Первый", "Вложенный", "Второй"]},
                               {"type": "p", "text": "после"}]
    html = "<ol><li>a</li><li>b <ul><li>c</li></ul> хвост</li></ol>"
    assert blocks_of(html) == [{"type": "ul", "text": ["a", "b", "c", "хвост"]}]
    assert blocks_of("<ul><li><p>абзац в пункте</p></li><li>два</li></ul>") == [
        {"type": "ul", "text": ["абзац в пункте", "два"]}]
    assert blocks_of("<li>одиночный</li>") == [{"type": "p", "text": "одиночный"}]
    assert blocks_of("<ul><li>не закрыт") == [{"type": "ul", "text": ["не закрыт"]}]


def test_html_is_text_only():
    html = "<p>a<script>alert(1)</script><b>b</b></p><style>x{}</style><p>&lt;i&gt;</p>"
    assert blocks_of(html) == [{"type": "p", "text": "ab"}, {"type": "p", "text": "<i>"}]
    assert blocks_of("") == []
    assert blocks_of("голый текст") == [{"type": "p", "text": "голый текст"}]
