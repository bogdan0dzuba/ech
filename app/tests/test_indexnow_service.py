"""IndexNow для блогов на поддомене (Issue #39, решение 128): журнал на PostgreSQL, условия отправки, исходы, повторы,
независимость от публикации. База настоящая; сеть, поисковик и страницы блога поддельные, настоящих адресов нет."""
import base64
import threading
from datetime import UTC, timedelta

import pytest
from sqlalchemy import func, select, text, update
from test_publisher import FakeClock, make_client, new_article, pub, publisher
from test_publishing_blog import HOST, SITE, Page, blog_client, confirm, live

from echo_api import blog as b
from echo_api import indexnow_service as ix
from echo_api.database import session_factory
from echo_api.indexnow import Change, SiteKey
from echo_api.models import Article, Client, ClientBlog, IndexnowSubmission, Site, now
from echo_api.publishing import restore_guard
from echo_api.site_probe import ProbeError

KEY = "0123456789abcdef0123456789abcdef"
URL = "https://%s/kak-vybrat/" % HOST


class Resp:
    def __init__(self, status=200, body="<html><title>x</title></html>", headers=None, truncated=False):
        self.status, self.body, self.headers, self.truncated = status, body.encode(), list((headers or {}).items()), truncated

    def header(self, name):
        return [v for k, v in self.headers if k == name.lower()]

    @property
    def text(self):
        return self.body.decode()


class Site_:
    """Поддельный блог: адрес -> ответ или исключение; список запрошенных адресов."""

    def __init__(self, pages=None, key=KEY):
        self.pages = {"https://%s/%s.txt" % (HOST, key): Resp(200, key)}
        self.pages.update(pages if pages is not None else {URL: Resp()})
        self.calls = []

    def __call__(self, host):
        def fetch(url, limit):
            self.calls.append(url)
            r = self.pages.get(url, Resp(404, ""))
            if isinstance(r, Exception):
                raise r
            return r
        return fetch


class Sender:
    def __init__(self, status=200):
        self.status, self.sent = status, []

    def __call__(self, payload):
        self.sent.append(payload)
        if isinstance(self.status, Exception):
            raise self.status
        return self.status


@pytest.fixture(autouse=True)
def on(monkeypatch):
    monkeypatch.setenv("ECHO_INDEXNOW", "1")


def published(db, **kw):
    """Клиент с блогом и вышедшей через публикатор статьей; ключ IndexNow выдан."""
    cid = blog_client(db, **kw)
    blog = db.scalar(select(ClientBlog).where(ClientBlog.client_id == cid))
    blog.indexnow_key = KEY
    db.commit()
    aid = new_article(db, cid)
    publisher(live(), FakeClock(now())).run_once()
    confirm(db)  # живая проверка страницы прошла: статья вышла (Issue #620)
    return cid, aid


def run(site=None, sender=None, clock=None):
    site = site or Site_()
    sender = sender or Sender()
    counts = ix.run_once(session_factory(), fetcher=site, send=sender, clock=clock or now)
    return counts, site, sender


def rows(db):
    return db.scalars(select(IndexnowSubmission).execution_options(populate_existing=True)).all()


# ---------- включение и условия ----------

def test_disabled_by_default_sends_nothing(db, monkeypatch):
    monkeypatch.delenv("ECHO_INDEXNOW", raising=False)
    published(db)
    counts, site, sender = run()
    assert dict(counts) == {"disabled": 1} and sender.sent == [] and site.calls == [] and rows(db) == []


@pytest.mark.parametrize("why", ["hold", "foreign_db", "no_row"])
def test_restored_base_sends_nothing_until_human_decides(db, why):
    """База из копии (Issue #1811): к блогу и поисковику ни одного запроса, в журнале ни одного резерва."""
    published(db)
    if why == "hold":
        restore_guard.hold(db, now(), window_from=now() - timedelta(hours=1))
    else:
        db.execute(text("UPDATE publisher_guard SET db_identity = 'copy:1'" if why == "foreign_db"
                        else "DELETE FROM publisher_guard"))
    db.commit()
    counts, site, sender = run()
    assert dict(counts) == {"restore_hold": 1} and sender.sent == [] and site.calls == [] and rows(db) == []
    if why == "hold":
        db.execute(text("UPDATE publisher_guard SET hold_since = NULL"))
        db.commit()
        assert run()[0]["sent_received"] == 1


