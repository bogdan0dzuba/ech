"""Поздние и параллельные попытки подключения WordPress и GitHub (Issue #1206, раунд 14, п. 3, 6, 7, 8).

Второе окно работает, пока внешний сервис отвечает первому: `During` придерживает первую проверку и выполняет в это
время действие второго. Маршруты и PostgreSQL настоящие, сайт клиента и GitHub поддельные."""
import base64
import json
from concurrent.futures import ThreadPoolExecutor
from time import sleep

import pytest
from fake_github import REPO, TOKEN
from helpers import project_cookie
from sqlalchemy import select, text
from test_access_link import cid, issue, phone, staff  # noqa: F401
from test_access_site import WP_HOST, allow, owner, press, queue, state_of  # noqa: F401
from test_github_app import INSTALL, REPO_ID, appenv, back, callback, fake  # noqa: F401
from test_github_app import start as app_start
from test_project_handoff import waiting
from test_repo_routes import body as repo_body
from test_repo_routes import remote  # noqa: F401
from test_wp_authorize import UUID, begin, grant, result_of, wp  # noqa: F401
from test_wp_credentials import PASSWORD, H, owner_with_site, site  # noqa: F401
from test_wp_credentials import connect as wp_connect

from echo_api import github_app as app_gh
from echo_api import publish_connection, repo_access
from echo_api import wp_credentials as wpc
from echo_api.database import session_factory
from echo_api.github_app_routes import REF_PREFIX
from echo_api.models import AppUser, AuditLog, Client, RepoAccess, Site, WpCredential

WP, GH = "/api/connections/wordpress", "/api/repo-access"
OTHER_TOKEN = "github_pat_" + "B2" * 20


class During:
    """Проверка на стороне сервиса: ответы по порядку вызовов, во время первого выполняется act."""

    def __init__(self, act, *answers):
        self.act, self.answers, self.calls = act, list(answers), 0

    def __call__(self, checker, *args):
        self.calls += 1
        answer = self.answers.pop(0) if self.answers else None
        if self.calls == 1:
            self.act()
        return answer


class Service:
    """Одно и то же у двух сервисов: подключить вариант A или B, проверить, отключить, что записано."""

    def __init__(self, web, db, name, monkeypatch):
        self.web, self.db, self.name, self.patch = web, db, name, monkeypatch
        self.url = WP if name == "wp" else GH
        self.model = WpCredential if name == "wp" else RepoAccess

    def ok(self):
        return wpc.CheckResult(None) if self.name == "wp" else repo_access.gh.AccessReport(None, base_branch="main")

    def bad(self):
        return wpc.CheckResult("credentials") if self.name == "wp" else repo_access.gh.AccessReport("token_invalid")

    def later(self):
        return wpc.CheckResult("network") if self.name == "wp" else repo_access.gh.AccessReport("network")

    def during(self, act, *answers):
        cls = wpc.Checker if self.name == "wp" else repo_access.Checker
        hook = During(act, *answers)
        self.patch.setattr(cls, "check", lambda checker, *args: hook(checker, *args))

    def unlimit(self):
        self.db.execute(text("UPDATE %s SET last_check_at = now() - interval '11 seconds'" % self.model.__tablename__))
        self.db.commit()

    def put(self, who):
        self.unlimit()
        if self.name == "wp":
            return wp_connect(self.web, username="echo-" + who)
        return self.web.put(GH, json=repo_body(repo="acme-web/" + who), headers=H)

    def check(self):
        self.unlimit()
        return self.web.post(self.url + "/check", headers=H)

    def off(self):
        r = self.web.delete(self.url, headers=H)
        assert r.status_code == 200, r.text

    def row(self):
        self.db.expire_all()
        return self.db.scalar(select(self.model))

    def saved(self):
        row = self.row()
        return row.status, (row.username or "").removeprefix("echo-") if self.name == "wp" else \
            (row.repo or "").removeprefix("acme-web/")


@pytest.fixture(params=["wp", "gh"])
def svc(request, web, db, gw, site, remote, monkeypatch):  # noqa: F811
    owner_with_site(web)
    s = Service(web, db, request.param, monkeypatch)
    monkeypatch.setattr(wpc.Checker, "revoke", lambda *a: True)
    return s


