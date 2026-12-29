"""Публикатор #95: инварианты решения 19 (без дублей), согласованная версия (33), пауза и предел (35), каналы (42).

Тесты на настоящем PostgreSQL (блокировки и условные UPDATE), площадка поддельная. Время задает FakeClock.
"""
import hashlib
import threading
import time
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from helpers import seal_baseline
from sqlalchemy import func, select, text, update

from echo_api import publish_pace
from echo_api.database import session_factory
from echo_api.models import AppUser, Article, ArticleVariant, AuditLog, Client, Publication, ServicePackage, Site
from echo_api.publishing import content as c
from echo_api.publishing import crosspost
from echo_api.publishing.base import (
    AMBIGUOUS,
    FOUND,
    NOT_FOUND,
    RECONCILE_MIN_DELAY,
    NotSent,
    Published,
    Reconciled,
    ReconcileError,
    ReconcileTooEarly,
    Rejected,
    Unknown,
    UnknownNeedsHuman,
)
from echo_api.publishing.marker import (
    MarkerSecretMissing,
    channel_key,
    host_belongs,
    marker_secret_from_env,
    token,
)
from echo_api.publishing.publisher import Publisher, blog_export_map

SECRET = b"s" * 32
T0 = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)
MERGE = "a" * 40


def sha(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


class FakeClock:
    def __init__(self, t=T0):
        self.t = t
        self._lock = threading.Lock()

    def __call__(self):
        with self._lock:
            return self.t

    def advance(self, **kw):
        with self._lock:
            self.t += timedelta(**kw)


class Platform:
    """Поддельная площадка: посты по ключу, сценарий поведения на каждый вызов."""

    def __init__(self, script=None, delay=0.0):
        self.posts = []  # (key, id)
        self.calls = 0
        self.script = list(script or [])
        self.delay = delay
        self.late = []  # ключи, пост по которым появится позже (сайт дописывает после обрыва)
        self.lock = threading.Lock()

    def add(self, key):
        with self.lock:
            pid = str(len(self.posts) + 1)
            self.posts.append((key, pid))
            return pid

    def count(self, key=None):
        return len([p for p in self.posts if key is None or p[0] == key])

    def flush_late(self):
        for key in self.late:
            self.add(key)
        self.late.clear()


class FakeChannel:
    platform = "fake"

    def __init__(self, plat, channel="site", target="kuhni.ru", auto=True, ready=""):
        self.p, self.channel, self._target, self.auto_reconcile, self._ready = plat, channel, target, auto, ready
        self.reconciles = 0
        self.items = []

    def target(self):
        return self._target

    def ready(self):
        return self._ready

    def publish(self, item):
        with self.p.lock:
            self.p.calls += 1
            how = self.p.script.pop(0) if self.p.script else "ok"
        self.items.append(item)
        if self.p.delay:
            time.sleep(self.p.delay)
        if how == "ok":
            pid = self.p.add(item.key)
            return Published(pid, "https://kuhni.ru/%s/" % item.slug, "publish")
        if how == "timeout_after_accept":
            self.p.add(item.key)
            raise Unknown("ReadTimeout")
        if how == "differs":  # запись создана, но читаем обратно отличается (обложка, статус): решение 823
            pid = self.p.add(item.key)
            raise UnknownNeedsHuman("запись создана, но отличается", external_id=pid,
                                    url="https://kuhni.ru/%s/" % item.slug)
        if how == "late":
            self.p.late.append(item.key)
            raise Unknown("ReadTimeout")
        if how == "crash_after_accept":
            self.p.add(item.key)
            raise SystemExit("процесс убит")
        if how == "notsent":
            raise NotSent("ConnectError")
        if how == "429":
            raise NotSent("429", retry_after=5)
        if how == "reject":
            raise Rejected("401")
        if how == "bug":
            raise KeyError("ошибка в адаптере")
        raise AssertionError(how)

    def reconcile(self, item, *, attempt_started_at, now):
        self.reconciles += 1
        if now < attempt_started_at + timedelta(seconds=RECONCILE_MIN_DELAY):
            raise ReconcileTooEarly("рано")
        if getattr(self.p, "reconcile_error", False):
            raise ReconcileError("сеть")
        mine = [pid for key, pid in self.p.posts if key == item.key]
        if len(mine) == 1:
            return Reconciled(FOUND, Published(mine[0], "https://kuhni.ru/%s/" % item.slug, "publish"))
        if not mine and getattr(self.p, "similar", False):
            return Reconciled(AMBIGUOUS, detail="slug-2 без ключа")
        if not mine:
            return Reconciled(NOT_FOUND)
        return Reconciled(AMBIGUOUS, detail="два поста с ключом")

    def close(self):
        pass


class Source:
    def __init__(self, **channels):
        self.channels = channels

    def get(self, db, client_id, channel):
        ch = self.channels.get(channel)
        if callable(ch) and not isinstance(ch, FakeChannel):
            return ch(client_id)
        return ch


class Alerts(list):
    """Поддельный транспорт оповещений. Доставку подтверждает возврат True (решение 95, A-INT-01).
    fail: исключение; refuse: транспорт вернул False (как alerts.send при сбое); silent: вернул None (как stderr)."""
    fail = False
    refuse = False
    silent = False
    calls = 0

    def __call__(self, message):
        self.calls += 1
        if self.fail:
            raise RuntimeError("telegram недоступен")
        if self.refuse:
            return False
        if self.silent:
            return None
        self.append(message)
        return True


# ---------- данные ----------

def make_client(db, slug="kuhni", site="https://kuhni.ru", baseline=True, **kw):
    """baseline: запечатанный исходный срез (Issue #377); без него публикатор не берет первую публикацию на сайт."""
    cl = Client(id=uuid.uuid4(), name=slug, slug=slug, **kw)
    db.add(cl)
    db.flush()
    db.add(Site(client_id=cl.id, url=site, engine="wordpress"))
    db.commit()
    if baseline:
        seal_baseline(db, cl.id)
    return cl.id


def make_user(db, uid="u1"):
    u = AppUser(id=uuid.uuid4(), yandex_uid=uid, yandex_login=uid, display_name=uid)
    db.add(u)
    db.commit()
    return u.id


def consent(db, client_id, target="kuhni.ru", channel="tg", now=T0):
    """Владелец разрешил анонсы в канале target; возвращает его id: он же согласует анонс."""
    user = db.scalar(select(AppUser.id).where(AppUser.yandex_uid == "owner")) or make_user(db, "owner")
    crosspost.grant(db, client_id, channel, target, user_id=user, now=now)
    return user


def imp(db, client_id, slug="kak-vybrat", body="v1", variants=(), now=T0):
    item = c.ImportedArticle(slug=slug, title="Как выбрать кухню: таблица размеров", html="<p>%s</p>" % body,
                             content_sha256=sha(slug + body), merge_sha=MERGE, variants=tuple(variants),
                             ymyl="нет")
    r = c.import_article(db, client_id, item, now=now)
    db.commit()
    return r


def variant(channel="tg", body="Анонс статьи {{article_url}}"):
    return c.ImportedVariant(channel=channel, body=body, content_sha256=sha(channel + body))


def approve(db, client_id, article_id, user=None, now=T0):
    art = db.get(Article, article_id, populate_existing=True)
    assert c.approve_article(db, client_id, article_id, art.content_sha256, user_id=user, role="client", now=now)
    db.commit()


def new_article(db, client_id, slug="kak-vybrat", body="v1", variants=(), publish_after=None):
    r = imp(db, client_id, slug, body, variants)
    approve(db, client_id, r.article_id)
    if publish_after is not None:
        db.get(Article, r.article_id).publish_after = publish_after
        db.commit()
    return r.article_id


def pub(db, article_id, channel="site"):
    return db.scalar(select(Publication).where(Publication.article_id == article_id, Publication.channel == channel)
                     .execution_options(populate_existing=True))


def publisher(source, clock, alerts=None, **kw):
    # поддельные часы перескакивают часы и дни между запусками, а настоящий таймер шел бы каждые 5 минут: разрыв по
    # времени (Issue #622) здесь выключен, его проверяют тесты test_publisher_restore.py с явным run_gap
    kw.setdefault("run_gap", None)
    return Publisher(session_factory(), source, alerts if alerts is not None else Alerts(), secret=SECRET,
                     clock=clock, **kw)


# ---------- согласованная версия (решение 33) ----------

def test_text_changed_after_approval_is_not_published_and_returns_to_review(db):
    cid = make_client(db)
    aid = new_article(db, cid, body="v1")
    r = imp(db, cid, body="v2")
    assert r.status == "updated"
    art = db.get(Article, aid, populate_existing=True)
    assert art.status == "in_review" and art.approved_sha256 is None
    plat, clock = Platform(), FakeClock()
    publisher(Source(site=FakeChannel(plat)), clock).run_once()
    assert plat.calls == 0 and pub(db, aid).status == "pending"
    assert db.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.action == "article_content_changed"))


def test_claim_rechecks_approved_hash_itself(db):
    """Хеш согласованного сверяет сам захват: выборка клиентов подсказка, здесь ее проводит готовая соседняя статья."""
    cid = make_client(db)
    stale, ready = new_article(db, cid, slug="chuzhoi-tekst"), new_article(db, cid, slug="gotovaya")
    db.get(Article, stale).approved_sha256 = sha("другой текст")
    db.commit()
    plat = Platform()
    publisher(Source(site=FakeChannel(plat)), FakeClock()).run_once()
    assert plat.calls == 1 and pub(db, ready).status == "published" and pub(db, stale).status == "pending"


def test_claim_rechecks_approved_variant_hash_itself(db):
    """То же для анонса: канал открывает готовый соседний анонс, а чужой текст захват не берет даже на попытку."""
    cid = make_client(db)
    user = consent(db, cid)
    aids = [new_article(db, cid, slug=slug, variants=[variant("tg")]) for slug in ("chuzhoi", "gotov")]
    for aid in aids:
        var = db.scalar(select(ArticleVariant).where(ArticleVariant.article_id == aid))
        c.approve_variant(db, cid, aid, "tg", var.content_sha256, user_id=user, role="client", now=T0)
        p = pub(db, aid)
        p.status, p.url, p.attempt_started_at = "published", "https://kuhni.ru/%s/" % aid, T0 - timedelta(days=2)
    stale = db.scalar(select(ArticleVariant).where(ArticleVariant.article_id == aids[0]))
    stale.approved_sha256 = sha("другой анонс")
    db.commit()
    plat = Platform()
    source = Source(tg=FakeChannel(plat, channel="tg", auto=False))
    r = publisher(source, FakeClock(), page_ok=lambda u: True).run_once()
    assert plat.calls == r.counts["claimed"] == 1 and pub(db, aids[1], "tg").status == "published"
    assert pub(db, aids[0], "tg").status == "pending"


def test_approval_of_stale_version_is_refused(db):
    cid = make_client(db)
    r = imp(db, cid, body="v1")
    old = db.get(Article, r.article_id).content_sha256
    imp(db, cid, body="v2")
    assert not c.approve_article(db, cid, r.article_id, old, user_id=None, role="client", now=T0)


def test_same_hash_reimport_does_nothing_and_no_second_publication(db):
    cid = make_client(db)
    aid = new_article(db, cid)
    assert imp(db, cid).status == "unchanged"
    assert db.scalar(select(func.count()).select_from(Publication).where(Publication.article_id == aid)) == 1
    assert db.get(Article, aid, populate_existing=True).status == "approved"


@pytest.mark.parametrize("status", ["publishing", "unknown", "published", "awaiting"])  # awaiting: PR открыт (131)
def test_new_hash_refused_when_publication_started(db, status):
    cid = make_client(db)
    aid = new_article(db, cid)
    p = pub(db, aid)
    p.status, p.attempt_id, p.attempt_started_at, p.heartbeat_at = status, uuid.uuid4(), T0, T0
    db.commit()
    r = imp(db, cid, body="v2")
    assert r.status == "refused" and r.reason == "article_" + status
    art = db.get(Article, aid, populate_existing=True)
    assert art.content_sha256 == sha("kak-vybrat" + "v1") and art.status == "approved"


