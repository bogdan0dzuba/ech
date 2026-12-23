"""Настройка сайта под ключ (Issue #1207): ядро против поддельных Яндекса, WordPress и GitHub с настоящим состоянием.

База настоящая (PostgreSQL), часы настоящие: проход, который запомнил бы время до обнаружения (замечание к PR 1215),
здесь не сошелся бы. Главные утверждения: без согласия ни одной внешней записи; один счетчик при обрыве на любом шаге и
при двух запусках сразу; неизвестный исход решает чтение; отмена не зависит от согласия и возвращает только свое."""
import base64
import json
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from types import SimpleNamespace

import httpx
import pytest
from fake_github import REPO, TOKEN, FakeGitHub
from helpers import FakeGateway
from sqlalchemy import event, func, select, text, update
from sqlalchemy.orm import Session
from test_person_locks import until_waits
from test_publisher import make_client

from echo_api import access_site, connections, repo_access, site_check, site_probe
from echo_api import github_app as app_gh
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
    from types import SimpleNamespace

    return SimpleNamespace(app_password_uuid=None, can_reconcile=True, problem=None)


def repo_row(db, cid, uid):
    db.add(RepoAccess(client_id=cid, provider="github", method="token", repo=REPO, status="active", token_last4="A1A1",
                      token_enc=repo_access._encrypt(cid, REPO, TOKEN), consented_at=now(), created_by=uid))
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


@pytest.mark.parametrize("change", ["stop", "site", "hold", "consent"])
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


# ---------- репозиторий ----------

PAGE = b"<!doctype html>\n<html>\n  <head>\n    <title>x</title>\n  </head>\n  <body></body>\n</html>\n"


def repo_site(db, world):
    cid, uid = with_counter(db, world, engine="static")
    repo_row(db, cid, uid)
    world.github.foreign_file("index.html", PAGE)
    world.engine = "static"
    return cid, uid


def test_repo_needs_its_own_consent(db, world):
    cid, uid = repo_site(db, world)
    begin(db, cid, uid)
    go(db, cid, world, 2)
    assert "install_code" in codes(db, cid) and world.github.writes() == []


def test_repo_pull_request_and_undo_before_merge(db, world):
    cid, uid = repo_site(db, world)
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world, 2)
    assert codes(db, cid) == ["approve_repo_pr"] and len(world.github.prs) == 1 and world.github.merges == []
    head = world.github.prs[1]["head"]
    text = world.github.branches[head]["files"]["index.html"].decode()
    assert 'ym(555001,"init"' in text and UIN in text and text.index(site_template.END) < text.index("</head>")
    assert head.startswith("echo-setup/") and world.template() == PAGE.decode()
    op = ops(db, cid, "install_repo")[0]
    ss.undo(db, cid, op.id, user_id=uid, runner=ss.InlineRunner(), deps=world)
    assert world.github.prs[1]["state"] == "closed" and head not in world.github.branches
    assert ops(db, cid, "install_repo")[0].status == "rolled_back"


def test_repo_merged_then_undo_opens_removal(db, world):
    cid, uid = repo_site(db, world)
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world)
    world.github.merge(1)
    go(db, cid, world)
    assert ss.view(db, cid)["steps"] == {"counter": True, "webmaster": True, "code": True, "data": False}
    ss.undo(db, cid, ops(db, cid, "install_repo")[0].id, user_id=uid, runner=ss.InlineRunner(), deps=world)
    world.github.merge(2)
    assert world.template() == PAGE.decode()
    assert ss.view(db, cid)["journal"][0]["undo_pull"] == 2


def test_undo_does_not_touch_another_repository(db, world):
    """Репозиторий в кабинете сменили: отмена не ищет наш запрос в чужом месте."""
    cid, uid = repo_site(db, world)
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world)
    db.execute(update(RepoAccess).values(repo="owner/other",
                                         token_enc=repo_access._encrypt(cid, "owner/other", TOKEN)))
    db.commit()
    before = len(world.github.writes())
    op = undo(db, world, cid, uid, ops(db, cid, "install_repo")[0].id)
    assert (op.status, op.error) == ("done", "no_access") and len(world.github.writes()) == before


@pytest.mark.parametrize("rx, method", [(r"/git/refs$", "POST"), (r"/contents/", "PUT"), (r"/pulls$", "POST")])
def test_repo_break_at_every_step_gives_one_pull(db, world, rx, method):
    cid, uid = repo_site(db, world)
    begin(db, cid, uid, [*ALL, "install_repo"])
    world.github.fail_after = [(method, rx, 502)]
    go(db, cid, world)
    assert ops(db, cid, "install_repo")[0].status == "unknown"
    world.github.fail_after = []
    go(db, cid, world)
    assert len(world.github.prs) == 1 and [o.status for o in ops(db, cid, "install_repo")] == ["done"]


@pytest.mark.parametrize("files", [{}, {"a/index.html": PAGE, "b/index.html": PAGE}, {"app/layout.tsx": PAGE}])
def test_unclear_template_is_left_to_the_person(db, world, files):
    cid, uid = with_counter(db, world, engine="static")
    repo_row(db, cid, uid)
    for path, data in files.items():
        world.github.foreign_file(path, data)
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world)
    need = next(n for n in ss.setup_of(db, cid).needs if n["code"] == "install_code")
    assert need["reason"] == "template_unclear" and world.github.writes() == [] and ops(db, cid, "install_repo") == []


def test_repo_declined_pull_is_not_sent_again(db, world):
    cid, uid = repo_site(db, world)
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world)
    world.github.close(1)
    go(db, cid, world, 2)
    assert len(world.github.prs) == 1 and "install_code" in codes(db, cid)


def test_template_block_round_trip():
    for page in (PAGE.decode(), PAGE.decode().replace("\n", "\r\n"), "<head></head>"):
        code = site_template.block("555001", UIN, "index.html")
        changed = site_template.insert(page, code)
        assert "{{" not in changed and "{%" not in changed
        back = site_template.remove(changed, code)
        assert back == page or (page == "<head></head>" and back.replace("\n", "") == page)
    assert "<script is:inline>" in site_template.block("555001", "", "src/layouts/Base.astro")
    with pytest.raises(site_template.TemplateError, match="changed_since"):
        site_template.remove(changed.replace("555001", "555002"), code)


# ---------- отмена ----------

def installed(db, world):
    cid, uid = with_counter(db, world)
    wp_access(db, cid, uid, world)
    world.plugin = {**EMPTY, "google_verification": "g" * 30}
    begin(db, cid, uid)
    go(db, cid, world)
    assert world.plugin["metrika_id"] == "555001"
    return cid, uid, ops(db, cid, "install_wordpress")[0].id


def undo(db, world, cid, uid, op_id):
    ss.undo(db, cid, op_id, user_id=uid, runner=ss.InlineRunner(), deps=world)
    db.expire_all()
    return db.get(SiteSetupOp, op_id)


@pytest.mark.parametrize("state", ["active", "stopped", "expired"])
def test_undo_restores_previous_and_does_not_depend_on_consent(db, world, state):
    cid, uid, op_id = installed(db, world)
    if state == "stopped":
        ss.stop(db, cid, user_id=uid)
    elif state == "expired":
        db.execute(update(SiteSetup).values(deadline_at=func.now() - timedelta(days=1)))
        db.commit()
        go(db, cid, world)
        assert ss.setup_of(db, cid).status == "expired"
    op = undo(db, world, cid, uid, op_id)
    assert op.status == "rolled_back" and world.plugin == {**EMPTY, "google_verification": "g" * 30}
    assert ss.run(cid, world) == "skipped" and world.plugin["metrika_id"] == ""  # сам обратно не ставит
    assert ss.site_of(db, cid).metrika_counter_id == 555001 and world.hosts  # счетчик и сайт у клиента остаются


def test_undo_keeps_what_the_person_changed(db, world):
    cid, uid, op_id = installed(db, world)
    world.plugin["metrika_id"] = "777777"
    op = undo(db, world, cid, uid, op_id)
    assert (op.status, op.error) == ("done", "changed_since") and world.plugin["metrika_id"] == "777777"


@pytest.mark.parametrize("mode, status, error", [("lost", "rolled_back", None), ("drop", "done", "undo_unavailable"),
                                                 (503, "done", "undo_unavailable")])
def test_undo_with_unknown_outcome_reads_again(db, world, mode, status, error):
    cid, uid, op_id = installed(db, world)
    world.plugin_mode = mode
    op = undo(db, world, cid, uid, op_id)
    assert (op.status, op.error) == (status, error)
    world.plugin_mode = None
    if status == "done":
        assert undo(db, world, cid, uid, op_id).status == "rolled_back"


def test_only_the_last_change_is_undone(db, world):
    """Поверх первой записи легла вторая: прежние значения первой уже не те, что вернет отмена."""
    cid, uid, op_id = installed(db, world)
    world.plugin = dict(EMPTY)
    go(db, cid, world)
    last = ops(db, cid, "install_wordpress")[-1]
    assert last.id != op_id
    with pytest.raises(ss.Refused, match="not_last"):
        undo(db, world, cid, uid, op_id)
    assert undo(db, world, cid, uid, last.id).status == "rolled_back"


def test_undo_refusals(db, world, write_on):
    cid, uid, op_id = installed(db, world)
    created = [o for o in ops(db, cid, "webmaster_add")][0]
    for target, code in ((created.id, "not_undoable"), (uuid.uuid4(), "not_found"), ("x", "not_found")):
        with pytest.raises(ss.Refused, match=code):
            undo(db, world, cid, uid, target)
    lease = ss._take_lease(db, ss.site_of(db, cid).id)
    with pytest.raises(ss.Refused, match="busy"):
        undo(db, world, cid, uid, op_id)
    ss._drop_lease(db, ss.site_of(db, cid).id, lease)
    with session_factory()() as s:
        s.execute(update(Site).where(Site.client_id == cid).values(url="https://new.example"))
        s.commit()
    with pytest.raises(ss.Refused, match="site_changed"):
        undo(db, world, cid, uid, op_id)


def test_undo_interrupted_by_restart_can_be_continued(db, world):
    cid, uid, op_id = installed(db, world)
    db.execute(update(SiteSetupOp).where(SiteSetupOp.id == op_id).values(status="rolling_back"))
    db.commit()
    with pytest.raises(ss.Refused, match="wrong_state"):
        undo(db, world, cid, uid, op_id)
    db.execute(update(SiteSetupOp).where(SiteSetupOp.id == op_id).values(updated_at=func.now() - timedelta(minutes=20)))
    db.commit()
    assert undo(db, world, cid, uid, op_id).status == "rolled_back"


# ---------- перемены посреди прохода ----------

def aside(action):
    """Человек действует в своей сессии, пока проход ждет ответа."""
    with session_factory()() as s:
        action(s)
        s.commit()


def during(world, name, action, after=True):
    """Один раз выполнить action во время вызова name (после его ответа или до)."""
    real = getattr(world, name)

    def call(*a, **k):
        setattr(world, name, real)
        if not after:
            action()
        out = real(*a, **k)
        if after:
            action()
        return out

    setattr(world, name, call)


def ready(db, world):
    """Все готово, осталось увидеть код и числа: проход закончился бы «готово»."""
    cid, uid = with_counter(db, world)
    world.hosts["https:client.example:443"] = "VERIFIED"
    world.html_ids, world.visits = ["555001"], {555001: 9}
    begin(db, cid, uid)
    return cid, uid


def test_counter_changed_during_the_pass_gets_no_marks_of_the_old_one(db, world):
    cid, _ = ready(db, world)

    def change(s):
        s.execute(update(Site).where(Site.client_id == cid).values(metrika_counter_id=999999))
        ss.nudge(s, cid, counter_changed=True)

    during(world, "metrika_totals", lambda: aside(change))
    go(db, cid, world)
    view = ss.view(db, cid)
    assert (view["steps"]["data"], view["steps"]["code"], view["status"]) == (False, False, "active")
    assert ss.setup_of(db, cid).next_at <= now() and ("metrika",) not in world.collected


def test_counter_changed_without_a_nudge_is_noticed_too(db, world):
    cid, _ = ready(db, world)
    during(world, "metrika_totals", lambda: aside(
        lambda s: s.execute(update(Site).where(Site.client_id == cid).values(metrika_counter_id=999999))))
    go(db, cid, world)
    setup = ss.setup_of(db, cid)
    assert (setup.data_seen_at, setup.code_seen_at, setup.status) == (None, None, "active") and setup.next_at <= now()


def test_account_changed_during_the_pass_gets_nothing_of_the_old_one(db, world):
    """Ответ прежнего аккаунта о Вебмастере и числах к новому не относится."""
    cid, uid = with_counter(db, world)
    world.hosts["https:client.example:443"] = "VERIFIED"
    begin(db, cid, uid)

    def other():
        aside(lambda s: connections.save_tokens(s, cid, uid, "ya-another", y.Tokens("tok-b", "ref", 9999999999, WRITE)))
        world.hosts.clear()  # в новом аккаунте сайта нет

    during(world, "webmaster_verification", other)
    assert go(db, cid, world) == "stopped"
    assert ss.view(db, cid)["steps"]["webmaster"] is False and ss.setup_of(db, cid).next_at <= now()
    go(db, cid, world)
    assert world.added == 1 and ss.site_of(db, cid).wm_state == "NONE"  # в новом аккаунте сайт добавлен заново


