"""Отклик на посты в соцсетях и вывод о форматах (echo_api.post_results, Issue #1131). Площадки и Метрика подменены."""
import json
import math
import random
import re
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from urllib.parse import parse_qsl

import httpx
import pytest
from helpers import sign_in
from sqlalchemy import select, text
from test_metrika_collect import make_client
from test_publisher import new_article, pub, variant

from echo_api import connections as conns
from echo_api import crypto, vk_reader
from echo_api import generation_input as gen
from echo_api import post_results as pr
from echo_api import yandex_api as ya
from echo_api.collect_budget import Budget
from echo_api.database import session_factory
from echo_api.models import ArticleVariant, Client, Connection, Publication, SocialPostStat, TgChannel
from echo_api.site_probe import ProbeError

OUT = datetime(2026, 12, 29, 7, 0, tzinfo=UTC)  # пост вышел во вторник 10:00 по Москве
DAY = timedelta(days=1)
CHAT, NAME = "-1001234567890", "kuhni"


class Metrika:
    """metrika_table: визиты по (день, сеть, адрес входа)."""

    def __init__(self, rows=(), error=None, active=None, **extra):
        self.active = [date(2026, 12, 1) + n * DAY for n in range(90)] if active is None else active
        self.rows, self.error, self.extra, self.calls = list(rows), error, extra, []

    def metrika_table(self, token, counter, dimensions, metrics, first, last, filters=None, **kw):
        assert filters in ya.METRIKA_FILTERS
        assert set(dimensions) <= set(ya.METRIKA_DIMENSIONS)
        if self.error:
            raise self.error
        if list(dimensions) == ["ym:s:date"]:  # стоял ли счетчик
            assert filters == ya.METRIKA_NO_ROBOTS
            days = [d for d in self.active if first <= d <= last]
            return {"rows": [{"dims": [{"id": None, "name": d.isoformat()}], "values": [5.0]} for d in days],
                    "total_rows": len(days), "totals": None, "sampled": False}
        self.calls.append((first, last))
        assert ya.METRIKA_OUR_POSTS == filters
        rows = [{"dims": [{"id": None, "name": v} for v in (d.isoformat(), src, url)], "values": [float(n)]}
                for d, src, url, n in self.rows if first <= d <= last]
        return {"rows": rows, "total_rows": len(rows), "totals": None, "sampled": False, **self.extra}

    def forget_tokens(self):
        return None


def message(number, views="120", day="2026-12-29", reactions="", extra=""):
    return ('<div class="tgme_widget_message js-widget_message %s" data-post="%s/%d">'
            '<div class="tgme_widget_message_text">5</div>%s'
            '<div class="tgme_widget_message_footer"><span class="tgme_widget_message_views">%s</span>'
            '<time datetime="%sT07:00:05+00:00">10:00</time></div></div>'
            % (extra, NAME, number, reactions, views, day))


REACTIONS = ('<div class="tgme_widget_message_reactions js-message_reactions">'
             '<span class="tgme_reaction tgme_reaction_paid"><i class="icon"></i>50</span>'
             '<span class="tgme_reaction"><i class="emoji"><b>\U0001f44d</b></i>7</span>'
             '<span class="tgme_reaction"><tg-emoji emoji-id="1"></tg-emoji>1.2K</span></div>')


def channel(db, cid, name=NAME, chat=CHAT):
    db.add(TgChannel(client_id=cid, chat_id=chat, chat_username=name, status="active"))
    db.commit()


def post(db, cid, slug="a", net="tg", number="11", at=OUT, kind="chek", target=None):
    """Вышедшая статья https://site1.example.ru/<slug>/ и вышедший пост к ней."""
    aid = new_article(db, cid, slug=slug, variants=[variant("tg"), variant("vk")])
    db.execute(ArticleVariant.__table__.update().where(ArticleVariant.article_id == aid).values(format=kind))
    site, row = pub(db, aid), pub(db, aid, net)
    site.status, site.url, site.published_at = "published", "https://site1.example.ru/%s/" % slug, at - DAY
    row.status, row.external_id, row.published_at = "published", number, at
    row.target = target or (CHAT if net == "tg" else "vk:77")
    row.url = "https://t.me/c/1234567890/%s" % number if net == "tg" else "https://vk.com/wall-77_%s" % number
    db.commit()
    return row.id


