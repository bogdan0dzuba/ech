"""О новом доступе к репозиторию и включенном выходе статей узнают владельцы проекта и команда (решение 2109)."""
import pytest
from sqlalchemy import select, text, update
from test_access_github import SITE as LINK_SITE
from test_access_github import back as link_back
from test_access_github import go, owner, several, study  # noqa: F401
from test_access_link import H as LINK_H
from test_access_link import issue, phone, staff  # noqa: F401
from test_email_login import box  # noqa: F401
from test_github_app import INSTALL, REPO, REPO_ID, appenv, callback, fake  # noqa: F401
from test_github_app import owner_with_site as app_owner
from test_github_app import start as app_start
from test_repo_routes import TOKEN, URL, H, connect, owner_with_site, remote, unlimit  # noqa: F401

from echo_api import alerts, mail, repo_access, repo_notice
from echo_api.database import session_factory
from echo_api.models import AppUser, AuditLog, Client, Membership, Site, now

MERGE = URL + "/auto-merge"
SEAT = "shop@acme.example"


@pytest.fixture
def team(monkeypatch):
    sent = []
    monkeypatch.setattr(alerts, "send_async", sent.append)
    return sent


@pytest.fixture
def mails(web, box, db):  # noqa: F811
    """Письма (кому, тема, текст). У вошедшего владельца появляется подтвержденная почта вызовом mails.address()."""
    class Mails(list):
        def address(self, email="owner@acme.example", verified=True):
            db.execute(update(AppUser).values(email=email, email_verified_at=now() if verified else None))
            db.commit()
    got = Mails()
    from echo_api.email_auth import get_mailer
    from echo_api.main import app
    app.dependency_overrides[get_mailer] = lambda: lambda to, subject, words, **kw: got.append((to, subject, words))
    yield got
    app.dependency_overrides.pop(get_mailer, None)


