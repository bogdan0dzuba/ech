"""Первый сбор чисел сразу после подключения источника (first_collect): постановка по событиям кабинета, задание
клиента теми же сборщиками, состояние «собираем» в кабинете, пределы. Яндекс и Google не вызываются: поддельные API."""
import uuid
from collections import Counter
from datetime import timedelta

import pytest
from helpers import sign_in, state_of
from sqlalchemy import select
from test_article_results import published
from test_article_search_yandex import listing
from test_connections import connect_start
from test_google import connect as google_connect
from test_google import ggw  # noqa: F401 - фикстура подмены шлюза Google
from test_metrika_collect import World
from test_resource_match import H, attach, client_of, gapi, genv, put_google, put_site, yapi  # noqa: F401
from test_webmaster_collect import HOST, SITE, FakeWm
from test_webmaster_queries import QWm
from test_wm_details import DWm

from echo_api import first_collect as fc
from echo_api import site_health as sh
from echo_api.database import session_factory
from echo_api.main import app
from echo_api.models import Client, Connection, Site, SiteMetric, WmQuery, WmSnapshot, now


class FullWm(DWm, QWm):
    """Вебмастер со всеми чтениями: подробности (DWm), популярные запросы (QWm) и мониторинг по адресам."""

    def webmaster_query_analytics_urls(self, token, host_id, check=None):
        self._hit("qa_urls", token, host_id)
        return listing({})


class Spy:
    """Поток заданий, который только запоминает задания: выполнить их тест решает сам (run)."""

    def __init__(self):
        self.jobs = []

    def submit(self, fn):
        self.jobs.append(fn)

    def run(self):
        jobs, self.jobs = self.jobs, []
        for fn in jobs:
            fn()


class Deps:
    """Сеть задания для тестов: Метрика из World, Вебмастер из FakeWm, Google по желанию."""

    def __init__(self, gw, yandex_api=None, google=None):
        self.gw, self.yandex_api, self._google = gw, yandex_api, google
        self.made = Counter()

    def factory(self):
        return session_factory()

    def yandex(self):
        self.made["yandex"] += 1
        return self.gw, self.yandex_api

    def google(self):
        self.made["google"] += 1
        return self._google


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("ECHO_FIRST_COLLECT", "on")  # в остальных тестах выключено (conftest)
    yield
    fc._pending.clear()
    fc._running.clear()


@pytest.fixture
def spy(web, on, gw):
    s = Spy()
    app.dependency_overrides[fc.get_runner] = lambda: s
    return s


def queued(cid):
    return set(fc._pending.get(uuid.UUID(str(cid)), set()))


def source(web, key):
    return next(s for s in web.get("/api/site/health").json()["sources"] if s["key"] == key)


# ---- постановка по событиям кабинета ---------------------------------------------------------------------------


def test_new_counter_schedules_metrika_once_same_counter_does_not(web, db, gw, yapi, spy):  # noqa: F811
    sign_in(web)
    cid = client_of(web)
    attach(db, cid)
    assert put_site(web).status_code == 200  # сайт без счетчика: собирать нечего
    assert spy.jobs == [] and queued(cid) == set()
    assert put_site(web, counter=11).status_code == 200
    assert len(spy.jobs) == 1 and queued(cid) == {"metrika"}
    spy.jobs.clear()
    fc._pending.clear()
    assert put_site(web, counter=11).status_code == 200  # тот же счетчик: повторного сбора нет
    assert spy.jobs == [] and queued(cid) == set()
    assert put_site(web, counter=13).status_code == 200  # другой счетчик (зеркало): новый объект, сбор
    assert queued(cid) == {"metrika"}


def test_refused_counter_schedules_nothing(web, db, gw, yapi, spy):  # noqa: F811
    sign_in(web)
    attach(db, client_of(web))
    assert put_site(web, counter=12).status_code == 422  # счетчик другого сайта: ничего не сохранено и не собирается
    assert spy.jobs == []


