"""Блог на поддомене на пути публикатора (Issue #513, решения 43, 90, 120): выбор адаптера `LiveSource`, фильтр карты
`blog_export_map` по назначению строки, смена площадки без молчаливой переотправки, изоляция клиентов, повторный запуск.
Issue #620 (A12-02, решение 1229): итог публикации в блог `awaiting`, «вышла» только после живой проверки адреса;
тексты статей для доставки (`blog.articles`) из базы.

База настоящая (PostgreSQL), WordPress и площадки поддельные, сети нет, настоящие адреса клиентов не используются."""
import re
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session
from test_publisher import (
    SECRET,
    T0,
    Alerts,
    FakeChannel,
    FakeClock,
    Platform,
    Source,
    consent,
    make_client,
    make_user,
    new_article,
    pub,
    publisher,
    variant,
)
from test_publishing_live import connect, wp_fake
from test_publishing_wordpress import resolve_public

from echo_api import blog as b
from echo_api import wp_credentials as wpc
from echo_api.models import Article, Client, ClientBlog, DzenSetup, Publication, Site, WpCredential, now
from echo_api.publishing import content as c
from echo_api.publishing import live_page, post_calls
from echo_api.publishing.channels import BlogChannel, WordPressChannel, blog_target
from echo_api.publishing.live import LiveSource
from echo_api.publishing.marker import sha256_text
from echo_api.publishing.mdrender import render_markdown
from echo_api.publishing.publisher import _day, blog_export_map
from echo_api.publishing.wordpress import WordPressAdapter
from echo_api.site_health import MSK

HOST = "blog.kuhni.ru"
SITE = "https://kuhni.ru"


def blog_client(db, slug="kuhni", site=SITE, host=HOST, engine="tilda", verified=True, enabled=True):
    """Клиент с блогом (по умолчанию движок сайта без записи по API) и запечатанным исходным срезом (Issue #377)."""
    cid = make_client(db, slug=slug, site=site)
    row = db.scalar(select(Site).where(Site.client_id == cid))
    row.engine = engine
    db.add(ClientBlog(client_id=cid, host=host, verify_token="a" * 32, verified_at=now() if verified else None,
                      enabled=enabled, description="", metrika_id=None))
    db.commit()
    return cid


def wp_source(**kw):
    def factory(creds):
        return WordPressAdapter(creds, marker_secret=SECRET, transport=httpx.MockTransport(wp_fake()),
                                resolver=resolve_public)
    return LiveSource(SECRET, adapter_factory=kw.get("adapter_factory", factory))


def live():
    return LiveSource(SECRET)


# ---------- выбор адаптера ----------

def test_blog_only_gives_blog_channel(db):
    cid = blog_client(db)
    ch = live().get(db, cid, "site")
    assert isinstance(ch, BlogChannel)
    assert ch.platform == "blog" and ch.channel == "site" and ch.auto_reconcile is True and ch.ready() == ""
    assert ch.target() == "blog:" + HOST == blog_target(HOST)


def test_wordpress_only_gives_wordpress_channel(db):
    cid = make_client(db, slug="wp", site="https://client.example")
    connect(db, cid, site_url="https://client.example")
    ch = wp_source().get(db, cid, "site")
    assert isinstance(ch, WordPressChannel) and ch.target() == "wordpress:client.example"


def test_both_wordpress_wins(db):
    cid = blog_client(db, slug="both", site="https://client.example", host="blog.client.example", engine="wordpress")
    connect(db, cid, site_url="https://client.example")
    ch = wp_source().get(db, cid, "site")
    assert isinstance(ch, WordPressChannel) and ch.target() == "wordpress:client.example"


def test_neither_gives_nothing(db):
    tilda = make_client(db, slug="t", site="https://t.example")
    db.scalar(select(Site).where(Site.client_id == tilda)).engine = "tilda"
    wp_no_access = make_client(db, slug="w", site="https://w.example")  # движок wordpress, подключения нет
    db.commit()
    assert live().get(db, tilda, "site") is None
    assert live().get(db, wp_no_access, "site") is None


def test_wordpress_engine_without_connection_falls_back_to_blog(db):
    cid = blog_client(db, engine="wordpress")  # движок wordpress, доступа нет: блог единственный путь
    assert isinstance(live().get(db, cid, "site"), BlogChannel)


def test_revoked_wordpress_hands_over_to_blog(db):
    cid = blog_client(db, slug="rev", site="https://client.example", host="blog.client.example", engine="wordpress")
    connect(db, cid, site_url="https://client.example")
    assert isinstance(wp_source().get(db, cid, "site"), WordPressChannel)
    wpc.revoke(db, cid, None)
    db.commit()
    assert isinstance(wp_source().get(db, cid, "site"), BlogChannel)


def test_needs_action_wordpress_is_not_replaced_by_blog(db):
    """Подключение WordPress с непрошедшей проверкой (возможно временно): строки ждут, в блог молча не уходят."""
    cid = blog_client(db, slug="na", site="https://client.example", host="blog.client.example", engine="wordpress")
    connect(db, cid, site_url="https://client.example")
    row = db.scalar(select(WpCredential).where(WpCredential.client_id == cid))
    row.status, row.reason = "needs_action", "network"
    db.commit()
    assert wp_source().get(db, cid, "site") is None
    aid = new_article(db, cid)
    rep = publisher(wp_source(), FakeClock(now())).run_once()
    assert pub(db, aid).status == "pending" and pub(db, aid).target is None
    assert rep.counts.get("no_adapter", 0) == 1


def test_active_wordpress_is_not_replaced_when_engine_probe_changes(db):
    """Повторная проба определила другой движок, а доступ WordPress действует: блог его не подменяет, строки ждут."""
    cid = blog_client(db, slug="eng", site="https://client.example", host="blog.client.example", engine="wordpress")
    connect(db, cid, site_url="https://client.example")
    db.scalar(select(Site).where(Site.client_id == cid)).engine = "unknown"
    db.commit()
    assert wp_source().get(db, cid, "site") is None
    aid = new_article(db, cid)
    rep = publisher(wp_source(), FakeClock(now())).run_once()
    assert pub(db, aid).status == "pending" and pub(db, aid).target is None
    assert rep.counts.get("no_adapter", 0) == 1


def test_wordpress_bad_address_does_not_fall_to_blog(db):
    cid = blog_client(db, slug="bad", site="https://client.example", host="blog.client.example", engine="wordpress")
    connect(db, cid, site_url="https://client.example")

    def boom(creds):
        raise ValueError("адрес не годится")

    assert wp_source(adapter_factory=boom).get(db, cid, "site") is None


@pytest.mark.parametrize("kw", [{"verified": False}, {"enabled": False}])
def test_blog_not_verified_or_disabled_gives_nothing(db, kw):
    cid = blog_client(db, **kw)
    assert live().get(db, cid, "site") is None


def test_blog_with_site_mismatch_gives_nothing(db):
    cid = blog_client(db)
    db.scalar(select(Site).where(Site.client_id == cid)).url = "https://other.example"
    db.commit()
    assert live().get(db, cid, "site") is None


def test_other_channels_get_nothing_with_blog(db):
    cid = blog_client(db)
    for channel in ("tg", "vk", "max", "dzen", "ok"):
        assert live().get(db, cid, channel) is None


