"""Сайт клиента по ссылке сотрудника (решение 1325): WordPress кнопкой плагина, код счетчика и запись домена.

Сайт клиента поддельный, запросов наружу нет. Настоящий WordPress с плагином: test_wp_stand_setup_live.py."""
import json
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from sqlalchemy import event, select, text, update
from test_access_link import H, browser, change, cid, create, issue, phone, seen, staff, status  # noqa: F401
from test_blog import dns  # noqa: F401
from test_site_setup import EMPTY, UIN, begin, codes, go, repo_row, with_counter, world, wp_access  # noqa: F401
from test_wp_authorize import wp  # noqa: F401
from test_wp_credentials import PASSWORD, PLAIN, UUID, row, unlimit

from echo_api import access_site, blog, blog_sweep, service_hold, site_setup
from echo_api import wp_authorize as wa
from echo_api import wp_credentials as wpc
from echo_api.database import session_factory
from echo_api.main import app
from echo_api.models import AuditLog, Client, ClientBlog, Membership, Site, SiteProbe, SiteSetup
from echo_api.publishing.live import site_target

WP_HOST = "client.example"
PAGE = "https://client.example/wp-admin/options-general.php"
WEB = Path(__file__).resolve().parents[2] / "web/src"


class Queue:
    def __init__(self):
        self.jobs = []

    def submit(self, job):
        self.jobs.append(job)


@pytest.fixture(autouse=True)
def queue():
    """Проходы настройки только ставятся в очередь: в сеть тест не выходит."""
    site_setup._queued.clear()
    q = Queue()
    app.dependency_overrides[site_setup.get_runner] = lambda: q
    yield q
    app.dependency_overrides.pop(site_setup.get_runner, None)
    site_setup._queued.clear()


@pytest.fixture
def owner(web, staff, wp, db):  # noqa: F811
    """Проект с сайтом на WordPress, плагин стоит."""
    wp.plugin = True
    headers = create(web, WP_HOST)
    engine(db, headers, "wordpress")
    return headers


def engine(db, headers, value):
    change(db, update(Site).where(Site.client_id == cid(headers)).values(engine=value))


def press(phone, token):  # noqa: F811
    return phone.post("/access-link/site/wordpress", headers=H, json={"token": token})


def state_of(resp):
    assert resp.status_code == 200, resp.text
    url = resp.json()["url"]
    assert url.startswith(PAGE + "?") and resp.json()["host"] == WP_HOST
    query = parse_qs(urlsplit(url).query)
    assert query["page"] == ["echo-ai-connect"] and set(query) == {"page", "echo_state"}
    return query["echo_state"][0]


def allow(who, state, **over):
    args = {"state": state, "site_url": "https://" + WP_HOST, "user_login": "echo-ai", "password": PLAIN, **over}
    resp = who.get(wa.CALLBACK_PATH, params=args)
    assert resp.status_code == 303 and resp.headers["referrer-policy"] == "no-referrer"
    where = urlsplit(resp.headers["location"])
    assert where.path == "/access-link" and PLAIN not in resp.headers["location"]
    return parse_qs(where.query)["site"][0]


# ---- WordPress ------------------------------------------------------------------------------------------------------

def test_allow_button_connects_without_sign_in(web, owner, phone, wp, db, queue):  # noqa: F811
    setup_state(db, owner, needs=[])
    token = issue(web, owner, WP_HOST)
    assert seen(phone, token)["site"]["wordpress"] == {
        "status": "pending", "again": False, "tag": False,
        "upload_url": "https://client.example/wp-admin/plugin-install.php?tab=upload",
        "settings_url": "https://client.example/wp-admin/options-general.php?page=echo-ai-connect"}
    assert status(web, owner)["wordpress"] == "pending"
    assert allow(phone, state_of(press(phone, token))) == "ok"
    saved = row(db)
    assert (saved.client_id, saved.status, saved.username) == (cid(owner), "active", "echo-ai")
    assert seen(phone, token)["site"]["wordpress"]["status"] == "connected"
    assert status(web, owner)["wordpress"] == "connected"
    assert len(queue.jobs) == 1  # настройка продолжается сразу
    assert phone.get("/api/me").status_code == 401  # вход человеку не выдан
    journal = json.dumps([[a.action, a.object_id, a.detail] for a in db.scalars(select(AuditLog))], default=str)
    assert PLAIN not in journal and PASSWORD not in journal and token not in journal and '"by_link": true' in journal


def test_allow_button_settles_the_engine(web, owner, phone, wp, db, queue):  # noqa: F811
    """«Создать сайт» движок не спрашивает: «Разрешить» по ссылке ставит его само, и статьям есть куда выходить."""
    token = issue(web, owner, WP_HOST)
    state = state_of(press(phone, token))
    engine(db, owner, "unknown")
    assert allow(phone, state) == "ok"
    assert db.scalar(select(Site.engine).where(Site.client_id == cid(owner))) == "wordpress"
    assert site_target(db, cid(owner)) == {"ready": True, "kind": "wordpress", "reason": None}


def test_allow_button_lets_the_plugin_take_the_counter(web, owner, phone, wp, db, queue):  # noqa: F811
    """Сотрудник нажал «Запросить доступы» раньше, чем узнали движок: действия «передать плагину» в его согласии нет.
    Его дает человек на своем сайте, второй раз сотрудника не спрашиваем. Без согласия сотрудника ничего не меняем."""
    before = ["counter_create", "webmaster_add"]
    actions = lambda: db.scalar(select(SiteSetup.consent_actions)  # noqa: E731
                                .execution_options(populate_existing=True))
    for active, source, host, want in ((True, "owner", WP_HOST, [*before, "install_wordpress"]),
                                       (True, "link", WP_HOST, before), (True, "owner", "drugoi.example", before),
                                       (False, "owner", WP_HOST, before)):
        setup_state(db, owner, needs=[], consent_actions=before, consent_source=source, host=host,
                    status="active" if active else "off")
        site_setup.allow_plugin(db, cid(owner), None)
        db.commit()
        assert actions() == want, (active, source, host)
    setup_state(db, owner, needs=[{"code": "install_plugin", "connected": False}], consent_actions=before,
                consent_source="owner", host=WP_HOST, status="active")
    asked = lambda: site_setup.view(db, cid(owner))["needs"][0].get("link")  # noqa: E731
    assert asked() is None  # ссылки нет: плагин ставит сотрудник
    token = issue(web, owner, WP_HOST)
    assert asked() is True
    assert allow(phone, state_of(press(phone, token)), rejected="true") != "ok" and actions() == before
    unlimit(db)
    assert allow(phone, state_of(press(phone, token))) == "ok" and actions() == [*before, "install_wordpress"]
    journal = [a for a in db.scalars(select(AuditLog).order_by(AuditLog.id)) if a.action == "site_setup.allow_plugin"]
    assert len(journal) == 2 and journal[-1].detail["by_link"] is True
    assert journal[-1].actor_user_id == row(db).created_by is not None
    assert db.scalar(select(SiteSetup.needs)) == []  # прежняя просьба не висит до следующего прохода


def test_access_and_the_plugin_action_are_saved_together(web, owner, phone, wp, db, monkeypatch):  # noqa: F811
    """Сбой посередине не оставляет доступ без действия: повторное «Разрешить» ответило бы already_connected."""
    before = ["counter_create", "webmaster_add"]
    setup_state(db, owner, needs=[], consent_actions=before, consent_source="owner", host=WP_HOST, status="active")
    token = issue(web, owner, WP_HOST)

    def broken(*args, **kwargs):
        raise RuntimeError("обрыв")

    monkeypatch.setattr(site_setup, "nudge", broken)  # последнее, что делает сохранение перед commit
    assert allow(phone, state_of(press(phone, token))) != "ok"
    db.rollback()
    saved = row(db)
    assert saved is None or saved.status != "active"
    assert db.scalar(select(SiteSetup.consent_actions)) == before


def test_without_the_plugin_or_for_another_engine(web, owner, phone, wp, db):  # noqa: F811
    token = issue(web, owner, WP_HOST)
    wp.plugin = False  # встроенная страница WordPress дала бы доступ самого администратора
    resp = press(phone, token)
    assert (resp.status_code, resp.json()) == (422, {"error": "no_plugin"})
    assert press(phone, token).json() == {"error": "rate_limited"}
    unlimit(db)
    wp.mode = "disabled"
    assert press(phone, token).json() == {"error": "no_authorize"}
    engine(db, owner, "unknown")
    assert seen(phone, token)["site"] is None and status(web, owner)["wordpress"] is None


