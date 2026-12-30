"""Подписи статьи: своя на сайте и своя в Дзене (page_call.py): счет, выход, разметка площадок."""
import json
import re
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import httpx
import pytest
from notify_support import HEADERS
from sqlalchemy import select, update
from test_article_announcements_api import URL, sample, shown  # noqa: F401
from test_crosspost import World as Base
from test_crosspost import article
from test_publisher import T0, FakeChannel, Source, make_client, pub, publisher
from test_publishing_wordpress import FakeWordPress, make
from test_publishing_wordpress import art as payload

from echo_api import dzen_setup
from echo_api.models import (
    Article,
    Client,
    ClientBlog,
    DzenSetup,
    Membership,
    PostCall,
    Publication,
    Site,
    WpCredential,
    now,
)
from echo_api.publishing import channels, content, page_call, post_calls
from echo_api.publishing.base import Published
from echo_api.publishing.marker import sha256_text

SIGN = "/api/signatures"
OURS = "Закажите замер на kuhni.ru"
ZEN = "Больше советов на kuhni.ru"


class World(Base):
    """Мир анонсов, в котором канал сайта один на все запуски: видно, с чем статья ушла."""

    def __init__(self, db):
        super().__init__(db)
        self.channel = FakeChannel(self.site)

    @property
    def site_items(self):
        return self.channel.items

    def run(self, times=1, **step):
        for _ in range(times):
            publisher(Source(site=self.channel, tg=self.tg), self.clock, self.alerts,
                      page_ok=lambda url: True).run_once()
            self.clock.advance(**(step or {"minutes": 5}))


def rule(db, cid, channel, text, every=1):
    post_calls.put(db, cid, None, channel, text, user_id=None, now=T0, every=every)
    db.commit()


def accept(db, cid, via="blog"):
    """Дзен принял ленту: ее отдает блог на поддомене или плагин WordPress."""
    db.execute(update(Client).where(Client.id == cid).values(dzen_url="https://dzen.ru/kuhni"))
    if via == "blog":
        db.add(ClientBlog(client_id=cid, host="blog.kuhni.ru", verify_token="a" * 32, verified_at=now(), enabled=True,
                          description=""))
    else:
        db.execute(update(Site).where(Site.client_id == cid).values(engine="wordpress"))
        db.add(WpCredential(client_id=cid, status="active", site_url="https://kuhni.ru", username="echo-ai",
                            app_password_enc=b"x"))
    db.flush()
    db.add(DzenSetup(client_id=cid, host=dzen_setup.host_of(db, cid), feed_status="accepted", feed_status_at=now()))
    db.commit()


def out(w, count, **kw):
    ids = []
    for n in range(count):
        ids.append(article(w.db, w.cid, slug=f"s{n}", title=f"Кухня, часть {n}", now=T0 + timedelta(minutes=n), **kw))
        w.run(3, hours=9)
    return ids


# ---------- счет и выход ----------


def test_site_and_dzen_have_their_own_text_and_period(db):
    w = World(db)
    accept(db, w.cid)
    rule(db, w.cid, "site", OURS, every=3)
    rule(db, w.cid, "dzen", ZEN)
    ids = out(w, 4)
    rows = [pub(db, i, "site") for i in ids]
    assert [(r.post_number, r.call_text) for r in rows] == [(1, None), (2, None), (3, OURS), (4, None)]
    assert [(r.feed_number, r.feed_call_text) for r in rows] == [(n, ZEN) for n in (1, 2, 3, 4)]
    sent = [i for i in w.site_items if i.call]
    assert [i.call for i in sent] == [OURS] and OURS not in sent[0].body  # согласованный текст прежний


def test_dzen_counts_from_the_day_the_feed_was_accepted(db):
    w = World(db)
    rule(db, w.cid, "dzen", ZEN)
    first = out(w, 2)
    assert all(pub(db, i, "site").feed_number is None and pub(db, i, "site").feed_call_text is None for i in first)
    accept(db, w.cid)
    later = article(db, w.cid, slug="later", title="Кухня позже", now=T0 + timedelta(hours=1))
    w.run(3, hours=9)
    row = pub(db, later, "site")
    assert (row.post_number, row.feed_number, row.feed_call_text) == (3, 1, ZEN)
    # канал в Дзене есть: площадка обязана узнать, спрячет ли плагин подпись сайта из ленты
    assert [i.feed for i in w.site_items] == [False, False, True]