@pytest.mark.parametrize("change", ["account", "revoke"])
def test_account_changed_before_the_end_does_not_finish(db, world, change):
    cid, uid = ready(db, world)
    during(world, "metrika_totals", lambda: aside(
        lambda s: connections.revoke(s, cid) if change == "revoke" else
        connections.save_tokens(s, cid, uid, "ya-another", y.Tokens("tok-b", "ref", 9999999999, WRITE))))
    go(db, cid, world)
    setup = ss.setup_of(db, cid)
    assert (setup.data_seen_at, setup.status) == (None, "active") and setup.next_at <= now()


def test_consent_changed_during_the_pass_runs_again_at_once(db, world):
    cid, uid = ready(db, world)
    during(world, "metrika_totals", lambda: aside(lambda s: begin(s, cid, uid, ["install_wordpress"])))
    go(db, cid, world)
    setup = ss.setup_of(db, cid)
    assert (setup.data_seen_at, setup.status) == (None, "active") and setup.next_at <= now()


def test_nudge_during_the_pass_is_not_lost(db, world):
    cid, uid = with_counter(db, world)
    begin(db, cid, uid)
    during(world, "metrika_totals", lambda: aside(lambda s: ss.nudge(s, cid)), after=False)
    go(db, cid, world)
    assert ss.setup_of(db, cid).next_at <= now()
    go(db, cid, world)
    assert ss.setup_of(db, cid).next_at > now() + timedelta(seconds=30)  # без повода пауза обычная


def test_nudge_during_a_broken_pass_is_not_lost(db, world, monkeypatch):
    cid, uid = with_counter(db, world)
    begin(db, cid, uid)

    def broken(self):
        aside(lambda s: ss.nudge(s, cid))
        raise RuntimeError("обрыв")

    with monkeypatch.context() as m:
        m.setattr(ss.Pass, "webmaster", broken)
        go(db, cid, world)
    assert ss.setup_of(db, cid).next_at <= now()
    with monkeypatch.context() as m:
        m.setattr(ss.Pass, "webmaster", lambda self: 1 / 0)
        go(db, cid, world)
    assert ss.setup_of(db, cid).next_at > now()


def test_nudge_with_a_new_counter_reopens_a_finished_setup(db, world):
    cid, _ = ready(db, world)
    go(db, cid, world)
    assert ss.view(db, cid)["status"] == "done"
    ss.nudge(db, cid)
    db.commit()
    assert ss.view(db, cid)["status"] == "done"  # счетчик прежний: заново не наблюдаем
    ss.nudge(db, cid, counter_changed=True)
    db.commit()
    setup = ss.setup_of(db, cid)
    assert (setup.status, setup.code_seen_at, setup.data_seen_at) == ("active", None, None)
    assert setup.deadline_at > now() + timedelta(days=1) and setup.next_at <= now()


def test_link_that_replaces_the_counter_reopens_a_finished_setup(db, world):
    """Подключение начали заново (forget), клиент дал доступ новой ссылкой: отметки прежнего счетчика сняты."""
    cid, uid = ready(db, world)
    go(db, cid, world)
    assert ss.view(db, cid)["status"] == "done"
    db.execute(update(Connection).values(status="needs_action"))
    site = ss.site_of(db, cid)
    assert ss.access_providers.forget(db, site, connections.get(db, cid))
    db.commit()
    setup = ss.setup_of(db, cid)
    assert (setup.status, setup.code_seen_at, setup.data_seen_at) == ("active", None, None)
    db.execute(update(SiteProbe).values(result=None))  # на сайте уже не прежний код
    db.execute(update(SiteSetup).values(status="done", next_at=None, code_seen_at=now(), data_seen_at=now()))
    db.commit()
    found = ss.access_providers.Found(y.Tokens("t3", "r3", 9999999999, READ), "ya-client", {
        "metrika_counter_id": [{"id": 888001, "name": "Новый", "site": world.host, "mirrors": []}],
        "webmaster_host_id": []})
    ss.access_providers.save(db, "yandex", found, cid, db.get(AppUser, uid), connections.get(db, cid), site, True)
    db.commit()
    db.expire_all()
    setup = ss.setup_of(db, cid)
    assert ss.site_of(db, cid).metrika_counter_id == 888001
    assert (setup.status, setup.code_seen_at, setup.data_seen_at) == ("active", None, None)


def test_done_needs_rights_and_no_open_questions(db, world):
    """Числа идут, но права в Вебмастере не подтверждены или человек еще нужен: это не «готово»."""
    cid, _ = ready(db, world)
    world.hosts["https:client.example:443"], world.html_meta = "IN_PROGRESS", True
    go(db, cid, world)
    view = ss.view(db, cid)
    assert view["steps"]["data"] is True and codes(db, cid) == [] and view["status"] == "active"


def test_done_waits_for_a_person(db, world, monkeypatch):
    cid, _ = ready(db, world)
    keep = ss.Pass.webmaster

    def webmaster(self):
        keep(self)
        self.need("webmaster_other_code")

    monkeypatch.setattr(ss.Pass, "webmaster", webmaster)
    go(db, cid, world)
    assert ss.view(db, cid)["steps"]["data"] is True and ss.view(db, cid)["status"] == "active"


# ---------- счетчик записывается в сайт один раз и только туда ----------

def pass_of(db, cid, world):
    again(db, cid)
    run = ss._begin(cid, world)
    assert run.connect()
    return run


def test_attach_keeps_the_choice_of_a_person(db, world):
    cid, uid = make(db, world)
    begin(db, cid, uid)
    run = pass_of(db, cid, world)
    db.execute(update(Site).where(Site.client_id == cid).values(metrika_counter_id=777777))
    db.commit()
    run.attach(70001)
    db.expire_all()
    assert ss.site_of(db, cid).metrika_counter_id == 777777


@pytest.mark.parametrize("change", ["site", "account"])
def test_attach_stops_when_the_site_or_account_changed(db, world, change):
    cid, uid = make(db, world)
    begin(db, cid, uid)
    run = pass_of(db, cid, world)
    if change == "site":
        db.execute(update(Site).where(Site.client_id == cid).values(url="https://new.example"))
        db.commit()
    else:
        connections.save_tokens(db, cid, uid, "ya-another", y.Tokens("tok-b", "ref", 9999999999, WRITE))
    with pytest.raises(ss.Stopped):
        run.attach(70001)
    db.expire_all()
    assert ss.site_of(db, cid).metrika_counter_id is None


def test_attach_resets_goals_of_the_previous_counter(db, world, monkeypatch):
    cid, uid = make(db, world)
    begin(db, cid, uid)
    seen = []
    monkeypatch.setattr(ss.lead_goals, "reset_on_counter_change", lambda site, counter: seen.append(counter))
    pass_of(db, cid, world).attach(70001)
    db.expire_all()
    assert seen == [70001] and ss.site_of(db, cid).metrika_counter_id == 70001


def created_then_broken(db, world, monkeypatch):
    """Счетчик создан и записан в журнал, проход оборвался до записи в сайт, а список Яндекса его еще не показывает."""
    cid, uid = make(db, world)
    begin(db, cid, uid)
    with monkeypatch.context() as m:
        m.setattr(ss.Pass, "attach", lambda self, *a: 1 / 0)
        go(db, cid, world)
    assert [o.status for o in ops(db, cid, "counter_create")] == ["done"]
    world.counters = []
    return cid, uid


def test_created_counter_is_taken_from_the_journal_while_the_list_lags(db, world, write_on, monkeypatch):
    cid, _ = created_then_broken(db, world, monkeypatch)
    go(db, cid, world)
    assert world.created == 1 and ss.site_of(db, cid).metrika_counter_id == 70001


def test_journal_is_believed_until_a_person_presses_again(db, world, write_on, monkeypatch):
    """Обход вернулся через полчаса, а в списке счетчика все нет: без нового нажатия второй не создаем."""
    cid, _ = created_then_broken(db, world, monkeypatch)
    past = func.now() - timedelta(minutes=30)
    db.execute(update(SiteSetupOp).values(created_at=past))
    db.execute(update(SiteSetup).values(consent_at=past - timedelta(minutes=1)))
    db.commit()
    go(db, cid, world)
    assert world.created == 1 and ss.site_of(db, cid).metrika_counter_id == 70001


def test_pressing_again_at_once_does_not_create_a_second_counter(db, world, write_on, monkeypatch):
    """Нажали кнопку еще раз сразу после обрыва: список Яндекса мог просто не обновиться."""
    cid, uid = created_then_broken(db, world, monkeypatch)
    begin(db, cid, uid)
    go(db, cid, world)
    assert world.created == 1 and ss.site_of(db, cid).metrika_counter_id == 70001


def test_counter_deleted_by_a_person_is_not_revived(db, world, write_on, monkeypatch):
    """После нового нажатия и четверти часа список Яндекса главнее журнала."""
    cid, uid = created_then_broken(db, world, monkeypatch)
    db.execute(update(SiteSetupOp).values(created_at=func.now() - timedelta(minutes=20)))
    db.commit()
    begin(db, cid, uid)
    go(db, cid, world)
    assert world.created == 2 and ss.site_of(db, cid).metrika_counter_id == 70002


def test_counter_created_in_another_account_is_not_taken(db, world, write_on, monkeypatch):
    cid, uid = created_then_broken(db, world, monkeypatch)
    connections.save_tokens(db, cid, uid, "ya-another", y.Tokens("tok-b", "ref", 9999999999, WRITE))
    go(db, cid, world)
    assert ss.site_of(db, cid).metrika_counter_id != 70001


def test_webmaster_site_changed_during_the_call_is_kept(db, world):
    cid, uid = with_counter(db, world)
    world.hosts["https:client.example:443"] = "VERIFIED"
    begin(db, cid, uid)
    during(world, "webmaster_verification", lambda: aside(lambda s: s.execute(
        update(Site).where(Site.client_id == cid).values(webmaster_host_id="https:www.client.example:443"))))
    assert go(db, cid, world) == "stopped"
    site = ss.site_of(db, cid)
    assert (site.webmaster_host_id, site.wm_state) == ("https:www.client.example:443", None)


def test_guard_needs_our_own_lease(db, world):
    """Аренду забрал другой запуск (наш завис дольше 15 минут): писать дальше нельзя."""
    cid, uid = with_counter(db, world)
    begin(db, cid, uid)
    run = pass_of(db, cid, world)
    run.guard("webmaster_add")
    db.execute(update(SiteSetup).values(lease_token=uuid.uuid4()))
    db.commit()
    with pytest.raises(ss.Stopped):
        run.guard("webmaster_add")


# ---------- Вебмастер: код подтверждения ----------

@pytest.mark.parametrize("uin", [None, '"><script>', "abc def", "x" * 200])
def test_strange_verification_code_is_never_installed(db, world, monkeypatch, uin):
    cid, uid = with_counter(db, world)
    wp_access(db, cid, uid, world)
    world.plugin = dict(EMPTY)
    monkeypatch.setattr(world, "webmaster_verification",
                        lambda t, h: {"state": "NONE", "method": None, "uin": uin, "fail_reason": None})
    begin(db, cid, uid)
    go(db, cid, world)
    assert world.plugin["yandex_verification"] == ""


def test_repo_request_waits_for_the_verification_code(db, world, monkeypatch):
    """Кода Вебмастера еще нет: не отправляем запрос только со счетчиком, чтобы не просить принять второй."""
    cid, uid = repo_site(db, world)
    begin(db, cid, uid, [*ALL, "install_repo"])
    with monkeypatch.context() as m:
        m.setattr(world, "webmaster_verification",
                  lambda t, h: {"state": "NONE", "method": None, "uin": None, "fail_reason": None})
        go(db, cid, world)
        assert world.github.writes() == []
    go(db, cid, world)
    assert len(world.github.prs) == 1 and UIN in ops(db, cid, "install_repo")[0].after["code"]


# ---------- отказ плагина и честная отмена ----------

def test_plugin_refusing_writes_asks_a_person(db, world):
    """Читать дают, а запись режет защита сайта: две попытки, дальше просьба вписать номера, а не тишина."""
    cid, uid = with_counter(db, world)
    wp_access(db, cid, uid, world)
    world.plugin, world.plugin_mode = dict(EMPTY), 403
    begin(db, cid, uid)
    go(db, cid, world, 5)
    assert codes(db, cid) == ["plugin_blocked"]
    assert [o.status for o in ops(db, cid, "install_wordpress")] == ["failed"] * ss.REFUSALS
    world.plugin_mode = None
    begin(db, cid, uid)  # человек нажал «Проверить»: пробуем снова
    go(db, cid, world)
    assert world.plugin["metrika_id"] == "555001" and codes(db, cid) == []


def refusing(world, me, plugin=401):
    """Плагин не узнает пароль; что при этом отвечает сам WordPress, задает me."""
    asked = []

    def answer(request):
        asked.append(request.url.path.rsplit("/", 1)[-1])
        if asked[-1] == "me":
            if me is None:
                raise httpx.ConnectTimeout("сеть")
            return me
        return httpx.Response(plugin, json={"code": "incorrect_password"})

    world.wp = answer
    return asked


@pytest.mark.parametrize("code, reason", [
    ("incorrect_password", "credentials"), ("rest_not_logged_in", "not_logged_in")])