def collect(cid, gw, api=None, at=OUT + 7 * DAY, fetch=None, vk=None):
    def silent(*_):
        raise ProbeError("timeout", "молчит")
    return pr.collect_client(session_factory(), cid, (gw, api) if api else None, Budget(240), at, fetch or silent,
                             vk or (lambda group, ids: "no_key"))


def stat(db, pid):
    db.expire_all()
    return db.get(SocialPostStat, pid)


# ---- Telegram ----------------------------------------------------------------------------------------------------

def test_telegram_numbers_are_taken_once_at_seven_days(db, gw):
    cid = make_client(db)
    channel(db, cid)
    pid = post(db, cid)
    asked = []

    def fetch(url):
        asked.append(url)
        return message(10, "9") + message(11, "1.5K", reactions=REACTIONS) + message(12, "3")

    collect(cid, gw, at=OUT + 7 * DAY - timedelta(minutes=1), fetch=fetch)
    assert asked == [] and stat(db, pid) is None  # рано: числа поста еще растут
    collect(cid, gw, fetch=fetch)
    row = stat(db, pid)
    assert (row.views_state, row.views, row.reactions, row.comments, row.reposts) == ("ok", 1500, 1207, None, None)
    assert row.visits_state is None and asked == ["https://t.me/s/kuhni?before=12"]
    collect(cid, gw, at=OUT + 8 * DAY, fetch=fetch)
    assert len(asked) == 1  # второй раз не спрашиваем: иначе возраст чисел у постов разный


def test_log_tells_saved_numbers_from_nothing_to_measure(db, gw):
    cid = make_client(db)
    channel(db, cid)
    post(db, cid)
    api = Metrika(active=[OUT.date() + n * DAY for n in range(-3, 9)])
    assert collect(cid, gw, api, at=OUT + DAY) == {"posts": 1, "nothing_to_do": 1}
    first = collect(cid, gw, api, at=OUT + 9 * DAY, fetch=lambda _url: message(11))
    assert first == {"posts": 1, "views_ok": 1, "visits_ok": 1}
    assert collect(cid, gw, api, at=OUT + 10 * DAY) == {
        "posts": 1, "views_saved": 1, "visits_saved": 1, "nothing_to_do": 1}
    db.execute(Publication.__table__.update().where(Publication.client_id == cid, Publication.channel == "tg")
               .values(external_id="12"))  # выпущен заново: числа прежнего поста к новому не относятся
    db.commit()
    assert collect(cid, gw, at=OUT + 10 * DAY) == {"posts": 1, "views_unavailable": 1, "visits_skipped": 1}


def test_channel_of_another_client_is_not_read(db, gw):
    cid, stranger = make_client(db), make_client(db)
    channel(db, stranger)
    pid = post(db, cid)

    def fetch(_url):
        raise AssertionError("канал подключен у другого клиента")

    for _ in range(2):  # неудача не считается снятым числом
        assert collect(cid, gw, fetch=fetch) == {"posts": 1, "views_moved": 1}
    assert stat(db, pid).views_state == "moved"


def test_silent_telegram_is_asked_again_and_is_not_zero(db, gw):
    cid = make_client(db)
    channel(db, cid)
    pid = post(db, cid)
    collect(cid, gw)
    assert (stat(db, pid).views, stat(db, pid).views_state) == (None, "unavailable")
    collect(cid, gw, at=OUT + 9 * DAY, fetch=lambda _u: message(11, "40"))
    assert (stat(db, pid).views, stat(db, pid).views_state, stat(db, pid).reactions) == (40, "ok", None)


def test_late_post_is_not_measured(db, gw):
    cid = make_client(db)
    channel(db, cid)
    pid = post(db, cid)
    collect(cid, gw, at=OUT + 14 * DAY, fetch=lambda _u: message(11, "40"))
    assert stat(db, pid) is None  # через две недели просмотры уже другого возраста, с остальными их не сравнить


@pytest.mark.parametrize("page, code", [
    (message(12), "not_found"), (message(11, day="2026-11-01"), "not_found"), ("<html></html>", "not_found"),
    (message(11, reactions="").replace("tgme_widget_message_views", "x"), "not_found")])
def test_deleted_or_foreign_post_gives_no_number(db, gw, page, code):
    cid = make_client(db)
    channel(db, cid)
    pid = post(db, cid)
    collect(cid, gw, fetch=lambda _u: page)
    assert (stat(db, pid).views, stat(db, pid).views_state) == (None, code)