def test_blog_of_other_client_is_never_given(db):
    a = blog_client(db, slug="a", site="https://a.example", host="blog.a.example")
    other = make_client(db, slug="other", site="https://o.example")
    db.scalar(select(Site).where(Site.client_id == other)).engine = "tilda"
    db.commit()
    assert live().get(db, other, "site") is None
    assert live().get(db, a, "site").target() == "blog:blog.a.example"


def test_blog_name_does_not_reach_publisher_log(db, capsys):
    """Решение 83: журнал службы без адресов клиентов (имени блога и клиента в выводе нет)."""
    cid = blog_client(db)
    new_article(db, cid)
    publisher(live(), FakeClock(now())).run_once()
    out = capsys.readouterr()
    assert HOST not in out.out + out.err and "kuhni" not in out.out + out.err


# ---------- публикация и карта ----------

def run(db, cid, source=None, clock=None):
    publisher(source or live(), clock or FakeClock(now()), live_check=no_page).run_once()


def no_page(url, title, fragment):
    return "not_found"


class Page:
    """Поддельная живая проверка адреса: запоминает вызовы, отвечает заданным итогом."""

    def __init__(self, answer="ok"):
        self.answer, self.calls = answer, []

    def __call__(self, url, title, fragment):
        self.calls.append((url, title, fragment))
        return self.answer


def confirm(db, minutes=16, answer="ok"):
    """Следующий проход публикатора через `minutes` минут: живая проверка страниц блога отвечает `answer`."""
    page = Page(answer)
    publisher(live(), FakeClock(now() + timedelta(minutes=minutes)), live_check=page).run_once()
    return page


def test_run_publishes_to_blog_and_map_has_it(db):
    """Публикация в блог: строка в выгрузке (awaiting), «вышла» только после живой проверки адреса (Issue #620)."""
    cid = blog_client(db)
    aid = new_article(db, cid)
    run(db, cid)
    p = pub(db, aid)
    assert p.status == "awaiting" and p.target == "blog:" + HOST and p.mode == "auto"
    assert p.last_reason == "blog_export" and p.published_at is None and p.published_sha256 is None
    assert p.url == "https://%s/kak-vybrat/" % HOST and p.external_id == "kak-vybrat"
    sha = db.get(Article, aid).content_sha256
    assert blog_export_map(db, cid, HOST) == {"kak-vybrat": sha}
    data, code = b.export(db, "kuhni")
    assert code == 0 and data["approved"] == {"kak-vybrat": sha}
    page = confirm(db)
    art = db.get(Article, aid)
    assert page.calls == [("https://%s/kak-vybrat/" % HOST, art.title, live_page.fragment_of(art.html))]
    p = pub(db, aid)
    assert p.status == "published" and p.last_reason == "blog_live" and p.published_at is not None
    assert p.published_sha256 == art.html_sha256 and not p.needs_human
    assert blog_export_map(db, cid, HOST) == {"kak-vybrat": sha}  # вышедшая остается в выгрузке


@pytest.mark.parametrize("answer", ["not_found", "not_ready", "mismatch"])
def test_blog_row_without_live_page_stays_awaiting_and_alerts_once_after_48h(db, answer):
    """Страницы нет (или чужая): строка ждет, в выгрузке остается; через 48 часов одно оповещение, failed сама не ставит."""
    cid = blog_client(db)
    aid = new_article(db, cid)
    run(db, cid)
    confirm(db, answer=answer)
    p = pub(db, aid)
    assert p.status == "awaiting" and not p.needs_human and not p.alert_pending
    assert p.last_reason == ("blog_page_mismatch" if answer == "mismatch" else "blog_export")
    alerts = Alerts()
    publisher(live(), FakeClock(now() + timedelta(hours=49)), alerts, live_check=Page(answer)).run_once()
    p = pub(db, aid)
    late, text = (("blog_mismatch_48h", "страница открывается, но заголовок") if answer == "mismatch"
                  else ("blog_not_live_48h", "страницы на поддомене нет"))
    assert p.status == "awaiting" and p.needs_human and p.last_reason == late
    assert len(alerts) == 1 and text in alerts[0]
    assert ("страницы на поддомене нет" in alerts[0]) == (answer != "mismatch")
    publisher(live(), FakeClock(now() + timedelta(days=9)), Alerts(), live_check=Page(answer)).run_once()
    p = pub(db, aid)
    assert p.status == "awaiting" and p.last_reason == late
    assert set(blog_export_map(db, cid, HOST)) == {"kak-vybrat"}
    # страница появилась после починки доставки: вышла, needs_human снят
    confirm(db, minutes=60 * 24 * 10)
    assert pub(db, aid).status == "published" and not pub(db, aid).needs_human


def test_live_check_of_blog_reaches_own_server_address_in_publisher_process(db, monkeypatch):
    """Приемка PR 698, С1: имя блога ведет на собственный адрес сервера, а процесс публикатора не вызывает
    own_sites.install(). Настоящая проверка (live_page.check и site_probe.Fetcher без подмен) должна идти к этому
    адресу с именем блога, а не отказывать blocked_address. Соединение подменено (сети нет) и отказывает."""
    import socket

    from echo_api import site_probe

    cid = blog_client(db)
    aid = new_article(db, cid)
    run(db, cid)
    own = sorted(site_probe.OWN_ADDRESSES)[0]
    asked, connected = [], []

    def fake_dns(host, port, *a, **k):
        asked.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (own, port))]

    def fake_connect(address, *a, **k):
        connected.append(address)
        raise ConnectionRefusedError("сети в тестах нет")

    monkeypatch.setattr(socket, "getaddrinfo", fake_dns)
    monkeypatch.setattr(socket, "create_connection", fake_connect)
    # процесс таймера публикатора: источник блогов (own_sites.install) не поставлен, общий список блога не знает
    monkeypatch.setattr(site_probe, "_own_hosts_source", site_probe._no_extra_hosts)
    assert HOST not in site_probe.own_hosts()
    publisher(live(), FakeClock(now() + timedelta(minutes=16))).run_once()
    assert asked == [HOST] and connected == [(own, 443)]
    p = pub(db, aid)
    assert p.status == "awaiting" and p.last_reason == "blog_export" and not p.needs_human


def test_live_check_of_blog_refuses_own_address_for_another_name(db, monkeypatch):
    """Исключение для собственного адреса только для имени этого блога: адрес статьи с другим именем не проверяется."""
    import socket

    cid = blog_client(db)
    aid = new_article(db, cid)
    run(db, cid)
    db.execute(Publication.__table__.update().where(Publication.article_id == aid)
               .values(url="https://other.kuhni.ru/kak-vybrat/"))
    db.commit()
    connected = []
    monkeypatch.setattr(socket, "create_connection", lambda address, *a, **k: connected.append(address))
    alerts = Alerts()
    publisher(live(), FakeClock(now() + timedelta(minutes=16)), alerts).run_once()
    p = pub(db, aid)
    assert connected == [] and p.status == "awaiting" and p.needs_human and p.last_reason == "blog_target_gone"


