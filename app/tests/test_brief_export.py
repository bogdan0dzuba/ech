"""Разрешающий перечень полей облачного брифа и журнал выгрузки (Issue #371, решение 87, замечание A-DATA-01 аудита).

Сценарий карточки отчета: разработчик добавляет в форму брифа новое поле. Раньше перечень выгрузки получался
вычитанием контактов из всех полей (CLOUD_FIELDS), а сверка с разделами была assert, который исчезает при python -O.
Теперь у каждого поля явный класс, поле без класса роняет проверку схемы, поле не из класса export в файл не попадает,
а каждая выгрузка пишет в журнал версию схемы, поля, получателя и кто разрешил.
"""
import pytest
from sqlalchemy import select, text
from test_brief_public import FULL, H, admin_and_client, exp, put, url

from echo_api import brief as brief_svc
from echo_api.models import BriefExport, PlatformAuditLog

DEL = "/api/me/deletion-request"


# ---------- перечень полей ----------

def test_new_field_without_class_fails_schema_check():
    """Сценарий карточки A-DATA-01: новое поле формы без решения о выгрузке не проходит проверку."""
    fields = (*brief_svc.FIELDS, "owner_note")
    with pytest.raises(brief_svc.SchemaError, match="owner_note"):
        brief_svc.check_schema(fields=fields)


def test_new_field_classified_server_or_pii_passes_and_stays_out():
    fields = (*brief_svc.FIELDS, "owner_note")
    for cls in (brief_svc.SERVER, brief_svc.PII):
        brief_svc.check_schema(fields=fields, classes={**brief_svc.FIELD_CLASS, "owner_note": cls})


def test_export_class_without_section_fails():
    """Поле объявлено к выгрузке, но раздела в файле нет (или наоборот): рассогласование, а не молчаливый пропуск."""
    fields = (*brief_svc.FIELDS, "owner_note")
    with pytest.raises(brief_svc.SchemaError, match="разделы"):
        brief_svc.check_schema(fields=fields, classes={**brief_svc.FIELD_CLASS, "owner_note": brief_svc.EXPORT})
    with pytest.raises(brief_svc.SchemaError, match="разделы"):
        brief_svc.check_schema(sections=brief_svc.PUBLIC_SECTIONS[:-1])
    with pytest.raises(brief_svc.SchemaError, match="разделы"):
        brief_svc.check_schema(sections=(*brief_svc.PUBLIC_SECTIONS, brief_svc.PUBLIC_SECTIONS[0]))


def test_unknown_class_and_stray_class_fail():
    with pytest.raises(brief_svc.SchemaError, match="неизвестный класс"):
        brief_svc.check_schema(classes={**brief_svc.FIELD_CLASS, "tone": "cloud"})
    with pytest.raises(brief_svc.SchemaError, match="неизвестного поля"):
        brief_svc.check_schema(classes={**brief_svc.FIELD_CLASS, "ghost": brief_svc.SERVER})


def test_schema_check_is_not_an_assert():
    """assert снимается флагом -O: проверка схемы обязана бросать свое исключение."""
    assert issubclass(brief_svc.SchemaError, RuntimeError) and not issubclass(brief_svc.SchemaError, AssertionError)
    brief_svc.check_schema()  # действующая схема согласована


def test_every_field_classified_and_export_list_is_explicit():
    assert set(brief_svc.FIELD_CLASS) == set(brief_svc.FIELDS)
    assert brief_svc.CLOUD_FIELDS == {k for k, _ in brief_svc.PUBLIC_SECTIONS} | set(brief_svc.PUBLIC_SETTINGS)
    assert brief_svc.PII_FIELDS == {"contact_name", "contact_phone", "contact_email"}
    assert not brief_svc.CLOUD_FIELDS & brief_svc.PII_FIELDS


def test_unknown_and_server_fields_never_reach_text(monkeypatch):
    """Значение под ключом не из класса export (старое поле в JSON, служебное поле) в текст и cloud_view не попадает."""
    data = {**FULL, "contact_phone": "+7 912 345-67-89", "legacy_secret": "СЕКРЕТ-1", "owner_note": "СЕКРЕТ-2"}
    monkeypatch.setattr(brief_svc, "FIELD_CLASS", {**brief_svc.FIELD_CLASS, "owner_note": brief_svc.SERVER})
    monkeypatch.setattr(brief_svc, "FIELDS", (*brief_svc.FIELDS, "owner_note"))
    txt = brief_svc.public_text(data)
    assert "СЕКРЕТ" not in txt and "912" not in txt
    assert set(brief_svc.cloud_view(data)) == {"company", "services", "regions"}