def test_channel_without_public_name_or_replaced(db, gw):
    cid = make_client(db)
    channel(db, cid, name=None)
    pid, other = post(db, cid), post(db, cid, "b", number="12", target="-1009999999999")

    def fetch(_url):
        raise AssertionError("имени нет, спрашивать некого")

    collect(cid, gw, fetch=fetch)
    assert stat(db, pid).views_state == "no_name" and stat(db, other).views_state == "moved"


def test_older_posts_need_the_next_page():
    pages = {"https://t.me/s/kuhni?before=41": message(40) + message(39),
             "https://t.me/s/kuhni?before=12": message(11, "7")}
    day = date(2026, 12, 29)
    got = pr.read_telegram(NAME, {40: day, 11: day}, pages.__getitem__)
    assert (got[40]["views"], got[11]["views"]) == (120, 7)


# ---- ВКонтакте ---------------------------------------------------------------------------------------------------

def wall(*items):
    return httpx.MockTransport(lambda _r: httpx.Response(200, json={"response": {"count": len(items), "items": items}}))


def test_vk_numbers(monkeypatch):
    monkeypatch.setattr(vk_reader, "_saved_key", lambda: "K" * 60)
    monkeypatch.setattr(vk_reader, "PAUSE", 0)
    got = vk_reader.post_numbers(77, [5, 6, 7], wall(
        {"id": 5, "views": {"count": 90}, "likes": {"count": 3}, "comments": {"count": 0}, "reposts": {"count": 1}},
        {"id": 6, "likes": {"count": "3"}}))
    assert got[5] == {"views": 90, "reactions": 3, "comments": 0, "reposts": 1}
    assert got[6] == dict.fromkeys(("views", "reactions", "comments", "reposts")) and got[7] == "not_found"
    for error, code in ((5, "no_key"), (15, "closed"), (1, "no_data")):
        refused = httpx.MockTransport(lambda _r, e=error: httpx.Response(200, json={"error": {"error_code": e}}))
        assert vk_reader.post_numbers(77, [5], refused) == code
    asked = []

    def own_wall(request):
        asked.append(dict(parse_qsl(request.content.decode())) | dict(request.url.params))
        return httpx.Response(200, json={"response": {"count": 0, "items": []}})

    # записи посетителей на стене вытеснили бы наши из последних PAGE
    assert vk_reader.post_numbers(77, [5], httpx.MockTransport(own_wall)) == {5: "not_found"}
    assert (asked[0]["owner_id"], asked[0]["filter"]) == ("-77", "owner")
    empty = httpx.MockTransport(lambda _r: httpx.Response(200, json={"response": []}))
    assert vk_reader.post_numbers(77, [5], empty) == "no_data"
    monkeypatch.setattr(vk_reader, "_saved_key", lambda: None)
    assert vk_reader.post_numbers(77, [5]) == "no_key"


def test_vk_post_without_views_is_asked_again(db, gw):
    cid = make_client(db)
    pid = post(db, cid, net="vk", number="5")
    said = {"views": None, "reactions": 3, "comments": 2, "reposts": 1}
    collect(cid, gw, vk=lambda _g, _i: {5: said})
    assert (stat(db, pid).views_state, stat(db, pid).reactions) == ("no_data", 3)
    collect(cid, gw, at=OUT + 8 * DAY, vk=lambda _g, _i: {5: dict(said, views=90)})
    assert (stat(db, pid).views_state, stat(db, pid).views) == ("ok", 90)


def test_vk_post_is_saved(db, gw):
    cid = make_client(db)
    pid = post(db, cid, net="vk", number="5")
    seen = []

    def vk(group, ids):
        seen.append((group, ids))
        return {5: {"views": 90, "reactions": 3, "comments": 2, "reposts": 1}}

    collect(cid, gw)
    assert stat(db, pid).views_state == "no_key"
    collect(cid, gw, vk=vk)
    row = stat(db, pid)
    assert row.views_state == "ok" and seen == [(77, [5])] \
        and (row.views, row.reactions, row.comments, row.reposts) == (90, 3, 2, 1)


# ---- переходы ----------------------------------------------------------------------------------------------------

