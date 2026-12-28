"""Боевой источник адаптеров LiveSource (Issue #226, решения 38, 47, 76, 91): WordPress клиента из кабинета.

Сайт поддельный (FakeWordPress из тестов адаптера), база настоящая (PostgreSQL). Настоящих запросов нет."""
import httpx
import pytest
from sqlalchemy import select, text
from test_publisher import SECRET, Alerts, FakeClock, make_client, new_article, pub
from test_publishing_wordpress import EDITOR_CAPS, FakeWordPress, resolve_public

from echo_api import crypto
from echo_api import wp_credentials as wpc
from echo_api.database import session_factory
from echo_api.models import Client, Publication, Site, WpCredential
from echo_api.publishing import publisher as pubmod
from echo_api.publishing.channels import WordPressChannel
from echo_api.publishing.live import LiveSource
from echo_api.publishing.publisher import Publisher
from echo_api.publishing.wordpress import RECONCILE_DEADLINE, TOTAL_DEADLINE, WordPressAdapter

PLAIN = "abcdEFGH1234ijklMNOP5678"
SITE = "https://client.example"
AUTHOR_CAPS = {"edit_posts": True, "publish_posts": True}


def wp_fake(caps=None):
    fake = FakeWordPress()
    fake.expect_auth = ("echo-ai", PLAIN)
    fake.caps = dict(caps or EDITOR_CAPS)
    return fake


def source_for(fake):
    def factory(creds):
        return WordPressAdapter(creds, marker_secret=SECRET, transport=httpx.MockTransport(fake), resolver=resolve_public)
    return LiveSource(SECRET, adapter_factory=factory)


def connect(db, cid, can_reconcile=True, site_url=SITE, user="echo-ai", password=PLAIN):
    wpc.save(db, cid, None, site_url, user, password, wpc.CheckResult(None, can_reconcile=can_reconcile))


def publisher(source, clock, alerts=None):
    return Publisher(session_factory(), source, alerts if alerts is not None else Alerts(), secret=SECRET, clock=clock)


def client_with_wp(db, slug="kuhni", **kw):
    cid = make_client(db, slug=slug, site=SITE)
    connect(db, cid, **kw)
    return cid


# ---------- что отдает LiveSource ----------

def test_returns_wordpress_channel_for_active_access(db):
    cid = client_with_wp(db)
    ch = source_for(wp_fake()).get(db, cid, "site")
    assert isinstance(ch, WordPressChannel)
    assert ch.target() == "wordpress:client.example" and ch.platform == "wordpress" and ch.channel == "site"
    assert ch.auto_reconcile is True and ch.ready() == ""
    ch.close()


def test_author_rights_turn_off_auto_reconcile(db):
    cid = client_with_wp(db, can_reconcile=False)
    ch = source_for(wp_fake(AUTHOR_CAPS)).get(db, cid, "site")
    assert ch.auto_reconcile is False
    ch.close()


@pytest.mark.parametrize("channel", ["tg", "max", "vk", "ok", "dzen"])
def test_other_channels_get_nothing(db, channel):
    cid = client_with_wp(db)
    assert source_for(wp_fake()).get(db, cid, channel) is None


def test_no_access_or_not_active_gives_nothing(db):
    src = source_for(wp_fake())
    no_access = make_client(db, slug="a", site=SITE)
    assert src.get(db, no_access, "site") is None
    cid = client_with_wp(db, slug="b")
    row = db.scalar(select(WpCredential).where(WpCredential.client_id == cid))
    row.status, row.reason = "needs_action", "excessive_rights"
    db.commit()
    assert src.get(db, cid, "site") is None
    row.status, row.reason = "active", None
    db.commit()
    assert src.get(db, cid, "site") is not None
    wpc.revoke(db, cid, None)
    assert src.get(db, cid, "site") is None


def test_other_engine_gets_nothing_even_with_access(db):
    cid = client_with_wp(db)
    db.query(Site).filter(Site.client_id == cid).update({"engine": "tilda"})
    db.commit()
    assert source_for(wp_fake()).get(db, cid, "site") is None


