"""Вкладка кабинета и режим «поддержка» (A10-01, A10-07, Issue #623).

Режим поддержки общий на весь браузер (cookie), проект вкладки живет в заголовке X-Echo-Project. Сервер не подменяет
проект вкладки клиентом поддержки, не пишет без проекта вкладки там, где выбор неоднозначен, и называет в каждом
ответе кабинета клиента, по которому выполнен запрос (X-Echo-Client, X-Echo-Support)."""
import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from sqlalchemy import select, text

from echo_api import yandex_oauth as y
from echo_api.main import app
from echo_api.models import Brief, Membership, PlatformAuditLog

H = {"Origin": ORIGIN}
PROJECT = "X-Echo-Project"


def tab(project):
    return {**H, PROJECT: project}


def setup(web, gw, monkeypatch):
    """Суперадмин ivan со своим проектом и клиент petr с заполненным брифом. Возвращает (admin, свой проект, клиент)."""
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    gw.info = y.YandexUser("4004", "petr", "Петр")
    petr = TestClient(app, follow_redirects=False)
    sign_in(petr, "code-3")
    cid = petr.get("/api/me").json()["client"]["id"]
    assert petr.put("/api/brief", json={"data": {"company": "ООО Клиент Икс"}}, headers=tab(cid)).status_code == 200
    own = web.get("/api/me").json()["client"]["id"]
    return web, own, cid


def start_support(admin, cid):
    r = admin.post("/api/support/start", json={"client_id": cid, "reason": "Проверка заявки"}, headers=H)
    assert r.status_code == 200


def expire(db):
    db.execute(text("UPDATE support_session SET expires_at = now() - interval '1 minute'"))
    db.commit()


def company(db, client_id):
    row = db.scalar(select(Brief).where(Brief.client_id == client_id).execution_options(populate_existing=True))
    return None if row is None else (row.data or {}).get("company")


def test_own_project_tab_does_not_get_client_data_while_support_is_on(web, db, gw, monkeypatch):
    """Вкладка своего проекта при поддержке в другой вкладке: 409 project_mismatch, данных клиента нет."""
    admin, own, cid = setup(web, gw, monkeypatch)
    start_support(admin, cid)
    r = admin.get("/api/brief", headers=tab(own))
    assert (r.status_code, r.json()) == (409, {"error": "project_mismatch"})
    assert "Клиент Икс" not in r.text
    # ответ называет, в каком кабинете браузер: вкладка перечитает /api/me
    assert (r.headers["X-Echo-Client"], r.headers["X-Echo-Support"]) == (cid, "1")
    # запись из этой вкладки тоже 409, а не «только чтение» в чужом кабинете; в бриф никто не пишет
    r = admin.put("/api/brief", json={"data": {"company": "Чужое"}}, headers=tab(own))
    assert (r.status_code, r.json()) == (409, {"error": "project_mismatch"})
    assert company(db, own) is None and company(db, cid) == "ООО Клиент Икс"
    # непонятный id в заголовке тоже не равен клиенту поддержки
    assert admin.get("/api/brief", headers=tab("x")).status_code == 409
    # отказ не пишется в журнал как просмотр кабинета клиента
    routes = [d["route"] for d in db.scalars(select(PlatformAuditLog.detail).where(
        PlatformAuditLog.action == "support.request"))]
    assert "/api/brief" not in routes


def test_me_shows_support_to_any_tab_and_client_tab_works(web, db, gw, monkeypatch):
    """/api/me отвечает вкладке с любым заголовком: так она узнает о режиме поддержки. Вкладка поддержки без
    заголовка и с заголовком клиента поддержки читает кабинет клиента."""
    admin, own, cid = setup(web, gw, monkeypatch)
    start_support(admin, cid)
    r = admin.get("/api/me", headers=tab(own))
    assert r.status_code == 200 and r.json()["client"]["id"] == cid and r.json()["support"] is not None
    assert (r.headers["X-Echo-Client"], r.headers["X-Echo-Support"]) == (cid, "1")
    for headers in (H, tab(cid)):
        r = admin.get("/api/brief", headers=headers)
        assert r.status_code == 200 and r.json()["data"]["company"] == "ООО Клиент Икс"
        assert (r.headers["X-Echo-Client"], r.headers["X-Echo-Support"]) == (cid, "1")
    # запись в режиме по-прежнему закрыта
    r = admin.put("/api/brief", json={"data": {"company": "Чужое"}}, headers=tab(cid))
    assert (r.status_code, r.json()) == (403, {"error": "support_read_only"})


