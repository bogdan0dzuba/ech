"""Сводка движка: доступ владельца и агрегаты без данных отдельных клиентов."""
from datetime import timedelta
from types import SimpleNamespace

from helpers import sign_in
from sqlalchemy import select

from echo_api import admin_engine_routes as engine
from echo_api.admin_engine_routes import summary
from echo_api.models import AppUser, Article, Client, Connection, Publication, Site, SiteMetric, now
from echo_api.publishing.publisher import MAX_CLIENTS_PER_RUN

PATH = "/api/admin/engine-status"


def test_only_platform_owner_can_read(web, db, monkeypatch):
    assert web.get(PATH).status_code == 401
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "other-owner")
    sign_in(web)
    assert web.get(PATH).status_code == 403
    user = db.scalar(select(AppUser).where(AppUser.yandex_login == "ivan"))
    user.platform_role = "admin"
    db.commit()
    response = web.get(PATH)
    assert response.status_code == 403 and response.json()["error"] == "super_admin_only"
    user.platform_role = "super_admin"
    db.commit()
    response = web.get(PATH)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"


def test_empty_summary(db):
    result = summary(db)
    assert result["clients"] == {"total": 0, "active": 0}
    assert result["sites"] == {"total": 0, "enabled": 0, "unique_domains": 0,
                               "without_data_24h": 0, "published_30d": 0}
    assert result["connections"] == {"yandex_active": 0}
    assert result["analytics"] == {"sites_with_data": 0, "latest_at": None}
    assert result["articles"] == {"total": 0, "published": 0}
    assert result["queue"] == {"queued": 0, "running": 0}
    assert result["errors"] == {"publications": 0, "analytics": 0}
    assert result["capacity"] == {"publisher_clients_per_run": MAX_CLIENTS_PER_RUN}


def test_summary_counts_real_rows_and_hides_google(db):
    t = now() - timedelta(hours=1)
    a = Client(name="Первый", slug="first", status="active")
    b = Client(name="Второй", slug="second", status="trial", site_off_at=t)
    deleted = Client(name="Удален", slug="deleted", status="deleted")
    db.add_all([a, b, deleted])
    db.flush()
    for client in (a, b, deleted):
        db.add(Site(client_id=client.id, url="https://example.test", engine="unknown",
                    webmaster_host_id="x", metrika_counter_id=123))
    db.add_all(Connection(client_id=c.id, provider="yandex", provider_uid="id", status="active")
               for c in (a, deleted))
    db.add_all([
        SiteMetric(client_id=a.id, source="search", subject="x", status="ok", data={"clicks": 1}, fetched_at=t),
        SiteMetric(client_id=a.id, source="speed", subject="https://example.test", status="ok",
                   data={"score": 2}, fetched_at=t),
        SiteMetric(client_id=b.id, source="goals", subject="123", status="error", error="unavailable", fetched_at=t),
        SiteMetric(client_id=b.id, source="google_search", subject="x", status="ok", data={},
                   fetched_at=t + timedelta(minutes=30)),
        SiteMetric(client_id=deleted.id, source="search", subject="x", status="ok", data={}, fetched_at=t),
    ])
    db.flush()
    for i, client in enumerate((a, a, a, a, b, deleted)):
        article = Article(client_id=client.id, slug="article-%d" % i, title="Статья", html="<p>Текст</p>",
                          html_sha256="a" * 64, content_sha256="b" * 64, merge_sha="c" * 40)
        db.add(article)
        db.flush()
        db.add(Publication(client_id=client.id, article_id=article.id, channel="site",
                           idempotency_key="key-%d" % i,
                           status=("published", "pending", "failed", "pending", "pending", "published")[i],
                           published_at=t if i in (0, 5) else None,
                           mode="manual" if i == 3 else "auto"))
    db.commit()
    result = summary(db)
    assert result["clients"] == {"total": 2, "active": 1}
    assert result["sites"] == {"total": 2, "enabled": 1, "unique_domains": 1,
                               "without_data_24h": 0, "published_30d": 1}
    assert result["connections"] == {"yandex_active": 1}
    assert result["analytics"] == {"sites_with_data": 1, "latest_at": t.isoformat()}
    assert result["articles"] == {"total": 5, "published": 1}
    assert result["queue"] == {"queued": 2, "running": 0}
    assert result["errors"] == {"publications": 1, "analytics": 1}