# ---- ручное подключение ---------------------------------------------------------------------------------------------

def test_disconnect_wins_over_the_connection_started_before(svc):
    """П. 6: отключили, пока проверялась замена: доступ не возвращается, прежний стерт."""
    svc.during(lambda: None, svc.ok())
    assert svc.put("a").status_code == 200
    svc.during(svc.off, svc.ok())
    r = svc.put("b")
    assert (r.status_code, r.json()) == (409, {"error": "superseded"})
    assert svc.saved() == ("revoked", "") and svc.row().reason == "client"
    svc.during(lambda: None, svc.ok())  # новая попытка после отключения проходит
    assert svc.put("b").status_code == 200 and svc.saved() == ("active", "b")


def test_later_of_two_connections_stays(svc):
    """П. 7: первая попытка ответила последней, но сохранена вторая."""
    def second():
        assert svc.put("b").status_code == 200
    svc.during(second, svc.ok(), svc.ok())
    r = svc.put("a")
    assert (r.status_code, r.json()) == (409, {"error": "superseded"}) and svc.saved() == ("active", "b")


def test_later_failed_connection_does_not_cancel_the_first(svc):
    """Вторая попытка не подошла и ничего не сохранила: первая остается годной."""
    def second():
        assert svc.put("b").status_code == 422
    svc.during(second, svc.ok(), svc.bad())
    assert svc.put("a").status_code == 200 and svc.saved() == ("active", "a")


def test_connection_started_later_stays_valid_after_the_first_is_saved(svc):
    """Начали A, начали B, сохранилась A: B начата позже, поэтому тоже сохраняется."""
    begun = []
    module = wpc if svc.name == "wp" else repo_access

    def second():
        with session_factory()() as own:
            begun.append(module.begin_attempt(own, own.scalar(select(svc.model.client_id))))
    svc.during(second, svc.ok())
    assert svc.put("a").status_code == 200
    row = svc.row()
    assert row.changed_seq < begun[0] < row.checked_seq
    if svc.name == "wp":
        svc.during(lambda: None, svc.ok())
        wpc.connect(svc.db, wpc.Checker(), row.client_id, None, row.site_url, "echo-b", PASSWORD, limit=False,
                    attempt=begun[0])
        assert svc.saved() == ("active", "b")
    else:
        assert repo_access.outdated(svc.db, row.client_id, begun[0], "client.example") is None


def test_connections_finished_in_order_both_pass(svc):
    svc.during(lambda: None, svc.ok(), svc.ok())
    assert svc.put("a").status_code == 200 and svc.put("b").status_code == 200 and svc.saved() == ("active", "b")


def test_check_of_the_old_access_does_not_cancel_the_replacement(svc):
    """Пока проверялся новый доступ, в другом окне проверили прежний: замена все равно сохраняется."""
    svc.during(lambda: None, svc.ok())
    assert svc.put("a").status_code == 200
    svc.during(lambda: svc.check(), svc.ok(), svc.bad())
    assert svc.put("b").status_code == 200 and svc.saved() == ("active", "b")


@pytest.mark.parametrize("back_again", [False, True])
def test_connection_started_for_another_site_is_not_saved(svc, back_again):
    """П. 3: адрес сменили, пока проверялся доступ. Вернули прежний адрес: начатое до смены тоже не сохраняется."""
    def move():
        for host in ("www.client.example", "client.example")[:2 if back_again else 1]:
            r = svc.web.put("/api/site", json={"url": host, "engine": "wordpress"}, headers=H)
            assert r.status_code == 200, r.text
    svc.during(move, svc.ok())
    r = svc.put("a")
    assert (r.status_code, r.json()) == (409, {"error": "superseded" if back_again else "site_changed"})
    assert svc.saved() == ("revoked", "")


def test_saving_the_same_address_does_not_cancel_the_connection(svc):
    same = {"url": "client.example", "engine": "static"}
    svc.during(lambda: svc.web.put("/api/site", json=same, headers=H), svc.ok())
    assert svc.put("a").status_code == 200