def test_write_after_support_expired_does_not_land_in_admin_project(web, db, gw, monkeypatch):
    """Вкладка поддержки после конца срока: запись без проекта вкладки отклоняется, своего проекта админа не трогает."""
    admin, own, cid = setup(web, gw, monkeypatch)
    start_support(admin, cid)
    expire(db)
    r = admin.put("/api/brief", json={"data": {"company": "ООО Клиент Икс", "services": "Окна"}}, headers=H)
    assert (r.status_code, r.json()) == (400, {"error": "project_required"})
    assert company(db, own) is None and company(db, cid) == "ООО Клиент Икс"
    # чтение без заголовка отдает свой проект, и ответ так и говорит: вкладка поддержки увидит расхождение
    r = admin.get("/api/brief", headers=H)
    assert r.status_code == 200 and r.json()["data"].get("company") in (None, "")
    assert (r.headers["X-Echo-Client"], r.headers["X-Echo-Support"]) == (own, "0")
    # вкладка своего проекта после конца поддержки пишет в свой проект, как раньше
    assert admin.put("/api/brief", json={"data": {"company": "Свое"}}, headers=tab(own)).status_code == 200
    assert company(db, own) == "Свое" and company(db, cid) == "ООО Клиент Икс"


def test_write_after_support_ended_in_other_tab(web, db, gw, monkeypatch):
    """Поддержку завершили в другой вкладке (cookie удалена): запись без проекта вкладки так же отклоняется."""
    admin, own, cid = setup(web, gw, monkeypatch)
    start_support(admin, cid)
    assert admin.post("/api/support/end", headers=H).json() == {"ended": True}
    r = admin.put("/api/brief", json={"data": {"company": "ООО Клиент Икс"}}, headers=H)
    assert (r.status_code, r.json()) == (400, {"error": "project_required"})
    assert company(db, own) is None


def test_revoked_clients_section_ends_support_for_all_tabs(web, db, gw, monkeypatch):
    """Раздел «Клиенты» отнят посреди поддержки: кабинет клиента сразу закрыт, запись без проекта вкладки 400."""
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    gw.info = y.YandexUser("3003", "olga", "Ольга")
    olga = TestClient(app, follow_redirects=False)
    sign_in(olga, "code-2")
    web.post("/api/admin/admins", json={"login": "olga"}, headers=H)
    sign_in(olga)  # выдача роли закрыла прежний сеанс
    gw.info = y.YandexUser("4004", "petr", "Петр")
    petr = TestClient(app, follow_redirects=False)
    sign_in(petr, "code-3")
    cid = petr.get("/api/me").json()["client"]["id"]
    petr.put("/api/brief", json={"data": {"company": "ООО Клиент Икс"}}, headers=tab(cid))
    olga_own = olga.get("/api/me").json()["client"]["id"]
    start_support(olga, cid)
    assert olga.get("/api/brief", headers=H).json()["data"]["company"] == "ООО Клиент Икс"
    uid = db.scalar(select(Membership.user_id).where(Membership.client_id == olga_own))
    assert web.put(f"/api/admin/admins/{uid}/sections", json={"sections": []}, headers=H).status_code == 200
    r = olga.get("/api/brief", headers=H)
    assert r.headers["X-Echo-Client"] == olga_own and r.headers["X-Echo-Support"] == "0"
    r = olga.put("/api/brief", json={"data": {"company": "ООО Клиент Икс"}}, headers=H)
    assert (r.status_code, r.json()) == (400, {"error": "project_required"})
    assert company(db, olga_own) is None


