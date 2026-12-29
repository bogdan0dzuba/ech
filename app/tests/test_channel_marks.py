"""Метки каналов в плане месяца (publishing/channel_marks.py) говорят то же, что карточка статьи."""
from datetime import timedelta

import pytest
from sqlalchemy import select, update
from test_article_announcements_api import URL, decline, packet
from test_draft_rewrite import HEADERS, Chat, approve, ask, sample, var_of  # noqa: F401
from test_publisher import T0
from test_rewrite_site import SHORT, site  # noqa: F401

from echo_api import dzen_setup
from echo_api.models import (
    Article,
    ArticleVariant,
    AuditLog,
    ChannelAutopost,
    Client,
    DzenSetup,
    Publication,
    Site,
    now,
)
from echo_api.publishing import channel_marks, content, crosspost, rewrite


def marks(db, client, aid, automatic=False):
    db.expire_all()
    return {m["channel"]: m["state"]
            for m in channel_marks.of(db, client.id, [aid], {aid} if automatic else set(), now())[aid]}


def test_marks_follow_the_client(site, db):  # noqa: F811
    web, client, aid = site
    assert marks(db, client, aid) == {"site": "waits", "tg": "auto"}
    assert marks(db, client, aid, automatic=True) == {"site": "auto", "tg": "auto"}
    ask(web, aid, Chat())
    assert marks(db, client, aid)["tg"] == "waits"
    approve(web, aid, var_of(db, aid).content_sha256)
    assert marks(db, client, aid) == {"site": "waits", "tg": "approved"}
    ask(web, aid, Chat(SHORT), "Короче", "site")
    a = web.get(f"{URL}/{aid}").json()
    web.post(f"{URL}/{aid}/decision", headers=HEADERS,
             json={"decision": "approve", "content_sha256": a["content_sha256"]})
    assert marks(db, client, aid) == {"site": "approved", "tg": "approved"}
    ask(web, aid, Chat(SHORT.replace("Меряйте", "Считайте")), "Иначе", "site")
    assert marks(db, client, aid)["site"] == "waits"


def of_card(db, client, aid) -> str | None:
    """Метка поста Telegram, как ее прочел бы человек в карточке статьи."""
    art = db.get(Article, aid, populate_existing=True)
    cards = rewrite.attach(db, art, crosspost.for_article(db, art, now()), now())
    a = next((x for x in cards if x["channel"] == "tg"), None)
    if a is None or a["state"] in ("declined", "no_text"):
        return None
    if a["state"] == "planned":
        return "auto" if not a["draft"]["edited"] else "approved" if a["draft"]["approved"] else "waits"
    return {"published": "out", "failed": "failed"}.get(a["state"], "sent")


OUT = {"status": "published", "url": "https://kuhni.ru/a/", "published_at": T0}


@pytest.mark.parametrize("change,site_state,tg,mine", [
    ([], "waits", "auto", "waits"), ([(Article, {"status": "rejected"})], None, None, None),
    ([(Article, {"status": "revision_requested"})], None, None, None),
    ([(Article, {"withdrawn_at": T0})], None, None, None), ([(Article, {"source": "api"})], "waits", None, None),
    ([(ChannelAutopost, {"enabled": False})], "waits", None, None),
    ([(ChannelAutopost, {"site_url": "https://staryi.ru"})], "waits", None, None),
    ([(Client, {"channel_daily_limit": 0})], "waits", None, None),
    ([(Publication, {"maybe_posted": True})], "sent", "auto", "waits"),
    ([(Publication, {"status": "failed"})], "failed", "auto", "waits"),
    # статья вышла: пост, который меняли, ждет «Утвердить» без срока, нетронутый живет неделю
    ([(Publication, OUT)], "out", "auto", "waits"),
    ([(Publication, {**OUT, "url": "https://chuzhoi.ru/a/"})], "out", None, None),
    ([(Publication, {**OUT, "published_at": None})], "out", None, "waits"),
    # статья вышла раньше, чем клиент разрешил канал
    ([(Publication, {**OUT, "published_at": now() - timedelta(days=3)})], "out", None, "waits"),
    ([(ChannelAutopost, {"since": T0 - timedelta(days=60)}),
      (Publication, {**OUT, "published_at": T0 - timedelta(days=20)})], "out", None, "waits")])
def test_mark_says_what_the_card_says(sample, db, change, site_state, tg, mine):  # noqa: F811
    web, client, aid = sample
    limit = client.channel_daily_limit
    for touched in (False, True):
        if touched:
            db.execute(update(Article).values(status="in_review", withdrawn_at=None, source="import"))
            db.execute(update(ChannelAutopost).values(
                enabled=True, site_url="https://kuhni.ru", since=now() - timedelta(days=1)))
            db.execute(update(Client).values(channel_daily_limit=limit))
            db.execute(update(Publication).values(status="awaiting", maybe_posted=False, url=None, published_at=None))
            db.execute(update(Publication).values(status="pending"))
            db.commit()
            assert ask(web, aid, Chat()).status_code == 200
        for table, values in change:
            query = update(table)
            db.execute((query.where(Publication.channel == "site") if table is Publication else query).values(
                {k: now() if v is T0 else v for k, v in values.items()}))
        db.commit()
        got = marks(db, client, aid)
        assert (got.get("site"), got.get("tg")) == (site_state, mine if touched else tg)
        assert of_card(db, client, aid) == got.get("tg")


