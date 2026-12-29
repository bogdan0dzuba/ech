"""Предел Метрики на аккаунт и перезапуск базы посреди сбора (Issue #1777): очередь клиентов не сгорает."""
import importlib
import logging
import threading
import time
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from test_metrika_collect import World, make_client, row
from test_yandex_numbers_daily import _patch_entry

from echo_api import account_limit as al
from echo_api import article_contribution as ac
from echo_api import (
    article_days,
    article_reading,
    collect_run,
    database,
    metrika_collect,
    pagespeed_collect,
    repo_reach,
    token_health,
    webmaster_collect,
)
from echo_api.collect_run import each_client, run_lock, wait_db
from echo_api.database import lost_connection, session_factory
from echo_api.models import Connection
from echo_api.yandex_api import METRIKA_COUNTER, METRIKA_STAT, ApiError

log = logging.getLogger("echo_api.test_account_limit")
REPORT = METRIKA_STAT + "?ids=1"


class Clock:
    def __init__(self):
        self.at = 1000.0

    def monotonic(self):
        return self.at

    def sleep(self, seconds):
        self.at += seconds


@pytest.fixture
def clock(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(collect_run, "time", clock)
    monkeypatch.setattr(al, "time", clock)
    return clock


class Metrika:
    """Метрика с пределом отчетов на аккаунт (он же токен): window за 5 минут, day за весь запуск."""

    def __init__(self, clock, window=4, day=10**6, retry_after=None):
        self.clock, self.window, self.day, self.retry_after = clock, window, day, retry_after
        self.taken, self.refused, self.other = {}, 0, 0

    def __call__(self, method, url, headers, body=None):
        if not url.startswith(METRIKA_STAT):
            self.other += 1
            return 200, {}
        taken = self.taken.setdefault(headers["Authorization"], [])
        if len(taken) >= self.day or sum(self.clock.at - t < 300 for t in taken) >= self.window:
            self.refused += 1
            raise ApiError("rate_limited", self.retry_after)
        taken.append(self.clock.at)
        return 200, {}


ONE = dict.fromkeys(range(1, 6), "a")  # пять клиентов агентства на одном аккаунте


def passing(clock, metrika, ids, accounts=ONE, reports=2, seconds=8 * 3600, only_metrika=True):
    """Проход: у клиента reports отчетов. Возвращает (порядок попыток, кто собран, итог, пределы)."""
    limits = al.AccountLimits(accounts)
    api = al.AccountApi(limits, request=metrika)
    tried, done, counts = [], [], Counter()

    def collect(client_id):
        tried.append(client_id)
        clock.sleep(1)
        counts["google"] += 1
        try:
            for n in range(reports):
                api._metrika_read(str(accounts.get(client_id, client_id)), REPORT + str(n))
        except ApiError as e:
            counts[e.code] += 1
            return
        done.append(client_id)
        counts["ok"] += 1

    each_client(ids, clock.at + seconds, counts, collect, log, "упал", yandex=(None, api), only_metrika=only_metrika)
    return tried, done, counts, limits


def test_pause_holds_the_account_and_nobody_else(clock):
    """Отказ третьему: четвертого и пятого не спрашиваем, чужой аккаунт идет сразу, после паузы собраны все."""
    metrika = Metrika(clock)
    tried, done, counts, limits = passing(clock, metrika, [1, 2, 3, 4, 5, 9])
    assert tried == [1, 2, 3, 9, 3, 4, 5, 5] and done == [1, 2, 9, 3, 4, 5]
    assert metrika.refused == 2  # по одному отказу на окно, а не по одному на клиента
    assert counts == Counter(ok=6, google=6, account_wait_seconds=counts["account_wait_seconds"])  # повтор не двоится
    assert 590 <= counts["account_wait_seconds"] <= 660 and limits.spent() == (0, 0)


@pytest.mark.parametrize("only_metrika", [True, False])
def test_spent_account_leaves_the_rest_for_tomorrow_without_requests(clock, only_metrika):
    """Суточный предел: полчаса редких проб, потом ни одного запроса. Сборщик одной Метрики остальных не трогает,
    а у кого есть и другие источники, собирает их."""
    metrika = Metrika(clock, day=2)
    tried, done, counts, limits = passing(clock, metrika, [1, 2, 3, 4, 5, 9], only_metrika=only_metrika)
    assert done == [1, 9] and limits.spent() == (1, 5)
    assert counts["account_limit"] == 4 and counts["not_collected"] == 0
    assert metrika.refused <= al.GIVE_UP / al.PAUSE + 1
    assert counts["account_wait_seconds"] <= al.GIVE_UP + 60
    if not only_metrika:
        assert set(tried) == {1, 2, 3, 4, 5, 9} and counts["google"] == 6
    before = metrika.refused
    api = al.AccountApi(limits, request=metrika)
    api.begin(5)
    with pytest.raises(ApiError) as e:
        api._metrika_read("a", REPORT)
    assert e.value.code == "rate_limited" and api.limited and metrika.refused == before


def test_answers_about_the_counter_do_not_make_a_spent_account_look_alive(clock):
    """Счетчик и цели идут своим пределом: их ответ между отказами отчетов не продлевает пробы до конца срока."""
    limits = al.AccountLimits(ONE)
    api = al.AccountApi(limits, request=Metrika(clock, day=0))
    for n in range(7):
        api.begin(1)
        api._metrika_read("a", METRIKA_COUNTER % 1)
        with pytest.raises(ApiError):
            api._metrika_read("a", REPORT)
        assert (limits.left(2) == al.SPENT) is (n == 6)
        clock.sleep(al.PAUSE)


def test_named_time_is_kept_and_a_long_one_ends_the_day(clock):
    limits = al.AccountLimits(ONE)
    limits.refused(1, 700)
    assert limits.left(2) == 700 and limits.left(9) == 0
    limits.refused(2, 5)  # ответ на запрос соседней полосы, начатый раньше: пауза не короче
    limits.answered(3)
    assert limits.left(1) == 700
    clock.sleep(701)
    limits.refused(1, 5)
    assert limits.left(1) == al.MIN_PAUSE
    clock.sleep(61)
    limits.answered(1)
    clock.sleep(al.GIVE_UP)
    limits.refused(1, None)  # между отказами отчеты шли: счет времени заново
    assert limits.left(1) == al.PAUSE and limits.spent() == (0, 0)
    limits.refused(1, 86400)
    assert limits.left(1) == al.SPENT and limits.spent() == (1, 5)
    limits.refused(9, 86400)  # подключили посреди запуска: номера аккаунта еще нет
    assert limits.spent() == (2, 6)


def test_late_answer_from_another_lane_does_not_restart_the_count(clock):
    """Отчет, начатый до отказа, пришел во время паузы: полчаса без отчетов считаются от первого отказа."""
    limits = al.AccountLimits(ONE)
    limits.refused(1, None)
    clock.sleep(5)
    limits.answered(2)
    clock.sleep(al.GIVE_UP - 5)
    limits.refused(3, None)
    assert limits.left(1) == al.SPENT


@pytest.mark.parametrize("only_metrika", [True, False])
def test_pause_longer_than_the_deadline_is_not_waited_for(clock, only_metrika):
    tried, done, counts, limits = passing(clock, Metrika(clock), [1, 2, 3, 4, 5], seconds=120,
                                          only_metrika=only_metrika)
    assert done == [1, 2] and clock.at < 1010 and limits.spent() == (0, 0)
    if only_metrika:
        assert tried == [1, 2, 3] and counts["not_collected"] == 2 and counts["account_limit"] == 1
    else:
        assert tried == [1, 2, 3, 4, 5] and counts["account_limit"] == 3 and counts["not_collected"] == 0


def test_client_too_big_for_one_window_does_not_stop_the_others(clock):
    """Клиенту нужно больше отчетов, чем дает окно: два раза отказ, и очередь идет дальше."""
    limits = al.AccountLimits(ONE)
    metrika = Metrika(clock)
    api = al.AccountApi(limits, request=metrika)
    tried, counts = [], Counter()

    def collect(client_id):
        tried.append(client_id)
        try:
            for n in range(9 if client_id == 1 else 1):
                api._metrika_read("a", REPORT + str(n))
        except ApiError:
            return
        counts["ok"] += 1

    each_client([1, 2, 3], clock.at + 8 * 3600, counts, collect, log, "упал", yandex=(None, api))
    assert tried == [1, 1, 2, 3] and counts["ok"] == 2 and counts["account_limit"] == 1


def test_repeat_asks_only_for_what_is_missing(clock):
    """Полученное до отказа повтор не спрашивает: предел тратится на недостающее. Чужому клиенту ответы не отдаются."""
    limits, asked = al.AccountLimits(ONE), []
    metrika = Metrika(clock)
    api = al.AccountApi(limits, request=lambda m, url, h, body=None: asked.append((api.client_id, url)) or metrika(
        m, url, h))
    counts = Counter()

    def collect(client_id):
        for n in range(3):
            try:
                api._metrika_read("a", REPORT + str(n))
            except ApiError as e:
                counts[e.code] += 1
                return
        counts["ok"] += 1

    each_client([1, 2], clock.at + 3600, counts, collect, log, "упал", yandex=(None, api))
    assert asked == [(1, REPORT + "0"), (1, REPORT + "1"), (1, REPORT + "2"), (2, REPORT + "0"), (2, REPORT + "1"),
                     (2, REPORT + "1"), (2, REPORT + "2")]
    assert counts["ok"] == 2 and not counts["rate_limited"]
    api.begin(2)  # следующий проход читает заново
    clock.sleep(301)
    api._metrika_read("a", REPORT + "0")
    assert len(asked) == 8


def test_new_refusal_on_the_repeat_does_not_spoil_recorded_numbers(db, gw, monkeypatch):
    """Настоящий сборщик: итоги записаны, отказ на разрезах; на повторе Метрика отказывает уже во всем. Итоги клиента
    остаются удачными, а не превращаются в сбой."""
    world, stats = World(), []
    cid = make_client(db, 1, "TOKEN-1", 101)
    world.add(101, "TOKEN-1", visits=5)

    def request(method, url, headers, body=None):
        if url.startswith(METRIKA_STAT):
            stats.append(url)
            if len(stats) > 2:  # итог и итог без роботов прошли
                raise ApiError("rate_limited", None)
        return world.request(method, url, headers, body)

    monkeypatch.setattr(collect_run, "time", SimpleNamespace(monotonic=time.monotonic, sleep=lambda s: None))
    monkeypatch.setattr(al, "PAUSE", 0.01)
    counts = metrika_collect.run(session_factory(), gw, al.AccountApi(al.AccountLimits(), request=request))
    state = row(db, cid)
    assert (state.status, state.error, state.data["visits"]) == ("ok", None, 5)
    assert counts["sources_rate_limited"] == 1 and counts["account_limit"] == 1 and not counts["rate_limited"]
    assert len(set(stats)) == len(stats) - 1  # второй раз спросили только то, в чем отказали


def twice(clock, first, second, seconds=3600, ids=(1,)):
    """Клиент 1 получает отказ Метрики на первой попытке; исходы попыток first и second."""
    limits, counts, tries = al.AccountLimits(ONE), Counter(), []
    api = al.AccountApi(limits, request=Metrika(clock, day=0))

    def collect(client_id):
        tries.append(client_id)
        if client_id != 1:
            clock.sleep(1000)
            counts["ok"] += 1
            return
        counts.update(first if tries.count(1) == 1 else second)
        if tries.count(1) == 1:
            with pytest.raises(ApiError):
                api._metrika_read("a", REPORT)

    each_client(list(ids), clock.at + seconds, counts, collect, log, "упал", yandex=(None, api))
    del counts["account_wait_seconds"]
    return counts, tries


def test_repeat_keeps_our_error_and_counts_a_source_once(clock):
    """Повтор читает только недостающее: сбой другого источника не исчезает из итога, удача не считается дважды."""
    counts, tries = twice(clock, {"error": 20, "google_ok": 2, "ok": 2, "days": 3, "error_rate_limited": 1},
                          {"google_last_failed": 1, "ok": 3, "days": 1})
    assert tries == [1, 1] and counts == Counter(error=20, google_ok=2, ok=3, days=3, google_last_failed=1)
    assert ac.failed(counts)


def test_client_waiting_for_the_repeat_is_counted_once_at_the_deadline(clock):
    """Срок вышел, пока клиент ждал паузу: он уже в итоге и недобором (это код сбоя) не становится."""
    counts, tries = twice(clock, {"rate_limited": 1}, {}, seconds=900, ids=(1, 9, 10))
    assert tries == [1, 9] and counts == Counter(rate_limited=1, account_limit=1, ok=1, not_collected=1)


def test_spent_account_does_not_hide_other_sources_left_unread(clock):
    """Срок вышел у сборщика, где Метрика не единственный источник: нетронутые клиенты это недобор, хоть аккаунт и
    исчерпан."""
    limits = al.AccountLimits(ONE)
    limits.refused(1, 86400)
    for only_metrika, left in ((False, Counter(not_collected=3)), (True, Counter(account_limit=2, not_collected=1))):
        counts = Counter()
        each_client([1, 2, 9], clock.at - 1, counts, None, log, "упал",
                    yandex=(None, al.AccountApi(limits, request=None)), only_metrika=only_metrika)
        assert counts == left


def test_accounts_are_read_from_active_yandex_connections(db):
    first, second, gone = (make_client(db, n, "TOKEN-%d" % n, 100 + n) for n in (1, 2, 3))
    db.query(Connection).filter(Connection.client_id.in_([first, second])).update({"provider_uid": "agency"})
    db.query(Connection).filter(Connection.client_id == gone).update({"provider_uid": "agency", "status": "revoked"})
    db.commit()
    limits = al.AccountLimits.load(session_factory())
    limits.refused(first, None)
    assert limits.left(second) > 0 and limits.left(gone) == 0


def test_metrika_run_keeps_the_queue_of_a_spent_account(db, gw):
    """Настоящий сборщик: после отказа остальные клиенты аккаунта без запросов и без отметки попытки, завтра первые."""
    world = World()
    ids = [make_client(db, n, "TOKEN-%d" % n, 100 + n) for n in range(4)]
    db.query(Connection).filter(Connection.client_id.in_(ids[:3])).update({"provider_uid": "agency"})
    db.commit()
    for n in range(4):
        world.add(100 + n, "TOKEN-%d" % n, visits=5)
        if n < 3:
            world.fail[(100 + n, "stat")] = ApiError("rate_limited", 86400)
    api = al.AccountApi(al.AccountLimits.load(session_factory()), request=world.request)
    counts = metrika_collect.run(session_factory(), gw, api)
    assert counts["ok"] == 1 and counts["rate_limited"] == 1 and counts["account_limit"] == 3
    states = [row(db, cid) for cid in ids]
    assert states[3].status == "ok" and sum(r is None for r in states[:3]) == 2
    asked = {call[0] for call in world.calls}
    assert len(asked) == 2 and "TOKEN-3" in asked
    untouched = {cid for cid, r in zip(ids, states, strict=True) if r is None}
    assert set(metrika_collect.due_clients(session_factory())[:2]) == untouched


@pytest.mark.parametrize("source,error,again", [("metrika", "rate_limited", True), ("metrika", "unavailable", False),
                                                ("metrika", "error", True), ("google_search", "error", True),
                                                ("google_search", "rate_limited", False)])
def test_refused_period_is_read_again_after_the_pause_not_in_six_hours(source, error, again):
    at = datetime(2026, 12, 29, 9, tzinfo=UTC)
    bad = SimpleNamespace(status="error", error=error, subject="1", attempted_at=at - timedelta(minutes=5),
                          fetched_at=None)
    day = date(2026, 12, 20)
    assert ac.due(bad, "1", [], day, day, None, at, source) is again
    assert article_days.due(bad, "1", [], None, at, source) is again
    if source == "metrika":
        assert article_reading.due(bad, "1", [], at) is again


def test_team_hears_once_that_the_account_is_spent(monkeypatch):
    sent = _patch_entry(monkeypatch)
    limits = al.AccountLimits({n: "agency" for n in range(7)})
    monkeypatch.setattr(al.AccountLimits, "load", lambda factory: limits)
    monkeypatch.setattr(token_health, "wait_db", lambda factory, stop_at: False)
    seen = []

    def run(factory, yandex=None, *a, **k):
        api = yandex if isinstance(yandex, al.AccountApi) else (yandex or (None, None))[1]
        seen.append(api.limits)
        limits.refused(1, 86400)
        return Counter(ok=1, account_limit=6)

    for name in ("metric_days", "fresh_numbers", "article_contribution", "article_reading", "post_results"):
        monkeypatch.setattr("echo_api.%s.run" % name, run)
    monkeypatch.setattr(metrika_collect, "run", lambda f, gateway, api, **k: run(f, api))
    webmaster = []
    monkeypatch.setattr("echo_api.webmaster_collect.run",
                        lambda f, gateway, api, **k: webmaster.append(hasattr(api, "limits")) or Counter())
    assert token_health.main() == 0  # предел Метрики не сбой службы
    assert len(seen) == 6 and all(one is limits for one in seen)  # пауза общая у всех полос
    assert webmaster == [False]  # у Вебмастера свой предел, паузы Метрики его не держат
    assert len(sent) == 1 and "Аккаунтов: 1, клиентов на них: 7" in sent[0]


# ---- перезапуск базы посреди сбора ----

def kill_own(db):
    db.execute(text("SELECT pg_terminate_backend(pg_backend_pid())"))


@pytest.mark.parametrize("swallowed", [True, False])
def test_client_caught_by_a_database_restart_is_taken_again(db, swallowed):
    """Соединение оборвалось на втором клиенте: он берется еще раз, сбой первой попытки в итог не идет."""
    factory, tried, counts = session_factory(), [], Counter()

    def collect(client_id):
        tried.append(client_id)
        try:
            with factory() as session:
                if tried == [1, 2]:
                    kill_own(session)
                session.execute(text("SELECT 1"))
        except OperationalError:
            if not swallowed:
                raise
            counts["error"] += 1
            return
        counts["ok"] += 1

    each_client([1, 2, 3], float("inf"), counts, collect, log, "упал (%(error)s)", factory=factory)
    assert tried == [1, 2, 2, 3] and counts == Counter(ok=3)


def test_deadline_before_the_repeat_keeps_the_failure(db):
    """База оборвалась на клиенте, и тут же вышел срок: сбой остается в итоге, предел аккаунта ни при чем."""
    factory, counts, stop_at = session_factory(), Counter(), time.monotonic() + 1

    def collect(client_id):
        time.sleep(1.1)
        with factory() as session:
            kill_own(session)

    each_client([1, 2], stop_at, counts, collect, log, "упал", factory=factory)
    assert counts == Counter(client_failed=1, not_collected=1)


def test_client_that_always_breaks_the_connection_is_repeated_once(db):
    factory, tried, counts = session_factory(), [], Counter()

    def collect(client_id):
        tried.append(client_id)
        with factory() as session:
            kill_own(session)

    each_client([1, 2], float("inf"), counts, collect, log, "упал (%(error)s)", factory=factory)
    assert tried == [1, 1, 2, 2] and counts == Counter(client_failed=2)


def test_message_to_people_is_not_repeated(db, monkeypatch):
    """Проверка репозитория пишет команде: после обрыва базы клиент не берется еще раз, иначе сообщений было бы два."""
    factory, tried = session_factory(), []

    def collect(client_id):
        tried.append(client_id)
        with factory() as session:
            kill_own(session)

    counts = Counter()
    each_client([1, 2], float("inf"), counts, collect, log, "упал", factory=factory, repeat=False)
    assert tried == [1, 2] and counts == Counter(client_failed=2)
    got = []
    monkeypatch.setattr(repo_reach, "each_client", lambda *a, **k: got.append(k))
    repo_reach.run_all(float("inf"))
    assert got[0]["repeat"] is False and got[0]["factory"] is not None


class Down:
    """База не отвечает до момента up."""

    def __init__(self, clock, up):
        self.clock, self.up, self.kw = clock, up, {"bind": self}

    def connect(self):
        if self.clock.at < self.up:
            raise OperationalError("SELECT 1", {}, Exception("starting up"))
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, query):
        pass