def test_page_for_an_industry_is_not_in_the_feed_and_takes_no_number(db):
    w = World(db)
    accept(db, w.cid)
    rule(db, w.cid, "dzen", ZEN)
    aid = article(db, w.cid)
    db.execute(update(Article).values(segment="логистика"))
    db.commit()
    w.run(3, hours=9)
    row = pub(db, aid, "site")
    assert row.status == "published" and (row.feed_number, row.feed_call_text) == (None, None)
    [site] = page_call.view(db, db.get(Article, aid), row)
    assert site["channel"] == "site"


def test_signature_of_an_attempt_that_may_have_arrived_does_not_change(db):
    """Запись могла дойти: сменили подпись, а повтор уходит с прежней, номер тот же."""
    w = World(db)
    accept(db, w.cid)
    rule(db, w.cid, "site", OURS)
    rule(db, w.cid, "dzen", ZEN)
    aid = article(db, w.cid)
    w.site.script = ["late"]
    w.run()
    row = pub(db, aid, "site")
    assert (row.status, row.call_text, row.feed_call_text) == ("unknown", OURS, ZEN)
    rule(db, w.cid, "site", "Другая подпись")
    assert page_call.stamp(db, db.get(Article, aid), _maybe(row))["call_text"] == OURS
    [view, _] = page_call.view(db, db.get(Article, aid), row)
    assert (view["open"], view["text"]) == (False, OURS)


def _maybe(row):
    row.maybe_posted = True
    return row


def test_refused_attempt_takes_the_new_signature_and_the_same_number(db):
    w = World(db)
    rule(db, w.cid, "site", OURS)
    aid = article(db, w.cid)
    w.site.script = ["notsent"]
    w.run()
    assert (pub(db, aid).status, pub(db, aid).post_number) == ("pending", 1)
    rule(db, w.cid, "site", "Другая подпись")
    w.run(3, hours=9)
    row = pub(db, aid)
    assert (row.status, row.post_number, row.call_text) == ("published", 1, "Другая подпись")


def test_dropped_signature_is_not_remembered_as_sent(db, monkeypatch):
    w = World(db)
    rule(db, w.cid, "site", OURS)
    aid = article(db, w.cid)
    real = w.channel.publish

    def without(item):
        return replace(real(item), call_dropped=True)

    monkeypatch.setattr(w.channel, "publish", without)
    w.run(2)
    assert pub(db, aid).status == "published" and pub(db, aid).call_text is None


def test_projects_do_not_share_signatures_of_articles(db):
    w = World(db)
    other = make_client(db, "okna", site="https://okna.ru")
    db.commit()
    rule(db, other, "site", "Чужая подпись")
    rule(db, other, "dzen", "Чужая подпись")
    accept(db, w.cid)
    [aid] = out(w, 1)
    row = pub(db, aid)
    assert (row.call_text, row.feed_call_text, row.post_number, row.feed_number) == (None, None, 1, 1)


# ---------- кабинет ----------


def put(web, aid, channel, text, **kw):
    return web.put(f"{URL}/{aid}/announcements/{channel}/call", json={"text": text, **kw}, headers=HEADERS)


def calls(web, aid):
    return {c["channel"]: c for c in web.get(f"{URL}/{aid}").json()["site_calls"]}


def test_card_shows_dzen_only_when_it_took_the_feed(sample, db):  # noqa: F811
    web, client, aid = sample
    assert list(calls(web, aid)) == ["site"]
    assert put(web, aid, "dzen", ZEN).json() == {"error": "not_decidable"}
    accept(db, client.id)
    assert list(calls(web, aid)) == ["site", "dzen"]
    assert put(web, aid, "dzen", ZEN).status_code == 200
    got = calls(web, aid)
    assert (got["dzen"]["text"], got["dzen"]["own"], got["site"]["text"]) == (ZEN, True, "")
    assert shown(web, aid)[0]["call"] is None or ZEN not in str(shown(web, aid)[0]["call"])  # посты не тронуты


