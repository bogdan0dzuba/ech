"""Облачный бриф и заявка на удаление данных (Issue #368, стык решений 79 и 80, найдено приемкой PR 311).

У клиента с действующей заявкой (new, approved) просмотр и выгрузка облачного брифа закрыты: 409 deletion_pending;
чтение остается и показывает флаг. Отозванная (withdrawn) и отклоненная (declined) заявки выгрузку открывают.
"""
from helpers import sign_in  # noqa: F401  (фикстуры web, gw, db берутся из conftest)
from sqlalchemy import select
from test_brief_public import FULL, H, admin_and_client, exp, put, url

from echo_api.models import AuditLog, Brief, DeletionRequest, now

DEL = "/api/me/deletion-request"
ADMIN_DEL = "/api/admin/deletion-requests"


def ready(admin, petr, cid):
    put(petr, {**FULL, "experience": "Работаем с 2010 года"})
    return admin.get(url(cid)).json()["full_sha"]


def request_id(admin):
    body = admin.get(ADMIN_DEL).json()
    items = body if isinstance(body, list) else (body.get("items") or body.get("requests"))
    return items[0]["id"]


def assert_closed(admin, cid, sha):
    for action in ("/approve", "/export"):
        r = admin.post(url(cid, action), json=exp(sha), headers=H)
        assert r.status_code == 409 and r.json() == {"error": "deletion_pending"}


def test_flag_off_without_request_and_flow_works(web, db, gw, monkeypatch):
    admin, petr, cid = admin_and_client(web, gw, monkeypatch)
    sha = ready(admin, petr, cid)
    assert admin.get(url(cid)).json()["deletion_pending"] is False
    assert petr.get("/api/brief/public").json()["deletion_pending"] is False
    assert admin.post(url(cid, "/approve"), json={"sha": sha}, headers=H).status_code == 200
    assert admin.post(url(cid, "/export"), json=exp(sha), headers=H).status_code == 200


def test_new_request_closes_approve_and_export_but_not_reading(web, db, gw, monkeypatch):
    admin, petr, cid = admin_and_client(web, gw, monkeypatch)
    sha = ready(admin, petr, cid)
    assert petr.post(DEL, json={"confirm": "удалить"}, headers=H).status_code == 201
    st = admin.get(url(cid))
    assert st.status_code == 200 and st.json()["deletion_pending"] is True and st.json()["text"]
    assert petr.get("/api/brief/public").json()["deletion_pending"] is True
    assert_closed(admin, cid, sha)
    row = db.get(Brief, cid)
    assert row.approved_sha is None and row.exported_at is None
    actions = db.scalars(select(AuditLog.action).where(AuditLog.action.like("brief.%"))).all()
    assert actions == []  # отказ не пишет в журнал успешных действий


def test_export_closed_even_if_approved_before_request(web, db, gw, monkeypatch):
    """Просмотр сделан до заявки: выгрузка все равно закрыта, файл не отдается и дата выгрузки не пишется."""
    admin, petr, cid = admin_and_client(web, gw, monkeypatch)
    sha = ready(admin, petr, cid)
    assert admin.post(url(cid, "/approve"), json={"sha": sha}, headers=H).status_code == 200
    assert petr.post(DEL, json={"confirm": "удалить"}, headers=H).status_code == 201
    r = admin.post(url(cid, "/export"), json=exp(sha), headers=H)
    assert r.status_code == 409 and r.json() == {"error": "deletion_pending"} and "text" not in r.json()
    assert db.get(Brief, cid).exported_at is None
    assert admin.get(url(cid)).json()["exported_at"] is None


def test_approved_request_keeps_it_closed(web, db, gw, monkeypatch):
    admin, petr, cid = admin_and_client(web, gw, monkeypatch)
    sha = ready(admin, petr, cid)
    assert petr.post(DEL, json={"confirm": "удалить"}, headers=H).status_code == 201
    rid = request_id(admin)
    assert admin.post(f"{ADMIN_DEL}/{rid}/approve", json={}, headers=H).status_code == 200
    assert admin.get(url(cid)).json()["deletion_pending"] is True
    assert_closed(admin, cid, sha)


def test_declined_request_reopens(web, db, gw, monkeypatch):
    admin, petr, cid = admin_and_client(web, gw, monkeypatch)
    sha = ready(admin, petr, cid)
    assert petr.post(DEL, json={"confirm": "удалить"}, headers=H).status_code == 201
    rid = request_id(admin)
    r = admin.post(f"{ADMIN_DEL}/{rid}/decline", json={"note": "Есть обязательство хранения"}, headers=H)
    assert r.status_code == 200
    assert admin.get(url(cid)).json()["deletion_pending"] is False
    assert admin.post(url(cid, "/approve"), json={"sha": sha}, headers=H).status_code == 200
    assert admin.post(url(cid, "/export"), json=exp(sha), headers=H).status_code == 200