def test_access_for_other_site_host_gets_nothing(db):
    cid = client_with_wp(db)
    db.query(Site).filter(Site.client_id == cid).update({"url": "https://other.example"})
    db.commit()
    assert source_for(wp_fake()).get(db, cid, "site") is None


def test_bad_address_gives_nothing_without_request(db):
    cid = client_with_wp(db)
    fake = wp_fake()
    row = db.scalar(select(WpCredential).where(WpCredential.client_id == cid))
    row.site_url = "https://10.0.0.1"  # реальная фабрика: адрес с IP не проходит проверку адаптера
    row.app_password_enc = wpc._encrypt(cid, row.site_url, row.username, PLAIN)
    db.query(Site).filter(Site.client_id == cid).update({"url": "https://10.0.0.1"})
    db.commit()
    assert LiveSource(SECRET).get(db, cid, "site") is None
    assert fake.requests == []


def test_crypto_failure_is_not_hidden_as_no_access(db, monkeypatch):
    cid = client_with_wp(db)
    monkeypatch.setenv("TOKEN_ENC_KEY", "B" * 43)
    with pytest.raises(crypto.CryptoError):
        source_for(wp_fake()).get(db, cid, "site")
    monkeypatch.delenv("TOKEN_ENC_KEY")
    with pytest.raises(crypto.KeyUnavailable):
        source_for(wp_fake()).get(db, cid, "site")


def test_secret_must_be_bytes():
    with pytest.raises(ValueError):
        LiveSource("строка")
    with pytest.raises(ValueError):
        LiveSource(b"")


def test_password_not_in_repr(db):
    cid = client_with_wp(db)
    ch = source_for(wp_fake()).get(db, cid, "site")
    assert PLAIN not in repr(ch) and PLAIN not in repr(ch._adapter._creds)
    ch.close()


# ---------- боевой проход публикатора ----------

def test_run_publishes_one_post_with_marker_and_records_url(db):
    cid = client_with_wp(db)
    aid = new_article(db, cid)
    fake = wp_fake()
    clock = FakeClock()
    rep = publisher(source_for(fake), clock).run_once()
    p = pub(db, aid)
    assert p.status == "published" and rep.counts.get("no_adapter") is None
    assert len(fake.posts) == 1 and "<!-- ref:" in fake.posts[0]["content"]["raw"]
    assert p.target == "wordpress:client.example" and p.url.startswith(SITE)
    publisher(source_for(fake), clock).run_once()  # второй проход ничего не добавляет
    assert len(fake.posts) == 1


def test_no_access_leaves_rows_pending_without_request(db):
    cid = make_client(db, site=SITE)
    aid = new_article(db, cid)
    fake = wp_fake()
    rep = publisher(source_for(fake), FakeClock()).run_once()
    assert rep.counts["no_adapter"] == 1 and pub(db, aid).status == "pending" and fake.requests == []


def test_timeout_after_accept_then_auto_reconcile_gives_one_post(db):
    cid = client_with_wp(db)
    aid = new_article(db, cid)
    fake, clock, alerts = wp_fake(), FakeClock(), Alerts()
    fake.fail_post = "timeout_after_accept"
    publisher(source_for(fake), clock, alerts).run_once()
    assert pub(db, aid).status == "unknown" and len(fake.posts) == 1 and len(alerts) == 1
    fake.fail_post = None
    clock.advance(minutes=11)
    publisher(source_for(fake), clock, alerts).run_once()
    assert pub(db, aid).status == "published" and len(fake.posts) == 1


def test_author_rights_unknown_waits_for_human_and_never_reposts(db):
    cid = client_with_wp(db, can_reconcile=False)
    aid = new_article(db, cid)
    fake, clock, alerts = wp_fake(AUTHOR_CAPS), FakeClock(), Alerts()
    fake.fail_post = "timeout_after_accept"
    publisher(source_for(fake), clock, alerts).run_once()
    fake.fail_post = None
    for _ in range(3):
        clock.advance(hours=1)
        publisher(source_for(fake), clock, alerts).run_once()
    assert pub(db, aid).status == "unknown" and len(fake.posts) == 1