LINK = "https://www.site1.example.ru/a?utm_source=tg&utm_medium=social&utm_campaign=echo&utm_content=x"


def test_visits_of_first_seven_days(db, gw):
    cid = make_client(db)
    pid, quiet = post(db, cid), post(db, cid, "b", net="vk", number="5")
    first = OUT.date()
    api = Metrika([(first, "tg", LINK, 4), (first + 6 * DAY, "tg", LINK, 2), (first + 7 * DAY, "tg", LINK, 100),
                   (first, "vk", LINK, 50), (first, "tg", "https://site1.example.ru/other/", 9)])
    collect(cid, gw, api, at=OUT + 8 * DAY)
    assert api.calls == []  # последние дни Метрика еще досчитывает
    collect(cid, gw, api, at=OUT + 9 * DAY)
    assert (stat(db, pid).visits, stat(db, pid).visits_state) == (6, "ok")
    assert (stat(db, quiet).visits, stat(db, quiet).visits_state) == (0, "ok")  # отчет полный: никто не пришел
    collect(cid, gw, api, at=OUT + 10 * DAY)
    assert api.calls == [(first, first + 6 * DAY)]


@pytest.mark.parametrize("api, code", [
    (Metrika(sampled=True), "sampled"), (Metrika(total_rows=5), "too_many_rows"),
    (Metrika(error=ya.ApiError("unavailable", detail="http_bad_request")), "http_bad_request")])
def test_refused_report_is_not_zero(db, gw, api, code):
    cid = make_client(db)
    pid = post(db, cid)
    assert not pr.failed(collect(cid, gw, api, at=OUT + 9 * DAY))
    assert (stat(db, pid).visits, stat(db, pid).visits_state) == (None, code)
    assert pr.failed(collect(cid, gw, api, at=OUT + 13 * DAY)) is (code == "http_bad_request")
    api.error, api.extra = None, {}
    collect(cid, gw, api, at=OUT + 14 * DAY)
    assert (stat(db, pid).visits, stat(db, pid).visits_state) == (0, "ok")


@pytest.mark.parametrize("since, until, visits", [
    (0, 90, 0), (1, 90, None),  # счетчик поставили на другой день после поста: сколько пришло до него, неизвестно
    (-20, -1, None),  # счетчик сняли до поста
    (-20, 1, 0)])
def test_zero_only_when_the_counter_was_working(db, gw, since, until, visits):
    cid = make_client(db)
    pid = post(db, cid)
    active = [OUT.date() + n * DAY for n in range(since, until)]
    collect(cid, gw, Metrika(active=active), at=OUT + 9 * DAY)
    assert (stat(db, pid).visits, stat(db, pid).visits_state) == (visits, "no_data" if visits is None else "ok")


def test_no_metrika_or_revoked_during_the_read(db, gw):
    cid = make_client(db, counter=None)
    pid = post(db, cid)
    collect(cid, gw, Metrika(), at=OUT + 9 * DAY)
    assert (stat(db, pid).visits, stat(db, pid).visits_state) == (None, "not_connected")
    other = make_client(db, n=2)
    late = post(db, other, "c")

    class Revokes(Metrika):
        def metrika_table(self, *a, **kw):
            with session_factory()() as s:
                conns.revoke(s, other)
            return super().metrika_table(*a, **kw)

    collect(other, gw, Revokes(), at=OUT + 9 * DAY)
    assert db.scalar(select(Connection.status).where(Connection.client_id == other)) == "revoked"
    assert stat(db, late).visits_state is None


def test_replaced_post_starts_over(db, gw):
    cid = make_client(db)
    channel(db, cid)
    pid = post(db, cid)
    collect(cid, gw, Metrika([(OUT.date(), "tg", LINK, 4)]), at=OUT + 9 * DAY, fetch=lambda _u: message(11, "40"))
    row = db.get(Publication, pid)
    row.external_id, row.published_at = "30", OUT + 9 * DAY
    db.commit()
    shown = pr.view(db, cid, OUT + 10 * DAY)["channels"][0]["posts"][0]
    assert (shown["views"], shown["visits"], shown["waiting"]) == (None, None, True)
    collect(cid, gw, at=OUT + 16 * DAY, fetch=lambda _u: message(30, "8", day="2027-01-07"))
    assert (stat(db, pid).views, stat(db, pid).visits, stat(db, pid).external_id) == (8, None, "30")