def test_own_text_skip_and_return_to_the_rule(sample, db):  # noqa: F811
    web, client, aid = sample
    r = web.put(f"{SIGN}/site", json={"id": None, "name": "Замер", "text": OURS, "every": 1}, headers=HEADERS)
    assert r.status_code == 200 and [c["channel"] for c in r.json()["channels"]][0] == "site"
    assert calls(web, aid)["site"]["text"] == OURS
    put(web, aid, "site", "")
    assert (calls(web, aid)["site"]["text"], calls(web, aid)["site"]["own"]) == ("", True)
    put(web, aid, "site", "", by_rule=True)
    assert (calls(web, aid)["site"]["text"], calls(web, aid)["site"]["own"]) == (OURS, False)
    assert web.delete(f"{SIGN}/site/rule", headers=HEADERS).status_code == 200
    assert calls(web, aid)["site"]["text"] == ""


@pytest.mark.parametrize("channel, text, code", [
    ("site", "Скидка 20% на кухни", "call_deal"), ("dzen", OURS, "call_sale"),
    ("dzen", "Скидка 20% на кухни", "call_sale"),
    ("site", "Читайте на okna.ru", None), ("site", "Закажите замер на kuhni.ru", ""),
])
def test_bad_signature_is_refused(sample, db, channel, text, code):  # noqa: F811
    web, client, aid = sample
    accept(db, client.id)
    r = put(web, aid, channel, text)
    if code == "":
        assert r.status_code == 200, r.text
        return
    assert r.status_code == 400 and (code is None or r.json()["error"] == code)
    assert db.scalar(select(PostCall.id).where(PostCall.channel == channel)) is None


def test_consent_and_hash_of_the_article_stay(sample, db):  # noqa: F811
    web, client, aid = sample
    seen = select(Article.content_sha256, Article.html, Article.status).where(Article.id == aid)
    before = db.execute(seen).one()
    put(web, aid, "site", OURS)
    db.expire_all()
    assert db.execute(seen).one() == before


def test_member_and_other_project_cannot_change(sample, db):  # noqa: F811
    web, client, aid = sample
    other = make_client(db, "okna", site="https://okna.ru")
    foreign = article(db, other)
    assert put(web, foreign, "site", OURS).status_code == 404
    db.execute(update(Membership).where(Membership.client_id == client.id).values(role="member"))
    db.commit()
    assert put(web, aid, "site", OURS).status_code == 403


def test_text_for_a_person_has_the_signature_and_keeps_it(db):
    w = World(db)
    rule(db, w.cid, "site", OURS)
    aid = article(db, w.cid)
    row = pub(db, aid, "site")
    db.execute(update(Publication).where(Publication.id == row.id).values(mode="manual"))
    db.commit()
    got = content.show_manual_text(db, w.cid, row.id, user_id=None, role="admin", now=w.clock(), secret=None)
    db.commit()
    assert "Закажите замер" in got.body and got.sha256 == db.get(Article, aid).html_sha256
    rule(db, w.cid, "site", "Другая")
    db.expire_all()
    assert (pub(db, aid, "site").call_text, pub(db, aid, "site").post_number) == (OURS, 1)
    assert "Закажите замер" in content.manual_material(db, w.cid, row.id, secret=None).body


# ---------- разметка ----------


def test_markup_of_the_signature():
    text = 'Вопросы <b> & "@kuhni_bot", сайт kuhni.ru/a_b.'
    html = page_call.as_html(text)
    assert html.startswith("<p>Вопросы &lt;b&gt; &amp; ") and html.count("<a ") == 1
    assert '<a href="https://kuhni.ru/a_b">kuhni.ru/a_b</a>.</p>' in html
    md = page_call.as_markdown("Советы *тут* [x] kuhni.ru/a_b")
    assert md == "\n\n***\n\nСоветы \\*тут\\* \\[x\\] [kuhni.ru/a\\_b](https://kuhni.ru/a_b)\n"
    assert page_call.as_html("") == page_call.as_markdown(None) == page_call.for_wordpress("", "") == ""


def test_comment_for_dzen_cannot_be_closed_from_the_text():
    got = page_call.for_wordpress("", "Советы --> <script>x</script> -- kuhni.ru")
    assert got.count("-->") == 1 and got.endswith(" -->") and "<script>" not in got