def test_rejected_password_is_failed_without_secret_in_reason(db):
    cid = client_with_wp(db)
    aid = new_article(db, cid)
    fake = wp_fake()
    fake.fail_post = 403
    publisher(source_for(fake), FakeClock()).run_once()
    p = pub(db, aid)
    assert p.status == "failed" and PLAIN not in p.last_reason and "client.example" not in p.last_reason


def test_one_clients_key_failure_does_not_stop_the_other(db, capsys):
    a = client_with_wp(db, slug="a")
    b = make_client(db, slug="b", site="https://b.example")
    connect(db, b, site_url="https://b.example")
    # пароль клиента «a» стал нечитаемым: подмена шифртекста
    db.query(WpCredential).filter(WpCredential.client_id == a).update({"app_password_enc": b"\x01" + b"\0" * 40})
    db.commit()
    aid, bid = new_article(db, a), new_article(db, b)
    fake = wp_fake()
    rep = publisher(source_for(fake), FakeClock()).run_once()
    assert pub(db, aid).status == "pending" and pub(db, bid).status == "published"
    assert any(k.startswith("client_error:") for k in rep.counts)
    err = capsys.readouterr().err
    assert PLAIN not in err and "client.example" not in err


def test_paused_client_gets_no_call(db):
    from test_publisher import T0, make_user

    from echo_api.publishing import content as c

    cid = client_with_wp(db)
    aid = new_article(db, cid)
    assert c.set_pause(db, cid, user_id=make_user(db), role="client", reason="проверяем тексты", now=T0)
    db.commit()
    fake = wp_fake()
    publisher(source_for(fake), FakeClock()).run_once()
    assert pub(db, aid).status == "pending" and fake.requests == []


def test_disconnect_while_pending_stops_posting(db):
    cid = client_with_wp(db)
    aid = new_article(db, cid)
    fake = wp_fake()
    wpc.revoke(db, cid, None)
    publisher(source_for(fake), FakeClock()).run_once()
    assert pub(db, aid).status == "pending" and fake.requests == []


# ---------- условия подключения (STATUS.md, две проверки PR 133) ----------

def test_adapter_call_limit_is_far_below_heartbeat_limit():
    # вызов дольше отметки живости (300 с) дал бы дубль: у WordPress жесткие пределы 110 и 120 секунд
    assert TOTAL_DEADLINE <= 120 and RECONCILE_DEADLINE <= 120
    assert max(TOTAL_DEADLINE, RECONCILE_DEADLINE) * 2 <= pubmod.HEARTBEAT_MAX


def test_run_lock_held_check_is_true_while_held_and_false_after_unlock(db):
    with session_factory()() as lock_db:
        conn = lock_db.connection(execution_options={"isolation_level": "AUTOCOMMIT"})
        args = {"a": pubmod.RUN_LOCK[0], "b": pubmod.RUN_LOCK[1]}
        assert pubmod._run_lock_held(conn) is False
        assert conn.execute(text("SELECT pg_try_advisory_lock(:a, :b)"), args).scalar()
        assert pubmod._run_lock_held(conn) is True
        conn.execute(text("SELECT pg_advisory_unlock(:a, :b)"), args)
        assert pubmod._run_lock_held(conn) is False


def test_lost_run_lock_stops_new_calls(db, monkeypatch):
    cid = client_with_wp(db)
    aid = new_article(db, cid)
    fake = wp_fake()
    monkeypatch.setattr(pubmod, "_run_lock_held", lambda conn: False)
    rep = publisher(source_for(fake), FakeClock()).run_once()
    assert rep.counts.get("run_lock_lost") == 1
    assert pub(db, aid).status == "pending" and fake.posts == [] and db.scalar(select(Publication.attempts)) == 0


def two_clients(db):
    a = client_with_wp(db, slug="a")
    b = make_client(db, slug="b", site="https://b.example")
    connect(db, b, site_url="https://b.example")
    return a, b