def test_refused_wordpress_password_is_a_lost_access(db, world, code, reason):
    """Раунд 13, п. 4: отказ подтвердил сам WordPress. Это видят кабинет, публикатор и ссылка, а не только настройка."""
    cid, uid = with_counter(db, world)
    wp_access(db, cid, uid, world)
    asked = refusing(world, httpx.Response(401, json={"code": code}))
    begin(db, cid, uid)
    go(db, cid, world)
    row = wpc.get(db, cid)
    assert (row.status, row.reason) == ("needs_action", reason) and codes(db, cid) == ["reconnect_wordpress"]
    assert wpc.load(db, cid) is None
    seen = len(asked)
    go(db, cid, world, 2)  # дальше пароль, который не приняли, не шлем и плагин ставить не просим
    assert len(asked) == seen and codes(db, cid) == ["reconnect_wordpress"]
    assert db.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.action == "wordpress.lost")) == 1
    del world.wp
    world.plugin = dict(EMPTY)
    wp_access(db, cid, uid, world)
    go(db, cid, world)
    assert world.plugin["metrika_id"] == "555001" and codes(db, cid) == []


@pytest.mark.parametrize("me", [
    None, httpx.Response(503), httpx.Response(200, json={"capabilities": {"publish_posts": True}}),
    httpx.Response(401, html="<h1>401</h1>"), httpx.Response(401)])
def test_unconfirmed_refusal_keeps_the_access(db, world, me):
    """Сеть, сбой сайта, пароль хостинга на весь сайт или защита адреса плагина: доступ работает, повторы
    разбирает человек."""
    cid, uid = with_counter(db, world)
    wp_access(db, cid, uid, world)
    refusing(world, me)
    begin(db, cid, uid)
    go(db, cid, world)
    assert wpc.get(db, cid).status == "active" and codes(db, cid) == []
    go(db, cid, world, ss.HIDDEN_AFTER + 1)
    assert wpc.get(db, cid).status == "active" and codes(db, cid) == ["plugin_blocked"]


def test_plugin_refusals_are_forgotten_in_a_day(db, world):
    cid, uid = with_counter(db, world)
    wp_access(db, cid, uid, world)
    world.plugin, world.plugin_mode = dict(EMPTY), 403
    begin(db, cid, uid)
    go(db, cid, world, 3)
    world.plugin_mode = None
    past = func.now() - timedelta(hours=25)
    db.execute(update(SiteSetupOp).values(created_at=past))
    db.execute(update(SiteSetup).values(consent_at=past - timedelta(hours=1)))
    db.commit()
    go(db, cid, world)
    assert world.plugin["metrika_id"] == "555001"


def test_plugin_that_stored_something_else_is_checked_again(db, world):
    """Плагин ответил «записано», а значения другие: это не «сделано», решает следующее чтение."""
    cid, uid = with_counter(db, world)
    wp_access(db, cid, uid, world)
    world.plugin, real = dict(EMPTY), world.wp

    def trimmed(request):
        if request.method == "GET":
            return real(request)
        return httpx.Response(200, json={"plugin": "echo-ai-connect", "version": "1.0.0", "values": world.plugin,
                                         "can_write": True})

    world.wp = trimmed
    begin(db, cid, uid)
    go(db, cid, world)
    op = ops(db, cid, "install_wordpress")[0]
    assert (op.status, op.error) == ("unknown", "mismatch")


def test_answer_of_another_program_is_not_our_plugin(db, world):
    """Адрес отвечает, но это не наш плагин: не пишем; повторяется раз за разом: просим человека."""
    cid, uid = with_counter(db, world)
    wp_access(db, cid, uid, world)
    asked = []

    def other(request):
        asked.append(request.method)
        return httpx.Response(200, json={"plugin": "other", "version": "1.0.0", "values": EMPTY, "can_write": True})

    world.wp = other
    begin(db, cid, uid)
    go(db, cid, world)
    assert codes(db, cid) == []
    go(db, cid, world, ss.HIDDEN_AFTER + 1)
    assert codes(db, cid) == ["plugin_blocked"] and set(asked) == {"GET"} and ops(db, cid, "install_wordpress") == []


def closed(request):
    return httpx.Response(404, text="<html>Not found</html>")


def test_undo_with_a_silent_plugin_believes_the_page(db, world):
    """REST API закрыли, плагин работает и код выводит: это не отмена. Плагин удалили: код ушел вместе с ним."""
    cid, uid, op_id = installed(db, world)
    world.wp = closed
    op = undo(db, world, cid, uid, op_id)
    assert (op.status, op.error) == ("done", "plugin_silent")
    world.probe_status = "unavailable"
    op = undo(db, world, cid, uid, op_id)
    assert (op.status, op.error) == ("done", "undo_unavailable")
    world.probe_status, world.plugin = "ok", None
    assert undo(db, world, cid, uid, op_id).status == "rolled_back"


def test_undo_with_a_silent_plugin_sees_the_tag_too(db, world):
    cid, uid, op_id = installed(db, world)
    world.wp, world.on_page = closed, lambda: []
    assert undo(db, world, cid, uid, op_id).error == "plugin_silent"  # счетчика нет, метатег подтверждения остался


def test_undo_with_a_silent_plugin_sees_the_counter_too(db, world):
    cid, uid, op_id = installed(db, world)
    world.wp, world.meta_tag = closed, lambda: None
    assert undo(db, world, cid, uid, op_id).error == "plugin_silent"


def test_undo_with_a_silent_plugin_waits_for_a_free_probe(db, world, monkeypatch):
    cid, uid, op_id = installed(db, world)
    world.wp = closed
    monkeypatch.setattr(site_check, "try_acquire", lambda: False)
    monkeypatch.setattr(site_check, "release", lambda: pytest.fail("чужое место не освобождаем"))
    assert undo(db, world, cid, uid, op_id).error == "undo_unavailable"


def test_undo_returns_only_our_values(db, world):
    """Человек после нас вписал код Google: отмена его не трогает и не считает помехой."""
    cid, uid, op_id = installed(db, world)
    world.plugin["google_verification"] = "h" * 30
    assert undo(db, world, cid, uid, op_id).status == "rolled_back"
    assert world.plugin == {**EMPTY, "google_verification": "h" * 30}


def test_lost_reply_is_settled_by_our_values_only(db, world):
    cid, uid = with_counter(db, world)
    wp_access(db, cid, uid, world)
    world.plugin, world.plugin_mode = dict(EMPTY), "lost"
    begin(db, cid, uid)
    go(db, cid, world)
    world.plugin_mode, world.plugin["google_verification"] = None, "h" * 30
    go(db, cid, world)
    assert [o.status for o in ops(db, cid, "install_wordpress")] == ["done"]


# ---------- репозиторий: принятая вставка без нужного значения ----------

NO_WEBMASTER = "login:info metrika:read webmaster:hostinfo"


def test_repo_code_is_replaced_when_the_rights_came_later(db, world):
    """Приняли запрос только со счетчиком, право Вебмастера дали потом: просим принять замену, а не чистить кэш."""
    cid, uid = repo_site(db, world)
    connections.save_tokens(db, cid, uid, "ya-kuhni", y.Tokens("t", "ref", 9999999999, NO_WEBMASTER))
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world)
    assert UIN not in ops(db, cid, "install_repo")[0].after["code"]
    world.github.merge(1)
    connections.save_tokens(db, cid, uid, "ya-kuhni", y.Tokens("t", "ref", 9999999999, WRITE))
    go(db, cid, world, 6)
    assert codes(db, cid) == ["approve_repo_pr"] and len(world.github.prs) == 2
    world.github.merge(2)
    go(db, cid, world)
    page = world.template()
    assert page.count(site_template.START) == 1 and page.count("ym(555001,") == 1 and UIN in page
    assert ss.view(db, cid)["steps"]["webmaster"] is True and codes(db, cid) == []


def test_repo_accepted_code_hidden_by_a_cache_is_not_sent_again(db, world):
    """Все значения в принятом запросе есть, а на главной кода нет: дело в кэше или сборке, второй запрос не нужен."""
    cid, uid = repo_site(db, world)
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world)
    world.github.merge(1)
    world.on_page, world.meta_tag = lambda: [], lambda: None
    go(db, cid, world, ss.HIDDEN_AFTER + 2)
    assert codes(db, cid) == ["code_not_visible"] and len(world.github.prs) == 1


def merged_with_another_counter(db, world):
    cid, uid = repo_site(db, world)
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world)
    world.github.merge(1)
    go(db, cid, world)
    world.counters.append({"id": 666002, "name": "Б", "site": "client.example", "mirrors": []})
    db.execute(update(Site).where(Site.client_id == cid).values(metrika_counter_id=666002))
    ss.nudge(db, cid, counter_changed=True)
    db.commit()
    go(db, cid, world, 6)
    assert codes(db, cid) == ["approve_repo_pr"] and len(world.github.prs) == 2
    return cid, uid


def test_repo_code_is_replaced_when_the_counter_changed(db, world):
    """Права уже подтверждены: метатег в новой вставке остается, иначе Яндекс снял бы подтверждение."""
    cid, uid = merged_with_another_counter(db, world)
    world.github.merge(2)
    page = world.template()
    assert "555001" not in page and page.count("ym(666002,") == 1 and UIN in page
    op = undo(db, world, cid, uid, ops(db, cid, "install_repo")[-1].id)
    world.github.merge(3)
    assert op.status == "rolled_back" and world.template() == PAGE.decode()


def test_repo_replacement_can_be_withdrawn_and_offered_again(db, world):
    cid, uid = merged_with_another_counter(db, world)
    undo(db, world, cid, uid, ops(db, cid, "install_repo")[-1].id)
    assert world.github.prs[2]["state"] == "closed" and "ym(555001," in world.template()
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world)
    world.github.merge(3)
    page = world.template()
    assert page.count(site_template.START) == 1 and "555001" not in page and "ym(666002," in page


def choose(db, cid, world, counter=666002):
    """Человек выбрал в кабинете другой счетчик."""
    world.counters.append({"id": counter, "name": "Б", "site": "client.example", "mirrors": []})
    db.execute(update(Site).where(Site.client_id == cid).values(metrika_counter_id=counter))
    ss.nudge(db, cid, counter_changed=True)
    db.commit()


def asked_to_accept(db, cid):
    """Код запроса, который карточка просит принять."""
    need = next(n for n in ss.setup_of(db, cid).needs if n["code"] == "approve_repo_pr")
    return next(o for o in ops(db, cid, "install_repo") if o.resource == str(need["number"])).after["code"]


def test_open_request_with_the_old_counter_is_replaced(db, world):
    cid, uid = repo_site(db, world)
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world)
    choose(db, cid, world)
    go(db, cid, world, 3)
    assert world.github.prs[1]["state"] == "closed" and world.github.prs[2]["state"] == "open"
    assert len(world.github.prs) == 2 and codes(db, cid) == ["approve_repo_pr"]
    assert "ym(666002," in asked_to_accept(db, cid) and UIN in asked_to_accept(db, cid)
    assert [(o.status, o.error) for o in ops(db, cid, "install_repo")] == [("failed", "outdated"), ("done", None)]


def test_open_request_loses_the_counter_that_appeared_on_the_site(db, world):
    """Пока запрос ждал, счетчик поставили руками: приняв запрос, человек получил бы его второй раз."""
    cid, uid = repo_site(db, world)
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world)
    world.html_ids = ["555001"]
    go(db, cid, world, 3)
    assert len(world.github.prs) == 2 and world.github.prs[1]["state"] == "closed"
    assert "ym(" not in asked_to_accept(db, cid) and UIN in asked_to_accept(db, cid)


@pytest.mark.parametrize("actions", [[*ALL, "install_repo"], ALL])
@pytest.mark.parametrize("engine", ["tilda", "wordpress"])
def test_open_request_is_closed_when_the_site_moves_to_another_channel(db, world, engine, actions):
    """Раунд 7 #1206, п. 6: сайт перенесли, код поставили там, а старый запрос остался открытым при «Готово»."""
    cid, uid = repo_site(db, world)
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world)
    assert world.github.prs[1]["state"] == "open"
    db.execute(update(Site).where(Site.client_id == cid).values(engine=engine))
    db.execute(update(SiteSetup).values(consent_actions=actions))  # новое согласие репозитория может не содержать
    db.commit()
    world.html_ids, world.html_meta, world.visits[555001] = ["555001"], True, 5
    go(db, cid, world, 3)
    assert [pr["state"] for pr in world.github.prs.values()] == ["closed"]
    assert ss.view(db, cid)["status"] == "done"


def test_open_request_is_closed_on_the_move_even_before_the_code_is_there(db, world):
    cid, uid = repo_site(db, world)
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world)
    db.execute(update(Site).where(Site.client_id == cid).values(engine="tilda"))
    db.commit()
    go(db, cid, world, 2)
    assert [pr["state"] for pr in world.github.prs.values()] == ["closed"]
    assert codes(db, cid) == ["install_code"]


def test_open_request_with_the_tag_alone_is_closed_on_the_move(db, world):
    cid, uid = repo_site(db, world)
    world.html_ids = ["555001"]
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world)
    assert "ym(" not in asked_to_accept(db, cid)
    db.execute(update(Site).where(Site.client_id == cid).values(engine="tilda"))
    db.commit()
    go(db, cid, world, 2)
    assert [pr["state"] for pr in world.github.prs.values()] == ["closed"]


