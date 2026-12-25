"""Список клиентов для админов, только чтение (Issue #192)."""
import uuid
from datetime import timedelta

from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from sqlalchemy import select, text
from test_client_stage import make

from echo_api import client_overview
from echo_api import yandex_oauth as y
from echo_api.main import app
from echo_api.models import AppUser, Client, PlatformAuditLog, Site, now
from echo_api.service_package import today

H = {"Origin": ORIGIN}


def boss(web, monkeypatch):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    return web


def test_requires_admin_and_open_section(web, db, gw, monkeypatch):
    assert web.get("/api/admin/clients").status_code == 401
    b = boss(web, monkeypatch)
    gw.info = y.YandexUser("3003", "olga", "Ольга")
    olga = TestClient(app, follow_redirects=False)
    sign_in(olga, "code-2")
    assert olga.get("/api/admin/clients").json() == {"error": "admin_only"}
    b.post("/api/admin/admins", json={"login": "olga"}, headers=H)
    r = olga.get("/api/admin/clients")  # «Клиенты» открыт админу по умолчанию
    assert r.status_code == 200
    uid = db.scalar(select(AppUser.id).where(AppUser.yandex_login == "olga"))
    b.put(f"/api/admin/admins/{uid}/sections", json={"sections": []}, headers=H)
    assert olga.get("/api/admin/clients").json() == {"error": "section_closed"}


def test_lists_clients_without_secrets(web, db, gw, monkeypatch):
    b = boss(web, monkeypatch)
    gw.info = y.YandexUser("4004", "petr", "Петр")
    petr = TestClient(app, follow_redirects=False)
    sign_in(petr, "code-3")
    client_id = petr.get("/api/me").json()["client"]["id"]
    db.add(Site(client_id=client_id, url="https://petr.example", engine="other"))
    db.commit()
    r = b.get("/api/admin/clients")
    assert r.status_code == 200, r.text
    data = r.json()
    # у проекта владельца сайта нет: особого клиента «Echo AI» с сайтом при входе не создается (решение 99, #440)
    assert data["total"] == 1 and data["with_site"] == 1 and data["yandex_connected"] == 1
    by_site = {i["site_url"]: i for i in data["items"]}
    assert set(by_site) == {"https://petr.example"}  # пустой проект сотрудника не клиент (Issue #1206)
    assert by_site["https://petr.example"]["yandex"] == "connected"
    assert all(i["last_login_at"] is not None for i in data["items"])  # оба человека входили
    for item in data["items"]:  # только перечисленные поля: ни токенов, ни паролей, ни логина Яндекса
        assert set(item) == {"id", "name", "slug", "slug_locked", "site_url", "created_at", "last_login_at", "yandex",
                            "publishing_paused", "site_off", "index_gate_closed", "baseline", "owner",
                            "last_activity_at", "plan", "stage", "sources", "source_details", "publish", "ready",
                            "problem", "owner_state", "duplicates", "internal", "test", "commerce",
                            "test_tag", "archived",
                            "summary", "stalls"}
        assert set(item["baseline"]) == {"state", "waiting"}  # исходный срез без чисел (Issue #625)
        # вход через Яндекс ID без почты: почты нет, это null, а не пустая строка и не выдуманный адрес
        assert item["owner"]["email"] is None and item["owner"]["login_methods"] == ["yandex"]
    assert "yandex_login" not in r.text and "refresh" not in r.text.lower()  # ни логина Яндекса, ни токенов
    assert {i["site_off"] for i in data["items"]} == {None}
    # сайт отключен владельцем (решение 917): админ видит отметку с датой
    assert petr.post("/api/site/off", headers=H).status_code == 200
    make(db, "Второй")
    off = {i["site_url"]: i["site_off"] for i in b.get("/api/admin/clients").json()["items"]}
    assert off.pop("https://petr.example")["at"] and list(off.values()) == [None]