def test_schema_fingerprint_pinned_to_version():
    """Правка разделов (состав, порядок, заголовок) без новой версии схемы и записи в DECISIONS роняет тест."""
    assert brief_svc.EXPORT_SCHEMA_PINS[brief_svc.EXPORT_SCHEMA_VERSION] == brief_svc.schema_fingerprint()
    changed = (*brief_svc.PUBLIC_SECTIONS[:-1], ("facts", "Факты"))
    assert brief_svc.schema_fingerprint(changed) != brief_svc.schema_fingerprint()
    swapped = (brief_svc.PUBLIC_SECTIONS[1], brief_svc.PUBLIC_SECTIONS[0], *brief_svc.PUBLIC_SECTIONS[2:])
    assert brief_svc.schema_fingerprint(swapped) != brief_svc.schema_fingerprint()


# ---------- журнал выгрузки ----------

def own_slug(db, cid):
    """Сделать клиента Петра собственным клиентом Echo AI (slug echo-ai занят клиентом владельца, освобождаем)."""
    db.execute(text("UPDATE client SET slug = 'echo-ai-old' WHERE slug = 'echo-ai'"))
    db.execute(text("UPDATE client SET slug = 'echo-ai' WHERE id = :i"), {"i": cid})


def test_no_own_client_constants_left():
    """Особого клиента Echo AI в коде входа нет (решение 99, #440): публичность задает только PUBLIC_REPO_CLIENTS."""
    from echo_api import auth_service
    assert not any(hasattr(auth_service, n) for n in ("OWN_NAME", "OWN_SLUG", "OWN_SITE", "_adopt_owner_client"))


def ready(admin, petr, cid, extra=None):
    put(petr, {**FULL, "experience": "Работаем с 2010 года", "contact_name": "Петр", **(extra or {})})
    sha = admin.get(url(cid)).json()["full_sha"]
    assert admin.post(url(cid, "/approve"), json={"sha": sha}, headers=H).status_code == 200
    return sha


def journal(admin, cid):
    r = admin.get(f"/api/admin/clients/{cid}/brief-exports")
    assert r.status_code == 200, r.text
    return r.json()


def test_export_writes_journal_with_schema_recipient_and_approver(web, db, gw, monkeypatch):
    admin, petr, cid = admin_and_client(web, gw, monkeypatch)
    sha = ready(admin, petr, cid)
    r = admin.post(url(cid, "/export"), json=exp(sha), headers=H)
    assert r.status_code == 200 and r.json()["schema_version"] == brief_svc.EXPORT_SCHEMA_VERSION
    (row,) = db.scalars(select(BriefExport)).all()
    slug = db.scalar(text("SELECT slug FROM client WHERE id = :i"), {"i": cid})
    assert row.client_ref == cid and str(row.client_id) == cid and row.sha == sha
    assert row.schema_version == brief_svc.EXPORT_SCHEMA_VERSION
    assert row.fields == ["company", "services", "experience", "regions"]  # только непустые поля export, без значений
    assert row.recipient == "ech-content" and row.path == f"content/{slug}/brief-public.md"
    assert r.json()["path"] == row.path  # экран выгрузки показывает точный каталог клиента (Issue #320)
    assert row.approved_by is not None and row.approved_by == row.exported_by and row.approved_at <= row.exported_at
    assert row.copy_deleted_at is None
    j = journal(admin, cid)
    assert j["outstanding"] == 1 and j["schema_version"] == brief_svc.EXPORT_SCHEMA_VERSION
    assert {x["id"] for x in j["recipients"]} == {"ech-content", "ech"}
    (item,) = j["items"]
    assert item["sha"] == sha[:12] and item["recipient"] == "ech-content" and item["fields"] == row.fields
    body = str(j)
    assert "Работаем" not in body and "Петр" not in body and "ivan" not in body  # ни текста брифа, ни логинов
    audit = db.scalars(select(PlatformAuditLog.detail).where(PlatformAuditLog.action == "brief.export")).one()
    assert audit == {"sha": sha, "recipient": "ech-content", "schema": brief_svc.EXPORT_SCHEMA_VERSION}