def test_counters_pass_the_public_log_filter(db, gw, monkeypatch):
    """echo-ctl token-health-run не печатает строку, в которой хоть один ключ не из a-z и _."""
    cid = make_client(db)
    channel(db, cid)
    post(db, cid)
    post(db, cid, "b", net="vk", number="5")
    counts = collect(cid, gw, Metrika(), at=OUT + 9 * DAY)
    for error in (conns.TemporaryError("сбой"), crypto.CryptoError("сбой")):
        def refuse(*_a, _e=error, **_k):
            raise _e
        monkeypatch.setattr(pr.reading, "_token", refuse)
        db.execute(SocialPostStat.__table__.delete())
        db.commit()
        counts.update(collect(cid, gw, Metrika(), at=OUT + 9 * DAY))
    assert {"visits_ok", "skipped_temporaryerror", "skipped_cryptoerror", "views_unavailable",
            "views_no_key"} <= set(counts)
    assert all(re.fullmatch("[a-z_]{1,40}", key) for key in counts)


def test_each_post_has_its_own_seven_days(db, gw):
    cid = make_client(db)
    pid, later = post(db, cid), post(db, cid, "b", number="12", at=OUT + 2 * DAY)
    api = Metrika([(OUT.date() + 7 * DAY, "tg", LINK, 100), (OUT.date(), "tg", LINK, 3)])
    collect(cid, gw, api, at=OUT + 11 * DAY)  # один отчет на оба поста длиннее недели первого
    assert (stat(db, pid).visits, stat(db, later).visits) == (3, 0)


def test_post_replaced_during_the_read_gets_nothing(db, gw):
    cid = make_client(db)
    pid = post(db, cid, net="vk", number="5")

    def vk(_group, _ids):
        with session_factory()() as s:
            s.get(Publication, pid).external_id = "6"
            s.commit()
        return {5: {"views": 90, "reactions": 3, "comments": 2, "reposts": 1}}

    collect(cid, gw, vk=vk)
    assert stat(db, pid) is None


def test_post_withdrawn_during_the_read_gets_nothing(db, gw):
    """Номер поста остался прежним, но пост уже не вышедший."""
    cid = make_client(db)
    pid = post(db, cid, net="vk", number="5")

    def vk(_group, _ids):
        with session_factory()() as s:
            s.get(Publication, pid).status = "failed"
            s.commit()
        return {5: {"views": 90, "reactions": 3, "comments": 2, "reposts": 1}}

    collect(cid, gw, vk=vk)
    assert stat(db, pid) is None


def test_closed_client_is_not_read(db, gw):
    cid = make_client(db)
    pid = post(db, cid, net="vk", number="5")
    db.get(Client, cid).status = "closed"
    db.commit()
    assert collect(cid, gw) == {"service_hold": 1} and stat(db, pid) is None


def test_post_that_is_not_out_is_neither_read_nor_shown(db, gw):
    cid = make_client(db)
    pid = post(db, cid, net="vk", number="5")
    db.get(Publication, pid).status = "failed"
    db.commit()
    assert collect(cid, gw) == {"nothing_to_do": 1} and pr.view(db, cid, OUT + 8 * DAY)["channels"] == []


def test_channel_that_needs_action_is_not_asked(db, gw):
    cid = make_client(db)
    channel(db, cid)
    db.execute(TgChannel.__table__.update().values(status="needs_action"))
    db.commit()
    pid = post(db, cid)
    collect(cid, gw, fetch=lambda _u: message(11, "40"))
    assert stat(db, pid).views_state == "moved"


@pytest.mark.parametrize("visits", [False, True])
def test_client_row_is_locked_first(db, gw, visits):
    """Удаление клиента держит его строку и берет подключение и публикации: сбор ждет клиента и ничего не держит."""
    cid = make_client(db)
    pid = post(db, cid, net="vk", number="5")
    numbers = {"views": 1, "reactions": 0, "comments": 0, "reposts": 0}
    if visits:  # строка уже есть, пишутся только переходы
        collect(cid, gw, vk=lambda _g, _i: {5: numbers})
        assert stat(db, pid).views_state == "ok"
    db.execute(select(Client.id).where(Client.id == cid).with_for_update())
    with ThreadPoolExecutor(1) as pool:
        saving = pool.submit(collect, cid, gw, Metrika() if visits else None, at=OUT + (9 if visits else 7) * DAY,
                             vk=lambda _g, _i: {5: numbers})
        for _ in range(100):
            with session_factory()() as s:
                if s.scalar(text("SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock'")):
                    break
            time.sleep(0.05)
        else:
            raise AssertionError("сбор не ждет клиента")
        db.execute(text("SET LOCAL lock_timeout = '2s'"))
        for query in (select(Connection.id).where(Connection.client_id == cid),
                      select(Publication.id).where(Publication.id == pid)):
            db.execute(query.with_for_update())
        db.commit()
        saving.result(10)
    assert (stat(db, pid).views, stat(db, pid).visits) == (1, 0 if visits else None)