# ---- повторная проверка ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("first, second, want", [("ok", "bad", "needs_action"), ("bad", "ok", "active")])
def test_result_of_the_later_check_stays(svc, first, second, want):
    """П. 8: пароль тот же, проверок две, первая ответила последней."""
    svc.during(lambda: None, svc.ok())
    assert svc.put("a").status_code == 200
    svc.during(lambda: svc.check(), getattr(svc, first)(), getattr(svc, second)())
    r = svc.check()
    assert r.status_code == 200 and svc.row().status == want
    shown = {"active": ("connected", "no_format"), "needs_action": ("action_required", "needs_action")}
    assert r.json()["status"] in shown[want]
    late = svc.db.scalars(select(AuditLog.detail).where(AuditLog.action.like("%.check")).order_by(AuditLog.id)).all()
    assert ["stale" in d for d in late] == [False, True]


def test_later_check_without_an_answer_does_not_hide_the_refusal(svc):
    """Вторая проверка ничего не узнала (сеть): отказ первой записывается."""
    svc.during(lambda: None, svc.ok())
    assert svc.put("a").status_code == 200
    svc.during(lambda: svc.check(), svc.bad(), svc.later())
    svc.check()
    assert svc.row().status == "needs_action"


def test_late_network_failure_is_not_shown_over_the_fresh_answer(svc):
    if svc.name == "wp":
        pytest.skip("у WordPress временный сбой в ответе не показывается")
    svc.during(lambda: None, svc.ok())
    assert svc.put("a").status_code == 200
    svc.during(lambda: svc.check(), svc.later(), svc.ok())
    assert "problem" not in svc.check().json()


def test_refusal_seen_by_the_server_wins_over_the_check_started_before(svc):
    """Публикатор или настройка получили отказ, пока шла проверка: ее прежнее «работает» отказ не скрывает."""
    svc.during(lambda: None, svc.ok())
    assert svc.put("a").status_code == 200

    def refused():
        row = svc.row()
        if svc.name == "wp":
            assert wpc.mark_lost(svc.db, row.client_id, row.app_password_enc, "credentials")
        else:
            assert repo_access.mark_problem(svc.db, row.client_id, "acme-web/a", "forbidden")
    svc.during(refused, svc.ok())
    svc.check()
    assert svc.row().status == "needs_action"
    svc.during(lambda: None, svc.ok())
    assert svc.put("b").status_code == 200  # а новое подключение отказ прежнего не держит


@pytest.mark.parametrize("off", [True, False])
def test_result_of_the_check_does_not_touch_the_same_repository_connected_again(web, db, fake, off):  # noqa: F811
    """Приложение GitHub: тот же репозиторий подключили заново (после отключения или поверх), пока шла проверка
    прежнего подключения."""
    owner_with_site(web)
    assert back(callback(web, app_start(web))) == {"connected": "github"}
    db.execute(text("UPDATE repo_access SET last_check_at = NULL"))
    db.commit()

    def again():
        assert not off or web.delete(GH, headers=H).status_code == 200
        assert back(callback(web, app_start(web))) == {"connected": "github"}
    ok = repo_access.gh.AccessReport(None, base_branch="main")
    hook = During(again, repo_access.gh.AccessReport("repo_not_found"), ok)
    with pytest.MonkeyPatch.context() as m:
        m.setattr(repo_access.Checker, "check", lambda checker, *a: hook(checker, *a))
        assert web.post(GH + "/check", headers=H).json()["status"] == "no_format"
    db.expire_all()
    assert db.scalar(select(RepoAccess.status)) == "active"


