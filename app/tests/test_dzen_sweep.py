"""Обход подключений Дзена (dzen_sweep.py, Issue #1928): что узнаем сами и о чем говорим клиенту и команде."""
from datetime import timedelta

import pytest
from sqlalchemy import select, update
from test_dzen_setup import CODE, HOST, URL, H, sign_in, steps, with_blog, world  # noqa: F401

from echo_api import dzen_setup, dzen_sweep, job_health, site_connections
from echo_api.database import session_factory
from echo_api.models import Client, ClientBlog, DzenSetup, Site, now
from echo_api.notify import digest

FULL = {"state": "ok", "items": 10, "recent": 3, "bad": 0}


class Net:
    """Сайт клиента и чат команды."""

    def __init__(self):
        self.feed, self.seen, self.told, self.sent, self.hook = FULL, "absent", [], True, None

    def run(self, at):
        return dzen_sweep.sweep_once(session_factory(), at, reader=self.read, look=self.look, notify=self.notify)

    def read(self, url):
        if self.hook:
            self.hook()
        return dict(self.feed)

    def look(self, host, code):
        return self.seen

    def notify(self, alert):
        self.told.append(str(alert))
        return self.sent


@pytest.fixture
def net():
    return Net()


def row(w):
    return w.db.scalar(select(DzenSetup).where(DzenSetup.client_id == w.id).execution_options(populate_existing=True))


def setup(w, **values):
    base = {"client_id": w.id, "host": "kuhni.ru", "subscribers": 10, "site_confirmed_at": now()}
    w.db.add(DzenSetup(**{**base, **values}))
    w.db.commit()


def said(w, since, until):
    w.db.expire_all()
    lag = digest.PUBLISHED_LAG
    return digest.collect(w.db, w.id, ("connections",), since + lag, until + lag)


def dzen_row(w):
    return next(r for r in site_connections.view(w.db, w.id) if r["key"] == "dzen")


def test_tag_appeared_after_the_delivery(world, net):  # noqa: F811
    with_blog(world)
    t = now()
    setup(world, host=HOST, tag_code=CODE, site_confirmed_at=None, subscribers=None)
    assert net.run(t) == 1 and row(world).tag_seen_at is None and said(world, t - timedelta(hours=1), t) == []
    assert net.run(t + timedelta(minutes=20)) == 0  # полчаса не прошло
    net.seen = "seen"
    at = t + timedelta(minutes=31)
    assert net.run(at) == 1 and row(world).tag_seen_at == at
    assert said(world, t, at) == ["Метатег Дзена стоит на сайте: нажмите «Проверить» в Студии Дзена, потом отметьте "
                                  "это в «Подключениях»"]
    assert said(world, at, at + timedelta(days=1)) == []  # в следующей сводке не повторяем
    assert net.run(at + timedelta(hours=12)) == 1 and row(world).tag_seen_at == at
    steps(world, site_confirmed=True)
    assert said(world, t, at) == []


@pytest.mark.parametrize("minutes", [0, 1, 30, 59, 60, 61, 1440])
def test_news_comes_in_one_digest_only(world, minutes):  # noqa: F811
    """Окна сводок стоят впритык: событие попадает ровно в одну."""
    slot, day = now(), timedelta(days=1)
    setup(world, ready_at=slot - timedelta(minutes=minutes))
    found = [digest.collect(world.db, world.id, ("connections",), slot + day * i, slot + day * (i + 1))
             for i in range(-2, 2)]
    assert sum(map(len, found)) == 1


def test_failure_before_the_application_is_not_counted(world, net):  # noqa: F811
    t = now()
    setup(world, feed_down_at=t - timedelta(days=3))
    steps(world, status="sent")
    assert row(world).feed_down_at is None and dzen_setup.news(world.db, world.id, now()) is None


def test_fewer_subscribers_take_readiness_back(world):  # noqa: F811
    setup(world, ready_at=now())
    assert world.web.get(URL).json()["setup"]["ask"] == "dzen_ready"
    assert steps(world, subscribers=5).json()["setup"]["ask"] is None


