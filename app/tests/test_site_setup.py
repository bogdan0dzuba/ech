"""Настройка сайта под ключ (Issue #1207): ядро против поддельных Яндекса, WordPress и GitHub с настоящим состоянием.

База настоящая (PostgreSQL), часы настоящие: проход, который запомнил бы время до обнаружения (замечание к PR 1215),
здесь не сошелся бы. Главные утверждения: без согласия ни одной внешней записи; один счетчик при обрыве на любом шаге и
при двух запусках сразу; неизвестный исход решает чтение; отмена не зависит от согласия и возвращает только свое.
Репозиторий, отмена и перемены посреди прохода: test_site_setup_repo.py."""
import base64
import json
import threading
import time
import uuid
from datetime import timedelta
from types import SimpleNamespace

import httpx
import pytest
from fake_github import REPO, TOKEN, FakeGitHub
from helpers import FakeGateway
from notify_support import restore_hold
from sqlalchemy import func, select, text, update
from test_publisher import make_client

from echo_api import access_site, connections, job_health, repo_access, site_check, site_probe
from echo_api import site_setup as ss
from echo_api import wp_credentials as wpc
from echo_api import yandex_oauth as y
from echo_api.database import session_factory
from echo_api.models import (
    AppUser,
    AuditLog,
    Client,
    ClientBlog,
    Connection,
    DeletionRequest,
    Membership,
    RepoAccess,
    Site,
    SiteProbe,
    SiteSetup,
    SiteSetupOp,
    WpCredential,
    now,
)
from echo_api.publishing import site_template
from echo_api.publishing.github_repo import GitHubClient
from echo_api.publishing.wordpress import WordPressAdapter
from echo_api.yandex_api import ApiError

UIN = "abcdef0123456789"
WP_USER, WP_PASS = "echo-ai", "abcdEFGH1234ijklMNOP5678"
ALL = ["counter_create", "webmaster_add", "install_blog", "install_wordpress"]
WRITE = "login:info metrika:read metrika:write webmaster:hostinfo webmaster:verify"
READ = "login:info metrika:read webmaster:hostinfo webmaster:verify"


class Gateway(FakeGateway):
    def user_info(self, access_token):
        return self.info


class SiteWorld:
    """Сайт клиента: что видно на главной, что в плагине, что хранит Яндекс. Все внешние вызовы проходят здесь."""

    def __init__(self, host="client.example"):
        self.host, self.url = host, "https://" + host
        self.counters, self.hosts = [], {}
        self.html_ids, self.html_meta = [], False  # что стоит на главной само по себе
        self.visits = {}
        self.probe_status, self.tag_manager = "ok", False
        self.engine = "wordpress"
        self.created = self.added = self.started = 0
        self.create_mode = self.add_mode = None  # ApiError до записи: "no:<код>", после: "yes:<код>"
        self.totals_error = self.table_error = self.domains_total = None
        self.hidden, self.asked_one = [], 0  # счетчики, которых нет в обрезанном списке
        self.domains = {}  # адрес страницы входа -> визиты общего счетчика
        self.plugin = None  # None: не установлен; иначе dict значений
        self.plugin_can_write = True
        self.plugin_mode = None  # "lost" ответ потерян после записи, "drop" потерян до записи, число: код ответа
        self.plugin_writes = 0
        self.github = FakeGitHub()
        self.collected = []
        self.on_probe = self.on_create = None
        self.lock = threading.Lock()

    # --- Яндекс ---
    def forget_tokens(self):
        pass

    def metrika_counters(self, token):
        return [dict(c) for c in self.counters]

    def metrika_create_counter(self, token, url, name):
        if self.on_create:
            self.on_create()
        kind, _, code = (self.create_mode or "").partition(":")
        if kind == "no":
            raise ApiError(code)
        with self.lock:
            self.created += 1
            number = 70000 + self.created
            self.counters.append({"id": number, "name": name, "site": self.host, "mirrors": []})
        if kind == "yes":
            raise ApiError(code)
        return number

    def metrika_totals(self, token, counter, metrics, date_from, date_to, filters=None):
        assert metrics == ["ym:s:visits"] and (date_to - date_from).days == ss.DATA_DAYS - 1
        if self.totals_error:
            raise ApiError(self.totals_error)
        return {"values": [self.visits.get(counter)], "sampled": False}

    def metrika_counter(self, token, counter):
        self.asked_one += 1
        found = next((c for c in self.hidden if c["id"] == counter), None)
        if found is None:
            raise ApiError("not_found")
        return {k: found[k] for k in ("id", "name", "site")}

    def metrika_table(self, token, counter, dimensions, metrics, date_from, date_to, limit, sort):
        assert counter in self.visits
        assert (dimensions, metrics, sort) == (["ym:s:startURLDomain"], ["ym:s:visits"], "visits")
        if self.table_error:
            raise ApiError(self.table_error)
        rows = [{"dims": [{"id": None, "name": d}], "values": [n]} for d, n in self.domains.items()]
        return {"rows": rows[:limit], "total_rows": self.domains_total or len(rows), "totals": None, "sampled": False}

    def webmaster_hosts(self, token):
        return [{"host_id": h, "url": self.url, "verified": s == "VERIFIED"} for h, s in self.hosts.items()]

    def webmaster_add_host(self, token, url):
        kind, _, code = (self.add_mode or "").partition(":")
        if kind == "no":
            raise ApiError(code)
        host_id = "https:%s:443" % self.host
        again = host_id in self.hosts
        self.added += not again
        self.hosts.setdefault(host_id, "NONE")
        if kind == "yes":
            raise ApiError(code)
        return {"host_id": host_id, "already_added": again}

    def webmaster_verification(self, token, host_id):
        return {"state": self.hosts[host_id], "method": None, "uin": UIN, "fail_reason": None}

    def webmaster_start_verification(self, token, host_id, method):
        assert method == "META_TAG"
        self.started += 1
        self.hosts[host_id] = "VERIFIED" if self.meta_tag() == UIN else "VERIFICATION_FAILED"
        return {"state": self.hosts[host_id], "method": method, "uin": UIN,
                "fail_reason": None if self.hosts[host_id] == "VERIFIED" else "META_TAG_NOT_FOUND"}

    # --- сайт ---
    def template(self):
        return self.github.branches["main"]["files"].get("index.html", b"").decode()

    def meta_tag(self):
        if self.plugin and self.plugin["yandex_verification"]:
            return self.plugin["yandex_verification"]
        return UIN if UIN in self.template() or self.html_meta is True else "other" if self.html_meta else None

    def on_page(self):
        ids = list(self.html_ids)
        if self.plugin and self.plugin["metrika_id"]:
            ids.append(self.plugin["metrika_id"])
        return ids + [str(c["id"]) for c in self.counters if 'ym(%d,"init"' % c["id"] in self.template()]

    def probe(self, url):
        assert url == self.url
        if self.on_probe:
            self.on_probe()
        if self.probe_status != "ok":
            return {"status": "unavailable", "reason": "не открылся", "reason_code": self.probe_status}
        ids = self.on_page()
        status = "found" if ids else "not_determined" if self.tag_manager else "not_found_in_html"
        return {"status": "ok", "checked_at": now().isoformat(), "engine": {"value": self.engine},
                "metrika": {"status": status, "ids": ids},
                "verification": {"google": False, "yandex": self.meta_tag() is not None}}

    # --- WordPress с плагином ---
    def wp(self, request):
        user, _, pw = base64.b64decode(request.headers.get("authorization", "Basic ")[6:]).decode().partition(":")
        if (user, pw) != (WP_USER, WP_PASS):
            return httpx.Response(401, json={"code": "incorrect_password"})
        assert request.url.path == "/wp-json/echo-ai-connect/v1/settings"
        if self.plugin is None:
            return httpx.Response(404, json={"code": "rest_no_route"})

        def reply(status=200):
            return httpx.Response(status, json={"plugin": "echo-ai-connect", "version": "1.0.0", "values": self.plugin,
                                                "can_write": self.plugin_can_write})

        if request.method == "GET":
            return reply()
        if isinstance(self.plugin_mode, int):
            return httpx.Response(self.plugin_mode, json={"code": "x"})
        if self.plugin_mode == "drop":
            raise httpx.ReadTimeout("обрыв")
        if not self.plugin_can_write:
            return httpx.Response(403, json={"code": "rest_forbidden"})
        body = json.loads(request.content)
        if body["expected"] != self.plugin:
            return reply(409)
        self.plugin_writes += 1
        self.plugin = dict(body["values"])
        if self.plugin_mode == "lost":
            raise httpx.ReadTimeout("обрыв")
        return reply()

    # --- Deps ---
    def factory(self):
        return session_factory()

    def yandex(self):
        return Gateway(), self

    def wordpress(self, creds):
        return WordPressAdapter(creds, marker_secret=b"s" * 32, transport=httpx.MockTransport(self.wp),
                                resolver=lambda h, p: ["93.184.216.34"])

    def repo(self, token, repo):
        return site_template.TemplateRepo(GitHubClient(token, repo, transport=self.github.transport()))

    def github_app(self):
        return None

    def collect(self, client_id, sources):
        self.collected.append(sources)


EMPTY = {"metrika_id": "", "yandex_verification": "", "google_verification": ""}


def make(db, world, slug="kuhni", scope=WRITE, engine="wordpress", uid=None):
    """Проект с сайтом, владельцем и подключенным Яндексом."""
    cid = make_client(db, slug, world.url, baseline=False)
    user = AppUser(id=uuid.uuid4(), yandex_uid=uid or slug, yandex_login=uid or slug, display_name=slug)
    db.add(user)
    db.flush()
    db.add(Membership(user_id=user.id, client_id=cid, role="owner"))
    db.execute(update(Site).where(Site.client_id == cid).values(engine=engine))
    db.commit()
    connections.save_tokens(db, cid, user.id, "ya-" + slug, y.Tokens("tok-" + slug, "ref", 9999999999, scope))
    return cid, user.id


def begin(db, cid, uid, actions=ALL, **kw):
    ss.start(db, cid, user_id=uid, actions=actions, version=ss.CONSENT_VERSION, **kw)


def again(db, cid):
    """Следующий проход: сдвигаем прошлые отметки назад, как если бы прошло время."""
    past = func.now() - timedelta(hours=1)
    db.execute(update(SiteProbe).values(probed_at=past, result_at=past))
    db.execute(update(Site).where(Site.client_id == cid).values(wm_last_call_at=None))
    db.commit()


def go(db, cid, world, times=1):
    for _ in range(times):
        again(db, cid)
        out = ss.run(cid, world)
    db.expire_all()
    return out


def codes(db, cid):
    db.expire_all()
    return [n["code"] for n in ss.setup_of(db, cid).needs]


def ops(db, cid, action=None):
    db.expire_all()
    query = select(SiteSetupOp).where(SiteSetupOp.client_id == cid).order_by(SiteSetupOp.created_at)
    return [o for o in db.scalars(query).all() if action in (None, o.action)]


def wp_access(db, cid, uid, world):
    row = wpc.save(db, cid, uid, world.url, WP_USER, WP_PASS,
                   wpc.CheckResult(None, True) if hasattr(wpc, "CheckResult") else _report())
    return row


def _report():

    return SimpleNamespace(app_password_uuid=None, can_reconcile=True, problem=None)


def repo_row(db, cid, uid):
    db.add(RepoAccess(client_id=cid, provider="github", method="token", repo=REPO, status="active", token_last4="A1A1",
                      token_enc=repo_access._encrypt(cid, REPO, TOKEN), consented_at=now(), created_by=uid))
    db.commit()


def aside(action):
    """Человек действует в своей сессии, пока проход ждет ответа."""
    with session_factory()() as s:
        action(s)
        s.commit()


def choose(db, cid, world, counter=666002):
    """Человек выбрал в кабинете другой счетчик."""
    world.counters.append({"id": counter, "name": "Б", "site": "client.example", "mirrors": []})
    db.execute(update(Site).where(Site.client_id == cid).values(metrika_counter_id=counter))
    ss.nudge(db, cid, counter_changed=True)
    db.commit()


@pytest.fixture
def write_on(monkeypatch):
    monkeypatch.setenv("ECHO_METRIKA_WRITE", "on")


@pytest.fixture
def world(db):
    return SiteWorld()


# ---------- сквозной путь ----------

def test_new_wordpress_site_from_nothing_to_data(db, world, write_on):
    """Нет ни счетчика, ни сайта в Вебмастере: создаем, ставим код плагином, подтверждаем права, ждем числа."""
    cid, uid = make(db, world)
    wp_access(db, cid, uid, world)
    world.plugin = dict(EMPTY)
    begin(db, cid, uid)
    assert go(db, cid, world) == "ok"
    site = ss.site_of(db, cid)
    assert (world.created, world.added, site.metrika_counter_id, site.wm_uin) == (1, 1, 70001, UIN)
    assert world.plugin == {"metrika_id": "70001", "yandex_verification": UIN, "google_verification": ""}
    assert codes(db, cid) == [] and ss.view(db, cid)["steps"] == {"counter": True, "webmaster": False, "code": False,
                                                                  "data": False}
    go(db, cid, world)  # код виден на главной: просим Яндекс проверить права; чисел еще нет
    view = ss.view(db, cid)
    assert view["steps"] == {"counter": True, "webmaster": True, "code": True, "data": False}
    assert view["status"] == "active"
    world.visits[70001] = 0
    go(db, cid, world)
    assert ss.view(db, cid)["steps"]["data"] is False  # ноль визитов это не «данные идут»
    world.visits[70001] = 3
    go(db, cid, world)
    view = ss.view(db, cid)
    assert view["steps"]["data"] is True and view["status"] == "done" and view["next_at"] is None
    assert (world.created, world.added, world.plugin_writes, world.started) == (1, 1, 1, 1)
    assert [o.action for o in ops(db, cid)] == ["counter_create", "webmaster_add", "install_wordpress"]
    assert all(o.status == "done" for o in ops(db, cid))
    assert world.collected == [("metrika",), ("webmaster",), ("metrika",)]


def test_without_consent_nothing_is_read_or_written(db, world, write_on):
    cid, _ = make(db, world)
    world.on_probe = lambda: pytest.fail("сайт читали без согласия")
    assert ss.run(cid, world) == "skipped"
    assert (world.created, world.added) == (0, 0)