class Plugin(FakeWordPress):
    """WordPress с плагином Echo AI Connect: ответ на /status."""

    def __init__(self, reply):
        super().__init__()
        self.reply = reply

    def __call__(self, request):
        if "echo-ai-connect" in str(request.url):
            if self.reply is None:
                return httpx.Response(404, json={"code": "rest_no_route"})
            if self.reply == "down":
                raise httpx.ReadTimeout("slow")
            return httpx.Response(200, json=self.reply)
        return super().__call__(request)


NEW = {"plugin": "echo-ai-connect", "version": "1.8.0", "hides_call": True}


@pytest.mark.parametrize("feed, reply, kept", [
    (True, NEW, True), (True, {"plugin": "echo-ai-connect", "version": "1.7.0"}, False), (True, None, False),
    (True, "down", False), (True, {"hides_call": True}, False), (False, None, True)])
def test_wordpress_signs_only_when_dzen_will_not_see_it(feed, reply, kept):
    wp = Plugin(reply)
    got = make(wp).publish(replace(payload(), call=OURS, feed_call=ZEN, feed=feed))
    assert isinstance(got, Published) and got.call_dropped is not kept
    [post] = wp.posts
    raw = post["content"]["raw"]
    assert ("<!-- echo-podpis --><p>Закажите замер" in raw) is kept
    assert "<!-- echo-dzen: %s -->" % ZEN in raw and raw.index("<p>Текст</p>") < raw.index("echo-dzen")


def test_wordpress_keeps_an_offer_out_of_dzen():
    """Плагин вырезает все между комментариями, записи без текста в ленте нет (test_wp_dzen.py)."""
    wp = FakeWordPress()
    make(wp).publish(replace(payload(), call=OURS, offer=True))
    [post] = wp.posts
    raw = post["content"]["raw"]
    assert "<p>Текст</p>" in raw and "Закажите замер" in raw
    left = re.sub("<!-- echo-podpis -->.*?<!-- /echo-podpis -->", "", raw, flags=re.S)
    assert re.fullmatch("<!-- ref:.{24} -->", left)


def test_article_without_signatures_asks_nothing_and_is_the_same(db):
    wp = Plugin("down")
    make(wp).publish(replace(payload(), feed=True))
    [post] = wp.posts
    assert post["content"]["raw"].endswith("<p>Текст</p>") and len(wp.requests) == 1


def test_tilda_checks_the_text_with_the_signature():
    body = "<p>Текст</p>"
    item = SimpleNamespace(key="echo-1-1", slug="s", title="Т", body=body, published_on="2026-12-29",
                           content_sha256=sha256_text(body), call=OURS)
    got = channels.TildaChannel._article(item)
    assert got.html.startswith(body) and "Закажите замер" in got.html and got.content_sha256 == sha256_text(got.html)
    item.content_sha256 = "0" * 64  # текст в базе не тот, что согласован: подпись это не прячет
    assert channels.TildaChannel._article(item).content_sha256 == "0" * 64


def test_card_of_an_old_article_without_signature_shows_nothing_to_change(sample, db):  # noqa: F811
    web, client, aid = sample
    db.execute(update(Publication).where(Publication.article_id == aid, Publication.channel == "site").values(
        status="published", published_at=now(), url="https://kuhni.ru/x/"))
    db.commit()
    [site] = web.get(f"{URL}/{aid}").json()["site_calls"]
    assert (site["open"], site["text"], site["number"]) == (False, "", None)
    assert put(web, aid, "site", OURS).status_code == 409


def test_export_field_is_what_the_blog_accepts():
    shape = re.compile(r'^<p>(?:[^<>]|<a href="https?:[^"<>]*">[^<>]*</a>)*</p>$')
    for text in (OURS, 'Бот @kuhni_bot & "сайт" https://kuhni.ru/a?b=1&c=2', "Просто слова",
                 "Https://kuhni.ru закажите", "HTTP://KUHNI.RU/a"):
        assert shape.match(page_call.as_html(text)), json.dumps(page_call.as_html(text))


@pytest.mark.parametrize(("text", "url"), [
    ("Подробнее (kuhni.ru/blog)", "https://kuhni.ru/blog"), ('Пишите: "t.me/kuhni"', "https://t.me/kuhni"),
    ("Https://kuhni.ru/A закажите", "https://kuhni.ru/A"), ("Смотрите «kuhni.ru/a?b=1».", "https://kuhni.ru/a?b=1")])