def test_recipient_is_required_and_from_list(web, db, gw, monkeypatch):
    admin, petr, cid = admin_and_client(web, gw, monkeypatch)
    sha = ready(admin, petr, cid)
    r = admin.post(url(cid, "/export"), json={"sha": sha}, headers=H)
    assert r.status_code == 422  # получателя по умолчанию нет
    for bad in ("github", "ECH-CONTENT", "", "ech-content "):
        r = admin.post(url(cid, "/export"), json=exp(sha, bad), headers=H)
        assert (r.status_code, r.json()) == (422, {"error": "bad_recipient"}), bad
    assert db.scalars(select(BriefExport)).all() == []
    db.expire_all()
    assert admin.get(url(cid)).json()["exported_at"] is None


def test_public_repo_only_for_own_client(web, db, gw, monkeypatch):
    """Внешний клиент в публичный ech не выгружается (решение 83); собственный клиент echo-ai может."""
    admin, petr, cid = admin_and_client(web, gw, monkeypatch)
    sha = ready(admin, petr, cid)
    r = admin.post(url(cid, "/export"), json=exp(sha, "ech"), headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "recipient_not_allowed"})
    assert db.scalars(select(BriefExport)).all() == []
    own_slug(db, cid)
    db.commit()
    assert admin.post(url(cid, "/export"), json=exp(sha, "ech"), headers=H).status_code == 200
    assert db.scalars(select(BriefExport.path)).one() == "content/echo-ai/brief-public.md"


def test_deletion_request_blocks_export_before_recipient_check_writes(web, db, gw, monkeypatch):
    admin, petr, cid = admin_and_client(web, gw, monkeypatch)
    sha = ready(admin, petr, cid)
    assert petr.post(DEL, json={"confirm": "удалить"}, headers=H).status_code == 201
    r = admin.post(url(cid, "/export"), json=exp(sha), headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "deletion_pending"})
    assert db.scalars(select(BriefExport)).all() == []


def test_copy_deleted_closes_earlier_copies_of_same_recipient(web, db, gw, monkeypatch):
    admin, petr, cid = admin_and_client(web, gw, monkeypatch)
    sha1 = ready(admin, petr, cid)
    assert admin.post(url(cid, "/export"), json=exp(sha1), headers=H).status_code == 200
    sha2 = ready(admin, petr, cid, {"goal": "Заявки с сайта"})
    assert admin.post(url(cid, "/export"), json=exp(sha2), headers=H).status_code == 200
    own_slug(db, cid)
    db.commit()
    assert admin.post(url(cid, "/export"), json=exp(sha2, "ech"), headers=H).status_code == 200
    j = journal(admin, cid)
    assert j["outstanding"] == 3
    newest_content = next(x for x in j["items"] if x["recipient"] == "ech-content")  # список от новых к старым
    assert newest_content["sha"] == sha2[:12]
    r = admin.post(f"/api/admin/brief-exports/{newest_content['id']}/copy-deleted", headers=H)
    assert r.status_code == 200 and r.json()["outstanding"] == 1  # обе копии ech-content закрыты, ech осталась
    left = [x for x in r.json()["items"] if x["copy_deleted_at"] is None]
    assert [x["recipient"] for x in left] == ["ech"]
    again = admin.post(f"/api/admin/brief-exports/{newest_content['id']}/copy-deleted", headers=H)
    assert (again.status_code, again.json()) == (409, {"error": "copy_already_deleted"})
    assert admin.post("/api/admin/brief-exports/not-a-uuid/copy-deleted", headers=H).status_code == 404
    acts = db.scalars(select(PlatformAuditLog.detail).where(PlatformAuditLog.action == "brief.copy_deleted")).all()
    assert acts == [{"count": 2, "recipient": "ech-content"}]