@pytest.mark.parametrize("what", ["steps", "tag"])
def test_client_acts_while_the_site_answers(world, net, what):  # noqa: F811
    """Итог обхода не затирает того, что клиент сделал тем временем."""
    t = now()
    setup(world, tag_code=CODE, site_confirmed_at=None, subscribers=None)

    def act():
        if what == "steps":
            steps(world, subscribers=7)
        else:
            world.db.execute(update(DzenSetup).values(tag_seen_at=t))
            world.db.commit()

    net.hook = act
    net.run(t)
    got = row(world)
    assert (got.checked_at, got.tag_seen_at) == ((None, None) if what == "steps" else (t, t))


def test_tag_that_is_gone_is_not_called_seen(world, net):  # noqa: F811
    t = now()
    setup(world, tag_code=CODE, tag_seen_at=t, site_confirmed_at=None)
    net.seen = "no_data"
    net.run(t)
    assert row(world).tag_seen_at == t  # сайт не ответил: прежний итог верен
    net.seen = "absent"
    net.run(t + timedelta(hours=12))
    assert row(world).tag_seen_at is None and dzen_setup.news(world.db, world.id, t) is None


def test_tag_is_not_awaited_for_ever(world, net):  # noqa: F811
    t = now()
    setup(world, tag_code=CODE, site_confirmed_at=None, updated_at=t - timedelta(days=4), checked_at=t)
    assert net.run(t + timedelta(hours=1)) == 0 and net.run(t + timedelta(hours=12)) == 1


@pytest.mark.parametrize(("change", "feed"), [
    ({}, {"items": 9}), ({}, {"recent": 2}), ({}, {"bad": 1}), ({"subscribers": 9}, {}), ({"subscribers": None}, {}),
    ({"site_confirmed_at": None}, {}), ({"feed_status": "rejected", "feed_status_at": now()}, {})])
def test_not_ready(world, net, change, feed):  # noqa: F811
    setup(world, **change)
    net.feed = {**FULL, **feed}
    net.run(now())
    assert row(world).ready_at is None


def test_ready_is_said_once_and_the_day_does_not_move(world, net):  # noqa: F811
    t = now()
    setup(world)
    net.run(t)
    assert said(world, t - timedelta(hours=1), t) == ["Лента для Дзена готова: подайте заявку по шагам в "
                                                     "«Подключениях», строка «Дзен»"]
    assert (dzen_row(world)["state"], dzen_row(world)["note"]) == ("act", "dzen_ready")
    assert net.run(t + timedelta(hours=12)) == 1 and row(world).ready_at == t
    net.feed = {"state": "no_data", "items": 0, "recent": 0, "bad": 0}  # сайт молчит: готовность не снимаем
    assert net.run(t + timedelta(hours=24)) == 1
    assert row(world).ready_at == t
    steps(world, status="sent")
    assert row(world).ready_at is None
    world.db.expire_all()
    assert (dzen_row(world)["state"], dzen_row(world)["note"]) == ("on", None)


def test_a_mark_in_the_cabinet_brings_the_visit_closer(world, net):  # noqa: F811
    t = now()
    setup(world, subscribers=9)
    net.run(t)
    assert net.run(t + timedelta(minutes=10)) == 0
    steps(world, subscribers=10)
    assert net.run(t + timedelta(minutes=20)) == 1 and row(world).ready_at is not None


def test_client_hears_that_his_feed_is_down_a_day_later(world, net):  # noqa: F811
    t = now()
    setup(world, feed_status="accepted", feed_status_at=t)
    net.feed = {"state": "not_found", "items": 0, "recent": 0, "bad": 0}
    net.run(t)
    assert dzen_setup.news(world.db, world.id, t + timedelta(hours=23)) is None
    late = t + timedelta(hours=25)
    assert said(world, t, late) == ["Лента для Дзена не открывается больше суток: проверьте сайт, Дзен берет "
                                    "статьи оттуда"]
    net.run(late)
    assert net.told == [] and row(world).feed_down_at == t
    world.db.expire_all()
    assert dzen_setup.accepted(world.db, world.db.get(Client, world.id))  # на Telegram сами не возвращаемся
    net.feed = FULL
    net.run(late + timedelta(hours=12))
    assert row(world).feed_down_at is None and said(world, t, late) == []


def test_site_closed_only_to_us_is_not_a_failure(world, net):  # noqa: F811
    t, silent = now(), {"state": "no_data", "items": 0, "recent": 0, "bad": 0}
    setup(world, feed_status="accepted", feed_status_at=t)
    net.feed = silent
    net.run(t)
    assert row(world).feed_down_at is None
    net.feed = FULL
    net.run(t + timedelta(hours=12))
    net.feed = silent
    net.run(t + timedelta(hours=24))
    assert row(world).feed_down_at == t + timedelta(hours=24)  # раньше читалась, теперь молчит: это сбой
    assert net.run(t + timedelta(hours=24, minutes=31)) == 1  # и смотрим чаще, чтобы не сказать лишнего
    net.feed = FULL
    net.run(t + timedelta(hours=26))
    assert row(world).feed_down_at is None