@pytest.mark.parametrize("why, tag", [("unclear", True), ("closed", True), ("in_file", False)])
def test_tag_is_asked_for_when_the_repository_way_fails(db, world, why, tag):
    """Тег-менеджер: счетчик под вопросом, а метатега точно нет. Причина репозитория не должна его прятать."""
    cid, uid = repo_site(db, world)
    world.tag_manager = True
    files = world.github.branches["main"]["files"]
    if why == "unclear":
        files["about.html"] = files["index.html"]
    if why == "in_file":
        files["index.html"] = PAGE.replace(
            b"<title>", b'<meta name="yandex-verification" content="fedcba9876543210"><title>')
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world)
    if why == "closed":
        assert "ym(" not in asked_to_accept(db, cid)
        assert not any(n.get("tag") for n in ss.setup_of(db, cid).needs)  # его несет открытый запрос
        world.github.close(1)
        for _ in range(2):
            go(db, cid, world)
            assert ss.setup_of(db, cid).needs[0].get("tag") is True
    need = next(n for n in ss.setup_of(db, cid).needs if n["code"] == "install_code")
    assert (need["reason"], need.get("tag", False)) == ("not_determined", tag)


@pytest.mark.parametrize("allowed", [True, False])
def test_tag_is_asked_for_when_the_plugin_does_not_take_it(db, world, allowed):
    cid, uid = with_counter(db, world)
    wp_access(db, cid, uid, world)
    world.plugin, world.plugin_can_write, world.tag_manager = dict(EMPTY), allowed, True
    begin(db, cid, uid)
    go(db, cid, world)
    need = next(n for n in ss.setup_of(db, cid).needs if n["code"] == "install_code")
    assert need["reason"] == "not_determined" and need.get("tag", False) is not allowed


def test_request_waits_while_the_address_of_the_counter_is_unknown(db, world):
    cid, uid = repo_site(db, world)
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world)
    world.counters[0]["site"] = ""
    go(db, cid, world, 2)
    assert reasons(db, cid) == ["site_unknown"]
    assert [pr["state"] for pr in world.github.prs.values()] == ["open"]


def test_request_that_could_not_be_closed_on_the_move_is_shown(db, world):
    cid, uid = repo_site(db, world)
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world)
    db.execute(update(Site).where(Site.client_id == cid).values(engine="tilda"))
    db.commit()
    world.github.fail = [("PATCH", r"/pulls/1$", 403)]
    go(db, cid, world)
    assert codes(db, cid) == ["close_repo_pr", "install_code"]  # сначала закрыть старый запрос, потом ставить код
    world.html_ids, world.html_meta, world.visits[555001] = ["555001"], True, 5
    go(db, cid, world, 3)
    need = next(n for n in ss.setup_of(db, cid).needs if n["code"] == "close_repo_pr")
    assert codes(db, cid)[0] == "close_repo_pr" and need["number"] == 1 and need["url"]
    assert ss.view(db, cid)["status"] == "active"


def test_open_request_gets_the_code_that_came_later(db, world):
    """Право Вебмастера дали, пока запрос со счетчиком ждал: один запрос со всем кодом, а не два подряд."""
    cid, uid = repo_site(db, world)
    connections.save_tokens(db, cid, uid, "ya-kuhni", y.Tokens("t", "ref", 9999999999, NO_WEBMASTER))
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world)
    connections.save_tokens(db, cid, uid, "ya-kuhni", y.Tokens("t", "ref", 9999999999, WRITE))
    go(db, cid, world, 3)
    assert [p["state"] for p in world.github.prs.values()] == ["closed", "open"]
    assert "ym(555001," in asked_to_accept(db, cid) and UIN in asked_to_accept(db, cid)


@pytest.mark.parametrize("verified", [False, True])
def test_visits_from_a_preview_do_not_prove_the_code(db, world, verified):
    """Предпросмотр запроса дал визит, а на сайте счетчика нет: запрос не меняем и «готово» не пишем."""
    cid, uid = repo_site(db, world)
    if verified:
        world.hosts["https:client.example:443"] = "VERIFIED"
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world)
    world.visits[555001] = 1
    db.execute(update(SiteSetupOp).values(updated_at=func.now() - timedelta(days=20)))  # запрос может ждать долго
    db.commit()
    go(db, cid, world, 3)
    view = ss.view(db, cid)
    assert (view["status"], view["steps"]["data"], view["steps"]["code"]) == ("active", False, False)
    assert len(world.github.prs) == 1 and codes(db, cid) == ["approve_repo_pr"]
    world.github.merge(1)
    go(db, cid, world, 2)
    assert "555001" in world.on_page() and ss.view(db, cid)["status"] == "done"


def test_visits_count_when_the_merged_code_waits_for_consent(db, world):
    """Запрос принят, а сайт включает код только после согласия (text/plain): визиты доказывают установку."""
    cid, uid = repo_site(db, world)
    world.hosts["https:client.example:443"] = "VERIFIED"
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world)
    world.github.merge(1)
    scan = world.probe

    def waiting(url):
        found = scan(url)
        found["metrika"]["inactive"] = list(found["metrika"]["ids"])
        return found

    world.probe = waiting
    world.visits[555001] = 50
    go(db, cid, world, 3)
    view = ss.view(db, cid)
    assert (view["status"], view["steps"]["data"], view["steps"]["code"]) == ("done", True, True)
    assert len(world.github.prs) == 1


@pytest.mark.parametrize("merged", [True, False])
@pytest.mark.parametrize("on_page", [True, False])
def test_visits_with_a_sleeping_code_need_both_the_merge_and_the_page(db, world, merged, on_page):
    """Код не выполняется на главной. Визитам верим, только если запрос принят и номер на главной уже есть."""
    cid, uid = repo_site(db, world)
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world)
    world.on_page = lambda: ["555001"] if on_page else []
    if merged:
        world.github.merge(1)
        go(db, cid, world)  # отметка о принятии появляется в этом проходе
    scan = world.probe

    def waiting(url):
        found = scan(url)
        found["metrika"]["inactive"] = list(found["metrika"]["ids"])
        return found

    world.probe = waiting
    db.execute(update(SiteSetup).values(code_seen_at=None))
    db.commit()
    world.visits[555001] = 4
    go(db, cid, world)
    assert ss.view(db, cid)["steps"]["data"] is (merged and on_page)


@pytest.mark.parametrize("days, host, data", [(1, "client.example", False), (8, "client.example", True),
                                              (1, "old.example", True)])
def test_visits_after_a_declined_request_count_when_the_preview_is_out_of_the_window(db, world, days, host, data):
    """Запрос отклонили, код поставили внутрь тег-менеджера: верим визитам, когда предпросмотр вышел из срока.
    Запрос для прежнего адреса сайта к новому не относится."""
    cid, uid = repo_site(db, world)
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world)
    world.github.close(1)
    go(db, cid, world)
    assert ops(db, cid, "install_repo")[0].status == "failed"
    db.execute(update(SiteSetupOp).values(updated_at=func.now() - timedelta(days=days), host=host))
    db.commit()
    world.visits[555001] = 4
    go(db, cid, world)
    assert ss.view(db, cid)["steps"]["data"] is data


@pytest.mark.parametrize("counter, unknown", [(555001, False), (666002, False), (555001, True)])
def test_needless_request_is_closed_when_all_was_done_by_hand(db, world, counter, unknown):
    """Пока запрос ждал (или его исход был неизвестен), все сделали руками: открытым его не оставляем, нового нет."""
    cid, uid = repo_site(db, world)
    begin(db, cid, uid, [*ALL, "install_repo"])
    world.github.fail_after = [("POST", r"/pulls$", 502)] if unknown else []
    go(db, cid, world)
    world.github.fail_after = []
    world.html_ids, world.visits[counter] = [str(counter)], 5
    world.hosts["https:client.example:443"] = "VERIFIED"
    if counter != 555001:
        choose(db, cid, world, counter)
    go(db, cid, world, 3)
    assert [p["state"] for p in world.github.prs.values()] == ["closed"]
    assert ss.view(db, cid)["status"] == "done" and codes(db, cid) == []
    assert ops(db, cid, "install_repo")[0].error == "outdated"


def test_needless_tag_request_is_closed_when_the_rights_are_confirmed(db, world):
    cid, uid = repo_site(db, world)
    world.html_ids = ["555001"]
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world)
    assert "ym(" not in asked_to_accept(db, cid)
    world.hosts["https:client.example:443"] = "VERIFIED"
    go(db, cid, world)
    assert world.github.prs[1]["state"] == "closed" and len(world.github.prs) == 1


@pytest.mark.parametrize("code", [403, 502])
def test_needless_request_we_cannot_close_is_left_to_a_person(db, world, code):
    cid, uid = repo_site(db, world)
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world)
    world.html_ids, world.visits[555001] = ["555001"], 5
    world.hosts["https:client.example:443"] = "VERIFIED"
    world.github.fail = [("PATCH", r"/pulls/1$", code)]
    go(db, cid, world)
    need = ss.setup_of(db, cid).needs
    assert [n["code"] for n in need] == ["close_repo_pr"] and need[0]["url"].endswith("/pull/1")
    assert "lost" not in need[0]  # читать GitHub дает: закрытие увидим сами, слова человека не ждем
    assert ss.view(db, cid)["status"] == "active"
    world.github.close(1)  # закрыл человек
    go(db, cid, world)
    assert codes(db, cid) == [] and ss.view(db, cid)["status"] == "done"


@pytest.mark.parametrize("trouble", ["token", "site", "slots", "unknown"])
def test_needless_request_is_closed_after_a_temporary_failure(db, world, monkeypatch, trouble):
    """Все сделали руками, а проход не дошел до запроса: «готово» не раньше, чем он закрыт."""
    cid, uid = repo_site(db, world)
    begin(db, cid, uid, [*ALL, "install_repo"])
    world.github.fail_after = [("POST", r"/pulls$", 502)] if trouble == "unknown" else []
    go(db, cid, world)
    world.github.fail_after = []
    world.html_ids, world.visits[555001] = ["555001"], 5
    world.hosts["https:client.example:443"] = "VERIFIED"
    with monkeypatch.context() as m:
        if trouble == "token":
            def fail(*a, **k):
                raise app_gh.AppError("unavailable")
            m.setattr(repo_access, "token_for", fail)
        elif trouble == "unknown":  # запрос на деле открыт, а прочитать его GitHub один раз не дал
            world.github.fail = [("GET", r"/pulls$", 502)]
        else:
            world.github.fail = [("PATCH", r"/pulls/1$", 502)]
            go(db, cid, world)
            world.github.fail = []
            if trouble == "site":
                m.setattr(world, "probe_status", "unavailable")
            else:
                m.setattr(site_check, "try_acquire", lambda: False)
        go(db, cid, world)
        assert ss.view(db, cid)["status"] == "active" and world.github.prs[1]["state"] == "open"
    world.github.fail = []
    go(db, cid, world)
    assert ss.view(db, cid)["status"] == "done" and world.github.prs[1]["state"] == "closed"


def test_visits_count_when_our_request_has_no_counter(db, world):
    """Счетчик уже работает внутри тег-менеджера, в запросе только метатег: предпросмотр визитов дать не мог."""
    cid, uid = repo_site(db, world)
    world.visits[555001] = 7
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world)
    assert "ym(" not in asked_to_accept(db, cid)
    world.github.merge(1)
    go(db, cid, world, 2)
    assert ss.view(db, cid)["status"] == "done"


@pytest.mark.parametrize("unknown", [False, True])
def test_request_nobody_waits_for_is_neither_closed_nor_asked(db, world, unknown):
    """Метатег уже на сайте, Яндекс еще проверяет: принять запрос не просим, но и не закрываем до подтверждения."""
    cid, uid = repo_site(db, world)
    world.html_ids = ["555001"]
    world.github.fail_after = [("POST", r"/pulls$", 502)] if unknown else []
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world)
    world.github.fail_after, world.html_meta = [], True
    world.hosts["https:client.example:443"] = "IN_PROGRESS"
    go(db, cid, world)
    assert codes(db, cid) == [] and world.github.prs[1]["state"] == "open"
    assert [(o.status, o.resource) for o in ops(db, cid, "install_repo")] == [("done", "1")]


@pytest.mark.parametrize("fate", ["closed", "forbidden"])
def test_code_on_the_site_makes_the_fate_of_the_request_unimportant(db, world, fate):
    """Код поставили руками. Запрос закрыл человек или GitHub не дает узнать, был ли он: ничего не просим."""
    cid, uid = repo_site(db, world)
    world.github.fail_after = [("POST", r"/pulls$", 502)] if fate == "forbidden" else []
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world)
    world.html_ids, world.html_meta, world.github.fail_after = ["555001"], True, []
    world.hosts["https:client.example:443"] = "IN_PROGRESS"
    if fate == "closed":
        world.github.close(1)
    else:
        world.github.fail = [("GET", r"/pulls$", 403)]
    go(db, cid, world)
    assert codes(db, cid) == []
    if fate == "closed":
        assert ops(db, cid, "install_repo")[0].error == "pr_closed"


def test_accepted_request_is_not_asked_about_again(db, world):
    """Запрос принят и записан: больше репозиторий не читаем, и потеря доступа к нему «готово» не мешает."""
    cid, uid = repo_site(db, world)
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world)
    world.github.merge(1)
    go(db, cid, world, 2)
    calls = len(world.github.calls)
    go(db, cid, world, 2)
    assert len(world.github.calls) == calls and ops(db, cid, "install_repo")[0].after["merged"] is True
    assert ss.view(db, cid)["steps"]["code"] is True


def lose_repo(monkeypatch):
    def lost(*a):
        raise site_template.TemplateError("no_access")

    monkeypatch.setattr(ss, "_open_repo", lost)


PULL = "https://github.com/%s/pull/1"