def test_hold_enabled_during_pass_stops_the_request(db):
    published(db)
    site = Site_()

    def fetcher(host):
        fetch = site(host)

        def held(url, limit):
            if url == URL:  # страницу уже проверяем, человек включает запрет
                restore_guard.hold(db, now(), window_from=now() - timedelta(hours=1))
                db.commit()
            return fetch(url, limit)
        return held

    counts, _, sender = run(site=fetcher)
    assert counts["held"] == 1 and sender.sent == [] and rows(db) == []


def test_awaiting_blog_row_is_not_sent(db):
    """Статья передана в блог, страница еще не подтверждена (awaiting): поисковику о ней не сообщаем (Issue #1244)."""
    cid = blog_client(db)
    db.scalar(select(ClientBlog).where(ClientBlog.client_id == cid)).indexnow_key = KEY
    db.commit()
    aid = new_article(db, cid)
    publisher(live(), FakeClock(now())).run_once()
    assert pub(db, aid).status == "awaiting"
    counts, site, sender = run()
    assert sender.sent == [] and rows(db) == []


def test_happy_path_sends_once_and_records(db):
    published(db)
    counts, site, sender = run()
    assert sender.sent == [{"host": HOST, "key": KEY, "urlList": [URL]}]
    assert counts["sent_received"] == 1
    [r] = rows(db)
    assert (r.url, r.status, r.http_status, r.attempts, r.host) == (URL, "received", 200, 1, HOST)
    assert r.finished_at is not None and r.next_try_at is None
    # повтор: версия уже отправлена, ни страниц, ни поисковика
    site.calls.clear()
    counts, _, sender2 = run(site)
    assert sender2.sent == [] and counts["nothing_new"] == 1 and site.calls == []
    assert len(rows(db)) == 1


def test_page_not_live_yet_sends_nothing_and_retries_after_delivery(db):
    published(db)
    counts, site, sender = run(Site_(pages={}))  # блог еще не выложен: страницы нет
    assert sender.sent == [] and counts["page_not_live"] == 1 and rows(db) == []
    counts, site, sender = run(Site_())  # доставка прошла
    assert len(sender.sent) == 1 and [r.status for r in rows(db)] == ["received"]


@pytest.mark.parametrize("page", [
    Resp(200, "<html></html>", {"x-robots-tag": "noindex, nofollow"}),
    Resp(200, '<html><head><meta name="robots" content="NOINDEX"></head></html>'),
    Resp(200, '<html><head><meta name="yandex" content="none"></head></html>'),
    Resp(404, ""), Resp(500, ""), Resp(301, ""), ProbeError("timeout", "t"),
])
def test_closed_or_broken_page_is_not_sent(db, page):
    published(db)
    counts, site, sender = run(Site_(pages={URL: page}))
    assert sender.sent == [] and rows(db) == [] and counts["page_not_live"] == 1


@pytest.mark.parametrize("keyfile", [Resp(404, ""), Resp(200, "другой-ключ"), Resp(200, KEY + "x"), ProbeError("tls", "x"),
                                     Resp(200, KEY, truncated=True)])
def test_missing_or_wrong_key_file_blocks(db, keyfile):
    published(db)
    site = Site_()
    site.pages["https://%s/%s.txt" % (HOST, KEY)] = keyfile
    counts, site, sender = run(site)
    assert sender.sent == [] and rows(db) == [] and counts["key_file_missing"] == 1
    assert URL not in site.calls  # страницы не запрашиваются, пока нет файла ключа


def test_key_file_with_trailing_newline_is_accepted(db):
    published(db)
    site = Site_()
    site.pages["https://%s/%s.txt" % (HOST, KEY)] = Resp(200, KEY + "\n")
    assert len(run(site)[2].sent) == 1


