"""Ручная выдача Threads и ограничения базы."""
from datetime import UTC, datetime

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from test_publisher import SECRET, make_client, new_article, pub, variant

from echo_api import brief
from echo_api.models import ArticleVariant
from echo_api.publishing import content as c
from echo_api.publishing.base import CHANNEL_RE

T0 = datetime(2026, 12, 10, 9, tzinfo=UTC)
ARTICLE = "https://kuhni.ru/kak-vybrat/"


def setup_threads(db, body="Анонс {{article_url}}"):
    cid = make_client(db)
    aid = new_article(db, cid, variants=[variant("threads", body)])
    var = db.scalar(select(ArticleVariant).where(ArticleVariant.article_id == aid))
    c.approve_variant(db, cid, aid, "threads", var.content_sha256, user_id=None, role="client", now=T0)
    db.commit()
    return cid, aid


def site_published(db, aid):
    site = pub(db, aid)
    site.status, site.url, site.attempt_started_at = "published", ARTICLE, T0
    db.commit()


def test_threads_brief_and_manual_flow(db):
    assert brief.normalize_channels("threads, tg; Threads") == "tg, threads"
    assert CHANNEL_RE.fullmatch("threads")
    cid, aid = setup_threads(db)
    row = pub(db, aid, "threads")
    assert row.mode == "manual"
    with pytest.raises(c.ManualError, match="еще не вышла"):
        c.manual_text(db, cid, row.id, secret=SECRET)
    site_published(db, aid)
    body = c.manual_text(db, cid, row.id, secret=SECRET)
    assert "utm_source=threads" in body
    for url in ("https://threads.com.evil.example/post", "https://notthreads.net/post",
                "https://example.com/post", "http://threads.com/post"):
        with pytest.raises(c.ManualError):
            c.mark_manual_published(db, cid, row.id, url=url, user_id=None, role="client", now=T0, secret=SECRET)
        db.rollback()
    assert c.mark_manual_published(db, cid, row.id, url="https://www.threads.com/@name/post/abc",
                                   user_id=None, role="client", now=T0, secret=SECRET)
    db.commit()
    assert pub(db, aid, "threads").published_sha256 == c.sha256_text(body)


@pytest.mark.parametrize("url", ["https://threads.net/@name/post/abc", "https://threads.com/@name/post/abc"])
def test_threads_domains(db, url):
    cid, aid = setup_threads(db)
    site_published(db, aid)
    assert c.mark_manual_published(db, cid, pub(db, aid, "threads").id, url=url, user_id=None,
                                   role="client", now=T0, secret=SECRET)


def test_final_text_limit_includes_tracking_link(db):
    cid, aid = setup_threads(db, "а" * 450 + " {{article_url}}")
    site_published(db, aid)
    row = pub(db, aid, "threads")
    with pytest.raises(c.ManualError) as err:
        c.manual_text(db, cid, row.id, secret=SECRET)
    assert err.value.code == "text_too_long"
    with pytest.raises(c.ManualError) as err:
        c.mark_manual_published(db, cid, row.id, url="https://threads.com/post/abc", user_id=None,
                                role="client", now=T0, secret=SECRET)
    assert err.value.code == "text_too_long"


@pytest.mark.parametrize("target", [None, "", "vk:12", "threads:invalid"])
def test_database_forbids_unbound_automatic_threads(db, target):
    _, aid = setup_threads(db)
    with pytest.raises(IntegrityError):
        db.execute(text("UPDATE publication SET mode = 'auto', target = :target "
                        "WHERE article_id = :id AND channel = 'threads'"),
                   {"id": aid, "target": target})
    db.rollback()
    assert pub(db, aid, "threads").mode == "manual"


def test_threads_defaults_to_manual_without_consent(db):
    from echo_api import social_autopost

    cid, aid = setup_threads(db)
    assert pub(db, aid, "threads").mode == "manual"
    assert social_autopost.permitted_target(db, cid, "threads", T0, T0) is None


def test_import_threads_variant(tmp_path):
    from test_publishing_import import pa, write, write_variant

    article = write(tmp_path, channels="site, threads")
    write_variant(article, channel="threads")
    parsed = pa(article)
    assert parsed.channels == ("site", "threads")
    assert parsed.variants[0].channel == "threads"
    assert parsed.variants[0].body == "Анонс: {{article_url}}"


@pytest.mark.parametrize("extra,accepted", [(0, True), (1, False)])
def test_threads_size_boundary_includes_link_and_emoji(db, extra, accepted):
    from echo_api.publishing.marker import render_variant

    cid, aid = setup_threads(db)
    site_published(db, aid)
    row = pub(db, aid, "threads")
    var = db.get(ArticleVariant, row.variant_id)
    # Длина ссылки зависит от адреса статьи и токена, поэтому считаем ее после подстановки.
    link = render_variant("{{article_url}}", article_url=ARTICLE, site_url="https://kuhni.ru",
                          key=row.idempotency_key, channel="threads", secret=SECRET)
    prefix = "👩‍💻" * 30
    padding = 500 - c.threads_size(prefix + link)
    assert padding > 0
    var.body = prefix + "а" * (padding + extra) + "{{article_url}}"
    var.body_sha256 = c.sha256_text(var.body)
    db.commit()
    assert c.threads_size("👩‍💻") == 11
    if accepted:
        assert c.threads_size(c.manual_text(db, cid, row.id, secret=SECRET)) == 500
    else:
        with pytest.raises(c.ManualError) as err:
            c.manual_text(db, cid, row.id, secret=SECRET)
        assert err.value.code == "text_too_long"
