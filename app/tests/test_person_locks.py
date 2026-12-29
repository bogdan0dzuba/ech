"""Действия кабинета и сохранение сайта тем же человеком в ту же секунду (Issue #1496, порядок в `db_locks`).

Один сотрудник ведет клиента в двух вкладках: в одной сохраняет сайт, в другой нажимает кнопку админки. Порядок
шагов задан, а не выпадает случайно: первое действие останавливается перед нужной командой, второе идет, пока не
закончится или не упрется в блокировку, потом первое продолжает."""
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from helpers import ORIGIN, sign_in
from sqlalchemy import event, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from test_client_payments import payment
from test_domain_move import BODY, OLD, path
from test_strategy_api import admin_import, client_of, setup_site, sign_boss, t, topics_body
from test_team_project import enroll

from echo_api import mfa, projects, repo_access, site_setup, wp_credentials
from echo_api.database import session_factory
from echo_api.models import AppUser, AuditLog, Client, Site

H = {"Origin": ORIGIN}
PUT_SITE = {"url": "shop.ru", "engine": "other"}
WAITING = "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"


def until_waits(db, job):
    """Дождаться, пока второе действие закончится или встанет на блокировке."""
    until = time.monotonic() + 15
    with Session(bind=db.get_bind()) as s:
        while not job.done() and not s.scalar(text(WAITING)):
            assert time.monotonic() < until, "второе действие не закончилось и ничего не ждет"
            s.rollback()
            time.sleep(0.02)


@contextmanager
def paused_at(pattern):
    """Первая команда по образцу ждет `go`; `reached`: до нее дошли."""
    reached, go = threading.Event(), threading.Event()

    def before(conn, cursor, statement, parameters, context, executemany):
        if not reached.is_set() and re.search(pattern, " ".join(statement.split())):
            reached.set()
            go.wait(20)

    event.listen(Engine, "before_cursor_execute", before)
    try:
        yield reached, go
    finally:
        go.set()
        event.remove(Engine, "before_cursor_execute", before)


def meet(db, first, pattern, second):
    db.rollback()
    with ThreadPoolExecutor(2) as pool, paused_at(pattern) as (reached, go):
        one = pool.submit(first)
        until = time.monotonic() + 15
        while not reached.wait(0.02):
            assert not one.done(), "первое действие не дошло до места: %s" % one.result().text
            assert time.monotonic() < until
        two = pool.submit(second)
        until_waits(db, two)
        go.set()
        return one.result(timeout=20), two.result(timeout=20)


def act(db, work):
    """Действие службы в своей транзакции."""
    def run():
        with Session(bind=db.get_bind()) as s:
            out = work(s)
            s.commit()
            return out
    return run


def staff_site(web, db, monkeypatch):
    """Владелец платформы ведет собственный проект с сайтом: (проект, заголовки, которыми кабинет его называет)."""
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    cid = client_of(db)
    own = {"Origin": ORIGIN, projects.HEADER: str(cid)}
    r = web.put("/api/site", json={**PUT_SITE, "engine": "wordpress"}, headers=own)
    assert r.status_code == 200, r.text
    return cid, own


BUTTONS = {
    "contacts": ("put", "/api/admin/clients/%s/contacts", {"name": "Анна"}),
    "pause": ("post", "/api/admin/clients/%s/publishing/pause", {"reason": "просьба клиента"}),
    "google": ("post", "/api/admin/clients/%s/google-check", {"result": "found", "note": "Скрытый текст"}),
    "payment": ("post", "/api/admin/finance/clients/%s/payments", payment()),
    "slug": ("post", "/api/admin/clients/%s/slug", {"slug": "novoe-imya"}),
    "tilda": ("put", "/api/admin/clients/%s/tilda", {"project_id": "5001", "feed_url": "https://tilda.cc/p?projectid=5001"}),
}


@pytest.mark.parametrize("button", BUTTONS)
def test_staff_button_and_saving_the_site(web, db, monkeypatch, button):
    cid, own = staff_site(web, db, monkeypatch)
    method, url, body = BUTTONS[button]
    # сохранение держит человека и вот-вот возьмет клиента
    saved, pressed = meet(db, lambda: web.put("/api/site", json=PUT_SITE, headers=own), r"FROM client .*FOR UPDATE$",
                          lambda: getattr(web, method)(url % cid, json=body, headers=own))
    assert (pressed.status_code, saved.status_code) == (200, 200), (pressed.text, saved.text)


@pytest.mark.parametrize("act", ["reject", "swap", "build", "import"])
def test_strategy_and_saving_the_site(web, db, gw, monkeypatch, act):
    """Вставка набора, версии и отклонения сама проверяет сайт раньше клиента, а сохранение идет от клиента к сайту."""
    boss = sign_boss(gw, monkeypatch)
    sign_in(web)
    cid = setup_site(web, db)
    topics = topics_body(db, cid, t("шкаф купе на заказ"), t("кухонный уголок"))
    assert admin_import(boss, cid, topics).status_code == 201
    r = boss.put("/api/admin/clients/%s/strategy-month" % cid, json={"month_articles": 1, "reason": "проба"}, headers=H)
    assert r.status_code == 200, r.text
    built = web.post("/api/strategy", headers=H)
    assert built.status_code == 201, built.text
    result = built.json()["strategy"]["result"]
    key = result["month_plan"]["topics"][0]
    spare = next(c["key"] for c in result["topics"] if c["key"] != key)
    press = {
        "reject": lambda: web.post("/api/strategy/topics/reject", json={"key": key}, headers=H),
        "swap": lambda: web.post("/api/strategy/topics/swap", json={"key": key, "with_key": spare}, headers=H),
        "build": lambda: web.post("/api/strategy", headers=H),
        "import": lambda: admin_import(boss, cid, topics),
    }[act]
    saved, pressed = meet(db, lambda: web.put("/api/site", json=PUT_SITE, headers=H), r"FROM site .*FOR UPDATE$", press)
    assert saved.status_code == 200 and pressed.status_code in (200, 201), (saved.text, pressed.text)