def test_blog_without_key_gets_one_and_waits_for_delivery(db):
    cid = blog_client(db)
    new_article(db, cid)
    publisher(live(), FakeClock(now())).run_once()
    confirm(db)
    assert db.scalar(select(ClientBlog.indexnow_key)) is None
    counts, site, sender = run()
    assert counts["key_issued"] == 1 and sender.sent == [] and site.calls == []
    key = db.scalar(select(ClientBlog.indexnow_key).execution_options(populate_existing=True))
    assert key and len(key) == 32
    counts, site, sender = run(Site_(key=key))  # файл ключа выложила доставка
    assert len(sender.sent) == 1 and sender.sent[0]["key"] == key


@pytest.mark.parametrize("change", ["not_indexable", "disabled", "unverified", "paused", "site_changed"])
def test_blocked_blog_or_client_sends_nothing(db, change):
    cid, _ = published(db)
    blog = db.scalar(select(ClientBlog))
    if change == "not_indexable":
        blog.indexable = False
    elif change == "disabled":
        blog.enabled = False
    elif change == "unverified":
        blog.verified_at = None
    elif change == "paused":
        db.get(Client, cid).publishing_paused_at = now()
    else:
        db.scalar(select(Site).where(Site.client_id == cid)).url = "https://drugoj-sajt.ru"
    db.commit()
    counts, site, sender = run()
    assert sender.sent == [] and site.calls == [] and rows(db) == []


def test_unapproved_withdrawn_and_foreign_target_are_not_in_list(db):
    cid, aid = published(db)
    art = db.get(Article, aid)
    art.withdrawn_at = now()  # снятая статья (решение 84)
    db.commit()
    counts, site, sender = run()
    assert sender.sent == [] and counts["nothing_new"] == 1
    art.withdrawn_at = None
    art.approved_sha256 = None  # снято согласование
    db.commit()
    assert run()[2].sent == []


def test_other_client_article_is_not_sent_for_this_blog(db):
    published(db)
    cid2 = make_client(db, slug="drugoj", site="https://drugoj.ru")
    new_article(db, cid2, slug="chuzhaya")  # не вышла, у другого клиента
    publisher(live(), FakeClock(now())).run_once()
    sender = run(Site_(pages={URL: Resp(), "https://%s/chuzhaya/" % HOST: Resp()}))[2]
    assert [p["urlList"] for p in sender.sent] == [[URL]]


# ---------- исходы и повторы ----------

@pytest.mark.parametrize("status,outcome", [(200, "received"), (202, "key_pending"), (400, "invalid"), (403, "invalid_key"),
                                            (422, "invalid"), (429, "rate_limited"), (500, "unknown"), (302, "unknown")])
def test_outcome_recorded(db, status, outcome):
    published(db)
    counts, _, sender = run(sender=Sender(status))
    [r] = rows(db)
    assert r.status == outcome and r.http_status == status and len(sender.sent) == 1


def test_network_failure_is_unknown_and_never_retried_and_never_printed(db, capsys):
    published(db)
    secret_error = RuntimeError("https://%s/ %s" % (HOST, KEY))
    counts, _, _ = run(sender=Sender(secret_error))
    [r] = rows(db)
    assert r.status == "unknown" and r.http_status is None and counts["sent_unknown"] == 1
    out = capsys.readouterr()
    assert HOST not in out.out + out.err and KEY not in out.out + out.err
    clock = FakeClock(now() + timedelta(days=3))
    assert run(clock=clock)[2].sent == []  # автоповтора нет


@pytest.mark.parametrize("status", [400, 403, 422, 500])
def test_failed_outcomes_are_not_retried_automatically(db, status):
    published(db)
    run(sender=Sender(status))
    assert run(clock=FakeClock(now() + timedelta(days=3)), sender=Sender())[2].sent == []
    assert [r.attempts for r in rows(db)] == [1]


def test_rate_limited_retries_after_pause_with_cap(db):
    published(db)
    t0 = now()
    run(sender=Sender(429), clock=FakeClock(t0))
    [r] = rows(db)
    assert r.status == "rate_limited" and r.next_try_at == t0 + ix.RETRY_AFTER["rate_limited"]
    assert run(clock=FakeClock(t0 + timedelta(minutes=30)))[2].sent == []  # рано
    run(sender=Sender(429), clock=FakeClock(t0 + timedelta(hours=1, minutes=1)))
    assert rows(db)[0].attempts == 2 and rows(db)[0].status == "rate_limited"
    run(sender=Sender(429), clock=FakeClock(t0 + timedelta(hours=3)))
    assert rows(db)[0].attempts == 3
    sender = run(clock=FakeClock(t0 + timedelta(days=2)))[2]
    assert sender.sent == [] and rows(db)[0].attempts == 3  # предел попыток


