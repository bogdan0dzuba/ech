"""Гонки сборки стратегии с отключением Google и Яндекса на двух соединениях (решение 1507, приемка PR 1507, С1-С3)."""
import json
import threading

import pytest
from sqlalchemy import create_engine, select, update
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool
from test_webmaster_queries import _strategy_with_shows, on  # noqa: F401

from echo_api import connections, google_oauth, site_health, webmaster_queries
from echo_api import strategy_service as svc
from echo_api.database import database_url
from echo_api.models import Connection, Site, Strategy

SEEN = 98765


@pytest.fixture
def engine():
    engine = create_engine(database_url(), poolclass=NullPool)
    yield engine
    engine.dispose()


@pytest.fixture
def ready(web, db, gw, monkeypatch):
    """Проект с Яндексом и Google; «Здоровье сайта» отдает числа Google."""
    cid = _strategy_with_shows(web, db, gw, monkeypatch)
    uid = db.scalar(select(Connection.created_by).where(Connection.client_id == cid))
    db.add(Connection(client_id=cid, provider="google", provider_uid="", status="active",
                      scopes=" ".join(google_oauth.SCOPES), created_by=uid))
    db.execute(update(Site).where(Site.client_id == cid).values(gsc_site_url="sc-domain:x.ru", ga4_property_id="1"))
    url = db.scalar(select(Site.url).where(Site.client_id == cid))
    db.commit()
    health = {"generated_at": "2026-12-23T00:00:00+00:00", "site": url, "sources": [
        {"key": key, "title": key, "origin": "Google", "status": "ok", "items": [{"label": "l", "value": SEEN}]}
        for key in svc._GOOGLE_HEALTH_KEYS.values()]}
    monkeypatch.setattr(site_health, "build", lambda *a, **k: health)
    return cid, uid


def left(db, cid):
    db.expire_all()
    rows = db.scalars(select(Strategy).where(Strategy.client_id == cid))
    return [r.version for r in rows if str(SEEN) in json.dumps(r.result)]


def in_thread(engine, errors, fn):
    def run():
        try:
            with Session(engine) as s:
                fn(s)
                s.commit()
        except Exception as exc:  # noqa: BLE001
            errors.append(repr(getattr(exc, "orig", exc))[:200])
    thread = threading.Thread(target=run)
    thread.start()
    return thread


@pytest.mark.parametrize("build_first", [True, False])
def test_google_disconnect_and_build(on, ready, db, engine, build_first):  # noqa: F811
    cid, uid = ready
    steps = [lambda s: svc.build(s, cid, uid),
             lambda s: connections.revoke(s, cid, provider="google", commit=False)]
    first, second = steps if build_first else steps[::-1]
    errors = []
    with Session(engine) as s:
        first(s)
        s.flush()
        thread = in_thread(engine, errors, second)
        thread.join(timeout=1)
        assert thread.is_alive()  # второй ждет первого
        s.commit()
    thread.join(timeout=20)
    assert not thread.is_alive() and errors == [] and left(db, cid) == []


def test_build_drops_numbers_of_a_replaced_google_site(on, ready, db, engine, monkeypatch):  # noqa: F811
    """Пока собиралось здоровье, Google отключили и выбрали другой сайт: числа прежнего в версию не идут."""
    cid, uid = ready
    health = site_health.build()

    def slow(*a, **k):
        with Session(engine) as s:
            connections.revoke(s, cid, provider="google", commit=False)
            s.execute(update(Site).where(Site.client_id == cid).values(gsc_site_url="https://x.ru/", ga4_property_id="2"))
            s.commit()
        return health

    monkeypatch.setattr(site_health, "build", slow)
    svc.build(db, cid, uid)
    db.commit()
    assert left(db, cid) == []


def test_yandex_disconnect_does_not_deadlock_with_build(on, ready, engine, monkeypatch):  # noqa: F811
    """Отзыв Яндекса держит строку подключения и ждет блокировку отчета; сборка берет их в том же порядке."""
    cid, uid = ready
    calculating, erasing = threading.Event(), threading.Event()
    calculate, erase = svc.calculate, webmaster_queries.erase

    def slow_calculate(*a, **k):
        calculating.set()
        erasing.wait(1)
        return calculate(*a, **k)

    def marked_erase(*a, **k):
        erasing.set()
        return erase(*a, **k)

    monkeypatch.setattr(svc, "calculate", slow_calculate)
    monkeypatch.setattr(webmaster_queries, "erase", marked_erase)
    errors = []
    build = in_thread(engine, errors, lambda s: svc.build(s, cid, uid))
    assert calculating.wait(10)
    revoke = in_thread(engine, errors, lambda s: connections.revoke(s, cid, commit=False))
    for thread in (build, revoke):
        thread.join(timeout=20)
        assert not thread.is_alive()
    assert errors == []
