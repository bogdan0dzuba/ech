"""Формат статей ждет команду (echo_api.format_requests, Issue #1020): полный путь «предложение, оповещение,
«Ждет решения», подтверждение». GitHub и сайт поддельные, Telegram не вызывается: notify подменяется списком."""
import json
import uuid
from collections import Counter
from datetime import timedelta
from types import SimpleNamespace

import pytest
from helpers import ORIGIN
from sqlalchemy import select, text, update
from test_repo_routes import (  # noqa: F401 - фикстуры поддельного GitHub
    CONTRACT,
    REPO,
    TOKEN,
    H,
    connect,
    det,
    detect,
    owner_with_site,
    remote,
    row,
    unlimit,
)
from test_strategy_api import client_of, sign_boss

from echo_api import (
    alert_sites,
    alerts,
    client_overview,
    client_progress,
    domain_moves,
    format_requests,
    publish_connection,
    repo_access,
    sites_overview,
    stall_words,
)
from echo_api.database import session_factory
from echo_api.models import AppUser, Client, PlatformAuditLog, RepoAccess, Site, now
from echo_api.notify import sender

LIST = "/api/admin/publications/attention"


class Box:
    def __init__(self, ok=True):
        self.sent, self.ok = [], ok

    def __call__(self, message):
        self.sent.append(message)
        return self.ok


def go(box, chat=True, at=None):
    return format_requests.run(session_factory(), notify=box, at=at, ready=lambda: chat)


def alert_log(db):
    db.expire_all()
    return db.scalars(select(PlatformAuditLog.action).where(PlatformAuditLog.action.like("repo.format_alert%"))
                      .order_by(PlatformAuditLog.id)).all()


@pytest.fixture
def boss(gw, monkeypatch):
    """Вход суперадмина отдельным браузером: клиент остается в своем."""
    return lambda: sign_boss(gw, monkeypatch)


def asked(web, db, det, **files):  # noqa: F811
    """Клиент подключил репозиторий, предложение ушло на проверку команде."""
    owner_with_site(web)
    det["files"](**{"deploy": False, **files})
    assert connect(web).status_code == 200
    p = detect(web, db).json()["proposal"]
    assert p["confidence"] == "team" and web.get("/api/publish-connection").json()["format_wait"] == "team"
    return client_of(db)


def test_full_path_proposal_alert_decision_confirm(web, db, remote, det, boss):  # noqa: F811
    cid = asked(web, db, det)
    db.execute(update(Client).values(name="Секретная Компания"))
    db.commit()
    box = Box()
    assert go(box) == Counter(waiting=1, sent=1)
    said = box.sent[0]
    link = "%s/admin/clients/%s/format" % (ORIGIN, cid)
    assert "Не нашли сборку сайта" in said and "acme" in said and link in said
    assert "<table" in said.rich and 'href="%s"' % link in said.rich
    for text_ in (said, said.rich):
        assert "Секретная" not in text_ and REPO not in text_ and TOKEN not in text_
    # то же предложение не повторяется ни следующим проходом, ни после повторного изучения репозитория
    assert go(box) == Counter(waiting=1)
    assert detect(web, db).status_code == 200
    assert go(box) == Counter(waiting=1) and len(box.sent) == 1

    team = boss()
    got = team.get(LIST).json()
    assert got["counts"]["formats"] == 1
    item = got["formats"][0]
    assert item["client_id"] == str(cid) and item["client_name"] == "Секретная Компания" and item["repo"] == REPO
    assert item["reasons"] == ["no_deploy_workflow"] and item["has_format"] is True and item["since"]
    # сотрудник берет сохраненное предложение: репозиторий заново не читаем
    calls = len(remote.gh.calls)
    r = team.get("/api/admin/clients/%s/repo-access" % cid)
    saved = r.json()["proposal"]
    assert saved["repo"] == REPO and saved["format"]["dir"] == CONTRACT["dir"] and saved["stale"] is False
    assert saved["warnings"] == ["no_deploy_workflow"] and saved["evidence"]["source"] == "contract"
    assert TOKEN not in r.text and TOKEN[-4:] not in json.dumps(saved) and len(remote.gh.calls) == calls
    ok = team.put("/api/admin/clients/%s/repo-access/format" % cid, headers=H,
                  json={"format": saved["format"], "repo": saved["repo"]})
    assert ok.status_code == 200 and ok.json()["status"] == "active" and ok.json()["proposal"] is None
    after = team.get(LIST).json()
    assert after["formats"] == [] and after["counts"]["formats"] == 0
    assert go(box) == Counter(waiting=0, done=1) and len(box.sent) == 1
    assert alert_log(db) == [format_requests.ALERT, format_requests.DONE]
    assert go(box) == Counter(waiting=0)