def test_blog_switched_off_after_export_is_one_alert_not_48h_wait(db):
    """Приемка PR 698, С4: блог выключили (или сменили имя) после передачи статьи: страницы не будет, сразу одно
    оповещение blog_target_gone; если тот же блог подтвердят снова, проверка страницы возобновляется."""
    cid = blog_client(db)
    aid = new_article(db, cid)
    run(db, cid)
    blog = db.scalar(select(ClientBlog).where(ClientBlog.client_id == cid))
    blog.enabled, blog.verified_at = False, None
    db.commit()
    alerts, page = Alerts(), Page()
    publisher(live(), FakeClock(now() + timedelta(minutes=16)), alerts, live_check=page).run_once()
    p = pub(db, aid)
    assert page.calls == [] and p.status == "awaiting" and p.needs_human and p.last_reason == "blog_target_gone"
    assert len(alerts) == 1 and "блог выключен" in alerts[0]
    publisher(live(), FakeClock(now() + timedelta(hours=7)), alerts, live_check=page).run_once()
    assert len(alerts) == 1 and page.calls == [] and pub(db, aid).last_reason == "blog_target_gone"
    db.expire_all()
    blog = db.scalar(select(ClientBlog).where(ClientBlog.client_id == cid))
    blog.enabled, blog.verified_at = True, now()
    db.commit()
    confirm(db, minutes=60 * 14)
    p = pub(db, aid)
    assert p.status == "published" and not p.needs_human


def test_blog_late_reason_follows_page_answer_without_second_alert(db):
    """Страница начала открываться с чужим текстом после оповещения «нет страницы» (Issue #1244): причина меняется,
    второго оповещения нет; «нет данных» причину не трогает; неотправленное оповещение уходит с новой причиной."""
    cid = blog_client(db)
    aid = new_article(db, cid)
    run(db, cid)
    failed = Alerts()
    failed.refuse = True

    def step(hours, answer, alerts):
        publisher(live(), FakeClock(now() + timedelta(hours=hours)), alerts, live_check=Page(answer)).run_once()
        db.expire_all()
        p = pub(db, aid)
        return p.last_reason, p.needs_human, p.alert_pending

    assert step(49, "not_found", failed) == ("blog_not_live_48h", True, True)
    assert step(60, "not_ready", failed) == ("blog_not_live_48h", True, True)
    alerts = Alerts()
    assert step(70, "mismatch", alerts) == ("blog_mismatch_48h", True, False)
    assert len(alerts) == 1 and "страница открывается, но заголовок" in alerts[0]
    assert step(80, "not_found", alerts) == ("blog_not_live_48h", True, False) and len(alerts) == 1
    from echo_api.articles_routes import _site_state

    assert step(90, "mismatch", alerts) == ("blog_mismatch_48h", True, False)
    assert step(100, "not_ready", alerts) == ("blog_mismatch_48h", True, False) and len(alerts) == 1
    assert _site_state(pub(db, aid), None) == {"kind": "awaiting_page", "place": "blog", "mismatch": True, "stuck": True}


def test_blog_site_silent_at_48h_keeps_seen_mismatch(db):
    """Страница показывала чужой текст, а на 48-м часу сайт не ответил: оповещение о расхождении, а не «страницы нет»."""
    cid = blog_client(db)
    aid = new_article(db, cid)
    run(db, cid)
    confirm(db, answer="mismatch")
    confirm(db, minutes=60, answer="not_ready")
    assert pub(db, aid).last_reason == "blog_page_mismatch"
    alerts = Alerts()
    publisher(live(), FakeClock(now() + timedelta(hours=49)), alerts, live_check=Page("not_ready")).run_once()
    assert pub(db, aid).last_reason == "blog_mismatch_48h"
    assert len(alerts) == 1 and "страница открывается, но заголовок" in alerts[0]


def test_blog_late_alert_is_not_repeated_when_reason_changes_during_send(db):
    """Параллельный проход сменил причину, пока оповещение уходило: второго сообщения нет."""
    cid = blog_client(db)
    aid = new_article(db, cid)
    run(db, cid)
    sent = []

    def notify(message):
        sent.append(message)
        db.execute(Publication.__table__.update().where(Publication.article_id == aid)
                   .values(last_reason="blog_mismatch_48h"))
        db.commit()
        return True

    publisher(live(), FakeClock(now() + timedelta(hours=49)), notify, live_check=Page("not_found")).run_once()
    db.expire_all()
    assert len(sent) == 1 and not pub(db, aid).alert_pending


@pytest.mark.parametrize("column,value", [("verified_at", None), ("enabled", False)])
def test_blog_must_be_both_enabled_and_verified_for_page_check(db, column, value):
    """Блог включен, но не подтвержден (и наоборот): страницу не проверяем и «вышла» не ставим (Issue #1244)."""
    cid = blog_client(db)
    aid = new_article(db, cid)
    run(db, cid)
    setattr(db.scalar(select(ClientBlog).where(ClientBlog.client_id == cid)), column, value)
    db.commit()
    page = confirm(db)
    p = pub(db, aid)
    assert page.calls == [] and p.status == "awaiting" and p.needs_human and p.last_reason == "blog_target_gone"


def test_blog_live_check_is_not_due_before_its_time(db):
    cid = blog_client(db)
    aid = new_article(db, cid)
    run(db, cid)
    page = confirm(db, minutes=5)   # срок проверки 15 минут после передачи
    assert page.calls == [] and pub(db, aid).status == "awaiting"


def test_awaiting_blog_article_is_not_shown_as_published(db):
    """Кабинет: статья в выгрузке блога без живой страницы не «вышла» (критерий Issue #620)."""
    from echo_api.articles_routes import _site_state, _status

    cid = blog_client(db)
    aid = new_article(db, cid)
    run(db, cid)
    art, p = db.get(Article, aid), pub(db, aid)
    assert p.status == "awaiting" and _status(art, p) == "awaiting_page"
    assert _site_state(p, None) == {"kind": "awaiting_page", "place": "blog", "mismatch": False, "stuck": False}
    confirm(db, answer="mismatch")
    p = pub(db, aid)
    assert p.last_reason == "blog_page_mismatch"
    assert _site_state(p, None) == {"kind": "awaiting_page", "place": "blog", "mismatch": True, "stuck": False}
    confirm(db, minutes=60)
    p = pub(db, aid)
    assert _status(db.get(Article, aid), p) == "published" and _site_state(p, None) is None


def test_blog_reasons_replace_each_other_and_each_is_reported(db):
    """Статья сначала не вышла за 48 часов, потом блог выключили, потом вернули: каждая причина названа один раз, старая
    причина не остается на строке."""
    cid = blog_client(db)
    aid = new_article(db, cid)
    run(db, cid)
    alerts = Alerts()

    def step(hours):
        publisher(live(), FakeClock(now() + timedelta(hours=hours)), alerts, live_check=Page("not_found")).run_once()
        db.expire_all()
        p = pub(db, aid)
        return p.last_reason, p.needs_human, len(alerts)

    def switch(on):
        blog = db.scalar(select(ClientBlog).where(ClientBlog.client_id == cid))
        blog.enabled = on
        db.commit()

    assert step(49) == ("blog_not_live_48h", True, 1)
    switch(False)
    assert step(60) == ("blog_target_gone", True, 2) and "блог выключен" in alerts[1]
    assert step(70) == ("blog_target_gone", True, 2)
    switch(True)
    assert step(80) == ("blog_not_live_48h", True, 3)
    assert step(90) == ("blog_not_live_48h", True, 3)


