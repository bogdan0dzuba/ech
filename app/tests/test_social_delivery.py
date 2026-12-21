"""Выпуск VK и Threads на синтетической очереди без внешних запросов."""

from datetime import timedelta

import pytest
from test_publisher import (
    T0,
    FakeChannel,
    FakeClock,
    Platform,
    Source,
    approve,
    imp,
    make_client,
    pub,
    publisher,
    variant,
)
from test_social_autopost import connect, enable

from echo_api.models import ArticleVariant, Brief
from echo_api.publishing import content


def setup_social(db, monkeypatch, channel, *, consent=True):
    cid = make_client(db)
    db.add(Brief(client_id=cid, data={"channels": channel}))
    connect(db, cid, channel)
    monkeypatch.setenv("ECHO_" + channel.upper() + "_AUTOPOST", "1")
    if consent:
        enable(db, cid, channel, T0 - timedelta(seconds=5))
    aid = imp(db, cid, variants=(variant(channel),)).article_id
    approve(db, cid, aid)
    return cid, aid


@pytest.mark.parametrize("channel", ["vk", "threads"])
def test_social_waits_for_page_and_sends_once(db, monkeypatch, channel):
    cid, aid = setup_social(db, monkeypatch, channel)
    assert pub(db, aid, channel).mode == "auto"
    assert pub(db, aid, channel).target == channel + ":123"
    site, social = Platform(), Platform()
    adapter = FakeChannel(social, channel=channel, target=channel + ":123", auto=False)
    live = False
    clock = FakeClock()
    worker = publisher(Source(site=FakeChannel(site), **{channel: adapter}), clock, page_ok=lambda _: live)
    for _ in range(2):
        worker.run_once()
    assert not adapter.items
    live = True
    for _ in range(4):
        clock.advance(hours=2)
        worker.run_once()
    assert len(adapter.items) == 1 and pub(db, aid, channel).status == "published", (
        pub(db, aid, channel).status,
        pub(db, aid, channel).last_reason,
        pub(db, aid).status,
    )


@pytest.mark.parametrize("channel", ["vk", "threads"])
def test_manual_row_never_promoted(db, monkeypatch, channel):
    cid, aid = setup_social(db, monkeypatch, channel, consent=False)
    enable(db, cid, channel, T0 + timedelta(seconds=1))
    assert pub(db, aid, channel).mode == "manual"


@pytest.mark.parametrize("channel", ["vk", "threads"])
@pytest.mark.parametrize("change", ["disable", "approve", "deselect"])
def test_permission_rechecked_after_page_probe(db, monkeypatch, channel, change):
    cid, aid = setup_social(db, monkeypatch, channel)
    site, social = Platform(), Platform()
    adapter = FakeChannel(social, channel=channel, target=channel + ":123", auto=False)
    probes = []

    def probe(_):
        probes.append(True)
        if change == "deselect":
            db.get(Brief, cid).data = {"channels": "tg"}
            db.commit()
        elif change == "disable":
            monkeypatch.delenv("ECHO_" + channel.upper() + "_AUTOPOST", raising=False)
        else:
            var = db.get(ArticleVariant, pub(db, aid, channel).variant_id)
            assert content.approve_variant(
                db, cid, aid, channel, var.content_sha256, user_id=None, role="client", now=T0
            )
            db.commit()
        return True

    worker = publisher(Source(site=FakeChannel(site), **{channel: adapter}), FakeClock(), page_ok=probe)
    for _ in range(3):
        worker.run_once()
    assert probes and not adapter.items