def test_other_proposal_is_new_alert_and_reconnect_asks_again(web, db, remote, det):  # noqa: F811
    asked(web, db, det)
    box = Box()
    go(box)
    prop = dict(row(db).format_proposal)
    row(db).format_proposal = {**prop, "format": {**prop["format"], "dir": "notes"}}
    db.commit()
    assert go(box)["sent"] == 1
    assert web.delete("/api/repo-access", headers=H).status_code == 200
    assert go(box) == Counter(waiting=0, done=1)
    unlimit(db)
    assert connect(web).status_code == 200
    detect(web, db)
    assert go(box)["sent"] == 1 and len(box.sent) == 3


def test_broken_access_does_not_repeat_the_same_alert(web, db, remote, det):  # noqa: F811
    asked(web, db, det)
    box = Box()
    go(box)
    db.execute(text("UPDATE repo_access SET status = 'needs_action', reason = 'token_invalid'"))
    db.commit()
    assert go(box) == Counter(waiting=0)  # ход за клиентом: в списке нет, но вопрос не закрыт
    db.execute(text("UPDATE repo_access SET status = 'active', reason = NULL"))
    db.commit()
    assert go(box) == Counter(waiting=1) and len(box.sent) == 1


@pytest.mark.parametrize("wait", ["study", "confirm", "article"])
def test_client_turn_is_not_ours(web, db, remote, det, boss, wait):  # noqa: F811
    owner_with_site(web)
    det["files"](articles=wait != "article")
    connect(web)
    if wait != "study":
        detect(web, db)
    assert web.get("/api/publish-connection").json()["format_wait"] == wait
    box = Box()
    assert go(box) == Counter(waiting=0) and box.sent == []
    assert boss().get(LIST).json()["formats"] == []


@pytest.mark.parametrize("hold", ["status = 'suspended'", "status = 'closed'", "site_off_at = now()"])
def test_held_client_is_silent_everywhere(web, db, remote, det, boss, hold):  # noqa: F811
    asked(web, db, det)
    db.execute(text("UPDATE client SET " + hold))
    db.commit()
    box = Box()
    assert go(box) == Counter(waiting=0) and box.sent == []
    assert boss().get(LIST).json()["formats"] == []


def test_no_format_with_other_reason_is_other_question(web, db, remote, det):  # noqa: F811
    asked(web, db, det)
    box = Box()
    prop = {**row(db).format_proposal, "format": None, "reasons": ["no_collection", "url_unconfirmed"]}
    for reasons, sent in ((["no_collection", "url_unconfirmed"], 1), (["url_unconfirmed", "no_collection"], 1),
                          (["contract_invalid"], 2)):
        row(db).format_proposal = {**prop, "reasons": reasons}
        db.commit()
        go(box)
        assert len(box.sent) == sent
    assert ".echo-ai.json" in box.sent[-1]


def test_since_is_first_alert_not_last_study(web, db, remote, det, boss):  # noqa: F811
    asked(web, db, det)
    start = now() - timedelta(days=8)
    db.execute(text("UPDATE repo_access SET format_proposed_at = :t"), {"t": start})
    db.commit()
    team = boss()
    assert team.get(LIST).json()["formats"][0]["since"] == start.isoformat()
    go(Box(), at=start + timedelta(minutes=5))
    assert team.get(LIST).json()["formats"][0]["since"] == start.isoformat()
    detect(web, db)  # кабинет изучил репозиторий снова: вопрос прежний
    assert team.get(LIST).json()["formats"][0]["since"] == (start + timedelta(minutes=5)).isoformat()
    row(db).format_proposal = {**row(db).format_proposal, "format": None, "reasons": ["contract_invalid"]}
    db.commit()  # вопрос другой: отсчет свой
    fresh = row(db).format_proposed_at
    assert team.get(LIST).json()["formats"][0]["since"] == fresh.isoformat() > start.isoformat()


