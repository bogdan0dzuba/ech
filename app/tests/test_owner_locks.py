"""Кнопки владельца и сохранение сайта в ту же секунду (Issue #1494): порядок «человек, клиент» общий (`db_locks`).

put_site берет строку человека, потом клиента. Тест делает то же по шагам: держит человека, запускает кнопку,
дожидается, пока она встанет, и берет клиента. Если кнопка успела взять клиента раньше человека, PostgreSQL отменит одно из двух."""
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from helpers import ORIGIN, sign_in
from notify_support import make_article
from sqlalchemy import select, text
from sqlalchemy.orm import Session
from test_ai_panel_api import BRIEF, admin_url
from test_audit_cabinet import report
from test_strategy_api import client_of, sign_boss

from echo_api import work_access
from echo_api.models import AppUser, Client

H = {"Origin": ORIGIN}
ASK = "/api/me/deletion-request"


def owner(web, db):
    sign_in(web)
    assert web.put("/api/site", json={"url": "shop.ru", "engine": "wordpress"}, headers=H).status_code == 200
    return client_of(db)


def prepare(web, db, gw, monkeypatch, act):
    """Состояние, в котором кнопка срабатывает, и само нажатие."""
    cid = owner(web, db)
    if act == "off":
        return cid, lambda: web.post("/api/site/off", headers=H)
    if act == "on":
        assert web.post("/api/site/off", headers=H).status_code == 200
        return cid, lambda: web.post("/api/site/on", headers=H)
    if act == "delete":
        return cid, lambda: web.post(ASK, json={"confirm": "удалить"}, headers=H)
    if act == "article":  # с проверкой оплаты согласование держит строку клиента; своему проекту оплата не нужна
        monkeypatch.setattr(work_access, "enforcing", lambda: True)
        db.get(Client, cid).internal = True
        art = make_article(db, db.get(Client, cid))
        body = {"decision": "approve", "content_sha256": art.content_sha256}
        url = "/api/articles/%s/decision" % art.id
        return cid, lambda: web.post(url, json=body, headers=H)
    if act == "report":
        _, key = report(db)
        return cid, lambda: web.post("/api/audit/claim", json={"key": key}, headers=H)
    if act == "first_brief":  # первое сохранение вставляет строку и держит клиента
        return cid, lambda: web.put("/api/brief", json={"data": BRIEF}, headers=H)
    assert web.put("/api/brief", json={"data": BRIEF}, headers=H).status_code == 200
    if act == "brief":
        sha = web.get("/api/brief/public").json()["full_sha"]
        return cid, lambda: web.post("/api/brief/public/approve", json={"sha": sha}, headers=H)
    boss = sign_boss(gw, monkeypatch)
    assert boss.post(admin_url(cid) + "/draft", headers=H).status_code == 201
    assert boss.post(admin_url(cid) + "/draft/approve", headers=H).status_code == 200
    body = {"key": "g03", "text": "Как выбрать диван для большой семьи?"}
    return cid, lambda: web.post("/api/ai-panel/suggestions", json=body, headers=H)


@pytest.mark.parametrize("act", ["off", "on", "delete", "article", "brief", "question", "report", "first_brief"])
def test_owner_button_and_saving_the_site_do_not_deadlock(web, db, gw, monkeypatch, act):
    cid, press = prepare(web, db, gw, monkeypatch, act)
    user = db.scalar(select(AppUser.id).where(AppUser.yandex_login == "ivan"))
    db.rollback()
    bind = db.get_bind()
    with ThreadPoolExecutor(1) as pool, Session(bind=bind) as save:
        save.execute(select(AppUser.id).where(AppUser.id == user).with_for_update())
        job, until = pool.submit(press), time.monotonic() + 10
        with Session(bind=bind) as s:
            while not s.scalar(text("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                                    "AND wait_event_type = 'Lock'")):
                assert not job.done(), "кнопка не дошла до строки человека: %s" % job.result().text
                assert time.monotonic() < until
                s.rollback()
                time.sleep(0.02)
        save.execute(select(Client.id).where(Client.id == cid).with_for_update())
        save.commit()
        r = job.result(timeout=15)
    assert r.status_code in (200, 201), r.text
