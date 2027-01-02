"""Страница услуги (Issue #2065) и страница под отрасль (Issue #2163) это предложения: в ленту Дзена не идут,
анонс сервер из них не собирает."""
from datetime import timedelta

import pytest
from sqlalchemy import select, update
from test_crosspost import World, article, log
from test_page_call import ZEN, accept, rule
from test_page_call import World as PageWorld
from test_publisher import T0, pub, variant
from test_publishing_blog import blog_client, new_article, run

from echo_api import blog, dzen_setup, service_topics
from echo_api.articles_routes import _to_dzen
from echo_api.models import Article, ArticleVariant, AuditLog, ChannelAutopost, Client, Site, StrategyTopicSet
from echo_api.publishing import channel_marks, crosspost, page_call, post_calls
from echo_api.publishing.base import Outgoing
from echo_api.publishing.channels import WordPressChannel

SERVICE = {"query": "как выбрать", "intent": "покупка", "service": "Кухни на заказ", "asset": "цены и сроки"}
PLAIN = {"query": "как выбрать", "intent": "выбор"}


def topics(db, cid, *rows, at=T0 - timedelta(days=1)):
    site = db.scalar(select(Site).where(Site.client_id == cid))
    db.add(StrategyTopicSet(client_id=cid, site_id=site.id, site_url=site.url, source="model", sha256="a" * 64,
                            brief_sha="b" * 64, topics=list(rows), imported_at=at))
    db.commit()


def offer(db, cid, kind, **kw):
    """Вышедшая из плана страница: услуги (признак в наборе тем) или отрасли (поле статьи)."""
    if kind == "service":
        topics(db, cid, SERVICE)
    aid = article(db, cid, **kw)
    if kind == "segment":
        db.execute(update(Article).where(Article.id == aid).values(segment="Клиники"))
        db.commit()
    return aid


def is_page(db, aid):
    db.expire_all()
    return service_topics.is_page(db, db.get(Article, aid))


@pytest.mark.parametrize("sets,expected", [
    ([(1, [SERVICE])], True),
    ([(1, [PLAIN])], False),
    ([], False),
    ([(9, [SERVICE]), (1, [PLAIN])], False),  # статья написана по последнему набору до нее
    ([(9, [PLAIN]), (1, [SERVICE])], True),
    ([(1, [PLAIN]), (-1, [SERVICE])], False),  # тот же запрос отдали услуге уже после выхода статьи
    ([(1, [SERVICE]), (-1, [PLAIN])], True),
    ([(1, [{**SERVICE, "query": "кухни на заказ"}])], False),
    ([(1, [{**PLAIN, "service": ""}])], False),
    ([(1, [SERVICE, PLAIN])], True),  # дубль внутри набора: план оставляет страницу услуги
    ([(1, [PLAIN, SERVICE])], True),
    ([(9, [SERVICE, PLAIN]), (1, [PLAIN])], False),
    ([(1, [{**SERVICE, "asset": "цены"}, PLAIN])], False),  # без годного актива страницу не пишут, остается статья
])
def test_the_set_before_the_article_decides(db, sets, expected):
    w = World(db)
    aid = article(db, w.cid)
    for ago, rows in sets:
        topics(db, w.cid, *rows, at=T0 - timedelta(days=ago))
    assert is_page(db, aid) is expected


def test_forty_later_sets_do_not_bring_the_page_back(db):
    w = World(db)
    topics(db, w.cid, SERVICE)
    aid = article(db, w.cid)
    for n in range(45):
        topics(db, w.cid, {"query": "другое %d" % n}, at=T0 + timedelta(days=n))
    assert is_page(db, aid)


def test_another_client_does_not_matter(db):
    w = World(db)
    other = World(db, slug="other")
    topics(db, other.cid, SERVICE)
    assert not is_page(db, article(db, w.cid))


@pytest.mark.parametrize("kind", ["service", "segment"])
def test_server_makes_no_announcement_of_an_offer(db, kind):
    w = World(db)
    w.allow()
    aid = offer(db, w.cid, kind)
    art = db.get(Article, aid)
    assert crosspost.for_article(db, art, T0) == []  # в карточке поста нет, а не «не выйдет: мало текста»
    assert [m["channel"] for m in channel_marks.of(db, w.cid, [aid], set(), T0)[aid]] == ["site"]  # и в плане месяца
    assert crosspost.draft_body(db, art, "tg") is not None  # человек по-прежнему может взять текст сам
    w.run(times=6)
    assert w.site.calls == 1 and w.tg_platform.calls == 0 and w.tg_row(aid) is None
    assert log(db, "announce_skipped") == 1  # решено один раз, в очереди страница не стоит