@pytest.mark.parametrize("bad", [{"evidence": ["не словарь"]}, {"reasons": [{"a": 1}]},
                                 {"reasons": [{"a": 1}, "contract_invalid"]}])
def test_one_broken_row_does_not_stop_others_and_is_not_closed(web, db, remote, det, boss, bad):  # noqa: F811
    asked(web, db, det)
    box = Box()
    go(box)
    good = dict(row(db).format_proposal)
    other = Client(name="Второй", slug="vtoroy")
    db.add(other)
    db.flush()
    db.add(Site(client_id=other.id, url="https://two.example", engine="static"))
    db.add(RepoAccess(client_id=other.id, repo="two/site", status="active", method="app", installation_id=5,
                      repository_id=77, consented_at=now(), format_proposal={**good, "repo": "two/site"},
                      format_proposed_at=now()))
    row_ = db.scalar(select(RepoAccess).where(RepoAccess.repo == REPO))
    row_.format_proposal = {**good, "format": None, **bad}
    db.commit()
    assert go(box) == Counter(waiting=1, client_failed=1, sent=1) and "two.example" in box.sent[-1]
    assert [f["client_name"] for f in boss().get(LIST).json()["formats"]] == ["Второй"]
    row_.format_proposal = good
    db.commit()
    assert go(box) == Counter(waiting=2) and len(box.sent) == 2


def test_client_confirmed_proposal_is_not_offered_again(web, db, remote, det, boss):  # noqa: F811
    """Клиент подтвердил сам: предложение в базе остается, сотруднику брать нечего; формат перестал подходить: причина
    названа, отключение закрывает вопрос."""
    owner_with_site(web)
    det["files"]()
    connect(web)
    p = detect(web, db).json()["proposal"]
    assert web.post("/api/repo-access/format/confirm", json={"proposal": p["hash"]}, headers=H).status_code == 200
    cid, team, box = client_of(db), boss(), Box()
    assert row(db).format_proposal is not None
    got = team.get("/api/admin/clients/%s/repo-access" % cid).json()
    assert got["status"] == "active" and got["proposal"] is None and go(box) == Counter(waiting=0)
    asked_at = row(db).format_proposed_at
    row(db).format_proposed_at = now()  # изучили снова, а формат подтвержден и подходит: брать нечего
    db.commit()
    assert team.get("/api/admin/clients/%s/repo-access" % cid).json()["proposal"] is None
    row(db).format = {**row(db).format, "url": "https://other.example/blog/{slug}/"}
    row(db).format_proposed_at = asked_at
    db.commit()
    got = team.get("/api/admin/clients/%s/repo-access" % cid).json()
    assert got["status"] == "no_format" and got["proposal"] is None
    item = team.get(LIST).json()["formats"][0]
    assert item["reasons"] == [format_requests.UNFIT] and item["has_format"] is False
    assert go(box)["sent"] == 1 and "не подходит к адресу сайта" in box.sent[0]
    row(db).format_proposed_at = now()  # сотрудник прочитал репозиторий заново
    db.commit()
    assert team.get("/api/admin/clients/%s/repo-access" % cid).json()["proposal"]["format"]
    # есть что проверить: кнопка в «Ждет решения» это и говорит (#1802), а второго сообщения нет
    assert team.get(LIST).json()["formats"][0]["has_format"] is True and go(box) == Counter(waiting=1)
    row(db).format_proposal = {**row(db).format_proposal, "format": None}  # изучили, а формата нет: проверять нечего
    db.commit()
    assert team.get(LIST).json()["formats"][0]["has_format"] is False
    assert web.delete("/api/repo-access", headers=H).status_code == 200
    db.expire_all()
    assert go(box) == Counter(waiting=0, done=1)
    assert team.get("/api/admin/clients/%s/repo-access" % cid).json()["proposal"] is None


def test_test_project_is_listed_but_not_sent_to_chat(web, db, remote, det, boss):  # noqa: F811
    asked(web, db, det)
    db.execute(update(Client).values(test=True))
    db.commit()
    box = Box()
    assert go(box) == Counter(waiting=1) and box.sent == []
    assert len(boss().get(LIST).json()["formats"]) == 1