def test_returned_blog_waits_for_page_without_stale_reason(db):
    """Блог выключили на час и вернули: 48 часов не прошло, строка снова просто ждет страницу, решать нечего."""
    cid = blog_client(db)
    aid = new_article(db, cid)
    run(db, cid)
    blog = db.scalar(select(ClientBlog).where(ClientBlog.client_id == cid))
    blog.enabled = False
    db.commit()
    alerts = Alerts()
    publisher(live(), FakeClock(now() + timedelta(minutes=16)), alerts, live_check=Page("not_found")).run_once()
    assert pub(db, aid).last_reason == "blog_target_gone"
    db.expire_all()
    db.scalar(select(ClientBlog).where(ClientBlog.client_id == cid)).enabled = True
    db.commit()
    publisher(live(), FakeClock(now() + timedelta(hours=7)), alerts, live_check=Page("not_found")).run_once()
    p = pub(db, aid)
    assert p.status == "awaiting" and p.last_reason == "blog_export" and not p.needs_human and len(alerts) == 1


def test_blog_page_404_at_48h_after_seen_mismatch_is_not_live(db):
    """Страница показывала чужой текст, а на 48-м часу отвечает 404: оповещение «страницы нет», не «не совпали»."""
    cid = blog_client(db)
    aid = new_article(db, cid)
    run(db, cid)
    confirm(db, answer="mismatch")
    assert pub(db, aid).last_reason == "blog_page_mismatch"
    alerts = Alerts()
    publisher(live(), FakeClock(now() + timedelta(hours=49)), alerts, live_check=Page("not_found")).run_once()
    assert pub(db, aid).last_reason == "blog_not_live_48h"
    assert len(alerts) == 1 and "страницы на поддомене нет" in alerts[0]


@pytest.mark.parametrize("answer,words", [("not_found", "ждем открытия страницы"),
                                          ("mismatch", "текст начала статьи пока не совпадают")])
def test_unsent_gone_alert_of_returned_blog_does_not_mention_pr(db, answer, words):
    """Оповещение «блог выключен» не ушло, а блог вернули до 48 часов: уходит текст про блог, а не «ждет слияния PR»."""
    cid = blog_client(db)
    aid = new_article(db, cid)
    run(db, cid)
    blog = db.scalar(select(ClientBlog).where(ClientBlog.client_id == cid))
    blog.enabled = False
    db.commit()
    failed = Alerts()
    failed.refuse = True
    publisher(live(), FakeClock(now() + timedelta(minutes=16)), failed, live_check=Page(answer)).run_once()
    assert pub(db, aid).last_reason == "blog_target_gone" and pub(db, aid).alert_pending
    db.expire_all()
    db.scalar(select(ClientBlog).where(ClientBlog.client_id == cid)).enabled = True
    db.commit()
    alerts = Alerts()
    publisher(live(), FakeClock(now() + timedelta(hours=7)), alerts, live_check=Page(answer)).run_once()
    assert len(alerts) == 1 and words in alerts[0] and "PR" not in alerts[0]


def test_unsent_gone_alert_of_published_blog_article_is_not_a_crash_report(db):
    """Оповещение «блог выключен» не ушло, блог вернули и страница уже открывается: не «был сбой (unknown)»."""
    cid = blog_client(db)
    aid = new_article(db, cid)
    run(db, cid)
    blog = db.scalar(select(ClientBlog).where(ClientBlog.client_id == cid))
    blog.enabled = False
    db.commit()
    failed = Alerts()
    failed.refuse = True
    publisher(live(), FakeClock(now() + timedelta(minutes=16)), failed, live_check=Page("ok")).run_once()
    db.expire_all()
    db.scalar(select(ClientBlog).where(ClientBlog.client_id == cid)).enabled = True
    db.commit()
    alerts = Alerts()
    publisher(live(), FakeClock(now() + timedelta(hours=7)), alerts, live_check=Page("ok")).run_once()
    assert pub(db, aid).status == "published"
    assert len(alerts) == 1 and "статья вышла" in alerts[0] and "unknown" not in alerts[0]


# ---------- анонс статьи блога в канал ----------

def announce(db, monkeypatch, page_ok):
    """Статья блога вышла, очередь за анонсом в Telegram. Общая проверка страницы `page_ok` подменена, запрос к имени
    блога идет настоящим кодом до соединения (соединение подменено). Итог: ответы площадки и куда шли соединения."""
    import socket

    from echo_api import site_probe

    cid = blog_client(db)
    aid = new_article(db, cid, variants=[variant()])
    c.approve_variant(db, cid, aid, "tg", variant().content_sha256, user_id=consent(db, cid, now=now()),
                      role="client", now=now())
    db.commit()
    run(db, cid)
    confirm(db)
    assert pub(db, aid).status == "published"
    address = sorted(site_probe.OWN_ADDRESSES)[0]
    connected = []

    def fake_connect(addr, *a, **k):
        connected.append(addr)
        raise ConnectionRefusedError("сети в тестах нет")

    monkeypatch.setattr(socket, "getaddrinfo", lambda host, port, *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))])
    monkeypatch.setattr(socket, "create_connection", fake_connect)
    monkeypatch.setattr(site_probe, "_own_hosts_source", site_probe._no_extra_hosts)
    platform = Platform()
    kw = {} if page_ok is None else {"page_ok": page_ok}
    publisher(Source(tg=FakeChannel(platform, channel="tg")), FakeClock(now() + timedelta(days=2)), **kw).run_once()
    return aid, platform, connected, address


def test_announce_of_blog_article_checks_page_on_own_address(db, monkeypatch):
    """Общая проверка страницы в процессе публикатора собственный адрес сервера не пускает (blocked_address), и анонс
    статьи блога не вышел бы никогда. Для статьи блога запрос идет к этому адресу с именем блога."""
    asked = []
    aid, platform, connected, address = announce(db, monkeypatch, lambda u: asked.append(u) or False)
    assert connected == [(address, 443)] and asked == []
    assert platform.calls == 0 and pub(db, aid, "tg").status == "pending"  # страница не ответила: анонс ждет


def test_announce_goes_out_when_blog_page_answers(db, monkeypatch):
    monkeypatch.setattr(live_page, "check", lambda url, *a, **k: live_page.OK if k.get("fetcher_factory") else "not_ready")
    aid, platform, _, _ = announce(db, monkeypatch, lambda u: False)
    assert platform.calls == 1 and pub(db, aid, "tg").status == "published"


def test_announce_without_page_check_sends_nothing(db, monkeypatch):
    """Проверка страницы не подключена (`page_ok` не передан): анонсов нет, исключение для блога ее не заменяет."""
    aid, platform, connected, _ = announce(db, monkeypatch, None)
    assert platform.calls == 0 and connected == [] and pub(db, aid, "tg").status == "pending"