def test_open_request_is_shown_when_the_access_is_lost(db, world, monkeypatch):
    """Остаток 1403: запрос отправлен, доступ отозван. Нужный запрос можно принять, ненужный просим не принимать."""
    cid, uid = repo_site(db, world)
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world)
    pull = {"number": 1, "url": PULL % world.github.repo}
    lose_repo(monkeypatch)
    go(db, cid, world)
    assert ss.setup_of(db, cid).needs == [{"code": "reconnect_repo", **pull}]
    choose(db, cid, world)
    go(db, cid, world)
    assert ss.setup_of(db, cid).needs == [{"code": "reconnect_repo", **pull, "outdated": True}]


@pytest.mark.parametrize("only_tag", [True, False])
def test_open_request_is_shown_when_another_way_is_taken(db, world, monkeypatch, only_tag):
    cid, uid = repo_site(db, world)
    world.html_ids = ["555001"] if only_tag else []
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world)
    db.execute(update(Site).where(Site.client_id == cid).values(engine="tilda"))
    db.commit()
    lose_repo(monkeypatch)
    go(db, cid, world)
    assert codes(db, cid) == ["close_repo_pr", "install_code"]
    assert access_site.page_state(db, cid)["code"]["status"] == "ready"


@pytest.mark.parametrize("state", ["merged", "none"])
def test_nothing_is_shown_without_an_open_request(db, world, monkeypatch, state):
    cid, uid = repo_site(db, world)
    begin(db, cid, uid, [*ALL, "install_repo"])
    if state == "merged":
        go(db, cid, world)
        world.github.merge(1)
        go(db, cid, world)
        choose(db, cid, world)
    lose_repo(monkeypatch)
    go(db, cid, world)
    assert ss.setup_of(db, cid).needs == [{"code": "reconnect_repo"}]


def test_lost_repository_access_asks_to_close_the_needless_request(db, world, monkeypatch):
    """Код встал сам, доступ пропал, запрос открыт: просим закрыть и верим слову человека, иначе «Готово» не будет."""
    cid, uid = repo_site(db, world)
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world)
    world.html_ids = ["555001"]
    world.hosts["https:client.example:443"] = "VERIFIED"

    real = ss._open_repo
    lose_repo(monkeypatch)
    world.visits[555001] = 5
    go(db, cid, world)
    assert ss.setup_of(db, cid).needs == [
        {"code": "close_repo_pr", "number": 1, "url": PULL % world.github.repo, "lost": True}]
    assert ss.view(db, cid)["status"] == "active"
    with pytest.raises(ss.Refused):  # чужой номер ничего не отмечает и частоту проверок не обходит
        ss.check_now(db, cid, closed=2)
    assert ss.check_now(db, cid, closed=1) is True  # проверяли только что, но слово человека принимаем сразу
    with pytest.raises(ss.Refused):  # второй раз отмечать нечего
        ss.check_now(db, cid, closed=1)
    go(db, cid, world)
    assert codes(db, cid) == [] and ss.view(db, cid)["status"] == "done"
    monkeypatch.setattr(ss, "_open_repo", real)  # доступ вернули, а запрос на самом деле открыт: закроем сами
    ss.nudge(db, cid, account_changed=True)
    db.commit()
    go(db, cid, world)
    assert world.github.prs[1]["state"] == "closed" and ss.view(db, cid)["status"] == "done"


@pytest.mark.parametrize("code", [401, 403, 404])
@pytest.mark.parametrize("needless", [True, False])
def test_access_refused_by_github_itself_is_a_lost_access(db, world, code, needless):
    """В кабинете доступ рабочий, а GitHub его уже не принимает: то же, что отозванный доступ, а не «поставьте сами»."""
    cid, uid = repo_site(db, world)
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world)
    pull = {"number": 1, "url": PULL % world.github.repo}
    if needless:
        world.html_ids, world.visits[555001] = ["555001"], 5
        world.hosts["https:client.example:443"] = "VERIFIED"
    world.github.fail = [("GET", "", code), ("PATCH", "", code)]
    go(db, cid, world, 2)
    want = {"code": "close_repo_pr", **pull, "lost": True} if needless else {"code": "reconnect_repo", **pull}
    assert ss.setup_of(db, cid).needs == [want]
    ss.check_now(db, cid, closed=1)
    go(db, cid, world)
    assert ss.setup_of(db, cid).needs == ([] if needless else [{"code": "reconnect_repo"}])
    assert ss.view(db, cid)["status"] == ("done" if needless else "active")


@pytest.mark.parametrize("how", ["revoked", "broken"])
def test_disconnected_repository_with_an_open_request_asks_for_the_access(db, world, how):
    """Доступ отключили в кабинете, код еще нужен: годный запрос не называем ненужным и второй код не выдаем. Человек
    закрыл запрос: дальше ставит код сам."""
    cid, uid = repo_site(db, world)
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world)
    if how == "revoked":
        repo_access.revoke(db, cid, uid)
    else:
        assert repo_access.mark_problem(db, cid, world.github.repo, "token_invalid")
    db.commit()
    go(db, cid, world)
    assert ss.setup_of(db, cid).needs == [{"code": "reconnect_repo", "number": 1, "url": PULL % world.github.repo}]
    ss.check_now(db, cid, closed=1)
    go(db, cid, world)
    assert codes(db, cid) == ["install_code"]


def test_word_about_the_closed_request_ends_when_it_is_seen_open(db, world, monkeypatch):
    """Доступ вернулся, запрос на деле открыт: доступ снова пропал, и о ненужном запросе просим опять."""
    cid, uid = repo_site(db, world)
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world)
    assert ss.check_now(db, cid, closed=1) is True
    assert ops(db, cid, "install_repo")[0].after["closed_by_person"] is True
    go(db, cid, world)
    op = ops(db, cid, "install_repo")[0]
    assert "closed_by_person" not in op.after and (op.status, op.resource) == ("done", "1")
    world.html_ids = ["555001"]
    world.hosts["https:client.example:443"] = "VERIFIED"
    lose_repo(monkeypatch)
    go(db, cid, world)
    assert codes(db, cid) == ["close_repo_pr"]


@pytest.mark.parametrize("days, data", [(1, False), (8, True)])
def test_visits_count_when_a_person_closed_the_request_long_ago(db, world, monkeypatch, days, data):
    """Счетчик стоит в тег-менеджере, доступ к репозиторию снят, запрос закрыт со слов человека: предпросмотра нет."""
    cid, uid = repo_site(db, world)
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world)
    lose_repo(monkeypatch)
    db.execute(update(SiteSetupOp).values(updated_at=func.now() - timedelta(days=20)))
    db.commit()
    assert ss.check_now(db, cid, closed=1) is True
    assert ops(db, cid, "install_repo")[0].updated_at > now() - timedelta(days=1)  # срок идет от слова человека
    db.execute(update(SiteSetupOp).values(updated_at=func.now() - timedelta(days=days)))
    db.commit()
    world.tag_manager, world.visits[555001] = True, 4
    go(db, cid, world)
    assert ss.view(db, cid)["steps"]["data"] is data


@pytest.mark.parametrize("sent", [True, False])
def test_restart_without_the_repository_consent_closes_the_open_request(db, world, sent):
    """Настройку остановили и запустили снова без запроса в репозиторий: прежний закрываем, а не забываем."""
    cid, uid = repo_site(db, world)
    world.github.fail_after = [] if sent else [("POST", r"/pulls$", 502)]
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world)
    world.github.fail_after = []
    ss.stop(db, cid, user_id=uid)
    begin(db, cid, uid)
    world.github.fail = [("PATCH", r"/pulls/1$", 403)]  # закрыть не дали: называем запрос раньше кода
    go(db, cid, world)
    assert codes(db, cid) == ["close_repo_pr", "install_code"]
    world.html_ids, world.html_meta, world.visits[555001] = ["555001"], True, 5
    world.hosts["https:client.example:443"] = "VERIFIED"
    go(db, cid, world)
    assert codes(db, cid) == ["close_repo_pr"] and ss.view(db, cid)["status"] == "active"
    world.github.fail = []
    go(db, cid, world)
    assert world.github.prs[1]["state"] == "closed" and len(world.github.prs) == 1
    assert codes(db, cid) == [] and ss.view(db, cid)["status"] == "done"


def test_undo_and_the_word_about_the_request_lock_in_one_order(db, world):
    """Отмена берет настройку раньше журнала, как и «Запрос закрыт»: иначе взаимная блокировка."""
    cid, uid = repo_site(db, world)
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world)
    seen: list[str] = []
    runner = SimpleNamespace(submit=lambda job: None)

    def note(conn, cursor, statement, *rest):
        if "FOR UPDATE" in statement and "FROM site_setup " in statement.replace("\n", " "):
            seen.append("setup")
        if statement.startswith("UPDATE site_setup_op"):
            seen.append("op")

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", note)
    try:
        ss.undo(db, cid, ops(db, cid, "install_repo")[0].id, user_id=uid, runner=runner, deps=world)
    finally:
        event.remove(engine, "before_cursor_execute", note)
    assert seen[:2] == ["setup", "op"]


def test_accepted_request_is_not_marked_as_closed(db, world):
    cid, uid = repo_site(db, world)
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world)
    world.github.merge(1)
    go(db, cid, world)
    db.execute(update(ss.SiteSetup).values(checked_at=None))
    db.commit()
    assert ss.check_now(db, cid, closed=1) is True  # обычная проверка
    assert "closed_by_person" not in ops(db, cid, "install_repo")[0].after


def test_request_accepted_while_we_close_it_is_replaced(db, world):
    cid, uid = repo_site(db, world)
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world)
    choose(db, cid, world)

    def accept(method, path):
        if method == "PATCH":
            world.github.on_request = None
            world.github.merge(1)

    world.github.on_request = accept
    go(db, cid, world)
    assert [(o.status, o.error) for o in ops(db, cid, "install_repo")] == [("done", None), ("done", None)]
    world.github.merge(2)
    assert "555001" not in world.template() and "ym(666002," in world.template()


@pytest.mark.parametrize("change", ["stop", "consent", "hold"])
def test_request_is_not_closed_without_consent(db, world, change):
    """Согласие отозвали, настройку остановили или обслуживание приостановлено, пока мы читали запрос."""
    cid, uid = repo_site(db, world)
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world)
    choose(db, cid, world)

    def interfere(method, path):
        if path.endswith("/pulls"):
            world.github.on_request = None
            aside(lambda s: ss.stop(s, cid, user_id=uid) if change == "stop" else begin(s, cid, uid)
                  if change == "consent" else s.add(DeletionRequest(client_id=cid, client_ref=str(cid), status="new")))

    world.github.on_request = interfere
    assert go(db, cid, world) == "stopped"
    assert world.github.prs[1]["state"] == "open" and world.github.on_request is None


def test_replacement_waiting_for_a_person_is_not_replaced_again(db, world):
    """В ждущей замене остается счетчик прежней вставки, он уже на сайте: это не лишний счетчик."""
    cid, uid = repo_site(db, world)
    connections.save_tokens(db, cid, uid, "ya-kuhni", y.Tokens("t", "ref", 9999999999, NO_WEBMASTER))
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world)
    world.github.merge(1)
    connections.save_tokens(db, cid, uid, "ya-kuhni", y.Tokens("t", "ref", 9999999999, WRITE))
    go(db, cid, world, 5)
    assert len(world.github.prs) == 2 and world.github.prs[2]["state"] == "open"
    assert "ym(555001," in asked_to_accept(db, cid)


@pytest.mark.parametrize("rx, method", [(r"/pulls/1$", "PATCH"), (r"/git/refs$", "POST"), (r"/pulls$", "POST")])
def test_break_while_replacing_an_open_request(db, world, rx, method):
    """Ответ потерян при закрытии прежнего или отправке нового запроса: открытый остается один, с новым счетчиком."""
    cid, uid = repo_site(db, world)
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world)
    choose(db, cid, world)
    world.github.fail_after = [(method, rx, 502)]
    go(db, cid, world)
    world.github.fail_after = []
    go(db, cid, world, 2)
    assert [p["state"] for p in world.github.prs.values()] == ["closed", "open"]
    assert codes(db, cid) == ["approve_repo_pr"] and "ym(666002," in asked_to_accept(db, cid)


@pytest.mark.parametrize("fate", ["open", "none", "merged"])
def test_request_with_unknown_outcome_and_another_counter(db, world, fate):
    """Исход отправки неизвестен, а счетчик уже другой: принять прежний запрос не просим."""
    cid, uid = repo_site(db, world)
    begin(db, cid, uid, [*ALL, "install_repo"])
    world.github.fail_after = [("POST", r"/pulls$" if fate != "none" else r"/git/refs$", 502)]
    go(db, cid, world)
    assert ops(db, cid, "install_repo")[0].status == "unknown"
    world.github.fail_after = []
    if fate == "merged":
        world.github.merge(1)
    choose(db, cid, world)
    go(db, cid, world)
    assert "ym(666002," in asked_to_accept(db, cid)
    assert [p["state"] for p in world.github.prs.values()].count("open") == 1


def test_replacement_does_not_add_a_counter_that_is_on_the_site(db, world, monkeypatch):
    """Счетчик стоит сам, в нашей вставке только метатег. Код Вебмастера сменился: второй счетчик не предлагаем."""
    cid, uid = repo_site(db, world)
    world.html_ids = ["555001"]
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world)
    world.github.merge(1)
    world.hosts.clear()
    monkeypatch.setitem(globals(), "UIN", "fedcba9876543210")
    connections.save_tokens(db, cid, uid, "ya-new", y.Tokens("t", "ref", 9999999999, WRITE))
    real = world.probe
    world.probe = lambda url: {**real(url), "verification": {"google": False, "yandex": False}}
    go(db, cid, world, 2)
    assert "ym(" not in asked_to_accept(db, cid) and UIN in asked_to_accept(db, cid) and len(world.github.prs) == 2


