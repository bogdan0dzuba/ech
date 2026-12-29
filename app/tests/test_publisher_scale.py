"""Публикатор: выбирать только готовую работу, а не всех клиентов с pending (Issue #380, A-SCALE-01, решение 89).

Сценарий отчета аудита (Т9): у каждого клиента один несогласованный материал (pending при in_review, импорт создает
его сразу), площадка готова, отправок ноль. Было 5N+5 команд SQL за проход и по одному открытому адаптеру на клиента.
Стало: число команд не зависит от числа таких клиентов, адаптер не открывается. Круг обхода с курсором: клиенты с
работой, которую нельзя потратить (предел суток), не держат остальных. Площадка поддельная (test_publisher).
"""
import uuid
from datetime import timedelta

from sqlalchemy import event, select, update
from sqlalchemy.orm import sessionmaker
from test_publisher import (
    SECRET,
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

from echo_api.database import get_engine
from echo_api.models import Article, ArticleVariant, Client, Publication, PublisherGuard
from echo_api.publishing import content as c
from echo_api.publishing.publisher import MAX_CLIENTS_PER_RUN, Publisher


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