def test_link_ends_where_the_address_ends(text, url):
    assert re.findall(r'href="([^"]*)"', page_call.as_html(text)) == [url]
    assert "](%s)" % url in page_call.as_markdown(text)


def test_numbered_line_is_not_a_list_and_dashes_do_not_close_the_comment():
    assert page_call.as_markdown("1. Закажите замер").endswith("\n\n1\\. Закажите замер\n")
    assert page_call.as_markdown("kuhni.ru/a)b(c").endswith("](https://kuhni.ru/a%29b%28c)\n")
    note = page_call.for_wordpress(None, "Советы -- на kuhni.ru/a--b")
    assert note == "\n<!-- echo-dzen: Советы — на kuhni.ru/a-%2Db -->"


def test_feed_of_the_client_takes_the_site_signature_so_dzen_rules_apply(sample, db):  # noqa: F811
    web, client, aid = sample
    path = f"{URL}/{aid}/announcements/site/call"
    assert web.put(path, json={"text": OURS, "every": False}, headers=HEADERS).status_code == 200
    db.execute(update(Client).where(Client.id == client.id).values(dzen_url="https://dzen.ru/kuhni"))
    db.add(DzenSetup(client_id=client.id, host=dzen_setup.host_of(db, client.id), feed_status="accepted",
                     feed_status_at=now()))
    db.commit()
    [call] = web.get(f"{URL}/{aid}").json()["site_calls"]
    assert (call["channel"], call["to_dzen"]) == ("site", True)
    assert web.put(path, json={"text": OURS, "every": False}, headers=HEADERS).json() == {"error": "call_sale"}
    body = {"id": None, "name": "Сайт", "text": OURS, "every": 1}
    assert web.put(SIGN + "/site", json=body, headers=HEADERS).json() == {"error": "call_sale"}
    [site] = [c for c in web.get(SIGN).json()["channels"] if c["channel"] == "site"]
    assert site["to_dzen"] is True


def test_known_refusal_takes_the_new_signature_with_the_same_number(db):
    w = World(db)
    rule(db, w.cid, "site", OURS)
    aid = article(db, w.cid, now=T0)
    values = {"external_id": "7", "post_number": 1, "call_text": "Прежняя", "repo_round": 1}
    for maybe, text in ((True, "Прежняя"), (False, OURS)):  # исход неизвестен; запрос на слияние закрыли
        db.execute(update(Publication).where(Publication.article_id == aid).values(**values, maybe_posted=maybe))
        db.commit()
        row = pub(db, aid, "site")
        stamp = page_call.stamp(db, db.get(Article, aid), row)
        assert (stamp["call_text"], stamp["post_number"]) == (text, 1)
        assert page_call.view(db, db.get(Article, aid), row)[0]["open"] is not maybe


def test_signature_is_closed_while_the_article_is_checked_after_a_restore(db):
    """После восстановления базы не знаем, вышла ли статья: подпись не меняем, пока ее не сверили."""
    w = World(db)
    rule(db, w.cid, "site", OURS)
    aid = article(db, w.cid, now=T0)
    art = db.get(Article, aid)
    assert page_call.view(db, art, pub(db, aid, "site"))[0]["open"]
    db.execute(update(Publication).where(Publication.article_id == aid).values(restore_check=True))
    db.commit()
    assert page_call.view(db, art, pub(db, aid, "site")) == []


def test_text_written_by_the_previous_release_was_not_on_the_page(db):
    w = World(db)
    [aid] = out(w, 1)
    db.execute(update(Publication).where(Publication.article_id == aid).values(call_text=OURS, post_number=None))
    db.commit()
    assert page_call.view(db, db.get(Article, aid), pub(db, aid, "site"))[0]["text"] == ""
    assert page_call.went(pub(db, aid, "site"))["site"] == ""


def test_article_placed_by_hand_is_not_in_the_feed(db):
    w = World(db)
    accept(db, w.cid)
    rule(db, w.cid, "dzen", ZEN)
    aid = article(db, w.cid, now=T0)
    db.execute(update(Publication).where(Publication.article_id == aid).values(mode="manual"))
    db.commit()
    art = db.get(Article, aid)
    assert page_call.stamp(db, art, pub(db, aid, "site"))["feed_number"] is None
    assert [c["channel"] for c in page_call.view(db, art, pub(db, aid, "site"))] == ["site"]
