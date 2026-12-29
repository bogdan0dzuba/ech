"""Отключение сайта владельцем проекта в кабинете (решение 917, просьба владельца 18.12.2026).

Обратимая пауза: причина остановки site_off полной ступени, доступы и данные сохраняются, включение одной кнопкой.
Только владелец проекта; проект берется из сессии и выбора вкладки, соседние проекты и клиенты не затрагиваются.
Остановка процессов при site_off проверяется общими тестами остановки (test_service_hold*.py, состояние site_off)."""
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

from helpers import sign_in
from notify_support import web_user
from sqlalchemy import select
from sqlalchemy.orm import Session
from test_person_locks import until_waits
from test_projects import H, at, me, new

from echo_api import service_hold as sh
from echo_api.models import AppUser, AuditLog, Client, Connection, DeletionRequest, Membership
from echo_api.publishing import content
from echo_api.yandex_oauth import YandexUser


def journal(db, cid):
    return [(a.action, a.actor_role) for a in db.scalars(select(AuditLog).where(
        AuditLog.client_id == uuid.UUID(cid), AuditLog.action.in_(("site.off", "site.on"))).order_by(AuditLog.id))]


def test_owner_turns_site_off_and_on_with_journal_and_hold(web, gw, db):
    sign_in(web)
    cid = new(web)["id"]  # проект с сайтом
    r = web.post("/api/site/off", headers=at(cid))
    assert r.status_code == 200 and r.json()["site_off"]["at"]
    assert me(web, at(cid))["client"]["site_off"]["at"] == r.json()["site_off"]["at"]
    assert sh.service_hold(db, uuid.UUID(cid)) == "site_off"
    assert sh.is_held(db, uuid.UUID(cid), sh.FULL)
    assert web.post("/api/site/off", headers=at(cid)).json() == {"error": "already_off"}
    r = web.post("/api/site/on", headers=at(cid))
    assert r.status_code == 200 and r.json() == {"site_off": None}
    assert me(web, at(cid))["client"]["site_off"] is None
    db.expire_all()
    assert sh.service_hold(db, uuid.UUID(cid)) is None
    r = web.post("/api/site/on", headers=at(cid))
    assert (r.status_code, r.json()) == (409, {"error": "not_off"})
    assert journal(db, cid) == [("site.off", "client"), ("site.on", "client")]
    on = db.scalar(select(AuditLog).where(AuditLog.action == "site.on"))
    assert on.detail["off_since"] and on.actor_user_id is not None


def test_project_without_site_cannot_be_turned_off(web, gw, db):
    sign_in(web)
    cid = me(web)["client"]["id"]  # проект, созданный входом, сайта нет
    r = web.post("/api/site/off", headers=at(cid))
    assert (r.status_code, r.json()) == (409, {"error": "no_site"})
    assert db.scalar(select(Client.site_off_at).where(Client.id == uuid.UUID(cid))) is None
    assert journal(db, cid) == []


def test_only_the_project_owner_can_turn_off_or_on(web, gw, db):
    """Участник чужого проекта (наблюдатель; редактор появится по решению 890 и тоже не владелец) получает 403."""
    sign_in(web)  # ivan
    petr = web_user(gw, "2002", "petr")
    shared = new(petr, name="Петр", site_url="petr.ru")["id"]
    uid = db.scalar(select(AppUser.id).where(AppUser.yandex_login == "ivan"))
    db.add(Membership(user_id=uid, client_id=uuid.UUID(shared), role="member"))
    db.commit()
    for path in ("/api/site/off", "/api/site/on"):
        r = web.post(path, headers=at(shared))
        assert (r.status_code, r.json()) == (403, {"error": "owner_only"}), path
    assert db.scalar(select(Client.site_off_at).where(Client.id == uuid.UUID(shared))) is None
    # владелец отключил: участник не включает
    assert petr.post("/api/site/off", headers=at(shared)).status_code == 200
    assert web.post("/api/site/on", headers=at(shared)).json() == {"error": "owner_only"}
    db.expire_all()
    assert db.scalar(select(Client.site_off_at).where(Client.id == uuid.UUID(shared))) is not None
    # участник видит, что сайт отключен
    assert me(web, at(shared))["client"]["site_off"] is not None