# ---------- счетчик ----------

def test_existing_counter_is_taken_not_created(db, world, write_on):
    cid, uid = make(db, world)
    world.counters = [{"id": 555001, "name": "Чужой сайт", "site": "other.example", "mirrors": []},
                      {"id": 555002, "name": "Наш", "site": "www.client.example", "mirrors": []}]
    begin(db, cid, uid)
    go(db, cid, world)
    assert ss.site_of(db, cid).metrika_counter_id == 555002 and world.created == 0


def test_several_counters_person_chooses_unless_one_is_on_the_site(db, world, write_on):
    cid, uid = make(db, world)
    world.counters = [{"id": 555001, "name": "Первый", "site": "client.example", "mirrors": []},
                      {"id": 555002, "name": "Второй", "site": "client.example", "mirrors": []}]
    begin(db, cid, uid)
    go(db, cid, world)
    need = next(n for n in ss.setup_of(db, cid).needs if n["code"] == "choose_counter")
    assert [c["id"] for c in need["counters"]] == ["555001", "555002"]
    assert ss.site_of(db, cid).metrika_counter_id is None
    world.html_ids = ["555002"]
    go(db, cid, world)
    assert ss.site_of(db, cid).metrika_counter_id == 555002 and world.created == 0


@pytest.mark.parametrize("prepare, need", [
    (lambda w: w.html_ids.append("999888"), "foreign_counter"),
    (lambda w: setattr(w, "tag_manager", True), "counter_maybe"),
    (lambda w: setattr(w, "probe_status", "unavailable"), "site_closed"),
    (lambda w: setattr(w, "probe_status", "no_https"), "site_no_https"),
    (lambda w: w.counters.extend({"id": 1000 + i, "name": "", "site": "a%d.example" % i, "mirrors": []}
                                 for i in range(100)), "create_counter"),
])
def test_no_creation_when_the_site_may_already_have_a_counter(db, world, write_on, prepare, need):
    """Чужой счетчик на сайте (доступ у прежнего подрядчика), тег-менеджер, закрытый сайт, обрезанный список."""
    cid, uid = make(db, world)
    prepare(world)
    begin(db, cid, uid)
    go(db, cid, world)
    assert need in codes(db, cid) and world.created == 0


def test_foreign_counter_person_asks_for_a_new_one(db, world, write_on):
    cid, uid = make(db, world)
    world.html_ids = ["999888"]
    begin(db, cid, uid, [*ALL, "counter_new"])
    go(db, cid, world)
    assert world.created == 1 and ss.site_of(db, cid).metrika_counter_id == 70001


def test_counter_names_from_the_service_are_cleaned(db, world):
    """Имя счетчика пишет владелец аккаунта: NUL в нем не должен сорвать запись итога в базу."""
    cid, uid = make(db, world)
    world.counters = [{"id": n, "name": "Кух\x00ни" + "я" * 300, "site": world.host, "mirrors": []}
                      for n in (555001, 555002)]
    begin(db, cid, uid)
    assert go(db, cid, world) == "ok"
    need = next(n for n in ss.setup_of(db, cid).needs if n["code"] == "choose_counter")
    assert [c["id"] for c in need["counters"]] == ["555001", "555002"]
    assert all("\x00" not in c["name"] and len(c["name"]) <= 100 for c in need["counters"])


def test_switch_right_and_consent_gate_creation(db, world, monkeypatch):
    cid, uid = make(db, world)
    begin(db, cid, uid)
    go(db, cid, world)  # выключатель по умолчанию off
    assert "create_counter" in codes(db, cid)
    monkeypatch.setenv("ECHO_METRIKA_WRITE", "on")
    db.execute(update(Connection).values(scopes=READ))
    db.commit()
    go(db, cid, world)
    assert "grant_counter_write" in codes(db, cid)
    db.execute(update(Connection).values(scopes=WRITE))
    db.commit()
    begin(db, cid, uid, ["webmaster_add"])
    go(db, cid, world)
    assert "create_counter" in codes(db, cid) and world.created == 0
    begin(db, cid, uid)
    go(db, cid, world)
    assert world.created == 1


def test_lost_reply_is_reconciled_by_reading(db, world, write_on):
    cid, uid = make(db, world)
    world.create_mode = "yes:unavailable"
    begin(db, cid, uid)
    go(db, cid, world)
    assert ops(db, cid, "counter_create")[0].status == "unknown" and ss.site_of(db, cid).metrika_counter_id is None
    go(db, cid, world)
    op = ops(db, cid, "counter_create")
    assert (len(op), op[0].status, op[0].resource, world.created) == (1, "done", "70001", 1)
    assert ss.site_of(db, cid).metrika_counter_id == 70001


@pytest.mark.parametrize("domains, chosen", [({"other.example": 120}, None), ({"HOST": 3}, 555002)])
def test_unknown_creation_is_not_settled_by_running_foreign_code(db, world, write_on, domains, chosen):
    """Приемка 1415: создание не удалось, а на сайте заработал код счетчика другого адреса. Созданным его не считаем:
    после ожидания он проходит ту же проверку визитов."""
    cid, uid = make(db, world, engine="tilda")
    world.engine, world.create_mode = "tilda", "no:unavailable"
    begin(db, cid, uid)
    go(db, cid, world)
    world.counters, world.visits = [dict(THEIRS)], {555002: 123}
    world.domains = {world.host if d == "HOST" else d: n for d, n in domains.items()}
    real_scan(world, ['<script>ym(555002,"init",{})</script>'])
    go(db, cid, world, 2)
    assert [o.status for o in ops(db, cid, "counter_create")] == ["unknown"]
    assert ss.site_of(db, cid).metrika_counter_id is None
    db.execute(update(SiteSetupOp).values(created_at=func.now() - timedelta(minutes=16)))
    db.commit()
    go(db, cid, world, 2)
    assert [(o.status, o.resource) for o in ops(db, cid, "counter_create")] == [("failed", None)]
    db.expire_all()
    assert ss.site_of(db, cid).metrika_counter_id == chosen and world.created == 0
    assert [n["reason"] for n in ss.view(db, cid)["needs"] if n["code"] == "choose_counter"] == (
        [] if chosen else ["other_address"])


@pytest.mark.parametrize("mode", ["yes:unavailable", "no:unavailable"])
@pytest.mark.parametrize("first", [True, False])
@pytest.mark.parametrize("live", [70001, 555002, None])
def test_lost_reply_and_two_counters_of_the_same_address(db, world, write_on, mode, first, live):
    """Раунд 12: порядок в списке Метрики не доказывает, какой счетчик создали мы. Работающий на сайте берем, поверх
    него второй не ставим; без кода на сайте выбирает человек, создание не повторяем."""
    cid, uid = make(db, world)
    wp_access(db, cid, uid, world)
    world.create_mode, world.plugin = mode, dict(EMPTY)
    begin(db, cid, uid)
    go(db, cid, world)
    other = {"id": 555002, "name": "Другой", "site": world.host, "mirrors": []}
    ours = {"id": 70001, "name": world.host, "site": world.host, "mirrors": []}
    world.counters = [other, ours] if first else [ours, other]
    if live:
        real_scan(world, ['<script>ym(%d,"init",{})</script>' % live])
    created = world.created
    go(db, cid, world, 2)
    db.expire_all()
    [op] = ops(db, cid, "counter_create")
    asked = [n for n in ss.view(db, cid)["needs"] if n["code"] == "choose_counter"]
    assert ss.site_of(db, cid).metrika_counter_id == live and world.created == created
    assert world.plugin["metrika_id"] == ""  # код уже на сайте или счетчик не выбран: плагину номер не передаем
    if live:
        assert (op.status, op.error, op.resource, asked) == ("failed", "not_identified", None, [])
        return
    assert op.status == "unknown" and [n["reason"] for n in asked] == ["created_unknown"]
    assert {c["id"] for c in asked[0]["counters"]} == {"70001", "555002"}
    db.execute(update(SiteSetupOp).values(created_at=func.now() - timedelta(minutes=16)))
    db.commit()
    go(db, cid, world)
    assert [o.status for o in ops(db, cid, "counter_create")] == ["unknown"] and world.created == created
    db.execute(update(Site).where(Site.client_id == cid).values(metrika_counter_id=555002))  # человек выбрал
    db.commit()
    go(db, cid, world)
    assert [(o.status, o.error) for o in ops(db, cid, "counter_create")] == [("failed", "not_identified")]
    assert world.plugin["metrika_id"] == "555002" and world.created == created


def test_lost_reply_and_a_running_number_not_in_the_list_yet(db, world, write_on):
    """На сайте уже работает номер, которого в списке еще нет: единственный в списке созданным не считаем."""
    cid, uid = make(db, world, engine="tilda")
    world.engine, world.create_mode = "tilda", "no:unavailable"
    begin(db, cid, uid)
    go(db, cid, world)
    other = {"id": 555002, "name": "Другой", "site": world.host, "mirrors": []}
    world.counters = [other]
    real_scan(world, ['<script>ym(70001,"init",{})</script>'])
    go(db, cid, world)
    db.expire_all()
    assert ss.site_of(db, cid).metrika_counter_id is None
    assert [n["reason"] for n in ss.view(db, cid)["needs"] if n["code"] == "choose_counter"] == ["created_unknown"]
    world.counters = [other, {"id": 70001, "name": "", "site": world.host, "mirrors": []}]
    go(db, cid, world)
    db.expire_all()
    assert ss.site_of(db, cid).metrika_counter_id == 70001


@pytest.mark.parametrize("engine", ["wordpress", "tilda"])
@pytest.mark.parametrize("minutes", [0, 16])
def test_number_seen_once_is_remembered_when_the_page_loses_it(db, world, write_on, engine, minutes):
    """Раунд 13: 70001 работал на главной, а в списке был только 555002. Один проход страница пришла без кода (кеш), и
    создание приписывалось 555002: на сайте оказывались оба."""
    cid, uid = make(db, world, engine=engine)
    if engine == "wordpress":
        wp_access(db, cid, uid, world)
        world.plugin = dict(EMPTY)
    world.engine, world.create_mode = engine, "no:unavailable"
    begin(db, cid, uid)
    go(db, cid, world)
    other = {"id": 555002, "name": "Другой", "site": world.host, "mirrors": []}
    world.counters = [other]
    live = ['<script>ym(70001,"init",{})</script>']
    real_scan(world, live)
    go(db, cid, world)
    live[0] = "<p>кода нет</p>"
    db.execute(update(SiteSetupOp).values(created_at=SiteSetupOp.created_at - timedelta(minutes=minutes)))
    db.commit()
    go(db, cid, world, 2)
    db.expire_all()
    assert ss.site_of(db, cid).metrika_counter_id is None and (world.plugin or EMPTY)["metrika_id"] == ""
    assert [(o.status, o.after["appeared"]) for o in ops(db, cid, "counter_create")] == [("unknown", ["70001"])]
    live[0] = '<script>ym(70001,"init",{})</script>'
    world.counters = [other, {"id": 70001, "name": "", "site": world.host, "mirrors": []}]
    go(db, cid, world, 2)
    db.expire_all()
    assert ss.site_of(db, cid).metrika_counter_id == 70001 and (world.plugin or EMPTY)["metrika_id"] == ""


@pytest.mark.parametrize("case", ["old_code", "held", "full", "both_live"])
def test_lost_reply_when_one_candidate_is_enough_and_when_not(db, world, write_on, case):
    """Чужой код, стоявший до создания, и счетчик другого проекта не мешают узнать свой; обрезанный список и два
    работающих номера нашего адреса оставляют выбор человеку."""
    cid, uid = make(db, world, engine="tilda")
    world.engine, world.create_mode = "tilda", "yes:unavailable"
    if case == "old_code":
        real_scan(world, [OTHER])
    begin(db, cid, uid, [*ALL, "counter_new"])
    go(db, cid, world)
    other = {"id": 555002, "name": "Другой", "site": world.host, "mirrors": []}
    if case == "held":
        twin = make_client(db, "twin", world.url, baseline=False)
        db.add(Membership(user_id=uid, client_id=twin, role="owner"))
        db.execute(update(Site).where(Site.client_id == twin).values(metrika_counter_id=555002))
        db.commit()
        world.counters.insert(0, other)
    elif case == "full":
        world.counters += [{"id": 1000 + i, "name": "", "site": "a%d.example" % i, "mirrors": []} for i in range(99)]
    elif case == "both_live":
        world.counters.insert(0, other)
        real_scan(world, ['<script>ym(70001,"init",{});ym(555002,"init",{})</script>'])
    go(db, cid, world)
    db.expire_all()
    [op] = ops(db, cid, "counter_create")
    sure = case in ("old_code", "held")
    assert (op.status, op.resource) == (("done", "70001") if sure else ("unknown", None)) and world.created == 1
    assert ss.site_of(db, cid).metrika_counter_id == (70001 if sure else None)


@pytest.mark.parametrize("doubt", ["closed", "manager", "own_and_manager", "variable", "asleep"])
def test_lost_reply_and_a_page_that_hides_the_running_counter(db, world, write_on, doubt):
    """Приемка 1416: главная не прочитана или показывает не все, а на ней уже работает 555002. Созданный без ответа
    70001 сами не выбираем и плагину не передаем: сначала ждем чтения, потом спрашиваем человека."""
    cid, uid = make(db, world)
    wp_access(db, cid, uid, world)
    world.create_mode, world.plugin = "yes:unavailable", dict(EMPTY)
    begin(db, cid, uid)
    go(db, cid, world)
    if doubt == "closed":
        world.probe_status = "no_data"
    else:
        manager = '<script src="https://www.googletagmanager.com/gtm.js?id=GTM-A"></script>'
        real_scan(world, [{
            "manager": manager,
            "own_and_manager": manager + '<script>const later=()=>ym(70001,"init",{});</script>',
            "variable": '<script src="https://mc.yandex.ru/metrika/tag.js"></script><script>ym(id,"init",{})</script>',
            "asleep": '<script>const later=()=>ym(555002,"init",{});</script>'}[doubt]])

    def asked():
        db.expire_all()
        assert ss.site_of(db, cid).metrika_counter_id is None and world.plugin["metrika_id"] == ""
        assert [o.status for o in ops(db, cid, "counter_create")] == ["unknown"] and world.created == 1
        return [n["reason"] for n in ss.view(db, cid)["needs"] if n["code"] == "choose_counter"]

    go(db, cid, world)
    assert asked() == (["created_unknown"] if doubt == "asleep" else [])
    db.execute(update(SiteSetupOp).values(created_at=func.now() - timedelta(minutes=16)))
    db.commit()
    go(db, cid, world)
    assert asked() == ["created_unknown"]
    real_scan(world, ["<p>кода нет</p>"])  # главная прочиталась, другого номера нет: свой узнаем сами
    go(db, cid, world)
    db.expire_all()
    assert ss.site_of(db, cid).metrika_counter_id == 70001