@pytest.mark.parametrize("segment", ["", "логистика"])
def test_site_gets_the_industry_of_the_article(db, segment):
    cid = make_client(db)
    aid = new_article(db, cid)
    db.execute(update(Article).where(Article.id == aid).values(segment=segment))
    db.commit()
    plat = Platform()
    ch = FakeChannel(plat)
    publisher(Source(site=ch), FakeClock()).run_once()
    assert [i.segment for i in ch.items] == [segment]


def test_published_version_hash_is_recorded(db):
    cid = make_client(db)
    aid = new_article(db, cid)
    publisher(Source(site=FakeChannel(Platform())), FakeClock()).run_once()
    p = pub(db, aid)
    assert p.status == "published" and p.published_sha256 == sha("<p>v1</p>")
    assert p.idempotency_key == "echo-%s-%s" % (cid, aid)


# ---------- пауза и предел (решение 35) ----------

def test_pause_of_client_a_does_not_stop_client_b(db):
    a, b = make_client(db, "a", "https://a.ru"), make_client(db, "b", "https://b.ru")
    u = make_user(db)
    aa, bb = new_article(db, a), new_article(db, b)
    assert c.set_pause(db, a, user_id=u, role="client", reason="проверяем тексты", now=T0)
    db.commit()
    plat = Platform()
    publisher(Source(site=FakeChannel(plat)), FakeClock()).run_once()
    assert pub(db, aa).status == "pending" and pub(db, bb).status == "published" and plat.calls == 1


def test_two_publishers_during_pause_publish_nothing(db):
    cid = make_client(db)
    u = make_user(db)
    for i in range(4):
        new_article(db, cid, slug="st-%d" % i)
    c.set_pause(db, cid, user_id=u, role="admin", reason="сбой качества", now=T0)
    db.commit()
    plat, clock = Platform(), FakeClock()
    run_parallel([publisher(Source(site=FakeChannel(plat)), clock) for _ in range(2)])
    assert plat.calls == 0


def run_parallel(publishers, timeout=30, threads_out=None):
    """Запустить публикаторов одновременно. Любое исключение потока, в том числе SystemExit, и зависший поток
    валят тест: иначе поток мог бы молча умереть, а тест бы проверял только оставшихся."""
    barrier = threading.Barrier(len(publishers))
    errors = []

    def go(p):
        try:
            barrier.wait(10)
            p.run_once()
        except BaseException as e:  # noqa: BLE001  (SystemExit в потоке иначе не виден)
            errors.append(e)

    threads = [threading.Thread(target=go, args=(p,), daemon=True) for p in publishers]
    if threads_out is not None:
        threads_out.extend(threads)
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout)
    hung = [t for t in threads if t.is_alive()]
    assert not hung or not errors, errors  # настоящая ошибка важнее сообщения о зависании
    assert not hung, "поток публикатора не завершился за %s с" % timeout
    assert not errors, errors


def posts_per_window(db, cid, channel="site"):
    times = sorted(db.scalars(select(Publication.attempt_started_at).where(
        Publication.client_id == cid, Publication.channel == channel, Publication.status == "published")))
    return max((len([t for t in times if s <= t < s + timedelta(hours=24)]) for s in times), default=0), len(times)


def test_ten_overdue_after_pause_go_out_at_most_two_per_day_even_with_parallel_runs(db):
    cid = make_client(db, internal=True)
    u = make_user(db)
    c.set_pause(db, cid, user_id=u, role="client", reason="отпуск", now=T0)
    db.commit()
    for i in range(10):
        new_article(db, cid, slug="st-%d" % i, publish_after=T0 - timedelta(days=10 - i))
    clock = FakeClock(T0 + timedelta(days=3))
    assert c.clear_pause(db, cid, user_id=u, role="client", now=clock())
    db.commit()
    plat = Platform(delay=0.01)
    for _ in range(6 * 24):  # шесть суток, запуск каждый час, по два публикатора сразу
        run_parallel([publisher(Source(site=FakeChannel(plat)), clock) for _ in range(2)])
        clock.advance(hours=1)
    worst, total = posts_per_window(db, cid)
    assert worst <= 2 and total == 10 and plat.count() == 10


def test_resume_does_not_release_a_batch(db):
    cid = make_client(db, internal=True)
    u = make_user(db)
    for i in range(5):
        new_article(db, cid, slug="st-%d" % i, publish_after=T0 - timedelta(days=5))
    c.set_pause(db, cid, user_id=u, role="client", reason="пауза", now=T0)
    db.commit()
    plat, clock = Platform(), FakeClock()
    publisher(Source(site=FakeChannel(plat)), clock).run_once()
    assert plat.calls == 0
    c.clear_pause(db, cid, user_id=u, role="client", now=T0)
    db.commit()
    for _ in range(3):
        publisher(Source(site=FakeChannel(plat)), clock).run_once()
    assert plat.calls == 2


def test_pause_cleared_only_by_author_or_admin(db):
    cid = make_client(db)
    u1, u2 = make_user(db, "u1"), make_user(db, "u2")
    c.set_pause(db, cid, user_id=u1, role="client", reason="пауза", now=T0)
    db.commit()
    with pytest.raises(c.ContentError):
        c.clear_pause(db, cid, user_id=u2, role="client", now=T0)
    db.rollback()
    c.set_pause(db, cid, user_id=None, role="admin", reason="админ", now=T0)  # уже стоит: ничего
    assert c.clear_pause(db, cid, user_id=u2, role="admin", now=T0)
    db.commit()
    assert db.get(Client, cid, populate_existing=True).publishing_paused_at is None


def test_pause_waits_for_claim_lock(db):
    """Пауза, поставленная во время захвата, ждет конца транзакции захвата: проверка условий и переход не расходятся."""
    cid = make_client(db)
    u = make_user(db)
    new_article(db, cid)
    entered, release = threading.Event(), threading.Event()
    order = []

    class Slow(FakeChannel):
        def target(self):  # вызывается внутри транзакции захвата под блокировкой клиента
            entered.set()
            release.wait(10)
            order.append("claim")
            return "kuhni.ru"

    plat = Platform()
    p = publisher(Source(site=Slow(plat)), FakeClock())
    t = threading.Thread(target=p.run_once)
    t.start()
    assert entered.wait(10)

    def pause():
        with session_factory()() as s:
            c.set_pause(s, cid, user_id=u, role="client", reason="стоп", now=T0)
            s.commit()
            order.append("pause")

    t2 = threading.Thread(target=pause)
    t2.start()
    time.sleep(0.3)
    assert order == []  # пауза ждет блокировку
    release.set()
    t.join(10)
    t2.join(10)
    assert order == ["claim", "pause"] and plat.calls == 1


def test_parallel_claims_do_not_exceed_limit(db):
    """Первый публикатор посчитал предел и держит транзакцию захвата; второй тем временем другую статью не берет."""
    cid = make_client(db, site_daily_limit=1)
    new_article(db, cid, slug="st-1")
    new_article(db, cid, slug="st-2")
    entered, release = threading.Event(), threading.Event()
    plat = Platform()

    class Slow(FakeChannel):
        def target(self):
            entered.set()
            release.wait(10)
            return "kuhni.ru"

    a = threading.Thread(target=publisher(Source(site=Slow(plat)), FakeClock()).run_once)
    a.start()
    assert entered.wait(10)
    b = threading.Thread(target=publisher(Source(site=FakeChannel(plat)), FakeClock()).run_once)
    b.start()
    time.sleep(0.3)
    release.set()
    a.join(10)
    b.join(10)
    assert plat.calls == 1


def test_daily_limit_setting_zero_stops_site(db):
    cid = make_client(db, site_daily_limit=0)
    new_article(db, cid)
    plat = Platform()
    publisher(Source(site=FakeChannel(plat)), FakeClock()).run_once()
    assert plat.calls == 0


def test_calendar_date_in_future_waits(db):
    cid = make_client(db)
    aid = new_article(db, cid, publish_after=T0 + timedelta(days=1))
    plat, clock = Platform(), FakeClock()
    publisher(Source(site=FakeChannel(plat)), clock).run_once()
    assert plat.calls == 0
    clock.advance(days=1)
    publisher(Source(site=FakeChannel(plat)), clock).run_once()
    assert pub(db, aid).status == "published"


# ---------- инварианты решения 19 ----------

def test_inv1_timeout_after_accept_is_one_post_published_after_reconcile(db):
    cid = make_client(db)
    aid = new_article(db, cid)
    plat, clock, alerts = Platform(["timeout_after_accept"]), FakeClock(), Alerts()
    ch = FakeChannel(plat)
    publisher(Source(site=ch), clock, alerts).run_once()
    assert pub(db, aid).status == "unknown" and len(alerts) == 1
    clock.advance(minutes=5)
    publisher(Source(site=ch), clock, alerts).run_once()
    assert ch.reconciles == 0 and pub(db, aid).status == "unknown"  # раньше 10 минут сверки нет
    clock.advance(minutes=6)
    publisher(Source(site=ch), clock, alerts).run_once()
    p = pub(db, aid)
    assert p.status == "published" and plat.count() == 1 and plat.calls == 1 and len(alerts) == 1


def test_inv1b_post_appearing_after_early_reconcile_is_still_one_post(db):
    """Требование проверки PR 122: сайт дописывает пост после обрыва; ранняя сверка не дает ложного «нет»."""
    cid = make_client(db)
    aid = new_article(db, cid)
    plat, clock = Platform(["late"]), FakeClock()
    ch = FakeChannel(plat)
    pb = publisher(Source(site=ch), clock)
    pb.run_once()
    # ранняя сверка напрямую (как будто кто-то вызвал ее раньше): адаптер отказывает, строка остается unknown
    p = pub(db, aid)
    p.reconcile_after = None
    db.commit()
    clock.advance(minutes=2)
    ch_early = FakeChannel(plat)
    publisher(Source(site=ch_early), clock).run_once()
    assert pub(db, aid).status == "unknown"
    plat.flush_late()  # пост появился на сайте после ранней сверки
    clock.advance(minutes=9)
    publisher(Source(site=ch), clock).run_once()
    assert pub(db, aid).status == "published" and plat.count() == 1 and plat.calls == 1


def test_inv2_crash_between_call_and_write_is_not_repeated_without_reconcile(db):
    cid = make_client(db)
    aid = new_article(db, cid)
    plat, clock, alerts = Platform(["crash_after_accept"]), FakeClock(), Alerts()
    with pytest.raises(SystemExit):
        publisher(Source(site=FakeChannel(plat)), clock, alerts).run_once()
    assert pub(db, aid).status == "publishing"
    clock.advance(minutes=3)
    publisher(Source(site=FakeChannel(plat)), clock, alerts).run_once()  # heartbeat еще свежий: не трогаем
    assert pub(db, aid).status == "publishing" and plat.calls == 1
    clock.advance(minutes=8)
    publisher(Source(site=FakeChannel(plat)), clock, alerts).run_once()  # 11 минут: unknown, сверка через 10 минут
    assert pub(db, aid).status == "unknown" and plat.calls == 1
    clock.advance(minutes=10)
    publisher(Source(site=FakeChannel(plat)), clock, alerts).run_once()
    p = pub(db, aid)
    assert p.status == "published" and plat.count() == 1 and plat.calls == 1
    assert len(alerts) == 1 and "stale_publishing" in alerts[0]