@pytest.mark.parametrize("kind", ["service", "segment"])
@pytest.mark.parametrize("channel", crosspost.CHANNELS)
def test_no_network_gets_an_announcement_of_an_offer(db, kind, channel):
    """Условие проверяем и перед самой отправкой: карточка могла быть посчитана раньше."""
    w = World(db)
    w.allow()
    aid = offer(db, w.cid, kind)
    w.run()
    db.execute(update(ChannelAutopost).values(channel=channel))
    db.commit()
    assert crosspost.for_article(db, db.get(Article, aid), T0) == []
    assert crosspost.prepare(db, w.cid, aid, channel, w.clock()) == "skipped"
    skipped = select(AuditLog.detail["reason"].as_string()).where(AuditLog.action == "announce_skipped")
    assert db.scalar(skipped) == "offer_page"
    assert db.scalar(select(ArticleVariant.id)) is None


@pytest.mark.parametrize("kind", ["service", "segment"])
def test_post_written_by_the_author_still_goes(db, kind):
    w = World(db)
    w.allow()
    aid = offer(db, w.cid, kind, variants=[variant("tg", "Пост автора {{article_url}}")])
    assert [a["state"] for a in crosspost.for_article(db, db.get(Article, aid), T0)] == ["planned"]
    assert [m["channel"] for m in channel_marks.of(db, w.cid, [aid], set(), T0)[aid]] == ["site", "tg"]
    w.run(times=3)
    assert w.tg_platform.calls == 1 and w.tg_row(aid).status == "published"


@pytest.mark.parametrize("kind", ["service", "segment"])
@pytest.mark.parametrize("texts,tg,dzen", [((), 1, 1), ((variant("tg", "Пост автора {{article_url}}"),), 2, 1)])
def test_offer_takes_no_number_before_it_has_a_post(db, kind, texts, tg, dzen):
    """Номер в карточке говорит, какой по счету пост выйдет: страницу без поста и без ленты перед ним не считаем."""
    w = World(db)
    w.allow()
    offer(db, w.cid, kind, variants=texts, publish_after=T0 + timedelta(days=1))
    mine = article(db, w.cid, slug="kak-zamerit", title="Как замерить кухню: пять шагов",
                   publish_after=T0 + timedelta(days=2))
    assert [post_calls.number(db, w.cid, mine, ch) for ch in ("tg", "dzen")] == [tg, dzen]


@pytest.mark.parametrize("via", ["blog", "plugin"])
@pytest.mark.parametrize("topic", [SERVICE, PLAIN])
def test_only_an_article_gets_a_signature_for_the_feed(db, monkeypatch, via, topic):
    w = PageWorld(db)
    accept(db, w.cid)
    rule(db, w.cid, "dzen", ZEN)
    monkeypatch.setattr(page_call, "feed", lambda *a: via)
    topics(db, w.cid, topic)
    aid = article(db, w.cid)
    w.run(3, hours=9)
    row, offer = pub(db, aid, "site"), topic is SERVICE
    assert row.status == "published" and (row.feed_number, row.feed_call_text) == ((None, None) if offer else (1, ZEN))
    assert w.site_items[0].service is offer  # площадка узнает о странице услуги и сама держит ее вне ленты
    assert [x["channel"] for x in page_call.view(db, db.get(Article, aid), row)] == ["site"] + ["dzen"] * (not offer)


@pytest.mark.parametrize("item,offer", [({}, False), ({"service": True}, True), ({"segment": "Клиники"}, True)])
def test_wordpress_is_told_about_an_offer(item, offer):
    sent = []

    class Adapter:
        publish = staticmethod(sent.append)
        segment_section = staticmethod(lambda: None)

    WordPressChannel(Adapter(), "https://kuhni.ru").publish(
        Outgoing(key="echo-1-2", channel="site", slug="s", title="Т", body="<p>x</p>", published_on="2026-12-30",
                 **item))
    assert [p.offer for p in sent] == [offer]


def test_blog_export_tells_the_site(db):
    cid = blog_client(db)
    new_article(db, cid)
    run(db, cid)
    assert blog.articles(db, "kuhni")[0]["items"][0]["service"] is False
    topics(db, cid, SERVICE)
    assert blog.articles(db, "kuhni")[0]["items"][0]["service"] is True


@pytest.mark.parametrize("kind", ["service", "segment"])
def test_plan_and_card_do_not_promise_dzen(db, monkeypatch, kind):
    w = World(db)
    w.allow()
    monkeypatch.setattr(dzen_setup, "accepted", lambda *a: True)
    aid = article(db, w.cid)
    art, client = db.get(Article, aid), db.get(Client, w.cid)
    def seen():
        return ([(m["channel"], m["to_dzen"]) for m in channel_marks.of(db, w.cid, [aid], set(), T0)[aid]],
                _to_dzen(db, client, art, None))

    assert seen() == ([("site", True), ("tg", False)], True)
    if kind == "service":
        topics(db, w.cid, SERVICE)
    else:
        db.execute(update(Article).values(segment="Клиники"))
        db.commit()
    assert seen() == ([("site", False)], False)