def test_queue_waits_for_the_database(clock):
    tried, counts = [], Counter()
    each_client([1, 2], float("inf"), counts, tried.append, log, "упал", factory=Down(clock, clock.at + 60))
    assert tried == [1, 2] and not counts and 1060 <= clock.at <= 1060 + collect_run.DB_POLL
    assert wait_db(Down(clock, 0), float("inf")) is False


def test_long_outage_ends_the_run_and_burns_nobody(clock):
    tried = []
    with pytest.raises(OperationalError):
        each_client([1, 2], float("inf"), Counter(), tried.append, log, "упал", factory=Down(clock, float("inf")))
    assert tried == [] and clock.at <= 1000 + collect_run.DB_WAIT
    with pytest.raises(OperationalError):  # и не дольше срока сборщика
        wait_db(Down(clock, float("inf")), clock.at + 12)
    assert clock.at <= 1012 + collect_run.DB_WAIT


def test_run_lock_survives_a_lost_connection(db):
    """Замок пропал вместе с соединением: собранное не теряется, следующий запуск замок берет."""
    factory = session_factory()
    with run_lock(factory, 1777) as got:
        assert got
        db.execute(text("SELECT pg_terminate_backend(pid) FROM pg_locks WHERE locktype = 'advisory' "
                        "AND objid = 1777"))
        db.commit()
    with run_lock(factory, 1777) as again:
        assert again


