"""Подключение Дзена по шагам (dzen_setup.py, Issue #1928): метатег ставим и проверяем мы, ответы Дзена от клиента."""
from datetime import timedelta
from types import SimpleNamespace

import pytest
from helpers import ORIGIN, sign_in
from sqlalchemy import func, select, text, update

from echo_api import blog, crypto, dzen_routes, dzen_setup, service_hold, site_probe
from echo_api.main import app
from echo_api.models import (
    AuditLog,
    Client,
    ClientBlog,
    DeletionRequest,
    DzenSetup,
    Membership,
    Site,
    WpCredential,
    now,
)
from echo_api.publishing.wordpress import EditError

URL = "/api/connections/dzen"
TAG = '<meta name="zen-verification" content="%s" />'
CODE, OTHER = "AbCd1234", "Zz99=xyz"
HOST = "blog.kuhni.ru"
H = {"Origin": ORIGIN}


@pytest.mark.parametrize(("raw", "code"), [
    (TAG % CODE, CODE), ("  <META content='a+b/c=:.-_' name='zen-verification'>\n", "a+b/c=:.-_"),
    (CODE, None), ("", None), (TAG % "short", None), (TAG % ("a" * 201), None),
    (TAG % CODE + "<script>x</script>", None),
    ('<meta name="yandex-verification" content="abcdef">', None), (TAG % 'a"><script>', None), (TAG % "a\nbcdef", None),
    ('<meta name="zen-verification" content="abcdef" onload="x()">', None), (TAG % CODE + TAG % OTHER, None),
    ("<meta name=\"zen-verification\" content='abcdef\">", None), (TAG % "абвгдежз", None),
])
def test_only_the_dzen_tag_is_accepted(raw, code):
    assert dzen_setup.parse(raw) == code
    assert code is None or dzen_setup.parse(dzen_setup.line(code)) == code


class Page:
    def __init__(self, text="", status=200, truncated=False, error=None):
        self.r = site_probe.Response("u", status, [], text.encode(), truncated, [], 1)
        self.error, self.asked = error, []

    def get(self, url, limit, follow=True):
        self.asked.append(url)
        if self.error:
            raise self.error
        return self.r


@pytest.mark.parametrize(("page", "found"), [
    (Page("<head>%s</head>" % (TAG % CODE)), "seen"), (Page("<head>%s%s</head>" % (TAG % OTHER, TAG % CODE)), "seen"),
    (Page("<head>%s</head>" % (TAG % OTHER)), "absent"), (Page("<p>%s</p>" % CODE), "absent"),
    (Page("<!-- %s -->" % (TAG % CODE)), "absent"), (Page("<head>", truncated=True), "no_data"),
    (Page(TAG % CODE, status=503), "no_data"), (Page(error=site_probe.ProbeError("timeout", "x")), "no_data"),
])
def test_what_the_home_page_shows(page, found):
    assert dzen_setup.look(HOST, CODE, page) == found and page.asked == [f"https://{HOST}/"]


class World:
    """Сайт клиента: что на главной и что отвечает плагин."""

    def __init__(self):
        self.page, self.wrote, self.error, self.hook = None, [], None, None

    def look(self, host, code):
        if self.hook:
            self.hook()
        return "no_data" if self.page is None else "seen" if self.page == code else "absent"

    def wordpress(self, creds):
        def write(line):
            if self.error:
                raise EditError(self.error)
            self.wrote.append(line)
            self.page = dzen_setup.parse(line)
            return line

        return Adapter(write)


class Adapter(SimpleNamespace):
    def __init__(self, write):
        super().__init__(dzen_tag_write=write)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None