def test_export_has_both_signatures_apart_from_the_agreed_text(db):
    """Подпись сайта и подпись Дзена (Issue #1954) едут отдельными полями и после выхода не меняются."""
    cid = blog_client(db)
    host = db.scalar(select(ClientBlog.host).where(ClientBlog.client_id == cid))
    db.execute(update(Client).where(Client.id == cid).values(dzen_url="https://dzen.ru/kuhni"))
    db.add(DzenSetup(client_id=cid, host=host, feed_status="accepted", feed_status_at=now()))
    for channel, said in (("site", "Закажите замер на kuhni.ru"), ("dzen", "Больше советов на kuhni.ru")):
        post_calls.put(db, cid, None, channel, said, user_id=None, now=T0)
    db.commit()
    aid = new_article(db, cid)
    run(db, cid)
    post_calls.drop(db, cid, None, "site")
    db.commit()
    [item] = b.articles(db, "kuhni")[0]["items"]
    assert item["call"] == '<p>Закажите замер на <a href="https://kuhni.ru">kuhni.ru</a></p>'
    assert item["feed_call"].startswith("<p>Больше советов") and "Закажите" not in item["html"]
    assert item["sha256"] == db.get(Article, aid).content_sha256
    # прежний код записывал подпись, но на страницу не ставил: номера у такой строки нет, и блог ее не показывает
    db.execute(update(Publication).where(Publication.article_id == aid).values(post_number=None))
    db.commit()
    assert b.articles(db, "kuhni")[0]["items"][0]["call"] == ""


def test_articles_export_gives_db_html_of_rows_in_the_blog(db):
    """Тексты для доставки (Issue #620): html статьи из базы (тот же, что в карточке), хеш файла, дата по Москве."""
    cid = blog_client(db)
    aid = new_article(db, cid)
    data, code = b.articles(db, "kuhni")
    assert code == 0 and data["items"] == [] and data["client_id"] == "kuhni" and data["state"] == "ready"
    run(db, cid)
    art = db.get(Article, aid)
    data, code = b.articles(db, "kuhni")
    assert code == 0 and data["skipped"] == 0
    [item] = data["items"]
    assert item["slug"] == "kak-vybrat" and item["html"] == art.html and item["sha256"] == art.content_sha256
    assert item["title"] == art.title and item["description"] == art.meta_description
    assert item["date"] == pub(db, aid).attempt_started_at.astimezone(MSK).date().isoformat()
    # статья вышла позже дня календаря и после полуночи по Москве: дата та же, что в кабинете (№1206, замечание 57)
    db.execute(update(Article).where(Article.id == aid).values(publish_after=datetime(2026, 12, 23, 21, tzinfo=timezone.utc)))
    db.execute(update(Publication).where(Publication.article_id == aid, Publication.channel == "site").values(
        attempt_started_at=datetime(2026, 12, 24, 20, 59, tzinfo=timezone.utc),
        published_at=datetime(2026, 12, 24, 21, 5, tzinfo=timezone.utc)))
    db.commit()
    assert b.articles(db, "kuhni")[0]["items"][0]["date"] == "2026-12-25"
    assert set(item) == {"slug", "title", "description", "date", "html", "sha256", "segment", "markdown", "call", "feed_call",
                         "service"}
    assert (item["call"], item["feed_call"]) == ("", "")
    assert item["markdown"] == ""  # html собран не из markdown: в ленту Дзена такая статья не идет
    assert item["segment"] == ""
    db.execute(update(Article).where(Article.id == aid).values(segment="логистика"))
    db.commit()
    assert b.articles(db, "kuhni")[0]["items"][0]["segment"] == "логистика"
    # карта и тексты из одних строк
    assert {i["slug"]: i["sha256"] for i in data["items"]} == b.export(db, "kuhni")[0]["approved"]


def test_articles_export_gives_markdown_only_equal_to_the_agreed_html(db):
    """Лента Дзена собирается из markdown: отдаем только тот, из которого получен согласованный html (Issue #1928)."""
    cid = blog_client(db)
    aid = new_article(db, cid)
    run(db, cid)
    art = db.get(Article, aid)
    art.body_md = "## Как выбрать\n\nНачните с замера.\n"
    art.html = render_markdown(art.body_md)
    art.html_sha256 = sha256_text(art.html)
    db.commit()
    assert b.articles(db, "kuhni")[0]["items"][0]["markdown"] == art.body_md
    art.body_md += "Дописано мимо согласования.\n"
    db.commit()
    assert b.articles(db, "kuhni")[0]["items"][0]["markdown"] == ""


def test_day_for_platforms_is_moscow_day():
    """День у площадок тот же, что в кабинете: после полуночи по Москве по UTC еще вчера."""
    assert _day(datetime(2026, 12, 24, 21, 1, tzinfo=timezone.utc)) == "2026-12-25"


def test_articles_export_skips_html_changed_past_import(db):
    cid = blog_client(db)
    aid = new_article(db, cid)
    run(db, cid)
    art = db.get(Article, aid)
    art.html = art.html + "<p>дописано мимо импорта</p>"
    db.commit()
    data, code = b.articles(db, "kuhni")
    assert code == 0 and data["items"] == [] and data["skipped"] == 1
    # та же проверка, что у публикатора перед отправкой (_build): хеш html при импорте; вернули текст: строка снова в выгрузке
    art.html = art.html[: -len("<p>дописано мимо импорта</p>")]
    db.commit()
    assert sha256_text(art.html) == art.html_sha256 and len(b.articles(db, "kuhni")[0]["items"]) == 1


@pytest.mark.parametrize("kw,reason", [({"verified": False}, "not_verified"), ({"enabled": False}, "disabled")])
def test_articles_export_of_not_ready_blog_is_code_3(db, kw, reason):
    blog_client(db, **kw)
    data, code = b.articles(db, "kuhni")
    assert code == 3 and data == {"schema": 1, "state": "not_ready", "reason": reason}
    assert b.articles(db, "net-takogo")[1] == 3 and b.articles(db, "../x")[1] == 3


def test_articles_export_isolation_between_clients(db):
    a = blog_client(db, slug="a", site="https://a.example", host="blog.a.example")
    bb = blog_client(db, slug="b", site="https://b.example", host="blog.b.example")
    new_article(db, a, slug="statya-a")
    new_article(db, bb, slug="statya-b")
    run(db, a)
    assert [i["slug"] for i in b.articles(db, "a")[0]["items"]] == ["statya-a"]
    assert [i["slug"] for i in b.articles(db, "b")[0]["items"]] == ["statya-b"]


def test_second_run_is_idempotent(db):
    cid = blog_client(db)
    aid = new_article(db, cid)
    run(db, cid)
    first = pub(db, aid)
    snap = (first.status, first.target, first.url, first.published_at, first.attempt_id, first.attempts, first.updated_at)
    before = blog_export_map(db, cid, HOST)
    run(db, cid)
    run(db, cid)
    second = pub(db, aid)
    assert (second.status, second.target, second.url, second.published_at, second.attempt_id, second.attempts,
            second.updated_at) == snap
    assert blog_export_map(db, cid, HOST) == before
    assert db.scalar(select(func.count()).select_from(Publication).where(Publication.article_id == aid)) == 1


