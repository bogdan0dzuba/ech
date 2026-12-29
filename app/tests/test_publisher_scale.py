"""Публикатор: выбирать только готовую работу, а не всех клиентов с pending (Issue #380, A-SCALE-01, решение 89).

Сценарий отчета аудита (Т9): у каждого клиента один несогласованный материал (pending при in_review, импорт создает
его сразу), площадка готова, отправок ноль. Было 5N+5 команд SQL за проход и по одному открытому адаптеру на клиента.
Стало: число команд не зависит от числа таких клиентов, адаптер не открывается. Круг обхода с курсором: клиенты с
работой, которую нельзя потратить (предел суток), не держат остальных. Площадка поддельная (test_publisher).
"""
import base64
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import event, select, update
from sqlalchemy.orm import sessionmaker
from test_publisher import (
    SECRET,
    T0,
    Alerts,
    FakeChannel,
    FakeClock,
    Platform,
    consent,
    imp,
    make_client,
    make_user,
    new_article,
    pub,
    publisher,
    variant,
)

from echo_api import deletion_alerts, indexnow_service
from echo_api.database import get_engine
from echo_api.models import Article, ArticleVariant, Client, Publication, PublisherGuard
from echo_api.publishing import __main__ as service
from echo_api.publishing import content as c
from echo_api.publishing.publisher import MAX_CLIENTS_PER_RUN, Publisher, RunReport


class CountingSource:
    """Источник адаптеров: считает, для кого и сколько раз их открывали."""

    def __init__(self, plat):
        self.plat = plat
        self.opened = []  # (client_id, channel)
        self.channels = []

    def get(self, db, client_id, channel):
        self.opened.append((client_id, channel))
        ch = FakeChannel(self.plat, channel=channel)
        self.channels.append(ch)
        return ch


def make_clients(db, n, *, approved=False, prefix="c"):
    ids = []
    for i in range(n):
        cid = make_client(db, "%s%d" % (prefix, i), site="https://%s%d.ru" % (prefix, i))
        if approved:
            new_article(db, cid)
        else:
            imp(db, cid)  # pending есть, согласования нет
        ids.append(cid)
    return ids


def count_sql(run):
    """Сколько команд SQL выполнила функция `run(sessions)` (публикатор получает свою фабрику сессий)."""
    engine = get_engine()
    n = []
    event.listen(engine, "before_cursor_execute", lambda *a: n.append(1))
    try:
        run(sessionmaker(bind=engine, expire_on_commit=False))
    finally:
        engine.dispose()
    return len(n)


def run_counted(source, clock, **kw):
    box = {}

    def run(sessions):
        p = Publisher(sessions, source, Alerts(), secret=SECRET, clock=clock, **kw)
        box["report"] = p.run_once()

    return count_sql(run), box["report"]


def cursor(db):
    db.expire_all()
    return db.scalar(select(PublisherGuard.client_cursor).where(PublisherGuard.id == 1))


# ---------- сценарий отчета: нет готовой работы ----------

def test_clients_without_approved_article_open_no_adapter_and_cost_constant_sql(db):
    plat, clock = Platform(), FakeClock()
    make_clients(db, 3)
    publisher(CountingSource(plat), clock).run_once()  # первый запуск заводит строку опознания базы: не считаем
    src3 = CountingSource(plat)
    sql3, rep3 = run_counted(src3, clock)
    make_clients(db, 27, prefix="d")  # всего 30 клиентов, у каждого pending без согласования
    src30 = CountingSource(plat)
    sql30, rep30 = run_counted(src30, clock)
    assert src3.opened == [] and src30.opened == [] and plat.calls == 0
    assert rep3.counts["clients_selected"] == 0 and rep30.counts["clients_selected"] == 0
    assert sql3 == sql30  # число команд не растет с числом клиентов (было 5N+5)
    assert sql30 <= 14  # одна из них: был ли запрет после восстановления базы (ручные строки, restore_guard, п. 9)


def test_only_client_with_ready_article_is_opened_and_published(db):
    plat, clock = Platform(), FakeClock()
    idle = make_clients(db, 5)
    ready = make_clients(db, 1, approved=True, prefix="r")[0]
    src = CountingSource(plat)
    sql, rep = run_counted(src, clock)
    assert [cid for cid, _ in src.opened] == [ready]
    assert plat.count() == 1 and rep.counts["claimed"] == 1
    for cid in idle:
        assert db.scalar(select(Publication.status).where(Publication.client_id == cid)) == "pending"