def saves(web, db, gw, monkeypatch, act):
    """(клиент, человек, действие, которое держит этого человека и ждет клиента или его сайт)."""
    if act == "domain_move":  # сотрудник держит владельца клиента, а не себя
        sign_in(web)
        boss, cid = sign_boss(gw, monkeypatch), client_of(db)
        monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
        db.add(Site(client_id=cid, url=OLD))
        db.commit()
        return cid, lambda: boss.post(path(cid), json=BODY, headers=H)
    cid, own = staff_site(web, db, monkeypatch)
    if act == "team":
        monkeypatch.setattr(mfa, "_clock", lambda: 1_800_000_015.0)
        enroll(web)
    calls = {
        "site": lambda: web.put("/api/site", json=PUT_SITE, headers=own),
        "google": lambda: web.put("/api/site/google", json={"gsc_site_url": "sc-domain:shop.ru"}, headers=own),
        "link": lambda: web.post("/api/access-link", json={"domain": "shop.ru"}, headers=own),
        "team": lambda: web.put("/api/projects/team", json={"project_id": str(cid)}, headers=own),
    }
    return cid, calls[act]


@pytest.mark.parametrize("act", ["site", "google", "link", "team", "domain_move"])
def test_journal_of_any_action_does_not_wait_for_the_person(web, db, gw, monkeypatch, act):
    """Любое действие, которое держит клиента и сайт, дописывает журнал со ссылкой на человека."""
    cid, save = saves(web, db, gw, monkeypatch, act)
    user = db.scalar(select(AppUser.id).where(AppUser.yandex_login == "ivan"))
    db.rollback()
    with ThreadPoolExecutor(1) as pool, Session(bind=db.get_bind()) as other:
        other.execute(select(Client.id).where(Client.id == cid).with_for_update())
        other.execute(select(Site.id).where(Site.client_id == cid).with_for_update())
        job = pool.submit(save)
        until_waits(db, job)
        assert not job.done(), job.result().text
        other.add(AuditLog(client_id=cid, actor_user_id=user, actor_role="client", action="test", detail={}))
        other.commit()
        r = job.result(timeout=20)
    assert r.status_code in (200, 201), r.text


def test_setup_and_the_form_write_counters_of_one_person_in_turn(web, db, monkeypatch):
    """Настройка сайта записала счетчик, но еще не закончила: форма другого проекта ждет и увидит, что он занят."""
    cid, _ = staff_site(web, db, monkeypatch)
    user = db.scalar(select(AppUser.id).where(AppUser.yandex_login == "ivan"))
    db.rollback()

    def lock_site(s):
        return s.scalar(select(Site).where(Site.client_id == cid).with_for_update())

    run = SimpleNamespace(factory=session_factory(), client_id=cid, url="https://shop.ru", user_id=user,
                          lock_site=lock_site, deps=SimpleNamespace(collect=lambda *a: None),
                          _owner=lambda: user, _free_in=lambda s, found: found)
    with ThreadPoolExecutor(1) as pool, paused_at(r"^UPDATE site SET") as (reached, go):
        job = pool.submit(site_setup.Pass.attach, run, 345)
        assert reached.wait(15)
        with Session(bind=db.get_bind()) as form:  # так человека берет put_site
            form.execute(text("SET LOCAL lock_timeout = '300ms'"))
            with pytest.raises(OperationalError, match="lock timeout"):
                form.execute(select(AppUser.id).where(AppUser.id == user).with_for_update(key_share=True))
        go.set()
        job.result(timeout=20)
    assert run.counter == 345


@pytest.mark.parametrize("what", ["wordpress", "repo"])
def test_access_saved_without_a_person_and_saving_the_site(web, db, monkeypatch, what):
    """Доступ сохраняют без человека: клиента берем раньше сайта, иначе журнал ждет его, держа сайт (Issue #1514)."""
    cid, own = staff_site(web, db, monkeypatch)
    db.rollback()

    def save():
        with Session(bind=db.get_bind()) as s:
            if what == "wordpress":
                wp_credentials.save(s, cid, None, "https://shop.ru", "u", "p", wp_credentials.CheckResult(None))
            else:
                repo_access._still_owner(s, cid, None)
                repo_access._lock_current(s, cid, 1, "shop.ru")
                repo_access._audit(s, cid, None, "repo.connect")
            s.commit()

    # сохранение сайта держит клиента и вот-вот возьмет сайт
    saved, _ = meet(db, lambda: web.put("/api/site", json=PUT_SITE, headers=own), r"FROM site .*FOR UPDATE$", save)
    assert saved.status_code == 200, saved.text