def test_project_required_only_where_choice_is_ambiguous(web, db, gw, monkeypatch):
    """Клиент с одним проектом пишет и без заголовка (выбора нет); со вторым проектом без заголовка 400; чтение без
    заголовка как раньше (cookie или самый старый); ответ называет проект."""
    sign_in(web)
    one = web.get("/api/me").json()["client"]["id"]
    assert web.put("/api/brief", json={"data": {"company": "Первый"}}, headers=H).status_code == 200
    r = web.post("/api/projects", json={"name": "Второй", "url": "second.example"}, headers=H)
    assert r.status_code == 201, r.text
    two = r.json()["id"]
    r = web.put("/api/brief", json={"data": {"company": "Куда?"}}, headers=H)
    assert (r.status_code, r.json()) == (400, {"error": "project_required"})
    assert company(db, one) == "Первый" and company(db, two) is None
    r = web.put("/api/brief", json={"data": {"company": "Второй"}}, headers=tab(two))
    assert r.status_code == 200 and r.headers["X-Echo-Client"] == two and r.headers["X-Echo-Support"] == "0"
    assert company(db, one) == "Первый" and company(db, two) == "Второй"
    r = web.get("/api/brief", headers=H)  # чтение без заголовка: проект браузера по умолчанию, он назван в ответе
    assert r.status_code == 200 and r.headers["X-Echo-Client"] in (one, two)


def test_client_header_is_exposed_to_cabinet_and_absent_elsewhere(web, db, gw, monkeypatch):
    """Кабинет на другом адресе читает заголовки клиента ответа только если CORS их открывает; маршруты без
    кабинета клиента (вход, проекты, админка) их не ставят."""
    admin, own, cid = setup(web, gw, monkeypatch)
    r = admin.get("/api/brief", headers=tab(own))
    expose = r.headers.get("access-control-expose-headers", "")
    assert "X-Echo-Client" in expose and "X-Echo-Support" in expose
    assert r.headers["X-Echo-Client"] == own
    for path in ("/api/projects", "/api/admin/clients"):
        assert "X-Echo-Client" not in admin.get(path, headers=H).headers, path


def _two_projects(web):
    """Клиент ivan с двумя проектами: первый с подключением Яндекса, второй новый. Возвращает (первый, второй)."""
    sign_in(web)
    one = web.get("/api/me").json()["client"]["id"]
    r = web.post("/api/projects", json={"name": "Второй", "url": "second.example"}, headers=H)
    assert r.status_code == 201, r.text
    return one, r.json()["id"]


def _admin_one_project(web, monkeypatch):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    return web.get("/api/me").json()["client"]["id"], None


@pytest.mark.parametrize("who", ["two_projects", "admin"])
@pytest.mark.parametrize("method,path,body", [
    ("POST", "/api/publishing/pause", {"reason": "Проверка"}),
    ("DELETE", "/api/connections/yandex", None),
])
def test_project_required_for_every_write_method(web, db, gw, monkeypatch, who, method, path, body):
    """Правило 400 project_required касается всех изменяющих методов (POST, PUT, PATCH, DELETE), а не только PUT:
    пауза публикаций и отключение Яндекса без проекта вкладки ничего не меняют (приемка PR 700, С1)."""
    one, two = _two_projects(web) if who == "two_projects" else _admin_one_project(web, monkeypatch)
    before = {p: (web.get("/api/publishing", headers=tab(p)).json(),
                  web.get("/api/me", headers=tab(p)).json()["connections"]) for p in (one, two) if p}
    r = web.request(method, path, json=body, headers=H)
    assert (r.status_code, r.json()) == (400, {"error": "project_required"})
    after = {p: (web.get("/api/publishing", headers=tab(p)).json(),
                 web.get("/api/me", headers=tab(p)).json()["connections"]) for p in (one, two) if p}
    assert after == before
    # тот же запрос с проектом вкладки выполняется: отказ из-за заголовка, а не из-за маршрута
    r = web.request(method, path, json=body, headers=tab(one))
    assert r.status_code in (200, 204), r.text