def test_lost_reply_and_a_running_foreign_counter_leave_the_choice_to_a_person(db, world, write_on):
    """Созданный без ответа счетчик в списке есть, но на сайте заработал чужой: второй поверх не ставим."""
    cid, uid = make(db, world)
    wp_access(db, cid, uid, world)
    world.create_mode, world.plugin = "yes:unavailable", dict(EMPTY)
    begin(db, cid, uid)
    go(db, cid, world)
    world.counters.insert(0, dict(THEIRS))
    real_scan(world, ['<script>ym(555002,"init",{})</script>'])
    go(db, cid, world)
    db.expire_all()
    [asked] = [n for n in ss.view(db, cid)["needs"] if n["code"] == "choose_counter"]
    assert asked["reason"] == "created_unknown" and {c["id"] for c in asked["counters"]} == {"70001", "555002"}
    assert ops(db, cid, "counter_create")[0].status == "unknown" and world.plugin["metrika_id"] == ""
    assert ss.site_of(db, cid).metrika_counter_id is None and world.created == 1


def test_unknown_creation_is_not_repeated_until_person_asks(db, world, write_on):
    cid, uid = make(db, world)
    world.create_mode = "no:unavailable"
    begin(db, cid, uid)
    go(db, cid, world, 3)
    assert [o.status for o in ops(db, cid, "counter_create")] == ["unknown"]
    db.execute(update(SiteSetupOp).values(created_at=func.now() - timedelta(minutes=16)))
    db.execute(update(SiteSetup).values(consent_at=func.now() - timedelta(minutes=17)))
    db.commit()
    world.create_mode = None
    go(db, cid, world, 2)
    assert "counter_failed" in codes(db, cid) and world.created == 0
    assert [(o.status, o.error) for o in ops(db, cid, "counter_create")] == [("failed", "not_created")]
    begin(db, cid, uid)  # «Повторить»
    go(db, cid, world)
    assert world.created == 1


def test_unknown_creation_with_truncated_list_or_other_account_is_not_guessed(db, world, write_on):
    cid, uid = make(db, world)
    world.create_mode = "no:unavailable"
    begin(db, cid, uid)
    go(db, cid, world)
    world.counters = [{"id": 1000 + i, "name": "", "site": "a%d.example" % i, "mirrors": []} for i in range(100)]
    db.execute(update(SiteSetupOp).values(created_at=func.now() - timedelta(hours=1)))
    db.commit()
    go(db, cid, world)
    assert ops(db, cid, "counter_create")[0].status == "unknown" and "counter_unknown" in codes(db, cid)
    world.counters = []
    connections.save_tokens(db, cid, uid, "ya-other", y.Tokens("t2", "r2", 9999999999, WRITE))
    go(db, cid, world)
    assert ops(db, cid, "counter_create")[0].error == "account_changed"


@pytest.mark.parametrize("code, need", [("forbidden", "grant_counter_write"), ("rejected", "counter_failed")])
def test_refused_creation_is_final_until_person_repeats(db, world, write_on, code, need):
    cid, uid = make(db, world)
    world.create_mode = "no:" + code
    begin(db, cid, uid)
    go(db, cid, world, 3)
    assert len(ops(db, cid, "counter_create")) == 1 and need in codes(db, cid)


def test_rate_limited_creation_has_a_daily_limit(db, world, write_on):
    """Лимит частоты повторяем сами, но не больше трех начатых созданий на сайт за сутки."""
    cid, uid = make(db, world)
    world.create_mode = "no:rate_limited"
    begin(db, cid, uid)
    go(db, cid, world, ss.CREATE_PER_DAY)
    assert "counter_failed" not in codes(db, cid)
    go(db, cid, world, 2)
    assert len(ops(db, cid, "counter_create")) == ss.CREATE_PER_DAY and "counter_failed" in codes(db, cid)