def test_loss_is_seen_only_by_its_own_thread(db):
    factory = session_factory()
    lost_connection()
    with pytest.raises(OperationalError), factory() as session:
        kill_own(session)
    seen = []
    thread = threading.Thread(target=lambda: seen.append(lost_connection()))
    thread.start()
    thread.join()
    assert seen == [False] and lost_connection() and not lost_connection()


def test_refused_connection_is_a_loss_and_a_replaced_one_is_not(db, monkeypatch):
    lost_connection()
    with monkeypatch.context() as patch:
        patch.setenv("DATABASE_URL", "postgresql+psycopg://echo@127.0.0.1:1/echo")
        with pytest.raises(OperationalError):
            database.get_engine().connect()
    assert lost_connection()
    engine = database.get_engine()
    with engine.connect() as conn:
        pid = conn.scalar(text("SELECT pg_backend_pid()"))
    db.execute(text("SELECT pg_terminate_backend(:pid)"), {"pid": pid})
    db.commit()
    with engine.connect() as conn:  # пул заметил обрыв сам и взял новое: работа не пострадала
        assert conn.scalar(text("SELECT pg_backend_pid()")) != pid
    engine.dispose()
    assert not lost_connection()


@pytest.mark.parametrize("name,given,only_metrika", [
    ("metrika_collect", 2, True), ("article_reading", 1, True), ("webmaster_collect", 2, False),
    ("metric_days", 0, False), ("fresh_numbers", 0, False), ("article_contribution", 0, False),
    ("post_results", 0, False), ("google_metrics", 2, False), ("article_results", 2, False), ("page_watch", 2, False),
    ("page_check", 0, False)])