def test_lost_run_lock_stops_reconcile_and_publish_for_every_client(db, monkeypatch):
    """Приемка PR 312, Д1: после потери блокировки запросов на сайты нет ни у одного клиента (и сверки, и публикации)."""
    a, b = two_clients(db)
    bid = new_article(db, b)
    fake_a, fake_b = wp_fake(), wp_fake()
    fake_b.fail_post = "timeout_after_accept"
    clock = FakeClock()
    publisher(source_for(fake_b), clock).run_once()  # у клиента b уже есть unknown, пост на сайте есть
    assert pub(db, bid).status == "unknown"
    aid = new_article(db, a, slug="drugaya-statya")
    clock.advance(hours=3)
    before = len(fake_b.requests)

    def factory_for(creds):
        fake = fake_a if creds.site_url == SITE else fake_b
        return WordPressAdapter(creds, marker_secret=SECRET, transport=httpx.MockTransport(fake), resolver=resolve_public)

    monkeypatch.setattr(pubmod, "_run_lock_held", lambda conn: False)
    rep = publisher(LiveSource(SECRET, adapter_factory=factory_for), clock).run_once()
    assert rep.counts.get("run_lock_lost") == 1
    assert fake_a.requests == [] and len(fake_b.requests) == before
    assert pub(db, aid).status == "pending" and pub(db, bid).status == "unknown"


def test_lock_lost_after_first_client_leaves_second_client_untouched(db, monkeypatch):
    a, b = two_clients(db)
    aid, bid = new_article(db, a), new_article(db, b)
    fake = wp_fake()
    state = {"calls": 0}

    def held(conn):
        state["calls"] += 1
        return not fake.posts  # блокировка «пропала» сразу после первой публикации

    monkeypatch.setattr(pubmod, "_run_lock_held", held)
    rep = publisher(source_for(fake), FakeClock()).run_once()
    statuses = {pub(db, aid).status, pub(db, bid).status}
    assert statuses == {"published", "pending"} and len(fake.posts) == 1
    assert rep.counts.get("run_lock_lost") == 1


def test_reconnect_to_other_install_on_same_host_does_not_reconcile_there(db):
    """Приемка PR 312, С1: /blog и /news одного хоста разные установки; смена доступа не дает сверки в чужой установке."""
    cid = make_client(db, slug="kuhni", site=SITE)
    connect(db, cid, site_url=SITE + "/blog")
    aid = new_article(db, cid)
    blog, news = wp_fake(), wp_fake()

    def factory(creds):
        fake = news if creds.site_url.endswith("/news") else blog
        return WordPressAdapter(creds, marker_secret=SECRET, transport=httpx.MockTransport(fake), resolver=resolve_public)

    src = LiveSource(SECRET, adapter_factory=factory)
    clock, alerts = FakeClock(), Alerts()
    blog.fail_post = "timeout_after_accept"
    publisher(src, clock, alerts).run_once()
    p = pub(db, aid)
    assert p.status == "unknown" and p.target == "wordpress:client.example/blog" and len(blog.posts) == 1
    connect(db, cid, site_url=SITE + "/news")  # клиент переподключил доступ на вторую установку
    clock.advance(minutes=11)
    publisher(src, clock, alerts).run_once()
    p = pub(db, aid)
    assert p.status == "unknown" and p.needs_human and p.last_reason == "target_changed_since_attempt"
    assert news.posts == [] and news.requests == [] and len(blog.posts) == 1


def test_target_includes_install_path_and_keeps_its_case():
    from echo_api.publishing.wordpress import WordPressCredentials

    for url, want in [("https://Client.Example", "wordpress:client.example"),
                      ("https://client.example/", "wordpress:client.example"),
                      ("https://client.example/Blog/", "wordpress:client.example/Blog"),
                      ("https://client.example/blog", "wordpress:client.example/blog")]:
        ch = WordPressChannel(WordPressAdapter(WordPressCredentials(url, "u", PLAIN), marker_secret=SECRET),
                              url)
        assert ch.target() == want
        ch.close()