def test_refusal_of_the_check_started_during_the_trip_to_github(web, db, fake):  # noqa: F811
    """Ушли на GitHub подключать заново, в другом окне начали проверку, вернулись с GitHub раньше ее отказа."""
    owner_with_site(web)
    assert back(callback(web, app_start(web))) == {"connected": "github"}
    url = app_start(web, mode="authorize")
    db.execute(text("UPDATE repo_access SET last_check_at = NULL"))
    db.commit()
    ok = repo_access.gh.AccessReport(None, base_branch="main")
    hook = During(lambda: callback(web, url), repo_access.gh.AccessReport("repo_not_found"), ok)
    with pytest.MonkeyPatch.context() as m:
        m.setattr(repo_access.Checker, "check", lambda checker, *a: hook(checker, *a))
        assert web.post(GH + "/check", headers=H).json()["status"] == "no_format"
    assert hook.calls == 2
    db.expire_all()
    assert db.scalar(select(RepoAccess.status)) == "active"
    db.execute(text("UPDATE repo_access SET last_check_at = NULL"))
    db.commit()
    bad = repo_access.gh.AccessReport("repo_not_found")
    with pytest.MonkeyPatch.context() as m:  # проверка, начатая после подключения, записывается
        m.setattr(repo_access.Checker, "check", lambda *a: bad)
        assert web.post(GH + "/check", headers=H).json()["status"] == "needs_action"


@pytest.mark.parametrize("what", ["off", "check", "consent", "merge", "propose", "format", "confirm", "refused",
                                  "handoff"])
def test_no_deadlock_with_saving_the_site(svc, what):
    """PUT /api/site держит человека, затем берет клиента и доступ: у отключения и проверки порядок тот же."""
    if svc.name == "wp" and what not in ("off", "check"):
        pytest.skip("формат и согласие есть только у репозитория")
    svc.during(lambda: None, svc.ok(), svc.ok())
    assert svc.put("a").status_code == 200
    svc.unlimit()
    client_id, user_id = svc.db.scalar(select(svc.model.client_id)), svc.db.scalar(select(AppUser.id))
    fmt = {"generator": "astro", "dir": "src/blog", "file": "{slug}.md", "url": "https://client.example/blog/{slug}/",
           "fields": {"title": "title", "description": "description", "date": "pubDate"}, "date_format": "date",
           "static": {}, "body": "markdown"}
    evidence = {"source": "contract", "url_confirmed": True, "deploy_workflows": ["deploy.yml"]}
    proposal = {"repo": "acme-web/a", "format": fmt, "evidence": evidence, "warnings": []}
    seen = None
    if what == "confirm":
        with session_factory()() as own:
            row = repo_access.store_proposal(own, client_id, user_id, proposal, "client")
            seen = repo_access.proposal_hash(row.format_proposal)
    svc.db.rollback()
    direct = {"consent": lambda db: repo_access.reconfirm_consent(db, client_id, user_id, repo_access.CONSENT_VERSION),
              "merge": lambda db: repo_access.set_auto_merge(db, client_id, user_id, False),
              "propose": lambda db: repo_access.store_proposal(db, client_id, user_id, proposal, "client"),
              "format": lambda db: repo_access.set_format(db, client_id, fmt, user_id),
              "confirm": lambda db: repo_access.confirm_proposal(db, client_id, user_id, seen),
              "refused": lambda db: repo_access.mark_problem(db, client_id, "acme-web/a", "forbidden") or None,
              "handoff": lambda db: publish_connection.set_handoff(db, client_id, user_id, "later")}

    def call():
        if what == "off":
            return svc.web.delete(svc.url, headers=H).status_code
        if what == "check":
            return svc.web.post(svc.url + "/check", headers=H).status_code
        with session_factory()() as own:
            return 200 if direct[what](own) is not None else 0

    with session_factory()() as other, ThreadPoolExecutor(1) as pool:
        other.execute(select(AppUser.id).where(AppUser.id == user_id).with_for_update())
        if what == "refused":  # у публикатора человека нет: первым общим звеном будет клиент
            other.execute(select(Client.id).where(Client.id == client_id).with_for_update())
        pending = pool.submit(call)
        for _ in range(200):
            if waiting(svc.db):
                break
            sleep(0.02)
        assert waiting(svc.db) == 1
        other.execute(select(Client.id).where(Client.id == client_id).with_for_update())
        other.execute(select(Site.id).where(Site.client_id == client_id).with_for_update())
        other.execute(select(svc.model.id).with_for_update())
        other.commit()
        assert pending.result(10) == 200


# ---- возврат с чужого сайта -----------------------------------------------------------------------------------------