def test_replacement_does_not_add_a_tag_that_was_not_there(db, world):
    """Права подтверждены другим способом, метатега во вставке не было: при смене счетчика он не появляется."""
    cid, uid = repo_site(db, world)
    begin(db, cid, uid, [*ALL, "install_repo"])
    world.hosts["https:client.example:443"] = "VERIFIED"
    go(db, cid, world)
    world.github.merge(1)
    assert UIN not in world.template() and ss.site_of(db, cid).wm_uin == UIN
    choose(db, cid, world)
    go(db, cid, world)
    assert "ym(666002," in asked_to_accept(db, cid) and UIN not in asked_to_accept(db, cid)


@pytest.mark.parametrize("uid_after, status", [("ya-new", "active"), ("ya-kuhni", "done")])
def test_another_account_reopens_a_finished_setup(db, world, uid_after, status):
    """Подтверждение Вебмастера сброшено вместе с аккаунтом: «Все готово» было бы неправдой. Тот же аккаунт: ничего."""
    cid, uid = ready(db, world)
    go(db, cid, world)
    assert ss.view(db, cid)["status"] == "done"
    connections.save_tokens(db, cid, uid, uid_after, y.Tokens("t", "ref", 9999999999, WRITE))
    db.expire_all()
    view = ss.view(db, cid)
    assert (view["status"], view["steps"]["data"], view["steps"]["code"]) == (status, status == "done", True)
    if status == "active":
        world.visits, world.hosts = {}, {}
        go(db, cid, world)
        assert ss.view(db, cid)["steps"]["data"] is False and world.added == 1


def test_replace_in_a_template():
    page = PAGE.decode()
    old, new = site_template.block("555001", UIN, "index.html"), site_template.block("666002", UIN, "index.html")
    want = site_template.insert(page, new)
    assert site_template.replace(site_template.insert(page, old), old, new) == want
    assert site_template.replace(page, old, new) == want  # прежнюю вставку убрали руками
    with pytest.raises(site_template.TemplateError, match="changed_since"):
        site_template.replace(site_template.insert(page, old).replace("555001", "555009"), old, new)


@pytest.mark.parametrize("prepare, reason", [
    (lambda gh: setattr(gh, "archived", True), "archived"),
    (lambda gh: setattr(gh, "tree_truncated", True), "template_unclear"),
    (lambda gh: setattr(gh, "repo_id", 1488787173), "repo_protected"),
])
def test_repository_we_must_not_touch(db, world, prepare, reason):
    """Архив, недочитанное дерево и репозиторий самого продукта (gh_guard): ни одной записи, код отдаем человеку."""
    cid, uid = repo_site(db, world)
    prepare(world.github)
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world)
    need = next(n for n in ss.setup_of(db, cid).needs if n["code"] == "install_code")
    assert need["reason"] == reason and world.github.writes() == [] and ops(db, cid, "install_repo") == []


def test_built_pages_are_not_templates(db, world):
    cid, uid = repo_site(db, world)
    for path in ("dist/index.html", "node_modules/x/index.html", ".vitepress/layout.html"):
        world.github.foreign_file(path, PAGE)
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world)
    assert [o.after["path"] for o in ops(db, cid, "install_repo")] == ["index.html"]


def test_repository_changed_while_the_request_was_unknown(db, world):
    cid, uid = repo_site(db, world)
    begin(db, cid, uid, [*ALL, "install_repo"])
    world.github.fail_after = [("POST", r"/pulls$", 502)]
    go(db, cid, world)
    assert ops(db, cid, "install_repo")[0].status == "unknown"
    world.github.fail_after, world.github.full_name = [], "owner/other"
    world.github.repo = "owner/other"
    db.execute(update(RepoAccess).values(repo="owner/other",
                                         token_enc=repo_access._encrypt(cid, "owner/other", TOKEN)))
    db.commit()
    go(db, cid, world)
    op = ops(db, cid, "install_repo")[0]
    assert (op.status, op.error) == ("failed", "repo_changed")


def test_long_runs_of_spaces_do_not_freeze_the_service():
    """Разбор линейный: re не отпускает GIL, квадратичный остановил бы все потоки API на минуты."""
    page = "<head>" + " " * 195_000 + "x\n  </head>"
    began = time.perf_counter()
    changed = site_template.insert(page, site_template.block("555001", UIN, "index.html"))
    assert time.perf_counter() - began < 1 and changed.endswith(site_template.END + "\n  </head>")
    with pytest.raises(site_template.TemplateError):
        site_template.insert(" " * 195_000, "x")
    assert time.perf_counter() - began < 1


# ---------- изоляция, расписание, остановка ----------

def test_two_clients_do_not_mix(db, write_on):
    a, b = SiteWorld("a.example"), SiteWorld("b.example")
    ca, ua = make(db, a, "aaa")
    cb, ub = make(db, b, "bbb")
    begin(db, ca, ua)
    begin(db, cb, ub)
    go(db, ca, a)
    assert (a.created, b.created, ops(db, cb)) == (1, 0, [])
    assert ss.site_of(db, cb).metrika_counter_id is None and ss.view(db, cb)["journal"] == []
    with pytest.raises(ss.Refused, match="not_found"):
        ss.undo(db, cb, ops(db, ca)[0].id, user_id=ub, runner=ss.InlineRunner(), deps=b)
    go(db, cb, b)
    assert {o.client_id for o in ops(db, cb)} == {cb} and b.created == 1


def test_counter_of_another_own_project_is_not_taken(db, world, write_on):
    """У того же человека счетчик уже ведет другой проект с тем же сайтом: второй раз не привязываем и не создаем."""
    cid, uid = make(db, world)
    other = make_client(db, "twin", world.url, baseline=False)
    db.add(Membership(user_id=uid, client_id=other, role="owner"))
    db.execute(update(Site).where(Site.client_id == other).values(metrika_counter_id=555001))
    db.commit()
    world.counters = [{"id": 555001, "name": "Наш", "site": world.host, "mirrors": []}]
    begin(db, cid, uid)
    go(db, cid, world)
    assert "counter_in_other_project" in codes(db, cid) and world.created == 0


def twin_project(db, world):
    """Второй проект того же человека с тем же сайтом: (проект, человек, другой проект, свободный счетчик)."""
    cid, uid = make(db, world)
    other = make_client(db, "twin", world.url, baseline=False)
    db.add(Membership(user_id=uid, client_id=other, role="owner"))
    db.commit()
    begin(db, cid, uid)
    return cid, uid, other, {"id": 555001, "name": "Наш", "site": world.host, "mirrors": []}


@pytest.mark.parametrize("case", ["listed", "just_created", "consent_giver_gone"])
def test_counter_taken_by_the_form_of_another_project_meanwhile(db, world, case):
    """Настройка ждет строку человека, а держит ее форма другого его проекта и сохраняет тот же счетчик."""
    cid, uid, other, item = twin_project(db, world)
    run = pass_of(db, cid, world)
    if case == "consent_giver_gone":
        run.user_id = None
    assert run._free([item]) == [item]
    db.rollback()
    with ThreadPoolExecutor(1) as pool, Session(bind=db.get_bind()) as form:
        form.execute(select(AppUser.id).where(AppUser.id == uid).with_for_update(key_share=True))
        form.execute(update(Site).where(Site.client_id == other).values(metrika_counter_id=555001))
        job = pool.submit(run.attach, 555001, None if case == "just_created" else item)
        until_waits(db, job)
        form.commit()
        job.result(timeout=20)
    db.expire_all()
    assert ss.site_of(db, cid).metrika_counter_id is None and run.counter is None
    assert [n["code"] for n in run.needs] == ["counter_in_other_project"] and world.collected == []


@pytest.mark.parametrize("more", [[], [{"id": 555002, "name": "Второй", "site": "a.example", "mirrors": []}]])
def test_taken_counter_is_not_offered_after_an_unclear_creation(db, world, more):
    cid, _, other, item = twin_project(db, world)
    run = pass_of(db, cid, world)
    db.execute(update(Site).where(Site.client_id == other).values(metrika_counter_id=555001))
    db.commit()
    op = SimpleNamespace(id=None, created_at=now())
    assert run._settle_unsure(op, [item], [item, *more], frozenset({"555001"}), ask=True) is False
    asked = {n["code"]: [c["id"] for c in n.get("counters", ())] for n in run.needs}
    assert asked == {"counter_in_other_project": [], **({"choose_counter": ["555002"]} if more else {})}


def test_schedule_grows_and_expires(db, world):
    cid, uid = with_counter(db, world, engine="tilda")
    begin(db, cid, uid)
    waits = []
    for _ in range(10):
        go(db, cid, world)
        row = ss.setup_of(db, cid)
        waits.append(round((row.next_at - row.checked_at).total_seconds()))
    assert waits[0] == ss.DELAYS[0] and waits == sorted(waits) and waits[-1] == ss.DELAYS[-1]
    assert ss.due(db) == []  # раньше срока обход его не берет
    db.execute(update(SiteSetup).values(next_at=func.now(), deadline_at=func.now() - timedelta(seconds=1)))
    db.commit()
    assert ss.sweep_once(ss.InlineRunner(), world) == 1
    db.expire_all()
    assert ss.setup_of(db, cid).status == "expired" and ss.due(db) == []


def test_sweep_takes_only_due_and_free(db, world):
    cid, uid = with_counter(db, world, engine="tilda")
    begin(db, cid, uid)
    assert ss.due(db) == [cid]
    ss._take_lease(db, ss.site_of(db, cid).id)
    assert ss.due(db) == []


@pytest.mark.parametrize("status", ["suspended", "closed"])
def test_service_hold_stops_everything(db, world, status):
    cid, uid, op_id = installed(db, world)
    db.execute(update(Client).where(Client.id == cid).values(status=status))
    db.commit()
    world.on_probe = lambda: pytest.fail("клиент остановлен")
    writes = world.plugin_writes
    assert ss.run(cid, world) == "skipped" and world.plugin_writes == writes
    with pytest.raises(ss.Refused, match="service_hold"):
        begin(db, cid, uid)
    if status == "closed":
        with pytest.raises(ss.Refused, match="service_hold"):
            undo(db, world, cid, uid, op_id)


def test_site_change_withdraws_consent(db, world, write_on):
    cid, uid = make(db, world)
    begin(db, cid, uid)
    ss.on_site_changed(db, cid, "https://www.client.example")  # то же имя: согласие действует
    assert ss.setup_of(db, cid).status == "active"
    ss.on_site_changed(db, cid, "https://new.example")
    db.commit()
    row = ss.setup_of(db, cid)
    assert (row.status, row.host, row.consent_at, row.consent_actions) == ("off", "new.example", None, [])


def test_busy_probe_slot_does_not_break_the_pass(db, world, monkeypatch, write_on):
    cid, uid = make(db, world)
    begin(db, cid, uid)
    monkeypatch.setattr(site_check, "try_acquire", lambda: False)
    assert go(db, cid, world) == "ok" and world.created == 0
    assert ss.setup_of(db, cid).next_at - now() < timedelta(seconds=ss.SOON + 5)


def test_link_consent_covers_only_account_resources(db, world):
    """Страница ссылки обещает только сайт в Вебмастере: счетчик и код на сайт по этому согласию не ставятся."""
    cid, uid = make(db, world)
    begin(db, cid, None, [*ALL, "install_repo", "counter_new"], source="link")
    assert ss.setup_of(db, cid).consent_actions == ["webmaster_add"]


def test_no_secrets_in_the_journal(db, world, write_on):
    cid, uid = repo_site(db, world)
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world)
    dump = json.dumps([[o.before, o.after, o.resource, o.error] for o in ops(db, cid)]) + json.dumps(ss.view(db, cid))
    assert TOKEN not in dump and "tok-" not in dump and WP_PASS not in dump and "ya-kuhni" not in dump


# ---------- репозиторий сайта: не ломаем файл и не дублируем код (отчет #1206) ----------

FAKE_END = [
    '<script>const text="</head>";</script>',
    "<script>const text='</head>', other=\"<!-- \";</script>",
    "<!-- sample </head> -->",
    "<style>a::after{content:'</head>'}</style>",
    "<textarea></head></textarea>",
    "<noscript></head></noscript>",
    '<div data-x="</head>" title=\'</head>\'></div>',
    "{# </head> #}",
    "{% comment %}</head>{% endcomment %}",
    "{%- raw -%}</head>{%- endraw -%}",
    "{{!-- </head> --}}",
    '{{ "</head>" }}',
    '<% x = "</head>" %>',
    '{cond && "</head>"}',
    "{/* </head> */}",
]


@pytest.mark.parametrize("fake", FAKE_END)
def test_code_never_lands_inside_a_string_or_a_comment(fake):
    code = site_template.block("555001", UIN, "index.html")
    with pytest.raises(site_template.TemplateError, match="template_unclear"):
        site_template.insert("<html><body>%s</body></html>" % fake, code)
    page = "<html><head>%s</head><body>%s</body></html>" % (fake, fake)
    changed = site_template.insert(page, code)
    assert changed == page.replace("</head><body>", code + "\n</head><body>")
    assert site_template.remove(changed, code) == page