def idle():
    """Сколько соединений держит открытую транзакцию без работы."""
    with session_factory()() as s:
        return s.scalar(text("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                             "AND state LIKE 'idle in transaction%'"))


def turn(web, enabled):
    version = {"consent_version": repo_access.AUTO_MERGE_VERSION} if enabled else {}
    r = web.put(MERGE, json={"enabled": enabled, **version}, headers=H)
    assert r.status_code == 200, r.text


def test_new_key_tells_every_owner_and_the_team(web, db, remote, team, mails):  # noqa: F811
    owner_with_site(web)
    mails.address()
    client_id = db.scalar(select(Membership.client_id))
    people = {"second": ("owner", now(), None), "member": ("member", now(), None),
              "fired": ("owner", now(), now()), "unproven": ("owner", None, None)}
    for name, (role, proved, off) in people.items():
        user = AppUser(email=name + "@acme.example", email_verified_at=proved, disabled_at=off, display_name=name)
        db.add(user)
        db.flush()
        db.add(Membership(user_id=user.id, client_id=client_id, role=role))
    db.commit()
    assert connect(web, token="ghp_wrong").status_code == 422
    assert mails == [] and team == []  # не сохранилось: сообщать не о чем
    assert connect(web).status_code == 200
    assert [m[0] for m in mails] == ["owner@acme.example", "second@acme.example"]
    _, subject, words = mails[0]
    assert subject == "Подключен репозиторий сайта: acme.example" and REPO in words and TOKEN not in words
    assert "Echo AI сам сливает" in words  # подключение включает и автослияние, второго письма о нем нет
    assert len(team) == 1 and "acme.example, подключен новый доступ к репозиторию" in team[0]
    assert "/admin/clients/%s" % client_id in team[0].rich
    assert REPO not in team[0] and "@" not in team[0]


def test_auto_merge_is_told_only_when_it_turns_on(web, db, remote, team, mails):  # noqa: F811
    owner_with_site(web)
    mails.address()
    connect(web)  # согласие на подключение включает и выход статей: одно письмо, не два
    assert len(mails) == len(team) == 1
    turn(web, True)
    turn(web, False)
    turn(web, False)
    assert len(mails) == len(team) == 1
    assert web.put(MERGE, json={"enabled": True, "consent_version": "old"}, headers=H).status_code == 409
    assert len(mails) == len(team) == 1
    turn(web, True)
    assert mails[1][1] == "Включено автоматическое слияние: acme.example" and REPO in mails[1][2]
    assert "включено автоматическое слияние статей" in team[1] and "«Автоматическое слияние»" in mails[1][2]
    turn(web, False)
    unlimit(db)
    connect(web)  # выключенное новый ключ не включает, и письмо этого не обещает
    assert "Echo AI сам сливает" not in mails[2][2]


def test_repeats_do_not_eat_the_mail_limit(web, db, remote, team, mails):  # noqa: F811
    owner_with_site(web)
    mails.address()
    connect(web)
    for _ in range(repo_notice.DAY_LIMIT + 2):
        turn(web, False)
        turn(web, True)
    limit = repo_notice.DAY_LIMIT
    assert len(mails) == len(team) == limit + 1
    said = [repo_notice.LAST in m[2] for m in mails]
    assert said == [False] * limit + [True] and [repo_notice.LAST in t for t in team] == said
    for n in range(limit + 1):  # новый доступ за переключениями не спрятать, у него свой счет
        unlimit(db)
        assert connect(web).status_code == 200 and len(mails) == len(team) == min(limit + 2 + n, 2 * limit)
    assert repo_notice.LAST in mails[-1][2]
    db.execute(update(AuditLog).values(created_at=AuditLog.created_at - repo_notice.timedelta(days=1)))
    db.commit()
    unlimit(db)
    assert connect(web).status_code == 200 and len(mails) == len(team) == 2 * limit + 1


def test_only_real_events_of_this_project_count(web, db, remote, team, mails):  # noqa: F811
    owner_with_site(web)
    mails.address()
    connect(web)
    other = Client(name="Чужой", slug="other")
    db.add(other)
    db.flush()
    for _ in range(repo_notice.DAY_LIMIT + 1):
        turn(web, True)  # уже включено: новое согласие, а не событие
        db.add(AuditLog(client_id=other.id, actor_role="client", action="repo.connect", detail={}))
    db.commit()
    unlimit(db)
    assert connect(web).status_code == 200 and len(mails) == len(team) == 2


def test_without_mail_settings_only_the_team_hears(web, db, remote, team, mails, monkeypatch):  # noqa: F811
    owner_with_site(web)
    mails.address()
    monkeypatch.delenv("POSTBOX_KEY_ID")
    assert connect(web).status_code == 200 and mails == [] and len(team) == 1


def test_no_address_or_broken_mail_does_not_break_the_connection(web, db, remote, team, mails):  # noqa: F811
    from echo_api.email_auth import get_mailer
    from echo_api.main import app
    owner_with_site(web)
    assert connect(web).status_code == 200 and mails == [] and len(team) == 1  # вход только через Яндекс ID
    mails.address()

    for n, error in enumerate((mail.MailError("no"), UnicodeEncodeError("ascii", "x", 0, 1, "no"))):
        def refuse(*a, error=error, **k):
            raise error
        app.dependency_overrides[get_mailer] = lambda refuse=refuse: refuse
        unlimit(db)
        assert connect(web).status_code == 200 and len(team) == 2 + n


@pytest.mark.parametrize("what", ["key", "merge"])
def test_letters_do_not_hold_the_database(web, db, remote, team, mails, what):  # noqa: F811
    from echo_api.email_auth import get_mailer
    from echo_api.main import app
    owner_with_site(web)
    mails.address()
    if what == "merge":
        connect(web)
        turn(web, False)
    held = []
    app.dependency_overrides[get_mailer] = lambda: lambda *a, **k: held.append(idle())
    db.rollback()
    connect(web) if what == "key" else turn(web, True)
    assert held == [0]


def test_failed_lookup_keeps_the_access(web, db, remote, team, mails, monkeypatch):  # noqa: F811
    from sqlalchemy.exc import OperationalError
    owner_with_site(web)

    def fail(*a):
        raise OperationalError("x", {}, Exception())
    monkeypatch.setattr(repo_notice, "_emails", fail)
    r = connect(web)
    assert r.status_code == 200 and r.json()["repo"] == REPO and mails == team == []


def test_github_app_in_the_cabinet_tells_too(web, db, fake, team, mails):  # noqa: F811
    app_owner(web)
    mails.address()
    callback(web, app_start(web), installation_id=str(INSTALL))
    assert len(mails) == len(team) == 1 and REPO in mails[0][2]
    fake.installs[INSTALL]["repos"] = [(REPO_ID, REPO, True), (7100, "acme-web/two", True)]
    callback(web, app_start(web), installation_id=str(INSTALL))
    assert len(mails) == 1  # список показан, доступ еще прежний
    r = web.post(URL + "/github-app/choose", json={"installation_id": INSTALL, "repository_id": REPO_ID}, headers=H)
    assert r.status_code == 200, r.text
    assert len(mails) == len(team) == 2 and REPO in mails[1][2]


@pytest.mark.parametrize("choice", [False, True])
def test_client_link_tells_the_owner_and_still_studies(web, owner, phone, fake, study, db, team, mails, choice):  # noqa: F811
    mails.address()
    if choice:
        several(fake, "acme-web/two")
    token = issue(web, owner, LINK_SITE)
    result = link_back(phone, go(phone, token))
    if choice:
        assert result == "choose" and mails == team == [] and study.runs == 0
        r = phone.post("/access-link/github/choose", headers=LINK_H,
                       json={"token": token, "installation_id": INSTALL, "repository_id": REPO_ID})
        assert r.status_code == 200, r.text
    assert len(mails) == len(team) == 1 and REPO in mails[0][2] and study.runs == 1


def seated(web, db, client_id=None, **over):
    """Сайт ведет сотрудник (вошедший владелец), а клиент вошел в его кабинет."""
    client_id = client_id or db.scalar(select(Site.client_id))
    db.execute(update(AppUser).values(platform_role="admin"))
    web.headers["X-Echo-Project"] = str(client_id)
    user = AppUser(**{"email": SEAT, "email_verified_at": now(), "display_name": "Клиент", **over})
    db.add(user)
    db.flush()
    db.add(Membership(user_id=user.id, client_id=client_id, role="member"))
    db.commit()
    return user


def test_client_of_a_led_site_gets_his_own_letter(web, db, remote, team, mails):  # noqa: F811
    """Отключить доступ такой клиент не может: письмо говорит, что подключили и кому написать (#2123)."""
    owner_with_site(web)
    mails.address()
    seated(web, db)
    assert connect(web).status_code == 200
    [(to, _, led), (client, subject, words)] = mails
    assert (to, client) == ("owner@acme.example", SEAT) and "отключите репозиторий" in led
    assert subject == "К вашему сайту подключен репозиторий: acme.example" and REPO in words and TOKEN not in words
    assert "добавляет в него готовые статьи" in words and "ответьте на это письмо" in words
    assert "отключите" not in words and "«Подключения»" not in words
    turn(web, False)
    turn(web, True)
    assert [m[0] for m in mails[2:]] == ["owner@acme.example", SEAT]
    _, subject, words = mails[3]
    assert subject == "Статьи будут выходить на сайт сами: acme.example" and REPO in words
    assert "ответьте на это письмо" in words and "Выключить" not in words
    turn(web, False)
    unlimit(db)
    connect(web)  # выключенное новый ключ не включает
    assert mails[5][0] == SEAT and "через него статьи выходят" in mails[5][2] and "добавляет" not in mails[5][2]
    assert len(team) == 3  # команде по одному сообщению о событии, как раньше


@pytest.mark.parametrize("case", ["unproven", "disabled", "client_owns", "colleague", "other_site"])
def test_who_does_not_get_the_letter_of_the_client(web, db, remote, team, mails, case):  # noqa: F811
    owner_with_site(web)
    mails.address()
    user = seated(web, db, **{"unproven": {"email_verified_at": None}, "disabled": {"disabled_at": now()},
                         "colleague": {"platform_role": "admin"}}.get(case, {}))
    if case == "client_owns":  # кабинет самого клиента: участник в нем только читает
        db.execute(update(AppUser).values(platform_role="client"))
    if case == "other_site":
        other = Client(name="Чужой", slug="other")
        db.add(other)
        db.flush()
        db.execute(update(Membership).where(Membership.user_id == user.id).values(client_id=other.id))
    db.commit()
    assert connect(web).status_code == 200
    assert [m[0] for m in mails] == ["owner@acme.example"] and len(team) == 1


def test_day_limit_is_the_same_for_the_client(web, db, remote, team, mails):  # noqa: F811
    owner_with_site(web)
    mails.address()
    seated(web, db)
    for _ in range(repo_notice.DAY_LIMIT + 2):
        unlimit(db)
        assert connect(web).status_code == 200
    got = [words for to, _, words in mails if to == SEAT]
    assert len(got) == repo_notice.DAY_LIMIT == len(mails) / 2
    assert [repo_notice.SEAT_LAST in w for w in got] == [False] * (repo_notice.DAY_LIMIT - 1) + [True]
    assert "проверяйте" not in got[-1]


def test_client_who_gave_access_by_the_link_gets_the_letter(web, owner, phone, fake, study, db, team, mails):  # noqa: F811
    mails.address()
    seated(web, db, owner["X-Echo-Project"])
    assert link_back(phone, go(phone, issue(web, owner, LINK_SITE)))
    assert [m[0] for m in mails] == ["owner@acme.example", SEAT] and "по его ссылке" in mails[1][2]
