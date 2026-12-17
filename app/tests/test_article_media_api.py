"""Кабинет и картинки статьи (Issue #806): карточка с блоками-картинками и обложкой, файл только своему клиенту."""
import hashlib

import pytest
from fastapi.testclient import TestClient
from helpers import sign_in
from notify_support import HEADERS, client_of, web_user
from test_article_media import ALT, image_bytes
from test_articles_api import MERGE, T0, URL

from echo_api.main import app
from echo_api.models import ArticleMedia
from echo_api.publishing import content as c
from echo_api.publishing.media import SCHEME


@pytest.fixture
def owner(web, gw, db):
    sign_in(web)
    return web, client_of(db, "ivan")


HTML = ('<p>Первый абзац.</p><p><img src="%sschema.webp" alt="%s" width="800" height="600" loading="lazy"></p>'
        "<p>Второй абзац.</p>" % (SCHEME, ALT))


def add_with_media(db, client, html=HTML):
    schema, hero = image_bytes(), image_bytes("JPEG", color=(9, 90, 9))

    def row(name, role, data, mime, alt):
        return c.ImportedMedia(name=name, role=role, alt=alt, mime=mime, width=800, height=600, size=len(data),
                               sha256=hashlib.sha256(data).hexdigest(), data=data)

    item = c.ImportedArticle(slug="kak-vybrat", title="Как выбрать кухню: таблица размеров", html=html,
                             content_sha256=hashlib.sha256(html.encode()).hexdigest(), merge_sha=MERGE,
                             media=(row("schema.webp", "inline", schema, "image/webp", ALT),
                                    row("hero.jpg", "cover", hero, "image/jpeg", "Кухня в светлых тонах")))
    aid = c.import_article(db, client.id, item, now=T0).article_id
    db.commit()
    return aid, schema, hero


def test_card_has_image_block_and_cover_without_file_address(owner, db):
    web, client = owner
    aid, _, _ = add_with_media(db, client)
    card = web.get("%s/%s" % (URL, aid)).json()
    assert [b["type"] for b in card["blocks"]] == ["p", "image", "p"]
    assert card["blocks"][1] == {"type": "image", "name": "schema.webp", "alt": ALT, "width": 800, "height": 600}
    assert card["cover"] == {"name": "hero.jpg", "alt": "Кухня в светлых тонах", "width": 800, "height": 600}
    assert "echo-media" not in str(card) and "data" not in card


def test_card_without_images_has_no_cover(owner, db):
    web, client = owner
    item = c.ImportedArticle(slug="a", title="Заголовок статьи", html="<p>текст</p>", content_sha256="1" * 64,
                             merge_sha=MERGE)
    aid = c.import_article(db, client.id, item, now=T0).article_id
    db.commit()
    assert web.get("%s/%s" % (URL, aid)).json()["cover"] is None


def test_image_inside_table_or_list_stays_text(owner, db):
    web, client = owner
    html = '<ul><li>пункт <img src="%sschema.webp" alt="%s"></li></ul>' % (SCHEME, ALT)
    aid, _, _ = add_with_media(db, client, html)
    blocks = web.get("%s/%s" % (URL, aid)).json()["blocks"]
    assert [b["type"] for b in blocks] == ["ul"] and "[изображение: %s]" % ALT in blocks[0]["text"][0]


def test_media_file_served_to_owner_with_safe_headers(owner, db):
    web, client = owner
    aid, schema, hero = add_with_media(db, client)
    r = web.get("%s/%s/media/schema.webp" % (URL, aid))
    assert r.status_code == 200 and r.content == schema and r.headers["content-type"] == "image/webp"
    assert r.headers["x-content-type-options"] == "nosniff" and "sandbox" in r.headers["content-security-policy"]
    assert web.get("%s/%s/media/hero.jpg" % (URL, aid)).content == hero          # обложка
    for bad in ("nope.webp", "schema.png", "Schema.webp", "..%2Fx.webp", "a.svg"):
        assert web.get("%s/%s/media/%s" % (URL, aid, bad)).status_code == 404


def test_other_client_cannot_read_media(owner, db, gw):
    web, client = owner
    aid, _, _ = add_with_media(db, client)
    other = web_user(gw, "2002", "petr")
    assert other.get("%s/%s/media/schema.webp" % (URL, aid)).status_code == 404
    assert other.get("%s/%s" % (URL, aid)).status_code == 404
    assert TestClient(app).get("%s/%s/media/schema.webp" % (URL, aid)).status_code == 401
    assert db.query(ArticleMedia).count() == 2 and HEADERS


def test_decision_card_keeps_cover(owner, db):
    web, client = owner
    aid, _, _ = add_with_media(db, client)
    card = web.get("%s/%s" % (URL, aid)).json()
    r = web.post("%s/%s/decision" % (URL, aid), json={"decision": "approve", "content_sha256": card["content_sha256"]},
                 headers=HEADERS)
    assert r.status_code == 200 and r.json()["cover"]["name"] == "hero.jpg"


def test_card_and_file_with_longest_allowed_name(owner, db):
    web, client = owner
    name = "a" * 60 + ".jpeg"
    data = image_bytes("JPEG")
    html = '<p><img src="%s%s" alt="%s" width="800" height="600"></p>' % (SCHEME, name, ALT)
    item = c.ImportedArticle(
        slug="dlinnoe-imya", title="Как выбрать кухню: таблица размеров", html=html,
        content_sha256=hashlib.sha256(html.encode()).hexdigest(), merge_sha=MERGE,
        media=(c.ImportedMedia(name=name, role="inline", alt=ALT, mime="image/jpeg", width=800, height=600,
                               size=len(data), sha256=hashlib.sha256(data).hexdigest(), data=data),))
    aid = c.import_article(db, client.id, item, now=T0).article_id
    db.commit()
    card = web.get("%s/%s" % (URL, aid)).json()
    assert card["blocks"][0]["name"] == name
    assert web.get("%s/%s/media/%s" % (URL, aid, name)).content == data