def test_key_pending_retries_then_succeeds(db):
    published(db)
    t0 = now()
    run(sender=Sender(202), clock=FakeClock(t0))
    assert run(clock=FakeClock(t0 + timedelta(minutes=11)))[2].sent == []  # пауза 15 минут
    sender = run(clock=FakeClock(t0 + timedelta(minutes=16)))[2]
    assert len(sender.sent) == 1
    [r] = rows(db)
    assert r.status == "received" and r.attempts == 2


def publish_next_day(first_at, day):
    # За 16 минут до подтверждения первой статьи могут смениться московские сутки (#2026).
    # Начинаем со следующего или более позднего московского дня, всегда в полдень.
    start = first_at.astimezone(UTC).replace(hour=9, minute=0, second=0, microsecond=0) + timedelta(days=day + 1)
    publisher(live(), FakeClock(start)).run_once()
    publisher(live(), FakeClock(start + timedelta(minutes=16)), live_check=Page()).run_once()


def test_closed_pages_do_not_starve_open_ones(db, monkeypatch):
    monkeypatch.setattr(ix, "MAX_LIVE", 2)  # прежний предел «проверять только первые N» оставил бы открытую страницу без очереди
    cid, first = published(db)
    first_at = pub(db, first).published_at
    pages = {}
    for i in range(3):  # слаги раньше «kak-vybrat» по алфавиту, страницы закрыты noindex
        slug = "a%02d" % i
        new_article(db, cid, slug=slug)
        pages["https://%s/%s/" % (HOST, slug)] = Resp(200, "<html></html>", {"x-robots-tag": "noindex"})
    for day in range(1, 4):  # не больше двух статей в сутки на клиента
        publish_next_day(first_at, day)
    pages[URL] = Resp()
    counts, _, sender = run(Site_(pages=pages))
    assert [p["urlList"] for p in sender.sent] == [[URL]] and counts["page_not_live"] == 3


def test_ensure_key_does_not_overwrite_changed_key(db):
    cid, _ = published(db)
    blog = db.scalar(select(ClientBlog))
    blog.indexnow_key = None
    db.commit()

    calls = []

    def fetcher(host):  # до запросов дело не доходит: ключ выдается и проход заканчивается
        calls.append(host)
        return Site_()(host)

    ix.run_once(session_factory(), fetcher=fetcher, send=Sender())
    first = db.scalar(select(ClientBlog.indexnow_key).execution_options(populate_existing=True))
    assert first and not calls
    ix.run_once(session_factory(), fetcher=fetcher, send=Sender())
    assert db.scalar(select(ClientBlog.indexnow_key).execution_options(populate_existing=True)) == first  # уже выданный не меняется


def test_one_batch_stops_after_first_non_received(db):
    published(db)
    cid = db.scalar(select(Client.id))
    db.execute(update(Client).values(internal=True))  # вторая статья в тот же день
    new_article(db, cid, slug="vtoraya")
    publisher(live(), FakeClock(now())).run_once()
    confirm(db)
    pages = {URL: Resp(), "https://%s/vtoraya/" % HOST: Resp()}
    counts, _, sender = run(Site_(pages=pages), Sender(429))
    assert len(sender.sent) == 1 and sorted(sender.sent[0]["urlList"]) == sorted(pages)  # одна пачка на оба адреса
    assert counts["sent_rate_limited"] == 2


# ---------- журнал ----------

def ledger(cid, clock=now):
    return ix.DbLedger(session_factory(), cid, clock)