def test_astro_front_matter_is_not_the_page():
    code = site_template.block("555001", "", "src/layouts/Base.astro")
    page = '---\nconst end = "</head>";\n---\n<html><head>\n</head><slot /></html>'
    assert site_template.insert(page, code) == page.replace("\n</head><slot", "\n" + code + "\n</head><slot")


def test_search_of_the_head_end_is_quick():
    for piece in ("<script>", "<!--", "{{", "{%", "<a x='", '<a "', "<a ", "{# ", "<%", "{% raw %}", "---\n"):
        began = time.perf_counter()
        with pytest.raises(site_template.TemplateError):
            site_template.insert(piece * (195_000 // len(piece)), "x")
        assert time.perf_counter() - began < 1, piece


@pytest.mark.parametrize("page", [
    "<html><head><title>demo</title></head><body>ok</body></html>",
    "<html><head>\n    <title>demo</title>  </head><body>ok</body></html>",
    "<html>\r\n  <head>\r\n  </head>\r\n</html>\r\n",
])
def test_undo_returns_the_file_byte_for_byte(page):
    code = site_template.block("555001", UIN, "index.html")
    assert site_template.remove(site_template.insert(page, code), code) == page


def repo_pass(db, world, files, passes=2):
    cid, uid = repo_site(db, world)
    world.on_page, world.meta_tag = lambda: [], lambda: None  # опубликована прежняя сборка, кода в ней нет
    world.github.branches["main"]["files"].clear()
    for path, text_ in files.items():
        world.github.branches["main"]["files"][path] = text_.encode()
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world, passes)
    return cid


@pytest.mark.parametrize("inside", [
    '<script>ym(555001,"init",{})</script>',
    '<script type="text/plain">ym(555001,"init",{})</script>',
    '<script>ym({{ site.metrika }},"init",{})</script>',
    '<meta name="yandex-verification" content="fedcba9876543210">',
])
def test_code_already_in_the_file_is_not_added_again(db, world, inside):
    """На сайте кода еще не видно, а в ветке по умолчанию он уже есть: просим опубликовать."""
    page = PAGE.decode().replace("<title>", inside + "<title>")
    cid = repo_pass(db, world, {"index.html": page})
    assert world.github.prs == {} and reasons(db, cid) == ["in_template"]
    assert ops(db, cid, "install_repo") == [] and ss.view(db, cid)["steps"]["code"] is False


def test_unpublished_tag_does_not_hide_a_working_counter(db, world):
    """В файле лежит неопубликованный метатег, а счетчик на сайте работает: шаг «код» остается выполненным."""
    cid, uid = repo_site(db, world)
    world.html_ids, world.visits[555001] = ["555001"], 5
    page = PAGE.decode().replace("<title>", '<meta name="yandex-verification" content="fedcba9876543210"><title>')
    world.github.branches["main"]["files"] = {"index.html": page.encode()}
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world, 2)
    steps = ss.view(db, cid)["steps"]
    assert reasons(db, cid) == ["in_template"] and (steps["code"], steps["data"]) == (True, True)


def test_unpublished_counter_is_not_a_working_one(db, world, write_on):
    """Наш счетчик раньше был виден, теперь его код только в файле, а на сайте тег-менеджер: «код» не выполнен."""
    cid, uid = make(db, world, engine="static")
    repo_row(db, cid, uid)
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world)
    world.on_page = lambda: ["70001"]
    go(db, cid, world)
    assert ss.view(db, cid)["steps"]["code"] is True
    world.on_page, world.tag_manager = lambda: [], True
    page = PAGE.decode().replace("<title>", '<script>ym(70001,"init",{})</script><title>')
    world.github.branches["main"]["files"] = {"index.html": page.encode()}
    go(db, cid, world, 4)
    assert "in_template" in reasons(db, cid) and ss.view(db, cid)["steps"]["code"] is False


def test_code_of_another_counter_in_the_file_does_not_stop_ours(db, world):
    page = PAGE.decode().replace("<title>", '<script>ym(999111,"init",{})</script><title>')
    repo_pass(db, world, {"index.html": page})
    assert len(world.github.prs) == 1


@pytest.mark.parametrize("files, prs", [
    ({"index.html": PAGE.decode(), "about.html": PAGE.decode()}, 0),
    ({"index.html": PAGE.decode(), **{"p%d.html" % i: "<p>x</p>" for i in range(16)}}, 0),
    ({"index.html": PAGE.decode(), "404.html": PAGE.decode(), "yandex_0123456789abcdef.html": PAGE.decode()}, 1),
    ({"index.html": PAGE.decode(), "parts/menu.html": "<nav></nav>"}, 1),
    ({"index.html": PAGE.decode()}, 1),
    *(({"index.html": PAGE.decode().replace("<body>", "<body>" + sign), "about.html": PAGE.decode()}, 0)
      for sign in ("<!-- {{example}} -->", "<script>const a='{%x%}'</script>", "<style>/*<%x%>*/</style>",
                   "{{ msg }}")),
    *(({"layout.html": PAGE.decode().replace("<body>", "<body>" + sign), "about.html": PAGE.decode()}, 0)
      for sign in ("<!-- {{example}} -->", "<!-- {%x%} -->", "<!-- <%x%> -->", "<script>const a='{{x}}'</script>",
                   "<script>const a='<slot>'</script>")),
    ({"layout.html": PAGE.decode().replace("<title>", "<title>{{ title }} "), "about.html": PAGE.decode()}, 1),
    ({"index.html": PAGE.decode().replace("<body>", "<body>{{ content }}")}, 1),
    ({"_layouts/default.html": PAGE.decode().replace("<body>", "<body>{{ content }}"), "promo.html": PAGE.decode()}, 1),
    *(({"src/pages/index." + kind: PAGE.decode(), "src/pages/%s.%s" % (name, kind): PAGE.decode()}, prs)
      for kind, name, prs in (("astro", "about", 0), ("ejs", "blog/post", 0), ("astro", "404", 1), ("ejs", "_head", 1),
                              ("ejs", "partials/top", 1), ("ejs", "emails/welcome", 1))),
    ({"src/pages/index.astro": PAGE.decode(), "src/pages/about.astro": "<Layout><p>x</p></Layout>",
      **{"src/components/c%d.astro" % i: PAGE.decode() for i in range(20)}}, 1),
    ({"src/layouts/Layout.astro": PAGE.decode(), "src/pages/index.astro": "<Layout/>",
      "src/pages/promo.astro": PAGE.decode()}, 1),
    ({"index.ejs": PAGE.decode(), "public/promo.html": PAGE.decode()}, 1),
    ({"index.ejs": PAGE.decode(), **{"p%d.ejs" % i: "<p>x</p>" for i in range(16)}}, 0),
])
def test_separate_pages_are_not_a_template(db, world, files, prs):
    """Несколько готовых страниц со своим head: счетчик на одной из них это не установка на сайт."""
    cid = repo_pass(db, world, files)
    assert len(world.github.prs) == prs
    assert codes(db, cid) == (["approve_repo_pr"] if prs else ["install_code"])
    if not prs:
        assert reasons(db, cid) == ["template_unclear"]


@pytest.mark.parametrize("counter, tag, title, adds", [
    (True, True, "Echo AI: счетчик Метрики и код подтверждения", ["counter", "tag"]),
    (True, False, "Echo AI: счетчик Метрики", ["counter"]),
    (False, True, "Echo AI: код подтверждения", ["tag"])])
def test_request_says_what_is_inside(db, world, counter, tag, title, adds):
    """Раунд 8, п. 13: заголовок, описание и карточка называют только то, что есть в запросе."""
    cid, uid = repo_site(db, world)
    if not counter:
        world.html_ids = ["555001"]
    if not tag:
        world.html_meta = True
    begin(db, cid, uid, [*ALL, "install_repo"])
    for _ in range(3):  # карточка та же и в проходе, который запрос отправил, и в следующих
        go(db, cid, world)
        if world.github.prs:
            assert ss.setup_of(db, cid).needs[0]["adds"] == adds
    [pr] = world.github.prs.values()
    assert pr["title"] == title
    assert ("код Яндекс Метрики" in pr["body"], "метатег" in pr["body"]) == (counter, tag)
    assert ("Счетчик Метрики этот запрос не добавляет" in pr["body"]) is not counter


def test_our_block_is_removed_from_a_page_with_neighbours(db, world):
    """Запрос приняли раньше, чем появилось правило о соседних страницах: отмена и замена работают."""
    cid, uid = repo_site(db, world)
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world, 2)
    world.github.merge(1)
    world.github.foreign_file("about.html", PAGE)
    go(db, cid, world)
    ss.undo(db, cid, ops(db, cid, "install_repo")[0].id, user_id=uid, runner=ss.InlineRunner(), deps=world)
    db.expire_all()
    assert ops(db, cid, "install_repo")[0].status == "rolled_back" and len(world.github.prs) == 2


def test_words_of_a_replacing_request():
    both, tag = ss.site_template.block("1", UIN, "a.html"), ss.site_template.block("", UIN, "a.html")
    assert ss._pr_words(both, tag)[0] == "Echo AI: счетчик Метрики"  # метатег уже стоял
    assert ss._pr_words(both, ss.site_template.block("2", UIN, "a.html"))[0] == "Echo AI: счетчик Метрики"
    title, body = ss._pr_words(tag, both)
    assert title == "Echo AI: обновить код на сайте" and "добавить" not in body
    assert "Прежний счетчик Метрики № 1 этот запрос убирает" in body
    title, body = ss._pr_words(tag, ss.site_template.block("1", "", "a.html"))  # приемка 1405, Д1
    assert title == "Echo AI: код подтверждения" and "№ 1 этот запрос убирает" in body
    assert "не добавляет и не меняет" not in body
    assert "№ 2 этот запрос убирает" in ss._pr_words(both, ss.site_template.block("2", UIN, "a.html"))[1]
    assert "убирает" not in ss._pr_words(both, tag)[1] + ss._pr_words(both, "")[1] + ss._pr_words(tag, "")[1]


def test_second_request_that_removes_the_old_counter_says_so(db, world):
    """Приемка 1405: в принятой вставке прежний счетчик, новый стоит на сайте сам, код Вебмастера понадобился позже."""
    cid, uid = repo_site(db, world)
    world.html_meta = True
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world, 2)
    world.github.merge(1)
    choose(db, cid, world)
    world.html_ids, world.html_meta = ["666002"], None
    world.hosts = {h: "NONE" for h in world.hosts}
    db.execute(update(Site).values(wm_state="NONE"))
    go(db, cid, world, 6)
    second = world.github.prs[2]
    assert second["title"] == "Echo AI: код подтверждения" and "№ 555001 этот запрос убирает" in second["body"]
    need = ss.setup_of(db, cid).needs[0]
    assert (need["code"], need["adds"], need["drops"]) == ("approve_repo_pr", ["tag"], "555001")


@pytest.mark.parametrize("error", ["unavailable", "not_found"])
def test_open_request_waits_for_the_counter(db, world, error):
    """Метрика не ответила или доступ потерян на время: нужен ли запрос, не знаем, поэтому не закрываем и не меняем."""
    cid, uid = repo_site(db, world)
    begin(db, cid, uid, [*ALL, "install_repo"])
    go(db, cid, world, 2)
    assert [pr["state"] for pr in world.github.prs.values()] == ["open"]
    world.totals_error = error
    go(db, cid, world, 2)
    assert [pr["state"] for pr in world.github.prs.values()] == ["open"]
    assert ss.setup_of(db, cid).status == "active"


def test_blog_does_not_get_a_counter_without_access(db, world):
    cid, uid = with_counter(db, world, engine="tilda")
    db.add(ClientBlog(client_id=cid, host="blog.client.example", verify_token="t" * 32, verified_at=now()))
    db.commit()
    world.totals_error = "not_found"
    begin(db, cid, uid)
    go(db, cid, world)
    assert db.scalar(select(ClientBlog.metrika_id)) is None and ops(db, cid, "install_blog") == []


@pytest.mark.parametrize("ids, chosen", [([], None), (["555001"], 555001)])
def test_only_counter_of_a_cut_list_is_asked(db, world, write_on, ids, chosen):
    """Второй подходящий мог остаться за пределом списка: сами берем, только если счетчик работает на сайте."""
    cid, uid = make(db, world)
    world.counters = [{"id": 555001, "name": "", "site": "client.example", "mirrors": []}] + [
        {"id": i, "name": "", "site": "other.org", "mirrors": []} for i in range(100, 199)]
    if ids:
        whole = world.probe
        code = '<script>ym(555001,"init",{})</script>'
        world.probe = lambda url: {**whole(url), "metrika": site_probe.find_counters(code)}
    begin(db, cid, uid)
    go(db, cid, world)
    assert ss.site_of(db, cid).metrika_counter_id == chosen
    asked = [n["reason"] for n in ss.setup_of(db, cid).needs if n["code"] == "choose_counter"]
    assert asked == ([] if chosen else ["list_full"])


# ---------- раунд 13: единственный свой счетчик, когда главную не прочитали целиком (решение 1421) ----------

def unread(world, how):
    """Главная закрыта, на ней менеджер тегов, прочитана не вся или номер в коде не прочитан."""
    real = SiteWorld.probe
    if how == "closed":
        world.probe_status = "unavailable"
    elif how == "manager":
        world.tag_manager = True
    else:
        world.probe = lambda url: real(world, url) | {"metrika": {"status": "not_determined", "ids": [], "unsure": how}}