def test_turning_off_one_project_does_not_touch_other_projects_or_clients(web, gw, db):
    sign_in(web)
    first = new(web, name="Первый", site_url="first.ru")["id"]
    second = new(web, name="Второй", site_url="second.ru")["id"]
    petr = web_user(gw, "2002", "petr")
    foreign = new(petr, name="Петр", site_url="petr.ru")["id"]
    assert web.post("/api/site/off", headers=at(first)).status_code == 200
    assert sh.service_hold(db, uuid.UUID(first)) == "site_off"
    assert sh.service_hold(db, uuid.UUID(second)) is None and sh.service_hold(db, uuid.UUID(foreign)) is None
    assert me(web, at(second))["client"]["site_off"] is None
    # проект берется только из членств: чужой id в заголовке не дает отключить чужой сайт
    r = web.post("/api/site/off", headers=at(foreign))
    assert (r.status_code, r.json()) == (404, {"error": "project_not_found"})
    db.expire_all()
    assert db.scalar(select(Client.site_off_at).where(Client.id == uuid.UUID(foreign))) is None
    held = set(db.scalars(sh.held_ids(sh.FULL)))
    assert held == {uuid.UUID(first)}


def test_accesses_are_kept_and_turning_on_keeps_other_hold_reasons(web, gw, db):
    """Решение владельца 18.12: доступы не отзываются. Заявка на удаление после включения действует как раньше."""
    sign_in(web)
    cid = new(web)["id"]
    before = [(c.id, c.status) for c in db.scalars(select(Connection).where(Connection.client_id == uuid.UUID(cid)))]
    assert web.post("/api/site/off", headers=at(cid)).status_code == 200
    db.add(DeletionRequest(client_id=uuid.UUID(cid), client_ref=cid, status="new",
                           created_at=datetime.now(UTC)))
    db.commit()
    assert sh.service_hold(db, uuid.UUID(cid)) == "site_off"  # полная ступень сильнее легкой заявки
    assert web.post("/api/site/on", headers=at(cid)).status_code == 200
    db.expire_all()
    assert sh.service_hold(db, uuid.UUID(cid)) == "deletion_request"
    after = [(c.id, c.status) for c in db.scalars(select(Connection).where(Connection.client_id == uuid.UUID(cid)))]
    assert after == before


def test_support_mode_only_looks(web, gw, db, monkeypatch):
    """Сотрудник в режиме «поддержка» видит кабинет клиента, но не отключает и не включает его сайт (Issue #921)."""
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    petr = web_user(gw, "2002", "petr")
    cid = new(petr, name="Петр", site_url="petr.ru")["id"]
    gw.info = YandexUser("1001", "ivan", "Иван")
    sign_in(web)
    r = web.post("/api/support/start", json={"client_id": cid, "reason": "помощь"}, headers=H)
    assert r.status_code == 200, r.text
    for path in ("/api/site/off", "/api/site/on"):
        r = web.post(path, headers=H)
        assert (r.status_code, r.json()) == (403, {"error": "support_read_only"}), path
    assert journal(db, cid) == []


def test_off_waits_for_the_publication_being_taken(web, gw, db):
    """Публикатор уже берет статью: ответ «отключен» приходит после него, а следующий захват остановку увидит."""
    sign_in(web)
    cid = new(web)["id"]
    db.rollback()
    with ThreadPoolExecutor(1) as pool, Session(bind=db.get_bind()) as publisher:
        content.lock_client(publisher, uuid.UUID(cid))
        job = pool.submit(web.post, "/api/site/off", headers=at(cid))
        until_waits(db, job)
        assert not job.done()
        publisher.commit()
        assert job.result(timeout=20).status_code == 200


def test_off_needs_same_origin(web, gw, db):
    sign_in(web)
    cid = new(web)["id"]
    r = web.post("/api/site/off", headers={"Origin": "https://evil.example", "X-Echo-Project": cid})
    assert r.status_code == 403
    assert web.post("/api/site/off", headers={**H, "X-Echo-Project": cid}).status_code == 200