def test_future_publish_after_and_not_before_are_not_work(db):
    plat, clock = Platform(), FakeClock()
    cid = make_client(db)
    new_article(db, cid, publish_after=clock() + timedelta(days=1))
    cid2 = make_client(db, "k2", site="https://k2.ru")
    aid2 = new_article(db, cid2)
    db.execute(update(Publication).where(Publication.article_id == aid2)
               .values(not_before=clock() + timedelta(hours=1)))
    db.commit()
    src = CountingSource(plat)
    publisher(src, clock).run_once()
    assert src.opened == [] and plat.calls == 0
    clock.advance(hours=2)
    publisher(src, clock).run_once()
    assert [x for x, _ in src.opened] == [cid2] and plat.count() == 1  # у второго срок наступил; у первого еще нет


def test_withdrawn_and_changed_after_approval_are_not_work(db):
    plat, clock = Platform(), FakeClock()
    cid = make_client(db)
    aid = new_article(db, cid)
    db.execute(update(Article).where(Article.id == aid).values(content_sha256="f" * 64))  # согласована другая версия
    cid2 = make_client(db, "k2", site="https://k2.ru")
    aid2 = new_article(db, cid2)
    db.execute(update(Article).where(Article.id == aid2).values(withdrawn_at=clock()))
    db.commit()
    src = CountingSource(plat)
    publisher(src, clock).run_once()
    assert src.opened == [] and plat.calls == 0


# ---------- пауза, сверка, человек ----------

def test_paused_client_is_not_claimed_but_unknown_is_still_reconciled(db):
    cid = make_client(db)
    u = make_user(db)
    aid = new_article(db, cid)
    plat, clock = Platform(["timeout_after_accept"]), FakeClock()
    publisher(CountingSource(plat), clock).run_once()
    assert pub(db, aid).status == "unknown" and plat.calls == 1
    c.set_pause(db, cid, user_id=u, role="client", reason="проверяем", now=clock())
    db.commit()
    aid_b = new_article(db, cid, slug="vtoraya")  # готовая статья клиента, пока на паузе: не уходит
    clock.advance(minutes=11)
    src = CountingSource(plat)
    publisher(src, clock).run_once()
    assert len(src.opened) == 1  # адаптер открыт ради сверки unknown
    assert pub(db, aid).status == "published" and plat.calls == 1  # сверка нашла пост, новых вызовов нет
    assert pub(db, aid_b).status == "pending"
    clock.advance(hours=1)
    src2 = CountingSource(plat)
    publisher(src2, clock).run_once()
    assert src2.opened == [] and plat.calls == 1  # на паузе делать больше нечего


def test_unknown_waiting_for_human_is_not_work(db):
    cid = make_client(db)
    aid = new_article(db, cid)
    plat, clock = Platform(["late"]), FakeClock()
    plat.similar = True  # сверка неоднозначна: решает человек
    publisher(CountingSource(plat), clock).run_once()
    clock.advance(minutes=11)
    publisher(CountingSource(plat), clock).run_once()
    p = pub(db, aid)
    assert p.status == "unknown" and p.needs_human
    clock.advance(hours=2)
    src = CountingSource(plat)
    publisher(src, clock).run_once()
    assert src.opened == []


# ---------- справедливый обход ----------

def test_batch_limit_round_robin_visits_every_client(db):
    plat, clock = Platform(), FakeClock()
    ids = make_clients(db, 5, approved=True)
    seen = []
    for run in range(3):
        src = CountingSource(plat)
        rep = publisher(src, clock, max_clients_per_run=2).run_once()
        seen.append([cid for cid, _ in src.opened])
        if run < 2:
            assert rep.counts["clients_batch_full"] == 1 and cursor(db) is not None
    assert [len(x) for x in seen] == [2, 2, 1]
    assert sorted(sum(seen, [])) == sorted(ids) and plat.count() == 5
    assert cursor(db) is None  # круг пройден: следующий запуск с начала