@pytest.mark.parametrize("single_run", [True, False])
def test_inv3_two_publishers_one_post_per_article(db, single_run):
    """single_run=False: общей блокировки запуска нет, одну статью не дублирует только захват строки."""
    cid = make_client(db, internal=True)
    ids = [new_article(db, cid, slug="st-%d" % i) for i in range(2)]
    plat, clock = Platform(delay=0.05), FakeClock()
    run_parallel([publisher(Source(site=FakeChannel(plat)), clock, single_run=single_run) for _ in range(4)])
    assert plat.calls == 2 and all(plat.count(pub(db, a).idempotency_key) == 1 for a in ids)


def test_inv4_failed_is_not_retried_and_manual_retry_makes_one_post(db):
    cid = make_client(db)
    u = make_user(db)
    aid = new_article(db, cid)
    plat, clock, alerts = Platform(["reject"]), FakeClock(), Alerts()
    for _ in range(3):
        publisher(Source(site=FakeChannel(plat)), clock, alerts).run_once()
        clock.advance(hours=1)
    assert pub(db, aid).status == "failed" and plat.calls == 1 and len(alerts) == 1
    assert c.retry_failed(db, cid, pub(db, aid).id, user_id=u, role="client", now=clock())
    db.commit()
    for _ in range(3):
        publisher(Source(site=FakeChannel(plat)), clock, alerts).run_once()
    assert pub(db, aid).status == "published" and plat.count() == 1 and plat.calls == 2


def test_inv5_human_channel_unknown_is_never_retried_without_human(db):
    cid = make_client(db)
    u = make_user(db)
    aid = new_article(db, cid)
    plat, clock = Platform(["timeout_after_accept"]), FakeClock()
    ch = FakeChannel(plat, auto=False)
    for _ in range(5):
        publisher(Source(site=ch), clock).run_once()
        clock.advance(hours=6)
    assert pub(db, aid).status == "unknown" and plat.calls == 1 and ch.reconciles == 0
    with pytest.raises(c.ContentError):  # «не вышло» без подтверждения не принимается
        c.resolve_unknown(db, cid, pub(db, aid).id, "not_published", user_id=u, role="client", now=clock())
    assert c.resolve_unknown(db, cid, pub(db, aid).id, "published", user_id=u, role="client", now=clock(),
                             url="https://t.me/kuhni/12")
    db.commit()
    p = pub(db, aid)
    assert p.status == "published" and p.published_sha256 == db.get(Article, aid).html_sha256


def test_human_channel_unknown_goes_to_human_and_stops_selecting_client(db):
    """Приемка PR 312, С4: unknown канала без автосверки (WordPress с правами «Автор») уходит человеку (needs_human),
    иначе выборка решения 89 брала бы клиента и открывала доступ к сайту каждый запуск."""
    cid = make_client(db)
    aid = new_article(db, cid)
    plat, clock = Platform(["timeout_after_accept"]), FakeClock()
    opens = []

    def mk(client_id):
        opens.append(client_id)
        return FakeChannel(plat, auto=False)
    publisher(Source(site=mk), clock).run_once()
    assert pub(db, aid).status == "unknown"
    opens.clear()
    reports = []
    for _ in range(6):
        clock.advance(minutes=11)
        reports.append(publisher(Source(site=mk), clock).run_once())
    p = pub(db, aid)
    assert p.status == "unknown" and p.needs_human and plat.calls == 1
    assert len(opens) == 1, "после перевода к человеку адаптер больше не открывается"
    assert sum(r.counts.get("unknown_to_human", 0) for r in reports) == 1


def test_inv6_ambiguous_slug_stays_unknown_for_human(db):
    cid = make_client(db)
    aid = new_article(db, cid)
    plat, clock, alerts = Platform(["late"]), FakeClock(), Alerts()
    plat.similar = True
    ch = FakeChannel(plat)
    publisher(Source(site=ch), clock, alerts).run_once()
    clock.advance(minutes=11)
    for _ in range(3):
        publisher(Source(site=ch), clock, alerts).run_once()
        clock.advance(hours=1)
    p = pub(db, aid)
    assert p.status == "unknown" and p.needs_human and plat.calls == 1 and ch.reconciles == 1
    assert len(alerts) == 2 and "ambiguous" in alerts[1]


def test_inv8_429_at_most_three_attempts_then_failed(db):
    cid = make_client(db)
    aid = new_article(db, cid)
    plat, clock, alerts = Platform(["429"] * 10), FakeClock(), Alerts()
    for _ in range(10):
        publisher(Source(site=FakeChannel(plat)), clock, alerts).run_once()
        clock.advance(hours=1)
    assert plat.calls == 3 and pub(db, aid).status == "failed" and len(alerts) == 1


def test_notsent_then_success_is_one_post(db):
    cid = make_client(db)
    aid = new_article(db, cid)
    plat, clock = Platform(["notsent"]), FakeClock()
    publisher(Source(site=FakeChannel(plat)), clock).run_once()
    p = pub(db, aid)
    assert p.status == "pending" and p.attempts == 1 and p.not_before > clock()
    publisher(Source(site=FakeChannel(plat)), clock).run_once()
    assert plat.calls == 1  # пауза после NotSent
    clock.advance(minutes=5)
    publisher(Source(site=FakeChannel(plat)), clock).run_once()
    assert pub(db, aid).status == "published" and plat.count() == 1


def test_not_found_allows_one_auto_retry_then_human(db):
    cid = make_client(db)
    aid = new_article(db, cid)
    plat, clock, alerts = Platform(["notsent_but_unknown"] if False else ["late", "late"]), FakeClock(), Alerts()
    ch = FakeChannel(plat)
    publisher(Source(site=ch), clock, alerts).run_once()
    clock.advance(minutes=11)
    publisher(Source(site=ch), clock, alerts).run_once()  # not_found -> pending -> вторая попытка -> снова unknown
    assert plat.calls == 2 and pub(db, aid).status == "unknown"
    clock.advance(minutes=11)
    for _ in range(3):
        publisher(Source(site=ch), clock, alerts).run_once()
        clock.advance(hours=1)
    p = pub(db, aid)
    assert plat.calls == 2 and p.status == "unknown" and p.needs_human
    assert p.last_reason == "not_found_again_after_auto_retry"


def test_reconcile_error_keeps_unknown_without_extra_alerts(db):
    cid = make_client(db)
    aid = new_article(db, cid)
    plat, clock, alerts = Platform(["late"]), FakeClock(), Alerts()
    plat.reconcile_error = True
    for _ in range(6):
        clock.advance(minutes=31)
        publisher(Source(site=FakeChannel(plat)), clock, alerts).run_once()
    assert pub(db, aid).status == "unknown" and plat.calls == 1 and len(alerts) == 1


def test_unexpected_adapter_exception_is_unknown_not_retry(db):
    cid = make_client(db)
    aid = new_article(db, cid)
    plat, clock = Platform(["bug"]), FakeClock()
    publisher(Source(site=FakeChannel(plat, auto=False)), clock).run_once()
    assert pub(db, aid).status == "unknown"


def test_changed_target_fails_instead_of_posting_elsewhere(db):
    cid = make_client(db)
    u = make_user(db)
    aid = new_article(db, cid)
    plat, clock, alerts = Platform(["notsent"]), FakeClock(), Alerts()
    publisher(Source(site=FakeChannel(plat, target="old.kuhni.ru")), clock, alerts).run_once()
    clock.advance(hours=1)
    publisher(Source(site=FakeChannel(plat, target="new.kuhni.ru")), clock, alerts).run_once()
    p = pub(db, aid)
    assert p.status == "failed" and "target_changed" in p.last_reason and plat.calls == 1
    c.retry_failed(db, cid, p.id, user_id=u, role="admin", now=clock())
    db.commit()
    publisher(Source(site=FakeChannel(plat, target="new.kuhni.ru")), clock, alerts).run_once()
    assert pub(db, aid).status == "published"


def test_fit_target_never_truncates_identity():
    """A-WP-01: длинная площадка идет хешем всей строки, а не обрезкой до 255 (общее начало не склеивает)."""
    from echo_api.publishing.base import TARGET_MAX, fit_target

    short = "wordpress:kuhni.ru/blog"
    assert fit_target(short) == short and fit_target("x" * TARGET_MAX) == "x" * TARGET_MAX
    c, d = "wordpress:" + "h" * 250 + "/a", "wordpress:" + "h" * 250 + "/b"  # одинаковые первые 255 символов
    assert c[:TARGET_MAX] == d[:TARGET_MAX]
    assert fit_target(c) != fit_target(d) and fit_target(c) == fit_target(c)
    assert len(fit_target(c)) <= TARGET_MAX and fit_target(c).startswith("sha256:")


def test_long_target_is_stable_between_runs_and_still_detects_a_change(db):
    """A-WP-01: цель длиннее 255 символов не дает ложного «сменили» (раньше писалась обрезанной, а сравнивалась целой)
    и все же отличает две установки с одинаковым началом."""
    cid = make_client(db)
    u = make_user(db)
    aid = new_article(db, cid)
    base = "wordpress:" + "h" * 250
    plat, clock, alerts = Platform(["notsent"]), FakeClock(), Alerts()
    publisher(Source(site=FakeChannel(plat, target=base + "/blog")), clock, alerts).run_once()
    assert len(pub(db, aid).target) <= 255 and pub(db, aid).status == "pending"
    clock.advance(hours=1)
    publisher(Source(site=FakeChannel(plat, target=base + "/news")), clock, alerts).run_once()
    p = pub(db, aid)
    assert p.status == "failed" and "target_changed" in p.last_reason and plat.calls == 1
    c.retry_failed(db, cid, p.id, user_id=u, role="admin", now=clock())
    db.commit()
    publisher(Source(site=FakeChannel(plat, target=base + "/news")), clock, alerts).run_once()
    assert pub(db, aid).status == "published" and pub(db, aid).target.startswith("sha256:")


def test_not_ready_adapter_takes_nothing(db):
    cid = make_client(db)
    aid = new_article(db, cid)
    plat = Platform()
    publisher(Source(site=FakeChannel(plat, ready="tilda_halted")), FakeClock()).run_once()
    assert plat.calls == 0 and pub(db, aid).status == "pending"


# ---------- оповещения ----------

def test_alert_failure_keeps_state_and_is_resent_once(db):
    cid = make_client(db)
    aid = new_article(db, cid)
    plat, clock, alerts = Platform(["reject"]), FakeClock(), Alerts()
    alerts.fail = True
    publisher(Source(site=FakeChannel(plat)), clock, alerts).run_once()
    p = pub(db, aid)
    assert p.status == "failed" and p.alert_pending
    alerts.fail = False
    publisher(Source(site=FakeChannel(plat)), clock, alerts).run_once()
    publisher(Source(site=FakeChannel(plat)), clock, alerts).run_once()
    assert len(alerts) == 1 and not pub(db, aid).alert_pending
    assert "\nkuhni.ru\n- Статья: kak-vybrat.\n" in alerts[0] and "<p>" not in alerts[0]
    assert alerts[0].endswith("/admin/clients/%s" % cid) and "<h4>kuhni.ru</h4><table" in alerts[0].rich


# ---------- каналы (решение 42) ----------

def test_variant_waits_for_site_then_goes_with_token_link(db):
    cid = make_client(db)
    aid = new_article(db, cid, variants=[variant("tg")])
    art = db.get(Article, aid)
    var = db.scalar(select(ArticleVariant).where(ArticleVariant.article_id == aid))
    plat_site, plat_tg, clock = Platform(), Platform(), FakeClock()
    tg = FakeChannel(plat_tg, channel="tg", target="-1001234567", auto=False)
    source = Source(site=FakeChannel(plat_site), tg=tg)
    publisher(source, clock, page_ok=lambda url: True).run_once()
    assert plat_tg.calls == 0  # вариант не согласован
    assert c.approve_variant(db, cid, aid, "tg", var.content_sha256,
                             user_id=consent(db, cid, "-1001234567"), role="client", now=T0)
    db.commit()
    publisher(source, clock, page_ok=lambda url: True).run_once()
    assert plat_tg.calls == 1 and pub(db, aid).status == "published" and pub(db, aid, "tg").status == "published"
    item = tg.items[0]
    key = channel_key(cid, aid, "tg")
    assert item.key == key and item.article_url == "https://kuhni.ru/%s/" % art.slug
    assert item.body == ("Анонс статьи https://kuhni.ru/kak-vybrat/?utm_source=tg&utm_medium=social"
                         "&utm_campaign=echo&utm_content=%s" % token(SECRET, key))
    assert pub(db, aid, "tg").published_sha256 == sha(item.body)