def test_return_belongs_to_one_browser_and_one_link(web, owner, phone, wp, db):  # noqa: F811
    token = issue(web, owner, WP_HOST)
    state = state_of(press(phone, token))
    for other in (browser(), web):
        assert allow(other, state) == "state_invalid"
    assert allow(phone, state + "x") == "state_invalid"
    assert row(db).status != "active" and wp.requests == []  # чужой возврат на сайт клиента не ходит
    assert allow(phone, state) == "ok"
    assert allow(phone, state) == "state_invalid"  # второй раз тот же возврат не принимается


@pytest.mark.parametrize("how", ["revoked", "author_left", "held", "expired"])
def test_link_closed_while_the_person_was_on_the_site(web, owner, phone, wp, db, how):  # noqa: F811
    """Доступ не сохраняем, а выданный сайтом пароль отзываем."""
    token = issue(web, owner, WP_HOST)
    state = state_of(press(phone, token))
    if how == "revoked":
        assert web.post("/api/access-link/revoke", headers=owner, json={"domain": WP_HOST}).status_code < 300
    elif how == "author_left":
        change(db, text("DELETE FROM membership WHERE client_id = '%s'" % cid(owner)))
    elif how == "held":
        change(db, update(Client).where(Client.id == cid(owner)).values(status="closed"))
        assert service_hold.is_held(db, cid(owner))
    else:
        change(db, text("UPDATE access_invite SET created_at = now() - interval '30 days', "
                        "expires_at = now() - interval '1 minute'"))
    assert allow(phone, state) == "invalid_link"
    assert row(db) is None or row(db).status != "active"
    assert wp.deleted == [UUID]


def test_working_access_is_not_replaced(web, owner, phone, wp, db):  # noqa: F811
    token = issue(web, owner, WP_HOST)
    state = state_of(press(phone, token))
    unlimit(db)
    mine = web.put("/api/connections/wordpress", headers=owner, json={"username": "echo-ai", "app_password": PASSWORD})
    assert mine.status_code == 200, mine.text
    before = row(db).app_password_enc
    assert allow(phone, state) == "already_connected"
    assert row(db).status == "active" and row(db).app_password_enc == before
    assert press(phone, token).json() == {"error": "already_connected"}


def test_site_with_www(web, staff, phone, wp, db):  # noqa: F811
    """Страница сверяет host с адресом перехода: у сайта с www он тоже с www."""
    wp.plugin, wp.endpoint = True, "https://www.client.example/wp-admin/authorize-application.php"
    headers = create(web, "www.client.example")
    engine(db, headers, "wordpress")
    got = press(phone, issue(web, headers, "www.client.example")).json()
    assert got["host"] == urlsplit(got["url"]).hostname == "www.client.example"


def test_cabinet_button_keeps_the_core_page(web, owner, wp):  # noqa: F811
    """Там доступ дает «Автор», а страницу плагина видит только администратор."""
    got = web.post("/api/connections/wordpress/authorize", headers=owner, json={}).json()["authorize_url"]
    assert urlsplit(got).path == wa.AUTHORIZE_FILE


@pytest.mark.parametrize("path", ["wordpress", "check"])
def test_work_stopped_or_author_gone(web, owner, phone, wp, db, monkeypatch, path):  # noqa: F811
    token = issue(web, owner, WP_HOST)

    def ask():
        resp = phone.post("/access-link/site/" + path, headers=H, json={"token": token})
        return resp.status_code, resp.json().get("error")
    with monkeypatch.context() as m:
        m.setattr(service_hold, "is_held", lambda *a: True)
        assert ask() == (409, "service_hold")
        assert access_site.page_state(db, cid(owner)) is None
        db.rollback()
    change(db, text("DELETE FROM membership WHERE client_id = '%s'" % cid(owner)))
    assert ask() == (410, "invalid_link") and wp.root == []


def test_password_of_another_site_is_not_sent_to_ours(web, owner, phone, wp, db):  # noqa: F811
    token = issue(web, owner, WP_HOST)
    state = state_of(press(phone, token))
    web.post("/api/access-link/revoke", headers=owner, json={"domain": WP_HOST})
    assert allow(phone, state, site_url="https://evil.example") == "invalid_link"
    assert wp.requests == []


def test_lost_access_is_offered_again(web, owner, phone, wp, db):  # noqa: F811
    token = issue(web, owner, WP_HOST)
    assert allow(phone, state_of(press(phone, token))) == "ok"
    assert not [c.name for c in phone.cookies.jar if c.name.startswith(wa.LINK_COOKIE)]
    change(db, text("UPDATE wp_credential SET status = 'needs_action'"))
    assert status(web, owner)["wordpress"] == "lost"
    shown = seen(phone, token)["site"]["wordpress"]
    assert (shown["status"], shown["again"]) == ("pending", True)  # ставить плагин заново не просим (№1206)
    unlimit(db)
    assert allow(phone, state_of(press(phone, token))) == "ok"
    assert seen(phone, token)["site"]["wordpress"]["again"] is False


def test_answer_of_another_site_or_refusal(web, owner, phone, wp, db):  # noqa: F811
    token = issue(web, owner, WP_HOST)
    assert allow(phone, state_of(press(phone, token)), site_url="https://evil.example") == "host_mismatch"
    unlimit(db)
    assert allow(phone, state_of(press(phone, token)), rejected="1") == "rejected"
    unlimit(db)
    wp.caps = {"edit_posts": True, "publish_posts": True, "manage_options": True}
    assert allow(phone, state_of(press(phone, token))) not in ("ok", "failed")  # права администратора не берем
    assert row(db) is None or row(db).status != "active"


def test_closed_link_gives_nothing(web, owner, phone, wp):  # noqa: F811
    for path in ("wordpress", "check"):
        resp = phone.post("/access-link/site/" + path, headers=H, json={"token": "x" * 43})
        assert (resp.status_code, resp.json()) == (410, {"error": "invalid_link"})
    assert wp.root == []


# ---- код и запись домена --------------------------------------------------------------------------------------------

def setup_state(db, headers, **values):
    client = cid(headers)
    db.rollback()
    if site_setup.setup_of(db, client) is None:
        user = db.scalar(select(Membership.user_id).where(Membership.client_id == client))
        site_setup.start(db, client, user_id=user, actions=["counter_create"], version=site_setup.CONSENT_VERSION)
    change(db, update(SiteSetup).where(SiteSetup.client_id == client).values(**values))


def test_tilda_gets_the_code_only_when_the_setup_asks_for_it(web, owner, phone, db, queue, monkeypatch):  # noqa: F811
    engine(db, owner, "tilda")
    token = issue(web, owner, WP_HOST)
    code = lambda: (seen(phone, token)["site"] or {}).get("code")  # noqa: E731
    assert code() is None  # настройку не запускали: кода не даем, счетчиков стало бы два
    setup_state(db, owner, needs=[])
    assert code() is None  # Яндекса еще нет
    real = site_setup.view

    def view(*a, **kw):
        return {**real(*a, **kw), "yandex": True}
    monkeypatch.setattr(site_setup, "view", view)
    assert code() == {"status": "preparing"}
    change(db, update(Site).where(Site.client_id == cid(owner)).values(metrika_counter_id=77))
    setup_state(db, owner, needs=[{"code": "install_code"}])
    got = code()
    assert got["status"] == "ready" and "77" in got["text"] and len(got["steps"]) == 4
    setup_state(db, owner, needs=[{"code": "site_closed"}])
    assert code() is None
    # счетчик может стоять внутри тег-менеджера или ждать согласия: второй не предлагаем, но и «готово» не пишем
    for reason, check in (("not_determined", "unseen"), ("unread", "unseen"), ("inactive", "off")):
        setup_state(db, owner, needs=[{"code": "install_code", "reason": reason}])
        assert code() == {"status": "check", "check": check, "counter_id": "77"}
    resp = phone.post("/access-link/site/check", headers=H, json={"token": token})
    assert resp.status_code == 200 and len(queue.jobs) == 1  # «Проверено, посмотреть еще раз» правда проверяет


def test_client_gets_only_what_is_missing(db, world):  # noqa: F811
    """Настоящие проходы: счетчик на главной уже стоит, а кода Вебмастера нет. Это еще не «готово»."""
    client, user = with_counter(db, world, engine="tilda")
    begin(db, client, user)
    go(db, client, world)
    code = lambda: access_site.page_state(db, client)["code"]  # noqa: E731
    both = code()
    assert both["counter"] and "555001" in both["text"] and "yandex-verification" in both["text"]
    world.html_ids = ["555001"]  # вставили только счетчик
    go(db, client, world)
    left = code()
    assert (left["status"], left["counter"], left["replace"]) == ("ready", False, False)
    assert left["text"] == '<meta name="yandex-verification" content="%s" />' % UIN
    world.html_meta = True
    go(db, client, world, 3)
    assert code() == {"status": "done"}


