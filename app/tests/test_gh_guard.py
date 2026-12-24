"""Репозитории продукта Echo AI не привязываются и в них не пишется (решение 895, (1); SITE-REPO-ISOLATION, 3)."""
import json

import httpx
import pytest
from fake_github import REPO, TOKEN, FakeGitHub
from test_github_app import INSTALL, appenv, back, callback, fake, start  # noqa: F401 - фикстуры
from test_github_app import owner_with_site as app_owner_with_site
from test_github_app import row as app_row
from test_repo_routes import URL, H, Remote, confirm_format, connect, owner_with_site, row, saved_nothing, unlimit
from test_site_repo_adapter import channel, item

from echo_api import gh_guard, repo_access
from echo_api import github_app as app_gh
from echo_api import github_app_routes as flow
from echo_api.main import app
from echo_api.publishing.github_repo import AccessProblem, GitHubClient, check_access

ECH, OWNER, BLOG = 1488787173, 90786425, 1502175425


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in ("ECHO_GH_GUARDED_ACCOUNTS", "ECHO_GH_GUARDED_REPO_IDS", "ECHO_GH_PROTECTED_REPO_IDS"):
        monkeypatch.delenv(name, raising=False)


def test_verdict_rules(monkeypatch):
    v = gh_guard.verdict
    assert v(ECH, 1) == "repo_protected"  # ech в любом аккаунте, в том числе после переноса
    assert v(42, OWNER) == "repo_not_allowed"  # аккаунт владельца ech под охраной по умолчанию
    assert v(42, 5001) is None
    assert v(None, 5001) == v(42, None) == v(True, 5001) == v(0, 5001) == "repo_not_allowed"  # номер не прочитан
    assert v(BLOG, OWNER) is None  # echo-ai-blog разрешен в коде (вариант 1 владельца): без правки сервера
    monkeypatch.setenv("ECHO_GH_PROTECTED_REPO_IDS", str(BLOG))
    assert v(BLOG, OWNER) == "repo_protected"  # запрет сильнее и этого разрешения
    monkeypatch.delenv("ECHO_GH_PROTECTED_REPO_IDS")
    monkeypatch.setenv("ECHO_GH_GUARDED_REPO_IDS", "42, x, -1")
    assert v(42, OWNER) is None and v(43, OWNER) == "repo_not_allowed"
    monkeypatch.setenv("ECHO_GH_GUARDED_REPO_IDS", "42,%d" % ECH)
    assert v(ECH, OWNER) == "repo_protected"  # запрет сильнее разрешения
    monkeypatch.setenv("ECHO_GH_PROTECTED_REPO_IDS", "42")
    assert v(42, OWNER) == "repo_protected"
    monkeypatch.setenv("ECHO_GH_GUARDED_ACCOUNTS", "5001")
    assert v(7, 5001) == "repo_not_allowed"
    # пустая и неверная переменная защиту не выключают
    monkeypatch.setenv("ECHO_GH_GUARDED_ACCOUNTS", "")
    monkeypatch.setenv("ECHO_GH_PROTECTED_REPO_IDS", "all")
    assert v(ECH, 1) == "repo_protected" and v(9, OWNER) == "repo_not_allowed"


def _gh(repo_id, owner_id):
    gh = FakeGitHub()
    gh.repo_id, gh.owner_id = repo_id, owner_id
    return gh


def test_check_access_refuses_product_repos():
    for repo_id, owner_id, reason in ((ECH, OWNER, "repo_protected"), (ECH, 5001, "repo_protected"),
                                      (42, OWNER, "repo_not_allowed"), (7001, 5001, None)):
        client = GitHubClient(TOKEN, REPO, transport=_gh(repo_id, owner_id).transport())
        assert check_access(client, "").problem == reason


def test_channel_does_not_write_into_product_repo():
    """Список охраны мог измениться после подключения: канал сверяет номера перед каждой записью."""
    gh, problems = _gh(42, OWNER), []
    with pytest.raises(AccessProblem) as e:
        channel(gh, problems=problems).publish(item())
    assert e.value.reason == "repo_not_allowed" and problems == ["repo_not_allowed"]
    assert set(gh.branches) == {"main"} and not gh.prs  # ни ветки, ни файла, ни PR


@pytest.fixture
def remote(web):
    r = Remote()
    app.dependency_overrides[repo_access.get_checker] = lambda: repo_access.Checker(transport=httpx.MockTransport(r))
    yield r
    app.dependency_overrides.pop(repo_access.get_checker, None)