def test_variant_needs_page_ok_and_is_not_published_before_site(db):
    cid = make_client(db)
    aid = new_article(db, cid, variants=[variant("tg")])
    var = db.scalar(select(ArticleVariant).where(ArticleVariant.article_id == aid))
    c.approve_variant(db, cid, aid, "tg", var.content_sha256, user_id=consent(db, cid), role="client", now=T0)
    db.commit()
    plat_tg, clock = Platform(), FakeClock()
    source = Source(site=FakeChannel(Platform(["reject"])), tg=FakeChannel(plat_tg, channel="tg", auto=False))
    publisher(source, clock).run_once()
    assert pub(db, aid).status == "failed" and plat_tg.calls == 0
    p = pub(db, aid)
    p.status, p.url = "published", "https://kuhni.ru/kak-vybrat/"
    db.commit()
    publisher(source, clock).run_once()  # проверки страницы нет: вариант ждет
    pt = pub(db, aid, "tg")
    assert plat_tg.calls == 0 and pt.status == "pending" and pt.not_before > clock() and pt.attempts == 0


def test_variant_with_foreign_article_host_fails_without_call(db):
    cid = make_client(db)
    aid = new_article(db, cid, variants=[variant("tg")])
    var = db.scalar(select(ArticleVariant).where(ArticleVariant.article_id == aid))
    c.approve_variant(db, cid, aid, "tg", var.content_sha256, user_id=consent(db, cid), role="client", now=T0)
    p = pub(db, aid)
    p.status, p.url, p.attempt_started_at = "published", "https://konkurent.ru/kak-vybrat/", T0 - timedelta(days=2)
    db.commit()
    plat_tg, alerts = Platform(), Alerts()
    publisher(Source(tg=FakeChannel(plat_tg, channel="tg")), FakeClock(), alerts, page_ok=lambda u: True).run_once()
    pt = pub(db, aid, "tg")
    assert pt.status == "failed" and "foreign_host" in pt.last_reason and plat_tg.calls == 0 and len(alerts) == 1


def test_article_change_resets_variants_and_variant_change_resets_only_itself(db):
    cid = make_client(db)
    aid = new_article(db, cid, variants=[variant("tg"), variant("vk")])
    for v in db.scalars(select(ArticleVariant).where(ArticleVariant.article_id == aid)):
        c.approve_variant(db, cid, aid, v.channel, v.content_sha256, user_id=None, role="client", now=T0)
    db.commit()
    imp(db, cid, variants=[variant("tg", "Новый анонс {{article_url}}"), variant("vk")])
    vs = {v.channel: v for v in db.scalars(select(ArticleVariant).where(ArticleVariant.article_id == aid)
                                           .execution_options(populate_existing=True))}
    assert vs["tg"].approved_sha256 is None and vs["vk"].approved_sha256 == vs["vk"].content_sha256
    assert db.get(Article, aid, populate_existing=True).status == "approved"
    imp(db, cid, body="v2", variants=[variant("tg", "Новый анонс {{article_url}}"), variant("vk")])
    vs = {v.channel: v for v in db.scalars(select(ArticleVariant).where(ArticleVariant.article_id == aid)
                                           .execution_options(populate_existing=True))}
    assert vs["vk"].approved_sha256 is None


def test_channel_limit_is_separate_from_site_limit(db):
    cid = make_client(db, internal=True)
    ids = [new_article(db, cid, slug="st-%d" % i, variants=[variant("tg")]) for i in range(3)]
    for aid in ids:
        v = db.scalar(select(ArticleVariant).where(ArticleVariant.article_id == aid))
        c.approve_variant(db, cid, aid, "tg", v.content_sha256, user_id=consent(db, cid), role="client", now=T0)
    db.commit()
    plat_site, plat_tg, clock = Platform(), Platform(), FakeClock()
    source = Source(site=FakeChannel(plat_site), tg=FakeChannel(plat_tg, channel="tg", auto=False))
    for _ in range(4):
        publisher(source, clock, page_ok=lambda u: True).run_once()
    # счетчики свои: два анонса не съели предел сайта. Канал автоматических анонсов идет в темпе сайта, 2 в сутки
    assert plat_site.calls == 2 and plat_tg.calls == 2


def test_decline_channel_removes_unstarted_row(db):
    cid = make_client(db)
    aid = new_article(db, cid, variants=[variant("tg")])
    assert c.decline_channel(db, cid, aid, "tg", user_id=None, role="client", now=T0)
    db.commit()
    assert pub(db, aid, "tg") is None and imp(db, cid, variants=[variant("tg")]).status == "unchanged"
    assert pub(db, aid, "tg") is None  # повторный импорт того же варианта строку не возвращает


def test_variant_started_refuses_new_variant_hash(db):
    cid = make_client(db)
    aid = new_article(db, cid, variants=[variant("tg")])
    p = pub(db, aid, "tg")
    p.status = "published"
    db.commit()
    r = imp(db, cid, variants=[variant("tg", "Другой {{article_url}}")])
    assert r.status == "refused" and r.refused_channels == ("tg",)


# ---------- секрет, токены, блог ----------

def test_marker_secret_required_and_token_matches_wordpress_marker():
    with pytest.raises(MarkerSecretMissing):
        marker_secret_from_env({})
    with pytest.raises(MarkerSecretMissing):
        marker_secret_from_env({"ECHO_MARKER_SECRET": "c2hvcnQ"})
    import base64

    raw = base64.urlsafe_b64encode(SECRET).decode().rstrip("=")
    assert marker_secret_from_env({"ECHO_MARKER_SECRET": raw}) == SECRET
    from echo_api.publishing.wordpress import WordPressAdapter, WordPressCredentials

    wp = WordPressAdapter(WordPressCredentials("https://kuhni.ru", "u", "aaaa bbbb cccc dddd eeee ffff"),
                          marker_secret=SECRET)
    key = "echo-%s-%s" % (uuid.uuid4(), uuid.uuid4())
    assert wp._token(key) == token(SECRET, key)
    wp.close()
    with pytest.raises(ValueError):
        Publisher(session_factory, Source(), secret=b"short")


def test_host_belongs():
    assert host_belongs("https://blog.kuhni.ru/a/", "https://www.kuhni.ru")
    assert host_belongs("https://kuhni.ru/a/", "https://kuhni.ru")
    assert not host_belongs("https://evilkuhni.ru/a/", "https://kuhni.ru")
    assert not host_belongs("https://kuhni.ru.evil.com/a/", "https://kuhni.ru")


def test_blog_channel_and_export_map(db):
    from echo_api.publishing.channels import BlogChannel

    cid = make_client(db)
    aid = new_article(db, cid, publish_after=T0 - timedelta(days=1))
    new_article(db, cid, slug="drugaya", body="x", publish_after=T0 - timedelta(minutes=1))  # не вышла: не в карте
    db.get(Client, cid).site_daily_limit = 1
    db.commit()
    publisher(Source(site=BlogChannel("blog.kuhni.ru")), FakeClock()).run_once()
    p = pub(db, aid)
    assert p.url == "https://blog.kuhni.ru/kak-vybrat/"
    assert blog_export_map(db, cid, "blog.kuhni.ru") == {"kak-vybrat": db.get(Article, aid).content_sha256}


def test_client_isolation_in_human_actions(db):
    a, b = make_client(db, "a", "https://a.ru"), make_client(db, "b", "https://b.ru")
    aid = new_article(db, a)
    p = pub(db, aid)
    p.status = "failed"
    db.commit()
    assert not c.retry_failed(db, b, p.id, user_id=None, role="admin", now=T0)
    assert not c.approve_article(db, b, aid, db.get(Article, aid).content_sha256, user_id=None, role="client", now=T0)


def test_schema_has_lock_function(db):
    assert db.execute(text("SELECT pg_try_advisory_xact_lock(95, hashtext('x'))")).scalar() is True


# ---------- прослойки площадок и запуск ----------

def _out(channel="site"):
    from echo_api.publishing.base import Outgoing

    return Outgoing(key="echo-%s-%s" % (uuid.uuid4(), uuid.uuid4()), channel=channel, slug="kak-vybrat",
                    title="Заголовок", body="<p>x</p>", published_on="2026-12-10",
                    content_sha256=hashlib.sha256(b"<p>x</p>").hexdigest())


def test_wordpress_channel_passes_payload_and_reconcile_time():
    from echo_api.publishing.channels import WordPressChannel

    calls = []

    class Stub:
        def publish(self, payload):
            calls.append(("publish", payload.key, payload.slug, payload.html, payload.excerpt))
            return Published("7", "https://kuhni.ru/kak-vybrat/", "publish")

        def reconcile(self, key, slug, *, attempt_started_at, now):
            calls.append(("reconcile", key, slug, attempt_started_at, now))
            return Reconciled(NOT_FOUND)

        def close(self):
            calls.append(("close",))

    ch = WordPressChannel(Stub(), "https://www.Kuhni.ru/")
    item = replace(_out(), description=' Тег <title> & "заголовок" ')
    assert ch.target() == "wordpress:www.kuhni.ru" and ch.auto_reconcile and ch.ready() == ""
    assert ch.publish(item).external_id == "7"
    ch.reconcile(item, attempt_started_at=T0, now=T0 + timedelta(minutes=11))
    ch.close()
    assert calls[0] == ("publish", item.key, "kak-vybrat", "<p>x</p>", 'Тег &lt;title&gt; &amp; "заголовок"')
    assert calls[1] == ("reconcile", item.key, "kak-vybrat", T0, T0 + timedelta(minutes=11)) and calls[2] == ("close",)


@pytest.mark.parametrize("status,exc", [("retry", NotSent), ("failed", Rejected), ("unknown", Unknown)])
def test_tilda_channel_maps_statuses_to_outcomes(tmp_path, status, exc):
    from echo_api.publishers.base import PublishResult, Status
    from echo_api.publishers.tilda import HaltFlag
    from echo_api.publishers.tilda_session import AccountLock
    from echo_api.publishing.channels import TildaChannel

    halt = HaltFlag(tmp_path / "halt")
    ch = TildaChannel(lambda: None, halt, "123", lambda: AccountLock(tmp_path / "acc.lock"))
    ch._publisher.publish = lambda article: PublishResult(Status(status), reason="r")
    with pytest.raises(exc):
        ch.publish(_out())
    assert not ch.auto_reconcile and ch.target() == "tilda:123" and ch.ready() == ""
    halt.set("interface_changed")
    assert ch.ready() == "tilda_halted"


def test_tilda_channel_busy_account_is_not_sent_and_reconcile_error(tmp_path):
    """Учетка занята другим вызовом: публикация NotSent (повтор позже, браузер не запускался), сверка ReconcileError."""
    from echo_api.publishers.tilda import HaltFlag
    from echo_api.publishers.tilda_session import AccountLock
    from echo_api.publishing.base import ReconcileError
    from echo_api.publishing.channels import TildaChannel

    starts = []
    lock = lambda: AccountLock(tmp_path / "acc.lock")  # noqa: E731
    ch = TildaChannel(lambda: starts.append(1), HaltFlag(tmp_path / "halt"), "1", lock)
    with AccountLock(tmp_path / "acc.lock"):
        with pytest.raises(NotSent, match="account_busy"):
            ch.publish(_out())
        with pytest.raises(ReconcileError):
            ch.reconcile(_out(), attempt_started_at=T0, now=T0 + timedelta(minutes=11))
    assert starts == []