def test_tag_manager_hides_the_counter_but_not_the_tag(db, world, monkeypatch):  # noqa: F811
    """Счетчик может стоять в тег-менеджере, второй не предлагаем. Метатега на сайте точно нет: клиент его видит."""
    client, user = with_counter(db, world, engine="tilda")
    world.tag_manager = True
    begin(db, client, user)
    go(db, client, world)
    got = access_site.page_state(db, client)["code"]
    assert (got["status"], got["counter"]) == ("ready", False)
    assert got["text"] == '<meta name="yandex-verification" content="%s" />' % UIN
    found = site_setup.Pass._found
    with monkeypatch.context() as m:  # страница прочитана не вся: есть ли метатег, неизвестно, вставлять не просим
        m.setattr(site_setup.Pass, "_found", lambda self, block: {} if block == "verification" else found(self, block))
        go(db, client, world)
        assert access_site.page_state(db, client)["code"]["status"] == "check"
    world.html_meta = True
    go(db, client, world, 3)
    assert access_site.page_state(db, client)["code"]["status"] == "check"  # счетчик еще не подтвержден
    world.visits = {555001: 4}
    go(db, client, world, 3)
    assert access_site.page_state(db, client)["code"] == {"status": "done"}


def test_old_verification_tag_has_to_be_replaced(db, world):  # noqa: F811
    client, user = with_counter(db, world, engine="tilda")
    world.html_ids, world.html_meta = ["555001"], "other"
    world.hosts["https:client.example:443"] = "VERIFICATION_FAILED"
    begin(db, client, user)
    go(db, client, world, 2)
    assert codes(db, client) == ["webmaster_other_code"]
    got = access_site.page_state(db, client)["code"]
    assert got["replace"] and not got["counter"] and "ym(" not in got["text"] and UIN in got["text"]


def test_empty_verification_tag_has_to_be_replaced(db, world):  # noqa: F811
    client, user = with_counter(db, world, engine="tilda")
    scan = world.probe
    world.probe = lambda url: {**scan(url), "yandex_tag_empty": True}
    begin(db, client, user)
    go(db, client, world)
    got = access_site.page_state(db, client)["code"]
    assert got["replace"] is True and got["empty"] is True and UIN in got["text"]


def test_check_button_asks_for_a_pass(web, owner, phone, db, queue, monkeypatch):  # noqa: F811
    engine(db, owner, "tilda")
    token = issue(web, owner, WP_HOST)
    setup_state(db, owner, needs=[{"code": "install_code"}])
    change(db, update(Site).where(Site.client_id == cid(owner)).values(metrika_counter_id=77))
    real = site_setup.view
    monkeypatch.setattr(site_setup, "view", lambda *a, **kw: {**real(*a, **kw), "yandex": True})
    resp = phone.post("/access-link/site/check", headers=H, json={"token": token})
    assert resp.status_code == 200 and resp.json()["site"]["code"]["status"] == "ready"
    assert len(queue.jobs) == 1
    assert resp.json()["soon"] is False
    change(db, text("UPDATE site_setup SET checked_at = now()"))
    again = phone.post("/access-link/site/check", headers=H, json={"token": token})  # слишком часто: просто состояние
    assert again.json()["soon"] is True
    assert again.status_code == 200 and again.json()["site"]["code"]["status"] == "ready"


def test_page_waits_for_the_answer_of_the_employee(web, owner, phone, db, monkeypatch):  # noqa: F811
    """Кто дал доступ, подтверждает сотрудник: до этого страница клиента не «готова», а после обновляется сама."""
    engine(db, owner, "tilda")
    token = issue(web, owner, WP_HOST)
    real = site_setup.view
    monkeypatch.setattr(site_setup, "view", lambda *a, **kw: {**real(*a, **kw), "yandex": True})
    setup_state(db, owner, needs=[{"code": "check_account", "link": True}])
    got = seen(phone, token)["site"]
    assert got["review"] is True and got["code"] is None
    setup_state(db, owner, needs=[])
    got = seen(phone, token)["site"]
    assert got["review"] is False and got["code"] == {"status": "preparing"}


def test_page_does_not_promise_when_the_setup_stopped(web, owner, phone, db, monkeypatch):  # noqa: F811
    token = issue(web, owner, WP_HOST)
    setup_state(db, owner, status="expired")
    real = site_setup.view
    monkeypatch.setattr(site_setup, "view", lambda *a, **kw: {**real(*a, **kw), "yandex": True})
    assert seen(phone, token)["site"]["stopped"] is True
    setup_state(db, owner, status="active")
    assert seen(phone, token)["site"]["stopped"] is False


def test_page_waits_while_the_setup_finds_out_itself(web, owner, phone, db, monkeypatch):  # noqa: F811
    """`counter_unknown` настройка разберет сама и может попросить плагин: «Готово» рано, страница обновляется."""
    token = issue(web, owner, WP_HOST)
    real = site_setup.view
    monkeypatch.setattr(site_setup, "view", lambda *a, **kw: {**real(*a, **kw), "yandex": True})
    for needs, want in (([], True), ([{"code": "counter_unknown"}], True), ([{"code": "write_consent"}], False),
                        ([{"code": "add_webmaster"}], True), ([{"code": "site_closed"}], True)):
        setup_state(db, owner, needs=needs)
        assert seen(phone, token)["site"]["checking"] is want
    steps = {"code": True, "webmaster": False, "counter": True, "data": True}
    monkeypatch.setattr(site_setup, "view", lambda *a, **kw: {**real(*a, **kw), "yandex": True, "steps": steps})
    for needs, want in (([], True), ([{"code": "add_webmaster"}], False)):  # счетчик работает: клиенту ждать нечего
        setup_state(db, owner, needs=needs)
        assert seen(phone, token)["site"]["checking"] is want


@pytest.mark.parametrize("need", site_setup.STAFF_NEEDS)
def test_what_the_staff_sorts_out_is_not_shown_to_the_client(db, world, monkeypatch, need):  # noqa: F811
    """Раунд 9: из-за работы сотрудника страница клиента не теряет «готовим код» и «настройка идет»."""
    client, user = with_counter(db, world, engine="tilda")
    begin(db, client, user)
    real, channel = site_setup.view, "tilda"
    monkeypatch.setattr(site_setup, "view", lambda *a: {**real(*a), "needs": [{"code": need}], "channel": channel})
    assert access_site.page_state(db, client)["code"] == {"status": "preparing"}
    channel = "wordpress"
    assert access_site.page_state(db, client)["checking"] is True


def test_plugin_step_is_shown_when_access_is_given(web, owner, phone, wp, db, queue):  # noqa: F811
    """Доступ для статей есть, а счетчик ждет плагина: «Подключено» неправда, шаг администратора виден там же."""
    setup_state(db, owner, needs=[])
    token = issue(web, owner, WP_HOST)
    assert allow(phone, state_of(press(phone, token))) == "ok"
    card = lambda: seen(phone, token)["site"]["wordpress"]  # noqa: E731
    assert card()["status"] == "connected"
    queue.jobs.clear()
    site_setup._queued.clear()  # прошлый проход закончился
    for need in access_site.PLUGIN_NEEDS:
        setup_state(db, owner, needs=[{"code": need, "connected": True}])
        assert card()["status"] == need
        assert card()["settings_url"] == "https://client.example/wp-admin/options-general.php?page=echo-ai-connect"
    resp = phone.post("/access-link/site/check", headers=H, json={"token": token})
    assert resp.status_code == 200 and len(queue.jobs) == 1  # «Сделано, проверить» запускает проход настройки
    assert status(web, owner)["wordpress"] == "connected"  # у сотрудника шаг плагина назван в карточке настройки


@pytest.mark.parametrize("need", access_site.PLUGIN_TROUBLE)
def test_plugin_that_did_not_take_the_counter_is_not_ready(web, owner, phone, wp, db, queue, need):  # noqa: F811
    """Раунд 13, п. 8: доступ есть, а счетчика на сайте нет. «Подключено» это только про статьи."""
    token = issue(web, owner, WP_HOST)
    assert allow(phone, state_of(press(phone, token))) == "ok"
    setup_state(db, owner, needs=[{"code": need}])
    assert seen(phone, token)["site"]["wordpress"]["status"] == need
    queue.jobs.clear()
    site_setup._queued.clear()
    phone.post("/access-link/site/check", headers=H, json={"token": token})
    assert len(queue.jobs) == (need == "code_not_visible")  # очистить кэш может клиент, остальное сотрудник