@pytest.fixture
def world(web, db, monkeypatch):
    sign_in(web)
    web.headers.update(H)
    cid = db.scalar(select(Membership.client_id))
    db.query(Site).filter(Site.client_id == cid).delete()
    db.add(Site(client_id=cid, url="https://kuhni.ru"))
    db.execute(update(Client).where(Client.id == cid).values(dzen_url="https://dzen.ru/kuhni"))
    db.commit()
    w = World()
    w.id, w.web, w.db = cid, web, db
    monkeypatch.setattr(dzen_setup.wp_credentials, "credentials", lambda row: row.site_url)
    app.dependency_overrides[dzen_routes.get_site] = lambda: w
    yield w
    app.dependency_overrides.pop(dzen_routes.get_site, None)


def with_blog(w):
    w.db.add(ClientBlog(client_id=w.id, host=HOST, verify_token="a" * 32, verified_at=now(), enabled=True,
                        description=""))
    w.db.commit()


def with_wordpress(w, url="https://kuhni.ru"):
    w.db.execute(update(Site).where(Site.client_id == w.id).values(engine="wordpress"))
    w.db.add(WpCredential(client_id=w.id, status="active", site_url=url, username="echo-ai", app_password_enc=b"x"))
    w.db.commit()


def put(w, tag=None):
    return w.web.put(URL + "/tag", json={"tag": TAG % CODE if tag is None else tag})


def test_blog_gets_the_tag_with_the_next_delivery(world):
    with_blog(world)
    world.page = ""
    r = put(world)
    assert r.status_code == 200 and r.json()["check"] == {"found": "absent", "problem": None}
    assert r.json()["setup"]["tag"] == dzen_setup.line(CODE) and r.json()["setup"]["tag_seen_at"] is None
    slug = world.db.scalar(select(Client.slug).where(Client.id == world.id))
    assert blog.export(world.db, slug)[0]["zen_verification"] == CODE and world.wrote == []
    world.page = CODE
    assert world.web.post(URL + "/tag/check").json()["check"]["found"] == "seen"
    assert world.web.get(URL).json()["setup"]["tag_seen_at"]
    world.page = None  # сайт не ответил: прежний итог не стираем
    assert world.web.post(URL + "/tag/check").json()["setup"]["tag_seen_at"]
    world.page = ""
    assert world.web.post(URL + "/tag/check").json()["setup"]["tag_seen_at"] is None


def test_wordpress_gets_the_tag_at_once_and_only_when_it_is_absent(world):
    with_wordpress(world)
    world.page = ""
    r = put(world).json()
    assert r["check"] == {"found": "seen", "problem": None} and r["setup"]["tag_seen_at"]
    assert (r["setup"]["site"], r["setup"]["via"]) == ("kuhni.ru", "plugin")
    put(world)
    assert world.wrote == [dzen_setup.line(CODE)]
    put(world, TAG % OTHER)
    assert world.wrote[-1] == dzen_setup.line(OTHER) and world.page == OTHER


@pytest.mark.parametrize(("error", "problem"), [
    ("not_found", "no_plugin"), ("forbidden", "forbidden"), ("auth", "forbidden"), ("no_reply", "failed")])
def test_wordpress_refused(world, error, problem):
    with_wordpress(world)
    world.page, world.error = "", error
    r = put(world)
    assert r.status_code == 200 and r.json()["check"] == {"found": "absent", "problem": problem}
    assert r.json()["setup"]["tag"]  # строка сохранена, вставлять заново не нужно


def test_wordpress_in_a_folder_or_without_access_is_not_written(world):
    world.page = ""
    with_wordpress(world, "https://kuhni.ru/blog")  # главной домена этот WordPress не управляет
    assert put(world).json()["check"] == {"found": "absent", "problem": None}
    world.db.execute(update(WpCredential).values(site_url="https://kuhni.ru", status="needs_action"))
    world.db.commit()
    assert put(world).json()["check"] == {"found": "absent", "problem": "no_access"} and world.wrote == []