def test_tilda_channel_published_without_url_is_unknown(tmp_path):
    from echo_api.publishers.base import PublishResult, Status
    from echo_api.publishers.tilda import HaltFlag
    from echo_api.publishers.tilda_session import AccountLock
    from echo_api.publishing.channels import TildaChannel

    ch = TildaChannel(lambda: None, HaltFlag(tmp_path / "halt"), "1", lambda: AccountLock(tmp_path / "acc.lock"))
    ch._publisher.publish = lambda article: PublishResult(Status.PUBLISHED, external_id="9", url=None)
    with pytest.raises(Unknown):
        ch.publish(_out())
    ch._publisher.publish = lambda article: PublishResult(Status.PUBLISHED, external_id="9", url="https://k.ru/tpost/9-a")
    assert ch.publish(_out()).url == "https://k.ru/tpost/9-a"


def test_cli_refuses_without_secret_and_run_publishes_nothing_live(db, monkeypatch, capsys):
    import base64

    from echo_api.publishing.__main__ import main

    monkeypatch.delenv("ECHO_MARKER_SECRET", raising=False)
    assert main(["run"]) == 2
    cid = make_client(db)
    aid = new_article(db, cid)
    monkeypatch.setenv("ECHO_MARKER_SECRET", base64.urlsafe_b64encode(SECRET).decode().rstrip("="))
    assert main(["run"]) == 0
    assert pub(db, aid).status == "pending"
    assert main(["status"]) == 0 and "pending 1" in capsys.readouterr().out


def test_broken_client_does_not_stop_others_or_alerts(db):
    a, b = make_client(db, "a", "https://a.ru"), make_client(db, "b", "https://b.ru")
    first, second = sorted([a, b])
    aa = new_article(db, first)
    p = pub(db, aa)
    p.status, p.alert_pending, p.last_reason = "failed", True, "401"
    db.commit()
    bb = new_article(db, second, slug="drugaya")
    plat, alerts = Platform(), Alerts()

    def broken(client_id):
        if client_id == first:
            raise ValueError("неверный адрес сайта")
        return FakeChannel(plat)

    publisher(Source(site=broken), FakeClock(), alerts).run_once()
    assert pub(db, bb).status == "published" and len(alerts) == 1


def test_halt_during_run_stops_next_claims(db):
    cid = make_client(db)
    a1, a2 = new_article(db, cid, slug="st-1"), new_article(db, cid, slug="st-2")
    plat = Platform(["reject"])
    ch = FakeChannel(plat)
    orig = ch.publish

    def publish_and_halt(item):
        ch._ready = "tilda_halted"
        return orig(item)

    ch.publish = publish_and_halt
    alerts = Alerts()
    publisher(Source(site=ch), FakeClock(), alerts).run_once()
    assert plat.calls == 1 and len(alerts) == 1
    assert sorted([pub(db, a1).status, pub(db, a2).status]) == ["failed", "pending"]


@pytest.mark.send_hours
def test_page_never_ok_fails_after_24_day_checks_with_one_alert(db):
    cid = make_client(db, channel_daily_limit=2)
    aid = new_article(db, cid, variants=[variant("tg")])
    var = db.scalar(select(ArticleVariant).where(ArticleVariant.article_id == aid))
    c.approve_variant(db, cid, aid, "tg", var.content_sha256, user_id=consent(db, cid), role="client", now=T0)
    p = pub(db, aid)
    p.status, p.url = "published", "https://kuhni.ru/kak-vybrat/"
    db.commit()
    plat, clock, alerts = Platform(), FakeClock(), Alerts()
    for _ in range(50):
        publisher(Source(tg=FakeChannel(plat, channel="tg")), clock, alerts, page_ok=lambda u: False).run_once()
        clock.advance(hours=1)
    pt = pub(db, aid, "tg")
    assert pt.status == "failed" and pt.last_reason == "article_page_not_ok_24_checks" and plat.calls == 0
    assert len(alerts) == 1


def test_resolve_rejects_url_with_newline(db):
    cid = make_client(db)
    aid = new_article(db, cid)
    p = pub(db, aid)
    p.status = "unknown"
    db.commit()
    with pytest.raises(c.ContentError):
        c.resolve_unknown(db, cid, p.id, "published", user_id=None, role="admin", now=T0, url="https://k.ru/p\n")


# ---------- Telegram через публикатор (решение 47: адаптер без состояния) ----------

def _tg_setup(db, script=()):
    from test_telegram_publisher import TEMPLATE, TOKEN, FakeTelegram

    from echo_api.publishing.channels import TelegramChannel
    from echo_api.telegram_publisher import TelegramApi, TelegramConfig

    cid = make_client(db, channel_daily_limit=2)
    aid = new_article(db, cid, variants=[c.ImportedVariant("tg", TEMPLATE, sha("tg" + TEMPLATE))])
    c.approve_variant(db, cid, aid, "tg", sha("tg" + TEMPLATE),
                      user_id=consent(db, cid, "-1001234567890"), role="client", now=T0)
    p = pub(db, aid)
    p.status, p.url, p.attempt_started_at = "published", "https://kuhni.ru/kak-vybrat/", T0 - timedelta(days=2)
    db.commit()
    fake = FakeTelegram(script)
    ch = TelegramChannel(TelegramApi(TelegramConfig(TOKEN), fake.transport), "-1001234567890", SECRET)
    return cid, aid, fake, ch


def test_telegram_variant_goes_out_exactly_as_rendered(db):
    cid, aid, fake, ch = _tg_setup(db)
    alerts = Alerts()
    publisher(Source(tg=ch), FakeClock(), alerts, page_ok=lambda u: True).run_once()
    pt = pub(db, aid, "tg")
    key = channel_key(cid, aid, "tg")
    assert pt.status == "published" and pt.external_id == "100" and pt.url == "https://t.me/c/1234567890/100"
    sent = fake.payloads[0]
    assert sent["link_preview_options"]["url"].endswith("utm_content=%s" % token(SECRET, key))
    assert sent["text"].count("https://kuhni.ru/kak-vybrat/?utm_source=tg") == 1 and "**" not in sent["text"]
    assert pt.target == "-1001234567890" and not alerts


@pytest.mark.parametrize("script,status,calls", [
    (["accept_then_timeout"], "unknown", 1),   # пост вышел, ответа нет: человек, автоповтора нет
    (["400"], "failed", 1),
    (["429", "429", "429"], "failed", 3),        # 3 попытки всего
    (["connect_error"], "published", 2),       # соединение не установилось: повтор, один пост
])
def test_telegram_outcomes_through_publisher(db, script, status, calls):
    cid, aid, fake, ch = _tg_setup(db, script)
    clock = FakeClock()
    for _ in range(6):
        publisher(Source(tg=ch), clock, page_ok=lambda u: True).run_once()
        clock.advance(hours=2)
    assert pub(db, aid, "tg").status == status and len(fake.calls) == calls
    assert len(fake.posts) == (1 if status in ("unknown", "published") else 0)


def test_telegram_rejects_text_without_our_token_link(db):
    from echo_api.publishing.base import Outgoing

    _cid, _aid, fake, ch = _tg_setup(db)
    key = "echo-%s-%s-tg" % (uuid.uuid4(), uuid.uuid4())
    link = "https://kuhni.ru/kak-vybrat/?utm_source=tg&utm_medium=social&utm_campaign=echo&utm_content=" + "0" * 24
    text_ = "Анонс " * 50 + link
    with pytest.raises(Rejected):
        ch.publish(Outgoing(key=key, channel="tg", slug="a", title="t", body=text_, published_on="2026-12-10",
                            article_url="https://kuhni.ru/kak-vybrat/"))
    assert fake.calls == []


# ---------- проверки PR 133: сценарии ревьюеров ----------

class SlowChannel(FakeChannel):
    """Вызов площадки висит, пока его не отпустят; пост появляется в момент ответа площадки."""

    def __init__(self, plat, gate, started, **kw):
        super().__init__(plat, **kw)
        self.gate, self.started = gate, started

    def publish(self, item):
        self.started.set()
        self.gate.wait(20)
        return super().publish(item)


@pytest.mark.parametrize("single_run", [True, False])
def test_call_longer_than_10_min_and_second_run_is_one_post(db, single_run):
    """Проверка 1, B1: вызов дольше 10 минут и второй запуск. Держат две защиты, каждая отдельно:
    один запуск за раз (single_run) и отметка живости во время вызова (heartbeat)."""
    cid = make_client(db)
    aid = new_article(db, cid)
    plat, clock = Platform(), FakeClock()
    gate, started = threading.Event(), threading.Event()
    slow = SlowChannel(plat, gate, started)
    first = publisher(Source(site=slow), clock, single_run=single_run, heartbeat_every=0.02)
    t = threading.Thread(target=first.run_once)
    t.start()
    assert started.wait(5)
    clock.advance(minutes=11)
    time.sleep(0.2)  # отметка живости успевает обновиться по новым часам
    report = publisher(Source(site=FakeChannel(plat)), clock, single_run=single_run).run_once()
    gate.set()
    t.join(10)
    assert plat.count() == 1 and pub(db, aid).status == "published"
    if single_run:
        assert report.counts["busy"] == 1
    else:
        assert report.counts["stale_to_unknown"] == 0


def test_run_lock_is_released_after_run_and_after_crash(db):
    cid = make_client(db)
    new_article(db, cid)
    plat, clock = Platform(["crash_after_accept"]), FakeClock()
    with pytest.raises(SystemExit):
        publisher(Source(site=FakeChannel(plat)), clock).run_once()
    assert "busy" not in publisher(Source(site=FakeChannel(plat)), clock).run_once().counts


def test_html_changed_in_db_without_import_is_not_published(db):
    """Проверка 1, тест C: текст в базе изменен мимо импорта, хеш согласования тот же: не уходит."""
    cid = make_client(db)
    aid = new_article(db, cid)
    db.execute(text("UPDATE article SET html = '<p>НЕ СОГЛАСОВАНО</p>' WHERE id = :id"), {"id": aid})
    db.commit()
    plat, alerts = Platform(), Alerts()
    publisher(Source(site=FakeChannel(plat)), FakeClock(), alerts).run_once()
    p = pub(db, aid)
    assert plat.calls == 0 and p.status == "failed" and p.last_reason == "html_hash_mismatch" and len(alerts) == 1


def test_human_not_published_on_auto_platform_reconciles_before_repost(db):
    """Проверка 1, тест E: человек подтвердил «не вышло», а пост есть: сверка перед повтором, второго поста нет."""
    cid = make_client(db)
    u = make_user(db)
    aid = new_article(db, cid)
    plat, clock = Platform(["timeout_after_accept"]), FakeClock()
    publisher(Source(site=FakeChannel(plat)), clock).run_once()
    clock.advance(minutes=3)
    assert c.resolve_unknown(db, cid, pub(db, aid).id, "not_published", user_id=u, role="admin", now=clock(),
                             confirmed=True)
    db.commit()
    publisher(Source(site=FakeChannel(plat)), clock).run_once()  # сверка раньше 10 минут: ждет
    assert plat.calls == 1 and pub(db, aid).status == "pending"
    clock.advance(minutes=10)
    publisher(Source(site=FakeChannel(plat)), clock).run_once()
    p = pub(db, aid)
    assert plat.count() == 1 and plat.calls == 1 and p.status == "published" and p.last_reason == "reconciled_found"