def test_token_connect_to_product_repo_is_refused_and_recheck_flags_it(web, db, remote):
    owner_with_site(web)
    remote.gh.repo_id = ECH
    r = connect(web)
    assert r.status_code == 422 and r.json()["error"] == "repo_protected"
    assert saved_nothing(db)
    remote.gh.repo_id = 7001
    unlimit(db)
    assert connect(web).status_code == 200
    confirm_format(db)
    unlimit(db)
    remote.gh.owner_id = OWNER  # репозиторий перенесли в аккаунт под охраной
    j = web.post(URL + "/check", headers=H).json()
    assert j["status"] == "needs_action" and j["reason"] == "repo_not_allowed"
    assert row(db).reason == "repo_not_allowed"


def test_candidates_mark_guarded_and_callback_names_reason(web, db, fake, monkeypatch):  # noqa: F811
    fake.installs[INSTALL]["owner_id"] = OWNER
    got = app_gh.Gateway(transport=fake.transport()).candidates(fake.codes["good"])
    assert [(c.repo, c.guard) for c in got] == [(REPO, "repo_not_allowed")]
    app_owner_with_site(web)
    assert back(callback(web, start(web))) == {"connect_error": "repo_not_allowed", "provider": "github"}
    assert app_row(db) is None or app_row(db).status == "revoked"
    # разрешенный список открывает репозиторий статей в аккаунте под охраной; ответ GET репозитория тоже из аккаунта
    monkeypatch.setenv("ECHO_GH_GUARDED_REPO_IDS", str(got[0].repository_id))
    fake.gh.owner_id = OWNER
    assert back(callback(web, start(web)))["connected"] == "github"
    assert app_row(db).status == "active"


def test_whole_account_on_guarded_goes_through_choice_with_advice(web, db, fake, monkeypatch):  # noqa: F811
    """«All repositories» на аккаунте под охраной: единственный разрешенный репозиторий статей не подключается молча,
    клиент проходит выбор с советом «Only select repositories» (приемка «сломай» PR 944, п. 2)."""
    fake.installs[INSTALL]["owner_id"] = OWNER
    fake.installs[INSTALL]["repos"].append((ECH, "bogdan0dzuba/ech", True))
    fake.whole.add(INSTALL)
    fake.gh.owner_id = OWNER
    monkeypatch.setenv("ECHO_GH_GUARDED_REPO_IDS", "7001")
    app_owner_with_site(web)
    assert back(callback(web, start(web))) == {"connected": "github", "choose": "1"}
    assert app_row(db) is None or app_row(db).status == "revoked"
    got = web.get(URL + "/github-app/choices").json()
    assert [i["repository_id"] for i in got["items"]] == [7001]
    assert got["hidden"] is got["whole_account"] is True
    # выбранные репозитории, один из них под охраной: человек мог хотеть как раз его, оставшийся сами не подключаем
    fake.whole.clear()
    assert back(callback(web, start(web))) == {"connected": "github", "choose": "1"}
    got = web.get(URL + "/github-app/choices").json()
    assert [i["repository_id"] for i in got["items"]] == [7001]
    assert got["hidden"] is True and got["whole_account"] is False
    # выбран только разрешенный: как раньше, подключается сразу
    fake.installs[INSTALL]["repos"].pop()
    assert back(callback(web, start(web)))["connected"] == "github"
    assert app_row(db).status == "active"


def test_choice_without_hidden_mark_is_still_read(fake, monkeypatch):  # noqa: F811
    """Список, начатый до появления отметки «охрана что-то убрала», читается, отметки нет; обрезка отметку не теряет."""
    items = [app_gh.Candidate(1, n + 1, "acme-web/" + "r" * 60 + str(n), "acme-web") for n in range(40)]
    cid, sid = "c1", "s1"
    cut = flow._read_choice(flow._fit_choice(cid, sid, items, hidden=True), cid, sid)
    assert cut.more and cut.hidden and 0 < len(cut.items) < 40
    dumps = json.dumps
    monkeypatch.setattr(flow.json, "dumps", lambda data, **kw: dumps({k: v for k, v in data.items() if k != "g"}, **kw))
    old = flow._read_choice(flow._sign_choice(cid, sid, items[:2], hidden=True), cid, sid)
    assert len(old.items) == 2 and old.hidden is False