def test_ready_client_behind_clients_that_cannot_spend_work_is_not_starved(db):
    """Четверо клиентов с пределом суток 0: их pending готовы, но отправить нельзя. Пятый получает очередь за круг."""
    plat, clock = Platform(), FakeClock()
    blocked = make_clients(db, 4, approved=True, prefix="b")
    for cid in blocked:
        db.execute(update(Client).where(Client.id == cid).values(site_daily_limit=0))
    db.commit()
    free = make_clients(db, 1, approved=True, prefix="f")[0]
    for _ in range(3):  # круг из пяти клиентов по два за запуск
        publisher(CountingSource(plat), clock, max_clients_per_run=2).run_once()
    assert plat.count() == 1
    assert db.scalar(select(Publication.status).where(Publication.client_id == free)) == "published"


def test_cursor_wraps_around_to_the_start_of_the_ring(db):
    plat, clock = Platform(), FakeClock()
    ids = sorted(make_clients(db, 3, approved=True))
    for cid in ids:  # у всех работа есть, но потратить ее нельзя: клиенты остаются в выборке
        db.execute(update(Client).where(Client.id == cid).values(site_daily_limit=0))
    db.commit()
    db.execute(update(PublisherGuard).where(PublisherGuard.id == 1).values(client_cursor=ids[1]))
    db.commit()
    src = CountingSource(plat)
    publisher(src, clock, max_clients_per_run=2).run_once()
    assert [cid for cid, _ in src.opened] == [ids[2], ids[0]]  # после курсора, затем с начала круга
    assert cursor(db) == ids[0]
    src = CountingSource(plat)
    publisher(src, clock, max_clients_per_run=2).run_once()
    assert [cid for cid, _ in src.opened] == [ids[1], ids[2]] and cursor(db) == ids[2]


def test_unknown_cursor_client_removed_from_the_ring_does_not_break_selection(db):
    plat, clock = Platform(), FakeClock()
    make_clients(db, 2, approved=True)
    db.execute(update(PublisherGuard).where(PublisherGuard.id == 1).values(client_cursor=uuid.uuid4()))
    db.commit()
    publisher(CountingSource(plat), clock).run_once()
    assert plat.count() == 2 and cursor(db) is None


def test_default_batch_is_bounded_and_invalid_limit_refused(db):
    assert 1 <= MAX_CLIENTS_PER_RUN <= 1000
    try:
        publisher(CountingSource(Platform()), FakeClock(), max_clients_per_run=0)
    except ValueError:
        return
    raise AssertionError("max_clients_per_run=0 принят")


# ---------- анонс канала: работа только при согласованном варианте (приемка «сломай», S1) ----------

class TgSource(CountingSource):
    """site с автосверкой, tg без нее (как Telegram)."""

    def get(self, db, client_id, channel):
        self.opened.append((client_id, channel))
        return FakeChannel(self.plat, channel=channel, auto=(channel == "site"))


def test_unapproved_variant_is_not_work_and_ready_client_is_not_delayed(db):
    """Статья согласована и вышла на сайт, анонс в канал не согласован: работы нет, адаптер канала не открывается,
    клиенты с такими анонсами не занимают места в пачке."""
    plat, clock = Platform(), FakeClock()
    phantom = []
    for i in range(4):
        cid = make_client(db, "v%d" % i, site="https://v%d.ru" % i)
        new_article(db, cid, variants=(variant("tg"),))
        phantom.append(cid)
    publisher(TgSource(plat), clock).run_once()  # сайт выходит
    for cid in phantom:
        assert db.scalar(select(Publication.status).where(Publication.client_id == cid,
                                                          Publication.channel == "tg")) == "pending"
    ready = make_client(db, "zz", site="https://zz.ru")
    new_article(db, ready)
    for _ in range(2):
        src = TgSource(plat)
        publisher(src, clock, max_clients_per_run=2).run_once()
        assert all(cid == ready for cid, _ in src.opened)
    assert plat.count() == 5  # пять статей на сайте, ни одного анонса


