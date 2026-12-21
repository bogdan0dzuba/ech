"""Цепочка от выбора площадки до транспорта. Только синтетические статьи и сайты."""
from datetime import timedelta

import pytest
from sqlalchemy import select
from test_publisher import T0, FakeChannel, FakeClock, Platform, Source, imp, make_client, pub, publisher, variant
from test_service_publication import activate
from test_tg_channel import bot  # noqa: F401

from echo_api.models import ArticleVariant, Brief, Site, TgChannel
from echo_api.publishing import content

CHAT = "-100123456789"


def ready(db, monkeypatch, *, earlier=True):
    cid = make_client(db)
    activate(db, monkeypatch, cid)
    row = TgChannel(client_id=cid, token_enc=b"test", token_last4="test", status="active", chat_id=CHAT,
                    autopost_since=T0 - timedelta(minutes=1) if earlier else T0 + timedelta(seconds=1),
                    autopost_site_url="https://kuhni.ru")
    db.add(Brief(client_id=cid, data={"channels": "tg"}))
    db.add(row)
    db.commit()
    aid = imp(db, cid, variants=(variant(), variant("vk"))).article_id
    return row, aid


def setup_worker(check):
    site, tg, clock = Platform(), Platform(), FakeClock()
    adapter = FakeChannel(tg, channel="tg", target=CHAT, auto=False)
    return publisher(Source(site=FakeChannel(site), tg=adapter), clock, page_ok=check), site, adapter, clock


def test_one_post_without_per_article_clicks_after_site(db, monkeypatch):
    row, aid = ready(db, monkeypatch)
    live = False
    worker, site, adapter, clock = setup_worker(lambda url: live)
    worker.run_once()
    worker.run_once()
    assert site.calls == 1 and pub(db, aid).status == "published" and not adapter.items
    live = True
    for _ in range(3):
        clock.advance(hours=2)
        worker.run_once()
    assert pub(db, aid, "tg").status == "published" and len(adapter.items) == 1
    assert "https://kuhni.ru/kak-vybrat/?utm_source=tg" in adapter.items[0].body
    assert pub(db, aid, "vk").status == "pending"
    assert db.get(ArticleVariant, pub(db, aid, "tg").variant_id).approved_sha256 is None


@pytest.mark.parametrize("stop", ["old", "off", "changed", "other", "revision", "changed_variant", "no_access"])
def test_no_post_without_matching_consent(db, monkeypatch, stop):
    row, aid = ready(db, monkeypatch, earlier=stop != "old")
    if stop == "off":
        row.autopost_since = None
    if stop == "other":
        row.chat_id = "-100654321"
    if stop == "changed":
        row.autopost_site_url = "https://another.example"
    if stop == "revision":
        pub(db, aid, "tg").last_reason = "variant_revision_requested"
    if stop == "no_access":
        row.status = "needs_action"
    if stop == "changed_variant":
        v = db.scalar(select(ArticleVariant).where(ArticleVariant.channel == "tg"))
        content.audit(db, row.client_id, "variant_revision_requested", role="client", object_id=v.id, now=T0)
    db.commit()
    worker, site, adapter, clock = setup_worker(lambda url: True)
    for _ in range(3):
        worker.run_once()
    assert site.calls == 1 and not adapter.items
    assert pub(db, aid, "tg").status == "pending"


@pytest.mark.parametrize("change", ["disable", "domain", "revoke", "pause", "version"])
def test_check_again_after_page_probe(db, monkeypatch, change):
    row, aid = ready(db, monkeypatch)
    checks = []

    def page_ok(url):
        checks.append(url)
        if change == "disable":
            row.autopost_since = None
        if change == "domain":
            db.scalar(select(Site).where(Site.client_id == row.client_id)).url = "https://another.example"
        if change == "revoke":
            row.status = "needs_action"
        if change == "version":
            db.get(ArticleVariant, pub(db, aid, "tg").variant_id).content_sha256 = "0" * 64
        if change == "pause":
            content.set_pause(db, row.client_id, user_id=None, role="admin", reason="пауза", now=T0)
        db.commit()
        return True

    worker, site, adapter, clock = setup_worker(page_ok)
    for _ in range(3):
        worker.run_once()
    assert checks and not adapter.items and pub(db, aid, "tg").status == "pending"


