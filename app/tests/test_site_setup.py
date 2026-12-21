"""Настройка сайта под ключ (Issue #1207): ядро против поддельных Яндекса, WordPress и GitHub с настоящим состоянием.

База настоящая (PostgreSQL), часы настоящие: проход, который запомнил бы время до обнаружения (замечание к PR 1215),
здесь не сошелся бы. Главные утверждения: без согласия ни одной внешней записи; один счетчик при обрыве на любом шаге и
при двух запусках сразу; неизвестный исход решает чтение; отмена не зависит от согласия и возвращает только свое."""
import base64
import json
import threading
import time
import uuid
from datetime import timedelta

import httpx
import pytest
from fake_github import REPO, TOKEN, FakeGitHub
from helpers import FakeGateway
from sqlalchemy import func, select, text, update
from test_publisher import make_client

from echo_api import connections, repo_access, site_check
from echo_api import site_setup as ss
from echo_api import wp_credentials as wpc
from echo_api import yandex_oauth as y
from echo_api.database import session_factory
from echo_api.models import (
    AppUser,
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
        self.totals_error = None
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
            return {"status": self.probe_status, "reason": "не открылся"}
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
        return FakeGateway(), self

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
    monkeypatch.setattr(ss.Pass, "attach", lambda self, c: (_ for _ in ()).throw(MemoryError()))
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


class Delegated:
    """Подключение по ссылке: поля появятся с миграцией ссылки (PR 1241), здесь подставлены объектом."""

    def __init__(self, domain, consent):
        self.delegated_domain, self.write_consent_at = domain, consent


@pytest.mark.parametrize("conn, source, allowed", [
    (Delegated(None, None), "owner", True),
    (Delegated(None, None), "link", False),
    (Delegated("client.example", None), "owner", False),
    (Delegated("client.example", None), "link", False),
    (Delegated("www.client.example", now()), "link", True),
    (Delegated("other.example", now()), "link", False),
    (object(), "owner", True),
])
def test_write_into_client_account_needs_its_owner(conn, source, allowed):
    setup = SiteSetup(host="client.example", consent_source=source)
    assert ss._may_write_account(conn, setup) is allowed


@pytest.fixture
def by_link(db, world, monkeypatch):
    """Проект, доступ к Яндексу которому дал клиент по ссылке: by_link(consent) -> (cid, uid)."""
    def one(consent=True):
        cid, uid = make(db, world)
        monkeypatch.setattr(Connection, "delegated_domain", "client.example", raising=False)
        monkeypatch.setattr(Connection, "write_consent_at", now() if consent else None, raising=False)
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
    assert codes(db, cid) == ["check_account"] and ops(db, cid) == []
    assert (site.metrika_counter_id, site.webmaster_host_id, world.added) == (None, None, 0)
    offer = [a["code"] for a in ss.view(db, cid)["offer"]["actions"]]
    assert "account_checked" in offer and not {"counter_create", "counter_new"} & set(offer)


def test_link_account_after_check_gets_webmaster_but_no_counter(db, world, write_on, by_link):
    cid, uid = by_link()
    begin(db, cid, uid, CHECKED)
    go(db, cid, world, 2)
    assert (world.created, world.added) == (0, 1)
    need = next(n for n in ss.setup_of(db, cid).needs if n["code"] == "create_counter")
    assert need == {"code": "create_counter", "reason": "manual", "link": True}
    assert "account_checked" not in [a["code"] for a in ss.view(db, cid)["offer"]["actions"]]
    begin(db, cid, uid)  # обычный повтор подтверждение не теряет
    assert "account_checked" in ss.setup_of(db, cid).consent_actions


def test_account_check_does_not_pass_to_another_account(db, world, by_link):
    cid, uid = by_link()
    begin(db, cid, uid, CHECKED)
    ss.stop(db, cid, user_id=uid)  # согласие отозвано вместе с подтверждением
    begin(db, cid, uid)
    assert "account_checked" not in ss.setup_of(db, cid).consent_actions
    begin(db, cid, uid, CHECKED)
    connections.save_tokens(db, cid, uid, "ya-stranger", y.Tokens("t2", "r2", 9999999999, READ))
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