def test_new_version_of_same_page_is_new_reservation_after_host_pause(db):
    cid, _ = published(db)
    site = SiteKey(HOST, KEY)
    t0 = now()
    first = ledger(cid, FakeClock(t0)).reserve(site, (Change(URL, "1" * 64),))
    assert first is not None
    again = ledger(cid, FakeClock(t0 + timedelta(minutes=1))).reserve(site, (Change(URL, "1" * 64),))
    assert again is None  # та же версия и пауза имени
    soon = ledger(cid, FakeClock(t0 + timedelta(minutes=5))).reserve(site, (Change(URL, "2" * 64),))
    assert soon is None  # другая версия, но пауза имени 10 минут
    later = ledger(cid, FakeClock(t0 + timedelta(minutes=11))).reserve(site, (Change(URL, "2" * 64),))
    assert later is not None and later.changes == (Change(URL, "2" * 64),)
    same_old = ledger(cid, FakeClock(t0 + timedelta(minutes=30))).reserve(site, (Change(URL, "1" * 64),))
    assert same_old is None  # старая версия, у которой есть строка (итог не записан: автоповтора нет)
    assert len(rows(db)) == 2


def test_stale_finish_does_not_overwrite_newer_attempt(db):
    cid, _ = published(db)
    site = SiteKey(HOST, KEY)
    t0 = now()
    ch = (Change(URL, "1" * 64),)
    a = ledger(cid, FakeClock(t0)).reserve(site, ch)
    ledger(cid, FakeClock(t0)).finish(a, "rate_limited", 429)
    b2 = ledger(cid, FakeClock(t0 + timedelta(hours=2))).reserve(site, ch)
    assert b2 is not None and b2.ticket != a.ticket
    ledger(cid, FakeClock(t0 + timedelta(hours=2))).finish(a, "received", 200)  # запоздавший итог первой попытки
    [r] = rows(db)
    assert r.status == "reserved" and r.attempts == 2  # итог второй попытки еще не записан, первый его не затер
    ledger(cid, FakeClock(t0 + timedelta(hours=2))).finish(b2, "received", 200)
    assert rows(db)[0].status == "received"