def test_no_client_is_always_the_last(db, gw):
    ids = [make_client(db, n=n) for n in (1, 2, 3)]
    for n, cid in enumerate(ids):
        post(db, cid, "x%d" % n, number=str(n + 1))
    turns = [pr.due_clients(session_factory(), OUT + n * DAY) for n in range(3)]
    assert {t[-1] for t in turns} == set(ids) and all(sorted(t) == sorted(ids) for t in turns)


def test_run_takes_only_clients_with_fresh_posts_and_survives_one_failure(db, gw, monkeypatch):
    a, b, _idle = make_client(db), make_client(db, n=2), make_client(db, n=3)
    post(db, a, at=pr.now() - 8 * DAY)
    post(db, b, "b", number="12", at=pr.now() - 8 * DAY)
    seen = []

    def one(_factory, client_id, *_):
        seen.append(client_id)
        if len(seen) == 1:
            raise RuntimeError("сбой")
        return {"views_ok": 1}

    monkeypatch.setattr(pr, "collect_client", one)
    counts = pr.run(session_factory(), None)
    assert set(seen) == {a, b} and counts["views_ok"] == 1 and pr.failed(counts)


# ---- вывод -------------------------------------------------------------------------------------------------------

def rows(**formats):
    return [(f, v, None) for f, values in formats.items() for v in values]


def test_clear_winner_and_loser():
    got = pr.judge(rows(chek=[20, 25, 30, 22], vopros=[5, 6, 4, 5], primer=[0, 1, 0, 1]))
    assert got == {"basis": "visits", "states": {"oshibka": "test", "chek": "more", "vopros": "test", "vybor": "test",
                                                 "primer": "less"}}


@pytest.mark.parametrize("posts", [
    rows(chek=[20, 25, 30], vopros=[5, 6, 4, 5]),  # трех постов мало
    rows(chek=[20, 25, 30, 22], vopros=[5, 6, 4]),  # сравнить почти не с чем
    rows(chek=[1, 1, 1, 1], vopros=[0, 0, 0, 0]),  # четыре перехода на всех это случайность
    rows(chek=[10, 9, 11, 10], vopros=[10, 11, 9, 9]),
    rows(chek=[9, 9, 9, 9], vopros=[7, 7, 7, 7]),  # ровные ряды: разница не больше случайного разброса самого счета
    rows(chek=[90, 1, 2, 1], vopros=[3, 4, 3, 4])])  # один удачный пост не делает формат лучшим
def test_no_verdict_without_grounds(posts):
    assert set(pr.judge(posts)["states"].values()) == {"test"}


def test_one_outlier_does_not_drag_equal_formats():
    rest = {"vopros": [9, 10, 12, 11], "primer": [10, 11, 9, 12], "oshibka": [11, 9, 10, 10], "vybor": [12, 10, 9, 11]}
    best = pr.judge(rows(chek=[60, 70, 75, 65], **rest))["states"]
    worst = pr.judge(rows(chek=[0, 1, 0, 1], **rest))["states"]
    assert best == {**dict.fromkeys(best, "test"), "chek": "more"}
    assert worst == {**dict.fromkeys(worst, "test"), "chek": "less"}


def test_only_one_best_format():
    got = pr.judge(rows(chek=[60, 70, 75, 65], primer=[30, 32, 29, 31], vopros=[9, 10, 12, 11], vybor=[10, 11, 9, 12]))
    assert [f for f, word in got["states"].items() if word == "more"] == ["chek"]