def test_test_mark_is_set_seen_and_logged_once(web, db, gw, monkeypatch):
    b = boss(web, monkeypatch)
    cid = make(db, "Проба")
    url = f"/api/admin/clients/{cid}/test"

    def row():
        return next(i for i in b.get("/api/admin/clients").json()["items"] if i["id"] == str(cid))

    assert row()["test"] is False
    for value in (True, True):  # повтор того же значения журнал не пополняет
        assert b.post(url, json={"test": value}, headers=H).json() == {"test": True, "tag": None}
    assert row()["test"] is True and b.get(f"/api/admin/clients/{cid}/overview").json()["row"]["test"] is True
    assert b.get("/api/admin/clients").json()["new"] == 0  # тестовый проект не новый клиент
    assert b.post(url, json={"test": False}, headers=H).json() == {"test": False, "tag": None}
    details = list(db.scalars(select(PlatformAuditLog.detail).where(PlatformAuditLog.action == "client.test")
                              .order_by(PlatformAuditLog.id)))
    assert details == [{"test": True}, {"test": False}]
    assert b.post(url, json={"test": "да"}, headers=H).status_code == 422
    assert b.post(f"/api/admin/clients/{uuid.uuid4()}/test", json={"test": True}, headers=H).status_code == 404
    db.get(Client, cid).status = "deleted"
    db.commit()
    assert b.post(url, json={"test": True}, headers=H).json() == {"error": "client_deleted"}


def test_test_mark_has_a_kind(web, db, gw, monkeypatch):
    b = boss(web, monkeypatch)
    cid = make(db, "Проба")
    url = f"/api/admin/clients/{cid}/test"

    def tag():
        row = next(i for i in b.get("/api/admin/clients").json()["items"] if i["id"] == str(cid))
        return row["test"], row["test_tag"]

    assert b.post(url, json={"test": True, "tag": "training"}, headers=H).json() == {"test": True, "tag": "training"}
    assert tag() == (True, "training")
    b.post(url, json={"test": True, "tag": "not_client"}, headers=H)
    assert tag() == (True, "not_client")
    # снятая метка вида не помнит, даже если его прислали
    assert b.post(url, json={"test": False, "tag": "training"}, headers=H).json() == {"test": False, "tag": None}
    assert tag() == (False, None)
    assert b.post(url, json={"test": True, "tag": "vip"}, headers=H).status_code == 422
    details = list(db.scalars(select(PlatformAuditLog.detail).where(PlatformAuditLog.action == "client.test")
                              .order_by(PlatformAuditLog.id)))
    assert details == [{"test": True, "tag": "training"}, {"test": True, "tag": "not_client"}, {"test": False}]


def test_archive_hides_everywhere_and_comes_back(web, db, gw, monkeypatch):
    b = boss(web, monkeypatch)
    cid, stays = make(db, "Проба"), make(db, "Клиент")
    url = f"/api/admin/clients/{cid}/archive"

    def seen(**params):
        out = b.get("/api/admin/clients", params=params).json()
        return {i["id"] for i in out["items"]}, out["counts"]["views"], out["total"], out["new"]

    assert seen()[0] == {str(cid), str(stays)}
    for _ in range(2):  # повтор журнал не пополняет
        assert b.post(url, json={"archived": True}, headers=H).json() == {"archived": True}
    ids, views, total, new = seen()
    assert (ids, views["all"], views["archive"], total, new) == ({str(stays)}, 1, 1, 1, 1)
    ids, _, total, _ = seen(view="archive")
    assert (ids, total) == ({str(cid)}, 1)
    assert seen(q="Проба")[0] == set() and seen(q="Проба")[1]["archive"] == 1  # поиск подсказывает, что сайт в архиве
    assert cid in client_overview.not_client_ids(db)  # застои и сводка о нем молчат
    assert b.get(f"/api/admin/clients/{cid}/overview").json()["row"]["archived"] is True
    client = db.get(Client, cid, populate_existing=True)
    assert client.publishing_paused_at is None and client.site_off_at is None  # работа сайта прежняя
    assert b.post(url, json={"archived": False}, headers=H).json() == {"archived": False}
    assert seen()[0] == {str(cid), str(stays)} and seen()[1]["archive"] == 0
    details = list(db.scalars(select(PlatformAuditLog.detail).where(PlatformAuditLog.action == "client.archive")
                              .order_by(PlatformAuditLog.id)))
    assert details == [{"archived": True}, {"archived": False}]
    assert b.post(url, json={"archived": "да"}, headers=H).status_code == 422
    assert b.post(f"/api/admin/clients/{uuid.uuid4()}/archive", json={"archived": True}, headers=H).status_code == 404
    db.get(Client, cid).status = "deleted"
    db.commit()
    assert b.post(url, json={"archived": True}, headers=H).json() == {"error": "client_deleted"}