def test_withdrawn_request_reopens(web, db, gw, monkeypatch):
    admin, petr, cid = admin_and_client(web, gw, monkeypatch)
    sha = ready(admin, petr, cid)
    assert petr.post(DEL, json={"confirm": "удалить"}, headers=H).status_code == 201
    assert_closed(admin, cid, sha)
    assert petr.delete(DEL, headers=H).status_code == 200
    assert db.scalars(select(DeletionRequest.status)).all() == ["withdrawn"]
    assert admin.get(url(cid)).json()["deletion_pending"] is False
    assert admin.post(url(cid, "/approve"), json={"sha": sha}, headers=H).status_code == 200
    assert admin.post(url(cid, "/export"), json=exp(sha), headers=H).status_code == 200


def test_done_request_keeps_it_closed(web, db, gw, monkeypatch):
    """Исполнение идет по шагам: пока строка клиента с брифом есть, done не открывает выгрузку (приемка PR 369)."""
    admin, petr, cid = admin_and_client(web, gw, monkeypatch)
    sha = ready(admin, petr, cid)
    db.add(DeletionRequest(client_id=cid, client_ref=str(cid), status="done", executed_at=now()))
    db.commit()
    assert admin.get(url(cid)).json()["deletion_pending"] is True
    assert_closed(admin, cid, sha)


def test_other_clients_request_does_not_close_this_client(web, db, gw, monkeypatch):
    """Заявка привязана к client_id: бриф клиента без заявки выгружается (в том числе при заявке другого клиента)."""
    from echo_api.models import Client

    admin, petr, cid = admin_and_client(web, gw, monkeypatch)
    sha = ready(admin, petr, cid)
    other = Client(name="Другой клиент", slug="drugoy-klient")
    db.add(other)
    db.flush()
    db.add(DeletionRequest(client_id=other.id, client_ref=str(other.id), status="new"))
    db.add(DeletionRequest(client_id=None, client_ref="gone-client", status="done", executed_at=now()))
    db.commit()
    assert admin.get(url(cid)).json()["deletion_pending"] is False
    assert admin.post(url(cid, "/approve"), json={"sha": sha}, headers=H).status_code == 200


def test_request_submitted_during_export_waits_for_it(web, db, gw, monkeypatch):
    """Гонка «проверили, заявка пришла, выгрузили» (приемка PR 369): выгрузка держит строку клиента FOR SHARE,
    подача заявки (client FOR UPDATE) ждет ее конца; заявка проходит после выгрузки, следующая выгрузка закрыта."""
    import threading

    from echo_api import brief as brief_svc

    admin, petr, cid = admin_and_client(web, gw, monkeypatch)
    sha = ready(admin, petr, cid)
    orig = brief_svc._check_ready
    seen = {}

    def hook(dbs, row, s):
        def submit():
            seen["status"] = petr.post(DEL, json={"confirm": "удалить"}, headers=H).status_code

        t = threading.Thread(target=submit)
        t.start()
        t.join(1.5)
        seen["finished_during_export"] = not t.is_alive()
        seen["thread"] = t
        return orig(dbs, row, s)

    assert admin.post(url(cid, "/approve"), json={"sha": sha}, headers=H).status_code == 200
    monkeypatch.setattr(brief_svc, "_check_ready", hook)
    r = admin.post(url(cid, "/export"), json=exp(sha), headers=H)
    seen["thread"].join(10)
    assert r.status_code == 200
    assert seen["finished_during_export"] is False and seen["status"] == 201
    assert_closed(admin, cid, sha)


def test_suspended_and_closed_close_export_but_not_approve(web, db, gw, monkeypatch):
    """Матрица 4.1 (решение 139 (1)): при suspended и closed выгрузка облачного брифа стоит (service_hold)."""
    from echo_api.models import Client
    admin, petr, cid = admin_and_client(web, gw, monkeypatch)
    sha = ready(admin, petr, cid)
    assert admin.post(url(cid, "/approve"), json={"sha": sha}, headers=H).status_code == 200
    for status in ("suspended", "closed"):
        db.get(Client, cid).status = status
        db.commit()
        r = admin.post(url(cid, "/export"), json=exp(sha), headers=H)
        assert (r.status_code, r.json()) == (409, {"error": "service_hold"}), status
    db.get(Client, cid).status = "active"
    db.commit()
    assert admin.post(url(cid, "/export"), json=exp(sha), headers=H).status_code == 200