def test_equal_formats_rarely_get_a_verdict():
    """Пять одинаковых форматов по 4 поста: ложный вывод не чаще, чем обещает docs/SOCIAL-POSTS.md."""
    rnd = random.Random(1131)
    said = [pr.judge([(f, 0, int(100 * math.exp(rnd.gauss(0, 0.4)))) for f in pr.POST_FORMATS for _ in range(4)])
            for _ in range(400)]
    assert all(s["basis"] == "views" for s in said)
    assert sum(set(s["states"].values()) != {"test"} for s in said) <= 60


def test_views_decide_only_when_visits_are_few():
    views = [("chek", 1, 200)] * 4 + [("vopros", 1, 50)] * 4
    assert pr.judge(views)["basis"] == "views" and pr.judge(views)["states"]["chek"] == "more"
    small = [("chek", 0, 12)] * 4 + [("vopros", 0, 2)] * 4  # десяток читателей: просмотры ни о чем не говорят
    assert pr.judge(small)["basis"] is None and set(pr.judge(small)["states"].values()) == {"test"}
    unknown = [("chek", None, None)] * 4 + [("vopros", None, None)] * 4
    assert pr.judge(unknown)["basis"] is None


def full(db, cid, kind, visits, n, at=OUT, read=None, target=None):
    pid = post(db, cid, "%s-%d" % (kind, n), number=str(100 + n), at=at, kind=kind, target=target)
    read = read or at + 9 * DAY
    db.add(SocialPostStat(publication_id=pid, client_id=cid, external_id=str(100 + n), visits=visits,
                          visits_state="ok", visits_at=read, views=50, views_state="ok", views_at=read))
    db.commit()


def test_verdict_changes_on_monday_and_stays_with_its_client(db, gw):
    cid, other = make_client(db), make_client(db, n=2)
    for n in range(4):
        full(db, cid, "chek", 20 + n, n)
        full(db, cid, "vopros", 3, 10 + n)
    sunday, monday = datetime(2027, 1, 10, 12, tzinfo=UTC), datetime(2027, 1, 11, 12, tzinfo=UTC)
    assert pr.standings(db, cid, sunday) == {}
    assert pr.standings(db, cid, monday) == {"tg": {"chek": "more"}}
    assert pr.standings(db, cid, monday + 6 * DAY) == {"tg": {"chek": "more"}}
    assert pr.standings(db, other, monday) == {} and pr.view(db, other, monday)["channels"] == []
    text = gen.site_pages_tsv([("https://a.ru/", "А", "А")], frozenset(), True, True, pr.standings(db, cid, monday))
    assert text.split("\n") == [gen.HOLD_MARK, gen.LONG_MARK, "# post_formats=tg:chek:more",
                                "# url\ttitle\th1", "https://a.ru/\tА\tА", ""]
    assert "post_formats" not in gen.site_pages_tsv([("https://a.ru/", "А", "А")], frozenset(), True, True, {})


def test_verdict_does_not_change_within_the_week(db, gw):
    cid = make_client(db)
    for n in range(4):
        full(db, cid, "chek", 40 + n, n)
        full(db, cid, "vopros", 3, 10 + n, read=datetime(2027, 1, 12, 5, tzinfo=UTC) if n == 3 else None)
    # число сняли во вторник 12.01: до понедельника 18.01 оно не считается
    assert pr.standings(db, cid, datetime(2027, 1, 17, 20, 59, tzinfo=UTC)) == {}
    assert pr.standings(db, cid, datetime(2027, 1, 17, 21, 1, tzinfo=UTC)) == {"tg": {"chek": "more"}}
    # посты вышли 29.12, 120 дней кончаются в среду 28.04: вывод живет до понедельника 03.05
    assert pr.standings(db, cid, datetime(2027, 5, 2, 12, tzinfo=UTC)) == {"tg": {"chek": "more"}}
    assert pr.standings(db, cid, datetime(2027, 5, 3, 12, tzinfo=UTC)) == {}


def test_views_read_after_monday_wait_too(db, gw):
    cid = make_client(db)
    for n in range(4):
        full(db, cid, "chek", 0, n)
        full(db, cid, "vopros", 0, 10 + n)
    late = select(Publication.id).where(Publication.external_id == "113").scalar_subquery()
    row = db.scalar(select(SocialPostStat).where(SocialPostStat.publication_id == late))
    tuesday = datetime(2027, 1, 12, 5, tzinfo=UTC)
    assert pr.view(db, cid, tuesday)["channels"][0]["basis"] == "views"
    row.views_at = tuesday
    db.commit()
    assert pr.view(db, cid, tuesday + DAY)["channels"][0]["basis"] is None


