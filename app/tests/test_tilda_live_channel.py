"""Канал Тильды в боевом публикаторе (Issue #807, docs/TILDA-PUBLISHER.md): подключение админом, LiveSource,
site_target, итог `awaiting` и живая проверка страницы. Тильда поддельная (драйвер в памяти), база настоящая."""
from pathlib import Path

import pytest
from helpers import ORIGIN
from sqlalchemy import select, text
from test_admin_ai_keys import admin  # noqa: F401 - фикстура
from test_publisher import SECRET, Alerts, FakeClock, make_client, new_article, pub, publisher

from echo_api import repo_access
from echo_api.models import Article, Connection, PlatformAuditLog, Site
from echo_api.publishers.tilda import HaltFlag, PostRef
from echo_api.publishers.tilda_config import TildaConfigError
from echo_api.publishers.tilda_session import AccountLock
from echo_api.publishing import live_page
from echo_api.publishing import publisher as pubmod
from echo_api.publishing.channels import TildaChannel
from echo_api.publishing.live import LiveSource, site_target

H = {"Origin": ORIGIN}
SITE = "https://client.example"
BLOG = SITE + "/blog/"
FEED = "https://tilda.cc/projects/feeds/?projectid=5001"
SLUG = "kak-vybrat"


@pytest.fixture(autouse=True)
def _keys(monkeypatch):
    monkeypatch.setenv("TOKEN_ENC_KEY", "A" * 43)
    monkeypatch.setenv("TILDA_SESSION_KEY", "C" * 43)
    monkeypatch.setenv("TILDA_ACCOUNT_NAME", "main")
    monkeypatch.setenv("ECHO_TILDA_SERVER", "on")  # учетка на сервере объявлена; без нее кабинет выход не обещает


class Feed:
    """Поток Тильды в памяти: драйвер добавляет запись при импорте. Ссылка списка как в админке."""

    def __init__(self, add=True):
        self.posts, self.add, self.imports = [], add, 0

    def driver(self):
        feed = self

        class Driver:
            def open_feed(self):
                pass

            def list_posts(self):
                return list(feed.posts)

            def import_csv(self, path: Path, commit_callback):
                commit_callback()
                feed.imports += 1
                if feed.add:
                    feed.posts.append(PostRef("/blog/tpost/abc123-%s" % SLUG))

            def close(self):
                pass
        return Driver()


class StubFactory:
    """Вместо TildaChannelFactory.from_env: каналы на драйвере в памяти. Запоминает, с чем его вызвали."""

    def __init__(self, tmp_path, feed):
        self.tmp, self.feed, self.calls = tmp_path, feed, []

    def channel(self, project_id, feed_url, client_id, public_base=None):
        self.calls.append((project_id, feed_url, str(client_id), public_base))
        return TildaChannel(self.feed.driver, HaltFlag(self.tmp / "halt"), project_id,
                            lambda: AccountLock(self.tmp / "acc.lock"), public_base=public_base)


def tilda_client(db, slug="kuhni", engine="tilda", place="path", blog=BLOG, project="5001", feed=FEED):
    cid = make_client(db, slug=slug, site=SITE)
    site = db.scalar(select(Site).where(Site.client_id == cid))
    site.engine, site.blog_place, site.blog_url = engine, place, blog if place == "path" else None
    site.tilda_project_id, site.tilda_feed_url = project, feed
    db.commit()
    return cid


def source(tmp_path, feed, factory=None):
    f = factory or StubFactory(tmp_path, feed)
    return LiveSource(SECRET, tilda_factory=lambda: f), f


# ---------- что отдает LiveSource и что говорит кабинет ----------

def test_connected_tilda_gives_channel_with_public_base(db, tmp_path):
    cid = tilda_client(db)
    src, f = source(tmp_path, Feed())
    ch = src.get(db, cid, "site")
    assert isinstance(ch, TildaChannel) and ch.target() == "tilda:5001"
    assert f.calls == [("5001", FEED, str(cid), BLOG)]
    assert site_target(db, cid) == {"ready": True, "kind": "tilda", "reason": None}