def readable(world, running):
    world.probe_status, world.tag_manager, world.html_ids = "ok", False, running
    world.__dict__.pop("probe", None)


def unread_site(db, world, counters, how="closed"):
    cid, uid = make(db, world)
    wp_access(db, cid, uid, world)
    world.plugin = dict(EMPTY)
    world.counters = [dict(c) for c in counters]
    unread(world, how)
    begin(db, cid, uid)
    return cid, uid


def choice(db, cid):
    return [(n.get("reason"), {c["id"] for c in n["counters"]}) for n in ss.view(db, cid)["needs"]
            if n["code"] == "choose_counter"]


@pytest.mark.parametrize("how", ["closed", "manager", "truncated", "number"])
@pytest.mark.parametrize("running, chosen, asked", [
    (["555002"], None, [(None, {"555001", "555002"})]),  # работает другой счетчик аккаунта: решает человек
    ([], 555001, []),
])
def test_unread_page_leaves_the_only_own_counter_until_it_is_read(db, world, how, running, chosen, asked):
    cid, _ = unread_site(db, world, [OURS, THEIRS], how)
    world.visits[555001] = 0
    go(db, cid, world)
    assert choice(db, cid) == [("page_unread", {"555001"})]
    assert ss.site_of(db, cid).metrika_counter_id is None and world.plugin["metrika_id"] == ""
    readable(world, running)
    go(db, cid, world)
    assert ss.site_of(db, cid).metrika_counter_id == chosen and choice(db, cid) == asked
    assert world.plugin["metrika_id"] == (str(chosen) if chosen else "")


@pytest.mark.parametrize("domains, silent, chosen", [
    ({"client.example": 3}, None, 555001),  # визиты с этого сайта: счетчик верный, хотя страница закрыта
    ({"other.example": 3}, None, None), ({"client.example": 3}, "unavailable", None),
])
def test_unread_page_visits_prove_the_only_own_counter(db, world, domains, silent, chosen):
    cid, _ = unread_site(db, world, [OURS, THEIRS])
    world.visits[555001], world.domains, world.table_error = 3, domains, silent
    go(db, cid, world)
    assert ss.site_of(db, cid).metrika_counter_id == chosen
    assert bool(choice(db, cid)) is (chosen is None)


@pytest.mark.parametrize("case", ["alone", "busy", "on_page"])
def test_unread_page_does_not_ask_when_reading_it_would_change_nothing(db, world, case):
    """Других счетчиков нет, другой уже ведет соседний проект владельца или наш виден в прочитанной части."""
    cid, uid = unread_site(db, world, [OURS] if case == "alone" else [OURS, THEIRS],
                           "truncated" if case == "on_page" else "closed")
    world.visits[555001] = 0
    if case == "busy":
        other = make_client(db, "sosed", "https://other.example", baseline=False)
        db.add(Membership(user_id=uid, client_id=other, role="owner"))
        db.execute(update(Site).where(Site.client_id == other).values(metrika_counter_id=555002))
        db.commit()
    if case == "on_page":
        real = SiteWorld.probe
        world.probe = lambda url: real(world, url) | {
            "metrika": {"status": "found", "ids": ["555001"], "unsure": "truncated"}}
    go(db, cid, world)
    assert ss.site_of(db, cid).metrika_counter_id == 555001 and choice(db, cid) == []


def test_unread_page_by_client_link_does_not_ask(db, world, by_link):
    """Доступ по ссылке дан к одному домену: чужие счетчики не берем и на открытой странице."""
    cid, uid = by_link()
    client_allows(db, cid, uid, WRITE)
    world.counters, world.probe_status = [dict(OURS), dict(THEIRS)], "unavailable"
    world.visits[555001] = 0
    begin(db, cid, uid, CHECKED)
    go(db, cid, world)
    assert ss.site_of(db, cid).metrika_counter_id == 555001 and choice(db, cid) == []


def test_page_not_probed_yet_waits_without_a_question(db, world, monkeypatch):
    """Свежей пробы нет и прежнего результата тоже: не выбираем и не спрашиваем, проверяем скоро."""
    cid, _ = unread_site(db, world, [OURS, THEIRS])
    world.visits[555001] = 0
    monkeypatch.setattr(ss.site_check, "claim", lambda *a: ss.site_check.Claim("limited"))
    go(db, cid, world)
    setup = ss.setup_of(db, cid)
    assert ss.site_of(db, cid).metrika_counter_id is None and choice(db, cid) == []
    assert setup.next_at - now() < timedelta(seconds=ss.SOON + 5)


# ---------- раунд 14: журнал создания и отвергнутый токен (решение 1424) ----------

def lost_creation(db, world, engine):
    """Создание 70001 ушло, ответа нет, а в списке Яндекса пока пусто."""
    cid, uid = make(db, world, engine=engine)
    if engine == "wordpress":
        wp_access(db, cid, uid, world)
        world.plugin = dict(EMPTY)
    world.engine, world.create_mode = engine, "no:unavailable"
    begin(db, cid, uid)
    go(db, cid, world)
    return cid, uid


def older(db, minutes=20):
    db.execute(update(SiteSetupOp).values(created_at=func.now() - timedelta(minutes=minutes)))
    db.commit()


LATE = {"id": 70001, "name": "", "site": "client.example", "mirrors": []}
SECOND = {"id": 555002, "name": "Другой", "site": "client.example", "mirrors": []}
RUNS = '<script>ym(70001,"init",{})</script>'


@pytest.mark.parametrize("engine", ["wordpress", "tilda"])
def test_running_number_is_remembered_when_the_list_fails(db, world, write_on, engine, monkeypatch):
    """П. 1: номер уже работает на главной, а список Метрики в этот проход не прочитался."""
    cid, _ = lost_creation(db, world, engine)
    page, real = [RUNS], world.metrika_counters
    real_scan(world, page)

    def down(token):
        raise ApiError("unavailable")

    world.metrika_counters = down
    go(db, cid, world)
    assert ops(db, cid, "counter_create")[0].after["appeared"] == ["70001"]
    world.metrika_counters, world.counters, page[0] = real, [dict(SECOND)], "<p>кода нет</p>"
    go(db, cid, world)
    db.expire_all()
    assert ss.site_of(db, cid).metrika_counter_id is None and (world.plugin or EMPTY)["metrika_id"] == ""
    assert choice(db, cid) == [("created_unknown", {"555002"})]
    world.counters, page[0] = [dict(SECOND), dict(LATE)], RUNS
    go(db, cid, world, 2)
    db.expire_all()
    assert ss.site_of(db, cid).metrika_counter_id == 70001 and (world.plugin or EMPTY)["metrika_id"] == ""


@pytest.mark.parametrize("engine", ["wordpress", "tilda"])
def test_waiting_time_does_not_forget_the_running_number(db, world, write_on, engine):
    """П. 2: четверть часа прошла, а работавшего на сайте номера в списке нет. Другой счетчик сами не берем."""
    cid, _ = lost_creation(db, world, engine)
    page = [RUNS]
    real_scan(world, page)
    go(db, cid, world)
    older(db)
    go(db, cid, world)
    assert [o.status for o in ops(db, cid, "counter_create")] == ["unknown"]
    assert [(n["reason"], n["ids"]) for n in ss.setup_of(db, cid).needs if n["code"] == "foreign_counter"] == [
        ("created_unknown", ["70001"])]
    world.counters, page[0] = [dict(SECOND)], "<p>кода нет</p>"
    go(db, cid, world)
    db.expire_all()
    assert ss.site_of(db, cid).metrika_counter_id is None and (world.plugin or EMPTY)["metrika_id"] == ""
    assert choice(db, cid) == [("created_unknown", {"555002"})]
    world.counters, page[0] = [dict(SECOND), dict(LATE)], RUNS
    go(db, cid, world, 2)
    db.expire_all()
    assert ss.site_of(db, cid).metrika_counter_id == 70001 and (world.plugin or EMPTY)["metrika_id"] == ""


@pytest.mark.parametrize("how", ["new", "chosen"])
def test_person_settles_the_running_number(db, world, write_on, how):
    """Человек решил сам: нажал «Создать новый счетчик» или выбрал номер. Сверка закрыта и больше не держит."""
    cid, uid = lost_creation(db, world, "tilda")
    real_scan(world, [RUNS])
    go(db, cid, world)
    older(db)
    begin(db, cid, uid)  # обычное нажатие без «Создать новый» сверку не снимает
    go(db, cid, world)
    assert [o.status for o in ops(db, cid, "counter_create")] == ["unknown"] and world.created == 0
    world.create_mode = None
    if how == "new":
        begin(db, cid, uid, [*ALL, "counter_new"])
    else:
        db.execute(update(Site).where(Site.client_id == cid).values(metrika_counter_id=555002))
        db.commit()
    go(db, cid, world)
    assert ("failed", "not_created") in [(o.status, o.error) for o in ops(db, cid, "counter_create")]
    assert world.created == int(how == "new")


def rejecting(world, name, good=()):
    """Яндекс отвергает все токены, кроме good. Возвращает список принятых попыток."""
    real, tried = getattr(world, name), []

    def call(token, *args):
        tried.append(token)
        if token not in good:
            raise ApiError("token_rejected")
        return real(token, *args)

    setattr(world, name, call)
    return tried


def yandex_status(db, cid):
    db.expire_all()
    conn = connections.get(db, cid)
    return conn.status, conn.reason


@pytest.mark.parametrize("name", ["metrika_counters", "webmaster_hosts", "webmaster_verification"])
@pytest.mark.parametrize("alive", [True, False])
def test_rejected_token_is_renewed_once_then_asks_to_sign_in(db, world, write_on, name, alive):
    """П. 19: отказ токену это не вечное «Подключено»: обновили и повторили, не помогло: нужен новый вход."""
    cid, uid = make(db, world, engine="tilda")
    world.engine = "tilda"
    if name == "webmaster_verification":
        world.hosts["https:client.example:443"] = "NONE"
    tried = rejecting(world, name, ["NEW-ACCESS-TOKEN"] if alive else [])
    begin(db, cid, uid)
    go(db, cid, world)
    assert tried[:2] == ["tok-kuhni", "NEW-ACCESS-TOKEN"]
    if alive:
        assert yandex_status(db, cid)[0] == "active" and "reconnect_yandex" not in codes(db, cid)
        return
    assert yandex_status(db, cid) == ("needs_action", "api_rejected") and len(tried) == 2
    assert [n["code"] for n in ss.view(db, cid)["needs"]] == ["reconnect_yandex"]
    go(db, cid, world)
    assert len(tried) == 2  # мертвым токеном больше не ходим


def test_token_that_cannot_be_renewed_now_is_not_called_dead(db, world, write_on, monkeypatch):
    cid, uid = make(db, world, engine="tilda")
    rejecting(world, "metrika_counters")

    def down(self, refresh_token):
        raise y.OAuthError("сеть")

    monkeypatch.setattr(FakeGateway, "refresh", down)
    begin(db, cid, uid)
    go(db, cid, world)
    assert yandex_status(db, cid)[0] == "active" and "reconnect_yandex" not in codes(db, cid)


def test_access_given_during_the_refusal_stays_alive(db, world, write_on):
    """Пока Яндекс отвергал прежний токен, клиент вошел заново: новый доступ мертвым не считаем."""
    cid, uid = make(db, world, engine="tilda")
    real = world.metrika_create_counter

    def create(token, url, name):
        if token == "t2":
            return real(token, url, name)
        with session_factory()() as other:
            connections.save_tokens(other, cid, uid, "ya-kuhni", y.Tokens("t2", "r2", 9999999999, WRITE))
        raise ApiError("token_rejected")

    world.metrika_create_counter = create
    begin(db, cid, uid)
    go(db, cid, world)
    assert yandex_status(db, cid)[0] == "active"
    go(db, cid, world)
    assert world.created == 1


@pytest.mark.parametrize("whole", [True, False])
def test_refused_counter_and_refused_access_are_told_apart(db, world, whole):
    """Отчет закрыт: список тоже закрыт, значит отвергнут весь доступ, иначе только этот счетчик."""
    cid, uid = with_counter(db, world, engine="tilda")
    world.hosts["https:client.example:443"] = "VERIFIED"
    world.engine, world.totals_error = "tilda", "token_rejected"
    if whole:
        rejecting(world, "metrika_counters")
    begin(db, cid, uid)
    go(db, cid, world)
    assert yandex_status(db, cid)[0] == ("needs_action" if whole else "active")
    assert ("counter_no_access" in codes(db, cid)) is not whole


def test_refused_creation_asks_to_sign_in_and_stops_the_pass(db, world, write_on):
    """Токен отвергнут на записи: подключение ждет входа, дальше этот проход к Яндексу и на сайт не ходит."""
    cid, uid = make(db, world)
    wp_access(db, cid, uid, world)
    world.create_mode, world.plugin = "no:token_rejected", dict(EMPTY)
    begin(db, cid, uid)
    go(db, cid, world)
    assert yandex_status(db, cid) == ("needs_action", "api_rejected")
    assert ops(db, cid, "counter_create")[0].error == "token_rejected"
    assert codes(db, cid) == ["reconnect_yandex"] and world.added == world.plugin_writes == 0


def test_lost_access_stops_the_installation(db, world):
    cid, uid = with_counter(db, world)
    wp_access(db, cid, uid, world)
    world.plugin = dict(EMPTY)
    rejecting(world, "webmaster_hosts")
    begin(db, cid, uid)
    go(db, cid, world)
    assert codes(db, cid) == ["reconnect_yandex"] and world.plugin_writes == 0