def test_copy_mark_is_owner_only_and_needs_fresh_login(web, db, gw, monkeypatch):
    from fastapi.testclient import TestClient
    from helpers import sign_in

    from echo_api import yandex_oauth as y
    from echo_api.main import app

    admin, petr, cid = admin_and_client(web, gw, monkeypatch)
    sha = ready(admin, petr, cid)
    assert admin.post(url(cid, "/export"), json=exp(sha), headers=H).status_code == 200
    eid = journal(admin, cid)["items"][0]["id"]
    # клиент журнал не видит и не отмечает
    assert petr.get(f"/api/admin/clients/{cid}/brief-exports").status_code == 403
    assert petr.post(f"/api/admin/brief-exports/{eid}/copy-deleted", headers=H).status_code == 403
    # админ с разделом «Клиенты» видит журнал, но отметку ставит только владелец
    gw.info = y.YandexUser("5005", "staff", "Сотрудник")
    staff = TestClient(app, follow_redirects=False)
    sign_in(staff, "code-5")
    db.execute(text("UPDATE app_user SET platform_role = 'admin' WHERE yandex_uid = '5005'"))
    db.execute(text("INSERT INTO admin_access (user_id, section, granted_at) SELECT id, 'clients', now() FROM app_user "
                    "WHERE yandex_uid = '5005'"))
    db.commit()
    assert staff.get(f"/api/admin/clients/{cid}/brief-exports").status_code == 200
    r = staff.post(f"/api/admin/brief-exports/{eid}/copy-deleted", headers=H)
    assert (r.status_code, r.json()) == (403, {"error": "super_admin_only"})
    db.execute(text("UPDATE user_session SET created_at = now() - make_interval(mins => 30)"))
    db.commit()
    r = admin.post(f"/api/admin/brief-exports/{eid}/copy-deleted", headers=H)
    assert (r.status_code, r.json()) == (403, {"error": "reauth_required"})
    assert db.scalar(select(BriefExport.copy_deleted_at)) is None


def test_journal_survives_client_deletion_and_shows_in_deletion_requests(web, db, gw, monkeypatch):
    """Производная копия вне России переживает удаление клиента в базе: исполнение заявки видит неудаленные копии."""
    admin, petr, cid = admin_and_client(web, gw, monkeypatch)
    sha = ready(admin, petr, cid)
    assert admin.post(url(cid, "/export"), json=exp(sha), headers=H).status_code == 200
    assert petr.post(DEL, json={"confirm": "удалить"}, headers=H).status_code == 201
    (item,) = admin.get("/api/admin/deletion-requests").json()["items"]
    assert item["brief_copies"] == 1 and item["client_ref"] == cid
    db.execute(text("DELETE FROM client WHERE id = :i"), {"i": cid})
    db.commit()
    row = db.scalars(select(BriefExport)).one()
    assert row.client_id is None and row.client_ref == cid
    (item,) = admin.get("/api/admin/deletion-requests").json()["items"]
    assert item["client_id"] is None and item["brief_copies"] == 1
    j = admin.get("/api/admin/brief-exports", params={"client_ref": cid})
    assert j.status_code == 200 and j.json()["outstanding"] == 1
    eid = j.json()["items"][0]["id"]
    assert admin.post(f"/api/admin/brief-exports/{eid}/copy-deleted", headers=H).json()["outstanding"] == 0
    assert admin.get("/api/admin/deletion-requests").json()["items"][0]["brief_copies"] == 0
    assert admin.get("/api/admin/brief-exports", params={"client_ref": "x"}).status_code == 404


def test_client_with_export_journal_is_not_dropped_on_merge(db):
    """Слияние аккаунтов не удаляет клиента, у которого есть журнал выгрузки (даже если строку брифа уже убрали)."""
    import uuid as _uuid

    from echo_api import auth_service
    from echo_api.models import AppUser, BriefExport, Client, Membership

    user = AppUser(yandex_uid="777", yandex_login="solo", display_name="Соло", platform_role="client")
    client = Client(name="Соло", slug=f"solo-{_uuid.uuid4().hex[:6]}")
    db.add_all([user, client])
    db.flush()
    db.add(Membership(user_id=user.id, client_id=client.id, role="owner"))
    db.flush()
    assert auth_service._droppable(db, user) is True
    db.add(BriefExport(client_id=client.id, client_ref=str(client.id), sha="0" * 64, schema_version=1, fields=[],
                       recipient="ech-content", path="content/solo/brief-public.md"))
    db.flush()
    assert auth_service._droppable(db, user) is False
    db.rollback()


