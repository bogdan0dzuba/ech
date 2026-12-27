"""Первая диагностика сайта сама после сохранения (Issue #439): PUT /api/site, POST /api/projects и POST /api/site/plan/auto.
Сайт и Яндекс не вызываются: сеть подменена (FakeTools). Автозапуск включается переменной ECHO_SITE_AUTO_PLAN (в тестах по умолчанию off)."""
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from sqlalchemy import select
from test_site_plan_api import FakeTools, Hold, expire, run, save_site

from echo_api import company_profile_service, config
from echo_api import site_plan_service as svc
from echo_api import yandex_oauth as y
from echo_api.main import app
from echo_api.models import AppUser, Membership, Site, SitePlan

H = {"Origin": ORIGIN}


@pytest.fixture
def tools(monkeypatch):
    monkeypatch.setenv("ECHO_SITE_AUTO_PLAN", "on")
    t = FakeTools()
    app.dependency_overrides[svc.get_tools] = lambda: t
    app.dependency_overrides[svc.get_runner] = lambda: svc.InlineRunner()
    yield t


def auto(web):
    return web.post("/api/site/plan/auto", headers=H)


def hold_all():
    held = 0
    while svc.try_acquire():
        held += 1
    return held


def release_all(held):
    for _ in range(held):
        svc.release()


def test_first_save_starts_exactly_one_run(web, db, gw, tools):
    sign_in(web)
    save_site(web)
    assert tools.probe_calls == ["https://shop.ru"]
    body = web.get("/api/site/plan").json()
    assert body["running"] is False and body["plan"]["status"] == "ok" and body["waiting"] is False
    assert auto(web).json()["waiting"] is False and len(tools.probe_calls) == 1  # повтор запроса ничего не ставит


def test_saving_the_same_address_again_does_not_start_again(web, db, gw, tools):
    sign_in(web)
    save_site(web)
    expire(db)  # лимит интервала не помеха: останавливает именно правило «этот адрес уже проверялся»
    save_site(web)
    save_site(web, engine="tilda")  # смена движка адрес не меняет
    assert len(tools.probe_calls) == 1


def test_address_change_starts_again_with_the_rate_limit(web, db, gw, tools):
    sign_in(web)
    save_site(web)
    save_site(web, "new.example.ru")  # прошлый запуск только что закончился: лимит 10 минут, запуск не идет
    assert tools.probe_calls == ["https://shop.ru"]
    state = web.get("/api/site/plan").json()
    assert state["waiting"] is True and state["outdated"] is True and state["running"] is False
    r = auto(web)  # автозапуск лимит не обходит и не теряет запуск: сообщает, через сколько повторить
    assert r.status_code == 200 and r.json()["waiting"] is True and r.json()["retry_after"] > 0
    assert len(tools.probe_calls) == 1
    expire(db)
    r = auto(web)
    assert tools.probe_calls == ["https://shop.ru", "https://new.example.ru"]
    assert r.json()["waiting"] is False and r.json()["plan"]["site_url"] == "https://new.example.ru"
    auto(web)
    assert len(tools.probe_calls) == 2  # один раз на адрес


def test_busy_process_does_not_lose_the_run_silently(web, db, gw, tools):
    sign_in(web)
    held = hold_all()
    try:
        save_site(web)  # сохранение проходит, диагностика не ставится
        assert tools.probe_calls == []
        assert db.scalar(select(SitePlan.client_id)) is None  # лимит клиента не потрачен
        r = auto(web)
        assert r.status_code == 200 and r.json()["waiting"] is True and r.json()["retry_after"] == svc.HOST_RETRY
    finally:
        release_all(held)
    r = auto(web)
    assert tools.probe_calls == ["https://shop.ru"] and r.json()["waiting"] is False and r.json()["plan"]["status"] == "ok"


def test_manual_run_of_this_address_counts_as_first_diagnostics(web, db, gw, monkeypatch, tools):
    monkeypatch.setenv("ECHO_SITE_AUTO_PLAN", "off")
    sign_in(web)
    save_site(web)
    assert tools.probe_calls == []
    assert web.get("/api/site/plan").json()["waiting"] is False  # автозапуск выключен: ожидание не обещаем
    assert run(web).status_code == 202
    monkeypatch.setenv("ECHO_SITE_AUTO_PLAN", "on")
    expire(db)
    save_site(web)
    assert auto(web).json()["waiting"] is False and len(tools.probe_calls) == 1


def test_failed_run_is_not_repeated_automatically(web, db, gw, tools):
    tools.error = RuntimeError("boom")
    sign_in(web)
    save_site(web)
    body = web.get("/api/site/plan").json()
    assert body["plan"]["status"] == "no_data" and body["waiting"] is False  # «нет данных» с причиной, не молчание
    expire(db)
    auto(web)
    save_site(web)
    assert len(tools.probe_calls) == 1  # повтор только по кнопке
    tools.error = None
    assert run(web).status_code == 202 and len(tools.probe_calls) == 2


def test_other_client_on_the_same_domain_is_not_bypassed(web, db, gw, tools):
    sign_in(web)
    web.app.dependency_overrides[svc.get_runner] = lambda: Hold()  # первый запуск «идет» и не заканчивается: домен занят
    save_site(web)
    assert db.scalar(select(SitePlan.running)) is True
    gw.info = y.YandexUser("2002", "petr", "Петр")
    other = TestClient(app, follow_redirects=False)
    sign_in(other)
    save_site(other, "www.shop.ru")  # www и без это один сайт: один запуск на домен
    state = auto(other).json()
    assert state["waiting"] is True and state["retry_after"] == svc.HOST_RETRY and state["running"] is False
    assert tools.probe_calls == []


