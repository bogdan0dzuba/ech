"""R138. Решение по отдельному анонсу через кабинет, настоящая тестовая база, без сети."""
from concurrent.futures import ThreadPoolExecutor

import pytest
from helpers import sign_in
from notify_support import HEADERS, client_of, web_user
from sqlalchemy import select, text
from test_articles_api import HTML, MERGE, T0, URL, actions, decide, sha

from echo_api.models import Article, Publication
from echo_api.publishing import content


def packet(html=HTML, suffix=""):
    body = " Подробности о размерах модулей и расчетах для планировки кухни. " * 3 + "{{article_url}}" + suffix
    variants = tuple(content.ImportedVariant(c, c + body, sha(c + suffix))
                     for c in ("tg", "vk", "dzen"))
    return content.ImportedArticle(slug="kitchen", title="Размеры кухни", html=html, content_sha256=sha(html),
                                   merge_sha=MERGE, variants=variants)


@pytest.fixture
def sample(web, gw, db):
    sign_in(web)
    client = client_of(db, "ivan")
    aid = content.import_article(db, client.id, packet(), now=T0).article_id
    db.commit()
    return web, client, aid


def post(web, aid, channel="tg", decision="approve", **over):
    body = {"decision": decision, "content_sha256": sha(channel), "article_sha256": sha(HTML), **over}
    return web.post(f"{URL}/{aid}/variants/{channel}/decision", json=body, headers=HEADERS)


def rows(card):
    return {v["channel"]: v for v in card["variants"]}


def test_decisions_independent_of_site_and_other_channels(sample, db):
    web, client, aid = sample
    before = rows(web.get(f"{URL}/{aid}").json())
    assert set(before) == {"tg", "vk", "dzen"}
    assert before["tg"] == dict(channel="tg", body=packet().variants[0].body, approved=False, content_sha256=sha("tg"),
                                mode="auto", status="pending", can_approve=True, can_decline=True,
                                can_request_revision=True, revision_requested=False, preview_body=None,
                                preview_estimated=False)
    assert before["vk"]["mode"] == "manual"
    card = post(web, aid).json()
    assert card["status"] == "in_review"
    assert rows(card)["tg"]["approved"] and not rows(card)["tg"]["can_approve"]
    assert rows(card)["vk"] == before["vk"]
    assert post(web, aid).status_code == 200
    assert actions(db, client).count("variant_approved") == 1
    assert post(web, aid, "site", "decline").status_code == 409
    assert post(web, aid, "unknown").status_code == 409
    result = post(web, aid, "vk", "decline")
    assert set(rows(result.json())) == {"tg", "dzen"}
    assert post(web, aid, "vk").status_code == 409
    assert actions(db, client).count("channel_declined") == 1
    assert db.get(Article, aid, populate_existing=True).approved_sha256 is None
    assert rows(decide(web, aid, "approve").json())["tg"]["approved"]
    assert all(p.status == "pending" for p in db.scalars(select(Publication)))


def test_owner_only_and_project_scope(sample, db, gw):
    web, _, aid = sample
    other = web_user(gw, "2002", "petr")
    oid = content.import_article(db, client_of(db, "petr").id, packet(), now=T0).article_id
    db.commit()
    assert post(other, aid).status_code == 404
    assert other.get(f"{URL}/{aid}").status_code == 404
    assert post(other, oid).status_code == 200
    db.execute(text("UPDATE membership SET role = 'member'"))
    db.commit()
    variant = rows(web.get(f"{URL}/{aid}").json())["tg"]
    assert not variant["approved"] and not variant["can_approve"] and not variant["can_decline"]
    assert post(web, aid).status_code == post(web, aid, "vk", "decline").status_code == 403


@pytest.mark.parametrize("new", [packet(html=HTML + " 2"), packet(suffix=" 2")])
def test_reimport_invalidates_both_actions(sample, db, new):
    web, client, aid = sample
    content.import_article(db, client.id, new, now=T0)
    db.commit()
    for decision in ("approve", "decline", "request_revision"):
        r = post(web, aid, decision=decision)
        assert (r.status_code, r.json()) == (409, {"error": "stale_version"})
    assert not rows(web.get(f"{URL}/{aid}").json())["tg"]["approved"]


@pytest.mark.parametrize("stop", ["pause", "hold", "paid", "unknown", "published", "restore", "shown", "withdrawn"])
def test_refuse_stopped_or_started(sample, db, monkeypatch, stop):
    web, client, aid = sample
    pub = db.scalar(select(Publication).where(Publication.channel == "vk"))
    if stop == "pause":
        content.set_pause(db, client.id, user_id=None, role="admin", reason="Пауза", now=T0)
    elif stop == "hold":
        client.site_off_at = T0
    elif stop == "paid":
        monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    elif stop == "restore":
        pub.restore_check = True
    elif stop == "shown":
        content.audit(db, client.id, "manual_text_shown", role="client", object_id=pub.id, now=T0)
    elif stop == "withdrawn":
        db.get(Article, aid).withdrawn_at = T0
    else:
        pub.status = stop
    db.commit()
    variant = rows(web.get(f"{URL}/{aid}").json())["vk"]
    assert not variant["can_approve"] and not variant["can_decline"]
    for decision in ("approve", "decline", "request_revision"):
        assert post(web, aid, "vk", decision).status_code == 409
    assert "channel_declined" not in actions(db, client)
    assert "variant_approved" not in actions(db, client)