def test_domains_freshness_and_publication_windows(db):
    t = now()
    clients = [Client(name="Клиент %d" % i, slug="client-%d" % i) for i in range(4)]
    db.add_all(clients)
    db.flush()
    for client, url in zip(clients, ("https://www.example.ru", "https://example.ru",
                                      "https://other.ru", "https://fourth.ru"), strict=True):
        db.add(Site(client_id=client.id, url=url, engine="unknown", webmaster_host_id="x"))
    db.add_all([
        # Последний запрос завершился ошибкой, но успешные числа остались.
        SiteMetric(client_id=clients[0].id, source="search", subject="x", status="error", error="error",
                   data={"clicks": 1}, fetched_at=t - timedelta(hours=2)),
        SiteMetric(client_id=clients[1].id, source="speed", subject="https://example.ru", status="ok",
                   data={"score": 1}, fetched_at=t - timedelta(hours=25)),
        SiteMetric(client_id=clients[2].id, source="google_search", subject="x", status="ok", data={},
                   fetched_at=t),
        SiteMetric(client_id=clients[3].id, source="search", subject="previous", status="ok",
                   data={"clicks": 1}, fetched_at=t),
        SiteMetric(client_id=clients[3].id, source="speed", subject="https://fourth.ru", status="error",
                   error="error", data=None, fetched_at=t),
        SiteMetric(client_id=clients[3].id, source="diagnostics", subject="x", status="ok",
                   data={}, fetched_at=t),
    ])
    db.flush()
    for i, client in enumerate(clients[:2]):
        art = Article(client_id=client.id, slug="article", title="Статья", html="x", html_sha256="a" * 64,
                      content_sha256="b" * 64, merge_sha="c" * 40)
        db.add(art)
        db.flush()
        db.add(Publication(client_id=client.id, article_id=art.id, channel="site", idempotency_key="key-%d" % i,
                           status="published", published_at=t - timedelta(days=1 if i == 0 else 31)))
    db.commit()
    result = summary(db)
    assert result["sites"] == {"total": 4, "enabled": 4, "unique_domains": 3,
                               "without_data_24h": 3, "published_30d": 1}
    assert result["analytics"]["sites_with_data"] == 2
    assert result["errors"]["analytics"] == 2


def test_resources_use_os_values_and_handle_unavailable(monkeypatch):
    monkeypatch.setattr(engine.os, "getloadavg", lambda: (1.5, 2, 3))
    monkeypatch.setattr(engine.os, "sched_getaffinity", lambda _: {1, 2})
    monkeypatch.setattr(engine, "_memory", lambda: (100, 200))
    monkeypatch.setattr(engine.shutil, "disk_usage", lambda _: SimpleNamespace(free=300, total=400))
    assert engine.resources() == {"cpu_load_1m": 1.5, "cpu_visible": 2, "ram_available_bytes": 100,
                                  "ram_total_bytes": 200, "disk_free_bytes": 300, "disk_total_bytes": 400}

    def unavailable(*args):
        raise OSError()

    monkeypatch.setattr(engine.os, "getloadavg", unavailable)
    monkeypatch.setattr(engine.os, "sched_getaffinity", unavailable)
    monkeypatch.setattr(engine.os, "cpu_count", lambda: None)
    monkeypatch.setattr(engine, "open", unavailable, raising=False)
    monkeypatch.setattr(engine, "_memory", lambda: (None, None))
    monkeypatch.setattr(engine.shutil, "disk_usage", unavailable)
    assert all(value is None for value in engine.resources().values())