def test_post_that_differs_after_readback_waits_for_human_and_is_not_auto_reconciled(db):
    """Решение 823: запись создана, но обложки или картинок на сайте нет. Автосверка нашла бы запись по метке и
    поставила бы «вышла» с тем же расхождением, поэтому строка сразу ждет человека и сверка ее не берет."""
    cid = make_client(db)
    aid = new_article(db, cid)
    plat, clock = Platform(["differs"]), FakeClock()
    ch = FakeChannel(plat, auto=True)
    publisher(Source(site=ch), clock).run_once()
    p = pub(db, aid)
    assert p.status == "unknown" and p.needs_human is True and p.maybe_posted is True
    assert p.external_id and p.url == "https://kuhni.ru/kak-vybrat/" and "отличается" in p.last_reason
    clock.advance(minutes=30)
    publisher(Source(site=ch), clock).run_once()
    p = pub(db, aid)
    assert ch.reconciles == 0 and plat.calls == 1 and p.status == "unknown" and p.needs_human is True


def test_human_not_published_when_really_absent_posts_once(db):
    cid = make_client(db)
    u = make_user(db)
    aid = new_article(db, cid)
    plat, clock = Platform(["late"]), FakeClock()  # пост так и не появится
    publisher(Source(site=FakeChannel(plat)), clock).run_once()
    clock.advance(minutes=20)
    p = pub(db, aid)
    p.needs_human = True  # человек решает раньше сверки
    db.commit()
    c.resolve_unknown(db, cid, p.id, "not_published", user_id=u, role="admin", now=clock(), confirmed=True)
    db.commit()
    publisher(Source(site=FakeChannel(plat)), clock).run_once()
    assert plat.count() == 1 and plat.calls == 2 and pub(db, aid).status == "published"


def test_limit_counts_unknown_resolved_as_failed(db):
    """Проверка 1, тест F: человек отметил «ошибка» по unknown, а пост вышел: предел его все равно считает."""
    cid = make_client(db, internal=True)
    u = make_user(db)
    ids = [new_article(db, cid, slug="s-%d" % i, publish_after=T0 - timedelta(minutes=10 - i)) for i in range(4)]
    plat, clock = Platform(["timeout_after_accept", "timeout_after_accept"]), FakeClock()
    publisher(Source(site=FakeChannel(plat, auto=False)), clock).run_once()
    for a in ids[:2]:
        assert c.resolve_unknown(db, cid, pub(db, a).id, "failed", user_id=u, role="admin", now=clock())
        db.commit()
    clock.advance(minutes=30)
    publisher(Source(site=FakeChannel(plat, auto=False)), clock).run_once()
    assert plat.count() == 2


def test_auto_retry_after_not_found_is_announced(db):
    cid = make_client(db)
    aid = new_article(db, cid)
    plat, clock, alerts = Platform(["late"]), FakeClock(), Alerts()
    publisher(Source(site=FakeChannel(plat)), clock, alerts).run_once()
    clock.advance(minutes=11)
    publisher(Source(site=FakeChannel(plat)), clock, alerts).run_once()
    assert pub(db, aid).status == "published" and len(alerts) == 2
    assert "повтор" in alerts[1] and "не нашла" in alerts[1]


def test_site_url_with_query_gets_marks_with_ampersand(db):
    """Проверка 1, тест G: WordPress без ЧПУ отдает https://сайт/?p=123."""
    cid = make_client(db)
    aid = new_article(db, cid, variants=[variant("tg")])
    var = db.scalar(select(ArticleVariant).where(ArticleVariant.article_id == aid))
    c.approve_variant(db, cid, aid, "tg", var.content_sha256, user_id=consent(db, cid), role="client", now=T0)
    p = pub(db, aid)
    p.status, p.url, p.attempt_started_at = "published", "https://kuhni.ru/?p=123", T0 - timedelta(days=2)
    db.commit()
    tg = FakeChannel(Platform(), channel="tg", auto=False)
    publisher(Source(tg=tg), FakeClock(), page_ok=lambda u: True).run_once()
    assert pub(db, aid, "tg").status == "published"
    assert "https://kuhni.ru/?p=123&utm_source=tg&utm_medium=social" in tg.items[0].body


def test_manual_channel_is_not_claimed_and_marked_by_human(db):
    cid = make_client(db)
    aid = new_article(db, cid, variants=[variant("dzen")])
    var = db.scalar(select(ArticleVariant).where(ArticleVariant.article_id == aid))
    c.approve_variant(db, cid, aid, "dzen", var.content_sha256, user_id=None, role="client", now=T0)
    p = pub(db, aid)
    p.status, p.url, p.attempt_started_at = "published", "https://kuhni.ru/kak-vybrat/", T0 - timedelta(days=2)
    db.commit()
    pd = pub(db, aid, "dzen")
    assert pd.mode == "manual"
    dz = FakeChannel(Platform(), channel="dzen")
    publisher(Source(dzen=dz), FakeClock(), page_ok=lambda u: True).run_once()
    assert dz.items == [] and pub(db, aid, "dzen").status == "pending"
    shown = c.manual_text(db, cid, pd.id, secret=SECRET)
    assert "utm_source=dzen" in shown and token(SECRET, channel_key(cid, aid, "dzen")) in shown
    assert c.mark_manual_published(db, cid, pd.id, url="https://dzen.ru/a/xyz", user_id=None, role="client", now=T0,
                                   secret=SECRET)
    db.commit()
    pd = pub(db, aid, "dzen")
    assert pd.status == "published" and pd.published_sha256 == sha(shown)


def test_article_with_publication_cannot_be_deleted(db):
    from sqlalchemy.exc import IntegrityError

    cid = make_client(db)
    aid = new_article(db, cid)
    db.execute(text("UPDATE publication SET status = 'published' WHERE article_id = :a"), {"a": aid})
    db.commit()
    with pytest.raises(IntegrityError):
        db.execute(text("DELETE FROM article WHERE id = :a"), {"a": aid})
        db.flush()
    db.rollback()


def test_unexpected_exception_text_is_not_stored(db):
    cid = make_client(db)
    aid = new_article(db, cid)

    class Leaky(FakeChannel):
        def publish(self, item):
            raise RuntimeError("Authorization: Basic c2VjcmV0")

    alerts = Alerts()
    publisher(Source(site=Leaky(Platform(), auto=False)), FakeClock(), alerts).run_once()
    p = pub(db, aid)
    assert p.status == "unknown" and p.last_reason == "RuntimeError" and "Basic" not in alerts[0]


@pytest.mark.parametrize("prefix", ["👉", "Подробнее: ", "→ ", "(", "["])
def test_telegram_link_after_emoji_or_colon_is_accepted(db, prefix):
    from test_telegram_publisher import TEMPLATE

    tmpl = TEMPLATE.replace("{{article_url}}", prefix + "{{article_url}}")
    cid, aid, fake, ch = _tg_setup(db)
    var = db.scalar(select(ArticleVariant).where(ArticleVariant.article_id == aid))
    var.body, var.body_sha256 = tmpl, sha(tmpl)
    db.commit()
    publisher(Source(tg=ch), FakeClock(), page_ok=lambda u: True).run_once()
    assert pub(db, aid, "tg").status == "published" and len(fake.posts) == 1


# ---------- /code-review по правкам: начатые failed, сверка перед повтором, зависший вызов ----------

def _unknown_then_human_failed(db, cid, aid, u, clock):
    plat = Platform(["timeout_after_accept"])
    publisher(Source(site=FakeChannel(plat, auto=False), tg=FakeChannel(Platform(), channel="tg", auto=False)),
              clock).run_once()
    p = pub(db, aid)
    assert p.status == "unknown" and p.maybe_posted
    assert c.resolve_unknown(db, cid, p.id, "failed", user_id=u, role="admin", now=clock())
    db.commit()
    return plat


def test_failed_after_unknown_counts_as_started_for_import_and_decline(db):
    cid = make_client(db)
    u = make_user(db)
    aid = new_article(db, cid)
    _unknown_then_human_failed(db, cid, aid, u, FakeClock())
    r = imp(db, cid, body="v2")
    assert r.status == "refused" and r.reason == "article_failed"
    tg = c.ImportedVariant("tg", "Анонс {{article_url}}", sha("x"))
    # строка канала, побывавшая в unknown, не удаляется ни кнопкой, ни импортом без варианта
    imp(db, cid, variants=[tg])
    pt = pub(db, aid, "tg")
    pt.status, pt.maybe_posted = "failed", True
    db.commit()
    assert not c.decline_channel(db, cid, aid, "tg", user_id=u, role="client", now=T0)
    r = imp(db, cid, variants=[])
    assert r.refused_channels == ("tg",) and pub(db, aid, "tg") is not None


def test_failed_without_unknown_does_not_use_limit(db):
    cid = make_client(db, site_daily_limit=1)
    a1 = new_article(db, cid, slug="st-1", publish_after=T0 - timedelta(minutes=2))
    plat, clock = Platform(["429", "429", "429"]), FakeClock()
    for _ in range(4):
        publisher(Source(site=FakeChannel(plat)), clock).run_once()
        clock.advance(hours=1)
    assert pub(db, a1).status == "failed" and not pub(db, a1).maybe_posted and plat.count() == 0
    a2 = new_article(db, cid, slug="st-2")  # те же сутки, лимит 1: отказ без отправки места не занял
    publisher(Source(site=FakeChannel(plat)), clock).run_once()
    assert pub(db, a2).status == "published" and plat.count() == 1


def test_retry_failed_after_unknown_reconciles_first(db):
    cid = make_client(db)
    u = make_user(db)
    aid = new_article(db, cid)
    clock = FakeClock()
    plat = _unknown_then_human_failed(db, cid, aid, u, clock)
    assert c.retry_failed(db, cid, pub(db, aid).id, user_id=u, role="admin", now=clock())
    db.commit()
    assert pub(db, aid).reconcile_first
    clock.advance(minutes=30)
    publisher(Source(site=FakeChannel(plat)), clock).run_once()  # площадка с автосверкой: пост найден, не повторен
    assert plat.count() == 1 and plat.calls == 1 and pub(db, aid).status == "published"


def test_reconcile_first_error_returns_to_queue_then_fails_with_alert(db):
    cid = make_client(db, site_daily_limit=1)
    u = make_user(db)
    aid = new_article(db, cid, publish_after=T0 - timedelta(minutes=1))
    other = new_article(db, cid, slug="drugaya")
    clock = FakeClock()
    plat = Platform(["timeout_after_accept"])
    publisher(Source(site=FakeChannel(plat, auto=False)), clock).run_once()
    clock.advance(minutes=30)
    c.resolve_unknown(db, cid, pub(db, aid).id, "not_published", user_id=u, role="admin", now=clock(), confirmed=True)
    db.commit()
    plat.reconcile_error = True
    alerts = Alerts()
    for _ in range(3):
        publisher(Source(site=FakeChannel(plat)), clock, alerts).run_once()
        clock.advance(minutes=31)
    p = pub(db, aid)
    assert p.status == "pending" and p.reconcile_errors >= 2 and plat.calls == 1 and not alerts
    assert pub(db, other).status == "pending"  # прошлая попытка могла дойти: место в сутках занято, лимит 1 не превышен
    for _ in range(6):
        clock.advance(minutes=31)
        publisher(Source(site=FakeChannel(plat)), clock, alerts).run_once()
    p = pub(db, aid)
    assert p.status == "failed" and "reconcile_first_failing" in p.last_reason and len(alerts) == 1
    assert plat.count() == 1 and pub(db, other).status in ("published", "pending")


def test_reconcile_first_waits_10_min_after_stall_detection(db):
    cid = make_client(db)
    u = make_user(db)
    aid = new_article(db, cid)
    plat, clock = Platform(["crash_after_accept"]), FakeClock()
    with pytest.raises(SystemExit):
        publisher(Source(site=FakeChannel(plat)), clock).run_once()
    clock.advance(minutes=11)
    publisher(Source(site=FakeChannel(plat, auto=False)), clock).run_once()  # обнаружили: unknown, сверка с T0+21
    clock.advance(minutes=1)
    c.resolve_unknown(db, cid, pub(db, aid).id, "not_published", user_id=u, role="admin", now=clock(), confirmed=True)
    db.commit()
    ch = FakeChannel(plat)
    clock.advance(minutes=3)  # T0+15: сверять рано, сайт мог дописывать
    publisher(Source(site=ch), clock).run_once()
    assert ch.reconciles == 0 and plat.calls == 1 and pub(db, aid).status == "pending"
    clock.advance(minutes=7)  # T0+22
    publisher(Source(site=ch), clock).run_once()
    assert ch.reconciles == 1 and plat.count() == 1 and pub(db, aid).status == "published"


