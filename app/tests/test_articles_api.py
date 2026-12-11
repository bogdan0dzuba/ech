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


def add_article(db, client, slug="kak-vybrat", html=HTML, title="Как выбрать кухню: таблица размеров"):
    r = c.import_article(db, client.id, c.ImportedArticle(slug=slug, title=title, html=html,
                                                         content_sha256=sha(slug + html), merge_sha=MERGE), now=T0)
    db.commit()
    return r.article_id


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
    assert anon.post(f"{URL}/{aid}/decision", json={"decision": "approve"}, headers=HEADERS).status_code == 401
    db.execute(text("UPDATE membership SET role = 'member'"))
    db.commit()
    assert web.get(URL).status_code == 200  # читать может любой участник
    assert web.get(f"{URL}/{aid}").status_code == 200
    r = web.post(f"{URL}/{aid}/decision", json={"decision": "approve"}, headers=HEADERS)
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
    for r in (other.get(f"{URL}/{aid}"),
              other.post(f"{URL}/{aid}/decision", json={"decision": "approve"}, headers=HEADERS)):
        assert (r.status_code, r.json()) == (404, {"error": "not_found"})
    assert web.get(f"{URL}/not-a-uuid").status_code == 404
    assert db.get(Article, aid, populate_existing=True).status == "in_review"


def test_approve_then_repeat_and_audit(owner, db):
    web, client = owner
    aid = add_article(db, client)
    r = web.post(f"{URL}/{aid}/decision", json={"decision": "approve"}, headers=HEADERS)
    assert r.status_code == 200 and r.json()["status"] == "approved"
    art = db.get(Article, aid, populate_existing=True)
    assert art.approved_sha256 == art.content_sha256 and art.approved_by is not None
    again = web.post(f"{URL}/{aid}/decision", json={"decision": "approve"}, headers=HEADERS)
    assert again.status_code == 200
    assert actions(db, client).count("article_approved") == 1


def test_scheduled_published_failed_statuses(owner, db):
    web, client = owner
    aid = add_article(db, client)
    web.post(f"{URL}/{aid}/decision", json={"decision": "approve"}, headers=HEADERS)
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
    for body in ({"decision": "request_revision"}, {"decision": "reject", "comment": "  "}):
        r = web.post(f"{URL}/{aid}/decision", json=body, headers=HEADERS)
        assert (r.status_code, r.json()) == (400, {"error": "comment_required"})
    long = {"decision": "reject", "comment": "я" * 2001}
    assert web.post(f"{URL}/{aid}/decision", json=long, headers=HEADERS).json() == {"error": "comment_too_long"}
    assert web.post(f"{URL}/{aid}/decision", json={"decision": "bogus"}, headers=HEADERS).status_code == 422
    assert db.get(Article, aid, populate_existing=True).status == "in_review"

    r = web.post(f"{URL}/{aid}/decision", json={"decision": "request_revision", "comment": "Добавьте цены"},
                 headers=HEADERS)
    assert r.status_code == 200
    assert (r.json()["status"], r.json()["client_comment"]) == ("revision_requested", "Добавьте цены")
    r = web.post(f"{URL}/{aid}/decision", json={"decision": "reject", "comment": "Не подходит"}, headers=HEADERS)
    assert (r.json()["status"], r.json()["client_comment"]) == ("rejected", "Не подходит")
    # отклоненную не согласовать и не вернуть на правки
    for body in ({"decision": "approve"}, {"decision": "request_revision", "comment": "x"}):
        r = web.post(f"{URL}/{aid}/decision", json=body, headers=HEADERS)
        assert (r.status_code, r.json()) == (409, {"error": "not_decidable"})
    log = actions(db, client)
    assert "article_revision_requested" in log and "article_rejected" in log
    detail = [a.detail for a in db.scalars(select(AuditLog).where(AuditLog.action == "article_rejected"))]
    assert "Не подходит" not in str(detail)  # текст комментария в журнал не пишется


def test_revision_after_approval_resets_approval(owner, db):
    web, client = owner
    aid = add_article(db, client)
    web.post(f"{URL}/{aid}/decision", json={"decision": "approve"}, headers=HEADERS)
    r = web.post(f"{URL}/{aid}/decision", json={"decision": "request_revision", "comment": "Правки"}, headers=HEADERS)
    assert r.json()["status"] == "revision_requested"
    art = db.get(Article, aid, populate_existing=True)
    assert art.approved_sha256 is None and art.approved_at is None and art.approved_by is None


def test_decision_refused_after_publication_started(owner, db):
    web, client = owner
    aid = add_article(db, client)
    web.post(f"{URL}/{aid}/decision", json={"decision": "approve"}, headers=HEADERS)
    pub = db.scalar(select(Publication).where(Publication.article_id == aid))
    pub.status = "published"
    db.commit()
    for body in ({"decision": "reject", "comment": "поздно"}, {"decision": "request_revision", "comment": "поздно"}):
        r = web.post(f"{URL}/{aid}/decision", json=body, headers=HEADERS)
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


def test_decision_needs_origin(owner, db):
    web, client = owner
    aid = add_article(db, client)
    assert web.post(f"{URL}/{aid}/decision", json={"decision": "approve"}).status_code == 403


def test_html_is_text_only():
    html = "<p>a<script>alert(1)</script><b>b</b></p><style>x{}</style><p>&lt;i&gt;</p>"
    assert blocks_of(html) == [{"type": "p", "text": "ab"}, {"type": "p", "text": "<i>"}]
    assert blocks_of("") == []
    assert blocks_of("голый текст") == [{"type": "p", "text": "голый текст"}]