def test_approved_variant_after_site_publication_is_work(db):
    plat, clock = Platform(), FakeClock()
    cid = make_client(db)
    aid = new_article(db, cid, variants=(variant("tg"),))
    var = db.scalar(select(ArticleVariant).where(ArticleVariant.article_id == aid))
    assert c.approve_variant(db, cid, aid, "tg", var.content_sha256,
                             user_id=consent(db, cid), role="client", now=clock())
    db.commit()
    src = TgSource(plat)
    publisher(src, clock, page_ok=lambda url: True).run_once()
    assert pub(db, aid).status == "published" and pub(db, aid, "tg").status == "published"
    assert {ch for _, ch in src.opened} == {"site", "tg"}  # сайт и анонс в одном запуске, как и раньше


# ---------- срок запуска (A7-03, Issue #634) ----------

class Stopwatch:
    """Монотонные часы стенда: идут, только когда кто-то ждет."""

    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class SlowChannel(FakeChannel):
    """Сайт клиента думает над каждым обращением `takes` секунд."""

    def __init__(self, plat, watch, takes, seen, name, **kw):
        super().__init__(plat, **kw)
        self.watch, self.takes, self.seen, self.name = watch, takes, seen, name

    def publish(self, item):
        self.seen.append(self.name)
        self.watch.t += self.takes
        return super().publish(item)

    def reconcile(self, item, **kw):
        self.seen.append(self.name)
        self.watch.t += self.takes
        return super().reconcile(item, **kw)


class SlowSource:
    def __init__(self, plat, watch, takes):
        self.plat, self.watch, self.takes, self.seen = plat, watch, takes, []

    def get(self, db, client_id, channel):
        return SlowChannel(self.plat, self.watch, self.takes, self.seen, client_id, channel=channel)


def test_slow_sites_do_not_hold_the_run_longer_than_its_budget(db):
    """По 100 секунд на сайт: за запуск три клиента (третий начат на 200-й секунде), остальные в следующих, по кругу."""
    plat, clock, watch = Platform(), FakeClock(), Stopwatch()
    ids = sorted(make_clients(db, 5, approved=True))
    source = SlowSource(plat, watch, 100)
    alerts = Alerts()
    first = publisher(source, clock, alerts, monotonic=watch).run_once()
    assert source.seen == ids[:3] and watch.t == 1300.0
    assert first.counts["run_deadline"] == 1 and first.counts["clients_left"] == 3  # третий мог не доделать: он первый
    assert cursor(db) == ids[1]
    second = publisher(source, clock, alerts, monotonic=watch).run_once()
    assert source.seen == ids and plat.count() == 5
    assert "run_deadline" not in second.counts and "clients_left" not in second.counts and cursor(db) is None


def test_run_budget_counts_from_the_start_of_the_service(db):
    plat, clock, watch = Platform(), FakeClock(), Stopwatch()
    make_clients(db, 3, approved=True)
    source = SlowSource(plat, watch, 50)
    rep = publisher(source, clock, monotonic=watch, started=watch.t - 170).run_once()  # осталось 70 секунд
    assert len(source.seen) == 2 and rep.counts["run_deadline"] == 1
    # срок съела работа до площадок: минута на них остается, иначе статьи не вышли бы никогда
    rep = publisher(source, clock, monotonic=watch, started=watch.t - 900).run_once()
    assert plat.count() == 3 and rep.counts["run_deadline"] == 0


def with_post(db, cid):
    """Согласованная статья и согласованный пост к ней: два обращения к площадкам за запуск."""
    aid = new_article(db, cid, variants=(variant("tg"),))
    var = db.scalar(select(ArticleVariant).where(ArticleVariant.article_id == aid))
    assert c.approve_variant(db, cid, aid, "tg", var.content_sha256, user_id=consent(db, cid), role="client", now=T0)
    db.commit()
    return aid


def test_client_cut_in_the_middle_is_first_in_the_next_run(db):
    """Второй клиент успел статью, а пост к ней нет: следующий запуск начинает с него, а не со следующего по кругу."""
    plat, clock, watch = Platform(), FakeClock(), Stopwatch()
    ids = sorted(make_client(db, "s%d" % i) for i in range(3))
    for cid in ids:
        with_post(db, cid)
    source = SlowSource(plat, watch, 90)
    publisher(source, clock, page_ok=lambda url: True, monotonic=watch).run_once()
    assert source.seen == [ids[0], ids[0], ids[1]]
    publisher(source, clock, page_ok=lambda url: True, monotonic=watch).run_once()
    assert source.seen[3:] == [ids[1], ids[2], ids[2]] and plat.count() == 6