def test_two_installs_on_one_host_are_different_targets_and_platform_is_part_of_it():
    """A-WP-01 (Issue 375): /blog и /news одного хоста, хост без пути и корень с косой чертой различаются платформой и путем."""
    from echo_api.publishing.wordpress import WordPressCredentials

    def target(url):
        ch = WordPressChannel(WordPressAdapter(WordPressCredentials(url, "u", PLAIN), marker_secret=SECRET), url)
        try:
            return ch.target()
        finally:
            ch.close()

    t = {u: target(u) for u in ("https://client.example", "https://client.example/", "https://client.example/blog",
                                "https://client.example/blog/", "https://client.example/news", "https://other.example/blog")}
    assert t["https://client.example"] == t["https://client.example/"]
    assert t["https://client.example/blog"] == t["https://client.example/blog/"]
    assert len({t["https://client.example"], t["https://client.example/blog"], t["https://client.example/news"],
                t["https://other.example/blog"]}) == 4
    assert all(v.startswith("wordpress:") for v in t.values())


def test_longest_valid_install_address_is_stored_without_truncation(db):
    """A-WP-01: хост 253 знака и подкаталог 100 знаков не помещаются в поле 255: в базе хеш всей цели, повторный запуск
    не видит «смену», а другая установка с тем же началом видна."""
    host = ".".join(["a" * 61] * 4 + ["com"])[:253]
    path_a, path_b = "/" + "p" * 98 + "aa", "/" + "p" * 98 + "bb"
    from echo_api.publishing.base import TARGET_MAX, fit_target

    def target(path):
        return WordPressChannel(object(), "https://%s%s" % (host, path)).target()

    assert len(target(path_a)) > TARGET_MAX and fit_target(target(path_a)) != fit_target(target(path_b))
    assert fit_target(target(path_a)) == fit_target(target(path_a)) and len(fit_target(target(path_a))) <= TARGET_MAX


def test_failing_reconcile_goes_to_human_after_limit_and_stops_polling(db):
    """Приемка PR 312, С3: права пароля упали после сохранения (в базе can_reconcile еще True): сверка не опрашивает сайт вечно."""
    cid = client_with_wp(db, can_reconcile=True)
    aid = new_article(db, cid)
    fake, clock, alerts = wp_fake(), FakeClock(), Alerts()
    fake.fail_post = "timeout_after_accept"
    publisher(source_for(fake), clock, alerts).run_once()
    fake.fail_post = None
    fake.caps = dict(AUTHOR_CAPS)  # права понизили на сайте
    for _ in range(pubmod.MAX_RECONCILE_ERRORS + 2):
        clock.advance(minutes=31)
        publisher(source_for(fake), clock, alerts).run_once()
    p = pub(db, aid)
    assert p.status == "unknown" and p.needs_human and p.last_reason.startswith("reconcile_failing")
    assert p.reconcile_errors == pubmod.MAX_RECONCILE_ERRORS and len(alerts) == 2  # unknown и «сверка не выходит»
    seen = len(fake.requests)
    clock.advance(hours=5)
    publisher(source_for(fake), clock, alerts).run_once()
    assert len(fake.requests) == seen and len(fake.posts) == 1


def test_lock_lost_in_the_middle_of_reconcile_stops_further_requests(db, monkeypatch):
    """Приемка PR 312, С2': у клиента две строки unknown, блокировка пропала после первого запроса сверки."""
    cid = client_with_wp(db)
    db.get(Client, cid).internal = True  # две отправки в сутки бывают только у внутреннего проекта
    db.commit()
    a1 = new_article(db, cid, slug="pervaya-statya")
    a2 = new_article(db, cid, slug="vtoraya-statya")
    fake, clock = wp_fake(), FakeClock()
    fake.fail_post = "timeout_after_accept"
    publisher(source_for(fake), clock).run_once()
    clock.advance(minutes=1)
    publisher(source_for(fake), clock).run_once()
    assert {pub(db, a1).status, pub(db, a2).status} == {"unknown"}
    fake.fail_post = None
    clock.advance(hours=3)
    start = len(fake.requests)

    monkeypatch.setattr(pubmod, "_run_lock_held", lambda conn: len(fake.requests) == start)  # пропала после первого запроса
    rep = publisher(source_for(fake), clock).run_once()
    made = len(fake.requests) - start
    assert rep.counts.get("run_lock_lost") == 1
    assert 0 < made <= 6  # одна сверка (до 6 запросов), на вторую строку запросов нет
    statuses = [pub(db, a1).status, pub(db, a2).status]
    assert statuses.count("published") == 1 and statuses.count("unknown") == 1