def test_consent_to_another_version_does_not_count(sample, db):  # noqa: F811
    web, client, aid = sample
    ask(web, aid, Chat())
    db.execute(update(ArticleVariant).values(approved_sha256="0" * 64))
    db.commit()
    assert marks(db, client, aid)["tg"] == "waits" == of_card(db, client, aid)


@pytest.mark.parametrize("status,state", [("published", "out"), ("failed", "failed"), ("unknown", "sent")])
def test_started_post(sample, db, status, state):  # noqa: F811
    web, client, aid = sample
    ask(web, aid, Chat())
    db.execute(update(Publication).where(Publication.channel == "tg").values(status=status))
    db.commit()
    assert marks(db, client, aid)["tg"] == state == of_card(db, client, aid)


def test_post_that_will_not_go_has_no_mark(sample, db):  # noqa: F811
    web, client, aid = sample

    def log(action, about=aid, channel="tg"):
        content.audit(db, client.id, action, role="system", object_id=about, now=now(), channel=channel)
        db.commit()
        return marks(db, client, aid).get("tg"), of_card(db, client, aid)
    assert log("announce_skipped", channel="vk") == ("auto", "auto")
    assert log(content.PUBLISHED_FILE_REMOVED) == (None, None)
    assert log(content.FILE_RETURNED) == ("auto", "auto")
    assert log("announce_skipped") == (None, None)  # поста нет, и собрать его не вышло
    assert ask(web, aid, Chat()).status_code == 409
    db.query(AuditLog).filter(AuditLog.action == "announce_skipped").delete()
    db.commit()
    assert ask(web, aid, Chat()).status_code == 200
    db.execute(update(Publication).where(Publication.channel == "tg").values(mode="manual"))
    assert log("announce_skipped") == ("waits", "waits")  # свой пост уже есть
    pub = db.scalar(select(Publication.id).where(Publication.channel == "tg"))
    assert log("manual_text_shown", client.id) == ("waits", "waits")  # выдан другой пост
    assert log("publication_queued", pub) == ("waits", "waits")
    assert log("manual_text_shown", pub) == (None, None)  # текст выдан человеку, он мог его выложить


def test_declined_post_has_no_mark(sample, db):  # noqa: F811
    web, client, aid = sample
    assert decline(web, aid).status_code == 200
    assert marks(db, client, aid) == {"site": "waits"} and channel_marks.of(db, client.id, [], set(), now()) == {}


def test_dzen_is_named_with_telegram(sample, db, monkeypatch):  # noqa: F811
    _, client, aid = sample
    db.execute(update(Client).values(dzen_url="https://dzen.ru/kuhni"))
    db.commit()
    got = channel_marks.of(db, client.id, [aid], set(), now())[aid]
    assert [(m["channel"], m["to_dzen"]) for m in got] == [("site", False), ("tg", True)]
    db.add(DzenSetup(client_id=client.id, host=dzen_setup.host_of(db, client.id), feed_status="accepted",
                     feed_status_at=now()))
    db.commit()
    got = channel_marks.of(db, client.id, [aid], set(), now())[aid]
    assert [(m["channel"], m["to_dzen"]) for m in got] == [("site", True), ("tg", False)]  # Дзен берет статью лентой
    db.execute(update(Article).values(segment="Стройка"))
    db.commit()
    assert channel_marks.of(db, client.id, [aid], set(), now())[aid][0]["to_dzen"] is False  # на своем сайте не знаем
    with monkeypatch.context() as m:  # плагин WordPress отдает все записи нашего пользователя
        m.setattr(dzen_setup.dzen_feed, "by_plugin", lambda *a: "https://kuhni.ru")
        assert channel_marks.of(db, client.id, [aid], set(), now())[aid][0]["to_dzen"] is True
    db.execute(update(Article).values(segment=""))
    db.execute(update(Publication).where(Publication.channel == "site").values({**OUT, "published_at": now()}))
    db.commit()
    got = channel_marks.of(db, client.id, [aid], set(), now())[aid]
    assert got[0] == {"channel": "site", "state": "out", "to_dzen": False}  # вышла на сайте, про Дзен не знаем


def test_foreign_article_is_not_read(sample, db):  # noqa: F811
    import uuid
    _, _, aid = sample
    other = Client(id=uuid.uuid4(), slug="drugoi", name="Другой")
    db.add(other)
    db.commit()
    assert channel_marks.of(db, other.id, [aid], set(), now()) == {}


def test_other_client_and_other_article_stay_apart(site, db):  # noqa: F811
    web, client, aid = site
    other = Client(name="Чужой", slug="other")
    db.add(other)
    db.flush()
    db.add(Site(client_id=other.id, url="https://chuzhoi.ru"))
    foreign = content.import_article(db, other.id, packet(), now=T0).article_id
    db.execute(update(Site).where(Site.client_id == client.id).values(url="https://kuhni.ru"))  # стал вторым
    db.commit()
    assert marks(db, client, aid) == {"site": "waits", "tg": "auto"}
    assert channel_marks.of(db, client.id, [foreign], set(), now()) == {}
    assert list(channel_marks.of(db, other.id, [foreign, aid], set(), now())) == [foreign]