def test_one_client_over_the_budget_continues_in_the_next_run(db):
    plat, clock, watch = Platform(), FakeClock(), Stopwatch()
    aid = with_post(db, make_client(db))
    source = SlowSource(plat, watch, 300)
    for channel in ("site", "tg"):
        assert pub(db, aid, channel).status == "pending"
        publisher(source, clock, page_ok=lambda url: True, monotonic=watch).run_once()
        assert pub(db, aid, channel).status == "published"


def test_first_client_over_the_budget_does_not_hold_the_others(db):
    """Первому не хватает и целого запуска: он свое получил, следующий начинает со второго."""
    plat, clock, watch = Platform(), FakeClock(), Stopwatch()
    ids = sorted(make_client(db, "s%d" % i) for i in range(2))
    for cid in ids:
        with_post(db, cid)
    source = SlowSource(plat, watch, 300)
    publisher(source, clock, page_ok=lambda url: True, monotonic=watch).run_once()
    publisher(source, clock, page_ok=lambda url: True, monotonic=watch).run_once()
    assert source.seen == ids


@pytest.mark.parametrize("state", [
    {"status": "unknown", "maybe_posted": True}, {"status": "pending", "restore_check": True},
    {"status": "awaiting", "reconcile_after": None}])
def test_deadline_stops_between_rows_of_one_client(db, state):
    """Сверка неясных исходов, сверка после восстановления, ожидание страницы: после срока следующая строка ждет."""
    plat, clock, watch = Platform(), FakeClock(), Stopwatch()
    cid = make_client(db)
    aids = [new_article(db, cid, slug=slug) for slug in ("pervaya", "vtoraya")]
    for aid in aids:
        db.execute(update(Publication).where(Publication.article_id == aid).values(
            attempt_id=uuid.uuid4(), attempt_started_at=clock(), attempts=1, url="https://kuhni.ru/x/", **state))
        plat.add(pub(db, aid).idempotency_key)
    db.commit()
    clock.advance(minutes=11)
    source = SlowSource(plat, watch, 300)

    def page(url, title, fragment):
        watch.t += 300
        return "ok"

    for left in (1, 0):
        rep = publisher(source, clock, monotonic=watch, live_check=page).run_once()
        assert [pub(db, aid).status for aid in aids].count("published") == 2 - left
        assert rep.counts["run_deadline"] == 1  # срок замечен и дальше в том же проходе, в отчете он один раз


def test_cursor_is_saved_before_the_client_so_a_killed_run_moves_on(db):
    """Процесс убит посреди клиента (SystemExit мимо обработчика): следующий запуск начинает со следующего."""
    plat, clock = Platform(["crash_after_accept"]), FakeClock()
    ids = sorted(make_clients(db, 3, approved=True))
    try:
        publisher(CountingSource(plat), clock).run_once()
    except SystemExit:
        pass
    assert cursor(db) == ids[0]
    src = CountingSource(plat)
    publisher(src, clock).run_once()
    assert [cid for cid, _ in src.opened][:2] == ids[1:]


def test_service_run_shares_one_clock_with_indexnow(db, monkeypatch):
    """Служба обрывается через 10 минут: IndexNow получает остаток после прохода, но не больше своего."""
    given, starts, watch = [], [], Stopwatch()
    took = [0.0]
    monkeypatch.setenv("ECHO_MARKER_SECRET", base64.urlsafe_b64encode(SECRET).decode())
    monkeypatch.setattr(deletion_alerts, "run", lambda sessions: setattr(watch, "t", watch.t + 30) or {})
    monkeypatch.setattr(indexnow_service, "run_once", lambda sessions, budget, monotonic: given.append(budget) or {})

    class Pass:
        def __init__(self, *args, started, monotonic, **kw):
            starts.append(started)

        def run_once(self):
            watch.t += took[0]
            return RunReport()

    monkeypatch.setattr(service, "Publisher", Pass)
    for seconds in (60, 450, 700):
        took[0], begun = seconds, watch.t
        assert service.run(monotonic=watch) == 0
        assert starts[-1] == begun  # вместе с заявками на удаление, которые идут раньше прохода
    assert given == [120.0, 60.0, 0.0]