def test_map_has_only_the_blog_rows_not_wordpress_or_manual(db):
    """Три статьи одного клиента: через WordPress, вручную (на поддомене), через блог. В карте только третья."""
    cid = blog_client(db, engine="wordpress", site="https://client.example", host="blog.client.example")
    db.execute(update(Client).values(internal=True))  # три статьи за один день
    user = make_user(db)
    # 1) вышла через WordPress: строка с назначением wordpress:
    wp_art = new_article(db, cid, slug="cherez-wp")
    publisher(Source(site=FakeChannel(Platform(), target="wordpress:client.example")), FakeClock(now())).run_once()
    assert pub(db, wp_art).status == "published" and pub(db, wp_art).target == "wordpress:client.example"
    # 2) вручную: человек взял строку и отметил «вышло» с адресом на поддомене сайта
    manual_art = new_article(db, cid, slug="vruchnuyu")
    assert c.take_manual(db, cid, pub(db, manual_art).id, user_id=user, role="admin", now=T0)
    db.commit()
    assert c.mark_manual_published(db, cid, pub(db, manual_art).id, url="https://blog.client.example/vruchnuyu/",
                                   user_id=user, role="admin", now=T0)
    db.commit()
    manual_row = pub(db, manual_art)
    assert manual_row.status == "published" and manual_row.mode == "manual" and manual_row.target is None
    # 3) блог: подключения WordPress нет, публикатор берет третью строку и пишет blog:
    blog_art = new_article(db, cid, slug="cherez-blog")
    publisher(live(), FakeClock(now())).run_once()
    assert pub(db, blog_art).status == "awaiting" and pub(db, blog_art).target == "blog:blog.client.example"
    assert pub(db, manual_art).mode == "manual" and pub(db, wp_art).target == "wordpress:client.example"
    assert blog_export_map(db, cid, "blog.client.example") == {"cherez-blog": db.get(Article, blog_art).content_sha256}
    data, _ = b.export(db, "kuhni")
    assert set(data["approved"]) == {"cherez-blog"}


def test_map_drops_withdrawn_article(db):
    """Снятая статья (решение 84) в карту выгрузки не попадает: ее страница на поддомене снимается."""
    cid = blog_client(db)
    aid = new_article(db, cid, slug="snyata")
    publisher(live(), FakeClock(now())).run_once()
    assert set(blog_export_map(db, cid, HOST)) == {"snyata"}
    db.get(Article, aid).withdrawn_at = now()
    db.commit()
    assert blog_export_map(db, cid, HOST) == {}


def test_map_ignores_hand_marked_row_even_with_blog_target(db):
    """Защита в глубину: строка `manual` не попадает в карту, даже если у нее оказалось назначение блога."""
    cid = blog_client(db)
    user = make_user(db)
    aid = new_article(db, cid)
    assert c.take_manual(db, cid, pub(db, aid).id, user_id=user, role="admin", now=T0)
    db.commit()
    assert c.mark_manual_published(db, cid, pub(db, aid).id, url="https://%s/kak-vybrat/" % HOST, user_id=user,
                                   role="admin", now=T0)
    p = pub(db, aid)
    p.target = blog_target(HOST)
    db.commit()
    assert blog_export_map(db, cid, HOST) == {}


def test_map_filters_by_host_and_unpublished_and_unapproved(db):
    cid = blog_client(db)
    a1 = new_article(db, cid, slug="eta")
    run(db, cid)
    assert blog_export_map(db, cid, HOST) == {"eta": db.get(Article, a1).content_sha256}
    assert blog_export_map(db, cid, "blog2.kuhni.ru") == {}          # другое имя
    assert blog_export_map(db, cid, HOST.upper()) == blog_export_map(db, cid, HOST)  # регистр имени не важен
    assert blog_export_map(db, cid, "") == {} and blog_export_map(db, cid, "  ") == {}
    art = db.get(Article, a1)
    art.approved_sha256 = None  # согласование снято: в карте нет
    db.commit()
    assert blog_export_map(db, cid, HOST) == {}


def test_map_row_without_target_is_not_in_map(db):
    """Строки, записанные до этого решения (назначения нет), в блог не попадают."""
    cid = blog_client(db)
    aid = new_article(db, cid)
    run(db, cid)
    p = pub(db, aid)
    p.target = None
    db.commit()
    assert blog_export_map(db, cid, HOST) == {}


def test_client_isolation_in_runs_and_maps(db):
    a = blog_client(db, slug="a", site="https://a.example", host="blog.a.example")
    bb = blog_client(db, slug="b", site="https://b.example", host="blog.b.example")
    aa = new_article(db, a, slug="statya-a")
    ab = new_article(db, bb, slug="statya-b")
    run(db, a)
    assert pub(db, aa).target == "blog:blog.a.example" and pub(db, ab).target == "blog:blog.b.example"
    assert blog_export_map(db, a, "blog.a.example") == {"statya-a": db.get(Article, aa).content_sha256}
    assert blog_export_map(db, bb, "blog.b.example") == {"statya-b": db.get(Article, ab).content_sha256}
    # чужое имя на своем клиенте: пусто (клиент A не видит блог клиента B и наоборот)
    assert blog_export_map(db, a, "blog.b.example") == {} and blog_export_map(db, bb, "blog.a.example") == {}
    da, _ = b.export(db, "a")
    db_, _ = b.export(db, "b")
    assert set(da["approved"]) == {"statya-a"} and set(db_["approved"]) == {"statya-b"}


def test_same_slug_in_two_clients_stays_separate(db):
    a = blog_client(db, slug="a", site="https://a.example", host="blog.a.example")
    bb = blog_client(db, slug="b", site="https://b.example", host="blog.b.example")
    aa = new_article(db, a, slug="odinakovyj", body="A")
    ab = new_article(db, bb, slug="odinakovyj", body="B")
    run(db, a)
    assert blog_export_map(db, a, "blog.a.example") == {"odinakovyj": db.get(Article, aa).content_sha256}
    assert blog_export_map(db, bb, "blog.b.example") == {"odinakovyj": db.get(Article, ab).content_sha256}
    assert db.get(Article, aa).content_sha256 != db.get(Article, ab).content_sha256


# ---------- смена площадки и имени ----------

def _unknown_on(db, cid, aid, target, clock):
    """Строка с попыткой, исход которой неизвестен, у площадки `target` (поддельная площадка, ответ потерян)."""
    plat = Platform(["timeout_after_accept"])
    publisher(Source(site=FakeChannel(plat, target=target)), clock, Alerts()).run_once()
    p = pub(db, aid)
    assert p.status == "unknown" and p.target == target
    return p


def test_blog_rename_does_not_resend_unknown_row(db):
    cid = blog_client(db)
    aid = new_article(db, cid)
    clock, alerts = FakeClock(now()), Alerts()
    _unknown_on(db, cid, aid, blog_target(HOST), clock)
    row = db.scalar(select(ClientBlog).where(ClientBlog.client_id == cid))
    row.host = "news.kuhni.ru"  # переименовали и подтвердили владение новым именем
    db.commit()
    clock.advance(minutes=11)
    publisher(live(), clock, alerts).run_once()
    p = pub(db, aid)
    assert p.status == "unknown" and p.needs_human and p.last_reason == "target_changed_since_attempt"
    assert blog_export_map(db, cid, "news.kuhni.ru") == {} and blog_export_map(db, cid, HOST) == {}
    assert len(alerts) == 1