def test_two_runs_at_once_create_one_counter(db, world, write_on):
    cid, uid = make(db, world)
    begin(db, cid, uid)
    gate = threading.Barrier(2)
    out = []

    def one():
        gate.wait()
        out.append(ss.run(cid, world))

    threads = [threading.Thread(target=one) for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(out) == ["ok", "skipped"] and world.created == 1


def test_expired_lease_does_not_create_a_second_counter(db, world, write_on):
    """Первый проход завис на создании дольше аренды, начался второй: вторую запись не пускает открытая операция."""
    cid, uid = make(db, world)
    begin(db, cid, uid)
    seen = []

    def stall():
        world.on_create = None
        with session_factory()() as s:
            s.execute(update(SiteSetup).values(lease_until=func.now() - timedelta(minutes=1)))
            s.execute(update(SiteProbe).values(running=False, probed_at=func.now() - timedelta(hours=1)))
            s.execute(update(Site).values(wm_last_call_at=None))
            s.commit()
        seen.append(ss.run(cid, world))

    world.on_create = stall
    go(db, cid, world)
    go(db, cid, world)
    assert seen == ["ok"] and world.created == 1 and ss.site_of(db, cid).metrika_counter_id == 70001


@pytest.mark.parametrize("change", ["stop", "site", "hold", "restore", "consent"])
def test_guard_stops_the_write_when_things_changed_midway(db, world, write_on, change):
    """Пока шло обнаружение, владелец остановил настройку, сменил сайт или список, клиента остановили: записи нет."""
    cid, uid = make(db, world)
    begin(db, cid, uid)

    def interfere():
        with session_factory()() as s:
            if change == "stop":
                ss.stop(s, cid, user_id=uid)
            elif change == "site":
                s.execute(update(Site).where(Site.client_id == cid).values(url="https://new.example"))
            elif change == "hold":
                s.add(DeletionRequest(client_id=cid, client_ref=str(cid), status="new"))
            elif change == "restore":
                restore_hold(s, "manual")
            else:
                begin(s, cid, uid, ["install_wordpress"])
            s.commit()

    failed = []

    def probed():
        try:
            interfere()
        except Exception as e:  # noqa: BLE001 - проход глотает сбой пробы, тест его глотать не должен
            failed.append(e)

    world.on_probe = probed
    out = go(db, cid, world)
    assert failed == [] and out == "stopped"
    assert (world.created, world.added) == (0, 0) and ops(db, cid) == []
    assert ss.setup_of(db, cid).lease_token is None  # сбой до записи ничего не «сжег»


def test_break_between_steps_continues(db, world, write_on, monkeypatch):
    """Процесс умер после создания счетчика, до записи номера в сайт: следующий проход берет тот же счетчик."""
    cid, uid = make(db, world)
    begin(db, cid, uid)
    real = ss.Pass.attach
    monkeypatch.setattr(ss.Pass, "attach", lambda self, *a: (_ for _ in ()).throw(MemoryError()))
    assert go(db, cid, world) == "error"
    assert ops(db, cid, "counter_create")[0].resource == "70001"  # номер созданного уже в журнале
    monkeypatch.setattr(ss.Pass, "attach", real)
    go(db, cid, world)
    assert world.created == 1 and ss.site_of(db, cid).metrika_counter_id == 70001


def test_break_during_the_call_leaves_unknown(db, world, write_on):
    cid, uid = make(db, world)
    begin(db, cid, uid)
    world.on_create = lambda: (_ for _ in ()).throw(MemoryError())
    assert go(db, cid, world) == "error"
    world.on_create = None
    go(db, cid, world)
    op = ops(db, cid, "counter_create")
    assert (len(op), op[0].status, op[0].error, world.created) == (1, "unknown", "interrupted", 0)


# ---------- доступ отозван, права, подключение по ссылке ----------

def test_revoked_access_midway(db, world, write_on):
    cid, uid = make(db, world)
    begin(db, cid, uid)
    go(db, cid, world)
    connections.revoke(db, cid)
    world.on_probe = lambda: pytest.fail("без Яндекса сайт не читаем")
    go(db, cid, world)
    assert codes(db, cid) == ["connect_yandex"]
    world.on_probe = None
    connections.save_tokens(db, cid, uid, "ya-kuhni", y.Tokens("t", "r", 9999999999, WRITE))
    assert ss.setup_of(db, cid).next_at <= now()  # переподключение ставит проход сразу
    go(db, cid, world)
    assert "connect_yandex" not in codes(db, cid) and world.created == 1


def test_counter_access_lost(db, world):
    cid, uid = make(db, world)
    db.execute(update(Site).values(metrika_counter_id=555001))
    db.commit()
    world.totals_error = "token_rejected"
    begin(db, cid, uid)
    go(db, cid, world)
    assert "counter_no_access" in codes(db, cid) and ss.view(db, cid)["steps"]["data"] is False


def linked(domain, consent):
    return Connection(delegated_domain=domain, write_consent_at=consent)


@pytest.mark.parametrize("conn, source, allowed", [
    (linked(None, None), "owner", True),
    (linked(None, None), "link", False),
    (linked("client.example", None), "owner", False),
    (linked("client.example", None), "link", False),
    (linked("www.client.example", now()), "link", True),
    (linked("other.example", now()), "link", False),
])
def test_write_into_client_account_needs_its_owner(conn, source, allowed):
    setup = SiteSetup(host="client.example", consent_source=source)
    assert ss._may_write_account(conn, setup) is allowed


def link(db, cid, consent=True):
    """Доступ, который сохраняет страница ссылки (access_providers.save)."""
    db.execute(update(Connection).where(Connection.client_id == cid).values(
        delegated_domain="client.example", write_consent_at=now() if consent else None))
    db.commit()


@pytest.fixture
def by_link(db, world):
    """Проект, доступ к Яндексу которому дал клиент по ссылке: by_link(consent) -> (cid, uid)."""
    def one(consent=True):
        cid, uid = make(db, world)
        link(db, cid, consent)
        return cid, uid
    return one


CHECKED = [*ALL, "counter_new", "account_checked"]


def test_link_account_without_the_site_waits_for_a_person(db, world, write_on, by_link):
    """Ссылку мог открыть посторонний: до слова сотрудника списки аккаунта даже не читаем."""
    cid, uid = by_link()
    world.hosts = {"https:client.example:443": "NONE"}  # неподтвержденный сайт мог добавить кто угодно
    world.counters = [{"id": 555009, "name": "x", "site": "client.example", "mirrors": []}]
    begin(db, cid, uid)
    world.metrika_counters = world.webmaster_hosts = lambda token: pytest.fail("чужой аккаунт не читаем")
    go(db, cid, world, 2)
    site = ss.site_of(db, cid)
    assert ss.setup_of(db, cid).needs == [{"code": "check_account", "account": "ivan"}] and ops(db, cid) == []
    assert (site.metrika_counter_id, site.webmaster_host_id, world.added) == (None, None, 0)
    offer = [a["code"] for a in ss.view(db, cid)["offer"]["actions"]]
    assert "account_checked" in offer


def test_link_account_without_the_switch_gets_webmaster_but_no_counter(db, world, by_link):
    cid, uid = by_link()
    begin(db, cid, uid, CHECKED)
    go(db, cid, world, 2)
    assert (world.created, world.added) == (0, 1)
    need = next(n for n in ss.setup_of(db, cid).needs if n["code"] == "create_counter")
    assert need == {"code": "create_counter", "reason": "manual", "link": True}
    assert "account_checked" not in [a["code"] for a in ss.view(db, cid)["offer"]["actions"]]
    begin(db, cid, uid)  # обычный повтор подтверждение не теряет
    assert "account_checked" in ss.setup_of(db, cid).consent_actions


def client_allows(db, cid, uid, scope=WRITE):
    """Клиент подтвердил доступ тем же аккаунтом по новой ссылке."""
    connections.save_tokens(db, cid, uid, "ya-kuhni", y.Tokens("t2", "r2", 9999999999, scope))
    link(db, cid)


def test_link_counter_waits_for_the_client_then_is_created(db, world, write_on, by_link):
    """Согласия сотрудника мало: счетчик в аккаунте клиента создаем, только когда право дал сам клиент."""
    cid, uid = by_link()
    client_allows(db, cid, uid, READ)
    offer = [a["code"] for a in ss.view(db, cid)["offer"]["actions"]]
    assert "counter_create" in offer  # сотрудник разрешает сразу, вторая кнопка после ответа клиента не нужна
    begin(db, cid, uid, CHECKED)
    go(db, cid, world, 2)
    assert (world.created, world.added) == (0, 1)
    assert {"code": "grant_counter_write", "link": True} in ss.setup_of(db, cid).needs
    db.execute(update(Connection).values(scopes=WRITE, write_consent_at=None))
    db.commit()
    go(db, cid, world)
    assert world.created == 0 and "grant_counter_write" in codes(db, cid)  # право есть, разрешения писать нет
    client_allows(db, cid, uid)
    go(db, cid, world, 2)
    assert world.created == 1 and ss.site_of(db, cid).metrika_counter_id is not None
    assert not {"grant_counter_write", "create_counter"} & set(codes(db, cid))


def test_staff_consent_is_asked_before_the_client(db, world, write_on, by_link):
    """Настройка началась до включения: сначала согласие сотрудника, клиента зря не беспокоим."""
    cid, uid = by_link()
    client_allows(db, cid, uid, READ)
    begin(db, cid, uid, ["webmaster_add", "account_checked"])
    go(db, cid, world)
    assert {"code": "create_counter", "reason": "consent", "link": True} in ss.setup_of(db, cid).needs
    assert "grant_counter_write" not in codes(db, cid)


@pytest.mark.parametrize("scope", [READ, WRITE])
@pytest.mark.parametrize("on_site, tag, code", [(["555777"], False, "foreign_counter"), ([], True, "counter_maybe")])
def test_link_foreign_counter_needs_the_person(db, world, write_on, by_link, scope, on_site, tag, code):
    """Счетчик прежнего подрядчика на сайте: сотрудник узнает о нем до просьбы клиенту, новый только своей кнопкой."""
    cid, uid = by_link()
    client_allows(db, cid, uid, scope)
    world.html_ids, world.tag_manager = on_site, tag
    begin(db, cid, uid, [*ALL, "account_checked"])
    go(db, cid, world, 2)
    need = next(n for n in ss.setup_of(db, cid).needs if n["code"] == code)
    assert world.created == 0 and need["link"] is True and "grant_counter_write" not in codes(db, cid)
    begin(db, cid, uid, CHECKED)
    go(db, cid, world, 2)
    assert world.created == (1 if scope == WRITE else 0)


def test_link_right_taken_back_during_the_pass(db, world, write_on, by_link):
    """Пока читали сайт, клиент дал доступ заново без отметки Метрики: прежним токеном счетчик не создаем."""
    cid, uid = by_link()
    begin(db, cid, uid, CHECKED)

    def swap():
        with session_factory()() as other:
            client_allows(other, cid, uid, READ)

    world.on_probe = swap
    go(db, cid, world)
    assert world.created == 0
    world.on_probe = None
    go(db, cid, world)
    assert world.created == 0 and "grant_counter_write" in codes(db, cid)


@pytest.mark.parametrize("error, code", [("forbidden", "grant_counter_write"), ("rejected", "counter_failed")])
def test_link_refusals_speak_about_the_client_account(db, world, write_on, by_link, error, code):
    cid, uid = by_link()
    world.create_mode = "no:" + error
    begin(db, cid, uid, CHECKED)
    for _ in range(2):  # сам отказ и повторный проход
        go(db, cid, world)
        assert {"code": code, "link": True} in ss.setup_of(db, cid).needs


@pytest.mark.parametrize("error, again", [("forbidden", True), ("token_rejected", True), ("rejected", False)])
def test_new_access_lifts_only_a_refusal_of_access(db, world, write_on, error, again):
    """Доступ дали заново: отказ в праве снят без кнопки. Отказ по существу по-прежнему ждет человека."""
    cid, uid = make(db, world)
    world.create_mode = "no:" + error
    begin(db, cid, uid)
    go(db, cid, world)
    world.create_mode = None
    connections.save_tokens(db, cid, uid, "ya-kuhni", y.Tokens("t2", "r2", 9999999999, WRITE))
    go(db, cid, world)
    assert world.created == int(again)
    assert ops(db, cid, "counter_create")[0].error == error  # журнал прежний


def test_new_access_of_one_project_does_not_touch_another(db, world, write_on):
    cid, uid = make(db, world)
    world.create_mode = "no:forbidden"
    begin(db, cid, uid)
    go(db, cid, world)
    other, person = make(db, world, slug="okna")
    connections.save_tokens(db, other, person, "ya-okna", y.Tokens("t2", "r2", 9999999999, WRITE))
    assert not ops(db, cid, "counter_create")[0].after.get(ss.RENEWED)


@pytest.mark.parametrize("before, refusal", [(READ, "forbidden"), (WRITE, "token_rejected")])
@pytest.mark.parametrize("by", ["link", "owner"])
def test_right_given_during_the_pass_is_used_with_its_own_token(db, world, write_on, by_link, by, before, refusal):
    """Доступ дали, пока проход читал сайт: прежним токеном не пишем, счетчик создает следующий проход."""
    cid, uid = by_link() if by == "link" else make(db, world)
    connections.save_tokens(db, cid, uid, "ya-kuhni", y.Tokens("t1", "r1", 9999999999, before))
    if by == "link":
        link(db, cid)
    begin(db, cid, uid, CHECKED if by == "link" else ALL)
    real, used = world.metrika_create_counter, []

    def create(token, url, name):
        used.append(token)
        if token != "t2":
            raise ApiError(refusal)
        return real(token, url, name)

    def give():
        world.on_probe = None
        with session_factory()() as other:
            connections.save_tokens(other, cid, uid, "ya-kuhni", y.Tokens("t2", "r2", 9999999999, WRITE))
            if by == "link":
                link(other, cid)

    world.metrika_create_counter, world.on_probe = create, give
    go(db, cid, world)
    assert used == [] and "grant_counter_write" not in codes(db, cid)
    go(db, cid, world)
    assert used == ["t2"] and world.created == 1


def test_link_shared_counter_of_the_client_is_not_doubled(db, world, write_on, by_link, monkeypatch):
    """Сайт уже считает счетчик другого сайта клиента: сами второй не создаем, чужой номер не показываем."""
    cid, uid = by_link()
    world.counters = [{"id": 555100, "name": "Общий", "site": "main.example", "mirrors": ["client.example"]}]
    begin(db, cid, uid, [*ALL, "account_checked"])
    for on_site in ([], ["555100"]):
        world.html_ids = on_site
        go(db, cid, world, 2)
        assert world.created == 0 and {"code": "counter_shared", "link": True} in ss.setup_of(db, cid).needs
    assert "main.example" not in json.dumps(ss.view(db, cid), ensure_ascii=False)
    begin(db, cid, uid, CHECKED)
    go(db, cid, world, 2)
    assert world.created == 1


def test_new_access_during_the_refused_write_counts(db, world, write_on):
    """Доступ дали заново, пока Яндекс отвечал отказом по прежнему токену."""
    cid, uid = make(db, world)
    begin(db, cid, uid)

    def renew():
        with session_factory()() as other:
            connections.save_tokens(other, cid, uid, "ya-kuhni", y.Tokens("t2", "r2", 9999999999, WRITE))

    world.on_create, world.create_mode = renew, "no:forbidden"
    go(db, cid, world)
    world.on_create = world.create_mode = None
    go(db, cid, world)
    assert world.created == 1


def test_account_check_does_not_pass_to_another_account(db, world, by_link):
    cid, uid = by_link()
    begin(db, cid, uid, CHECKED)
    ss.stop(db, cid, user_id=uid)  # согласие отозвано вместе с подтверждением
    begin(db, cid, uid)
    assert "account_checked" not in ss.setup_of(db, cid).consent_actions
    begin(db, cid, uid, CHECKED)
    connections.save_tokens(db, cid, uid, "ya-stranger", y.Tokens("t2", "r2", 9999999999, READ))
    link(db, cid)
    go(db, cid, world)
    assert codes(db, cid) == ["check_account"] and world.added == 0
    begin(db, cid, uid)
    assert "account_checked" not in ss.setup_of(db, cid).consent_actions


def test_account_check_means_nothing_for_an_ordinary_connection(db, world):
    cid, uid = make(db, world)
    begin(db, cid, uid, CHECKED)
    row = ss.setup_of(db, cid)
    assert row.account_mark is None and "account_checked" not in row.consent_actions


@pytest.mark.parametrize("on_site, asked", [(["555001"], False), (["555002"], True), ([], True)])
def test_only_a_counter_from_the_page_proves_the_account(db, world, by_link, on_site, asked):
    """Адрес у счетчика вписывает кто угодно; номер в коде сайта ставит тот, кто ведет сайт."""
    cid, uid = by_link(consent=False)
    db.execute(update(Site).values(metrika_counter_id=555001))
    db.commit()
    world.html_ids = on_site
    begin(db, cid, uid)
    go(db, cid, world)
    assert world.added == 0 and ("check_account" in codes(db, cid)) is asked
    assert ("write_consent" in codes(db, cid)) is not asked


@pytest.mark.parametrize("site, asked", [("client.example", False), ("other.example", True)])
def test_two_counters_on_the_page_prove_the_account(db, world, by_link, site, asked):
    """На сайте работают два счетчика этого аккаунта: чей он, уже видно, остается выбрать главный."""
    cid, uid = by_link()
    world.counters = [{"id": n, "name": "x", "site": site, "mirrors": []} for n in (555001, 555002)]
    world.html_ids = ["555001", "555002"]
    begin(db, cid, uid)
    go(db, cid, world)
    assert ("check_account" in codes(db, cid)) is asked
    assert ("choose_counter" in codes(db, cid)) is not asked and world.added == (0 if asked else 1)


@pytest.mark.parametrize("end", ["expired", "held", "revoked"])
def test_login_is_kept_only_while_the_question_is_open(db, world, by_link, monkeypatch, end):
    cid, uid = by_link()
    begin(db, cid, uid)
    go(db, cid, world)
    assert ss.setup_of(db, cid).needs == [{"code": "check_account", "account": "ivan"}]
    if end == "revoked":
        connections.revoke(db, cid)
    else:
        if end == "held":
            monkeypatch.setattr(ss.service_hold, "is_held", lambda *a: True)
        else:
            db.execute(update(SiteSetup).values(deadline_at=func.now() - timedelta(seconds=1)))
            db.commit()
        go(db, cid, world)
    db.expire_all()
    assert ss.setup_of(db, cid).needs == [{"code": "check_account"}]


def test_silent_metrika_is_retried_before_asking(db, world, by_link, monkeypatch):
    """Списка счетчиков нет: «прав не видно» сказать нельзя. Но долгий сбой не должен оставить без вопроса."""
    def silent(token):
        raise ApiError("unavailable")

    cid, uid = by_link()
    world.html_ids = ["555001", "555002"]
    world.metrika_counters = silent
    begin(db, cid, uid)
    go(db, cid, world)
    row = ss.setup_of(db, cid)
    assert row.needs == [] and (row.next_at - row.checked_at).total_seconds() == ss.SOON
    for _ in range(ss.SOON_CHECKS):
        go(db, cid, world)
    assert codes(db, cid) == ["check_account"] and world.added == 0


def test_unknown_login_still_asks(db, world, by_link, monkeypatch):
    def broken(self, token):
        raise y.OAuthError("нет связи")

    monkeypatch.setattr(Gateway, "user_info", broken)
    cid, uid = by_link()
    begin(db, cid, uid)
    go(db, cid, world)
    assert ss.setup_of(db, cid).needs == [{"code": "check_account"}]


def test_unread_site_is_not_a_reason_to_ask(db, world, by_link, monkeypatch):
    cid, uid = by_link()
    begin(db, cid, uid)
    monkeypatch.setattr(site_check, "try_acquire", lambda: False)
    go(db, cid, world)
    assert codes(db, cid) == [] and world.added == 0


def test_link_account_shows_only_counters_of_its_domain(db, world, by_link):
    """Номер с сайта у счетчика другого домена: аккаунт обслуживает и другие компании, чужое не берем."""
    cid, uid = by_link()
    world.counters = [{"id": 555009, "name": "Другая компания", "site": "other.example", "mirrors": ["client.example"]}]
    begin(db, cid, uid, CHECKED)
    go(db, cid, world)
    assert ss.site_of(db, cid).metrika_counter_id is None
    assert "Другая" not in json.dumps(ss.view(db, cid), ensure_ascii=False)


def test_lost_link_access_is_asked_from_the_client(db, world, by_link):
    cid, uid = by_link()
    begin(db, cid, uid, CHECKED)
    db.execute(update(Connection).values(scopes="login:info metrika:read"))
    db.commit()
    go(db, cid, world)
    assert {"code": "grant_webmaster", "link": True} in ss.setup_of(db, cid).needs
    db.execute(update(Connection).values(status="needs_action"))
    db.commit()
    go(db, cid, world)
    assert ss.setup_of(db, cid).needs == [{"code": "reconnect_yandex", "link": True}]


@pytest.mark.parametrize("change", ["revoked", "other_account"])
def test_replaced_account_is_not_written_with_the_old_token(db, world, write_on, change):
    """Подключение сменили, пока читали сайт и списки: прежним токеном в прежний аккаунт не пишем."""
    cid, uid = make(db, world)
    begin(db, cid, uid)

    def swap():
        with session_factory()() as other:
            if change == "revoked":
                connections.revoke(other, cid)
            else:
                connections.save_tokens(other, cid, uid, "ya-new", y.Tokens("t2", "r2", 9999999999, WRITE))

    world.on_probe = swap
    go(db, cid, world)
    assert (world.created, world.added) == (0, 0)


def test_actions_take_people_before_the_site(db, world):
    """Порядок блокировок кабинета: человек раньше клиента, сайта и настройки. Сессия, которая держит человека,
    спокойно берет сайт: встречного ожидания нет."""
    cid, uid = make(db, world)
    begin(db, cid, uid)
    go(db, cid, world)

    done = []

    def start():
        with session_factory()() as other:
            begin(other, cid, uid)
        done.append("start")

    def stop():
        with session_factory()() as other:
            ss.stop(other, cid, user_id=uid)
        done.append("stop")

    for action in (start, stop):
        with session_factory()() as holder:
            holder.execute(select(AppUser.id).where(AppUser.id == uid).with_for_update())
            thread = threading.Thread(target=action)
            thread.start()
            for _ in range(100):
                waiting = db.scalar(text("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()"
                                         " AND wait_event_type = 'Lock'"))
                db.rollback()
                if waiting:
                    break
                time.sleep(0.05)
            assert waiting
            holder.execute(text("SET LOCAL lock_timeout = '2s'"))
            holder.execute(select(Client.id).where(Client.id == cid).with_for_update())
            holder.execute(select(Site.id).where(Site.client_id == cid).with_for_update())
            holder.execute(select(SiteSetup.site_id).where(SiteSetup.client_id == cid).with_for_update())
            holder.rollback()
            thread.join(10)
            assert done[-1:] == [action.__name__]  # жертва встречной блокировки сюда не дошла бы


# ---------- Вебмастер ----------

def test_verified_host_of_the_account_is_reused(db, world):
    cid, uid = make(db, world)
    world.hosts = {"http:client.example:80": "NONE", "https:client.example:443": "VERIFIED"}
    begin(db, cid, uid)
    go(db, cid, world)
    site = ss.site_of(db, cid)
    assert (site.webmaster_host_id, site.wm_state, world.added) == ("https:client.example:443", "VERIFIED", 0)
    assert ("webmaster",) in world.collected


@pytest.mark.parametrize("mode, need", [("no:hosts_limit", "webmaster_limit"), ("no:forbidden", "grant_webmaster")])
def test_webmaster_refusals(db, world, mode, need):
    cid, uid = make(db, world)
    world.add_mode = mode
    begin(db, cid, uid)
    go(db, cid, world)
    assert need in codes(db, cid) and ops(db, cid, "webmaster_add")[0].status == "failed"


def test_webmaster_lost_reply(db, world):
    cid, uid = make(db, world)
    world.add_mode = "yes:unavailable"
    begin(db, cid, uid)
    go(db, cid, world)
    world.add_mode = None
    go(db, cid, world)
    assert [(o.status, o.resource) for o in ops(db, cid, "webmaster_add")] == [("done", "https:client.example:443")]
    assert world.added == 1


def test_other_code_on_the_page_is_reported(db, world):
    cid, uid = make(db, world)
    world.html_meta = "other"
    begin(db, cid, uid)
    go(db, cid, world)
    assert "webmaster_other_code" in codes(db, cid) and ss.site_of(db, cid).wm_state == "VERIFICATION_FAILED"


def test_plugin_is_asked_even_before_its_own_consent(db, world):
    """Движок узнали после согласия: клиент ставит плагин по ссылке, вставлять код руками не просим. Доступ есть, а
    согласия передавать номера нет: прежняя просьба, номера плагину не пишем."""
    cid, uid = make(db, world)
    begin(db, cid, uid, ["counter_create", "webmaster_add"])
    go(db, cid, world)
    need = [n for n in ss.setup_of(db, cid).needs if n["code"] in ("install_plugin", "install_code")]
    assert need == [{"code": "install_plugin", "connected": False}]
    wpc.allow_call(db, cid)  # «Подключить сайт» до установки плагина: остается пустая строка, это не доступ
    db.commit()
    again(db, cid)
    go(db, cid, world)
    assert "install_plugin" in codes(db, cid)
    world.plugin = dict(EMPTY)
    wp_access(db, cid, uid, world)
    for status, code in (("needs_action", "reconnect_wordpress"), ("active", "install_code")):
        db.execute(update(WpCredential).where(WpCredential.client_id == cid).values(status=status, reason=None))
        db.commit()
        again(db, cid)
        go(db, cid, world)
        assert code in codes(db, cid) and world.plugin_writes == 0, (status, codes(db, cid))
    assert "install_plugin" not in codes(db, cid)


def test_plugin_allowed_during_a_pass_is_not_lost(db, world):
    """Клиент нажал «Разрешить», пока шел проход: его причины без нового действия не записываем, повторяем сразу."""
    cid, uid = make(db, world)
    begin(db, cid, uid, ["counter_create", "webmaster_add"])
    world.plugin = dict(EMPTY)
    wp_access(db, cid, uid, world)
    db.commit()
    world.on_probe = lambda: aside(lambda s: (ss.allow_plugin(s, cid, uid), s.commit()))
    ss.run(cid, world)
    world.on_probe = None
    db.expire_all()
    setup = ss.setup_of(db, cid)
    assert setup.needs == [] and setup.next_at <= now() and world.plugin_writes == 0
    again(db, cid)
    go(db, cid, world)
    assert world.plugin_writes == 1 and "install_code" not in codes(db, cid)


def test_rights_are_confirmed_only_with_consent(db, world):
    """Проверка прав в Вебмастере тоже запись в аккаунт: без согласия на нее Яндекс не просим."""
    cid, uid = make(db, world)
    world.hosts, world.html_meta = {"https:client.example:443": "NONE"}, True
    begin(db, cid, uid, ["install_wordpress"])
    go(db, cid, world)
    assert world.started == 0 and "add_webmaster" in codes(db, cid)
    begin(db, cid, uid)
    go(db, cid, world)
    assert world.started == 1 and ss.site_of(db, cid).wm_state == "VERIFIED"


# ---------- код на сайте ----------

def with_counter(db, world, **kw):
    cid, uid = make(db, world, **kw)
    db.execute(update(Site).where(Site.client_id == cid).values(metrika_counter_id=555001))
    db.commit()
    world.counters = [{"id": 555001, "name": "Наш", "site": world.host, "mirrors": []}]
    return cid, uid


ASKS = {"install_code", "install_plugin"}  # у WordPress без плагина просьба про плагин


def real_scan(world, page):
    """Проба, которая читает настоящую разметку, а не список счетчиков мира."""
    def probe(url):
        return {"status": "ok", "checked_at": now().isoformat(), "engine": {"value": world.engine},
                "metrika": site_probe.find_counters(page[0]), "verification": {"google": False, "yandex": True}}
    world.probe = probe


@pytest.mark.parametrize("engine", ["tilda", "wordpress", "unknown"])
def test_commented_counter_asks_to_install_and_working_one_does_not(db, world, engine):
    """Отчет #1206, без визитов: вставка в комментарии не считается установкой, действующая защищает от дубля."""
    live = '<script>ym(555001,"init",{})</script>'
    cid, uid = with_counter(db, world, engine=engine)
    world.engine, page = engine, ["<!-- %s -->" % live]
    real_scan(world, page)
    begin(db, cid, uid)
    go(db, cid, world)
    assert ASKS & set(codes(db, cid)) and ss.view(db, cid)["steps"]["code"] is False
    page[0] += live
    go(db, cid, world)
    assert not ASKS & set(codes(db, cid)) and ss.view(db, cid)["steps"]["code"] is True
    page[0] = '<!-- %s --><script>ym(999111,"init",{})</script>' % live  # выключили позже, остался чужой счетчик
    go(db, cid, world)
    assert ASKS & set(codes(db, cid)) and ss.view(db, cid)["steps"]["code"] is False


@pytest.mark.parametrize("seen_now, kept", [("<script src='https://www.googletagmanager.com/gtm.js'></script>", True),
                                            ("<script src='https://www.googletagmanager.com/gtm.js'></script>"
                                             '<script>ym(999111,"init",{})</script>', True),
                                            (None, True), ("", False)])
def test_code_mark_is_dropped_only_when_the_page_was_read(db, world, seen_now, kept):
    """Тег-менеджер (not_determined) и непрочитанный сайт отметку не снимают, пустая прочитанная страница снимает.
    Но с просьбой проверить счетчик «код работает» рядом не показываем."""
    cid, uid = with_counter(db, world, engine="tilda")
    world.engine, page = "tilda", ['<script>ym(555001,"init",{})</script>']
    real_scan(world, page)
    begin(db, cid, uid)
    go(db, cid, world)
    assert ss.view(db, cid)["steps"]["code"] is True
    if seen_now is None:
        world.probe = lambda url: {"status": "unavailable", "reason": "не открылся"}
    else:
        page[0] = seen_now
    go(db, cid, world)
    assert (ss.setup_of(db, cid).code_seen_at is not None) is kept
    assert ss.view(db, cid)["steps"]["code"] is (seen_now is None)


@pytest.mark.parametrize("engine", ["tilda", "wordpress", "unknown"])
def test_inactive_script_is_not_installed_and_not_duplicated(db, world, engine):
    """Отчет #1206: text/plain без визитов не подтверждает установку, но и второй счетчик не ставится."""
    call = 'ym(555001,"init",{})'
    cid, uid = with_counter(db, world, engine=engine)
    if engine == "wordpress":
        wp_access(db, cid, uid, world)
        world.plugin = dict(EMPTY)
    world.engine, page = engine, ["<script>%s</script>" % call]
    real_scan(world, page)
    begin(db, cid, uid)
    go(db, cid, world)
    assert ss.view(db, cid)["steps"]["code"] is True
    page[0] = '<script type="text/plain">%s</script>' % call  # выключили или отложили до согласия
    go(db, cid, world)
    view = ss.view(db, cid)
    assert view["steps"]["code"] is False
    assert [n.get("reason") for n in view["needs"] if n["code"] == "install_code"] == ["inactive"]
    assert world.plugin_writes == 0 and ops(db, cid, "install_wordpress") == []
    world.visits = {555001: 3}  # после согласия визиты идут: установка подтверждена, просьбы нет
    go(db, cid, world)
    assert "install_code" not in codes(db, cid) and ss.view(db, cid)["steps"]["code"] is True


CALL = '<script>ym(555001,"init",{})</script>'


def scanned(db, world, page, engine="wordpress", truncated=False, plugin=True):
    """Выбран счетчик 555001 без визитов, на WordPress стоит пустой плагин, главная это page[0]."""
    cid, uid = with_counter(db, world, engine=engine)
    world.engine = engine
    if engine == "wordpress" and plugin:
        wp_access(db, cid, uid, world)
        world.plugin = dict(EMPTY)
    real_scan(world, page)
    if truncated:
        whole = world.probe
        world.probe = lambda url: {**whole(url), "metrika": site_probe.find_counters(page[0], truncated=True)}
    begin(db, cid, uid)
    go(db, cid, world)
    return cid


def reasons(db, cid):
    return [n.get("reason") for n in ss.setup_of(db, cid).needs if n["code"] == "install_code"]


OTHER = '<script>ym(999111,"init",{})</script>'


@pytest.mark.parametrize("page, truncated, reason", [
    ('<script>ym(settings.counter,"init",{})</script>', False, "unread"),
    ('<script>ym(settings.counter,"init",{})</script>' + OTHER, False, "unread"),
    ('<script>new Ya.Metrika(options)</script>', False, "unread"),
    (OTHER, True, "truncated"), ("", True, "truncated"),
    (OTHER + "<script src='https://www.googletagmanager.com/gtm.js'></script>", False, "not_determined"),
])
def test_uncertain_page_is_never_written_to(db, world, page, truncated, reason):
    """Отчеты #1206: наш номер может стоять там, где его не видно, и чужой видимый номер этого не отменяет."""
    cid = scanned(db, world, [page], truncated=truncated)
    assert world.plugin_writes == 0 and ops(db, cid, "install_wordpress") == []
    assert reasons(db, cid) == [reason] and ss.view(db, cid)["steps"]["code"] is False


@pytest.mark.parametrize("page, writes", [
    ('<script>const counterId=555001; ym(counterId,"init",{})</script>', 0), (CALL, 0),
    ("<pre>ym(555001,&quot;init&quot;)</pre>", 1), ("", 1), (OTHER, 1)])
def test_counter_is_installed_only_when_it_is_really_absent(db, world, page, writes):
    cid = scanned(db, world, [page])
    assert world.plugin_writes == writes
    assert ss.view(db, cid)["steps"]["code"] is (writes == 0)


@pytest.mark.parametrize("call", ["new Ya.Metrika({id:999111})", 'new Ya.Metrika({"id":999111,clickmap:true})',
                                  "new Ya.Metrika2({'id':999111})", "new Ya.Metrika({params:{a:1},id:999111})",
                                  "new Ya.Metrika(options)"])
def test_old_code_of_another_account_does_not_create_a_counter(db, world, call):
    cid, uid = make(db, world)
    world.engine = "wordpress"
    real_scan(world, ["<script>%s</script>" % call])
    begin(db, cid, uid)
    go(db, cid, world)
    assert world.created == 0
    assert {"foreign_counter", "counter_maybe"} & set(codes(db, cid))


OFF_OTHER = '<script type="text/plain">ym(555002,"init",{})</script>'
OURS = {"id": 555001, "name": "Наш", "site": "client.example", "mirrors": []}
THEIRS = {"id": 555002, "name": "Чужой", "site": "other.example", "mirrors": []}


@pytest.mark.parametrize("page, counters, chosen, need", [
    (OFF_OTHER, [OURS, THEIRS], 555001, None),
    (CALL + OFF_OTHER, [OURS, THEIRS], 555001, None),
    ("", [OURS, THEIRS], 555001, None),
    (OFF_OTHER, [THEIRS], None, "choose_counter"),
    ('<script>ym(555002,"init",{})</script>', [OURS, THEIRS], None, "choose_counter"),
    ('<script>ym(555002,"init",{})</script>', [THEIRS], None, "choose_counter"),  # раунд 11: визитов отсюда нет
    ('<script type="text/plain">ym(555001,"init",{})</script>', [OURS], 555001, None),
    # раунд 10: функцию и метод никто не вызывает
    ("<script>const later=()=>ym(555002,'init',{});</script>", [THEIRS], None, "choose_counter"),
    ("<script>const app={later(){ym(555002,'init',{})}};</script>", [THEIRS], None, "choose_counter"),
    ("<script>class App{later(){ym(555002,'init',{})}}</script>", [THEIRS], None, "choose_counter"),
    ("<script>const later=()=>ym(555002,'init',{});later()</script>", [THEIRS], None, "choose_counter"),
])
def test_switched_off_code_does_not_bind_a_counter_of_another_domain(db, world, page, counters, chosen, need):
    cid, uid = make(db, world, engine="tilda")
    world.engine, world.counters = "tilda", [dict(c) for c in counters]
    world.visits = {555002: 123}
    real_scan(world, [page])
    begin(db, cid, uid)
    go(db, cid, world, 2)
    db.expire_all()
    assert db.scalar(select(Site.metrika_counter_id).where(Site.client_id == cid)) == chosen and world.created == 0
    if need:
        assert need in codes(db, cid)
    if chosen != 555002:
        assert ss.view(db, cid)["steps"]["data"] is False


@pytest.mark.parametrize("domains, error, chosen", [
    ({"HOST": 3, "other.example": 120}, None, 555002), ({"other.example": 123}, None, None), ({}, None, None),
    ({"HOST": 3}, "unavailable", None),
])
def test_running_code_of_another_domain_needs_visits_from_here(db, world, domains, error, chosen):
    """Раунд 11: что код работает, разбор страницы только предполагает. Номер чужого адреса берем сами, когда Метрика
    видела визиты с этого сайта; иначе выбирает человек, второй счетчик не создаем."""
    cid, uid = make(db, world, engine="tilda")
    world.engine, world.counters = "tilda", [dict(THEIRS)]
    world.visits, world.table_error = {555002: 123}, error
    world.domains = {world.host if d == "HOST" else d: n for d, n in domains.items()}
    real_scan(world, ['<script>ym(555002,"init",{})</script>'])
    begin(db, cid, uid)
    go(db, cid, world, 2)
    db.expire_all()
    assert db.scalar(select(Site.metrika_counter_id).where(Site.client_id == cid)) == chosen and world.created == 0
    assert [n["reason"] for n in ss.view(db, cid)["needs"] if n["code"] == "choose_counter"] == (
        [] if chosen else ["metrika_silent" if error else "other_address"])
    if not chosen:  # человек ответил или визиты пошли: выбор идет дальше сам
        world.table_error, world.domains = None, {"www." + world.host: 1}
        go(db, cid, world)
        db.expire_all()
        assert db.scalar(select(Site.metrika_counter_id).where(Site.client_id == cid)) == 555002


def test_function_nobody_calls_leaves_the_task_to_check_the_code(db, world):
    """Раунд 10: номер своего адреса выбран, но код в функции без вызова. Просим проверить его, а не ставим второй."""
    cid, uid = with_counter(db, world, engine="tilda")
    world.engine, world.visits = "tilda", {}
    real_scan(world, ["<script>const later=()=>ym(555001,'init',{});</script>"])
    begin(db, cid, uid)
    go(db, cid, world)
    assert ss.view(db, cid)["steps"]["code"] is False and reasons(db, cid) == ["inactive"]


def test_visits_of_another_domain_do_not_prove_anything(db, world):
    """Человек выбрал счетчик другого адреса, работающего кода на сайте нет: 123 визита пришли оттуда."""
    cid, uid = with_counter(db, world, engine="tilda")
    world.engine, world.visits = "tilda", {555001: 123}
    world.counters[0]["site"] = "other.example"
    page = ['<script type="text/plain">ym(555001,"init",{})</script>']
    real_scan(world, page)
    begin(db, cid, uid)
    go(db, cid, world)
    view = ss.view(db, cid)
    assert (view["steps"]["code"], view["steps"]["data"], reasons(db, cid)) == (False, False, ["other_site"])
    world.counters[0]["mirrors"] = [world.host]  # адрес добавили в настройках счетчика, но визитов отсюда нет
    world.domains = {"other.example": 123}
    go(db, cid, world)
    assert ss.view(db, cid)["steps"]["data"] is False and reasons(db, cid) == ["inactive"]
    world.domains["www." + world.host] = 1
    go(db, cid, world)
    assert ss.view(db, cid)["steps"]["data"] is True


@pytest.mark.parametrize("visits", [12, 0, None])
def test_counter_of_another_domain_goes_nowhere(db, world, visits):
    """Отчет #1206: выбранный счетчик заведен для другого адреса, кода на сайте нет. Ни блог, ни плагин его не получают,
    сколько бы визитов ни было и ответила ли статистика."""
    cid, uid = with_counter(db, world)
    wp_access(db, cid, uid, world)
    db.add(ClientBlog(client_id=cid, host="blog.client.example", verify_token="t" * 32, verified_at=now()))
    db.commit()
    world.plugin, world.html_meta = dict(EMPTY), True
    world.counters[0].update(site="other.example", mirrors=[])
    world.visits, world.domains = {555001: visits}, {"other.example": visits}
    world.totals_error = "unavailable" if visits is None else None
    begin(db, cid, uid)
    go(db, cid, world, 2)
    assert db.scalar(select(ClientBlog.metrika_id)) is None and world.plugin["metrika_id"] == ""
    assert reasons(db, cid) == ["other_site"] and ss.view(db, cid)["steps"]["code"] is False
    assert "counter_other_address" not in codes(db, cid)  # кода на сайте нет: говорим об этом одной причиной
    world.counters[0]["mirrors"], world.totals_error = [world.host], None
    go(db, cid, world)
    assert db.scalar(select(ClientBlog.metrika_id)) == 555001 and world.plugin["metrika_id"] == "555001"


@pytest.mark.parametrize("cut", [True, False])
def test_unknown_address_of_the_counter_proves_nothing(db, world, cut):
    """Список счетчиков обрезан или адрес в нем пуст: общая сумма визитов ничего не говорит об этом сайте."""
    cid, uid = with_counter(db, world, engine="tilda")
    db.add(ClientBlog(client_id=cid, host="blog.client.example", verify_token="t" * 32, verified_at=now()))
    db.commit()
    world.engine, world.html_meta, world.visits = "tilda", True, {555001: 12}
    world.domains = {"other.example": 12}
    mine = {**world.counters.pop(0), "site": "", "mirrors": []}
    if cut:
        world.counters = [{"id": i, "name": "", "site": "x%d.example" % i, "mirrors": []} for i in range(1, 101)]
        world.hidden = [{**mine, "site": "other.example"}]
    else:
        world.counters = [mine]
    begin(db, cid, uid)
    go(db, cid, world, 2)
    view = ss.view(db, cid)
    assert (view["status"], view["steps"]["code"], view["steps"]["data"]) == ("active", False, False)
    assert reasons(db, cid) == ["site_unknown"] and db.scalar(select(ClientBlog.metrika_id)) is None
    assert access_site._code(view) == {"status": "wait"}
    world.domains[world.host] = 2
    go(db, cid, world)
    assert ss.view(db, cid)["status"] == "done"


@pytest.mark.parametrize("call", ['window.ym.call(window,555001,"init",{})',
                                  'window.ym.apply(window,[555001,"init",{}])',
                                  'const track=window.ym;track(555001,"init",{})',
                                  "const example='ym(555001, \"init\", {})'"])
def test_unusual_calls_do_not_bring_a_second_counter(db, world, call):
    cid, uid = with_counter(db, world)
    wp_access(db, cid, uid, world)
    world.plugin = dict(EMPTY)
    real_scan(world, ["<script>%s</script>" % call])
    begin(db, cid, uid)
    go(db, cid, world, 2)
    assert world.plugin["metrika_id"] == "" and world.created == 0
    assert ss.view(db, cid)["steps"]["code"] is ("ym." in call)


def test_code_gone_while_metrika_is_silent(db, world):
    """Код был виден, его убрали, и Метрика не ответила: «Работает» не пишем и код вслепую не даем."""
    cid, uid = with_counter(db, world, engine="tilda")
    world.engine, world.html_meta, page = "tilda", True, [CALL]
    world.hosts["https:client.example:443"] = "VERIFIED"
    real_scan(world, page)
    begin(db, cid, uid)
    go(db, cid, world, 5)
    assert ss.view(db, cid)["steps"]["code"] is True
    page[0], world.totals_error = "", "unavailable"
    go(db, cid, world)
    view = ss.view(db, cid)
    assert (view["steps"]["code"], reasons(db, cid)) == (False, ["metrika_silent"])
    assert access_site._code(view) == {"status": "wait"}


def test_visits_of_the_main_domain_do_not_finish_an_empty_mirror(db, world):
    """Отчет #1206: общий счетчик, все визиты с основного адреса, на подключаемом зеркале кода нет."""
    cid, uid = with_counter(db, world, engine="tilda")
    world.engine, world.visits, world.html_meta = "tilda", {555001: 15}, True
    world.counters[0].update(site="other.example", mirrors=[world.host])
    world.domains = {"other.example": 15}
    begin(db, cid, uid)
    go(db, cid, world, 2)
    view = ss.view(db, cid)
    assert (view["status"], view["steps"]["code"], view["steps"]["data"]) == ("active", False, False)
    assert reasons(db, cid) == [None]  # счетчик наш, кода нет: его и просим поставить
    for broken in ({"table_error": "unavailable"}, {"domains_total": 5000}):  # чьи визиты, неизвестно
        for name, value in broken.items():
            setattr(world, name, value)
        go(db, cid, world)
        assert ss.view(db, cid)["steps"]["data"] is False and None not in reasons(db, cid)
        world.table_error = world.domains_total = None
    world.domains[world.host] = 2
    go(db, cid, world)
    view = ss.view(db, cid)
    assert view["status"] == "done" and all(view["steps"].values())


@pytest.mark.parametrize("error", ["not_found", "token_rejected"])
@pytest.mark.parametrize("engine", ["wordpress", "tilda"])
def test_counter_without_access_is_not_spread(db, world, error, engine):
    """Отчет #1206: выбранный счетчик аккаунту больше не виден. Его номер не ставим ни сами, ни чужими руками."""
    cid, uid = with_counter(db, world, engine=engine)
    if engine == "wordpress":
        wp_access(db, cid, uid, world)
        world.plugin = dict(EMPTY)
    world.engine, world.totals_error = engine, error
    begin(db, cid, uid)
    go(db, cid, world, 2)
    assert "counter_no_access" in codes(db, cid) and "metrika_silent" not in reasons(db, cid)
    if engine == "wordpress":
        assert world.plugin == {**EMPTY, "yandex_verification": UIN}  # Вебмастеру потеря счетчика не мешает
    else:
        code = access_site._code(ss.view(db, cid))
        assert code["counter"] is False and "555001" not in code["text"] and UIN in code["text"]


def test_metrika_failure_never_offers_the_counter_code(db, world):
    """Счетчик работал из внешнего файла, метатега нет, Метрика не отвечает: просим только метатег."""
    cid, uid = with_counter(db, world, engine="tilda")
    world.engine, world.visits = "tilda", {555001: 9}
    begin(db, cid, uid)
    go(db, cid, world)
    db.execute(update(SiteSetup).values(data_seen_at=now() - timedelta(days=1)))  # отметка прежней версии: первый раз
    db.commit()
    view = ss.view(db, cid)
    assert (view["steps"]["code"], view["steps"]["data"]) == (True, False)
    world.totals_error = "unavailable"
    go(db, cid, world)
    view = ss.view(db, cid)
    code = access_site._code(view)
    assert view["steps"]["code"] is True and code["counter"] is False and UIN in code["text"]
    assert reasons(db, cid) == ["metrika_silent"]


def test_long_metrika_failure_is_told(db, world):
    cid, uid = with_counter(db, world, engine="tilda")
    world.engine, world.html_meta, world.totals_error = "tilda", True, "bad_response"
    begin(db, cid, uid)
    go(db, cid, world)
    assert ss.setup_of(db, cid).needs == []
    go(db, cid, world, ss.HIDDEN_AFTER + 1)
    assert reasons(db, cid) == ["metrika_silent"]
    assert access_site._code(ss.view(db, cid)) == {"status": "wait"}  # ждем сами, клиенту искать нечего


@pytest.mark.parametrize("page, reason", [
    ("", "not_determined"),
    ('<script type="text/plain">ym(555001,"init",{})</script>', "inactive"),
    ('<script>ym(o.id,"init",{})</script>', "unread"),
])
def test_removed_code_next_to_a_tag_manager(db, world, page, reason):
    """Код убрали, тег-менеджер остался: прежнее «работает» не держим ни в кабинете, ни у клиента."""
    gtm = '<script src="https://www.googletagmanager.com/gtm.js?id=GTM-ABC123"></script>'
    cid, uid = with_counter(db, world, engine="tilda")
    world.engine, world.visits, world.html_meta, body = "tilda", {555001: 9}, True, [CALL + gtm]
    world.hosts["https:client.example:443"] = "NONE"
    real_scan(world, body)
    begin(db, cid, uid)
    go(db, cid, world)
    body[0], world.visits = page + gtm, {}
    db.execute(update(SiteSetup).values(status="active", next_at=now()))
    db.commit()
    go(db, cid, world)
    view = ss.view(db, cid)
    assert (view["steps"]["code"], view["steps"]["data"], reasons(db, cid)) == (False, False, [reason])
    assert access_site._code(view)["status"] in ("check", "ready")


def test_our_new_counter_is_installed_next_to_an_unread_one(db, world, write_on):
    """Человек решил завести новый счетчик рядом с чужим, номер которого в переменной: ставим сразу."""
    cid, uid = make(db, world)
    wp_access(db, cid, uid, world)
    world.plugin = dict(EMPTY)
    real_scan(world, ['<script>var i=getId();ym(i,"init",{})</script>'])
    begin(db, cid, uid, [*ALL, "counter_new"])
    go(db, cid, world, 3)
    assert world.created == 1 and world.plugin["metrika_id"] == "70001"


@pytest.mark.parametrize("later", ["zero", "error", "lost"])
def test_old_visits_do_not_finish_the_setup(db, world, later):
    """Отчет #1206: визиты были, к концу настройки их нет или Метрика не отвечает. «Все готово» не пишем."""
    cid, uid = with_counter(db, world, engine="tilda")
    world.html_ids, world.visits = ["555001"], {555001: 9}
    begin(db, cid, uid)
    go(db, cid, world)
    assert ss.view(db, cid)["steps"]["data"] is True and ss.setup_of(db, cid).status == "active"
    world.html_meta = True
    if later == "zero":
        world.visits = {}
    else:
        world.totals_error = "unavailable" if later == "error" else "not_found"
    go(db, cid, world, 3)
    view = ss.view(db, cid)
    assert (view["status"], view["steps"]["data"], view["steps"]["code"]) == ("active", False, True)
    world.visits, world.totals_error = {555001: 1}, None
    go(db, cid, world)
    view = ss.view(db, cid)
    assert view["status"] == "done" and all(view["steps"].values())


@pytest.mark.parametrize("state", ["VERIFIED", "NONE"])
def test_removed_code_of_our_own_counter_next_to_a_tag_manager(db, world, write_on, state):
    """Приемка 1395: счетчик создали мы, код убрали, на странице тег-менеджер. «Работает» не пишем, снова даем код."""
    gtm = '<script src="https://www.googletagmanager.com/gtm.js?id=GTM-ABC123"></script>'
    cid, uid = make(db, world, engine="tilda")
    world.engine, world.html_meta, body = "tilda", True, [""]
    world.hosts["https:client.example:443"] = state
    real_scan(world, body)
    begin(db, cid, uid)
    go(db, cid, world)
    assert world.created == 1
    body[0] = gtm + CALL.replace("555001", "70001")
    go(db, cid, world, 2)
    assert ss.view(db, cid)["steps"]["code"] is True
    body[0] = gtm
    go(db, cid, world)
    view = ss.view(db, cid)
    assert view["steps"]["code"] is False and "install_code" in codes(db, cid)
    code = access_site._code(view)
    assert code["status"] == "ready" and code["counter"] is True


@pytest.mark.parametrize("page", ["", '<script type="text/plain">ym(555001,"init",{})</script>'])
def test_removed_code_clears_the_steps(db, world, page):
    cid, uid = with_counter(db, world, engine="tilda")
    world.engine, world.visits, body = "tilda", {555001: 9}, [CALL]
    real_scan(world, body)
    begin(db, cid, uid)
    go(db, cid, world)
    body[0], world.visits = page, {}
    go(db, cid, world)
    view = ss.view(db, cid)
    assert (view["steps"]["code"], view["steps"]["data"]) == (False, False)
    assert reasons(db, cid) == [None if page == "" else "inactive"]


def test_code_that_was_never_visible_is_not_installed_after_visits_stop(db, world):
    """Визиты шли, а кода на главной не видно (внешний файл). Ноль или сбой Метрики не повод ставить второй."""
    cid, uid = with_counter(db, world)
    wp_access(db, cid, uid, world)
    world.plugin, world.visits = dict(EMPTY), {555001: 9}
    begin(db, cid, uid)
    go(db, cid, world)
    assert ss.view(db, cid)["steps"]["code"] is True
    world.totals_error = "unavailable"
    go(db, cid, world)
    assert world.plugin["metrika_id"] == ""
    world.totals_error, world.visits = None, {}
    go(db, cid, world, 2)
    assert world.plugin["metrika_id"] == "" and reasons(db, cid) == ["hidden"]


def test_code_is_not_installed_twice(db, world):
    """Счетчик уже на главной или визиты уже идут (код внутри тег-менеджера): второй раз не ставим."""
    cid, uid = with_counter(db, world)
    wp_access(db, cid, uid, world)
    world.plugin, world.html_ids = dict(EMPTY), ["555001"]
    begin(db, cid, uid)
    go(db, cid, world)
    assert world.plugin == {**EMPTY, "yandex_verification": UIN}
    world.plugin, world.html_ids, world.visits = dict(EMPTY), [], {555001: 7}
    go(db, cid, world)
    assert world.plugin["metrika_id"] == ""


def test_tag_manager_site_is_not_touched_by_guess(db, world):
    cid, uid = with_counter(db, world)
    wp_access(db, cid, uid, world)
    world.plugin, world.tag_manager = dict(EMPTY), True
    begin(db, cid, uid)
    go(db, cid, world)
    # счетчик может стоять внутри тег-менеджера: второй не ставим; код подтверждения безвреден и передается
    assert world.plugin == {**EMPTY, "yandex_verification": UIN}
    need = next(n for n in ss.setup_of(db, cid).needs if n["code"] == "install_code")
    assert need["reason"] == "not_determined"


@pytest.mark.parametrize("prepare, need", [
    (lambda w: None, "install_plugin"),
    (lambda w: (setattr(w, "plugin", dict(EMPTY)), setattr(w, "plugin_can_write", False)), "allow_plugin"),
    (lambda w: setattr(w, "plugin", {**EMPTY, "metrika_id": "123456"}), "plugin_other_values"),
])
def test_plugin_needs(db, world, prepare, need):
    cid, uid = with_counter(db, world)
    wp_access(db, cid, uid, world)
    prepare(world)
    before = None if world.plugin is None else dict(world.plugin)
    if before and before["metrika_id"]:
        world.on_page = lambda: []
    begin(db, cid, uid)
    go(db, cid, world)
    assert need in codes(db, cid) and world.plugin == before and world.plugin_writes == 0


@pytest.mark.parametrize("mode, statuses", [("lost", ["done"]), ("drop", ["failed", "done"]),
                                            (500, ["failed", "done"])])
def test_plugin_write_with_unknown_outcome(db, world, mode, statuses):
    cid, uid = with_counter(db, world)
    wp_access(db, cid, uid, world)
    world.plugin, world.plugin_mode = dict(EMPTY), mode
    begin(db, cid, uid)
    go(db, cid, world)
    assert [o.status for o in ops(db, cid, "install_wordpress")] == ["unknown"]
    world.plugin_mode = None
    go(db, cid, world)
    assert [o.status for o in ops(db, cid, "install_wordpress")] == statuses
    assert world.plugin["metrika_id"] == "555001" and world.plugin_writes == 1


def test_hidden_code_after_several_passes(db, world):
    cid, uid = with_counter(db, world)
    wp_access(db, cid, uid, world)
    world.plugin = dict(EMPTY)
    begin(db, cid, uid)
    go(db, cid, world)
    real, world.on_page, world.meta_tag = world.on_page, lambda: [], lambda: None  # страница отдается из кэша
    go(db, cid, world, 3)
    assert codes(db, cid) == []
    go(db, cid, world)
    assert codes(db, cid) == ["code_not_visible"] and world.plugin_writes == 1
    world.on_page = real


def test_manual_engine_gets_instruction_and_values(db, world):
    cid, uid = with_counter(db, world, engine="tilda")
    begin(db, cid, uid)
    go(db, cid, world)
    view = ss.view(db, cid)
    assert codes(db, cid) == ["install_code"] and view["channel"] == "tilda"
    assert 'ym(555001,"init"' in view["values"]["counter_code"] and "webvisor" not in view["values"]["counter_code"]
    assert view["values"]["verification_tag"] == '<meta name="yandex-verification" content="%s" />' % UIN


def test_blog_counter_set_and_undone(db, world):
    cid, uid = with_counter(db, world, engine="tilda")
    db.add(ClientBlog(client_id=cid, host="blog.client.example", verify_token="t" * 32, verified_at=now()))
    db.commit()
    begin(db, cid, uid)
    go(db, cid, world)
    assert db.scalar(select(ClientBlog.metrika_id)) == 555001
    ss.undo(db, cid, ops(db, cid, "install_blog")[0].id, user_id=uid, runner=ss.InlineRunner(), deps=world)
    db.expire_all()
    assert db.scalar(select(ClientBlog.metrika_id)) is None
    assert ops(db, cid, "install_blog")[0].status == "rolled_back"


def blog_with(db, world, number=None):
    cid, uid = with_counter(db, world, engine="tilda")
    world.counters.append({"id": 555002, "name": "Новый", "site": "client.example", "mirrors": []})
    db.add(ClientBlog(client_id=cid, host="blog.client.example", verify_token="t" * 32, verified_at=now(),
                      metrika_id=number))
    db.commit()
    begin(db, cid, uid)
    go(db, cid, world)
    return cid, uid


def moved_counter(db, world, new, hidden=False):
    """Раунд 8, п. 1: счетчик создали мы, а потом его адрес в Метрике сменили. Плагин подключают уже после этого."""
    cid, uid = make(db, world)
    db.add(ClientBlog(client_id=cid, host="blog.client.example", verify_token="t" * 32))
    db.commit()
    begin(db, cid, uid)
    go(db, cid, world)
    assert world.created == 1 and ss.site_of(db, cid).metrika_counter_id == 70001
    mine = world.counters.pop()
    (world.hidden if hidden else world.counters).append({**mine, "site": new, "mirrors": []})
    wp_access(db, cid, uid, world)
    world.plugin = dict(EMPTY)
    db.execute(update(ClientBlog).values(verified_at=now()))
    db.commit()
    go(db, cid, world, 2)
    return cid


@pytest.mark.parametrize("new, reason", [("other.example", "other_site"), ("", "site_unknown")])
def test_our_counter_moved_to_another_site_goes_nowhere(db, world, write_on, new, reason):
    cid = moved_counter(db, world, new)
    assert in_blog(db) is None and world.plugin["metrika_id"] == ""
    assert reasons(db, cid) == [reason]
    world.counters[0]["site"] = world.host  # адрес вернули: установка продолжается сама
    go(db, cid, world)
    assert in_blog(db) == 70001 and world.plugin["metrika_id"] == "70001"


def test_our_moved_counter_outside_the_list_goes_nowhere(db, world, write_on):
    cid = moved_counter(db, world, "other.example", hidden=True)
    assert in_blog(db) is None and world.plugin["metrika_id"] == "" and reasons(db, cid) == ["site_unknown"]


def test_our_new_counter_without_an_address_yet_is_ours(db, world, write_on):
    """Только что созданного счетчика нет в списке, а в одиночном ответе еще нет адреса: это задержка, а не чужой."""
    cid = moved_counter(db, world, "", hidden=True)
    assert in_blog(db) == 70001 and world.plugin["metrika_id"] == "70001" and reasons(db, cid) == []


def test_blog_gets_the_working_counter_before_the_first_visit(db, world):
    """Раунд 8, п. 4: код на главной уже стоит, визитов еще ноль. Блог ждать первого визита не должен."""
    cid, uid = with_counter(db, world, engine="tilda")
    world.engine, world.html_meta, world.html_ids, world.visits = "tilda", True, ["555001"], {555001: 0}
    db.add(ClientBlog(client_id=cid, host="blog.client.example", verify_token="t" * 32, verified_at=now()))
    db.commit()
    begin(db, cid, uid)
    go(db, cid, world)
    view = ss.view(db, cid)
    assert in_blog(db) == 555001 and view["steps"]["code"] is True
    assert view["steps"]["data"] is False and view["status"] == "active"  # «данные идут» только с визитами


@pytest.mark.parametrize("visits", [0, 5])
def test_working_code_of_a_moved_counter_does_not_go_to_the_blog(db, world, visits):
    """Код на главной есть, а счетчик в Метрике уже считает другой адрес: в блог только после визитов отсюда."""
    cid, uid = with_counter(db, world, engine="tilda")
    world.engine, world.html_meta, world.html_ids = "tilda", True, ["555001"]
    world.visits, world.domains = {555001: visits}, {"other.example": visits}
    world.counters[0].update(site="other.example", mirrors=[])
    db.add(ClientBlog(client_id=cid, host="blog.client.example", verify_token="t" * 32, verified_at=now()))
    db.commit()
    begin(db, cid, uid)
    go(db, cid, world, 2)
    assert in_blog(db) is None and ss.view(db, cid)["steps"]["code"] is True
    world.visits, world.domains = {555001: 6}, {"other.example": 5, world.host: 1}
    go(db, cid, world)
    assert in_blog(db) == 555001


def in_blog(db):
    db.expire_all()
    return db.scalar(select(ClientBlog.metrika_id))


def test_blog_follows_the_counter_we_have_put_there(db, world):
    """Отчет #1206: счетчик проекта сменили, а блог остался на прежнем номере, хотя поставили его мы."""
    cid, uid = blog_with(db, world)
    assert in_blog(db) == 555001
    choose(db, cid, world, 555002)
    go(db, cid, world)
    assert in_blog(db) == 555002
    first, second = ops(db, cid, "install_blog")
    assert (second.before, second.after) == ({"metrika_id": "555001"}, {"metrika_id": "555002"})
    go(db, cid, world)
    assert len(ops(db, cid, "install_blog")) == 2  # второй раз не пишем
    ss.undo(db, cid, second.id, user_id=uid, runner=ss.InlineRunner(), deps=world)
    assert in_blog(db) == 555001  # отмена возвращает прежний номер, а не пустое место
    begin(db, cid, uid)
    go(db, cid, world)
    assert in_blog(db) == 555002  # прежний номер по-прежнему наш: настройка снова его меняет


@pytest.mark.parametrize("before", [True, False])
def test_blog_counter_written_by_a_person_stays(db, world, before):
    cid, uid = blog_with(db, world, 777 if before else None)
    if not before:
        db.execute(update(ClientBlog).values(metrika_id=777))
        db.commit()
    choose(db, cid, world, 555002)
    go(db, cid, world, 2)
    assert in_blog(db) == 777 and len(ops(db, cid, "install_blog")) == (0 if before else 1)


@pytest.mark.parametrize("written", [True, False])
def test_blog_follows_the_counter_after_a_broken_pass(db, world, written):
    """Приемка 1403: проход оборвался на записи номера, строка осталась sent. Блог не должен застрять навсегда."""
    cid, uid = blog_with(db, world)
    if not written:
        db.execute(update(ClientBlog).values(metrika_id=None))
    db.execute(update(SiteSetupOp).where(SiteSetupOp.action == "install_blog").values(status="sent"))
    db.commit()
    choose(db, cid, world, 555002)
    go(db, cid, world, 2)
    assert in_blog(db) == 555002
    assert [o.status for o in ops(db, cid, "install_blog")] == ["done" if written else "failed", "done"]


def test_earlier_number_chosen_by_a_person_stays(db, world):
    """Мы ставили 555001, потом 555002; человек сам вернул 555001: это его выбор."""
    cid, uid = blog_with(db, world)
    choose(db, cid, world, 555002)
    go(db, cid, world)
    db.execute(update(ClientBlog).values(metrika_id=555001))
    db.commit()
    go(db, cid, world, 2)
    assert in_blog(db) == 555001


def test_blog_counter_written_back_by_a_person_after_undo_stays(db, world):
    """Нашу запись отменили, тот же номер вписал человек: он больше не наш."""
    cid, uid = blog_with(db, world)
    ss.undo(db, cid, ops(db, cid, "install_blog")[0].id, user_id=uid, runner=ss.InlineRunner(), deps=world)
    db.execute(update(ClientBlog).values(metrika_id=555001))
    db.commit()
    choose(db, cid, world, 555002)
    begin(db, cid, uid)
    go(db, cid, world)
    assert in_blog(db) == 555001


def offered(db, cid):
    return [a["code"] for a in ss.view(db, cid)["offer"]["actions"]]


def restarted(db, world, number=None):
    """Раунд 9: счетчик сменили, пока настройка стояла, и запустили ее ровно с тем, что было в списке."""
    cid, uid = blog_with(db, world, number)
    ss.stop(db, cid, user_id=uid)
    choose(db, cid, world, 555002)
    return cid, uid


def test_blog_replacement_is_offered_after_a_restart(db, world):
    cid, uid = restarted(db, world)
    view = ss.view(db, cid)
    assert (view["status"], view["blog_counter"]) == ("off", "555001")  # расхождение видно и до запуска
    assert "install_blog" in offered(db, cid)
    begin(db, cid, uid, offered(db, cid))
    go(db, cid, world, 2)
    assert in_blog(db) == 555002 and ss.view(db, cid)["blog_counter"] is None
    assert "blog_old_counter" not in codes(db, cid) and "install_blog" not in offered(db, cid)


def test_blog_replacement_waits_for_the_consent(db, world):
    """Настройку запустили старым списком или согласием клиента по ссылке: говорим о расхождении и не пишем «Готово»."""
    cid, uid = restarted(db, world)
    begin(db, cid, uid, ["webmaster_add"])
    world.html_ids, world.html_meta, world.visits = ["555002"], True, {555002: 5}
    go(db, cid, world, 3)
    view = ss.view(db, cid)
    assert in_blog(db) == 555001 and len(ops(db, cid, "install_blog")) == 1
    assert (view["status"], view["needs"], view["blog_counter"]) == ("active", [{"code": "blog_old_counter"}], "555001")
    assert view["steps"]["code"] and view["steps"]["data"]
    begin(db, cid, uid, ["webmaster_add", "install_blog"])
    go(db, cid, world)
    assert in_blog(db) == 555002 and ss.view(db, cid)["status"] == "done"


def test_empty_blog_without_the_consent_does_not_hold_the_setup(db, world):
    """Номера в блоге нет: карточка предлагает поставить его, но расхождения нет и настройка заканчивается."""
    cid, uid = with_counter(db, world, engine="tilda")
    db.add(ClientBlog(client_id=cid, host="blog.client.example", verify_token="t" * 32, verified_at=now()))
    db.commit()
    world.html_ids, world.html_meta, world.visits = ["555001"], True, {555001: 5}
    begin(db, cid, uid, ["webmaster_add"])
    go(db, cid, world, 2)
    assert codes(db, cid) == [] and ss.view(db, cid)["status"] == "done" and "install_blog" in offered(db, cid)


def waiting_blog(db, world, done=True):
    """Настройку запустили, когда блога не было; блог подключили потом, его домен еще не подтвержден."""
    cid, uid = with_counter(db, world, engine="tilda")
    if done:
        world.html_ids, world.html_meta, world.visits = ["555001"], True, {555001: 5}
    begin(db, cid, uid, ["webmaster_add"])
    go(db, cid, world, 2)
    assert ss.view(db, cid)["status"] == ("done" if done else "active")
    db.add(ClientBlog(client_id=cid, host="blog.client.example", verify_token="t" * 32))
    db.commit()
    return cid, uid


@pytest.mark.parametrize("done", [True, False])
def test_counter_reaches_the_blog_as_soon_as_its_domain_is_confirmed(db, world, done):
    """Проход 29.12: согласие взяли вместе с блогом, но настройка к тому времени закончилась (или ждала сутки)."""
    cid, uid = waiting_blog(db, world, done)
    assert "install_blog" in offered(db, cid)  # спрашиваем сразу, домена не ждем
    ss.allow_blog(db, cid, uid)
    db.execute(update(ss.SiteSetup).where(ss.SiteSetup.status == "active").values(
        next_at=func.now() + timedelta(hours=20), checks=7))
    db.commit()
    ss.on_blog_opened(db, cid)  # домен еще не подтвержден
    db.commit()
    setup = ss.setup_of(db, cid)
    assert setup.status == ("done" if done else "active") and setup.consent_actions == ["webmaster_add", "install_blog"]
    db.execute(update(ClientBlog).values(verified_at=now()))
    ss.on_blog_opened(db, cid)
    db.commit()
    db.expire_all()
    setup = ss.setup_of(db, cid)
    assert (setup.status, setup.checks) == ("active", 0) and setup.next_at <= now() < setup.deadline_at
    go(db, cid, world)
    assert in_blog(db) == 555001 and ss.view(db, cid)["status"] == ("done" if done else "active")
    assert "install_blog" not in offered(db, cid)
    log = db.scalars(select(AuditLog).where(AuditLog.action == "site_setup.allow_blog")).all()
    assert [(a.actor_user_id, a.detail["actions"]) for a in log] == [(uid, ["webmaster_add", "install_blog"])]


@pytest.mark.parametrize("case", ["no_consent", "number_of_a_person"])
def test_confirmed_domain_does_not_wake_a_finished_setup_in_vain(db, world, case):
    cid, uid = waiting_blog(db, world)
    if case == "number_of_a_person":
        ss.allow_blog(db, cid, uid)
        db.execute(update(ClientBlog).values(metrika_id=777))
    db.execute(update(ClientBlog).values(verified_at=now()))
    ss.on_blog_opened(db, cid)
    db.commit()
    assert ss.view(db, cid)["status"] == "done"


def test_consent_for_an_open_blog_wakes_the_finished_setup(db, world):
    """Домен подтвердили раньше, чем разрешили счетчик: просьба на карточке пропадает, значит номер ставим сами."""
    cid, uid = waiting_blog(db, world)
    db.execute(update(ClientBlog).values(verified_at=now()))
    ss.allow_blog(db, cid, uid)
    db.commit()
    go(db, cid, world)
    assert in_blog(db) == 555001 and ss.view(db, cid)["status"] == "done"


def test_our_old_number_in_a_returned_blog_is_replaced(db, world):
    """Блог выключали, счетчик сайта за это время сменили: разрешение уже дано, второй раз не спрашиваем."""
    cid, uid = waiting_blog(db, world)
    ss.allow_blog(db, cid, uid)
    db.execute(update(ClientBlog).values(verified_at=now()))
    ss.on_blog_opened(db, cid)
    db.commit()
    go(db, cid, world)
    db.execute(update(ClientBlog).values(verified_at=None))
    choose(db, cid, world, 555002)
    world.html_ids, world.visits = ["555002"], {555002: 5}
    go(db, cid, world, 2)
    assert in_blog(db) == 555001 and ss.view(db, cid)["status"] == "done"
    db.execute(update(ClientBlog).values(verified_at=now()))
    ss.on_blog_opened(db, cid)
    db.commit()
    go(db, cid, world)
    assert in_blog(db) == 555002


def test_domain_confirmed_while_the_last_pass_is_being_saved_is_not_lost(db, world):
    """Проход пишет done и еще не сохранил, а домен подтвердился: решаем по свежей строке, иначе номер не встал бы."""
    cid, uid = waiting_blog(db, world, done=False)
    ss.allow_blog(db, cid, uid)
    db.execute(update(ClientBlog).values(verified_at=now()))
    db.commit()
    db.execute(update(ss.SiteSetup).values(status="done", next_at=None))  # строка занята, как у конца прохода

    def confirm():
        with session_factory()() as other:
            ss.on_blog_opened(other, cid)
            other.commit()

    worker = threading.Thread(target=confirm)
    worker.start()
    with session_factory()() as watch:
        for _ in range(100):
            if watch.scalar(text("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                                 "AND wait_event_type = 'Lock'")):
                break
            watch.rollback()
            time.sleep(0.05)
        else:
            pytest.fail("подтверждение не дождалось строки настройки")
    db.commit()
    worker.join(30)
    db.expire_all()
    assert ss.setup_of(db, cid).status == "active"


@pytest.mark.parametrize("change", [{"status": "off"}, {"consent_source": "link"}, {"host": "drugoi.example"}])
def test_blog_consent_needs_the_consent_of_the_staff(db, world, change):
    cid, uid = waiting_blog(db, world)
    db.execute(update(ss.SiteSetup).values(**change))
    db.commit()
    ss.allow_blog(db, cid, uid)
    db.commit()
    assert "install_blog" not in db.scalar(select(ss.SiteSetup.consent_actions))
    assert db.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.action == "site_setup.allow_blog")) == 0


def test_blog_difference_is_said_after_what_the_site_needs(db, world):
    cid, uid = restarted(db, world)
    begin(db, cid, uid, ["webmaster_add"])
    go(db, cid, world)
    assert codes(db, cid) == ["install_code", "blog_old_counter"]


def test_finished_setup_with_an_old_number_in_the_blog_is_not_ready(db, world):
    """Так закончились настройки до раунда 9: проход их больше не берет, расхождение видно по базе."""
    cid, uid = restarted(db, world)
    begin(db, cid, uid, ["webmaster_add"])
    db.execute(update(ss.SiteSetup).values(status="done", next_at=None))
    db.commit()
    view = ss.view(db, cid)
    assert view["needs"] == [{"code": "blog_old_counter"}] and "install_blog" in offered(db, cid)
    db.execute(update(ClientBlog).values(metrika_id=555002))
    db.commit()
    assert ss.view(db, cid)["needs"] == [] and ss.view(db, cid)["blog_counter"] is None


@pytest.mark.parametrize("number", [777, 555001])
def test_number_of_a_person_is_neither_offered_nor_reported(db, world, number):
    """Номер вписал человек, в том числе тот, что раньше был счетчиком сайта: журнала о нем нет."""
    cid, uid = restarted(db, world, number)
    assert ops(db, cid, "install_blog") == []
    assert "install_blog" not in offered(db, cid) and ss.view(db, cid)["blog_counter"] is None
    begin(db, cid, uid, ["webmaster_add"])
    go(db, cid, world, 2)
    assert in_blog(db) == number and "blog_old_counter" not in codes(db, cid)


def test_blog_number_changed_by_a_person_is_no_longer_reported(db, world):
    cid, uid = restarted(db, world)
    begin(db, cid, uid, ["webmaster_add"])
    go(db, cid, world)
    db.execute(update(ClientBlog).values(metrika_id=777))
    db.commit()
    assert "blog_old_counter" in codes(db, cid)  # записал прошлый проход
    assert all(n["code"] != "blog_old_counter" for n in ss.view(db, cid)["needs"])


@pytest.mark.parametrize("closed", ["enabled", "verified_at"])
def test_closed_blog_is_not_reported(db, world, closed):
    cid, uid = restarted(db, world)
    db.execute(update(ClientBlog).values({closed: False if closed == "enabled" else None}))
    db.commit()
    begin(db, cid, uid, ["webmaster_add"])
    go(db, cid, world)
    assert "install_blog" not in offered(db, cid) and ss.view(db, cid)["blog_counter"] is None
    assert "blog_old_counter" not in codes(db, cid)


def test_blog_replacement_is_not_offered_for_a_foreign_counter(db, world):
    cid, uid = restarted(db, world)
    for c in world.counters:
        c["site"] = "other.example"
    begin(db, cid, uid, ["webmaster_add"])
    go(db, cid, world)
    assert reasons(db, cid) == ["other_site"] and "blog_old_counter" not in codes(db, cid)
    assert "install_blog" not in offered(db, cid)


def test_blog_write_broken_before_the_stop_is_settled_without_the_consent(db, world):
    cid, uid = blog_with(db, world)
    db.execute(update(SiteSetupOp).where(SiteSetupOp.action == "install_blog").values(status="sent"))
    db.commit()
    ss.stop(db, cid, user_id=uid)
    choose(db, cid, world, 555002)
    begin(db, cid, uid, ["webmaster_add"])
    go(db, cid, world)
    assert [o.status for o in ops(db, cid, "install_blog")] == ["done"] and "blog_old_counter" in codes(db, cid)


def test_working_code_of_a_foreign_counter_is_explained_to_the_staff(db, world):
    """Раунд 8, остаток: код работает, адрес в Метрике чужой. Код не просим, шаг не снимаем, клиент этого не видит."""
    cid, uid = with_counter(db, world, engine="tilda")
    world.engine, world.html_meta, world.html_ids = "tilda", True, ["555001"]
    world.counters[0].update(site="other.example", mirrors=[])
    begin(db, cid, uid)
    go(db, cid, world, 2)
    assert codes(db, cid) == ["counter_other_address"]
    assert ss.view(db, cid)["steps"]["code"] is True and ss.view(db, cid)["status"] == "active"
    state = access_site.page_state(db, cid)
    assert state["code"] == {"status": "done"} and not state["checking"]
    world.visits, world.domains = {555001: 3}, {world.host: 3}
    go(db, cid, world)
    assert codes(db, cid) == [] and ss.view(db, cid)["steps"]["data"] is True


def test_silent_metrika_is_not_told_as_no_visits(db, world, monkeypatch):
    """Визиты прочитать не удалось: «посещений отсюда пока не видно» было бы выдумкой."""
    cid, uid = with_counter(db, world, engine="tilda")
    world.html_meta, world.html_ids = True, ["555001"]
    world.counters[0].update(site="other.example", mirrors=[])

    def silent(*a):
        raise ApiError("unavailable")

    monkeypatch.setattr(world, "metrika_totals", silent)
    begin(db, cid, uid)
    go(db, cid, world, 2)
    assert codes(db, cid) == [] and ss.view(db, cid)["status"] == "active"


def test_empty_verification_tag_is_replaced_not_doubled(db, world):
    """Отчет #1206: пустой метатег не считаем кодом, но просим заменить: второй такой тег рядом с ним мешает."""
    cid, uid = with_counter(db, world, engine="tilda")
    scan = world.probe
    world.probe = lambda url: {**scan(url), "yandex_tag_empty": True}
    begin(db, cid, uid)
    go(db, cid, world)
    need = ss.setup_of(db, cid).needs[0]
    assert (need["code"], need["tag"], need["empty_tag"], world.started) == ("install_code", True, True, 0)
    world.html_meta = "other"  # рядом с пустым поставили второй, Яндекс его не принял
    go(db, cid, world)
    assert next(n for n in ss.setup_of(db, cid).needs if n["code"] == "webmaster_other_code")["empty_tag"] is True


@pytest.mark.parametrize("method", ["metrika_counters", "webmaster_hosts"])
@pytest.mark.parametrize("code, counted", [("unavailable", True), ("rate_limited", True), ("forbidden", False)])
def test_temporary_yandex_refusal_reaches_job_health(db, world, write_on, monkeypatch, method, code, counted):
    """Issue #1811: временный отказ Яндекса проход переживает молча, но для `job_health` он не удался."""
    cid, uid = make(db, world)
    begin(db, cid, uid)
    monkeypatch.setattr(ss, "passes", job_health.Passes())

    def refuse(*_a, **_kw):
        raise ApiError(code)

    monkeypatch.setattr(world, method, refuse)
    assert go(db, cid, world) == "ok"
    if counted:
        with pytest.raises(job_health.AllFailed):
            ss.passes.take()
    else:
        assert ss.passes.take() == 1