def test_switch_off_disables_the_autostart_but_not_the_button(web, db, gw, monkeypatch, tools):
    monkeypatch.setenv("ECHO_SITE_AUTO_PLAN", "off")
    sign_in(web)
    save_site(web)
    r = auto(web)
    assert r.status_code == 200 and r.json()["waiting"] is False and r.json()["plan"] is None and tools.probe_calls == []
    assert run(web).status_code == 202 and len(tools.probe_calls) == 1


def test_start_failure_before_the_claim_releases_the_slot(web, db, gw, monkeypatch, tools):
    sign_in(web)
    monkeypatch.setenv("ECHO_SITE_AUTO_PLAN", "off")
    save_site(web)
    monkeypatch.setenv("ECHO_SITE_AUTO_PLAN", "on")
    real_host_of = svc.host_of
    monkeypatch.setattr(svc, "host_of", lambda url: (_ for _ in ()).throw(ValueError("odd url")))
    for _ in range(svc.MAX_PENDING + 2):  # утечка слота исчерпала бы потолок процесса
        web.put("/api/site", json={"url": "shop.ru", "engine": "wordpress"}, headers=H)
    monkeypatch.setattr(svc, "host_of", real_host_of)
    assert svc.try_acquire()  # слот свободен
    svc.release()


def test_autostart_failure_does_not_break_saving(web, db, gw, monkeypatch, tools):
    def boom(*a, **k):
        raise RuntimeError("secret detail")

    monkeypatch.setattr(svc, "auto_start", boom)
    sign_in(web)
    r = web.put("/api/site", json={"url": "shop.ru", "engine": "wordpress"}, headers=H)
    assert r.status_code == 200 and r.json()["url"] == "https://shop.ru"
    assert "secret detail" not in r.text and tools.probe_calls == []


def test_auto_endpoint_is_owner_only_with_origin_and_ignores_the_body(web, db, gw, monkeypatch, tools):
    monkeypatch.setenv("ECHO_SITE_AUTO_PLAN", "off")
    sign_in(web)
    save_site(web)
    assert TestClient(app).post("/api/site/plan/auto", headers=H).status_code == 401
    assert web.post("/api/site/plan/auto").status_code == 403  # без Origin кабинета
    cid = db.scalar(select(Membership.client_id))
    user = AppUser(yandex_uid="3003", yandex_login="olga", display_name="Ольга")
    db.add(user)
    db.flush()
    db.add(Membership(user_id=user.id, client_id=cid, role="member"))
    db.commit()
    gw.info = y.YandexUser("3003", "olga", "Ольга")
    member = TestClient(app, follow_redirects=False)
    sign_in(member)
    monkeypatch.setenv("ECHO_SITE_AUTO_PLAN", "on")
    r = member.post("/api/site/plan/auto", headers=H)
    assert r.status_code == 403 and r.json() == {"error": "owner_only"} and tools.probe_calls == []
    r = web.post("/api/site/plan/auto", json={"url": "http://127.0.0.1:8080/admin"}, headers=H)
    assert r.status_code == 200 and tools.probe_calls == ["https://shop.ru"]  # адрес только сохраненный (защита от SSRF)


def test_new_project_with_a_site_starts_the_first_run(web, db, gw, tools):
    sign_in(web)
    r = web.post("/api/projects", json={"name": "Лида", "site_url": "lida-ai.ru"}, headers=H)
    assert r.status_code == 201
    assert tools.probe_calls == ["https://lida-ai.ru"]
    no_site = web.post("/api/projects", json={"name": "Без сайта"}, headers=H)
    assert no_site.status_code == 201 and tools.probe_calls == ["https://lida-ai.ru"]


def test_no_site_means_nothing_to_wait_for(web, db, gw, tools):
    sign_in(web)
    body = auto(web).json()
    assert body["site"] is None and body["waiting"] is False and body["plan"] is None and tools.probe_calls == []


def test_background_run_does_not_touch_the_session_of_the_request(web, db, gw, tools, monkeypatch):
    """Запуск «О компании» сорвался и сбросил сайт в сеансе запроса. Поток не читает сайт через этот сеанс: иначе
    соединение вернется в пул с открытой транзакцией (Issue #1720)."""
    monkeypatch.setenv("ECHO_SITE_AUTO_PLAN", "off")
    sign_in(web)
    save_site(web)
    site, jobs = db.scalar(select(Site)), []

    class Later:
        submit = staticmethod(jobs.append)

    def broken(*_args):
        raise RuntimeError("сбой базы")

    monkeypatch.setattr(config, "enabled_for", lambda *_args: True)
    monkeypatch.setattr(company_profile_service, "_latest_run", broken)
    assert svc.try_acquire()
    assert svc.start(db, site.client_id, site, tools, Later()).kind == "run"
    db.rollback()
    with ThreadPoolExecutor(1) as pool:
        pool.submit(jobs.pop()).result(30)
    assert not db.in_transaction()
    assert tools.probe_calls == ["https://shop.ru"]
