"""Метки каналов в плане месяца (publishing/channel_marks.py) говорят то же, что карточка статьи."""
import pytest
from sqlalchemy import update
from test_article_announcements_api import URL, decline
from test_draft_rewrite import HEADERS, Chat, approve, ask, sample, var_of  # noqa: F401
from test_rewrite_site import SHORT, site  # noqa: F401

from echo_api.models import Article, ChannelAutopost, Client, Publication, now
from echo_api.publishing import channel_marks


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


@pytest.mark.parametrize("change,site_state,tg", [
    ((Article, {"status": "rejected"}), None, None), ((Article, {"status": "revision_requested"}), None, None),
    ((Article, {"source": "api"}), "waits", None), ((ChannelAutopost, {"enabled": False}), "waits", None),
    ((ChannelAutopost, {"site_url": "https://staryi.ru"}), "waits", None),
    ((Client, {"channel_daily_limit": 0}), "waits", None), ((Publication, {"maybe_posted": True}), "sent", "auto"),
    ((Publication, {"status": "published"}), "out", None), ((Publication, {"status": "failed"}), "failed", None)])
def test_mark_only_where_the_post_goes(sample, db, change, site_state, tg):  # noqa: F811
    _, client, aid = sample
    db.execute(update(change[0]).values(**change[1]))
    db.commit()
    got = marks(db, client, aid)
    assert (got.get("site"), got.get("tg")) == (site_state, tg)


def test_declined_post_has_no_mark(sample, db):  # noqa: F811
    web, client, aid = sample
    assert decline(web, aid).status_code == 200
    assert marks(db, client, aid) == {"site": "waits"} and channel_marks.of(db, client.id, [], set(), now()) == {}


def test_dzen_is_named_with_telegram(sample, db):  # noqa: F811
    _, client, aid = sample
    db.execute(update(Client).values(dzen_url="https://dzen.ru/kuhni"))
    db.commit()
    got = channel_marks.of(db, client.id, [aid], set(), now())[aid]
    assert [(m["channel"], m["to_dzen"]) for m in got] == [("site", False), ("tg", True)]


def test_foreign_article_is_not_read(sample, db):  # noqa: F811
    import uuid
    _, _, aid = sample
    other = Client(id=uuid.uuid4(), slug="drugoi", name="Другой")
    db.add(other)
    db.commit()
    assert channel_marks.of(db, other.id, [aid], set(), now()) == {}