def test_blog_rename_fails_pending_row_with_attempt(db):
    cid = blog_client(db)
    user = make_user(db)
    aid = new_article(db, cid)
    clock = FakeClock(now())
    plat = Platform(["notsent"])
    publisher(Source(site=FakeChannel(plat, target=blog_target(HOST))), clock).run_once()
    assert pub(db, aid).status == "pending" and pub(db, aid).target == blog_target(HOST)
    db.scalar(select(ClientBlog).where(ClientBlog.client_id == cid)).host = "news.kuhni.ru"
    db.commit()
    clock.advance(hours=1)
    publisher(live(), clock).run_once()
    p = pub(db, aid)
    assert p.status == "failed" and "target_changed" in p.last_reason and p.needs_human
    assert blog_export_map(db, cid, "news.kuhni.ru") == {}
    # повтор вручную подтверждает новое имя: тогда строка выходит в новый блог
    c.retry_failed(db, cid, p.id, user_id=user, role="admin", now=clock())
    db.commit()
    publisher(live(), clock).run_once()
    assert pub(db, aid).status == "awaiting" and pub(db, aid).target == "blog:news.kuhni.ru"
    assert blog_export_map(db, cid, "news.kuhni.ru") == {"kak-vybrat": db.get(Article, aid).content_sha256}


def test_published_rows_do_not_follow_a_rename(db):
    """Вышедшая под старым именем статья в новый блог молча не переезжает: решение человека (решение 120)."""
    cid = blog_client(db)
    aid = new_article(db, cid)
    run(db, cid)
    confirm(db)
    assert blog_export_map(db, cid, HOST) != {} and pub(db, aid).status == "published"
    db.scalar(select(ClientBlog).where(ClientBlog.client_id == cid)).host = "news.kuhni.ru"
    db.commit()
    run(db, cid)
    assert pub(db, aid).target == "blog:" + HOST and pub(db, aid).status == "published"
    assert blog_export_map(db, cid, "news.kuhni.ru") == {}


def test_wordpress_to_blog_does_not_resend_unknown_row(db):
    cid = blog_client(db, engine="tilda")  # клиент ушел с WordPress: движок сменили, остался блог
    aid = new_article(db, cid)
    clock, alerts = FakeClock(now()), Alerts()
    _unknown_on(db, cid, aid, "wordpress:kuhni.ru", clock)
    clock.advance(minutes=11)
    publisher(live(), clock, alerts).run_once()
    p = pub(db, aid)
    assert p.status == "unknown" and p.needs_human and p.last_reason == "target_changed_since_attempt"
    assert blog_export_map(db, cid, HOST) == {}


def test_blog_to_wordpress_does_not_resend_unknown_row(db):
    cid = blog_client(db, slug="wp", site="https://client.example", host="blog.client.example", engine="wordpress")
    aid = new_article(db, cid)
    clock, alerts = FakeClock(now()), Alerts()
    _unknown_on(db, cid, aid, blog_target("blog.client.example"), clock)
    connect(db, cid, site_url="https://client.example")  # клиент подключил WordPress: побеждает он
    fake = wp_fake()

    def factory(creds):
        return WordPressAdapter(creds, marker_secret=SECRET, transport=httpx.MockTransport(fake), resolver=resolve_public)

    clock.advance(minutes=11)
    publisher(LiveSource(SECRET, adapter_factory=factory), clock, alerts).run_once()
    p = pub(db, aid)
    assert p.status == "unknown" and p.needs_human and p.last_reason == "target_changed_since_attempt"
    assert fake.posts == [] and fake.requests == []  # в WordPress ничего не ушло, сверки там тоже не было


def test_plain_host_target_is_not_blog_target():
    """Назначение блога не совпадает ни с голым хостом (прежний вид), ни с WordPress того же адреса."""
    assert blog_target("Blog.Kuhni.ru ") == "blog:blog.kuhni.ru"
    assert blog_target(HOST) != HOST and blog_target(HOST) != "wordpress:" + HOST


def test_longest_blog_host_fits_the_target_field_without_hash(db):
    """Имя блога не длиннее 240 знаков (blog.normalize_host), `blog:` плюс имя не больше 245: в поле (255) влезает без
    хеша; и публикатор, и карта идут через fit_target, расхождения нет."""
    host = ("a" * 60 + ".") * 3 + "c" * 45 + ".kuhni.ru"
    assert len(host) <= 240
    cid = blog_client(db, host=host)
    aid = new_article(db, cid)
    run(db, cid)
    p = pub(db, aid)
    assert p.status == "awaiting" and p.target == "blog:" + host and len(p.target) <= 255
    assert blog_export_map(db, cid, host) == {"kak-vybrat": db.get(Article, aid).content_sha256}
    assert blog_export_map(db, cid, host[:-1] + "x") == {}


# ---------- подпись данных: блог не собирается заново, пока статьи прежние (Issue #634, A10-10) ----------

def _data(db):
    db.expire_all()
    return b.export(db, "kuhni")[0]["data"]


def test_export_signature_covers_everything_the_pages_are_built_from(db):
    """Любое поле, которое попадает в выгрузку текстов, меняет подпись; повторный запрос и сосед ее не меняют."""
    cid = blog_client(db)
    aid = new_article(db, cid)
    run(db, cid)
    first = _data(db)
    assert re.fullmatch("[0-9a-f]{64}", first) and _data(db) == first
    # поля строк, из которых `articles` собирает элемент; новое поле попадет в подпись само: она считается по всей строке
    seen = {first}
    for table, key, column, value in (
            ("article", "id", "title", "Другой заголовок"), ("article", "id", "html", "<p>Другой текст</p>"),
            ("article", "id", "html_sha256", "0" * 64), ("article", "id", "body_md", "Другой текст"),
            ("article", "id", "meta_description", "Другое описание"), ("article", "id", "segment", "med"),
            ("publication", "article_id", "published_at", now()), ("publication", "article_id", "call_text", "Призыв"),
            ("publication", "article_id", "feed_call_text", "Призыв для ленты"),
            ("publication", "article_id", "attempt_started_at", now() - timedelta(days=3))):
        where = " AND channel = 'site'" if table == "publication" else ""
        db.execute(text("UPDATE %s SET %s = :v WHERE %s = :id%s" % (table, column, key, where)), {"v": value, "id": aid})
        got = _data(db)
        assert got not in seen, column
        seen.add(got)


def test_export_signature_changes_when_the_list_of_articles_changes(db):
    cid = blog_client(db)
    new_article(db, cid)
    run(db, cid)
    one = _data(db)
    other = blog_client(db, slug="sosed", site="https://sosed.example", host="blog.sosed.example")
    new_article(db, other)
    run(db, other)
    assert _data(db) == one  # статьи соседа подпись не меняют
    aid = db.scalar(select(Article.id).where(Article.client_id == cid))
    db.execute(update(Article).where(Article.id == aid).values(withdrawn_at=now()))
    assert _data(db) != one and b.export(db, "kuhni")[0]["approved"] == {}


# ---------- способ сменился, пока проход уже шел (решение 1429) ----------

def _leave_blog(db, cid, place="path"):
    """DELETE /api/blog и ответ «в разделе сайта» другим запросом."""
    with Session(bind=db.get_bind()) as other:
        b.disable(other, other.get(Client, cid), None)
        site = other.scalar(select(Site).where(Site.client_id == cid))
        site.blog_place, site.blog_url = place, SITE + "/blog/" if place == "path" else None
        other.commit()


