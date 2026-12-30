"""Репозиторий сайта на GitHub по ссылке сотрудника, без входа в кабинет (Issue #1469).

Сотрудник (web) выпускает ссылку, клиент (phone) ставит приложение на поддельном GitHub и возвращается на страницу.
Настоящих репозиториев и запросов наружу нет."""
import base64
import hashlib
import json
import re
import time
from datetime import timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from fake_github import REPO
from helpers import project_cookie
from sqlalchemy import select, text, update
from test_access_link import H, browser, change, cid, create, issue, phone, seen, staff, status  # noqa: F401
from test_github_app import APP_ID, INSTALL, REPO_ID, appenv, fake  # noqa: F401

from echo_api import access_github as ag
from echo_api import access_invites as invites
from echo_api import alerts, client_progress, client_stall, repo_access, repo_suggest, service_hold, site_setup
from echo_api.database import session_factory
from echo_api.main import app
from echo_api.models import AuditLog, Client, Membership, RepoAccess, Site, SiteProbe, now
from echo_api.publishing import repo_link
from echo_api.publishing.github_repo import GitHubClient
from echo_api.publishing.repo_detect import DetectError

SITE = "acme.example"
TS = Path(__file__).resolve().parents[2] / "web/src/repoAccess.ts"
CNAME = {"CNAME": b"acme.example\n"}


class Detector:
    """Изучение репозитория после подключения: сеть и живой сайт здесь не нужны."""

    def __init__(self):
        self.runs, self.body = 0, None

    def run(self, token, repo, site_url, github_done=lambda: None):
        self.runs += 1
        github_done()
        if self.body is None:
            raise DetectError("network")
        return type("S", (), {"to_json": lambda _: dict(self.body)})()


@pytest.fixture(autouse=True)
def team_alerts_silent(monkeypatch):
    """Оповещение команде уходит из отдельного потока и читает базу само, иногда уже во время следующего теста: проверка
    «изучение не держит соединение» считала бы его транзакцию. Сами оповещения проверяет test_repo_notice.py."""
    monkeypatch.setattr(alerts, "send_async", lambda text: None)


@pytest.fixture
def study(web):
    detector = Detector()
    app.dependency_overrides[repo_suggest.get_detector] = lambda: detector
    yield detector
    app.dependency_overrides.pop(repo_suggest.get_detector, None)


@pytest.fixture
def owner(web, staff, fake, study, db):  # noqa: F811
    headers = create(web, SITE)
    engine(db, headers, "static")
    files(fake, CNAME)
    return headers


def engine(db, headers, value):
    change(db, update(Site).where(Site.client_id == cid(headers)).values(engine=value))


def files(fake, new):  # noqa: F811
    for path, data in new.items():
        fake.gh.foreign_file(path, data)


def press(who, token, mode="install", **over):
    return who.post("/access-link/github/start", headers=H, json={
        "token": token, "consent": True, "consent_version": repo_access.LINK_CONSENT_VERSION, "mode": mode, **over})


def go(who, token, mode="install"):
    """Нажать кнопку на странице: state, с которым клиент ушел на GitHub."""
    resp = press(who, token, mode)
    assert resp.status_code == 200, resp.text
    url = urlsplit(resp.json()["url"])
    assert url.scheme == "https" and url.netloc == "github.com"
    assert url.path == ("/apps/echo-ai-clients/installations/new" if mode == "install" else "/login/oauth/authorize")
    return parse_qs(url.query)["state"][0]


def back(who, state=None, **params):
    query = {k: v for k, v in {"code": "good", "state": state, "installation_id": INSTALL, **params}.items()
             if v is not None}
    resp = who.get("/auth/github/callback", params=query)
    assert resp.status_code == 303, resp.text
    assert resp.headers["referrer-policy"] == "no-referrer" and resp.headers["cache-control"] == "no-store"
    where = urlsplit(resp.headers["location"])
    assert where.path == "/access-link" and not where.netloc
    return parse_qs(where.query)["github"][0]


def step(who, token):
    return seen(who, token)["github"]


def row(db, headers):
    db.rollback()
    return db.scalar(select(RepoAccess).where(RepoAccess.client_id == cid(headers))
                     .execution_options(populate_existing=True))


def several(fake, *names):  # noqa: F811
    fake.installs[INSTALL]["repos"] = [(REPO_ID, REPO, True)] + [(7100 + i, n, True) for i, n in enumerate(names)]


# ---- подключение -----------------------------------------------------------------------------------------------------

def test_client_connects_without_sign_in(web, owner, phone, fake, study, db):  # noqa: F811
    token = issue(web, owner, SITE)
    assert step(phone, token) == {"status": "pending", "reason": None, "main": True, "ready": False,
                                  "merge": False, "app": True,
                                  "app_page": "https://github.com/apps/echo-ai-clients"}
    assert status(web, owner)["github"]["status"] == "pending"
    state = go(phone, token)
    assert step(phone, token)["status"] == status(web, owner)["github"]["status"] == "waiting"
    assert back(phone, state) == "ok"
    saved = row(db, owner)
    assert (saved.status, saved.method, saved.repo, saved.repository_id) == ("active", "app", REPO, REPO_ID)
    assert step(phone, token)["status"] == "connected" and step(phone, token)["ready"] is False
    assert phone.get("/api/me").status_code == 401  # вход человеку не выдан
    assert fake.revoked_user == [fake.codes["good"]]  # ключ человека отозван сразу
    assert fake.gh.writes() == []  # в репозиторий ничего не записано
    # согласие дал клиент: сотрудника автором не пишем, секретов в журнале нет
    log = {a.action: a for a in db.scalars(select(AuditLog).where(AuditLog.client_id == cid(owner)))}
    connect, merge = log["repo.connect"], log["repo.auto_merge"]
    assert connect.actor_user_id is None and connect.detail["by_link"] is True
    assert connect.detail["consent_version"] == repo_access.LINK_CONSENT_VERSION
    assert merge.actor_user_id is None and merge.detail["by"] == "link"
    assert token not in json.dumps([a.detail for a in log.values()], default=str)
    # кабинет считает согласие действующим и не просит его заново
    view = web.get("/api/repo-access", headers=owner).json()
    assert view["consent_current"] is True and view["auto_merge"] is True and study.runs == 1
    assert press(phone, token).json() == {"error": "already_connected"}