@pytest.mark.parametrize("channel", ["wordpress", "repo"])
def test_sleeping_counter_is_shown_where_we_install_the_code(db, world, monkeypatch, channel):  # noqa: F811
    """Раунд 13, п. 7: вставка не работает или стоит в тег-менеджере. Кода не даем, но и «готово» не пишем."""
    client, user = with_counter(db, world)
    if channel == "repo":
        world.engine = "static"
        change(db, update(Site).where(Site.client_id == client).values(engine="static"))
        repo_row(db, client, user)
    else:
        world.plugin = dict(EMPTY)
        wp_access(db, client, user, world)
    world.tag_manager = True
    begin(db, client, user)
    go(db, client, world, 3)
    assert codes(db, client) == ["install_code"]
    code = lambda: access_site.page_state(db, client)["code"]  # noqa: E731
    assert code() == {"status": "check", "check": "unseen", "counter_id": "555001"}
    world.visits = {555001: 4}
    go(db, client, world)
    # данные идут, счетчик искать нечего; без плагина метатег Вебмастера ставит сотрудник: называем только его
    want = {"status": "staff", "tag": True} if channel == "repo" else None
    assert (access_site.page_state(db, client) or {}).get("code") == want
    real = site_setup.view
    tag = {"status": "staff", "tag": True}
    for need, verified, want in ((("install_code", "in_template"), False, tag),
                                 (("install_code", "inactive"), False, None),
                                 (("install_code", "in_template"), True, None), (("approve_repo_pr", None), False, tag),
                                 (("approve_repo_pr", None), True, None)):
        steps = {"code": True, "webmaster": verified, "counter": True, "data": True}
        need = {"code": need[0], "reason": need[1]}
        monkeypatch.setattr(site_setup, "view", lambda *a, need=need, steps=steps: {
            **real(*a), "status": "active", "needs": [need], "steps": steps})
        assert (access_site.page_state(db, client) or {}).get("code") == want
    steps = {"code": False, "webmaster": True, "counter": True, "data": False}
    for needs, want in ((("install_code", "inactive"), "check"), (("install_code", "metrika_silent"), "wait"),
                        (("install_code", "pr_closed"), "staff"), (("install_code", None), "staff"),
                        (("code_not_visible", None), "staff" if channel == "repo" else None),
                        (("choose_counter", None), "staff"), (("approve_repo_pr", None), "staff"),
                        (("reconnect_repo", None), "staff"), (("add_webmaster", None), None)):
        need = {"code": needs[0], **({"reason": needs[1]} if needs[1] else {})}
        monkeypatch.setattr(site_setup, "view", lambda *a, need=need: {**real(*a), "status": "active", "needs": [need],
                                                                       "steps": steps})
        assert ((access_site.page_state(db, client) or {}).get("code") or {}).get("status") == want, needs
        if needs[1] == "inactive":
            assert code()["check"] == "off"


def test_working_counter_is_not_blamed_for_the_missing_tag(db, world):  # noqa: F811
    """Счетчик работает, плагин не дает поставить только код подтверждения Яндекса: так и говорим."""
    client, user = with_counter(db, world)
    wp_access(db, client, user, world)
    world.html_ids, world.wp = ["555001"], lambda request: httpx.Response(500)
    begin(db, client, user)
    card = lambda: access_site.page_state(db, client)["wordpress"]  # noqa: E731
    go(db, client, world, 5)
    assert codes(db, client) == ["plugin_blocked"]
    assert (card()["status"], card()["tag"]) == ("plugin_blocked", True)
    assert access_site.page_state(db, client)["code"] is None
    world.html_ids = []
    go(db, client, world, 5)
    assert (card()["status"], card()["tag"]) == ("plugin_blocked", False)


def test_recheck_that_finds_the_access_alive_continues_the_setup(web, owner, phone, wp, db):  # noqa: F811
    token = issue(web, owner, WP_HOST)
    assert allow(phone, state_of(press(phone, token))) == "ok"
    setup_state(db, owner, needs=[{"code": "reconnect_wordpress"}])
    read = row(db)  # «Проверить» прочла доступ, пока он еще работал
    with session_factory()() as other:  # а настройка тем временем его сняла
        assert wpc.mark_lost(other, cid(owner), read.app_password_enc, "credentials")
    change(db, text("UPDATE site_setup SET next_at = now() + interval '1 day'"))
    attempt = wpc.begin_attempt(db, cid(owner))  # номер взят после отказа, сама строка прочитана раньше
    found = wpc.record_check(db, read, read.app_password_enc, wpc.CheckResult(None), None, attempt)
    assert found.status == "active"
    assert db.scalar(text("SELECT next_at <= now() FROM site_setup"))
    assert seen(phone, token)["site"]["wordpress"]["status"] == "reconnect_wordpress"  # до прохода это не «Подключено»


@pytest.mark.parametrize("act, want", [
    (lambda db, read: wpc.record_check(db, read, read.app_password_enc, wpc.CheckResult(None), None, 9),
     ["site", "wp_credential"]),  # проверка может записать движок сайта
    (lambda db, read: wpc.mark_lost(db, read.client_id, read.app_password_enc, "credentials"), ["wp_credential"]),
    (lambda db, read: wpc.revoke(db, read.client_id, None),
     ["site", "wp_credential"])])  # отключение снимает разрешение на старые записи, оно на сайте (#1590)
def test_client_is_locked_before_the_access(web, owner, phone, wp, db, act, want):  # noqa: F811
    """Порядок как в PUT /api/site: иначе «Проверить» или «Отключить» и сохранение сайта блокируют друг друга."""
    token = issue(web, owner, WP_HOST)
    assert allow(phone, state_of(press(phone, token))) == "ok"
    read, seen_sql = row(db), []
    log = lambda conn, cur, sql, *a: seen_sql.append(sql)  # noqa: E731
    event.listen(db.get_bind(), "before_cursor_execute", log)
    try:
        assert act(db, read)
    finally:
        event.remove(db.get_bind(), "before_cursor_execute", log)
    locks = [q for q in seen_sql if " FOR " in q or q.startswith("UPDATE")]
    assert "FROM client" in locks[0] and "FOR KEY SHARE" in locks[0]
    order = ["site" if re.search(r"FROM site\s", q) else "wp_credential" if "wp_credential" in q else q
             for q in locks[1:]]
    assert order[:len(want)] == want


@pytest.mark.parametrize("engine", ["tilda", "wordpress"])
def test_counter_that_waits_for_the_staff_is_not_ready(db, world, monkeypatch, engine):  # noqa: F811
    """Счетчика на сайте нет, решает сотрудник: «Готово» рано. Разрешения Яндекса тоже за ним, если карточка Яндекса
    их у клиента не просит (решение 1424)."""
    client, user = with_counter(db, world, engine=engine)
    begin(db, client, user)
    real, steps = site_setup.view, {"code": False, "webmaster": True, "counter": False, "data": False}
    waits = {"choose_counter": "choose", "create_counter": None, "counter_failed": None, "counter_maybe": "taken",
             "counter_shared": "taken", "foreign_counter": "taken", "counter_in_other_project": "taken",
             "counter_no_access": "no_access", "write_consent": "grant", "grant_counter_write": "grant"}
    for need, why in waits.items():
        want = {"status": "staff", **({"why": why} if why else {})}
        monkeypatch.setattr(site_setup, "view", lambda *a, need=need: {
            **real(*a), "status": "active", "needs": [{"code": need}], "steps": steps})
        assert (access_site.page_state(db, client) or {}).get("code") == want, need


@pytest.mark.parametrize("trouble", ["install_plugin", "allow_plugin", "code_not_visible"])
@pytest.mark.parametrize("need", ["write_consent", "grant_webmaster", "webmaster_limit"])
def test_webmaster_trouble_does_not_take_the_plugin_step_from_the_client(db, world, monkeypatch, trouble, need):  # noqa: F811
    """Счетчик выбран и ждет плагина или кэша, а разрешения нет только на Вебмастер: про счетчик не говорим, что
    дальше все сделает сотрудник."""
    client, user = with_counter(db, world)
    wp_access(db, client, user, world)
    begin(db, client, user)
    real, steps = site_setup.view, {"code": False, "webmaster": False, "counter": True, "data": False}
    monkeypatch.setattr(site_setup, "view", lambda *a: {
        **real(*a), "status": "active", "needs": [{"code": need}, {"code": trouble}], "steps": steps})
    state = access_site.page_state(db, client)
    assert (state["wordpress"]["status"], state["code"], state["checking"]) == (trouble, None, False)