def _untouched(db, aid):
    row = pub(db, aid)
    return (row.status, row.target, row.attempt_id, row.attempt_started_at, row.attempt_sha256, row.maybe_posted, row.url
            ) == ("pending", None, None, None, None, False, None)


def test_blog_left_between_adapter_and_claim_keeps_article_for_the_new_way(db):
    cid = blog_client(db)
    aid = new_article(db, cid)

    class Late(LiveSource):
        def get(self, *a):
            adapter = super().get(*a)
            _leave_blog(db, cid)
            return adapter

    rep = publisher(Late(SECRET), FakeClock(now())).run_once()
    assert rep.counts["way_changed"] == 1 and not rep.counts.get("claimed")
    assert _untouched(db, aid)
    # клиент вернул блог под другим именем: статья выходит туда, прежнего назначения у нее нет
    with Session(bind=db.get_bind()) as other:
        site = other.scalar(select(Site).where(Site.client_id == cid))
        site.blog_place, site.blog_url = "subdomain", None
        blog = b.get(other, cid)
        blog.host, blog.enabled, blog.verified_at = "news.kuhni.ru", True, now()
        other.commit()
    publisher(live(), FakeClock(now())).run_once()
    db.expire_all()
    assert (pub(db, aid).status, pub(db, aid).target) == ("awaiting", "blog:news.kuhni.ru")


@pytest.mark.parametrize("when", ["before_send", "in_send"])
def test_blog_left_after_claim_returns_article_as_it_was(db, monkeypatch, when):
    cid = blog_client(db)
    aid = new_article(db, cid)
    clock = FakeClock(now())
    p = publisher(live(), clock)
    if when == "before_send":
        real = p.publish_claimed
        p.publish_claimed = lambda *a: (_leave_blog(db, cid), real(*a))[1]
    else:
        send = BlogChannel.publish
        monkeypatch.setattr(BlogChannel, "publish", lambda self, item: (_leave_blog(db, cid), send(self, item))[1])
    rep = p.run_once()
    db.expire_all()
    assert rep.counts["claimed"] == 1 and rep.counts["pending"] == 1 and not rep.counts.get("awaiting")
    assert _untouched(db, aid) and pub(db, aid).last_reason == "way_changed"
    assert blog_export_map(db, cid, HOST) == {}


def test_still_current_follows_the_same_choice_as_get(db):
    """WordPress отключили, а блог остался: адаптер WordPress устарел, блог действует."""
    cid = blog_client(db, slug="cur", site="https://client.example", host="blog.client.example", engine="wordpress")
    connect(db, cid, site_url="https://client.example")
    src = wp_source()
    wp = src.get(db, cid, "site")
    blog = BlogChannel("blog.client.example")
    assert src.still_current(db, cid, "site", wp) and not src.still_current(db, cid, "site", blog)
    wpc.revoke(db, cid, None)
    db.commit()
    assert not src.still_current(db, cid, "site", wp) and src.still_current(db, cid, "site", blog)
    assert not src.still_current(db, cid, "site", BlogChannel("news.client.example"))
    assert src.still_current(db, cid, "tg", wp)  # анонсы сверяет crosspost.allows


def test_wordpress_disconnected_after_claim_gets_no_request(db):
    """Правило общее: WordPress отключили между захватом и отправкой, запроса на сайт нет, статья ждет в очереди."""
    cid = blog_client(db, slug="cut", site="https://client.example", host="blog.client.example", engine="wordpress")
    connect(db, cid, site_url="https://client.example")
    aid = new_article(db, cid)
    asked = []

    def factory(creds):
        def refuse(request):
            asked.append(request.url)
            return httpx.Response(500)
        return WordPressAdapter(creds, marker_secret=SECRET, transport=httpx.MockTransport(refuse),
                                resolver=resolve_public)

    clock = FakeClock(now())
    p = publisher(wp_source(adapter_factory=factory), clock)
    real = p.publish_claimed

    def cut(*a):
        with Session(bind=db.get_bind()) as other:
            wpc.revoke(other, cid, None)
            other.commit()
        return real(*a)

    p.publish_claimed = cut
    p.run_once()
    db.expire_all()
    assert asked == [] and _untouched(db, aid)
    publisher(live(), clock).run_once()  # следующий проход: действует блог
    db.expire_all()
    assert pub(db, aid).target == "blog:blog.client.example"


def test_way_changed_before_reconcile_keeps_the_reconcile_mark(db):
    """Ручной повтор ждет сверки прошлой попытки: прежний способ ее не делает, отметка остается следующему."""
    cid = blog_client(db)
    aid = new_article(db, cid)
    started = now() - timedelta(days=2)
    row = pub(db, aid)
    row.reconcile_first, row.maybe_posted, row.target = True, True, blog_target(HOST)
    row.attempt_started_at, row.attempt_sha256 = started, "c" * 64
    row.reconcile_after = after = now() + timedelta(minutes=9)
    db.commit()
    p = publisher(live(), FakeClock(now()))
    real = p.publish_claimed
    p.publish_claimed = lambda *a: (_leave_blog(db, cid), real(*a))[1]
    p.run_once()
    db.expire_all()
    row = pub(db, aid)
    assert (row.status, row.last_reason, row.reconcile_first, row.maybe_posted) == ("pending", "way_changed", True, True)
    assert row.reconcile_after == after
    assert (row.target, row.attempt_started_at, row.attempt_sha256) == (blog_target(HOST), started, "c" * 64)


def test_way_changed_does_not_shorten_the_wait_before_reconcile(db):
    """Сайт дописывает пост после обрыва: отключение и новое подключение посреди ожидания не дают второй копии статьи."""
    url = "https://client.example"
    cid = blog_client(db, site=url, host="blog.client.example", engine="wordpress", verified=False)
    connect(db, cid, site_url=url)
    aid, user = new_article(db, cid), make_user(db)
    clock, plat = FakeClock(now()), Platform(script=["late"])

    class Slow(FakeChannel):
        def publish(self, item):
            if not plat.calls:
                clock.advance(minutes=8)  # обрыв замечен через 8 минут: сверка не раньше чем через 18 от начала
            return super().publish(item)

    class Switching(LiveSource):
        def get(self, db, client_id, channel):
            real = super().get(db, client_id, channel)
            return Slow(plat, target=real.target()) if real is not None else None

    p = publisher(Switching(SECRET), clock)
    p.run_once()
    db.expire_all()
    assert pub(db, aid).status == "unknown"
    assert c.resolve_unknown(db, cid, pub(db, aid).id, "not_published", user_id=user, role="client", now=clock(),
                             confirmed=True)
    db.commit()
    real = p.publish_claimed

    def cut(*a):
        with Session(bind=db.get_bind()) as other:
            wpc.revoke(other, cid, None)
            other.commit()
        return real(*a)

    p.publish_claimed = cut
    p.run_once()
    db.expire_all()
    assert (pub(db, aid).status, pub(db, aid).last_reason) == ("pending", "way_changed")
    p.publish_claimed = real
    connect(db, cid, site_url=url)
    clock.advance(minutes=4)  # 12 минут от начала: сверять рано, поста еще нет
    p.run_once()
    plat.flush_late()
    clock.advance(minutes=8)
    p.run_once()
    db.expire_all()
    assert (plat.count(), pub(db, aid).status) == (1, "published")