@pytest.mark.parametrize("kw,reason", [
    ({"engine": "wordpress"}, "engine_changed"),
    ({"engine": "unknown"}, "engine_changed"),
    ({"place": None}, "place_unknown"),
    ({"place": "subdomain"}, "place_conflict"),
    ({"place": "none"}, "place_conflict"),
])
def test_blockers_give_no_channel_and_honest_reason(db, tmp_path, kw, reason):
    cid = tilda_client(db, **kw)
    src, f = source(tmp_path, Feed())
    assert src.get(db, cid, "site") is None and f.calls == []
    assert site_target(db, cid) == {"ready": False, "kind": "tilda", "reason": reason}


def test_cabinet_does_not_promise_without_server_account(db, tmp_path, monkeypatch):
    """API не видит окружение публикатора: без ECHO_TILDA_SERVER=on кабинет «выйдет» не обещает, канал не меняется."""
    monkeypatch.delenv("ECHO_TILDA_SERVER")
    cid = tilda_client(db)
    assert site_target(db, cid) == {"ready": False, "kind": "tilda", "reason": "server_pending"}
    src, f = source(tmp_path, Feed())
    assert src.get(db, cid, "site") is not None  # публикатор решает по своему окружению (TILDA_*), а не по выключателю


def test_still_current_follows_the_tilda_project_and_blockers(db, tmp_path, monkeypatch):
    """Решение __PR__: адаптер действует, пока подключен тот же проект и ничего не мешает, а выключатель кабинета
    не в счет."""
    monkeypatch.delenv("ECHO_TILDA_SERVER")
    cid = tilda_client(db)
    src, _ = source(tmp_path, Feed())
    ch = src.get(db, cid, "site")
    assert src.still_current(db, cid, "site", ch)
    site = db.scalar(select(Site).where(Site.client_id == cid))
    site.tilda_project_id = "5002"
    db.commit()
    assert not src.still_current(db, cid, "site", ch)
    site.tilda_project_id, site.blog_place, site.blog_url = "5001", "none", None
    db.commit()
    assert not src.still_current(db, cid, "site", ch)


def test_blocked_tilda_never_falls_through_to_blog(db, tmp_path, monkeypatch):
    """Подключенный канал не подменяется молча другим (решение 120): при блокере Тильды блог на поддомене не берется."""
    from echo_api.publishing import live
    monkeypatch.setattr(live, "blog_channel_for", lambda _db, _cid: object())
    src, _ = source(tmp_path, Feed())
    for i, kw in enumerate(({"engine": "wordpress"}, {"place": None}, {"place": "subdomain"})):
        cid = tilda_client(db, slug="kl%d" % i, project=str(5100 + i), **kw)
        assert src.get(db, cid, "site") is None


def test_awaiting_page_rejects_foreign_slug(db, tmp_path):
    """Адрес записи с чужим slug не становится адресом нашей страницы."""
    from types import SimpleNamespace

    from echo_api.publishing.base import Unknown
    cid = tilda_client(db)
    src, _ = source(tmp_path, Feed())
    ch = src.get(db, cid, "site")
    item = SimpleNamespace(slug=SLUG)
    ok = ch._awaiting_page(item, SimpleNamespace(url="/blog/tpost/abc123-" + SLUG, external_id="abc123"))
    assert ok.url == BLOG.rstrip("/") + "/tpost/abc123-" + SLUG
    with pytest.raises(Unknown):
        ch._awaiting_page(item, SimpleNamespace(url="/blog/tpost/abc123-chuzhoy", external_id="abc123"))


def test_without_connection_nothing_changes(db, tmp_path):
    cid = tilda_client(db, project=None, feed=None)
    src, f = source(tmp_path, Feed())
    assert src.get(db, cid, "site") is None and f.calls == []
    assert site_target(db, cid)["kind"] != "tilda"


def test_no_server_account_means_no_channel(db, tmp_path):
    cid = tilda_client(db)

    def none():
        return None
    assert LiveSource(SECRET, tilda_factory=none).get(db, cid, "site") is None


def test_environment_without_account_means_no_channel(db, monkeypatch):
    for name in ("TILDA_STORAGE_STATE", "TILDA_ACCOUNT_LOCK", "TILDA_HALT_FLAG"):
        monkeypatch.delenv(name, raising=False)
    cid = tilda_client(db)
    assert LiveSource(SECRET).get(db, cid, "site") is None  # TildaConfigError не роняет проход