def test_failed_send_and_no_chat_are_retried(web, db, remote, det):  # noqa: F811
    asked(web, db, det)
    assert go(Box(), chat=False) == Counter(waiting=1, no_chat=1)
    assert go(Box(ok=False)) == Counter(waiting=1, send_failed=1)
    assert alert_log(db) == []
    box = Box()
    assert go(box)["sent"] == 1 and len(box.sent) == 1


def test_confirmed_format_that_does_not_fit_the_site_waits_for_team(web, db, remote, det, boss):  # noqa: F811
    cid = asked(web, db, det)
    fmt = row(db).format_proposal["format"]
    repo_access.set_format(db, cid, fmt, None, html_checked=True)
    row(db).format = {**fmt, "url": "https://other.example/blog/{slug}/"}
    db.commit()
    assert repo_access.state(db, cid) == "no_format"
    box = Box()
    assert go(box)["sent"] == 1 and "не подходит к адресу сайта" in box.sent[0]
    item = boss().get(LIST).json()["formats"][0]
    assert item["reasons"] == [format_requests.UNFIT] and item["has_format"] is False
    assert go(box) == Counter(waiting=1) and len(box.sent) == 1


def test_list_needs_clients_section_and_is_sorted_by_age(web, db, remote, det, boss):  # noqa: F811
    asked(web, db, det)
    assert web.get(LIST).status_code == 403
    first = row(db)
    other = Client(name="Ясень", slug="vtoroy")
    db.add(other)
    db.flush()
    db.add(Site(client_id=other.id, url="https://two.example", engine="static"))
    db.add(RepoAccess(client_id=other.id, repo="two/site", status="active", method="app", installation_id=5,
                      repository_id=77, consented_at=now(),
                      format_proposal={**first.format_proposal, "repo": "two/site"},
                      format_proposed_at=now() - timedelta(days=9)))
    db.commit()
    team = boss()
    assert [f["client_name"] for f in team.get(LIST).json()["formats"]][0] == "Ясень"
    assert team.get("/api/admin/clients/%s/repo-access" % other.id).json()["proposal"]["stale"] is True
    box = Box()
    assert go(box)["sent"] == 2 and len(box.sent) == 1  # одно сообщение, у каждого сайта своя ссылка
    assert box.sent[0].count("/format") == 2


def test_words_order_cap_and_unknown_codes():
    w = format_requests.words
    assert w(["url_unconfirmed", "contract_invalid"]) == [format_requests.WORDS["contract_invalid"],
                                                          format_requests.WORDS["url_unconfirmed"]]
    assert w([]) == w(["format_new_code"]) == [format_requests.OTHER]
    assert w(["no_format", "x"]) == [format_requests.WORDS["no_format"], format_requests.OTHER]
    assert len(w(list(format_requests.WORDS))) == format_requests.REASONS_IN_TABLE + 1


def test_batches_keep_every_line_within_limit():
    rows = format_requests.words(list(format_requests.WORDS))
    notes = [format_requests.Note(uuid.uuid4(), "site%d.example" % n, rows, "k") for n in range(20)]
    out = format_requests._batches(notes)
    assert len(out) > 1 and [n for b in out for n in b] == notes
    assert all(len(format_requests.message(b)) <= alerts.MAX_TEXT for b in out)


def test_notify_pass_runs_it_and_survives_its_failure(monkeypatch, capsys):
    from echo_api import client_mail, client_stall
    monkeypatch.setattr(sender.Runner, "run_once", lambda self: Counter())
    monkeypatch.setattr(client_stall, "run", lambda f: Counter())
    monkeypatch.setattr(client_stall, "daily", lambda f: Counter())
    monkeypatch.setattr(client_mail, "run", lambda f: Counter(sent=7))
    monkeypatch.setattr(format_requests, "run", lambda f: Counter(sent=2))
    sender.main()
    assert "format_sent=2" in capsys.readouterr().out

    def boom(_):
        raise RuntimeError("секрет в тексте")
    monkeypatch.setattr(format_requests, "run", boom)
    sender.main()
    got = capsys.readouterr()
    assert "format_error=1" in got.out and "mail_sent=7" in got.out and "секрет" not in got.err