def test_unreadable_password_is_no_access(world, monkeypatch):
    with_wordpress(world)
    world.page = ""

    def broken(row):
        raise crypto.CryptoError("ключ")

    monkeypatch.setattr(dzen_setup.wp_credentials, "credentials", broken)
    assert put(world).json()["check"] == {"found": "absent", "problem": "no_access"}


def test_restored_base_writes_nothing(world, monkeypatch):
    with_wordpress(world)
    world.page = ""
    monkeypatch.setattr(dzen_routes.restore_guard, "outbound_block", lambda db: "restore_hold")
    assert put(world).json()["check"] == {"found": "absent", "problem": "paused"} and world.wrote == []


def test_plugin_said_yes_but_the_page_has_no_tag(world, monkeypatch):
    """Кеш сайта: «стоит» пишем только после чтения главной."""
    with_wordpress(world)
    world.page = ""
    monkeypatch.setattr(world, "wordpress", lambda creds: Adapter(lambda line: line))
    r = put(world).json()
    assert r["check"] == {"found": "absent", "problem": None} and r["setup"]["tag_seen_at"] is None
    monkeypatch.setattr(world, "wordpress", lambda creds: Adapter(lambda line: dzen_setup.line(OTHER)))
    assert put(world).json()["check"]["problem"] == "failed"  # записал не то


def test_no_transaction_is_open_while_the_site_answers(world, monkeypatch):
    """Сайт отвечает долго: соединение с базой отпущено при каждом чтении и при записи, на обоих маршрутах."""
    with_wordpress(world)
    asked = []

    def waiting():
        pids = world.db.scalars(text("SELECT pid FROM pg_stat_activity WHERE state = 'idle in transaction'"
                                     " AND datname = current_database() AND pid <> pg_backend_pid()")).all()
        world.db.commit()
        return set(pids)

    before = waiting()  # сеанс, который не закрыл прежний тест того же процесса, к этим запросам не относится

    def idle(*_):
        asked.append(len(waiting() - before))

    adapter = world.wordpress
    monkeypatch.setattr(world, "wordpress", lambda creds: idle() or adapter(creds))
    world.hook, world.page = idle, ""
    put(world)
    world.page = ""
    world.web.post(URL + "/tag/check")
    assert asked == [0] * 6


@pytest.mark.parametrize("what", ["code", "channel", "site", "hold", "owner"])
def test_things_changed_while_the_site_was_answering(world, monkeypatch, what):
    """На сайт пишем только то, что верно к минуте записи."""
    with_wordpress(world)
    world.page = ""

    def change():
        world.hook = None
        if what == "code":
            world.db.execute(update(DzenSetup).values(tag_code=OTHER))
        elif what == "channel":
            world.db.execute(update(Client).where(Client.id == world.id).values(dzen_url=None))
        elif what == "site":
            world.db.execute(update(Site).where(Site.client_id == world.id).values(url="https://novyi.ru"))
        elif what == "owner":
            world.db.execute(update(Membership).where(Membership.client_id == world.id).values(role="member"))
        else:
            monkeypatch.setattr(service_hold, "is_held", lambda *a, **k: True)
        world.db.commit()

    world.hook = change
    r = put(world)
    assert world.wrote == []
    if what in ("code", "site"):
        assert r.json()["check"]["problem"] == "busy" and r.json()["setup"]["tag_seen_at"] is None
    else:
        assert (r.status_code, r.json().get("error", r.json().get("detail"))) == {
            "channel": (409, "no_channel"), "hold": (409, "service_hold"), "owner": (403, "owner_only")}[what]


def test_other_tag_saved_while_we_were_writing(world, monkeypatch):
    """Успели записать прежний код поверх нового: отметку «стоит» у нового снимаем, проверка поставит верный."""
    with_wordpress(world)
    world.page = ""

    def write(line):
        world.db.execute(update(DzenSetup).values(tag_code=OTHER, tag_seen_at=now()))
        world.db.commit()
        world.page = dzen_setup.parse(line)
        return line

    monkeypatch.setattr(world, "wordpress", lambda creds: Adapter(write))
    r = put(world).json()
    assert r["check"]["problem"] == "busy" and r["setup"]["tag"] == dzen_setup.line(OTHER)
    assert r["setup"]["tag_seen_at"] is None