@pytest.mark.parametrize("channel", ["tilda", "bitrix", "other", "static"])
def test_site_we_still_look_at_is_not_ready_where_a_person_puts_the_code(db, world, monkeypatch, channel):  # noqa: F811
    """Причина разберется сама или сайт не открылся: код еще может понадобиться, «Готово» рано (решение 1424)."""
    client, user = with_counter(db, world, engine="tilda")
    begin(db, client, user)
    real = site_setup.view
    for needs, code, want in ((["site_closed"], False, True), (["counter_unknown"], False, True),
                              (["add_webmaster", "site_closed"], False, True), ([], False, False),
                              (["site_closed", "choose_counter"], False, False), (["add_webmaster"], True, False),
                              (["counter_unknown"], True, False), ([], True, False),
                              (["write_consent", "site_closed"], False, True), (["grant_webmaster"], False, True),
                              (["webmaster_limit", "site_closed"], False, True), (["grant_webmaster"], True, False),
                              (["site_no_https"], False, False), (["write_consent", "site_no_https"], False, False)):
        steps = {"code": code, "webmaster": False, "counter": True, "data": code}
        monkeypatch.setattr(site_setup, "view", lambda *a, needs=needs, steps=steps: {
            **real(*a), "status": "active", "needs": [{"code": n} for n in needs], "steps": steps, "channel": channel})
        assert access_site.page_state(db, client)["checking"] is want, needs


@pytest.mark.parametrize("engine", ["tilda", "wordpress", "repo"])
def test_unconfirmed_site_with_a_working_counter_is_not_ready(db, world, monkeypatch, engine):  # noqa: F811
    """Раунд 14, п. 20-22: счетчик работает, а Вебмастер сам не подтвердится. Говорим почему и кто разберется."""
    client, user = with_counter(db, world, engine="tilda")
    begin(db, client, user)
    real, steps = site_setup.view, {"code": True, "webmaster": False, "counter": True, "data": True}
    cases = [({"code": "webmaster_limit"}, "limit"), ({"code": "grant_webmaster"}, "grant"),
             ({"code": "write_consent"}, "grant"), ({"code": "webmaster_other_code"}, "other_code"),
             ({"code": "webmaster_other_code", "empty_tag": True}, None), ({"code": "site_no_https"}, "no_https")]
    for need, why in cases:
        monkeypatch.setattr(site_setup, "view", lambda *a, need=need: {
            **real(*a), "status": "active", "needs": [need], "steps": steps, "channel": engine,
            "values": {"counter_id": "555001", "counter_code": "<script>", "verification_tag": "<meta>"}})
        state = access_site.page_state(db, client)
        if engine == "tilda" and need["code"] == "webmaster_other_code":
            assert state["code"]["status"] == "ready"  # код меняет тот, кто ведет сайт
            continue
        assert state["code"] == {"status": "staff", "tag": True, **({"why": why} if why else {})}
        assert state["checking"] is False
    monkeypatch.setattr(site_setup, "view", lambda *a: {
        **real(*a), "status": "active", "needs": [{"code": "counter_no_access"}],
        "steps": {**steps, "webmaster": True, "data": False}, "channel": engine})
    assert access_site.page_state(db, client)["code"] == {"status": "staff", "why": "no_access"}
    monkeypatch.setattr(site_setup, "view", lambda *a: {
        **real(*a), "status": "active", "needs": [{"code": "webmaster_limit"}], "steps": {**steps, "webmaster": True},
        "channel": engine})
    assert (access_site.page_state(db, client) or {}).get("code") in (None, {"status": "done"})


def test_link_restores_the_access_the_site_refused(web, owner, phone, wp, db):  # noqa: F811
    """Раунд 13, п. 4: настройка узнала, что пароль не принимают, и действующая ссылка предлагает вернуть доступ."""
    token = issue(web, owner, WP_HOST)
    assert allow(phone, state_of(press(phone, token))) == "ok"
    used = row(db).app_password_enc
    assert press(phone, token).status_code == 409
    assert wpc.mark_lost(db, cid(owner), b"other", "credentials") is False  # доступ тем временем заменили
    assert seen(phone, token)["site"]["wordpress"]["status"] == "connected"
    assert wpc.mark_lost(db, cid(owner), used, "credentials") is True
    assert wpc.mark_lost(db, cid(owner), used, "credentials") is False  # второй раз в журнал не пишем
    assert status(web, owner)["wordpress"] == "lost"
    shown = seen(phone, token)["site"]["wordpress"]
    assert (shown["status"], shown["again"]) == ("pending", True)
    unlimit(db)
    assert allow(phone, state_of(press(phone, token))) == "ok"
    assert row(db).status == "active"
    with pytest.raises(ValueError):
        wpc.mark_lost(db, cid(owner), used, "network")


def test_wordpress_in_a_folder_is_offered_at_its_address(web, owner, phone, wp, db):  # noqa: F811
    """Доступ к WordPress в подкаталоге потерян: по ссылке клиента ведем туда же, а не в корень сайта."""
    token = issue(web, owner, WP_HOST)
    assert allow(phone, state_of(press(phone, token))) == "ok"
    change(db, text("UPDATE wp_credential SET status = 'needs_action', site_url = 'https://client.example/shop'"))
    token = issue(web, owner, WP_HOST)
    got = seen(phone, token)["site"]["wordpress"]
    assert got["status"] == "pending"
    assert got["upload_url"] == "https://client.example/shop/wp-admin/plugin-install.php?tab=upload"
    unlimit(db)
    wp.base, wp.endpoint = "/shop", "https://client.example/shop/wp-admin/authorize-application.php"
    url = press(phone, token).json()["url"]
    assert url.startswith("https://client.example/shop/wp-admin/")
    change(db, text("UPDATE wp_credential SET site_url = 'https://other.example/shop'"))  # адрес сайта сменили
    assert seen(phone, token)["site"]["wordpress"]["upload_url"].startswith("https://client.example/wp-admin/")


@pytest.mark.parametrize("path, code", [("/shop", None), ("shop", "bad_path"), ("//evil.example", "bad_path"),
                                        ("/../x", "bad_path"), ("other.ru/shop", "bad_path"),
                                        ("/@evil.example", "bad_path")])
def test_first_access_to_wordpress_in_a_folder(web, owner, phone, wp, db, path, code):  # noqa: F811
    """Прежнего доступа нет: папку называет человек, хост остается наш."""
    token = issue(web, owner, WP_HOST)
    wp.base, wp.endpoint = "/shop", "https://client.example/shop/wp-admin/authorize-application.php"
    resp = phone.post("/access-link/site/wordpress", headers=H, json={"token": token, "path": path})
    if code:
        assert (resp.status_code, resp.json()) == (422, {"error": code})
        return
    assert resp.json()["url"].startswith("https://client.example/shop/wp-admin/options-general.php?")
    state = parse_qs(urlsplit(resp.json()["url"]).query)["echo_state"][0]
    assert allow(phone, state, site_url="https://client.example") == "host_mismatch"  # ответила другая установка
    unlimit(db)
    resp = phone.post("/access-link/site/wordpress", headers=H, json={"token": token, "path": path})
    state = parse_qs(urlsplit(resp.json()["url"]).query)["echo_state"][0]
    assert allow(phone, state, site_url="https://client.example/shop") == "ok"
    assert row(db).site_url == "https://client.example/shop"
    assert seen(phone, token)["site"]["wordpress"]["settings_url"].startswith("https://client.example/shop/wp-admin/")


def test_wordpress_moved_from_a_folder_to_the_root(web, owner, phone, wp, db):  # noqa: F811
    token = issue(web, owner, WP_HOST)
    assert allow(phone, state_of(press(phone, token))) == "ok"
    change(db, text("UPDATE wp_credential SET status = 'needs_action', site_url = 'https://client.example/shop'"))
    token = issue(web, owner, WP_HOST)
    unlimit(db)
    resp = phone.post("/access-link/site/wordpress", headers=H, json={"token": token, "path": "/"})
    assert allow(phone, state_of(resp)) == "ok" and row(db).site_url == "https://client.example"


def test_blog_record_is_shown_and_checked(web, owner, phone, db, dns):  # noqa: F811
    engine(db, owner, "tilda")
    token = issue(web, owner, WP_HOST)
    record = lambda: (seen(phone, token)["site"] or {}).get("dns")  # noqa: E731
    assert record() is None  # блога в кабинете еще не завели
    assert web.put("/api/blog", json={"host": "blog"}, headers=owner).status_code == 200
    got = record()
    found = web.get("/api/blog", headers=owner).json()
    kinds = ["cname"] if found["primary_records"] == "cname" else ["a", "txt"]
    assert (got["status"], got["host"]) == ("pending", "blog.client.example")
    assert [r["value"] for r in got["records"]] == [found["records"][k]["value"] for k in kinds]
    assert "blog" in [r["short"] for r in got["records"]]
    phone.post("/access-link/site/check", headers=H, json={"token": token})
    assert record()["checked"] is True and dns.asked
    change(db, text("UPDATE client_blog SET verified_at = now(), dns_status = 'ok', dns_problems = '[]'"))
    assert record() == {"status": "done", "host": "blog.client.example", "name": "blog.client.example"}
    change(db, update(Site).where(Site.client_id == cid(owner)).values(
        blog_place="path", blog_url="https://client.example/blog"))
    assert record() is None  # статьи выходят в разделе сайта, запись не нужна