def test_hung_call_is_reported_by_busy_run_and_still_one_post(db, monkeypatch):
    from echo_api.publishing import publisher as P

    monkeypatch.setattr(P, "HEARTBEAT_MAX", 0.1)
    cid = make_client(db)
    aid = new_article(db, cid)
    plat, clock, alerts = Platform(), FakeClock(), Alerts()
    gate, started = threading.Event(), threading.Event()
    t = threading.Thread(target=publisher(Source(site=SlowChannel(plat, gate, started)), clock, alerts,
                                          heartbeat_every=0.02).run_once)
    t.start()
    assert started.wait(5)
    time.sleep(0.3)  # отметка живости перестала обновляться
    clock.advance(minutes=11)
    report = publisher(Source(site=FakeChannel(plat)), clock, alerts).run_once()
    assert report.counts["busy"] == 1 and pub(db, aid).status == "unknown" and len(alerts) == 1
    gate.set()
    t.join(10)
    assert plat.count() == 1 and pub(db, aid).status == "published"


def test_manual_rows_do_not_touch_adapter_source(db):
    cid = make_client(db)
    aid = new_article(db, cid, variants=[variant("vk")])
    plat = Platform()

    def source(client_id):
        return FakeChannel(plat)

    class Strict(Source):
        def get(self, db_, client_id, channel):
            if channel != "site":
                raise KeyError(channel)
            return source(client_id)

    report = publisher(Strict(), FakeClock()).run_once()
    assert pub(db, aid).status == "published" and not any(k.startswith("client_error") for k in report.counts)


def test_telegram_link_inside_foreign_url_is_rejected(db):
    from test_telegram_publisher import TEMPLATE

    cid, aid, fake, ch = _tg_setup(db)
    var = db.scalar(select(ArticleVariant).where(ArticleVariant.article_id == aid))
    tmpl = TEMPLATE.replace("{{article_url}}", "https://evil.example/go?u=x,{{article_url}}")
    var.body, var.body_sha256 = tmpl, sha(tmpl)
    db.commit()
    publisher(Source(tg=ch), FakeClock(), page_ok=lambda u: True).run_once()
    assert pub(db, aid, "tg").status == "failed" and fake.calls == []


# ---------- проверка ChatGPT (хаб #137, Refs #95): параллельные операции и несогласованная версия ----------

class GatedReconcile(FakeChannel):
    """Сверка стоит на воротах (или спит), чтобы другие участники успели вмешаться в середине."""

    def __init__(self, plat, gate=None, started=None, nap=0.0, **kw):
        super().__init__(plat, **kw)
        self.gate, self.started, self.nap = gate, started, nap

    def reconcile(self, item, *, attempt_started_at, now):
        if self.started is not None:
            self.started.set()
        if self.gate is not None:
            self.gate.wait(10)
        if self.nap:
            time.sleep(self.nap)
        return super().reconcile(item, attempt_started_at=attempt_started_at, now=now)


def test_run_parallel_reports_systemexit_and_hung_thread(db):
    """Сам помощник: упавший SystemExit и зависший поток не должны пропадать молча."""
    cid = make_client(db)
    new_article(db, cid)
    with pytest.raises(AssertionError, match="SystemExit"):
        run_parallel([publisher(Source(site=FakeChannel(Platform(["crash_after_accept"]))), FakeClock())])
    cid2 = make_client(db, "b", "https://b.ru")
    new_article(db, cid2)
    gate, started = threading.Event(), threading.Event()
    slow = SlowChannel(Platform(), gate, started)
    threads = []
    try:
        with pytest.raises(AssertionError, match="не завершился"):
            run_parallel([publisher(Source(site=slow), FakeClock())], timeout=0.3, threads_out=threads)
    finally:
        gate.set()
        for t in threads:  # не оставляем поток писать в базу во время очистки следующего теста
            t.join(15)
        assert not any(t.is_alive() for t in threads)


def test_unlocked_parallel_runs_respect_site_limit(db):
    """Без общей блокировки запуска предел 2 в сутки держит только захват под блокировкой клиента."""
    cid = make_client(db, internal=True)
    for i in range(6):
        new_article(db, cid, slug="st-%d" % i)
    plat, clock = Platform(delay=0.03), FakeClock()
    run_parallel([publisher(Source(site=FakeChannel(plat)), clock, single_run=False) for _ in range(6)])
    worst, total = posts_per_window(db, cid)
    assert plat.calls == 2 and plat.count() == 2 and worst <= 2 and total == 2


@pytest.mark.parametrize("script, calls, retries", [(["timeout_after_accept"], 1, 0), (["late"], 2, 1)])
def test_unlocked_parallel_reconcile_gives_one_post(db, script, calls, retries):
    """Четыре запуска без общей блокировки сверяют одну строку unknown одновременно: пост найден или ровно один
    автоповтор, а не по одному на запуск."""
    cid = make_client(db)
    aid = new_article(db, cid)
    plat, clock = Platform(script), FakeClock()
    publisher(Source(site=FakeChannel(plat)), clock).run_once()
    assert pub(db, aid).status == "unknown"
    clock.advance(minutes=11)
    run_parallel([publisher(Source(site=GatedReconcile(plat, nap=0.2)), clock, single_run=False) for _ in range(4)])
    p = pub(db, aid)
    assert p.status == "published" and plat.count() == 1 and plat.calls == calls
    assert p.auto_retries_from_unknown == retries


def test_import_waits_for_claim_and_is_refused_after_it(db):
    """Новая версия приходит, пока идет захват: импорт ждет, потом получает отказ, уходит согласованная версия."""
    cid = make_client(db)
    aid = new_article(db, cid, body="v1")
    entered, release = threading.Event(), threading.Event()
    got = []

    class Slow(FakeChannel):
        def target(self):  # внутри транзакции захвата под блокировкой клиента
            entered.set()
            release.wait(10)
            return "kuhni.ru"

    plat = Platform()
    ch = Slow(plat)
    t = threading.Thread(target=publisher(Source(site=ch), FakeClock()).run_once)
    t.start()
    assert entered.wait(10)

    def new_version():
        with session_factory()() as s:
            got.append(imp(s, cid, body="v2"))

    t2 = threading.Thread(target=new_version)
    t2.start()
    time.sleep(0.3)
    assert got == []  # импорт ждет блокировку клиента
    release.set()
    t.join(10)
    t2.join(10)
    assert got[0].status == "refused" and got[0].reason in ("article_publishing", "article_published")
    assert plat.count() == 1 and ch.items[0].body == "<p>v1</p>"
    assert db.get(Article, aid, populate_existing=True).html == "<p>v1</p>"
    assert pub(db, aid).published_sha256 == sha("<p>v1</p>")


def test_claim_waits_for_import_and_does_not_send_reset_version(db):
    """Импорт новой версии начался раньше захвата и держит блокировку: захват после него видит сброс согласования."""
    cid = make_client(db)
    aid = new_article(db, cid, body="v1")
    plat = Platform()
    with session_factory()() as s:
        imp_result = c.import_article(s, cid, c.ImportedArticle(
            slug="kak-vybrat", title="Как выбрать кухню: таблица размеров", html="<p>v2</p>",
            content_sha256=sha("kak-vybrat" + "v2"), merge_sha=MERGE, variants=()), now=T0)
        t = threading.Thread(target=publisher(Source(site=FakeChannel(plat)), FakeClock()).run_once)
        t.start()
        time.sleep(0.4)
        assert t.is_alive() and plat.calls == 0  # захват ждет коммита импорта
        s.commit()
    t.join(10)
    assert imp_result.status == "updated" and plat.calls == 0
    art = db.get(Article, aid, populate_existing=True)
    assert art.status == "in_review" and art.approved_sha256 is None and pub(db, aid).status == "pending"


def test_human_not_published_during_reconcile_still_one_post(db):
    """Человек нажал «не вышло» в середине автоматической сверки, а пост на площадке есть: итог один пост."""
    cid = make_client(db)
    u = make_user(db)
    aid = new_article(db, cid)
    plat, clock = Platform(["timeout_after_accept"]), FakeClock()
    publisher(Source(site=FakeChannel(plat)), clock).run_once()
    clock.advance(minutes=11)
    gate, started = threading.Event(), threading.Event()
    ch = GatedReconcile(plat, gate, started)
    t = threading.Thread(target=publisher(Source(site=ch), clock).run_once)
    t.start()
    assert started.wait(10)
    assert c.resolve_unknown(db, cid, pub(db, aid).id, "not_published", user_id=u, role="admin", now=clock(),
                             confirmed=True)
    db.commit()
    gate.set()
    t.join(15)
    assert not t.is_alive()
    p = pub(db, aid)
    assert p.status == "published" and plat.count() == 1 and plat.calls == 1


def test_human_published_during_reconcile_is_not_overwritten_by_not_found(db):
    """Человек отметил «вышло» с адресом, пока сверка шла и вернула «не найден»: решение человека не затирается,
    автоповтора и второго вызова нет."""
    cid = make_client(db)
    u = make_user(db)
    aid = new_article(db, cid)
    plat, clock = Platform(["late"]), FakeClock()
    publisher(Source(site=FakeChannel(plat)), clock).run_once()
    clock.advance(minutes=11)
    gate, started = threading.Event(), threading.Event()
    t = threading.Thread(target=publisher(Source(site=GatedReconcile(plat, gate, started)), clock).run_once)
    t.start()
    assert started.wait(10)
    assert c.resolve_unknown(db, cid, pub(db, aid).id, "published", user_id=u, role="admin", now=clock(),
                             url="https://kuhni.ru/kak-vybrat/")
    db.commit()
    gate.set()
    t.join(15)
    assert not t.is_alive()
    publisher(Source(site=FakeChannel(plat)), clock).run_once()
    p = pub(db, aid)
    assert p.status == "published" and p.auto_retries_from_unknown == 0 and plat.calls == 1


def test_not_found_while_paused_sends_nothing_until_resume_then_one_post(db):
    """Сверка вернула «не найден», клиент на паузе: сетевого вызова нет; после снятия паузы выходит ровно один пост."""
    cid = make_client(db)
    u = make_user(db)
    aid = new_article(db, cid)
    plat, clock = Platform(["late"]), FakeClock()
    publisher(Source(site=FakeChannel(plat)), clock).run_once()
    assert plat.calls == 1 and pub(db, aid).status == "unknown"
    c.set_pause(db, cid, user_id=u, role="client", reason="проверяем", now=clock())
    db.commit()
    clock.advance(minutes=11)
    ch = FakeChannel(plat)
    for _ in range(3):
        publisher(Source(site=ch), clock).run_once()
        clock.advance(hours=1)
    p = pub(db, aid)
    assert ch.reconciles >= 1 and plat.calls == 1 and p.status == "pending" and plat.count() == 0
    assert c.clear_pause(db, cid, user_id=u, role="client", now=clock())
    db.commit()
    for _ in range(3):
        publisher(Source(site=ch), clock).run_once()
    assert plat.calls == 2 and plat.count() == 1 and pub(db, aid).status == "published"


def test_found_while_paused_marks_published_without_new_call(db):
    """Пост нашелся, клиент на паузе: строка published по факту, нового вызова и повтора после паузы нет."""
    cid = make_client(db)
    u = make_user(db)
    aid = new_article(db, cid)
    plat, clock = Platform(["timeout_after_accept"]), FakeClock()
    publisher(Source(site=FakeChannel(plat)), clock).run_once()
    c.set_pause(db, cid, user_id=u, role="client", reason="пауза", now=clock())
    db.commit()
    clock.advance(minutes=11)
    publisher(Source(site=FakeChannel(plat)), clock).run_once()
    assert pub(db, aid).status == "published" and plat.calls == 1 and plat.count() == 1
    c.clear_pause(db, cid, user_id=u, role="client", now=clock())
    db.commit()
    publisher(Source(site=FakeChannel(plat)), clock).run_once()
    assert plat.calls == 1 and plat.count() == 1