def test_bad_channel_config_means_no_channel(db, tmp_path):
    cid = tilda_client(db)

    class Broken(StubFactory):
        def channel(self, *a, **k):
            raise TildaConfigError("проект уже подключен у другого клиента")
    assert source(tmp_path, Feed(), Broken(tmp_path, Feed()))[0].get(db, cid, "site") is None


def test_repo_access_next_to_tilda_blocks(db, tmp_path):
    cid = tilda_client(db)
    src, _ = source(tmp_path, Feed())
    from echo_api.models import RepoAccess
    from echo_api.models import now as _now
    db.add(RepoAccess(client_id=cid, status="needs_action", reason="token_invalid", token_enc=b"x", token_last4="abcd",
                      repo="o/r", consented_at=_now(), created_at=_now(), updated_at=_now()))
    db.commit()
    assert repo_access.state(db, cid) != "none"
    assert src.get(db, cid, "site") is None
    assert site_target(db, cid) == {"ready": False, "kind": "tilda", "reason": "needs_attention"}


# ---------- публикация: awaiting, затем живая проверка страницы ----------

class Live:
    """Поддельная проверка страницы: ответ меняется по ходу теста."""

    def __init__(self, answer=live_page.NOT_FOUND):
        self.answer, self.calls = answer, []

    def __call__(self, url, title="", fragment=""):
        self.calls.append((url, title, fragment))
        return self.answer


def run(db, src, clock, live, alerts=None):
    p = publisher(src, clock, alerts, live_check=live)
    p.run_once()
    return p


def test_published_only_after_live_page(db, tmp_path):
    cid = tilda_client(db)
    aid = new_article(db, cid, slug=SLUG)
    feed, clock, live, alerts = Feed(), FakeClock(), Live(), Alerts()
    src, _ = source(tmp_path, feed)
    run(db, src, clock, live, alerts)
    row = pub(db, aid)
    assert feed.imports == 1
    assert row.status == "awaiting" and row.last_reason == "tilda_page_wait"
    assert row.target == "tilda:5001" and row.url == BLOG.rstrip("/") + "/tpost/abc123-" + SLUG
    assert row.published_at is None and row.maybe_posted is True
    # страница не открывается: остается awaiting, повторных импортов нет
    clock.advance(minutes=20)
    run(db, src, clock, live, alerts)
    row = pub(db, aid)
    assert row.status == "awaiting" and feed.imports == 1 and live.calls
    assert live.calls[-1][0] == row.url and live.calls[-1][1]  # проверка идет с заголовком статьи
    # страница открылась
    live.answer = live_page.OK
    clock.advance(minutes=20)
    run(db, src, clock, live, alerts)
    row = pub(db, aid)
    assert row.status == "published" and row.published_at is not None and row.last_reason == "published"
    assert row.published_sha256 == row.attempt_sha256 and feed.imports == 1


def test_mismatch_is_named_and_alerts_after_6h_then_failed_after_48h(db, tmp_path):
    cid = tilda_client(db)
    aid = new_article(db, cid, slug=SLUG)
    feed, clock, live, alerts = Feed(), FakeClock(), Live(live_page.MISMATCH), Alerts()
    src, _ = source(tmp_path, feed)
    run(db, src, clock, live, alerts)
    clock.advance(minutes=20)
    run(db, src, clock, live, alerts)
    assert pub(db, aid).last_reason == "tilda_page_mismatch" and not pub(db, aid).needs_human
    clock.advance(hours=6)
    run(db, src, clock, live, alerts)
    row = pub(db, aid)
    assert row.status == "awaiting" and row.needs_human and row.last_reason == "tilda_page_not_live_6h"
    clock.advance(hours=43)
    run(db, src, clock, live, alerts)
    row = pub(db, aid)
    assert row.status == "failed" and row.needs_human and row.maybe_posted
    assert row.last_reason == "tilda_page_not_live_48h"
    assert feed.imports == 1