def test_paying_client_never_disappears_in_archive(web, db, gw, monkeypatch):
    """Иначе о его остановках и конце тарифа команда бы не узнала. Порядок действий не важен."""
    b = boss(web, monkeypatch)
    cid = make(db, "Клиент")
    url = f"/api/admin/clients/{cid}/archive"
    plan = {"title": "Старт", "kind": "paid", "articles_per_month": 1, "term_months": 1, "started_on": "2026-12-01",
            "awaits_first_article": False}

    def term(days):  # последний день тарифа через days дней от сегодня
        plan.update(ends_on=(today() + timedelta(days=days)).isoformat(), days_left=days + 1)

    real = client_overview.plans
    monkeypatch.setattr(client_overview, "plans",
                        lambda s, ids: {**real(s, ids), **({cid: plan} if cid in ids else {})})
    term(0)
    assert b.post(url, json={"archived": True}, headers=H).json() == {"error": "client_pays"}  # последний день
    term(-1)  # тариф закончился: убрать можно
    assert b.post(url, json={"archived": True}, headers=H).status_code == 200
    assert client_overview.archived_ids(db) == {cid}
    term(90)  # тариф назначили снова: клиент вернулся в список сам
    assert client_overview.archived_ids(db) == set() and cid not in client_overview.not_client_ids(db)
    # новый тариф тоже кончился: в архив сам не уходит, пока не уберут снова
    client = db.get(Client, cid, populate_existing=True)
    client.archived_at = now() - timedelta(days=30)
    db.commit()
    term(-1)
    assert client_overview.archived_ids(db) == set()
    assert b.post(url, json={"archived": True}, headers=H).json() == {"archived": True}
    assert client_overview.archived_ids(db) == {cid}
    term(90)
    b.post(f"/api/admin/clients/{cid}/test", json={"test": True}, headers=H)
    assert client_overview.archived_ids(db) == {cid}  # тестовому проекту тариф не мешает
    plan["kind"] = "free"
    b.post(f"/api/admin/clients/{cid}/test", json={"test": False}, headers=H)
    assert client_overview.archived_ids(db) == {cid}  # бесплатный тариф тоже


def test_no_connection_is_null(web, db, gw, monkeypatch):
    b = boss(web, monkeypatch)
    db.execute(text("DELETE FROM connection"))
    db.add(Site(client_id=db.scalar(text("SELECT id FROM client")), url="https://mine.example", engine="other"))
    db.commit()
    assert {i["yandex"] for i in b.get("/api/admin/clients").json()["items"]} == {None}  # нет подключения: null


def test_paging_and_bad_params(web, db, gw, monkeypatch):
    b = boss(web, monkeypatch)
    db.add(Site(client_id=db.scalar(text("SELECT id FROM client")), url="https://mine.example", engine="other"))
    db.commit()
    assert len(b.get("/api/admin/clients?limit=1").json()["items"]) == 1
    assert b.get("/api/admin/clients?offset=5").json()["items"] == []
    assert b.get("/api/admin/clients?limit=0").status_code == 422
    assert b.get("/api/admin/clients?limit=201").status_code == 422