# ---------- несогласованная версия: заголовок и вариант канала ----------

def test_title_only_change_through_import_resets_approval_and_is_not_published(db):
    """Заголовок входит в версию файла: смена только заголовка (текст тот же) возвращает статью на согласование."""
    cid = make_client(db)
    aid = new_article(db, cid)
    r = c.import_article(db, cid, c.ImportedArticle(
        slug="kak-vybrat", title="Другой заголовок статьи про кухни", html="<p>v1</p>",
        content_sha256=sha("kak-vybrat" + "v1" + "title2"), merge_sha=MERGE, variants=()), now=T0)
    db.commit()
    assert r.status == "updated"
    art = db.get(Article, aid, populate_existing=True)
    assert art.status == "in_review" and art.approved_sha256 is None and art.title.startswith("Другой")
    plat = Platform()
    publisher(Source(site=FakeChannel(plat)), FakeClock()).run_once()
    assert plat.calls == 0 and pub(db, aid).status == "pending"


def test_slug_change_is_a_new_article_and_keeps_old_one_untouched(db):
    """Slug задает идентичность статьи: другой slug это другая статья с другим ключом, старая не меняется."""
    cid = make_client(db)
    aid = new_article(db, cid, slug="old-slug")
    imp(db, cid, slug="new-slug")
    arts = {a.slug: a for a in db.scalars(select(Article).where(Article.client_id == cid)
                                          .execution_options(populate_existing=True))}
    assert set(arts) == {"old-slug", "new-slug"} and arts["old-slug"].id == aid
    assert arts["old-slug"].status == "approved" and arts["new-slug"].status == "in_review"
    keys = set(db.scalars(select(Publication.idempotency_key).where(Publication.client_id == cid)))
    assert len(keys) == 2
    plat = Platform()
    publisher(Source(site=FakeChannel(plat)), FakeClock()).run_once()
    assert plat.calls == 1 and pub(db, aid).status == "published" and plat.posts[0][0] == pub(db, aid).idempotency_key


def test_variant_body_changed_in_db_without_import_is_not_published(db):
    """Текст варианта канала изменен в базе мимо импорта (хеш согласования тот же): не уходит, failed с оповещением."""
    cid = make_client(db)
    aid = new_article(db, cid, variants=[variant("tg")])
    v = db.scalar(select(ArticleVariant).where(ArticleVariant.article_id == aid))
    assert c.approve_variant(db, cid, aid, "tg", v.content_sha256, user_id=consent(db, cid), role="client", now=T0)
    p = pub(db, aid)
    p.status, p.url, p.attempt_started_at = "published", "https://kuhni.ru/kak-vybrat/", T0 - timedelta(days=2)
    db.execute(text("UPDATE article_variant SET body = 'НЕ СОГЛАСОВАНО {{article_url}}' WHERE id = :id"), {"id": v.id})
    db.commit()
    plat_tg, alerts = Platform(), Alerts()
    publisher(Source(tg=FakeChannel(plat_tg, channel="tg", auto=False)), FakeClock(), alerts,
              page_ok=lambda u: True).run_once()
    pt = pub(db, aid, "tg")
    assert plat_tg.calls == 0 and pt.status == "failed" and pt.last_reason == "variant_hash_mismatch"
    assert len(alerts) == 1


def test_variant_body_changed_through_import_needs_new_approval(db):
    """Тот же случай через импорт: смена только текста варианта сбрасывает согласование варианта, пост не уходит."""
    cid = make_client(db)
    aid = new_article(db, cid, variants=[variant("tg")])
    v = db.scalar(select(ArticleVariant).where(ArticleVariant.article_id == aid))
    c.approve_variant(db, cid, aid, "tg", v.content_sha256, user_id=None, role="client", now=T0)
    p = pub(db, aid)
    p.status, p.url, p.attempt_started_at = "published", "https://kuhni.ru/kak-vybrat/", T0 - timedelta(days=2)
    db.commit()
    imp(db, cid, variants=[variant("tg", "Другой анонс {{article_url}}")])
    plat_tg = Platform()
    publisher(Source(tg=FakeChannel(plat_tg, channel="tg", auto=False)), FakeClock(),
              page_ok=lambda u: True).run_once()
    assert plat_tg.calls == 0 and pub(db, aid, "tg").status == "pending"


def _pkg(db, cid, apm, started=None, closed=False):
    p = ServicePackage(client_id=cid, plan_title="Т", articles_per_month=apm, term_months=1,
                       started_on=started or T0.date(), opening_balance=0)
    if closed:
        p.closed_at, p.closed_reason = T0, "ended"
    db.add(p)
    db.commit()
    return p


def test_tariff_pace_one_a_day(db):
    """Решение 959: тариф до 31 статьи в месяц публикует на сайт одну статью в сутки, хотя site_daily_limit 2."""
    cid = make_client(db, site_daily_limit=2)
    _pkg(db, cid, 30)
    for i in range(3):
        new_article(db, cid, slug=f"pace-{i}")
    plat, clock = Platform(), FakeClock()
    publisher(Source(site=FakeChannel(plat)), clock).run_once()
    assert plat.calls == 1
    clock.advance(hours=12)
    publisher(Source(site=FakeChannel(plat)), clock).run_once()
    assert plat.calls == 1  # те же сутки: вторую не берет
    clock.advance(hours=12)
    publisher(Source(site=FakeChannel(plat)), clock).run_once()
    assert plat.calls == 2


def test_live_today_of_another_client_does_not_hold(db):
    """Предел дня у каждого клиента свой."""
    first = make_client(db, site_daily_limit=1)
    other = make_client(db, slug="drugoi", site="https://drugoi.ru", site_daily_limit=1)
    new_article(db, first)
    plat, clock = Platform(), FakeClock()
    worker = publisher(Source(site=FakeChannel(plat)), clock)
    worker.run_once()
    new_article(db, other)
    clock.advance(hours=1)
    worker.run_once()
    assert plat.calls == 2


@pytest.mark.send_hours
def test_new_sends_start_only_in_daytime(db):
    """Ночью новая отправка не начинается, даже когда клиент выбран ради сверки другой статьи; в 10:00 уходит."""
    cid = make_client(db, site_daily_limit=2, internal=True)  # обе статьи ждут в очереди, порядок не важен
    stuck, fresh = new_article(db, cid, slug="stuck"), new_article(db, cid, slug="fresh")
    plat, clock = Platform(), FakeClock(datetime(2026, 12, 10, 18, 0, tzinfo=UTC))  # 21:00 по Москве
    p = pub(db, stuck)
    p.status, p.attempt_started_at = "unknown", clock() - timedelta(hours=1)
    db.commit()
    worker = publisher(Source(site=FakeChannel(plat)), clock)
    report = worker.run_once()
    assert report.counts["clients_selected"] == 1 and plat.calls == 0
    clock.t = datetime(2026, 12, 11, 6, 59, tzinfo=UTC)
    worker.run_once()
    assert plat.calls == 0 and pub(db, fresh).status == "pending"
    clock.t = datetime(2026, 12, 11, 7, 0, tzinfo=UTC)  # 10:00
    worker.run_once()
    assert pub(db, fresh).status == "published"


@pytest.mark.parametrize("now,limit,since", [
    # 14:00 по Москве: место занимает все, что моложе 20 часов, в том числе вчерашний вечер
    (datetime(2026, 12, 10, 11, 0, tzinfo=UTC), 1, datetime(2026, 12, 9, 15, 0, tzinfo=UTC)),
    # 23:00 по Москве: весь сегодняшний день, хотя утро было больше 20 часов назад
    (datetime(2026, 12, 10, 20, 0, tzinfo=UTC), 1, datetime(2026, 12, 9, 20, 59, 59, 999999, tzinfo=UTC)),
    (datetime(2026, 12, 10, 20, 0, tzinfo=UTC), 2, datetime(2026, 12, 9, 20, 0, tzinfo=UTC)),
])
def test_busy_since(now, limit, since):
    assert publish_pace.busy_since(now, limit) == since


@pytest.mark.parametrize("apm,limit", [(30, 1), (31, 1), (32, 1), (60, 1)])
def test_tariff_pace_is_one_a_day_for_any_package(db, apm, limit):
    """Оферта, п. 2.2: не больше одной статьи в день, в том числе из пакета больше 31 статьи (Issue #1569, п. 4)."""
    cid = make_client(db, site_daily_limit=2)
    _pkg(db, cid, apm)
    assert publish_pace.site_limit(db, db.get(Client, cid), T0) == limit


def test_client_without_package_is_also_one_a_day(db):
    """Оферта обещает одну статью в день и тому, у кого пакет закрыт; две бывает только у внутреннего проекта."""
    cid = make_client(db, site_daily_limit=2)
    _pkg(db, cid, 30, closed=True)
    own = make_client(db, slug="svoi", site="https://svoi.ru", site_daily_limit=2, internal=True)
    assert publish_pace.site_limit(db, db.get(Client, cid), T0) == 1
    assert publish_pace.site_limit(db, db.get(Client, own), T0) == 2


def test_tariff_pace_ignores_closed_and_future_package_and_keeps_zero(db):
    cid = make_client(db, internal=True, site_daily_limit=2)
    _pkg(db, cid, 30, closed=True)  # снятый тариф: прежний предел клиента
    client = db.get(Client, cid)
    assert publish_pace.site_limit(db, client, T0) == 2
    _pkg(db, cid, 30, started=T0.date() + timedelta(days=5))  # пакет еще не начался
    assert publish_pace.site_limit(db, client, T0) == 2
    db.execute(update(ServicePackage).where(ServicePackage.client_id == cid, ServicePackage.closed_at.is_(None))
               .values(started_on=T0.date()))
    client.site_daily_limit = 0
    db.commit()
    assert publish_pace.site_limit(db, client, T0) == 0  # 0 у клиента остается нулем


def test_tariff_pace_day_is_moscow(db):
    """Пакет с 11.12: в 23:59 МСК 10.12 (20:59 UTC) он еще не начался, в 00:00 МСК 11.12 (21:00 UTC) уже действует."""
    cid = make_client(db, internal=True, site_daily_limit=2)
    _pkg(db, cid, 30, started=datetime(2026, 12, 11).date())
    client = db.get(Client, cid)
    assert publish_pace.site_limit(db, client, datetime(2026, 12, 10, 20, 59, tzinfo=UTC)) == 2
    assert publish_pace.site_limit(db, client, datetime(2026, 12, 10, 21, 0, tzinfo=UTC)) == 1


def test_tariff_pace_follows_month_override(db):
    """С1 приемки: исключение потолка месяца с причиной (решение 827) сильнее тарифа и для темпа."""
    cid = make_client(db, site_daily_limit=2)
    _pkg(db, cid, 30)
    db.execute(update(Client).where(Client.id == cid).values(
        strategy_month_override=45, strategy_month_override_reason="согласовано", strategy_month_override_at=T0))
    db.commit()
    client = db.get(Client, cid)
    assert publish_pace.site_limit(db, client, T0) == 1  # 45 в месяц: все равно одна в день
    other = make_client(db, slug="drugoi", site="https://drugoi.ru", site_daily_limit=2)
    db.execute(update(Client).where(Client.id == other).values(
        strategy_month_override=20, strategy_month_override_reason="пилот", strategy_month_override_at=T0))
    db.commit()
    assert publish_pace.site_limit(db, db.get(Client, other), T0) == 1  # исключение без пакета тоже задает темп