def test_staff_learns_the_next_step(web, owner, phone, fake, study, db):  # noqa: F811
    """Доступ есть, а вид статей не подтвержден: сотрудник видит репозиторий и кто делает следующий шаг."""
    token = issue(web, owner, SITE)
    assert back(phone, go(phone, token)) == "ok"
    assert status(web, owner)["github"] == {"status": "connected", "reason": None, "main": True, "repo": REPO,
                                            "next": "study"}
    fmt = {"generator": "astro", "dir": "src/content/blog", "file": "{slug}.md",
           "url": "https://%s/blog/{slug}/" % SITE,
           "fields": {"title": "title", "description": "description", "date": "pubDate"}, "body": "markdown"}
    good = {"source": "detect", "url_confirmed": True, "deploy_workflows": ["deploy.yml"]}
    for warnings, want in (([], "confirm"), (["no_deploy_workflow"], "team")):
        repo_access.store_proposal(db, cid(owner), None, {"repo": REPO, "format": fmt, "warnings": warnings,
                                                          "evidence": good}, "system")
        assert status(web, owner)["github"]["next"] == want
    # до подтверждения шаг за командой и попадает в «Ждет решения»
    steps = {s["key"]: s for s in client_progress.build(db, db.get(Client, cid(owner)))["steps"]}
    assert steps["publish_channel"]["who"] == "team" and "Формат статьи" in steps["publish_channel"]["text"]
    repo_access.set_format(db, cid(owner), fmt, None)
    assert status(web, owner)["github"]["next"] is None and step(phone, token)["ready"] is True


def test_study_runs_after_connect_and_keeps_the_proposal(web, owner, phone, fake, study, db):  # noqa: F811
    study.body = {"format": None, "warnings": ["no_format"], "evidence": {}}
    assert back(phone, go(phone, issue(web, owner, SITE))) == "ok"
    assert row(db, owner).format_proposal["confidence"] == "team"
    assert status(web, owner)["github"]["next"] == "team"