def test_concurrent_reserve_gives_the_version_to_one_caller(db):
    cid, _ = published(db)
    site = SiteKey(HOST, KEY)
    results, barrier = [], threading.Barrier(6)

    def worker():
        barrier.wait()
        results.append(ledger(cid).reserve(site, (Change(URL, "1" * 64),)))

    threads = [threading.Thread(target=worker) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sum(r is not None for r in results) == 1
    assert db.scalar(select(func.count()).select_from(IndexnowSubmission)) == 1


def test_ledger_is_isolated_by_client(db):
    cid, _ = published(db)
    other = make_client(db, slug="drugoj", site="https://drugoj.ru")
    db.add(ClientBlog(client_id=other, host="blog.drugoj.ru", verify_token="b" * 32, verified_at=now()))
    db.commit()
    t0 = now()
    assert ledger(cid, FakeClock(t0)).reserve(SiteKey(HOST, KEY), (Change(URL, "1" * 64),)) is not None
    mine = Change("https://blog.drugoj.ru/x/", "1" * 64)
    assert ledger(other, FakeClock(t0)).reserve(SiteKey("blog.drugoj.ru", KEY), (mine,)) is not None  # чужая пауза не мешает
    assert {(r.client_id, r.host) for r in rows(db)} == {(cid, HOST), (other, "blog.drugoj.ru")}


def test_client_delete_cascades_journal(db):
    cid, _ = published(db)
    run()
    assert rows(db)
    db.execute(Client.__table__.delete().where(Client.id == cid))
    db.commit()
    assert rows(db) == []


# ---------- независимость и защита ----------

def test_failure_does_not_touch_publication_and_does_not_raise(db):
    cid, aid = published(db)

    def boom(host):
        raise RuntimeError("секрет %s %s" % (HOST, KEY))

    from echo_api.models import Publication
    before = db.scalar(select(Publication.status).where(Publication.article_id == aid))
    counts = ix.run_once(session_factory(), fetcher=boom, send=Sender())
    assert counts["error_blog"] == 1
    assert db.scalar(select(Publication.status).where(Publication.article_id == aid).execution_options(populate_existing=True)) == before


class Tick:
    """Поддельные монотонные часы: каждый запрос к блогу «длится» step секунд."""

    def __init__(self, step):
        self.t, self.step = 0.0, step

    def __call__(self):
        return self.t

    def wrap(self, site):
        def factory(host):
            fetch = site(host)

            def slow(url, limit):
                self.t += self.step
                return fetch(url, limit)
            return slow
        return factory


def test_total_budget_stops_probing_and_leaves_rest_for_next_pass(db):
    cid, first = published(db)
    first_at = pub(db, first).published_at
    db.execute(Client.__table__.update().values(site_daily_limit=2))
    for i, day in enumerate(range(1, 3)):
        new_article(db, cid, slug="b%02d" % i)
        publish_next_day(first_at, day)
    site = Site_(pages={URL: Resp(), "https://%s/b00/" % HOST: Resp(), "https://%s/b01/" % HOST: Resp()})
    tick = Tick(step=40.0)  # ключ 40 с, первая страница 80 с, вторая 120 с: срок 100 с истек
    counts = ix.run_once(session_factory(), fetcher=tick.wrap(site), send=(sender := Sender()), budget=100.0, monotonic=tick)
    assert counts["budget"] == 1 and len(site.calls) == 3  # ключ и две страницы, третья уже за сроком
    assert len(sender.sent) == 1 and len(sender.sent[0]["urlList"]) == 2  # что успели проверить, то ушло


def test_budget_spent_before_start_makes_no_requests_and_counts_blogs_left(db):
    published(db)
    site = Site_()
    counts = ix.run_once(session_factory(), fetcher=site, send=(sender := Sender()), budget=0.0)
    assert counts["budget_blogs_left"] == 1 and site.calls == [] and sender.sent == []


def test_slow_blogs_cannot_stretch_the_pass(db):
    published(db)
    for n in range(4):  # еще четыре медленных блога
        cid = make_client(db, slug="s%d" % n, site="https://s%d.ru" % n)
        db.add(ClientBlog(client_id=cid, host="blog.s%d.ru" % n, verify_token="b" * 32, verified_at=now(), indexnow_key=KEY))
    db.commit()
    tick = Tick(step=1000.0)

    def slow_blog(host):
        def fetch(url, limit):
            tick.t += tick.step
            raise ProbeError("timeout", "t")
        return fetch

    calls = []
    ix_counts = ix.run_once(session_factory(), fetcher=lambda h: (calls.append(h), slow_blog(h))[1], send=Sender(),
                            budget=500.0, monotonic=tick)
    # у блогов без статей запросов нет; единственный блог со статьей один раз упирается в срок, остальное не опрашивается
    assert len(calls) <= 1 and sum(ix_counts.values()) >= 1


def test_name_pause_blocks_probes_and_dns_problem_blocks_blog(db):
    cid, _ = published(db)
    t0 = now()
    ledger(cid, FakeClock(t0)).reserve(SiteKey(HOST, KEY), (Change("https://%s/zzz/" % HOST, "1" * 64),))
    site = Site_()
    counts = ix.run_once(session_factory(), fetcher=site, send=Sender(), clock=FakeClock(t0 + timedelta(minutes=2)))
    assert counts["held"] == 1 and site.calls == []  # пауза имени: страницы не опрашиваются
    blog = db.scalar(select(ClientBlog))
    blog.dns_status = "problem"
    db.commit()
    counts = ix.run_once(session_factory(), fetcher=site, send=Sender(), clock=FakeClock(t0 + timedelta(hours=1)))
    assert counts["dns_problem"] == 1 and site.calls == []


def test_one_broken_blog_does_not_stop_others(db):
    published(db)
    cid2 = make_client(db, slug="vtoroj", site="https://vtoroj.ru")
    db.add(ClientBlog(client_id=cid2, host="blog.vtoroj.ru", verify_token="b" * 32, verified_at=now(), indexnow_key=KEY))
    db.commit()
    seen = []

    def fetcher(host):
        seen.append(host)
        if host == "blog.vtoroj.ru":
            raise RuntimeError("x")
        return Site_()(host)

    # у второго блога статей нет: до запросов дело не доходит, у первого идет как обычно
    counts = ix.run_once(session_factory(), fetcher=fetcher, send=Sender())
    assert counts["sent_received"] == 1 and "error_blog" not in counts


def test_fetcher_refuses_foreign_host_and_http_without_network():
    fetch = ix.make_fetcher(HOST)
    for url in ("https://evil.example.ru/x", "https://%s.evil.ru/" % HOST, "http://%s/" % HOST[:0] + "other.ru/"):
        with pytest.raises(ProbeError):
            fetch(url, 100)


def test_real_fetcher_without_network_counts_missing_key_file_and_sends_nothing(db, monkeypatch):
    import socket

    def no_dns(*a, **k):
        raise socket.gaierror("нет сети в тесте")

    monkeypatch.setattr(socket, "getaddrinfo", no_dns)
    published(db)
    sender = Sender()
    counts = ix.run_once(session_factory(), send=sender)  # настоящий make_fetcher
    assert counts["key_file_missing"] == 1 and sender.sent == [] and rows(db) == []


def test_fetcher_resolving_to_internal_address_is_refused(monkeypatch):
    import socket

    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", 443))])
    with pytest.raises(ProbeError) as e:
        ix.make_fetcher(HOST)("https://%s/x.txt" % HOST, 100)
    assert e.value.code == "blocked_address"


def test_main_prints_only_counters(db, capsys, monkeypatch):
    published(db)
    monkeypatch.setattr(ix, "make_fetcher", Site_())
    monkeypatch.setattr(ix, "post_indexnow", Sender())
    assert ix.main(["run"]) == 0
    out = capsys.readouterr()
    assert out.out.strip()
    assert HOST not in out.out + out.err and KEY not in out.out + out.err and "kuhni" not in out.out + out.err
    assert ix.main(["x"]) == 2


def test_publisher_run_includes_indexnow_counters_and_status(db, capsys, monkeypatch):
    from echo_api.publishing import __main__ as pm
    monkeypatch.setenv("ECHO_MARKER_SECRET", base64.urlsafe_b64encode(b"s" * 32).decode())
    monkeypatch.delenv("ECHO_INDEXNOW", raising=False)
    published(db)
    capsys.readouterr()
    assert pm.main(["run"]) == 0
    assert "indexnow_disabled 1" in capsys.readouterr().out
    db.execute(text("UPDATE publisher_guard SET hold_since = NULL"))  # настоящие часы после поддельных: ложный run_gap
    db.commit()
    monkeypatch.setenv("ECHO_INDEXNOW", "1")
    run()
    assert pm.main(["status"]) == 0
    out = capsys.readouterr().out
    assert "indexnow_received 1" in out and "indexnow_reserved_over_1h 0" in out
    row = db.scalar(select(IndexnowSubmission))
    row.status, row.reserved_at = "reserved", now() - timedelta(hours=2)  # процесс оборвался до записи итога
    db.commit()
    assert pm.main(["status"]) == 0
    assert "indexnow_reserved_over_1h 1" in capsys.readouterr().out


# ---------- ключ в настройках блога ----------

def test_key_issued_on_create_changes_with_host_and_goes_to_export(web, db, gw):
    cid = make_client(db, slug="kuhni", site=SITE)
    client = db.get(Client, cid)
    site = db.scalar(select(Site).where(Site.client_id == cid))
    blog = b.save(db, client, site, None, host="blog", description="", metrika_id=None, indexable=True)
    key = blog.indexnow_key
    assert key and len(key) == 32
    blog.verified_at = now()
    db.commit()
    assert b.export(db, "kuhni")[0]["indexnow_key"] == key
    again = b.save(db, client, site, None, host="blog", description="x", metrika_id=None, indexable=True)
    assert again.indexnow_key == key  # то же имя: ключ тот же
    blog = b.save(db, client, site, None, host="info", description="", metrika_id=None, indexable=True)
    assert blog.indexnow_key != key  # новое имя: новый ключ
    blog.verified_at = now()
    db.commit()
    assert b.export(db, "kuhni")[0]["indexnow_key"] == blog.indexnow_key
    b.save(db, client, site, None, host="info", description="", metrika_id=None, indexable=False)
    db.commit()
    assert b.export(db, "kuhni")[0]["indexnow_key"] == ""  # закрытому от индексации блогу файл ключа не нужен
    text = str(b.view(blog, site))
    assert blog.indexnow_key not in text  # кабинет ключ не показывает