def test_every_collector_survives_a_restart(db, monkeypatch, name, given, only_metrika):
    """Сборщик отдает проходу базу; клиентов без запросов на завтра оставляют только те, кому кроме Метрики читать
    нечего."""
    module, got = importlib.import_module("echo_api." + name), []
    monkeypatch.setattr("echo_api.google_oauth.configured", lambda: True)
    monkeypatch.setenv("ECHO_FRESH_NUMBERS", "on")
    monkeypatch.setattr(module, "each_client", lambda *a, **k: got.append(k))
    factory = session_factory()
    module.run(factory, *[None] * given)
    assert got[0]["factory"] is factory and got[0].get("only_metrika", False) is only_metrika


def test_speed_and_lanes_wait_for_the_database_too(db, monkeypatch):
    waited = []
    monkeypatch.setattr(pagespeed_collect, "wait_db", lambda factory, stop_at: waited.append("speed"))
    monkeypatch.setattr(pagespeed_collect, "eligible", lambda *a: [1, 2])
    monkeypatch.setattr(pagespeed_collect, "collect_one", lambda *a: waited.append("client") or {})
    pagespeed_collect.run(session_factory(), object(), workers=1)
    assert waited == ["speed", "client"] * 2
    waited.clear()

    def gone(factory, stop_at):
        waited.append((factory, stop_at))
        raise OperationalError("SELECT 1", {}, Exception("down"))

    monkeypatch.setattr(token_health, "wait_db", gone)
    end = token_health.time.monotonic() + 60
    assert not token_health._lane([lambda until: waited.append("step")], [], end, lambda: "factory")
    assert waited == [("factory", end), "step"]  # не дождались: шаг идет и сам сообщает о сбое