# ---------- приемка «сломай» PR 398 на 266f01f ----------

def _export_row(db, cid, recipient, path, minutes):
    from datetime import UTC, datetime, timedelta

    row = BriefExport(client_id=cid, client_ref=str(cid), sha="a" * 64, schema_version=1, fields=["company"],
                      recipient=recipient, path=path,
                      exported_at=datetime(2026, 12, 14, 12, tzinfo=UTC) + timedelta(minutes=minutes))
    db.add(row)
    db.flush()
    return row


def _open(db):
    return {(r.recipient, r.path, r.exported_at.minute) for r in db.scalars(select(BriefExport)).all()
            if r.copy_deleted_at is None}


def test_mark_closes_only_same_recipient_same_path_and_not_later(web, db, gw, monkeypatch):
    """Отметка закрывает только более ранние (и эту) выгрузки тому же получателю по тому же пути файла."""
    admin, petr, cid = admin_and_client(web, gw, monkeypatch)
    a = "content/c-old/brief-public.md"
    b = "content/echo-ai/brief-public.md"
    _export_row(db, cid, "ech-content", a, 1)
    mid = _export_row(db, cid, "ech-content", a, 2)
    _export_row(db, cid, "ech-content", a, 3)  # более поздняя: остается
    _export_row(db, cid, "ech", a, 0)  # другой получатель, раньше: остается
    _export_row(db, cid, "ech-content", b, 0)  # другой путь (старый slug), раньше: остается
    db.commit()
    r = admin.post(f"/api/admin/brief-exports/{mid.id}/copy-deleted", headers=H)
    assert r.status_code == 200 and r.json()["outstanding"] == 3
    db.expire_all()
    assert _open(db) == {("ech-content", a, 3), ("ech", a, 0), ("ech-content", b, 0)}


def test_mark_of_other_recipient_does_not_close_earlier_copy(web, db, gw, monkeypatch):
    admin, petr, cid = admin_and_client(web, gw, monkeypatch)
    p = "content/echo-ai/brief-public.md"
    _export_row(db, cid, "ech-content", p, 1)
    later = _export_row(db, cid, "ech", p, 5)
    db.commit()
    assert admin.post(f"/api/admin/brief-exports/{later.id}/copy-deleted", headers=H).json()["outstanding"] == 1
    db.expire_all()
    assert _open(db) == {("ech-content", p, 1)}


def test_journal_says_who_can_mark(web, db, gw, monkeypatch):
    from fastapi.testclient import TestClient
    from helpers import sign_in

    from echo_api import yandex_oauth as y
    from echo_api.main import app

    admin, petr, cid = admin_and_client(web, gw, monkeypatch)
    assert journal(admin, cid)["can_mark"] is True
    gw.info = y.YandexUser("5005", "staff", "Сотрудник")
    staff = TestClient(app, follow_redirects=False)
    sign_in(staff, "code-5")
    db.execute(text("UPDATE app_user SET platform_role = 'admin' WHERE yandex_uid = '5005'"))
    db.execute(text("INSERT INTO admin_access (user_id, section, granted_at) SELECT id, 'clients', now() FROM app_user "
                    "WHERE yandex_uid = '5005'"))
    db.commit()
    r = staff.get(f"/api/admin/clients/{cid}/brief-exports")
    assert r.status_code == 200 and r.json()["can_mark"] is False


def test_public_repo_clients_match_public_content_boundary():
    """Список клиентов, чей бриф можно класть в публичный ech, совпадает с границей CI (решение 83)."""
    import ast
    from pathlib import Path

    path = Path(__file__).resolve().parents[2] / "scripts/check_public_content.py"
    if not path.exists():
        pytest.skip("нет каталога scripts (сборка только приложения)")
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = [n.value for n in ast.walk(tree) if isinstance(n, ast.Assign)
             and any(isinstance(t, ast.Name) and t.id == "PUBLIC_CLIENTS" for t in n.targets)]
    assert len(found) == 1
    assert set(ast.literal_eval(found[0].args[0])) == brief_svc.PUBLIC_REPO_CLIENTS