def test_tag_replaced_while_the_site_was_answering(world):
    """Итог чтения относится к прежнему метатегу: у нового отметки «стоит» нет."""
    world.page = CODE
    world.hook = lambda: world.db.execute(update(DzenSetup).values(tag_code=OTHER)) and world.db.commit()
    assert put(world).json()["setup"]["tag_seen_at"] is None


def test_refusals(world):
    assert put(world, "<b>x</b>").json() == {"error": "bad_tag"}
    assert world.web.post(URL + "/tag/check").json() == {"error": "no_tag"}
    world.db.execute(update(Client).where(Client.id == world.id).values(dzen_url=None))
    world.db.commit()
    assert put(world).json() == {"error": "no_channel"}
    world.db.execute(update(Client).where(Client.id == world.id).values(dzen_url="https://dzen.ru/kuhni"))
    world.db.query(Site).filter(Site.client_id == world.id).delete()
    world.db.commit()
    assert put(world).json() == {"error": "no_site"}
    assert world.db.scalar(select(func.count()).select_from(DzenSetup)) == 0


def test_stopped_project_and_viewer_change_nothing(world, monkeypatch):
    with monkeypatch.context() as held:
        held.setattr(service_hold, "is_held", lambda *a, **k: True)
        assert put(world).status_code == 409
    world.db.execute(update(Membership).where(Membership.client_id == world.id).values(role="member"))
    world.db.commit()
    for r in (put(world), world.web.post(URL + "/tag/check"), world.web.put(URL + "/steps", json={"subscribers": 5})):
        assert r.status_code == 403
    assert world.db.scalar(select(func.count()).select_from(DzenSetup)) == 0


@pytest.mark.parametrize("state", ["suspended", "deletion_request"])
def test_light_hold_keeps_the_tag_but_does_not_touch_the_site(world, state):
    """Правки сайта стоят уже на легкой ступени (DATA-DELETION 4.1), а сохранить метатег и прочитать главную можно."""
    with_wordpress(world)
    world.page = ""
    if state == "suspended":
        world.db.execute(update(Client).where(Client.id == world.id).values(status="suspended"))
    else:
        world.db.add(DeletionRequest(client_id=world.id, client_ref=str(world.id), status="new", created_at=now()))
    world.db.commit()
    assert service_hold.service_hold(world.db, world.id) == state
    for r in (put(world), world.web.post(URL + "/tag/check")):
        assert (r.status_code, r.json()["check"]) == (200, {"found": "absent", "problem": "paused"})
    assert world.wrote == [] and CODE in r.json()["setup"]["tag"]
    world.page = CODE  # клиент вставил сам
    assert world.web.post(URL + "/tag/check").json()["check"] == {"found": "seen", "problem": None}


def test_an_old_tab_does_not_mark_the_new_site(world):
    old = {"site": "staryi.ru"}
    for r in (world.web.put(URL + "/steps", json={**old, "status": "accepted"}),
              world.web.put(URL + "/tag", json={**old, "tag": TAG % CODE})):
        assert (r.status_code, r.json()["error"]) == (409, "site_changed")
    assert world.db.scalar(select(func.count()).select_from(DzenSetup)) == 0
    assert steps(world, site="kuhni.ru", subscribers=3).json()["setup"]["subscribers"] == 3


def steps(w, **body):
    return w.web.put(URL + "/steps", json=body)