def test_accounts_and_token_checks_wait_for_the_database(db, monkeypatch):
    """База перезапускается в самом начале запуска: номера аккаунтов все равно прочитаны, подключения проверены."""
    client = make_client(db, 1, "TOKEN-1", 101)
    db.query(Connection).filter(Connection.client_id == client).update({"provider_uid": "agency"})
    db.commit()
    events = []
    monkeypatch.setattr(token_health, "wait_db", lambda factory, stop_at: events.append("wait"))
    token_health._load_limits(session_factory)
    assert events == ["wait"] and token_health._limits._accounts == {client: "agency"}
    monkeypatch.setattr(token_health, "check_one", lambda *a: events.append("check") or token_health.Result("ok"))
    token_health._run(session_factory(), token_health.YANDEX, None, None, None, token_health.time.monotonic() + 60)
    assert events == ["wait", "wait", "check"]
    monkeypatch.setattr(token_health, "_limits", al.AccountLimits())


def test_client_that_failed_after_all_is_reported():
    """Сбой клиента у Метрики и Вебмастера теперь приходит из общего прохода: код выхода и оповещение прежние."""
    assert metrika_collect.failed(Counter(client_failed=1)) and webmaster_collect.failed(Counter(client_failed=1))
    assert not metrika_collect.failed(Counter(ok=1, account_limit=5, rate_limited=1))