def test_our_blog_is_our_problem(world, net):  # noqa: F811
    with_blog(world)
    t = now()
    setup(world, host=HOST, feed_status="accepted", feed_status_at=t, feed_down_at=t)
    net.feed, net.sent = {"state": "broken", "items": 0, "recent": 0, "bad": 0}, False
    net.run(t + timedelta(hours=25))
    assert len(net.told) == 1 and HOST in net.told[0] and row(world).down_told_at is None  # не ушло: повторим
    net.sent = True
    net.run(t + timedelta(hours=38))
    net.run(t + timedelta(hours=51))
    assert len(net.told) == 2 and said(world, t, t + timedelta(days=3)) == []


def test_other_site_channel_or_hold(world, net, monkeypatch):  # noqa: F811
    t = now()
    setup(world)

    def moved():
        world.db.execute(update(DzenSetup).values(host="novyi.ru"))
        world.db.commit()

    net.hook = moved
    net.run(t)
    assert (row(world).ready_at, row(world).checked_at) == (None, t)  # сайт сменили по ходу: итог не о нем
    net.hook = None
    world.db.execute(update(DzenSetup).values(host="kuhni.ru", ready_at=t))
    world.db.execute(update(Site).where(Site.client_id == world.id).values(url="https://drugoi.ru"))
    world.db.commit()
    assert dzen_setup.news(world.db, world.id, t) is None
    world.db.execute(update(Client).where(Client.id == world.id).values(dzen_url=None))
    world.db.commit()
    assert net.run(t + timedelta(days=1)) == 0 and dzen_setup.news(world.db, world.id, t) is None


def test_unconnected_blog_gets_no_request(world, net):  # noqa: F811
    with_blog(world)
    world.db.execute(update(ClientBlog).where(ClientBlog.client_id == world.id).values(verified_at=None))
    world.db.commit()
    setup(world, host=HOST, tag_code=CODE, site_confirmed_at=None)
    net.look = net.read = lambda *_: pytest.fail("Блог еще не подключен")
    t = now()
    assert net.run(t) == 1 and row(world).checked_at == t
    assert row(world).tag_seen_at is None and row(world).feed_ok_at is None


@pytest.mark.parametrize("changed", [False, True])
def test_exception_delays_only_unchanged_setup(world, net, changed):  # noqa: F811
    setup(world)
    t = now()

    def fail():
        if changed:
            steps(world, subscribers=7)
        raise RuntimeError("сбой")

    net.hook = fail
    with pytest.raises(job_health.AllFailed):
        net.run(t)
    state = row(world)
    assert state.checked_at == (None if changed else t)
    assert state.ready_at is None and state.feed_down_at is None and state.feed_ok_at is None
    net.hook = None
    assert net.run(t + timedelta(minutes=10)) == int(changed)
    if not changed:
        assert net.run(t + timedelta(hours=12)) == 1


def test_failure_does_not_move_a_newer_check_back(world, net):  # noqa: F811
    t = now()
    setup(world)
    later = t + timedelta(minutes=5)

    def fail():
        world.db.execute(update(DzenSetup).where(DzenSetup.client_id == world.id).values(checked_at=later))
        world.db.commit()
        raise RuntimeError("сбой")

    net.hook = fail
    with pytest.raises(job_health.AllFailed):
        net.run(t)
    assert row(world).checked_at == later


def test_pending_tag_keeps_short_interval_after_exception(world, net):  # noqa: F811
    setup(world, tag_code=CODE, site_confirmed_at=None)
    t = now()
    look = net.look

    def fail(host, code):
        raise RuntimeError("сбой")

    net.look = fail
    with pytest.raises(job_health.AllFailed):
        net.run(t)
    net.look = look
    assert net.run(t + timedelta(minutes=29)) == 0
    assert net.run(t + timedelta(minutes=30)) == 1


