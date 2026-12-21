"""Проверка страницы при штатном запуске публикатора (Issue #1142)."""
import importlib

from sqlalchemy import select
from test_publisher import (
    SECRET,
    T0,
    FakeChannel,
    FakeClock,
    Platform,
    Source,
    c,
    make_client,
    new_article,
    pub,
    publisher,
    variant,
)

from echo_api import indexnow_service
from echo_api.models import ArticleVariant
from echo_api.publishing import live_page
from echo_api.publishing.publisher import PAGE_RETRY

pmain = importlib.import_module("echo_api.publishing.__main__")
URL = "https://kuhni.ru/kak-vybrat/"


def ready_article(db):
    cid = make_client(db)
    aid = new_article(db, cid, variants=[variant("tg")])
    var = db.scalar(select(ArticleVariant).where(ArticleVariant.article_id == aid))
    assert c.approve_variant(db, cid, aid, "tg", var.content_sha256, user_id=None, role="client", now=T0)
    site = pub(db, aid)
    site.status, site.url = "published", URL
    db.commit()
    return aid


def test_run_checks_page_before_send_and_does_not_repeat(db, monkeypatch):
    aid = ready_article(db)
    clock, platform = FakeClock(), Platform()
    source = Source(tg=FakeChannel(platform, channel="tg", auto=False))
    results = [live_page.NOT_FOUND, live_page.NOT_READY, live_page.MISMATCH, RuntimeError(), live_page.OK]
    checked = []

    def check(url):
        checked.append(url)
        result = results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    original = pmain.Publisher
    monkeypatch.setattr(pmain, "Publisher", lambda *a, **kw: original(*a, **kw, clock=clock))
    monkeypatch.setattr(pmain, "LiveSource", lambda *a, **kw: source)
    monkeypatch.setattr(pmain, "marker_secret_from_env", lambda: SECRET)
    monkeypatch.setattr(pmain, "_deletion_alerts", lambda: None)
    monkeypatch.setattr(indexnow_service, "run_once", lambda sessions: {})
    monkeypatch.setattr(live_page, "check", check)
    for i in range(4):
        assert pmain.run() == 0
        row = pub(db, aid, "tg")
        assert row.status == "pending" and row.attempts == 0 and row.page_checks == i + 1
        assert platform.calls == 0
        clock.advance(seconds=PAGE_RETRY.total_seconds())
    assert pmain.run() == 0
    assert pub(db, aid, "tg").status == "published" and platform.calls == 1
    assert pmain.run() == 0
    assert platform.calls == 1 and checked == [URL] * 5


def test_publisher_without_page_callback_still_waits(db):
    aid = ready_article(db)
    platform = Platform()
    publisher(Source(tg=FakeChannel(platform, channel="tg", auto=False)), FakeClock()).run_once()
    row = pub(db, aid, "tg")
    assert row.status == "pending" and row.page_checks == 1 and platform.calls == 0