def test_switch_off_schedules_nothing(web, db, gw, yapi, spy, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ECHO_FIRST_COLLECT", "off")
    sign_in(web)
    attach(db, client_of(web))
    assert put_site(web, counter=11).status_code == 200
    assert spy.jobs == []


def test_google_choice_schedules_google_only_on_change(genv, web, db, gw, gapi, spy):  # noqa: F811
    sign_in(web)
    assert put_site(web).status_code == 200
    cid = client_of(web)
    attach(db, cid, google=True)
    assert put_google(web, {"gsc_site_url": "sc-domain:example.ru"}).status_code == 200
    assert queued(cid) == {"google"} and len(spy.jobs) == 1
    fc._pending.clear()
    assert put_google(web, {"gsc_site_url": "sc-domain:example.ru"}).status_code == 200  # тот же выбор
    assert queued(cid) == set()
    assert put_google(web, {"gsc_site_url": ""}).status_code == 200  # снятие выбора: собирать нечего
    assert queued(cid) == set()


def test_yandex_connect_schedules_yandex_sources(web, db, gw, spy):
    sign_in(web)
    cid = client_of(web)
    url = connect_start(web)
    r = web.get("/auth/yandex/callback", params={"code": "c2", "state": state_of(url)})
    assert "connected=1" in r.headers["location"]
    assert queued(cid) == {"metrika", "webmaster"}


def test_yandex_connect_refused_schedules_nothing(web, db, gw, spy):
    sign_in(web)
    url = connect_start(web)
    r = web.get("/auth/yandex/callback", params={"error": "access_denied", "state": state_of(url)})
    assert "connect_error=denied" in r.headers["location"]
    assert spy.jobs == []


def test_google_connect_schedules_google(genv, web, db, gw, ggw, spy):  # noqa: F811
    sign_in(web)
    cid = client_of(web)
    r = google_connect(web)
    assert "connect_error" not in r.headers["location"]
    assert queued(cid) == {"google"}


def test_second_schedule_while_waiting_merges_sources(on):
    spy, cid = Spy(), uuid.uuid4()
    assert fc.schedule(cid, ("metrika",), spy)
    assert fc.schedule(cid, ("google", "nonsense"), spy)
    assert len(spy.jobs) == 1 and fc._pending[cid] == {"metrika", "google"}
    assert fc.collecting_keys(cid) == frozenset({"goals", *sh.GOOGLE_KEYS})
    assert fc.collecting_keys(uuid.uuid4()) == frozenset()  # другой клиент ничего не видит


def test_queue_limit_and_broken_runner_do_not_raise(on, monkeypatch):
    monkeypatch.setattr(fc, "MAX_PENDING", 2)
    spy = Spy()
    assert fc.schedule(uuid.uuid4(), ("metrika",), spy) and fc.schedule(uuid.uuid4(), ("metrika",), spy)
    assert not fc.schedule(uuid.uuid4(), ("metrika",), spy)  # очередь полна: ждет суточного прогона

    class Broken:
        def submit(self, fn):
            raise RuntimeError("cannot schedule new futures after shutdown")

    fc._pending.clear()
    cid = uuid.uuid4()
    assert not fc.schedule(cid, ("metrika",), Broken())
    assert cid not in fc._pending  # не повис «собираем» навсегда
    fc.safely(cid, ("metrika",), Broken())  # маршрутам не бросает


# ---- задание: те же сборщики, кабинет видит «собираем», потом числа ---------------------------------------------


def test_job_collects_metrika_and_cabinet_shows_pending_then_numbers(web, db, gw, yapi, spy):  # noqa: F811
    sign_in(web)
    cid = client_of(web)
    attach(db, cid)
    world = World()
    world.add(11, "SECRET-ACCESS-TOKEN-123", visits=320, human=300)
    deps = Deps(gw, world.api())
    app.dependency_overrides[fc.get_deps] = lambda: deps
    assert put_site(web, counter=11).status_code == 200
    goals = source(web, "goals")
    assert goals["status"] == "pending" and goals["reason"] == "first_collect" and goals["items"] == []
    days = web.get("/api/site/health/periods", params={"source": "goals", "period": "28"}).json()
    assert (days["status"], days["reason"]) == ("pending", "first_collect")
    other = Client(name="Другой", slug="o-" + uuid.uuid4().hex[:6])  # изоляция: у другого клиента «собираем» нет
    db.add(other)
    db.flush()
    db.add(Site(client_id=other.id, url="https://example.ru", engine="wordpress", metrika_counter_id=11))
    db.commit()
    theirs = next(s for s in sh.build(db, other.id)["sources"] if s["key"] == "goals")
    assert theirs["status"] != "pending" and theirs.get("reason") != "first_collect"
    assert source(web, "indexing")["reason"] != "first_collect"  # Вебмастер в задании не стоит
    spy.run()
    goals = source(web, "goals")
    assert goals["status"] == "ok" and {i["key"]: i["value"] for i in goals["items"]}["visits_no_robots"] == 300
    assert fc.collecting_keys(uuid.UUID(cid)) == frozenset()  # задание закончилось: «собираем» снято
    assert deps.made == Counter(yandex=1)  # Google не запрашивался: его в задании нет
    days = web.get("/api/site/health/periods", params={"source": "goals", "period": "28"}).json()
    assert days["reason"] != "first_collect"


def test_recent_success_of_the_same_object_is_not_collected_again(db, gw, on):
    world = World()
    world.add(111, "TOKEN-A", visits=10)
    from test_metrika_collect import make_client

    cid = make_client(db)
    deps = Deps(gw, world.api())
    first = fc.run_client(cid, {"metrika"}, deps)
    assert first["metrika_ok"] == 1
    calls = len(world.calls)
    again = fc.run_client(cid, {"metrika"}, deps)
    assert again["metrika_recent"] == 1 and "metrika_ok" not in again
    assert all("/stat/v1/data" not in c[1] or "dimensions" in c[2] for c in world.calls[calls:])  # итоги не читались
    db.execute(SiteMetric.__table__.update().where(SiteMetric.client_id == cid)
               .values(attempted_at=now() - fc.RECENT_OK - timedelta(minutes=1)))
    db.commit()
    assert fc.run_client(cid, {"metrika"}, deps)["metrika_ok"] == 1  # давно: снова собирается
    db.execute(SiteMetric.__table__.update().where(SiteMetric.client_id == cid)
               .values(status="error", error="forbidden", attempted_at=now()))
    db.commit()
    assert fc.run_client(cid, {"metrika"}, deps)["metrika_ok"] == 1  # недавний сбой не мешает: права могли выдать


def test_webmaster_job_reads_numbers_without_sitemap(web, db, gw, on):
    sign_in(web)
    conn = db.scalar(select(Connection))
    cid = conn.client_id
    db.add(Site(client_id=cid, url=SITE, engine="wordpress", webmaster_host_id=HOST))  # права еще не проверены
    db.commit()
    published(db, cid, "a", now().date() - timedelta(days=1))
    api = FakeWm()
    counts = fc.run_client(cid, {"webmaster"}, Deps(gw, api))
    assert counts["webmaster_rights_verified"] == 1 and counts["webmaster_sitemap_later"] == 1
    assert counts["webmaster_recrawl_later"] == 1 and "recrawl" not in api.names()  # и страниц сайта не читает
    db.expire_all()
    for key in ("indexing", "search", "diagnostics"):
        assert db.get(SiteMetric, (cid, key)).status == "ok", key
    assert not any(c[0] in ("submit", "sitemaps") for c in api.calls)  # карта сайта суточному сбору


def test_service_hold_and_missing_google_keys(db, gw, on, monkeypatch):
    from test_metrika_collect import make_client

    cid = make_client(db)
    deps = Deps(gw, World().api(), google=None)
    counts = fc.run_client(cid, {"google"}, deps)
    assert counts["google_not_configured"] == 1 and deps.made["yandex"] == 0
    monkeypatch.setattr(fc.service_hold, "held_in", lambda factory, client_id, level: True)
    assert fc.run_client(cid, {"metrika"}, deps) == Counter(service_hold=1)


def test_job_survives_collector_crash_and_clears_state(db, gw, on, monkeypatch):
    from test_metrika_collect import make_client

    cid = make_client(db)

    def boom(*a, **kw):
        raise RuntimeError("TOKEN-A in message")

    monkeypatch.setattr(fc.metrika_collect, "collect_client", boom)
    spy = Spy()
    assert fc.schedule(cid, ("metrika",), spy, Deps(gw, World().api()))
    assert "goals" in fc.collecting_keys(cid)
    spy.run()
    assert fc.collecting_keys(cid) == frozenset()


def test_key_off_stops_the_job(db, gw, on, monkeypatch):
    from test_metrika_collect import make_client

    cid = make_client(db)

    def no_key(*a, **kw):
        raise fc.crypto.KeyUnavailable()

    monkeypatch.setattr(fc.metrika_collect, "collect_client", no_key)
    counts = fc.run_client(cid, {"metrika", "webmaster"}, Deps(gw, FakeWm()))
    assert counts["key_unavailable"] == 1 and not any(k.startswith("webmaster") for k in counts)


def test_job_limit_stops_new_sources(db, gw, on):
    from test_metrika_collect import make_client

    cid = make_client(db)
    ticks = iter([0.0] + [fc.JOB_LIMIT + 1.0] * 50)
    counts = fc.run_client(cid, {"metrika", "webmaster"}, Deps(gw, World().api()), clock=lambda: next(ticks))
    assert counts["metrika_not_started"] == 1 and counts["webmaster_not_started"] == 1
    assert counts["days_not_started"] == 1


# ---- Вебмастер: добавление, проверка и подтверждение прав ставят сбор только при подтвержденном сайте -------------


@pytest.fixture
def wmfake(web):
    from test_webmaster import FakeWebmaster

    from echo_api.yandex_api import get_api

    f = FakeWebmaster()
    app.dependency_overrides[get_api] = lambda: f
    return f


def test_webmaster_add_check_verify_schedule_only_when_verified(web, db, gw, spy, wmfake):
    from test_webmaster import ready, reset_limit

    from echo_api.yandex_api import ApiError

    ready(web)
    cid = client_of(web)
    assert web.post("/api/site/webmaster/add", headers=H).status_code == 200  # сайт не подтвержден: сбора нет
    assert queued(cid) == set()
    reset_limit(db)
    assert web.post("/api/site/webmaster/check", headers=H).json()["read"] is None
    assert queued(cid) == set()
    reset_limit(db)
    wmfake.state = {"state": "VERIFIED", "uin": None, "method": "META_TAG", "fail_reason": None, "checked_at": None}
    wmfake.error["summary"] = ApiError("forbidden", detail="access_forbidden")
    assert web.post("/api/site/webmaster/check", headers=H).json()["read"] == "refused"  # отказ: сбора нет
    assert queued(cid) == set()
    reset_limit(db)
    wmfake.error["summary"] = ApiError("not_loaded")
    assert web.post("/api/site/webmaster/check", headers=H).json()["read"] == "pending"  # это не отказ: сбор ставится
    assert queued(cid) == {"webmaster"}
    fc._pending.clear()
    reset_limit(db)
    # сбор только что прошел, данных все нет: повторное нажатие нового не ставит, а старый или отказной сбор ставит
    host = db.scalar(select(Site.webmaster_host_id).where(Site.client_id == cid))

    def again(codes, age=timedelta(0)):
        for source, code in zip(fc.KEYS["webmaster"], codes, strict=True):
            db.execute(SiteMetric.__table__.delete().where(SiteMetric.client_id == cid, SiteMetric.source == source))
            db.add(SiteMetric(client_id=cid, source=source, subject=host, status="error", error=code,
                              fetched_at=now() - age, attempted_at=now() - age))
        db.commit()
        reset_limit(db)
        assert web.post("/api/site/webmaster/check", headers=H).json()["read"] == "pending"
        out = queued(cid)
        fc._pending.clear()
        return out

    assert again(["wm_not_loaded", "wm_not_indexed", "wm_not_loaded"]) == set()
    assert again(["wm_not_loaded"] * 3, fc.RECENT_OK + timedelta(minutes=1)) == {"webmaster"}
    assert again(["forbidden"] * 3) == {"webmaster"}
    again(["wm_not_loaded"] * 3)
    reset_limit(db)
    wmfake.error["summary"] = ApiError("unavailable")
    assert web.post("/api/site/webmaster/check", headers=H).json()["read"] == "unknown"
    assert queued(cid) == set()
    reset_limit(db)
    wmfake.error.clear()  # данные появились: сбор ставится, хотя ожидание записано только что
    assert web.post("/api/site/webmaster/check", headers=H).json()["read"] == "ok"
    assert queued(cid) == {"webmaster"}
    fc._pending.clear()
    reset_limit(db)
    assert web.post("/api/site/webmaster/verify", json={"method": "META_TAG"}, headers=H).status_code == 200
    assert queued(cid) == {"webmaster"}
    fc._pending.clear()
    reset_limit(db)
    assert web.post("/api/site/webmaster/add", headers=H).status_code == 200  # уже подтвержден в аккаунте клиента
    assert queued(cid) == {"webmaster"}


def test_check_repeated_with_failing_diagnostics_gives_one_webmaster_run(web, db, gw, spy, wmfake, monkeypatch):
    """#844: стабильно падающий показатель не должен превращать каждое «Проверить права» в полный прогон."""
    from test_webmaster import ready, reset_limit

    from echo_api.yandex_api import ApiError

    monkeypatch.setenv("ECHO_WM_QUERIES", "1")
    ready(web)
    cid = client_of(web)
    assert web.post("/api/site/webmaster/add", headers=H).status_code == 200
    wmfake.state = {"state": "VERIFIED", "uin": None, "method": "META_TAG", "fail_reason": None, "checked_at": None}
    api = FullWm()
    api.fail["diagnostics"] = ApiError("forbidden")
    app.dependency_overrides[fc.get_deps] = lambda: Deps(gw, api)

    def press():
        reset_limit(db)
        assert web.post("/api/site/webmaster/check", headers=H).json()["read"] == "ok"

    press()
    assert queued(cid) == {"webmaster"}
    press()  # задание еще ждет
    spy.run()
    seen = Counter(c[0] for c in api.calls)
    assert seen["diagnostics"] >= 1 and seen["popular"] >= 1
    press()
    press()
    assert spy.jobs == []
    assert Counter(c[0] for c in api.calls) == seen
    # прошло больше RECENT_OK: сбор снова ставится, но популярные запросы держат свою паузу
    db.execute(SiteMetric.__table__.update().where(SiteMetric.client_id == cid)
               .values(attempted_at=now() - fc.RECENT_OK - timedelta(minutes=1)))
    db.commit()
    press()
    spy.run()
    again = Counter(c[0] for c in api.calls)
    assert again["diagnostics"] > seen["diagnostics"] and again["popular"] == seen["popular"]
    # свежая попытка по другому сайту Вебмастера не в счет
    db.execute(SiteMetric.__table__.update().where(SiteMetric.client_id == cid).values(subject="other"))
    db.commit()
    press()
    assert queued(cid) == {"webmaster"}
    # задание уже идет, а строки сводки еще нет: повторное нажатие второго не ставит
    fc._pending.clear()
    spy.jobs.clear()
    db.execute(SiteMetric.__table__.delete().where(SiteMetric.client_id == cid))
    db.commit()
    fc._running[uuid.UUID(str(cid))] = {"webmaster"}
    press()
    assert queued(cid) == set() and spy.jobs == []


@pytest.mark.parametrize(("codes", "age", "queued_now"), [
    (("wm_not_loaded", "forbidden", None), timedelta(0), False),  # диагностика стабильно падает, данных еще нет
    (("yandex_unavailable",) * 3, timedelta(0), True),  # разовый сбой связи: кнопка прочитала, значит прошло
    (("rate_limited",) * 3, timedelta(0), True),
    (("timeout", "timeout", "timeout"), timedelta(0), False),
])
def test_check_pending_counts_only_what_has_not_changed(web, db, gw, spy, wmfake, codes, age, queued_now):
    from test_webmaster import ready, reset_limit

    from echo_api.yandex_api import ApiError

    ready(web)
    cid = client_of(web)
    web.post("/api/site/webmaster/add", headers=H)
    wmfake.state = {"state": "VERIFIED", "uin": None, "method": "META_TAG", "fail_reason": None, "checked_at": None}
    wmfake.error["summary"] = ApiError("not_loaded")
    host = db.scalar(select(Site.webmaster_host_id).where(Site.client_id == cid))
    for source, code in zip(fc.KEYS["webmaster"], codes, strict=True):
        if code:  # поиск с пустым ответом строки не пишет
            db.add(SiteMetric(client_id=cid, source=source, subject=host, status="error", error=code,
                              fetched_at=now() - age, attempted_at=now() - age))
    db.commit()
    reset_limit(db)
    assert web.post("/api/site/webmaster/check", headers=H).json()["read"] == "pending"
    assert (queued(cid) == {"webmaster"}) is queued_now


def test_job_repeats_failed_expensive_reads_but_not_successful_ones(web, db, gw, on, monkeypatch):
    monkeypatch.setenv("ECHO_WM_QUERIES", "1")
    monkeypatch.setenv("ECHO_YANDEX_ARTICLE_SEARCH", "on")
    monkeypatch.setenv("ECHO_WM_DETAILS", "on")
    sign_in(web)
    cid = db.scalar(select(Connection)).client_id
    db.add(Site(client_id=cid, url=SITE, engine="wordpress", webmaster_host_id=HOST))
    db.commit()
    from test_metrika_collect import make_client
    other = make_client(db, n=2, token="TOKEN-B")
    for kind in ("events", "links_samples", "links_history"):  # чужой сбой паузу этого клиента не снимает
        db.add(WmSnapshot(client_id=other, kind=kind, host_id=HOST, status="error", error="forbidden",
                          attempted_at=now()))
    db.commit()
    api = FullWm()

    def job():
        db.execute(SiteMetric.__table__.delete().where(SiteMetric.client_id == cid))
        db.commit()
        api.calls.clear()
        fc.run_client(cid, {"webmaster"}, Deps(gw, api))
        return Counter(c[0] for c in api.calls)

    first = job()
    second = job()
    assert first["popular"] >= 1 and second["popular"] == 0  # удачное чтение держит паузу
    assert first["events"] >= 1 and second["events"] == 0
    expensive = {name for name in first if first[name] and not second[name]}
    assert len(expensive) >= 3, (first, second)  # запросы, подробности и поиск по адресам статей
    for table in (WmQuery, WmSnapshot):
        db.execute(table.__table__.update().where(table.client_id == cid).values(status="error", error="forbidden"))
    db.commit()
    third = job()
    assert third["popular"] >= 1
    assert all(third[name] for name in ("popular", "events", "links_samples", "links_history")), third
    assert "qa_urls" in expensive, expensive


def test_tried_looks_at_the_site_of_its_own_client(db, gw, on):
    from test_metrika_collect import make_client

    cids = [make_client(db, n=n, token="T%d" % n, webmaster_host_id="https:host%d.ru:443" % n) for n in (1, 2)]
    for n, cid in enumerate(cids, 1):
        db.add(SiteMetric(client_id=cid, source="indexing", subject=sh.subject_of("indexing", db.scalar(
            select(Site).where(Site.client_id == cid))), status="ok", data={}, fetched_at=now(), attempted_at=now()))
    db.commit()
    assert all(fc.tried(db, cid, "ok") for cid in cids)


def test_check_during_the_rest_of_a_refused_job_queues_a_new_one(web, db, gw, spy, wmfake, monkeypatch):
    """Шаг Вебмастера уже получил отказ, задание еще читает числа по дням, клиент подтвердил права и нажал кнопку."""
    from test_webmaster import ready, reset_limit

    ready(web)
    cid = client_of(web)
    web.post("/api/site/webmaster/add", headers=H)
    api = FakeWm()
    api.verified = False
    app.dependency_overrides[fc.get_deps] = lambda: Deps(gw, api)
    fc.schedule(uuid.UUID(str(cid)), ("webmaster",), spy, Deps(gw, api))

    def days(*args, **kwargs):
        api.verified = True
        wmfake.state = {"state": "VERIFIED", "uin": None, "method": "META_TAG", "fail_reason": None, "checked_at": None}
        reset_limit(db)
        assert web.post("/api/site/webmaster/check", headers=H).json()["read"] == "ok"
        return Counter()

    monkeypatch.setattr(fc.metric_days, "collect_client", days)
    spy.run()
    assert queued(cid) == {"webmaster"}
    monkeypatch.setattr(fc.metric_days, "collect_client", lambda *args, **kwargs: Counter())
    spy.run()
    db.expire_all()
    for key in fc.KEYS["webmaster"]:
        assert db.get(SiteMetric, (uuid.UUID(str(cid)), key)).status == "ok", key