def move_site(web, *hosts):
    for host in hosts:
        r = web.put("/api/site", json={"url": host, "engine": "static"}, headers=H)
        assert r.status_code == 200, r.text


def connected(web, db):
    db.expire_all()
    return db.scalar(select(RepoAccess.repo).where(RepoAccess.status == "active"))


def test_github_app_return_after_the_site_changed(web, db, fake):  # noqa: F811
    """П. 3: согласие давали для другого адреса. Код GitHub не меняем, репозиторий не привязываем."""
    owner_with_site(web)
    url = app_start(web)
    move_site(web, "www.client.example")
    assert back(callback(web, url)) == {"connect_error": "site_changed", "provider": "github"}
    assert connected(web, db) is None and fake.token_requests == []
    assert back(callback(web, app_start(web))) == {"connected": "github"}  # новая попытка для нового адреса


@pytest.mark.parametrize("what", ["off", "replaced", "moved_back"])
def test_github_app_return_after_the_access_changed(web, db, fake, what):  # noqa: F811
    owner_with_site(web)
    assert back(callback(web, app_start(web))) == {"connected": "github"}
    url = app_start(web, mode="authorize")
    if what == "moved_back":
        move_site(web, "www.client.example", "client.example")
    else:
        assert web.delete(GH, headers=H).status_code == 200
    if what == "replaced":
        r = web.put(GH, json=repo_body(repo=REPO, token=TOKEN), headers=H)
        assert r.status_code in (200, 422), r.text
    asked = len(fake.token_requests)
    assert back(callback(web, url)) == {"connect_error": "superseded", "provider": "github"}
    assert len(fake.token_requests) == asked  # код GitHub не меняем, если ответ уже не нужен


def test_github_app_change_while_the_code_is_exchanged(web, db, fake, monkeypatch):  # noqa: F811
    """Отключили после первой сверки, пока GitHub отдавал список репозиториев."""
    owner_with_site(web)
    assert back(callback(web, app_start(web))) == {"connected": "github"}
    url, candidates = app_start(web), app_gh.Gateway.candidates

    def slow(gateway, *args):
        assert web.delete(GH, headers=H).status_code == 200
        return candidates(gateway, *args)
    monkeypatch.setattr(app_gh.Gateway, "candidates", slow)
    assert back(callback(web, url))["connect_error"] == "superseded" and connected(web, db) is None


def test_choice_continues_only_an_attempt_that_is_still_valid(web, db, fake):  # noqa: F811
    """Отключили между сверкой и выдачей номера выбору: номера нет."""
    owner_with_site(web)
    assert back(callback(web, app_start(web))) == {"connected": "github"}
    client_id = db.scalar(select(RepoAccess.client_id))
    old = repo_access.begin_attempt(db, client_id)
    assert repo_access.begin_attempt(db, client_id, after=old) > old
    assert web.delete(GH, headers=H).status_code == 200
    assert repo_access.begin_attempt(db, client_id, after=old) == 0


def test_github_app_change_while_github_answers(web, db, fake, monkeypatch):  # noqa: F811
    owner_with_site(web)
    assert back(callback(web, app_start(web))) == {"connected": "github"}
    hook = During(lambda: web.delete(GH, headers=H), repo_access.gh.AccessReport(None, base_branch="main"))
    monkeypatch.setattr(repo_access.Checker, "check", lambda checker, *a: hook(checker, *a))
    assert back(callback(web, app_start(web)))["connect_error"] == "superseded"
    assert connected(web, db) is None


def choose(web, repository_id):
    return web.post(GH + "/github-app/choose", json={"installation_id": INSTALL, "repository_id": repository_id},
                    headers=H)


@pytest.mark.parametrize("what, code", [("off", "superseded"), ("moved", "site_changed"), (None, None)])
def test_choice_from_an_old_list(web, db, fake, monkeypatch, what, code):  # noqa: F811
    owner_with_site(web)
    ok = repo_access.gh.AccessReport(None, base_branch="main")
    monkeypatch.setattr(repo_access.Checker, "check", lambda *a: ok)
    assert back(callback(web, app_start(web))) == {"connected": "github"}
    fake.installs[INSTALL]["repos"].append((7002, "acme-web/other", True))
    assert back(callback(web, app_start(web))) == {"connected": "github", "choose": "1"}
    if what == "off":
        assert web.delete(GH, headers=H).status_code == 200
    elif what == "moved":
        move_site(web, "www.client.example")
    r = choose(web, 7002)
    assert (r.status_code, r.json().get("error")) == ((409, code) if code else (200, None)), r.text
    assert connected(web, db) == (None if code else "acme-web/other")