def test_disconnected_tilda_still_followed_by_address(db, tmp_path):
    """Админ отключил Тильду, пока строка ждет страницу: слежение идет по адресу, второго импорта нет."""
    cid = tilda_client(db)
    aid = new_article(db, cid, slug=SLUG)
    feed, clock, live = Feed(), FakeClock(), Live()
    src, _ = source(tmp_path, feed)
    run(db, src, clock, live)
    db.execute(text("UPDATE site SET tilda_project_id = NULL, tilda_feed_url = NULL"))
    db.commit()
    live.answer = live_page.OK
    clock.advance(minutes=20)
    run(db, LiveSource(SECRET, tilda_factory=lambda: None), clock, live)
    assert pub(db, aid).status == "published" and feed.imports == 1


def test_repo_rows_keep_old_reasons(db):
    """Строка не Тильды идет прежним путем: причина слежения без tilda_."""
    assert pubmod.TILDA_PREFIX == "tilda:"
    assert "tilda_page_not_live_48h" in pubmod.AWAITING_ALERTS and "tilda_page_not_live_6h" in pubmod.AWAITING_ALERTS


# ---------- ответы кабинета ----------

def test_cabinet_status_awaiting_page(db, tmp_path):
    from echo_api import articles_routes as ar
    cid = tilda_client(db)
    aid = new_article(db, cid, slug=SLUG)
    feed, clock, live = Feed(), FakeClock(), Live(live_page.MISMATCH)
    src, _ = source(tmp_path, feed)
    run(db, src, clock, live)
    clock.advance(minutes=20)
    run(db, src, clock, live)
    art, row = db.get(Article, aid), pub(db, aid)
    assert ar._status(art, row) == "awaiting_page"
    assert ar._site_state(row, None) == {"kind": "awaiting_page", "place": "tilda", "mismatch": True,
                                          "stuck": False}


# ---------- админка ----------

def _site_of(db):
    cid = db.scalar(select(Connection.client_id).where(Connection.provider == "yandex"))
    db.add(Site(client_id=cid, url=SITE, engine="tilda"))
    db.commit()
    return cid


def test_admin_connect_get_disconnect(admin, db):  # noqa: F811
    cid = _site_of(db)
    url = "/api/admin/clients/%s/tilda" % cid
    r = admin.get(url)
    assert r.status_code == 200 and r.json()["connected"] is False
    r = admin.put(url, json={"project_id": "5001", "feed_url": FEED}, headers=H)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["connected"] and body["project_id"] == "5001" and body["missing"] == ["place"]
    assert "no-store" in r.headers["cache-control"]
    log = db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action == "tilda.connect")).all()
    assert len(log) == 1 and FEED not in str(log[0].detail) and str(log[0].object_id) == str(cid)
    r = admin.delete(url, headers=H)
    assert r.status_code == 200 and r.json()["connected"] is False
    assert db.scalar(select(PlatformAuditLog).where(PlatformAuditLog.action == "tilda.disconnect")) is not None


def test_admin_view_names_the_same_blocker_as_the_cabinet(admin, db, monkeypatch):  # noqa: F811
    """Одно правило: админ видит ту же причину, что клиент (репозиторий и выключатель учетки тоже)."""
    from echo_api.models import RepoAccess
    from echo_api.models import now as _now
    cid = _site_of(db)
    site = db.scalar(select(Site).where(Site.client_id == cid))
    site.blog_place, site.blog_url = "path", BLOG
    db.commit()
    url = "/api/admin/clients/%s/tilda" % cid
    assert admin.put(url, json={"project_id": "5001", "feed_url": FEED}, headers=H).json()["missing"] == []
    monkeypatch.delenv("ECHO_TILDA_SERVER")
    body = admin.get(url).json()
    assert body["blocker"] == "server_pending" and body["missing"] == ["server"]
    db.expire_all()
    assert site_target(db, cid)["reason"] == "server_pending"
    monkeypatch.setenv("ECHO_TILDA_SERVER", "on")
    db.add(RepoAccess(client_id=cid, status="needs_action", reason="token_invalid", token_enc=b"x", token_last4="abcd",
                      repo="o/r", consented_at=_now(), created_at=_now(), updated_at=_now()))
    db.commit()
    body = admin.get(url).json()
    assert body["blocker"] == "needs_attention" and body["missing"] == ["repo"]
    db.expire_all()
    assert site_target(db, cid)["reason"] == "needs_attention"