@pytest.mark.parametrize("short", [False, True])
def test_owner_connects_once_and_bot_receives_only_new_article(web, db, bot, monkeypatch, short):  # noqa: F811
    from helpers import seal_baseline, sign_in
    from test_publisher import SECRET
    from test_tg_autopost import toggle
    from test_tg_channel import CHAT as BOT_CHAT
    from test_tg_channel import connect, row

    from echo_api import tg_channel
    from echo_api.publishing.live import LiveSource

    sign_in(web)
    monkeypatch.setattr(tg_channel, "now", lambda: T0 - timedelta(seconds=10))
    access = connect(web).json()
    cid = row(db).client_id
    db.add(Brief(client_id=cid, data={"channels": "tg"}))
    db.add(Site(client_id=cid, url="https://kuhni.ru", engine="wordpress"))
    db.commit()
    seal_baseline(db, cid)
    activate(db, monkeypatch, cid)
    monkeypatch.setattr(tg_channel, "now", lambda: T0 - timedelta(seconds=5))
    assert toggle(web, access["connection_version"], True).json()["autopost_enabled"]
    lead = ("Как выбрать кухню и не ошибиться с размерами? Проверьте длину рабочей поверхности, "
            "глубину шкафов и свободное место для прохода. В статье разбираем расчет на примере.")
    announcement = variant() if short else variant(body=lead + "\n\n{{article_url}}")
    aid = imp(db, cid, variants=(announcement,)).article_id
    telegram = LiveSource(SECRET, telegram_transport=bot.transport).get(db, cid, "tg")
    site = Platform()
    worker = publisher(Source(site=FakeChannel(site), tg=telegram), FakeClock(), page_ok=lambda url: True)
    checks = []
    for _ in range(4):
        checks.append(worker.run_once().counts)
    sent = [body for method, body in bot.calls if method == "sendMessage"]
    if short:
        assert not sent and pub(db, aid, "tg").status == "failed"
        assert "Длина текста" in pub(db, aid, "tg").last_reason
        return
    assert sent, (pub(db, aid, "tg").status, pub(db, aid, "tg").last_reason, telegram is not None, checks)
    assert len(sent) == site.calls == 1 and str(sent[0]["chat_id"]) == str(BOT_CHAT)
    assert "https://kuhni.ru/kak-vybrat/?utm_source=tg" in sent[0]["text"]
    assert pub(db, aid, "tg").status == "published"


@pytest.mark.parametrize("declined", [True, False])
def test_auto_does_not_override_reimport_or_decline(db, monkeypatch, declined):
    row, aid = ready(db, monkeypatch)
    if declined:
        assert content.decline_channel(db, row.client_id, aid, "tg", user_id=None, role="client", now=T0)
        db.commit()
        imp(db, row.client_id, variants=(variant("vk"),))
    imp(db, row.client_id, variants=(variant(body="Другой текст {{article_url}}"), variant("vk")))
    worker, site, adapter, _ = setup_worker(lambda url: True)
    for _ in range(3):
        worker.run_once()
    assert site.calls == 1 and not adapter.items


@pytest.mark.parametrize("value", ["vk", "", None, "tg, unknown"])
def test_telegram_uses_current_brief(db, monkeypatch, value):
    row, aid = ready(db, monkeypatch)
    db.get(Brief, row.client_id).data = {"channels": value}
    db.commit()
    worker, site, adapter, clock = setup_worker(lambda _: True)
    for _ in range(3):
        clock.advance(hours=1)
        worker.run_once()
    assert site.calls == 1 and pub(db, aid).status == "published"
    assert not adapter.items