def test_blog_is_not_the_place_after_wordpress_access(web, owner, phone, db, dns):  # noqa: F811
    """№1206, замечание 55: доступ WordPress выдан, статьи идут на сайт. Блог местом статей не называем ни клиенту, ни
    сотруднику, но сломанную запись прежнего блога показываем: в нем уже могут быть статьи."""
    engine(db, owner, "tilda")
    token = issue(web, owner, WP_HOST)
    assert web.put("/api/blog", json={"host": "blog"}, headers=owner).status_code == 200
    engine(db, owner, "wordpress")
    record = lambda: (seen(phone, token)["site"] or {}).get("dns")  # noqa: E731
    verified = "UPDATE client_blog SET verified_at = now(), verify_method = 'txt', dns_status = %s, dns_problems = '%s'"
    assert record()["status"] == "pending"
    change(db, text(verified % ("'ok'", "[]")))
    assert record()["status"] == "done" and status(web, owner)["blog"]["status"] == "done"  # доступа еще нет
    assert allow(phone, state_of(press(phone, token))) == "ok"
    assert record() is None and status(web, owner)["blog"] is None
    change(db, text(verified % ("NULL", "[]")))
    assert record() is None
    change(db, text(verified % ("'problem'", '["a_missing"]')))
    assert record()["fix"] and record()["past"] is True and status(web, owner)["blog"]["status"] == "fix"
    change(db, text("UPDATE client_blog SET verified_at = NULL"))
    assert record() is None  # новых записей для ненужного блога не просим
    change(db, text(verified % ("'ok'", "[]")))
    engine(db, owner, "tilda")  # движок сменили, публикатор ждет: обещать блог нельзя
    assert record() is None


@pytest.mark.parametrize("place, waits", [("subdomain", True), (None, False)])
def test_blog_record_when_tilda_is_connected(web, owner, phone, db, dns, place, waits):  # noqa: F811
    """Тильду подключил админ. Спорит с ответом «на поддомене»: статьи не идут никуда, запись блога просим, как раньше,
    и сломанный блог прежним не называем. Спора нет: статьи идут в Тильду, блог им не нужен."""
    engine(db, owner, "tilda")
    token = issue(web, owner, WP_HOST)
    assert web.put("/api/blog", json={"host": "blog"}, headers=owner).status_code == 200
    change(db, text("UPDATE site SET tilda_project_id = '1', blog_url = NULL, blog_place = %s, "
                    "tilda_feed_url = 'https://tilda.cc/projects/feeds/?projectid=1' "
                    "WHERE client_id IN (SELECT client_id FROM client_blog)" % ("'%s'" % place if place else "NULL")))
    record = lambda: (seen(phone, token)["site"] or {}).get("dns")  # noqa: E731
    assert (record() is not None) is waits
    change(db, text("UPDATE client_blog SET verified_at = now(), verify_method = 'txt', dns_status = 'problem', "
                    "dns_problems = '[\"a_missing\"]'"))
    assert record()["past"] is not waits


def test_link_page_is_told_when_the_record_is_missing_for_two_days(web, owner, phone, db, dns):  # noqa: F811
    """Issue #499: подсказку «что проверить» страница клиента показывает по флагу сервера."""
    engine(db, owner, "tilda")
    token = issue(web, owner, WP_HOST)
    assert web.put("/api/blog", json={"host": "blog"}, headers=owner).status_code == 200
    dns.a = []
    phone.post("/access-link/site/check", headers=H, json={"token": token})

    def record():
        return seen(phone, token)["site"]["dns"]

    assert record()["checked"] is True and record()["overdue"] is False
    change(db, text("UPDATE audit_log SET created_at = created_at - interval '49 hours'"))
    assert record()["overdue"] is True


@pytest.mark.parametrize("days", [0, 3, 6])
def test_added_record_is_checked_again_without_the_page(web, owner, phone, db, dns, days):  # noqa: F811
    """Раунд 8, п. 5: страница обещает проверить сама, значит проверки идут и тогда, когда первые двое суток прошли."""
    engine(db, owner, "tilda")
    token = issue(web, owner, WP_HOST)
    assert web.put("/api/blog", json={"host": "blog"}, headers=owner).status_code == 200
    change(db, text("UPDATE audit_log SET created_at = created_at - interval '%d days'" % days))
    change(db, text("UPDATE client_blog SET dns_checked_at = now() - interval '1 minute'"))  # сегодня уже проверяли
    later = lambda minutes: datetime.now(timezone.utc) + timedelta(minutes=minutes)  # noqa: E731
    assert len(blog_sweep.due(db, later(6))) == (days == 0)
    for _ in range(3):
        phone.post("/access-link/site/check", headers=H, json={"token": token})
    asked = text("SELECT count(*) FROM audit_log WHERE action = 'blog_record_added'")
    assert db.scalar(asked) == (days > 0)  # частые нажатия записей не копят
    assert [len(blog_sweep.due(db, later(m))) for m in (1, 6, 2870, 3000)] == [0, 1, 1, 1]
    db.rollback()


@pytest.mark.parametrize("method, problem, kinds", [
    ("txt", "a_missing", ["A"]), ("txt", "a_wrong", ["A"]), ("cname", "a_missing", ["CNAME"]),
    ("cname", "cname_present", ["CNAME"]), ("txt", "aaaa_present", []), ("txt", "caa_blocks", []),
    ("txt", "caa_critical", [])])
def test_confirmed_domain_without_a_working_record_is_not_connected(web, owner, phone, db, dns, method, problem, kinds):  # noqa: F811
    """Раунд 7 #1206, п. 7: владение подтверждено записью TXT, а адрес не ведет к нам."""
    engine(db, owner, "tilda")
    token = issue(web, owner, WP_HOST)
    assert web.put("/api/blog", json={"host": "blog"}, headers=owner).status_code == 200
    change(db, text("UPDATE client_blog SET verified_at = now(), verify_method = '%s', dns_status = 'problem', "
                    "dns_problems = '[\"%s\"]'" % (method, problem)))
    got = seen(phone, token)["site"]["dns"]
    assert (got["status"], got["fix"]) == ("pending", [access_site.DNS_FIX[problem]])
    assert [r["type"] for r in got["records"]] == kinds  # запись TXT второй раз не просим
    before = len(dns.asked)
    phone.post("/access-link/site/check", headers=H, json={"token": token})
    assert len(dns.asked) > before  # повторная проверка осталась


@pytest.mark.parametrize("status, problems", [
    ("problem", '["cname_target_missing"]'), ("problem", '["target_caa_blocks"]'), (None, None)])
def test_confirmed_domain_that_waits_for_us_asks_nothing(web, owner, phone, db, dns, status, problems):  # noqa: F811
    engine(db, owner, "tilda")
    token = issue(web, owner, WP_HOST)
    assert web.put("/api/blog", json={"host": "blog"}, headers=owner).status_code == 200
    db.execute(text("UPDATE client_blog SET verified_at = now(), dns_status = :s, dns_problems = CAST(:p AS jsonb)"),
               {"s": status, "p": problems})
    db.commit()
    wait = {"status": "wait", "host": "blog.client.example", "name": "blog.client.example"}
    assert seen(phone, token)["site"]["dns"] == wait
    phone.post("/access-link/site/check", headers=H, json={"token": token})
    assert dns.asked


def test_every_problem_of_the_address_is_answered():
    known = set(re.findall(r'"(\w+)"', (WEB / "api/types.ts").read_text(encoding="utf-8")
                           .split("export type BlogDnsProblem =", 1)[1].split(";", 1)[0]))
    assert known - set(access_site.DNS_FIX) == {"cname_target_missing", "cname_target_wrong", "target_caa_blocks"}


def test_code_steps_are_the_words_of_the_cabinet():
    source = (WEB / "siteSetup.ts").read_text(encoding="utf-8")
    body = source.split("export function codeSteps", 1)[1].split("\n}", 1)[0]
    cases = re.findall(r'(?:case "(\w+)"|(default)):\s*return (\[.*?\]);', body, re.S)
    shown = {name or "other": tuple(re.findall(r'"((?:[^"\\]|\\.)*)"', items)) for name, _, items in cases}
    for channel, steps in access_site.CODE_STEPS.items():
        assert shown[channel] == steps, channel