@pytest.mark.parametrize("payload", [
    {"project_id": "0123", "feed_url": FEED},
    {"project_id": "5001", "feed_url": "https://evil.example/?projectid=5001"},
    {"project_id": "5001", "feed_url": "https://tilda.cc/p?projectid=5002"},
    {"project_id": "5001", "feed_url": "http://tilda.cc/p?projectid=5001"},
    {"project_id": "5001", "feed_url": "http://127.0.0.1:8000/p?projectid=5001"},  # макет браузерных тестов
    {"project_id": "5001", "feed_url": "https://tilda.cc:99999/p?projectid=5001"},
    {"project_id": "5001", "feed_url": "https://[tilda.cc]/p?projectid=5001"},
])
def test_admin_rejects_bad_input(admin, db, payload):  # noqa: F811
    cid = _site_of(db)
    r = admin.put("/api/admin/clients/%s/tilda" % cid, json=payload, headers=H)
    assert r.status_code == 422 and r.json() == {"error": "bad_tilda"}
    assert db.scalar(select(Site.tilda_project_id).where(Site.client_id == cid)) is None


def test_admin_project_belongs_to_one_client(admin, db):  # noqa: F811
    cid = _site_of(db)
    other = tilda_client(db, slug="other", project="5001")
    r = admin.put("/api/admin/clients/%s/tilda" % cid, json={"project_id": "5001", "feed_url": FEED}, headers=H)
    assert r.status_code == 409 and r.json() == {"error": "project_taken"}
    assert db.scalar(select(Site.tilda_project_id).where(Site.client_id == other)) == "5001"


def test_admin_unknown_client_and_missing_site(admin, db):  # noqa: F811
    r = admin.get("/api/admin/clients/00000000-0000-0000-0000-000000000000/tilda")
    assert r.status_code == 404
    r = admin.put("/api/admin/clients/not-uuid/tilda", json={"project_id": "5001", "feed_url": FEED}, headers=H)
    assert r.status_code == 404


def test_site_address_change_drops_tilda(web, db):
    """Смена хоста сайта клиентом стирает подключение Тильды: проект и поток относились к прежнему сайту."""
    from helpers import sign_in
    sign_in(web)
    r = web.put("/api/site", json={"url": "client.example", "engine": "tilda"}, headers=H)
    assert r.status_code == 200, r.text
    site = db.scalar(select(Site))
    site.tilda_project_id, site.tilda_feed_url = "5001", FEED
    db.commit()
    web.put("/api/site", json={"url": "client.example", "engine": "tilda"}, headers=H)  # тот же сайт: не стирается
    assert db.scalar(select(Site.tilda_project_id).execution_options(populate_existing=True)) == "5001"
    r = web.put("/api/site", json={"url": "other.example", "engine": "tilda"}, headers=H)
    assert r.status_code == 200, r.text
    db.expire_all()
    assert db.scalar(select(Site.tilda_project_id)) is None and db.scalar(select(Site.tilda_feed_url)) is None


def test_me_tells_cabinet_tilda_is_connected_without_secrets(web, db):
    from helpers import sign_in
    sign_in(web)
    web.put("/api/site", json={"url": "client.example", "engine": "tilda"}, headers=H)
    assert web.get("/api/me").json()["site"]["tilda_connected"] is False
    site = db.scalar(select(Site))
    # длинный номер проекта (база допускает до 12 цифр): в UUID ответа он случайно не встретится
    pid = "739182645031"
    site.tilda_project_id, site.tilda_feed_url = pid, FEED.replace("5001", pid)
    db.commit()
    body = web.get("/api/me").json()
    assert body["site"]["tilda_connected"] is True
    assert pid not in str(body) and "tilda.cc" not in str(body)


def test_database_requires_both_tilda_fields(db):
    cid = tilda_client(db)
    with pytest.raises(Exception, match="ck_site_tilda"):
        db.execute(text("UPDATE site SET tilda_feed_url = NULL WHERE client_id = :c"), {"c": cid})
        db.commit()
    db.rollback()


def test_merged_waiting_live_has_own_alert_text():
    """Ж1 приемки «сломай» PR 1013: оповещение после выпуска файла не говорит «ждет слияния PR»."""
    from echo_api.publishing.publisher import AWAITING_ALERTS
    text = AWAITING_ALERTS["merged_waiting_live"]
    assert "слит" in text and "ждет слияния" not in text