def test_steps_are_saved_one_by_one(world):
    assert steps(world, subscribers=6).json()["setup"]["subscribers"] == 6
    steps(world, site_confirmed=True)
    r = steps(world, status="sent").json()["setup"]
    assert (r["subscribers"], r["site_confirmed"], r["status"]) == (6, True, "sent") and r["status_at"]
    assert steps(world, status="none").json()["setup"]["status_at"] is None
    for bad in ({"subscribers": -1}, {"subscribers": True}, {"status": "ok"}, {"x": 1}):
        assert steps(world, **bad).status_code == 422
    world.page = CODE
    put(world)
    assert world.web.get(URL).json()["setup"]["site_confirmed"] is False  # новый метатег: подтверждать заново
    steps(world, site_confirmed=True)
    r = put(world).json()["setup"]  # тот же метатег: прежние отметки остаются
    assert r["site_confirmed"] and r["tag_seen_at"]
    world.page = None
    r = put(world, TAG % OTHER).json()["setup"]
    assert r["tag_seen_at"] is None and not r["site_confirmed"]
    steps(world, site_confirmed=True)
    assert steps(world, site_confirmed=False).json()["setup"]["site_confirmed"] is False


def test_day_of_the_answer_is_kept(world):
    """От дня отказа считают новую заявку: повтор той же отметки его не двигает."""
    steps(world, status="rejected")
    long_ago = now() - timedelta(days=40)
    world.db.execute(update(DzenSetup).values(feed_status_at=long_ago))
    world.db.commit()
    assert steps(world, status="rejected").json()["setup"]["status_at"][:10] == long_ago.isoformat()[:10]
    said = world.db.scalars(select(AuditLog.detail).where(AuditLog.action == "dzen_feed_status")).all()
    assert [d["status"] for d in said] == ["rejected", "rejected"]


def test_accepted_feed_ends_the_copy_from_telegram(world):
    client = world.db.get(Client, world.id)
    for status in ("none", "sent", "rejected"):
        steps(world, status=status)
        assert not dzen_setup.accepted(world.db, client)
    steps(world, status="accepted")
    assert dzen_setup.accepted(world.db, client)
    world.db.execute(update(Site).where(Site.client_id == world.id).values(url="https://novyi.ru"))
    world.db.commit()
    assert not dzen_setup.accepted(world.db, client)  # лента прежнего сайта
    r = world.web.get(URL).json()["setup"]
    assert (r["status"], r["tag"]) == (None, None)
    steps(world, subscribers=3)
    row = world.db.scalar(select(DzenSetup).execution_options(populate_existing=True))
    assert (row.host, row.feed_status) == ("novyi.ru", None)


def test_other_channel_starts_from_the_beginning(world):
    steps(world, status="accepted", subscribers=20)
    world.web.put(URL, json={"url": "https://dzen.ru/kuhni"})
    assert world.web.get(URL).json()["setup"]["status"] == "accepted"
    world.web.put(URL, json={"url": "https://dzen.ru/drugoi"})
    assert world.db.scalar(select(func.count()).select_from(DzenSetup)) == 0


def test_other_project_is_not_seen_and_not_changed(world):
    other = Client(name="Чужой", slug="other-dzen", dzen_url="https://dzen.ru/chuzhoi")
    world.db.add(other)
    world.db.flush()
    world.db.add(Site(client_id=other.id, url="https://kuhni.ru"))
    world.db.add(DzenSetup(client_id=other.id, host="kuhni.ru", tag_code=OTHER, subscribers=99))
    world.db.commit()
    assert world.web.get(URL).json()["setup"]["tag"] is None
    world.page = ""
    put(world)
    steps(world, subscribers=1)
    row = world.db.scalar(select(DzenSetup).where(DzenSetup.client_id == other.id)
                          .execution_options(populate_existing=True))
    assert (row.tag_code, row.subscribers) == (OTHER, 99)


def test_journal_has_no_tag(world):
    world.page = ""
    put(world)
    rows = world.db.scalars(select(AuditLog).where(AuditLog.action.like("dzen%"))).all()
    assert rows and all(CODE not in str(a.detail) for a in rows)