# ---------- блог вместе со ссылкой: Тильда на своем домене (Issue #807) ----------


NO_BLOG = {"status": "none", "url": None, "via": None}


def probe(db, headers, host=WP_HOST, blog=NO_BLOG, **over):
    result = {"status": "ok", "url": f"https://{host}/", "engine": "tilda", "blog": blog, **over}
    change(db, text("DELETE FROM site_probe"))
    db.add(SiteProbe(client_id=cid(headers), host=host, result=result))
    db.commit()


@pytest.fixture
def tilda(web, staff, db):  # noqa: F811
    headers = create(web, WP_HOST)
    engine(db, headers, "tilda")
    probe(db, headers)
    return headers


def ask(web, headers, blog=None, host=WP_HOST):
    resp = web.post("/api/access-link", headers=headers, json={"domain": host, **({"blog": blog} if blog else {})})
    assert resp.status_code == 200, resp.text
    return resp.json()


BLOG = "blog." + WP_HOST


def test_blog_for_tilda_starts_with_the_link(web, tilda, phone, db, dns):  # noqa: F811
    assert status(web, tilda)["blog"] == {"status": "offer", "host": BLOG, "name": BLOG}
    got = ask(web, tilda, BLOG)
    assert got["blog"] == {"status": "pending", "host": BLOG, "name": BLOG}
    site = db.scalar(select(Site).where(Site.client_id == cid(tilda)))
    assert (site.blog_place, site.blog_url) == ("subdomain", None)
    assert web.get("/api/blog", headers=tilda).json()["state"] == "unverified"
    record = seen(phone, urlsplit(got["url"]).fragment)["site"]["dns"]
    assert (record["status"], record["host"]) == ("pending", BLOG) and record["records"]
    token = db.scalar(text("SELECT verify_token FROM client_blog"))
    assert ask(web, tilda, BLOG)["blog"]["status"] == "pending"  # новая ссылка записи клиента не меняет
    assert db.scalar(text("SELECT verify_token FROM client_blog")) == token
    change(db, text("UPDATE client_blog SET verified_at = now(), dns_status = 'ok', dns_problems = '[]'"))
    assert status(web, tilda)["blog"]["status"] == "done"


def test_blog_of_a_cyrillic_site_is_named_in_letters(web, staff, db, dns):  # noqa: F811
    host = "xn--80atjc.xn--p1ai"
    headers = create(web, "окна.рф")
    engine(db, headers, "tilda")
    probe(db, headers, host)
    names = {"host": "blog." + host, "name": "blog.окна.рф"}
    assert status(web, headers)["blog"] == {"status": "offer", **names}
    assert ask(web, headers, "blog." + host, host)["blog"] == {"status": "pending", **names}


@pytest.mark.parametrize("problem", sorted(access_site.DNS_FIX))
def test_staff_sees_a_broken_record_as_fix(web, tilda, phone, db, dns, problem):  # noqa: F811
    url = ask(web, tilda, BLOG)["url"]
    change(db, text("UPDATE client_blog SET verified_at = now(), dns_status = 'problem', "
                    "dns_problems = to_jsonb(ARRAY[:p])").bindparams(p=problem))
    assert status(web, tilda)["blog"] == {"status": "fix", "host": BLOG, "name": BLOG}
    assert seen(phone, urlsplit(url).fragment)["site"]["dns"]["fix"] == [access_site.DNS_FIX[problem]]
    # не подтвержден: записи еще ждем, прошлые замечания не важны
    change(db, text("UPDATE client_blog SET verified_at = NULL"))
    assert status(web, tilda)["blog"]["status"] == "pending"


def test_blog_is_added_to_the_issued_link(web, tilda, phone, db, dns):  # noqa: F811
    """№1206: сайт осмотрели, когда ссылка уже у клиента: блог добавляется к ней, новая ссылка не нужна."""
    url = ask(web, tilda)["url"]

    def add(host=BLOG, **headers):
        return web.post("/api/access-link/blog", headers=headers or tilda, json={"domain": WP_HOST, "blog": host})

    other = web.post("/api/access-link/blog", headers=tilda, json={"domain": "other.example", "blog": BLOG})
    assert (other.status_code, other.json()) == (409, {"error": "site_changed"})
    refused = add("news." + WP_HOST)
    assert (refused.status_code, refused.json()) == (409, {"error": "blog_offer_changed"})
    change(db, text("UPDATE site SET blog_place = 'path', blog_url = 'https://x.ru/blog/'"))
    assert add().status_code == 409  # пока карточка была открыта, ответили «в разделе сайта»: ответ не меняем
    assert db.scalar(select(Site.blog_place).where(Site.client_id == cid(tilda))) == "path"
    assert db.scalar(text("SELECT count(*) FROM client_blog")) == 0
    change(db, text("UPDATE site SET blog_place = NULL, blog_url = NULL"))
    got = add()
    assert got.status_code == 200 and got.json()["blog"]["status"] == "pending" and got.json()["active"] is True
    assert seen(phone, urlsplit(url).fragment)["site"]["dns"]["status"] == "pending"
    token = db.scalar(text("SELECT verify_token FROM client_blog"))
    assert add().status_code == 409  # второе нажатие заведенный блог не трогает
    assert db.scalar(text("SELECT verify_token FROM client_blog")) == token


def test_blog_brings_the_counter_consent_only_with_its_words(web, tilda, db, dns, queue):  # noqa: F811
    """Проход 29.12: у кнопок с блогом сказано про счетчик на нем, это и есть согласие. Старая вкладка слов не показала:
    признака нет, действия нет. Действует только поверх согласия, с которым запустили настройку."""
    actions = lambda: db.scalar(select(SiteSetup.consent_actions).where(SiteSetup.client_id == cid(tilda))  # noqa: E731
                                .execution_options(populate_existing=True))
    setup = {"version": site_setup.CONSENT_VERSION, "actions": ["webmaster_add"]}

    def again():
        change(db, text("DELETE FROM client_blog"))
        change(db, text("DELETE FROM site_setup"))
        change(db, text("UPDATE site SET blog_place = NULL"))
        unlimit(db)

    link = lambda **kw: web.post("/api/access-link", headers=tilda, json={"domain": WP_HOST, **kw})  # noqa: E731
    for flag, want in (({"blog_counter": True}, ["webmaster_add", "install_blog"]), ({}, ["webmaster_add"])):
        again()
        assert link(setup=setup, blog=BLOG, **flag).json()["blog"]["status"] == "pending"
        assert actions() == want
        again()
        assert link(setup=setup).status_code == 200
        added = web.post("/api/access-link/blog", headers=tilda, json={"domain": WP_HOST, "blog": BLOG, **flag})
        assert added.status_code == 200 and actions() == want
        again()
        assert link(setup=setup).status_code == 200
        allow = {"allow_counter": True} if flag else {}
        saved = web.put("/api/blog", headers=tilda, json={"host": "blog", "place": "subdomain", **allow})
        assert saved.status_code == 200 and actions() == want
    again()
    assert link(blog=BLOG, blog_counter=True).status_code == 200 and actions() is None  # настройку не запускали
    refused = web.put("/api/blog", headers=tilda, json={"host": "blog", "allow_counter": "yes"})
    assert refused.status_code == 422


def test_confirmed_blog_domain_wakes_the_setup(web, tilda, db, dns, queue):  # noqa: F811
    """Кнопка «Проверить запись» подтвердила домен: настройка идет ближайшим обходом, а не через сутки."""
    setup_state(db, tilda, consent_actions=["webmaster_add"], next_at=None, status="done")
    saved = web.put("/api/blog", headers=tilda, json={"host": "blog", "place": "subdomain", "allow_counter": True})
    record = saved.json()["records"]["txt"]
    status_now = lambda: db.scalar(select(SiteSetup.status).execution_options(populate_existing=True))  # noqa: E731
    assert status_now() == "done"
    dns.txt = [record["value"]]
    assert web.post("/api/blog/check", headers=tilda).json()["ownership"]["verified"] is True
    db.rollback()
    assert status_now() == "active"