def test_one_broken_client_does_not_stop_the_rest(world, net):  # noqa: F811
    t = now()
    old = t - timedelta(days=1)
    setup(world, checked_at=old, updated_at=old)
    skipped = Client(name="Без канала", slug="without-dzen")
    world.db.add(skipped)
    world.db.flush()
    world.db.add(DzenSetup(client_id=skipped.id, host="skip.example", checked_at=old, updated_at=old))
    other = Client(name="Второй", slug="vtoroi-dzen", dzen_url="https://dzen.ru/vtoroi")
    world.db.add(other)
    world.db.flush()
    world.db.add(Site(client_id=other.id, url="https://vtoroi.ru"))
    world.db.add(DzenSetup(client_id=other.id, host="vtoroi.ru"))
    world.db.commit()
    asked = []

    def read(url):
        asked.append(url)
        if "kuhni" in url or net.sent is None:
            raise RuntimeError("сбой")
        return FULL

    net.read = read
    assert net.run(t) == 1 and len(asked) == 2
    assert row(world).checked_at == t
    assert world.db.scalar(select(DzenSetup.checked_at).where(DzenSetup.client_id == skipped.id)) == old
    assert "vtoroi.ru" in asked[0]  # еще не проверенный сайт идет первым
    net.sent = None
    world.db.execute(update(DzenSetup).values(checked_at=None))
    world.db.commit()
    with pytest.raises(job_health.AllFailed):
        net.run(now())


def test_stopped_project_is_not_visited(world, net):  # noqa: F811
    """Полная остановка. На легкой обход работает, как сборщики: он только читает (DATA-DELETION 4.1)."""
    setup(world)
    world.db.execute(update(Client).where(Client.id == world.id).values(status="suspended"))
    world.db.commit()
    assert net.run(now()) == 1
    world.db.execute(update(DzenSetup).values(checked_at=None))
    world.db.execute(update(Client).where(Client.id == world.id).values(site_off_at=now()))
    world.db.commit()
    assert net.run(now()) == 0 and row(world).checked_at is None


def test_the_whole_way_of_an_ordinary_client(world, net):  # noqa: F811
    """Весь путь без отдела подключения: канал, метатег, подписчики, заявка, отказ, прием, сбой сайта, новый канал."""
    with_blog(world)
    other = Client(name="Второй", slug="vtoroi-dzen", dzen_url="https://dzen.ru/vtoroi")
    world.db.add(other)
    world.db.flush()
    world.db.add(DzenSetup(client_id=other.id, host="vtoroi.ru", subscribers=3))
    world.db.commit()
    t, web = now(), world.web

    def ask():
        return web.get(URL).json()["setup"]["ask"]

    def accepted():
        world.db.expire_all()
        return dzen_setup.accepted(world.db, world.db.get(Client, world.id))

    def visit(hours):
        net.run(t + timedelta(hours=hours))

    assert web.get(URL).json()["telegram"] is None  # без Telegram путь тот же
    world.page = ""
    assert web.put(URL + "/tag", json={"tag": '<meta name="zen-verification" content="%s">' % CODE}).status_code == 200
    visit(0)
    assert ask() is None
    net.seen = "seen"
    visit(1)
    assert ask() == "dzen_tag"
    steps(world, site_confirmed=True)
    for people, ready in ((0, False), (6, False), (9, False), (10, True), (11, True)):
        steps(world, subscribers=people)
        visit(2)
        assert (ask() == "dzen_ready") is ready, people
    steps(world, status="sent")
    assert ask() is None and not accepted()
    steps(world, status="rejected")
    visit(24)
    assert ask() is None and not accepted()  # после отказа посты Telegram идут, заявку повторить не зовем
    steps(world, status="accepted")
    assert accepted()
    net.feed = {"state": "no_data", "items": 0, "recent": 0, "bad": 0}
    steps(world, subscribers=8)  # подписчиков стало меньше, сайт лежит: на Telegram сами не возвращаемся
    visit(48)
    visit(73)
    assert accepted() and ask() is None
    web.put(URL, json={"url": "https://dzen.ru/novyi"})
    assert not accepted() and web.get(URL).json()["setup"]["tag"] is None  # новый канал: шаги с начала
    left = world.db.scalar(select(DzenSetup).where(DzenSetup.client_id == other.id))
    assert (left.subscribers, left.tag_code, left.feed_status) == (3, None, None)


def test_visits_are_registered():
    """Обход виден в проверке фоновых работ: замолчит, и команда узнает."""
    assert job_health.JOBS["dzen"].sweep