def test_study_after_the_choice_holds_no_connection(web, owner, phone, fake, study, db):  # noqa: F811
    several(fake, "acme-web/two")
    token = issue(web, owner, SITE)
    assert back(phone, go(phone, token)) == "choose"
    db.rollback()
    held = []

    def run(*_args, **_kw):
        with session_factory()() as s:
            held.append(s.scalar(text("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                                      "AND state LIKE 'idle in transaction%'")))
        raise DetectError("network")
    study.run = run
    assert choose(phone, token).status_code == 200
    assert held == [0]


def test_study_after_the_return_holds_no_connection(web, owner, phone, fake, study, db):  # noqa: F811
    token = issue(web, owner, SITE)
    state = go(phone, token)
    db.rollback()
    held = []

    def run(*_args, **_kw):
        with session_factory()() as s:
            held.append(s.scalar(text("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                                      "AND state LIKE 'idle in transaction%'")))
        raise DetectError("network")
    study.run = run
    assert back(phone, state) == "ok" and held == [0]


def test_study_leaves_a_confirmed_format(web, owner, phone, fake, study, db):  # noqa: F811
    token = issue(web, owner, SITE)
    assert back(phone, go(phone, token)) == "ok"
    change(db, text("UPDATE repo_access SET format_confirmed_at = now(), format = '{}', format_source = 'admin', "
                    "last_check_at = NULL"))
    drop(db)
    assert back(phone, go(phone, token)) == "ok" and study.runs == 1


def test_waiting_format_reaches_the_team_queue(web, owner, phone, fake, db):  # noqa: F811
    """Критерий 5: формат ждет команду Echo AI, и это видно в «Ждет решения»."""
    assert back(phone, go(phone, issue(web, owner, SITE))) == "ok"
    client_stall.scan(db, now())
    db.commit()
    queue = {q["step"]: q for q in client_stall.queue(db, now()) if q["client_id"] == str(cid(owner))}
    assert queue["publish_channel"]["who"] == "team"
    assert "Подтвердите формат статьи" in queue["publish_channel"]["text"]


def test_unknown_engine_is_learned(web, owner, phone, fake, db):  # noqa: F811
    """Движок не узнали, а репозиторий сам назвал этот сайт: публикатор дальше знает, куда выпускать."""
    engine(db, owner, "unknown")
    probe(db, owner, "ok")
    token = issue(web, owner, SITE)
    assert step(phone, token)["main"] is False
    assert back(phone, go(phone, token)) == "ok"
    assert db.scalar(select(Site.engine).where(Site.client_id == cid(owner))) == "static"


# ---- кому показываем -------------------------------------------------------------------------------------------------

def probe(db, headers, state, found=None):
    change(db, text("DELETE FROM site_probe WHERE client_id = :c").bindparams(c=cid(headers)))
    db.add(SiteProbe(client_id=cid(headers), host=SITE, result={
        "status": state, "engine": found, "url": "https://" + SITE, "checked_at": now().isoformat()}))
    db.commit()


@pytest.mark.parametrize("known,looked,found,want", [
    ("static", None, None, True), ("other", None, None, False), ("wordpress", "ok", None, None),
    ("tilda", "ok", None, None), ("bitrix", "ok", None, None), ("unknown", None, None, None),
    ("unknown", "failed", None, None), ("unknown", "ok", None, False), ("unknown", "ok", "wordpress", None),
    ("unknown", "ok", "tilda", None), ("unknown", "ok", "bitrix", None)])
def test_who_sees_the_step(web, owner, phone, db, known, looked, found, want):  # noqa: F811
    """want: True основной шаг, False необязательный вопрос, None шага нет ни у клиента, ни у сотрудника."""
    engine(db, owner, known)
    if looked:
        probe(db, owner, looked, found)
    token = issue(web, owner, SITE)
    shown, row_ = step(phone, token), status(web, owner)["github"]
    assert (shown and shown["main"]) is want and (row_ and row_["main"]) is want
    assert press(phone, token).status_code == (409 if want is None else 200)


@pytest.mark.parametrize("place,want", [(None, True), ("path", True), ("subdomain", False), ("none", False)])
def test_other_place_for_articles_hides_the_step(web, owner, phone, db, place, want):  # noqa: F811
    change(db, update(Site).where(Site.client_id == cid(owner)).values(
        blog_place=place, blog_url="https://%s/blog" % SITE if place == "path" else None))
    token = issue(web, owner, SITE)
    assert bool(step(phone, token)) is want


def test_no_step_without_the_app_or_while_held(web, owner, phone, monkeypatch):  # noqa: F811
    token = issue(web, owner, SITE)
    state = go(phone, token)
    with monkeypatch.context() as held:
        held.setattr(service_hold, "service_hold", lambda *a, **k: "suspended")
        assert step(phone, token) is None and press(phone, token).json() == {"error": "service_hold"}
        assert back(phone, state) == "service_hold"
    monkeypatch.setenv("ECHO_GH_APP_CLIENT_SECRET", "")
    assert step(phone, token) is None and status(web, owner)["github"] is None


# ---- согласие --------------------------------------------------------------------------------------------------------

def test_consent_is_required_and_current(web, owner, phone, fake, db):  # noqa: F811
    token = issue(web, owner, SITE)
    assert press(phone, token, consent=False).json() == {"error": "consent_required"}
    for old in ("2020-01-01.1", repo_access.APP_CONSENT_VERSION):
        assert press(phone, token, consent_version=old).json() == {"error": "consent_outdated"}
    assert press(phone, token, consent="yes").status_code == 422 and press(phone, token, mode="x").status_code == 422
    assert row(db, owner) is None and step(phone, token)["status"] == "pending"


def test_link_consent_is_the_cabinet_consent():
    """Пункты те же, что в кабинете, кроме второго (сверка, что репозиторий от этого сайта) и шестого (слияние
    выключает сотрудник). Правка любого текста требует новой версии: хеш закреплен."""
    block = TS.read_text(encoding="utf-8").split("// app-consent-text:begin")[1].split("// app-consent-text:end")[0]
    lines = [json.loads(m) for m in re.findall(r'^\s+("(?:[^"\\]|\\.)*"),$', block, re.M)]
    assert len(lines) == len(ag.CONSENT_RISKS) == 12
    assert [i for i, (a, b) in enumerate(zip(lines, ag.CONSENT_RISKS)) if a != b] == [1, 5, 7]
    # каждое место, где ищем адрес сайта, названо; начало пункта то же, что в кабинете
    for name in ("Website", "CNAME", ".echo-ai.json", "package.json", "robots.txt", "карту сайта", "главную страницу"):
        assert name in ag.CONSENT_RISKS[1]
    assert ag.CONSENT_RISKS[1].startswith(lines[1].split(" В основную ветку")[0])
    label = json.loads(re.search(r'APP_CONSENT_LABEL = (".*");', block)[1])
    assert ag.CONSENT_LABEL.startswith(label.split(" Выключить слияние")[0])
    digest = hashlib.sha256("\n".join((*ag.CONSENT_RISKS, ag.CONSENT_LABEL)).encode()).hexdigest()[:16]
    assert (repo_access.LINK_CONSENT_VERSION, digest) == ("2026-12-25.link1", "027e53d05eaa7733")


def test_link_text_does_not_open_the_cabinet_and_back(web, owner, phone, fake, db):  # noqa: F811
    """Согласие со страницы клиента не заменяет текст кабинета и наоборот."""
    cand = repo_access.app_gh.Candidate(INSTALL, REPO_ID, REPO, "acme-web")
    checker = app.dependency_overrides[repo_access.get_checker]()
    for version, valid in ((repo_access.LINK_CONSENT_VERSION, None),
                           (repo_access.APP_CONSENT_VERSION, lambda _: True)):
        with pytest.raises(repo_access.ConnectError) as e:
            repo_access.connect_app(db, checker, cid(owner), None, cand, consent_version=version, link_valid=valid)
        assert e.value.code == "consent_outdated"


# ---- чужая ссылка, чужой браузер, чужой репозиторий ------------------------------------------------------------------

def test_foreign_state_and_browser(web, owner, phone, fake, db):  # noqa: F811
    token = issue(web, owner, SITE)
    state = go(phone, token)
    stranger = browser()
    assert back(stranger, state) == "state_invalid"  # state утек, cookie другого браузера нет
    body, sign = state.split(".")
    assert back(phone, body + "." + ("A" if sign[0] != "A" else "B") + sign[1:]) == "state_invalid"
    assert row(db, owner).status == "revoked" and fake.token_requests == []
    assert back(phone, state) == "ok"
    assert back(phone, state) == "state_invalid"  # второй раз тот же возврат не годится


def test_link_of_another_project_does_not_help(web, owner, phone, fake, db):  # noqa: F811
    """state одной ссылки не подключает репозиторий к сайту другой."""
    token = issue(web, owner, SITE)
    other = create(web, "other-acme.example")
    engine(db, other, "static")
    second = issue(web, other, "other-acme.example")
    state = go(phone, token)
    name = project_cookie(phone.cookies, ag.COOKIE)
    mine = phone.cookies.get(name)
    stranger = browser()
    go(stranger, second)
    theirs = stranger.cookies.get(project_cookie(stranger.cookies, ag.COOKIE))
    phone.cookies.set(name, theirs, domain="api.echo-ai.tech", path="/auth/github")
    assert back(phone, state) == "state_invalid"  # cookie от второй ссылки
    phone.cookies.set(name, mine, domain="api.echo-ai.tech", path="/auth/github")
    assert back(phone, state) == "ok" and row(db, other).status == "revoked"


def test_spoiled_cookie_does_not_break_return_without_state(web, owner, phone, fake, db):  # noqa: F811
    """Время в своей cookie, с которым не справляется система (OSError): страница, а не 500 (#1923)."""
    go(phone, issue(web, owner, SITE))
    name = project_cookie(phone.cookies, ag.COOKIE)
    nonce = phone.cookies.get(name).partition("~")[0]
    spoiled = base64.urlsafe_b64encode(json.dumps({"t": 10**18}).encode()).decode().rstrip("=")
    phone.cookies.set(name, f"{nonce}~{spoiled}.x", domain="api.echo-ai.tech", path="/auth/github")
    resp = phone.get("/auth/github/callback", params={"setup_action": "request"})
    assert resp.status_code == 303 and resp.headers["location"].startswith("/access-link?github=")


@pytest.mark.parametrize("end", ["revoke", "expire", "reissue", "owner"])
def test_ended_link_connects_nothing(web, owner, phone, fake, db, end):  # noqa: F811
    token = issue(web, owner, SITE)
    state = go(phone, token)

    def finish():
        if end == "revoke":
            invites.revoke(db, cid(owner))
        elif end == "expire":
            db.execute(text("UPDATE access_invite SET expires_at = now() - interval '1 minute'"))
        elif end == "reissue":
            issue(web, owner, SITE)
        else:
            db.execute(Membership.__table__.delete().where(Membership.client_id == cid(owner)))
        db.commit()

    finish()
    assert back(phone, state) == "invalid_link"
    assert press(phone, token).status_code == 410 and row(db, owner).status == "revoked"


@pytest.mark.parametrize("end", ["revoke", "hold"])
def test_link_ends_while_github_answers(web, owner, phone, fake, db, monkeypatch, end):  # noqa: F811
    """Ссылку отозвали или работу остановили, пока проверяли репозиторий: доступ не сохраняется."""
    state = go(phone, issue(web, owner, SITE))
    names_site = repo_access.Checker.names_site

    def late(self, *args):
        if end == "revoke":
            invites.revoke(db, cid(owner))
            db.commit()
        else:
            monkeypatch.setattr(service_hold, "service_hold", lambda *a, **k: "suspended")
        return names_site(self, *args)

    monkeypatch.setattr(repo_access.Checker, "names_site", late)
    assert back(phone, state) == "invalid_link"
    assert row(db, owner).status == "revoked"


def test_repository_must_name_the_site(web, owner, phone, fake, db):  # noqa: F811
    """Свой, но от другого сайта репозиторий не подключается: ни сразу, ни из списка. Адрес сайта появился: годится."""
    files(fake, {"CNAME": b"another.example\n"})
    token = issue(web, owner, SITE)
    assert back(phone, go(phone, token)) == "not_this_site"
    assert step(phone, token) == {**step(phone, token), "status": "failed", "reason": "not_this_site"}
    assert status(web, owner)["github"]["reason"] == "not_this_site" and row(db, owner).status == "revoked"
    fake.gh.repo_flags = {"homepage": "https://www.acme.example/"}
    assert back(phone, go(phone, token, "authorize")) == "ok"


def test_foreign_repositories_are_not_offered(web, owner, phone, fake, db):  # noqa: F811
    """Номеру установки из адреса не верим: видно только то, куда этот человек пишет сам."""
    fake.installs[9002] = {"account": "victim", "repos": [(7900, "victim/site", True)], "app_id": int(APP_ID)}
    several(fake)
    fake.installs[INSTALL]["repos"] = [(REPO_ID, REPO, False)]
    token = issue(web, owner, SITE)
    assert back(phone, go(phone, token), installation_id=9002) == "no_repo"
    fake.installs[INSTALL]["repos"] = [(REPO_ID, REPO, True), (7100, "acme-web/two", True)]
    assert back(phone, go(phone, token), installation_id=9002) == "choose"
    got = choose(phone, token, 9002, 7900)
    assert got.status_code == 404 and got.json() == {"error": "no_choice"} and row(db, owner).status == "revoked"


def test_repository_of_another_client_is_taken(web, owner, phone, fake, db):  # noqa: F811
    other = create(web, "other-acme.example")
    db.add(RepoAccess(client_id=cid(other), status="active", method="app", installation_id=INSTALL,
                      repository_id=REPO_ID, repo=REPO, consented_at=now()))
    db.commit()
    assert back(phone, go(phone, issue(web, owner, SITE))) == "repo_taken"
    assert row(db, owner).status == "revoked"


# ---- несколько репозиториев ------------------------------------------------------------------------------------------

def choose(who, token, installation=INSTALL, repository=REPO_ID):
    return who.post("/access-link/github/choose", headers=H, json={
        "token": token, "installation_id": installation, "repository_id": repository})


def listed(who, token):
    return who.post("/access-link/github/choices", headers=H, json={"token": token})


def test_choice_between_repositories(web, owner, phone, fake, db):  # noqa: F811
    several(fake, "acme-web/two")
    token = issue(web, owner, SITE)
    assert back(phone, go(phone, token)) == "choose"
    assert step(phone, token)["status"] == status(web, owner)["github"]["status"] == "choosing"
    got = listed(phone, token).json()
    assert [i["repo"] for i in got["items"]] == [REPO, "acme-web/two"]
    assert got["whole_account"] is got["hidden"] is False
    assert listed(browser(), token).json() == {"error": "no_choice"}  # список только в том браузере, где входили
    fake.gh.foreign_file("CNAME", b"another.example\n")
    wrong = choose(phone, token)
    assert wrong.status_code == 422 and wrong.json() == {"error": "not_this_site"}
    assert step(phone, token) == {**step(phone, token), "status": "choosing", "reason": "not_this_site"}
    files(fake, CNAME)
    assert choose(phone, token).json()["github"]["status"] == "connected"  # список еще годится
    assert row(db, owner).repo == REPO and listed(phone, token).json() == {"error": "no_choice"}


def test_only_the_installation_just_made_is_considered(web, owner, phone, fake, db):  # noqa: F811
    fake.installs[9002] = {"account": "acme-org", "repos": [(7003, "acme-org/site", True)], "app_id": int(APP_ID)}
    fake.visible = [INSTALL, 9002]
    token = issue(web, owner, SITE)
    assert back(phone, go(phone, token), installation_id=None) == "choose"  # не знаем, что ставил: спрашиваем
    assert back(phone, go(phone, token)) == "ok" and row(db, owner).repo == REPO


def test_whole_account_asks_even_for_one(web, owner, phone, fake):  # noqa: F811
    fake.whole.add(INSTALL)
    token = issue(web, owner, SITE)
    assert back(phone, go(phone, token)) == "choose" and listed(phone, token).json()["whole_account"] is True


def test_guarded_repository_is_named_as_hidden(web, owner, phone, fake, db, monkeypatch):  # noqa: F811
    """Репозиторий аккаунта Echo AI в список не попал: говорим об этом, а оставшийся сами не подключаем."""
    several(fake, "acme-web/two")
    fake.installs[INSTALL]["owner_id"] = 90786425
    monkeypatch.setenv("ECHO_GH_GUARDED_REPO_IDS", str(REPO_ID))
    token = issue(web, owner, SITE)
    assert back(phone, go(phone, token)) == "choose" and row(db, owner).status == "revoked"
    got = listed(phone, token).json()
    assert [i["repo"] for i in got["items"]] == [REPO] and got["hidden"] is True


def test_choice_belongs_to_the_link(web, owner, phone, fake, db):  # noqa: F811
    """Новая ссылка на тот же сайт прежний список не принимает: согласие давали по другой."""
    several(fake, "acme-web/two")
    assert back(phone, go(phone, issue(web, owner, SITE))) == "choose"
    token = issue(web, owner, SITE)
    assert choose(phone, token).json() == {"error": "no_choice"} and row(db, owner).status == "revoked"


def test_connection_changed_while_choosing(web, owner, phone, fake, db):  # noqa: F811
    several(fake, "acme-web/two")
    token = issue(web, owner, SITE)
    assert back(phone, go(phone, token)) == "choose"
    change(db, text("UPDATE repo_access SET changed_seq = attempt_seq + 1, attempt_seq = attempt_seq + 1"))
    got = choose(phone, token)
    assert got.status_code == 409 and got.json() == {"error": "superseded"}
    assert row(db, owner).status == "revoked"


def test_change_before_return_offers_no_list(web, owner, phone, fake, db):  # noqa: F811
    several(fake, "acme-web/two")
    token = issue(web, owner, SITE)
    state = go(phone, token)
    change(db, text("UPDATE repo_access SET changed_seq = attempt_seq + 1, attempt_seq = attempt_seq + 1"))
    assert back(phone, state) == "superseded" and fake.token_requests == []
    assert step(phone, token) == {**step(phone, token), "status": "failed", "reason": "superseded"}
    assert listed(phone, token).json() == {"error": "no_choice"}


def test_new_text_during_the_trip_asks_again(web, owner, phone, fake, db, monkeypatch):  # noqa: F811
    """Текст согласия сменился, пока клиент был на GitHub или выбирал: прежнее согласие не годится."""
    several(fake, "acme-web/two")
    token = issue(web, owner, SITE)
    assert back(phone, go(phone, token)) == "choose"
    state = go(phone, token)
    monkeypatch.setattr(repo_access, "LINK_CONSENT_VERSION", "2099-01-01.link9")
    assert choose(phone, token).json() == {"error": "no_choice"}
    assert back(phone, state) == "consent_outdated" and row(db, owner).status == "revoked"


def test_return_works_once_even_with_the_cookie(web, owner, phone, fake, db):  # noqa: F811
    token = issue(web, owner, SITE)
    state = go(phone, token)
    name = project_cookie(phone.cookies, ag.COOKIE)
    kept = phone.cookies.get(name)
    assert back(phone, state, code=None, error="access_denied") == "denied"
    phone.cookies.set(name, kept, domain="api.echo-ai.tech", path="/auth/github")
    assert back(phone, state) == "state_invalid" and row(db, owner).status == "revoked"


def test_engine_named_by_a_person_stays(web, owner, phone, fake, db):  # noqa: F811
    engine(db, owner, "other")
    assert back(phone, go(phone, issue(web, owner, SITE))) == "ok"
    assert db.scalar(select(Site.engine).where(Site.client_id == cid(owner))) == "other"


# ---- отказы, «назад», закрытая вкладка, одобрение --------------------------------------------------------------------

def test_denied_and_again(web, owner, phone, fake, db):  # noqa: F811
    token = issue(web, owner, SITE)
    assert back(phone, go(phone, token), code=None, error="access_denied") == "denied"
    assert step(phone, token) == {**step(phone, token), "status": "failed", "reason": "denied"}
    assert back(phone, go(phone, token)) == "ok"


@pytest.mark.parametrize("with_state", [True, False])
def test_organization_owner_must_approve(web, owner, phone, fake, db, with_state):  # noqa: F811
    """GitHub возвращает заявку и с state, и без него. Одобрили: «Владелец одобрил, продолжить» только подтверждает."""
    token = issue(web, owner, SITE)
    state = go(phone, token)
    assert back(phone, state if with_state else None, code=None, installation_id=None,
                setup_action="request") == "requested"
    assert step(phone, token)["status"] == status(web, owner)["github"]["status"] == "requested"
    assert back(phone, go(phone, token, "authorize"), installation_id=None) == "ok"


def test_without_state_nothing_is_connected(web, owner, phone, fake, db):  # noqa: F811
    """Код без state (чужая страница подставила адрес возврата) доступа не дает, а начатое остается годным."""
    token = issue(web, owner, SITE)
    state = go(phone, token)
    assert back(phone, None, setup_action="update", code=None) == "updated"
    assert step(phone, token)["status"] == "waiting"
    assert back(phone, None) == "installed" and fake.token_requests == []
    assert step(phone, token)["reason"] == "installed"  # поставили, осталось подтвердить вход
    assert back(phone, None, setup_action="install", code=None) == "installed"
    assert back(phone, None, code=None) == "oauth_failed"
    assert back(phone, state) == "ok"


def test_closed_tab_expires(web, owner, phone, db):  # noqa: F811
    token = issue(web, owner, SITE)
    go(phone, token)
    change(db, text("UPDATE access_invite SET repo_at = now() - interval '11 minutes'"))
    assert step(phone, token) == {**step(phone, token), "status": "waiting", "reason": "expired"}
    assert status(web, owner)["github"]["reason"] == "expired"
    go(phone, token)
    assert step(phone, token)["reason"] is None


def test_late_answer_of_an_older_try(web, owner, phone, fake):  # noqa: F811
    """Отказ в прежней вкладке не портит начатую заново попытку."""
    token = issue(web, owner, SITE)
    first, other = go(phone, token), browser()
    go(other, token)
    assert back(phone, first, code=None, error="access_denied") == "denied"
    assert step(phone, token)["status"] == "waiting"


def test_skip_and_change_of_mind(web, owner, phone, fake):  # noqa: F811
    token = issue(web, owner, SITE)
    resp = phone.post("/access-link/github/skip", headers=H, json={"token": token})
    assert resp.json()["github"]["status"] == step(phone, token)["status"] == "skipped"
    assert status(web, owner)["github"]["status"] == "skipped"
    assert back(phone, go(phone, token)) == "ok"
    assert phone.post("/access-link/github/skip", headers=H, json={"token": token}).json() == {
        "error": "already_connected"}


def test_github_trouble_can_be_repeated(web, owner, phone, fake):  # noqa: F811
    token = issue(web, owner, SITE)
    fake.token_status = 502
    assert back(phone, go(phone, token)) == "network"
    fake.token_status = None
    fake.gh.archived = True
    assert back(phone, go(phone, token)) == "archived"
    fake.gh.archived = False
    assert back(phone, go(phone, token), code="bad") == "oauth_failed"
    assert back(phone, go(phone, token)) == "ok"


# ---- что уже подключено ----------------------------------------------------------------------------------------------

def test_working_access_is_never_replaced(web, owner, phone, fake, db):  # noqa: F811
    """Пока клиент был на GitHub, доступ подключили в кабинете: ссылка его не трогает."""
    token = issue(web, owner, SITE)
    state = go(phone, token)
    change(db, update(RepoAccess).where(RepoAccess.client_id == cid(owner)).values(
        status="active", method="app", installation_id=77, repository_id=78, repo="acme-web/mine",
        consented_at=now()))
    assert back(phone, state) == "ok" and row(db, owner).repo == "acme-web/mine"
    checker = app.dependency_overrides[repo_access.get_checker]()
    cand = repo_access.app_gh.Candidate(INSTALL, REPO_ID, REPO, "acme-web")
    with pytest.raises(repo_access.ConnectError) as e:
        repo_access.connect_app(db, checker, cid(owner), None, cand, link_valid=lambda _: True,
                                consent_version=repo_access.LINK_CONSENT_VERSION)
    assert e.value.code == "already_connected" and row(db, owner).repo == "acme-web/mine"


def test_lost_access_returns_and_merge_choice_stays(web, owner, phone, fake, db):  # noqa: F811
    token = issue(web, owner, SITE)
    assert back(phone, go(phone, token)) == "ok"
    repo_access.set_auto_merge(db, cid(owner), None, False)
    change(db, update(RepoAccess).values(status="needs_action", reason="app_removed"))
    assert step(phone, token) == {**step(phone, token), "status": "lost", "reason": "app_removed"}
    assert status(web, owner)["github"]["status"] == "lost"
    assert back(phone, go(phone, token)) == "ok"
    assert repo_access.auto_merge_on(row(db, owner)) is False  # выключенное слияние новой ссылкой не включается


def test_lost_access_is_not_hidden_by_an_old_mark(web, owner, phone, fake, db):  # noqa: F811
    """Клиент пропустил, репозиторий подключили в кабинете, доступ пропал: это «пропал», а не «пропустил»."""
    token = issue(web, owner, SITE)
    phone.post("/access-link/github/skip", headers=H, json={"token": token})
    change(db, update(RepoAccess).where(RepoAccess.client_id == cid(owner)).values(
        status="needs_action", reason="app_removed", method="app", installation_id=77, repository_id=78,
        repo="acme-web/mine", consented_at=now()))
    if row(db, owner) is None:
        db.add(RepoAccess(client_id=cid(owner), status="needs_action", reason="app_removed", method="app",
                          installation_id=77, repository_id=78, repo="acme-web/mine", consented_at=now()))
        db.commit()
    assert step(phone, token)["status"] == status(web, owner)["github"]["status"] == "lost"
    phone.post("/access-link/github/skip", headers=H, json={"token": token})  # пропустил уже после пропажи
    assert step(phone, token)["status"] == "skipped"
    go(phone, token)  # начал, не закончил, ссылка кончилась: доступ по-прежнему пропал
    invites.revoke(db, cid(owner))
    db.commit()
    assert status(web, owner)["github"] == {**status(web, owner)["github"], "status": "lost", "reason": "app_removed"}


def drop(db):  # noqa: F811
    change(db, update(RepoAccess).values(status="needs_action", reason="app_removed"))


@pytest.mark.parametrize("end", [{"error": "access_denied"}, {"setup_action": "request"}])
@pytest.mark.parametrize("when", ["works", "lost"])
def test_other_browser_ends_after_the_connection(web, owner, phone, fake, db, end, when):  # noqa: F811
    """Ссылку открыли двое, первый подключил, второй отказался или отправил заявку. Доступ пропал: видно именно это."""
    token, other = issue(web, owner, SITE), browser()
    first, second = go(phone, token), go(other, token)
    assert back(phone, first) == "ok"
    if when == "lost":
        drop(db)
    assert back(other, second, code=None, **end) in ("denied", "requested")
    drop(db)
    assert step(phone, token) == {**step(phone, token), "status": "lost", "reason": "app_removed"}
    assert status(web, owner)["github"]["status"] == "lost"
    assert back(phone, go(phone, token), code=None, error="access_denied") == "denied"  # начали уже после пропажи
    assert step(phone, token)["reason"] == status(web, owner)["github"]["reason"] == "denied"


def test_try_started_while_another_connects_leaves_no_mark(web, owner, phone, fake, db, monkeypatch):  # noqa: F811
    token = issue(web, owner, SITE)
    state, begin = go(phone, token), repo_access.begin_attempt

    def late(*args, **kw):
        monkeypatch.setattr(repo_access, "begin_attempt", begin)
        assert back(phone, state) == "ok"
        return begin(*args, **kw)
    monkeypatch.setattr(repo_access, "begin_attempt", late)
    other = browser()
    second = go(other, token)
    assert back(other, second, code=None, error="access_denied") == "denied"
    drop(db)
    assert step(phone, token)["status"] == "lost"


def test_two_presses_on_the_list_leave_no_mark(web, owner, phone, fake, db, monkeypatch):  # noqa: F811
    several(fake, "acme-web/two")
    token = issue(web, owner, SITE)
    assert back(phone, go(phone, token)) == "choose"
    connect, codes = repo_access.connect_app, []

    def both(*args, **kw):
        monkeypatch.setattr(repo_access, "connect_app", connect)
        codes.append(choose(phone, token).status_code)
        return connect(*args, **kw)
    monkeypatch.setattr(repo_access, "connect_app", both)
    kept = phone.cookies.get(project_cookie(phone.cookies, ag.CHOICE_COOKIE))
    assert kept and choose(phone, token).status_code == 409 and codes == [200]
    drop(db)
    assert step(phone, token)["status"] == status(web, owner)["github"]["status"] == "lost"


def test_page_says_who_publishes(web, owner, phone, fake, db):  # noqa: F811
    token = issue(web, owner, SITE)
    assert back(phone, go(phone, token)) == "ok"
    assert (step(phone, token)["merge"], step(phone, token)["app"]) == (True, True)
    repo_access.set_auto_merge(db, cid(owner), None, False)
    assert step(phone, token)["merge"] is False


def test_two_clients_take_one_repository_at_once(web, owner, phone, fake, db, monkeypatch):  # noqa: F811
    """Другой клиент подключил тот же репозиторий между нашей проверкой и записью: понятный отказ, а не сбой."""
    other = cid(create(web, "other-acme.example"))
    token = issue(web, owner, SITE)
    saved = repo_access.attempts.saved

    def late(row_, attempt):
        with repo_suggest.session_factory()() as second:
            second.add(RepoAccess(client_id=other, status="active", method="app", installation_id=INSTALL,
                                  repository_id=REPO_ID, repo=REPO, consented_at=now()))
            second.commit()
        saved(row_, attempt)

    state = go(phone, token)
    monkeypatch.setattr(repo_access.attempts, "saved", late)
    assert back(phone, state) == "repo_taken" and row(db, owner).status == "revoked"
    assert step(phone, token)["reason"] == "repo_taken"


def test_disconnected_in_the_cabinet_stays_off(web, owner, phone, fake, db):  # noqa: F811
    token = issue(web, owner, SITE)
    assert back(phone, go(phone, token)) == "ok"
    repo_access.set_auto_merge(db, cid(owner), None, False)
    assert web.delete("/api/repo-access", headers=owner).status_code == 200
    assert step(phone, token)["status"] == status(web, owner)["github"]["status"] == "off"
    assert press(phone, token).json() == {"error": "disconnected"}
    again = issue(web, owner, SITE)
    assert step(phone, again)["status"] == "pending"  # новая ссылка просит заново
    assert back(phone, go(phone, again)) == "ok"
    assert step(phone, again)["merge"] is True  # новое согласие включает слияние, об этом сказано в шестом пункте


def test_status_without_a_link(web, owner, phone, fake, db):  # noqa: F811
    assert status(web, owner)["github"]["status"] == "missing"
    token = issue(web, owner, SITE)
    go(phone, token)
    invites.revoke(db, cid(owner))
    db.commit()
    assert status(web, owner)["github"]["status"] == "missing"


def test_cabinet_flow_is_untouched(web, owner, phone, fake, db):  # noqa: F811
    """Подключение из кабинета в том же браузере идет своей дорогой, даже если рядом открыта ссылка клиента."""
    files(fake, {"CNAME": b"another.example\n"})  # кабинету адрес в репозитории не нужен: подключает владелец проекта
    go(web, issue(web, owner, SITE))

    def start():
        return web.post("/api/repo-access/github-app/start", headers=owner, json={
            "consent": True, "consent_version": repo_access.APP_CONSENT_VERSION, "mode": "install"})
    start()
    resp = web.get("/auth/github/callback", params={"setup_action": "request"})  # без state: начатое в кабинете важнее
    assert resp.status_code == 302 and "app.echo-ai.tech" in resp.headers["location"]
    r = start()
    state = parse_qs(urlsplit(r.json()["url"]).query)["state"][0]
    resp = web.get("/auth/github/callback", params={"code": "good", "state": state})
    assert resp.status_code == 302 and "connected=github" in resp.headers["location"]
    detail = db.scalar(select(AuditLog.detail).where(AuditLog.action == "repo.connect"))
    assert "by_link" not in detail and detail["consent_version"] == repo_access.APP_CONSENT_VERSION
    resp = web.get("/auth/github/callback", params={"setup_action": "request"})
    assert resp.headers["location"] == "/access-link?github=requested"  # cookie кабинета погашена, осталась ссылка


# ---- репозиторий называет сайт ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("path,data,want", [
    ("CNAME", "www.acme.example\n", True), ("public/CNAME", "acme.example", True), ("CNAME", "x.acme.example", False),
    ("CNAME", "acme.example.evil.test", False),
    (".echo-ai.json", '{"url": "https://acme.example/blog/{slug}/"}', True),
    ("astro.config.mjs", "export default defineConfig({ site: 'https://acme.example' })", True),
    ("apps/web/astro.config.ts", 'site: "https://www.acme.example/",', True),
    ("node_modules/x/astro.config.mjs", "site: 'https://acme.example'", False),
    ("a/b/c/d/astro.config.mjs", "site: 'https://acme.example'", False),
    ("hugo.toml", 'baseURL = "https://acme.example/"', True), ("_config.yml", "url: https://acme.example\n", True),
    ("next-sitemap.config.js", "siteUrl: process.env.SITE_URL || 'https://acme.example',", True),
    ("app/layout.tsx", "metadataBase: new URL('https://acme.example'),", True),
    ("next.config.js", "images: { domains: ['acme.example'] }", False),
    ("nuxt.config.ts", "proxy: { target: 'https://acme.example' }", False),
    ("nuxt.config.ts", "baseURL: 'https://acme.example/api'", False),
    ("astro.config.mjs", "site: 'https://acme.example.evil.test'", False),
    ("astro.config.mjs", "website: 'https://acme.example'", False),
    ("package.json", '{"homepage": "https://acme.example"}', True),
    ("package.json", '{"author": {"url": "https://acme.example"}}', False), ("package.json", "[1]", False),
    ("public/robots.txt", "User-agent: *\nSitemap: https://acme.example/sitemap.xml\n", True),
    ("robots.txt", "Host: acme.example\n", True),
    ("sitemap.xml", "<urlset><url><loc>https://acme.example/a/</loc></url></urlset>", True),
    ("index.html", '<link rel="canonical" href="https://acme.example/">', True),
    ("index.html", '<meta property="og:url" content="https://acme.example/">', True),
    ("index.html", '<a href="https://acme.example/">наш клиент</a>', False),
    ("README.md", "https://acme.example", False),
    # портфолио разработчика, список клиентов, ссылка «поделиться»: это не адрес сайта
    ("index.html", '<link rel="canonical" href="https://studio.example/"><script>w={url:"https://acme.example"}',
     False),
    ("index.html", '<script>const works = [{url: "https://acme.example"}]</script>', False),
    ("index.html", '<link rel="canonical" href="https://studio.example/">\n<meta property="og:url" '
                   'content="https://acme.example/">', False),
    ("astro.config.mjs", "site: 'https://studio.example', clients: [{url: 'https://acme.example'}]", False),
    ("astro.config.mjs", "clients: [{site: 'https://acme.example'}], site: 'https://studio.example'", False),
    ("astro.config.mjs", "share: 'https://t.example/?url=https://acme.example'", False),
    ("astro.config.mjs", "site: 'https://acme.example', clients: [{url: 'https://other.example'}]", True),
    ("docusaurus.config.js", "url: 'https://acme.example',", True),
    ("package.json", "[" * 100_000, False), ("package.json", '{"homepage": 5}', False)])
def test_repository_names_the_site(fake, path, data, want):  # noqa: F811
    files(fake, {path: data.encode()})
    client = GitHubClient("github_pat_" + "A" * 60, REPO, transport=fake.gh.transport())
    assert repo_link.names_site(client, SITE) is want


@pytest.mark.parametrize("path,data", [
    ("robots.txt", "\n" * 250_000), ("robots.txt", " " * 250_000), ("robots.txt", "sitemap " * 30_000),
    ("index.html", "<link rel=canonical " * 12_000), ("index.html", "<link rel=canonical" + " rel=canonical" * 17_000),
    ("index.html", "<meta " + "x" * 250_000), ("astro.config.mjs", "site" * 60_000),
    ("astro.config.mjs", "url: " * 50_000), ("astro.config.mjs", "site" + " " * 250_000),
    ("astro.config.mjs", "url:https://" * 20_000),
    ("astro.config.mjs", "url:" + "https://a" * 27_000), ("sitemap.xml", "<loc>" * 50_000),
    ("index.html", "<meta " * 40_000),
    ("astro.config.mjs", " /*" * 80_000), ("astro.config.mjs", " /**/" * 50_000), ("astro.config.mjs", "/" * 250_000),
    ("astro.config.mjs", " #" * 120_000), ("index.html", "<!--" * 60_000), ("sitemap.xml", "<!---->" * 35_000),
    ("sitemap.xml", "<loc>" + " " * 250_000), ("CNAME", "\n" * 250_000)])
def test_hostile_files_are_read_fast(path, data):
    """Файл пишет чужой человек, а разбор держит весь процесс: время не растет быстрее длины."""
    kind = repo_link._files([path])[0][0]  # noqa: SLF001
    began = time.process_time()
    repo_link._named(kind, data)  # noqa: SLF001
    assert time.process_time() - began < 0.5


DEV = {"CNAME": "dev.example"}
WORK = {"works/acme/index.html": '<link rel="canonical" href="https://acme.example/">'}


@pytest.mark.parametrize("tree,page,want", [
    # репозиторий разработчика с копией нашего сайта: корень или Website называют другой сайт
    ({**DEV, **WORK}, None, False), ({**DEV, "works/acme/CNAME": "acme.example"}, None, False),
    ({"package.json": '{"homepage": "https://dev.example"}', "works/acme/CNAME": "acme.example"}, None, False),
    (WORK, "https://dev.example", False),
    ({"public/CNAME": "dev.example", "public/works/acme/CNAME": SITE}, None, False),
    ({**WORK, "works/beta/index.html": '<link rel="canonical" href="https://beta.example/">'}, None, False),
    # настоящий сайт: в Website и homepage остались адрес кода, хостинга, старый адрес или заготовка
    ({"app/layout.tsx": "metadataBase: new URL('https://acme.example')"}, "https://acme-web.vercel.app", True),
    ({"package.json": '{"homepage": "https://github.com/acme/web#readme"}', "public/CNAME": SITE}, None, True),
    ({"package.json": '{"homepage": "."}', "public/CNAME": SITE}, "сайт", True),
    ({"astro.config.mjs": "site: 'https://example.com'", "public/robots.txt": "Host: acme.example"}, None, True),
    ({"CNAME": "dev.example", "robots.txt": "Host: acme.example"}, None, True),
    ({"CNAME": SITE}, "https://dev.example", True), ({"public/CNAME": SITE}, "https://dev.example", False),
    # общий репозиторий: рядом лежат сайты одного домена, но не разных
    ({"apps/web/CNAME": SITE, "apps/docs/CNAME": "docs.acme.example"}, None, True),
    ({"docs/CNAME": "docs.acme.example", "apps/web/CNAME": SITE}, None, True),
    ({"apps/web/CNAME": SITE, "apps/two/CNAME": "beta.example"}, None, False),
    ({"docs/CNAME": "docs.acme.example"}, None, False),
    # адрес в комментарии
    ({"astro.config.mjs": "export default {\n  // site: 'https://acme.example',\n}"}, None, False),
    ({"astro.config.mjs": "/* site: 'https://acme.example' */ export default {}"}, None, False),
    ({"_config.yml": "# url: https://acme.example\ntitle: x"}, None, False),
    ({"index.html": '<html><!-- <link rel="canonical" href="https://acme.example/"> -->'}, None, False),
    ({"app/layout.tsx": "{/* <link rel='canonical' href='https://acme.example/' /> */}"}, None, False),
    ({"app/layout.tsx": "// metadataBase: new URL('https://acme.example')"}, None, False),
    ({"sitemap.xml": "<urlset><!-- <loc>https://acme.example/</loc> --></urlset>"}, None, False),
    ({"astro.config.mjs": "// адрес\nglob: './src/**/*.md', /* a */ site: 'https://acme.example', // b"}, None, True),
    ({"astro.config.mjs": "api: ['/api/*'], site: 'https://acme.example' /* не закрыт"}, None, True),
    ({"astro.config.mjs": "api: ['/api/*'], site: 'https://acme.example', /* закрыт */"}, None, True),
    # бот или приложение, которое к сайту обращается
    ({"config.json": '{"site_url": "https://acme.example"}'}, None, False)])
def test_whole_repository_speaks_for_the_site(fake, tree, page, want):  # noqa: F811
    files(fake, {path: data.encode() for path, data in tree.items()})
    fake.gh.repo_flags = {"homepage": page}
    client = GitHubClient("github_pat_" + "A" * 60, REPO, transport=fake.gh.transport())
    assert repo_link.names_site(client, SITE) is want


def test_subdomain_in_the_repository_of_its_domain(fake):  # noqa: F811
    files(fake, {"CNAME": b"acme.example", "apps/shop/CNAME": b"shop.acme.example"})
    client = GitHubClient("github_pat_" + "A" * 60, REPO, transport=fake.gh.transport())
    assert [repo_link.names_site(client, h) for h in ("shop.acme.example", "x.acme.example")] == [True, False]


def test_two_addresses_in_one_file_are_no_answer():
    text = "User-agent: *\nSitemap: https://acme.example/a.xml\nSitemap: https://studio.example/b.xml\n"
    assert repo_link._named("robots", text) is None  # noqa: SLF001
    assert repo_link._named("robots", text.replace("studio", "www.acme")) == SITE  # noqa: SLF001


def test_repository_page_and_cyrillic_domain(fake):  # noqa: F811
    client = GitHubClient("github_pat_" + "A" * 60, REPO, transport=fake.gh.transport())
    assert repo_link.names_site(client, SITE) is False
    for page, host, want in (("acme.example", SITE, True), ("https://пример.рф/", "xn--e1afmkfd.xn--p1ai", True),
                             ("https://acme.example.evil.test", SITE, False), ("просто слова", SITE, False),
                             (None, SITE, False), ("http://[", SITE, False)):
        fake.gh.repo_flags = {"homepage": page}
        assert repo_link.names_site(client, host) is want, page
    assert repo_link.names_site(client, "") is False


def test_reading_is_bounded(fake):  # noqa: F811
    files(fake, {"d%d/index.html" % i: b"<html>" for i in range(60)})
    client = GitHubClient("github_pat_" + "A" * 60, REPO, transport=fake.gh.transport())
    assert repo_link.names_site(client, SITE) is False
    assert sum("/contents/" in p for _, p in fake.gh.calls) == repo_link.MAX_FILES
    fake.gh.fail = [("GET", "/git/trees/", 401)]
    with pytest.raises(DetectError):
        repo_link.names_site(client, SITE)


def test_note_is_not_written_for_a_stranger(web, owner, phone, db):  # noqa: F811
    token = issue(web, owner, SITE)
    go(phone, token)
    ident = invites.lookup(db, token)["id"]
    invites.note_repo(db, ident, "failed", "denied", attempt=999)
    db.commit()
    assert step(phone, token)["status"] == "waiting"
    assert site_setup.site_of(db, cid(owner)) is not None and timedelta(0) < timedelta(seconds=invites.STATE_TTL)


def two_links(web, owner, db):  # noqa: F811
    other = create(web, "other-acme.example")
    engine(db, other, "static")
    return issue(web, owner, SITE), issue(web, other, "other-acme.example")


def test_two_links_in_two_tabs_keep_their_returns_and_lists(web, owner, phone, fake, db):  # noqa: F811
    """Issue #478: вторая ссылка в том же браузере не отбирает у первой ни возврат, ни список на выбор."""
    several(fake, "acme-web/two")
    one, two = two_links(web, owner, db)
    first, second = go(phone, one), go(phone, two)
    assert back(phone, first) == "choose" and back(phone, second) == "choose"
    assert listed(phone, one).status_code == 200 and listed(phone, two).status_code == 200
    assert choose(phone, one).status_code == 200
    assert listed(phone, two).status_code == 200  # свой список первая убрала, чужой на месте


@pytest.mark.parametrize("moment", ["1e17", "1e400", '"x"', "[]"])
def test_unreadable_attempt_cookie_is_an_ordinary_refusal(phone, moment):  # noqa: F811
    kept = base64.urlsafe_b64encode(b'{"t":%s}' % moment.encode()).decode().rstrip("=") + ".x"
    phone.cookies.set(ag.COOKIE + "_" + "a" * 32, "n~" + kept)
    r = phone.get("/auth/github/callback", params={"code": "c"})
    assert r.status_code == 303 and r.headers["location"] == "/access-link?github=state_invalid"


def test_return_without_state_belongs_to_the_last_started_link(web, owner, phone, fake, db):  # noqa: F811
    one, two = two_links(web, owner, db)
    first = go(phone, one)
    go(phone, two)
    assert back(phone, None, code=None, installation_id=None, setup_action="request") == "requested"
    assert step(phone, two)["status"] == "requested" and step(phone, one)["status"] == "waiting"
    assert back(phone, first) == "ok"