def test_blog_waits_for_the_client_row_before_the_site(web, tilda, db, dns, monkeypatch):  # noqa: F811
    """Порядок как у `put_site`: человек, клиент, сайт. Клиент занят: строка сайта свободна, взаимной блокировки нет.
    Работу остановили, пока ждали: блога нет."""
    ask(web, tilda)
    db.rollback()
    db.execute(select(Client.id).where(Client.id == cid(tilda)).with_for_update())
    got = []
    worker = threading.Thread(target=lambda: got.append(
        web.post("/api/access-link/blog", headers=tilda, json={"domain": WP_HOST, "blog": BLOG})))
    worker.start()
    try:
        with session_factory()() as watch:
            for _ in range(100):
                if watch.scalar(text("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                                     "AND wait_event_type = 'Lock'")):
                    break
                watch.rollback()
                time.sleep(0.05)
            else:
                pytest.fail("запрос не дождался строки клиента")
        db.execute(select(Site.id).where(Site.client_id == cid(tilda)).with_for_update(nowait=True))
        monkeypatch.setattr(service_hold, "is_held", lambda *a: True)
    finally:
        db.rollback()
        worker.join(30)
    assert (got[0].status_code, got[0].json()) == (409, {"error": "service_hold"})
    assert db.scalar(text("SELECT count(*) FROM client_blog")) == 0


def test_blog_is_not_added_to_a_revoked_link(web, tilda, db, dns):  # noqa: F811
    ask(web, tilda)
    assert web.post("/api/access-link/revoke", headers=tilda, json={"domain": WP_HOST}).status_code == 200
    assert status(web, tilda)["blog"]["status"] == "offer"
    resp = web.post("/api/access-link/blog", headers=tilda, json={"domain": WP_HOST, "blog": BLOG})
    assert (resp.status_code, resp.json()) == (409, {"error": "blog_offer_changed"})
    assert db.scalar(text("SELECT count(*) FROM client_blog")) == 0


def test_link_without_consent_starts_no_blog(web, tilda, db):  # noqa: F811
    assert ask(web, tilda)["blog"]["status"] == "offer"
    assert db.scalar(text("SELECT count(*) FROM client_blog")) == 0
    # имя не то, что предлагали: ссылка выпущена, блога нет
    got = ask(web, tilda, "blog.other.example")
    assert got["active"] is True and got["blog"]["status"] == "offer"
    assert db.scalar(text("SELECT count(*) FROM client_blog")) == 0
    assert db.scalar(select(Site.blog_place).where(Site.client_id == cid(tilda))) is None


def test_name_confirmed_by_another_project_does_not_break_the_link(web, tilda, db):  # noqa: F811
    other = create(web, "other.example")
    db.add(ClientBlog(client_id=cid(other), host=BLOG, verify_token="t" * 32, enabled=True,
                      verified_at=datetime.now(timezone.utc)))
    db.commit()
    assert status(web, tilda)["blog"] is None  # кнопка, которая всегда отказывает, не нужна
    got = ask(web, tilda, BLOG)
    assert got["active"] is True and got["blog"] is None
    assert db.scalar(select(Site.blog_place).where(Site.client_id == cid(tilda))) is None
    change(db, text("UPDATE client_blog SET verified_at = NULL"))  # чужая заявка без подтверждения имя не держит
    assert status(web, tilda)["blog"]["status"] == "offer"


def test_link_starts_only_the_offered_name(web, tilda, db):  # noqa: F811
    """Другое имя своего же сайта: показывали не его."""
    assert ask(web, tilda, "news." + WP_HOST)["blog"]["status"] == "offer"
    assert db.scalar(text("SELECT count(*) FROM client_blog")) == 0


def test_database_refusal_takes_back_only_the_blog(web, tilda, db, monkeypatch):  # noqa: F811
    """Ограничение базы сработало внутри точки сохранения: ссылка выпущена, следов блога нет."""
    real = blog.save

    def broken(session, *args, **kw):
        real(session, *args, **kw).host = "UPPER." + WP_HOST
        session.flush()

    monkeypatch.setattr(blog, "save", broken)
    assert ask(web, tilda, BLOG)["active"] is True
    assert db.scalar(text("SELECT count(*) FROM client_blog")) == 0
    assert db.scalar(text("SELECT count(*) FROM audit_log WHERE action = 'blog_created'")) == 0
    assert db.scalar(select(Site.blog_place).where(Site.client_id == cid(tilda))) is None


def test_answer_saved_while_the_link_waits_wins(web, tilda, db):  # noqa: F811
    """Ответ «блога нет» пишут одновременно с выпуском ссылки: выпуск ждет строку сайта и видит ответ."""
    db.rollback()
    db.execute(update(Site).where(Site.client_id == cid(tilda)).values(blog_place="none"))
    got = []
    worker = threading.Thread(target=lambda: got.append(ask(web, tilda, BLOG)))
    worker.start()
    try:
        with session_factory()() as watch:
            for _ in range(100):
                if watch.scalar(text("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                                     "AND wait_event_type = 'Lock'")):
                    break
                watch.rollback()
                time.sleep(0.05)
            else:
                pytest.fail("выпуск не дождался строки сайта")
    finally:
        db.commit()
        worker.join(30)
    assert got[0]["active"] is True and got[0]["blog"] is None
    assert db.scalar(text("SELECT count(*) FROM client_blog")) == 0


def test_stopped_client_has_no_blog_line(web, tilda, db):  # noqa: F811
    change(db, update(Client).where(Client.id == cid(tilda)).values(status="closed"))
    assert status(web, tilda)["blog"] is None


def test_blog_starts_together_with_a_new_account(web, tilda, db):  # noqa: F811
    """«Прежнего аккаунта больше нет» и отметка блога в одном нажатии."""
    resp = web.post("/api/access-link", headers=tilda, json={"domain": WP_HOST, "blog": BLOG, "forget": True})
    assert resp.status_code == 200 and resp.json()["blog"]["status"] == "pending"


@pytest.mark.parametrize("case", [
    "wordpress", "bitrix", "place", "disabled", "found", "busy_name", "unchecked", "failed", "no_probe", "other_site",
    "server", "repo"])
def test_blog_is_not_offered(web, tilda, db, monkeypatch, case):  # noqa: F811
    client = cid(tilda)
    if case in ("wordpress", "bitrix"):
        engine(db, tilda, case)
    elif case == "place":
        change(db, update(Site).where(Site.client_id == client).values(blog_place="none"))
    elif case == "disabled":  # блог заводили и выключили: сами снова не заводим
        assert ask(web, tilda, BLOG)["blog"]["status"] == "pending"
        assert web.delete("/api/blog", headers=tilda).status_code == 200
        change(db, update(Site).where(Site.client_id == client).values(blog_place=None))
    elif case == "found":
        probe(db, tilda, blog={"status": "found", "url": f"https://{WP_HOST}/blog", "via": "link"})
    elif case == "busy_name":
        probe(db, tilda, blog={"status": "subdomain_found", "url": f"https://{BLOG}/", "via": "subdomain"})
    elif case == "unchecked":
        probe(db, tilda, blog={"status": "no_data", "url": None, "via": None})
    elif case == "failed":
        probe(db, tilda, status="error")
    elif case == "no_probe":
        change(db, text("DELETE FROM site_probe"))
    elif case == "other_site":
        probe(db, tilda, host="old.example")
    elif case == "server":
        monkeypatch.setenv("ECHO_TILDA_SERVER", "on")
    elif case == "repo":
        monkeypatch.setattr(access_site.repo_access, "state", lambda *a: "active")
    assert status(web, tilda)["blog"] is None
    assert ask(web, tilda, BLOG)["blog"] is None


def test_blog_is_not_offered_on_a_platform_address(web, staff, db):  # noqa: F811
    headers = create(web, "client.tilda.ws")
    engine(db, headers, "tilda")
    probe(db, headers, host="client.tilda.ws")
    assert status(web, headers)["blog"] is None
    assert ask(web, headers, "blog.client.tilda.ws", "client.tilda.ws")["blog"] is None


def test_engine_from_the_probe_is_enough(web, tilda, db):  # noqa: F811
    engine(db, tilda, "unknown")
    assert status(web, tilda)["blog"]["status"] == "offer"
    probe(db, tilda, engine="other")
    assert status(web, tilda)["blog"] is None


def test_two_links_in_two_tabs_both_connect(web, owner, staff, phone, wp, db):  # noqa: F811
    """Issue #478: у каждой ссылки своя cookie, клиент с двумя сайтами подключает оба."""
    second = create(web, "second.example")
    engine(db, second, "wordpress")
    one, two = issue(web, owner, WP_HOST), issue(web, second, "second.example")
    first = state_of(press(phone, one))
    wp.endpoint = "https://second.example/wp-admin/authorize-application.php"
    resp = press(phone, two)
    assert resp.status_code == 200, resp.text
    other = parse_qs(urlsplit(resp.json()["url"]).query)["echo_state"][0]
    assert allow(phone, first) == "ok"
    assert allow(phone, other, site_url="https://second.example") == "ok"
    assert not [c.name for c in phone.cookies.jar if c.name.startswith(wa.LINK_COOKIE)]