@pytest.mark.parametrize("place", ["subdomain", "none"])
def test_other_answer_about_place_is_not_a_format_question(web, db, remote, det, boss, place):  # noqa: F811
    """Статьи держит ответ клиента «где выходят статьи», а не формат (#1802): строки и сообщения нет, вопрос не
    закрыт, и после прежнего ответа второго сообщения о нем нет."""
    asked(web, db, det)
    box = Box()
    assert go(box)["sent"] == 1
    # кабинет такой ответ при подключенном репозитории не примет: он остается от прежнего выбора
    db.execute(update(Site).values(blog_place=place, blog_url=None))
    db.commit()
    assert web.get("/api/publish-connection").json()["reason"] == "place_conflict"
    assert go(box) == Counter(waiting=0) and boss().get(LIST).json()["formats"] == []
    db.execute(update(Site).values(blog_place=None))
    db.commit()
    assert go(box) == Counter(waiting=1) and len(box.sent) == 1
    assert alert_log(db) == [format_requests.ALERT]


def test_new_client_with_other_answer_is_not_told_about(web, db, remote, det):  # noqa: F811
    asked(web, db, det)
    db.execute(update(Site).values(blog_place="subdomain", blog_url=None))
    db.commit()
    box = Box()
    assert go(box) == Counter(waiting=0) and box.sent == []


@pytest.mark.parametrize("why", ["hidden", "unissued"])
def test_quiet_projects_are_not_sent_to_chat(web, db, remote, det, why):  # noqa: F811
    cid = asked(web, db, det)
    if why == "hidden":
        db.execute(update(Client).values(hidden=True))
    else:
        db.add(PlatformAuditLog(actor_role="super_admin", action=domain_moves.PREPARE, object_id=str(cid), detail={}))
    db.commit()
    box = Box()
    assert go(box) == Counter(waiting=1) and box.sent == [] and alert_log(db) == []


@pytest.mark.parametrize("origin", ["", "http://app.echo-ai.tech", "javascript:alert(1)"])
def test_link_only_over_https(monkeypatch, origin):
    monkeypatch.setattr(alert_sites, "get_settings", lambda: SimpleNamespace(app_origin=origin))
    note = format_requests.Note(uuid.uuid4(), "acme.example", [format_requests.OTHER], "k")
    said = format_requests.message([note])
    assert note.link is None and "Открыть:" not in said and "href" not in said.rich


@pytest.mark.parametrize("code", ["source_unknown", "no_title_key", "no_date_key"])
def test_reason_has_own_words(code):
    assert format_requests.words([code]) == [format_requests.WORDS[code]]


@pytest.mark.parametrize("wait, who, todo", [
    ("study", "team", "Подтвердить формат статей"),
    ("confirm", "client", "Подтвердить формат статей"),
    ("article", "client", "Нужна одна статья на сайте клиента"),
    ("team", "team", "Подтвердить формат статей"),
])
def test_progress_names_whose_turn_the_format_is(web, db, remote, det, monkeypatch, wait, who, todo):  # noqa: F811
    """«Ход работы», карточка и ежедневный список: за командой только ее ход (#1802). В проекте, который ведет
    сотрудник, ход клиента делает он."""
    owner_with_site(web)
    det["files"](articles=wait != "article", deploy=wait != "team")
    connect(web)
    if wait != "study":
        detect(web, db)
    assert web.get("/api/publish-connection").json()["format_wait"] == wait
    client = db.get(Client, client_of(db))

    def seen():
        step = next(s for s in client_progress.build(db, client)["steps"] if s["key"] == "publish_channel")
        card = client_overview.card(db, client)["next_publish"]
        assert card["who"] == step["who"]
        assert step["code"] == card["code"] + "." + card["reason"]
        return step

    formats: dict = {}  # по этому же словарю строка сайта («Мои сайты», «Клиенты») называет чужой ход
    assert publish_connection.states(db, [client.id], formats=formats) == {client.id: "team_pending"}
    assert formats == ({client.id: wait} if who == "client" else {})
    facts, plain = [], sites_overview._next
    monkeypatch.setattr(sites_overview, "_next", lambda f, staff: facts.append(f["format"]) or plain(f, staff))
    sites_overview.build(db, db.scalar(select(AppUser)))
    assert facts == [formats.get(client.id)]
    step = seen()
    assert step["who"] == who and stall_words.todo("publish_channel", step["who"], step["code"]) == todo
    assert ("Подтвердите формат статьи" in step["text"]) is (who == "team")
    monkeypatch.setattr(client_progress, "_staff_runs", lambda *a: True)
    ours = seen()
    assert ours["who"] == "team" and (ours["text"] != step["text"]) is (who == "client")