def test_two_choices_from_one_list(web, db, fake, monkeypatch):  # noqa: F811
    owner_with_site(web)
    fake.installs[INSTALL]["repos"].append((7002, "acme-web/other", True))
    assert back(callback(web, app_start(web)))["choose"] == "1"
    name = project_cookie(web.cookies, "echo_github_choice")
    cookie = web.cookies.get(name)
    ok = repo_access.gh.AccessReport(None, base_branch="main")
    hook = During(lambda: choose(web, 7002), ok, ok)
    monkeypatch.setattr(repo_access.Checker, "check", lambda checker, *a: hook(checker, *a))
    r = choose(web, REPO_ID)
    assert (r.status_code, r.json()) == (409, {"error": "superseded"}) and connected(web, db) == "acme-web/other"
    web.cookies.set(name, cookie, path="/api/repo-access/github-app")
    assert choose(web, REPO_ID).json() == {"error": "superseded"}  # список уже использован


@pytest.mark.parametrize("what", ["off", "replaced"])
def test_wordpress_return_after_the_access_changed(web, db, gw, wp, what):  # noqa: F811
    """Кнопка «Разрешить»: выданный пароль отзываем на сайте, решение второго окна остается."""
    owner_with_site(web)
    assert result_of(grant(web, begin(web))) == "ok"
    db.execute(text("UPDATE wp_credential SET last_check_at = NULL"))
    db.commit()
    state = begin(web)
    db.execute(text("UPDATE wp_credential SET last_check_at = NULL"))
    db.commit()
    assert web.delete(WP, headers=H).status_code == 200
    if what == "replaced":
        assert wp_connect(web, password=PASSWORD).status_code == 200
    wp.deleted.clear()
    assert result_of(grant(web, state)) == "superseded" and wp.deleted == [UUID]
    assert web.get(WP).json()["status"] == ("connected" if what == "replaced" else "revoked")


def test_wordpress_return_by_link_after_staff_disconnected(web, owner, phone, wp, db):  # noqa: F811
    token = issue(web, owner, WP_HOST)
    assert allow(phone, state_of(press(phone, token))) == "ok"
    seen = db.scalar(select(WpCredential))
    assert wpc.mark_lost(db, cid(owner), seen.app_password_enc, "credentials")
    db.execute(text("UPDATE wp_credential SET last_check_at = NULL"))
    db.commit()
    state = state_of(press(phone, token))
    wpc.revoke(db, cid(owner), None)
    wp.deleted.clear()
    assert allow(phone, state) == "superseded" and wp.deleted == [UUID]
    assert web.get(WP, headers=owner).json()["status"] == "revoked"


@pytest.mark.parametrize("path, ref", [(WP + "/callback", "wp|%s|%s|https://client.example"),
                                       (WP + "/callback", "wplink|%s|%s|https://client.example"),
                                       ("/auth/github/callback", "%s%%s|v|%%s|client.example" % REF_PREFIX)])
@pytest.mark.parametrize("number", ["9" * 5000, "9" * 10, "\u0661", "-1", ""])
def test_strange_attempt_number_in_a_forged_state(web, db, fake, path, ref, number):  # noqa: F811
    """Номер попытки читается до проверки подписи: чужая строка дает обычный отказ, а не ошибку сервера."""
    owner_with_site(web)
    client_id = db.scalar(select(Client.id))
    body = json.dumps({"c": ref % (client_id, number)}).encode()
    r = web.get(path, params={"code": "x", "state": base64.urlsafe_b64encode(body).decode().rstrip("=") + ".x"})
    assert r.status_code in (302, 303), r.text
    assert "state_invalid" in r.headers["location"] or "oauth_failed" in r.headers["location"]