def test_posts_of_the_previous_channel_are_not_compared(db, gw):
    cid = make_client(db)
    for n in range(4):
        full(db, cid, "chek", 40 + n, n, target="-1009999999999")
        full(db, cid, "vopros", 3, 10 + n, at=OUT + DAY)
    assert pr.standings(db, cid, datetime(2027, 1, 18, 12, tzinfo=UTC)) == {}


def test_threads_post_counts_visits_and_does_not_promise_views(db, gw):
    cid = make_client(db)
    pid = post(db, cid)
    row = db.get(Publication, pid)
    old = db.get(ArticleVariant, row.variant_id)
    made = ArticleVariant(**{c.name: getattr(old, c.name) for c in ArticleVariant.__table__.columns
                             if c.name != "id"} | {"channel": "threads"})
    db.add(made)
    db.flush()
    row.channel, row.target, row.variant_id = "threads", "threads:1", made.id
    db.commit()
    collect(cid, gw, Metrika([(OUT.date(), "threads", LINK, 7), (OUT.date(), "tg", LINK, 50)]), at=OUT + 9 * DAY,
            vk=lambda group, ids: pytest.fail("просмотры Threads не снимаем"))
    assert (stat(db, pid).visits, stat(db, pid).views) == (7, None)
    [channel_view] = pr.view(db, cid, OUT + 2 * DAY)["channels"]
    assert channel_view["channel"] == "threads" and channel_view["posts"][0]["waiting"] is False


def test_view_shows_posts_and_averages(db, gw):
    cid = make_client(db)
    channel(db, cid)
    for n in range(2):
        full(db, cid, "chek", 20 + n, n)
    post(db, cid, "server", number="200", at=OUT + 12 * DAY, kind=None)
    got = pr.view(db, cid, datetime(2027, 1, 11, 12, tzinfo=UTC))
    assert got["next"] == "2027-01-18" and [c["channel"] for c in got["channels"]] == ["tg"]
    tg = got["channels"][0]
    assert tg["basis"] is None and tg["posts"][0]["format"] is None and tg["posts"][0]["waiting"] is True
    assert tg["posts"][0]["visits_waiting"] is True and tg["posts"][0]["url"] == "https://t.me/kuhni/200"
    assert next(f for f in tg["formats"] if f["format"] == "chek") == {
        "format": "chek", "state": "test", "posts": 2, "views": 50.0, "visits": 20.5}
    assert tg["posts"][1]["visits"] in (20, 21) and tg["posts"][1]["visits_waiting"] is False


def test_channel_name_of_another_client_is_not_used(db, gw):
    """Тот же канал подключен у чужого проекта: ссылку с его именем клиент не видит."""
    cid, stranger = make_client(db), make_client(db)
    db.add(TgChannel(client_id=stranger, chat_id=CHAT, chat_username="chuzhoy", status="active"))
    db.commit()
    post(db, cid)
    assert "chuzhoy" not in json.dumps(pr.view(db, cid, OUT + 8 * DAY), ensure_ascii=False, default=str)


def test_visits_are_early_until_metrika_settles(db, gw):
    cid = make_client(db)
    post(db, cid)
    shown = [pr.view(db, cid, OUT + n * DAY)["channels"][0]["posts"][0] for n in (6, 7, 8, 9)]
    assert [p["waiting"] for p in shown] == [True, False, False, False]
    assert [p["visits_waiting"] for p in shown] == [True, True, True, False]


def test_route_answers_for_the_current_project_only(web, db):
    assert web.get("/api/site/post-results").status_code == 401
    stranger = make_client(db)
    full(db, stranger, "chek", 20, 1)
    sign_in(web)
    said = web.get("/api/site/post-results")
    assert said.status_code == 200 and said.json()["channels"] == []


def test_new_numbers_leave_with_the_client(db, gw):
    cid = make_client(db)
    full(db, cid, "chek", 1, 1)
    db.execute(Publication.__table__.delete().where(Publication.client_id == cid))
    db.commit()
    assert db.scalars(select(SocialPostStat)).all() == [] and db.get(Client, cid) is not None
    assert json.dumps(pr.view(db, uuid.uuid4()))