def test_parallel_clicks_record_once(sample, db):
    web, client, aid = sample
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: post(web, aid).status_code, range(2)))
    assert results == [200, 200]
    assert actions(db, client).count("variant_approved") == 1


def test_site_approval_and_telegram_delivery_are_separate(sample, db):
    """Из кабинета до транспорта Telegram. Весь ввод синтетический, оба адресата поддельные."""
    from helpers import seal_baseline
    from test_publisher import SECRET, FakeChannel, FakeClock, Platform, Source, pub, publisher
    from test_telegram_publisher import TOKEN, FakeTelegram

    from echo_api.models import Site
    from echo_api.publishing.channels import TelegramChannel
    from echo_api.telegram_publisher import TelegramApi, TelegramConfig

    web, client, aid = sample
    db.add(Site(client_id=client.id, url="https://kuhni.ru", engine="wordpress"))
    db.commit()
    seal_baseline(db, client.id)
    site, tg, clock = Platform(), FakeTelegram(), FakeClock()
    channel = TelegramChannel(TelegramApi(TelegramConfig(TOKEN), tg.transport), "-1001234567890", SECRET)
    source = Source(site=FakeChannel(site), tg=channel)
    assert post(web, aid).status_code == 200
    publisher(source, clock, page_ok=lambda url: True).run_once()
    assert site.calls == 0 and not tg.calls
    assert decide(web, aid, "approve").status_code == 200
    publisher(source, clock, page_ok=lambda url: False).run_once()
    assert pub(db, aid).status == "published" and not tg.calls
    for _ in range(2):
        clock.advance(hours=2)
        publisher(source, clock, page_ok=lambda url: True).run_once()
    assert site.calls == 1 and len(tg.calls) == 1
    assert pub(db, aid, "tg").status == "published"
    assert "https://kuhni.ru/kitchen/?utm_source=tg" in tg.payloads[0]["text"]
    assert pub(db, aid, "vk").status == pub(db, aid, "dzen").status == "pending"


def test_revision_keeps_other_channels_and_requires_new_text(sample, db):
    from echo_api.publishing import attention

    web, client, aid = sample
    assert post(web, aid).status_code == post(web, aid, "vk").status_code == 200
    card = post(web, aid, decision="request_revision").json()
    tg = rows(card)["tg"]
    assert tg["revision_requested"] and not tg["approved"] and not tg["can_approve"]
    assert not tg["can_request_revision"] and tg["can_decline"]
    assert rows(card)["vk"]["approved"] and card["status"] == "in_review"
    assert post(web, aid).status_code == post(web, aid, decision="request_revision").status_code == 409
    assert actions(db, client).count(content.VARIANT_REVISION) == 1
    assert not content.approve_variant(db, client.id, aid, "tg", sha("tg"), user_id=None, role="admin", now=T0)
    content.import_article(db, client.id, packet(), now=T0)
    db.commit()
    assert attention.counts(db)["revision_requested"] == 1
    assert attention.articles(db, client.id)[0]["channel"] == "tg"
    assert not attention.articles(db, aid)
    exported = attention.revisions_text(db, client, T0)
    assert exported.articles == 1 and "только файл варианта" in exported.text and sha("tg") in exported.text
    content.import_article(db, client.id, packet(suffix=" 2"), now=T0)
    db.commit()
    assert not attention.articles(db, client.id)
    assert post(web, aid).status_code == 409
    assert rows(post(web, aid, content_sha256=sha("tg 2")).json())["tg"]["approved"]


def test_preview_address_before_and_after_publication(sample, db, monkeypatch):
    from echo_api.models import Site
    from echo_api.publishing.marker import generate_secret

    web, client, aid = sample
    db.add(Site(client_id=client.id, url="https://kuhni.ru", engine="wordpress", blog_place="path",
                blog_url="https://kuhni.ru/blog/"))
    db.commit()
    monkeypatch.setenv("ECHO_MARKER_SECRET", generate_secret())
    before = rows(web.get(f"{URL}/{aid}").json())["tg"]
    assert before["preview_estimated"] and "https://kuhni.ru/blog/kitchen/?utm_source=tg" in before["preview_body"]
    pub = db.scalar(select(Publication).where(Publication.channel == "site"))
    pub.status, pub.url = "published", "https://kuhni.ru/?p=456"
    db.commit()
    after = rows(web.get(f"{URL}/{aid}").json())["tg"]
    assert not after["preview_estimated"] and "https://kuhni.ru/?p=456&utm_source=tg" in after["preview_body"]
    assert after["preview_body"].split("utm_content=")[1] == before["preview_body"].split("utm_content=")[1]
    monkeypatch.delenv("ECHO_MARKER_SECRET")
    assert rows(web.get(f"{URL}/{aid}").json())["tg"]["preview_body"] is None
