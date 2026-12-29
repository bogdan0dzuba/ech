"""Добавление сайта клиента в Google Search Console за него (Issues #343, #357): модуль google_site.

Google, сайт и WordPress поддельные, но с настоящим состоянием: Google видит код, только если он правда стоит на сайте.
Главные утверждения: выключатель снят или права не даны, значит ни одной записи; чужой аккаунт не становится владельцем
сайта; обрыв на любом шаге и второй запуск ничего не портят; чужое значение на сайте не заменяется."""
import uuid
from datetime import timedelta
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from helpers import ORIGIN, sign_in, state_of
from notify_support import restore_hold
from sqlalchemy import func, select, update
from test_access_link import OK, back, browser, cid, create, issue, seen
from test_access_link import H as PHONE
from test_site_setup import EMPTY, SiteWorld, WordPressAdapter, wp_access
from test_site_setup import make as make_project

from echo_api import (
    access_site,
    blog,
    connections,
    google_routes,
    google_site,
    job_health,
    projects,
    shown_version,
    site_setup,
)
from echo_api import google_oauth as g
from echo_api import yandex_oauth as y
from echo_api.database import session_factory
from echo_api.google_api import MAX_ITEMS, ApiError, get_google_api
from echo_api.google_oauth import get_google_gateway
from echo_api.main import app
from echo_api.models import AppUser, AuditLog, Connection, GoogleSite, Membership, Site, SiteSetup, now

TAG = "abcdefghijklmnopqrstuvwxyz0123456789_-ABCDE"
WRITE = " ".join((g.GSC_SCOPE, g.GA4_SCOPE, *g.ADD_SCOPES))
READ = " ".join((g.GSC_SCOPE, g.GA4_SCOPE))
H = {"Origin": ORIGIN}
ADD = "/api/site/google/add"


class World(SiteWorld):
    """Сайт из тестов настройки плюс аккаунт Google: список сайтов, подтвержденные адреса и сбои по шагам."""

    def __init__(self, host="client.example"):
        super().__init__(host)
        self.sites, self.verified, self.log = [], set(), []
        self.fail = {}  # шаг: (ошибка, записалось ли)
        self.hook = {}
        self.final = self.url + "/"
        self.tag_on_page = False
        self.granted = WRITE
        self.refreshed = 0
        self.props = []
        self.metrics = []

    # --- Google ---
    def google(self):
        return self, self

    def exchange_code(self, code, revoke_missing=True):
        if not g.complete(self.granted):
            raise y.ScopesMissing("нет прав")
        return y.Tokens("g-access", "g-refresh", 9999999999, self.granted)

    def refresh(self, token):
        self.refreshed += 1
        return y.Tokens("g-new", "g-refresh", 9999999999, self.granted)

    def revoke(self, token):
        return True

    def ga4_properties(self, token):
        return [dict(p) for p in self.props]

    def _step(self, name, write=lambda: None):
        self.log.append(name)
        if name in self.hook:
            self.hook.pop(name)()
        error, landed = self.fail.pop(name, (None, True))
        if landed:
            write()
        if error:
            raise error

    def gsc_sites(self, token):
        self._step("list")
        return [{"site_url": s, "verified": s in self.verified or s.startswith("sc-domain:")} for s in self.sites]

    def gsc_verify_token(self, token, url):
        self._step("token")
        self.asked = url
        return TAG

    def gsc_verify_site(self, token, url):
        seen_tag = self.tag_on_page or (self.plugin or {}).get("google_verification") == TAG
        self._step("verify", lambda: self.verified.add(url) if seen_tag else None)
        return seen_tag

    def gsc_add_site(self, token, url):
        self._step("add", lambda: self.sites.append(url) if url not in self.sites else None)

    @property
    def writes(self):
        return [s for s in self.log if s != "list"]

    # --- сайт ---
    def probe(self, url):
        return {**super().probe(url), "final_url": self.final}

    def collect(self, client_id, sources=None):
        self.metrics.append(client_id)


class Now:
    """Исполнитель, который делает работу сразу."""

    def submit(self, fn, *args):
        fn(*args)


@pytest.fixture(autouse=True)
def add_on(monkeypatch):
    monkeypatch.setenv(g.ADD_ENV, "on")
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "test")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "test")


@pytest.fixture
def world(db):
    return World()


def make(db, world, slug="kuhni", scope=WRITE, engine="wordpress"):
    client, user = make_project(db, world, slug=slug, engine=engine)
    connections.save_tokens(db, client, user, "", y.Tokens("g-" + slug, "r", 9999999999, scope), provider="google")
    return client, user


def plugin(db, world, client, user, **values):
    wp_access(db, client, user, world)
    world.plugin = {**EMPTY, **values}


def row(db, client):
    db.expire_all()
    return db.scalar(select(GoogleSite).where(GoogleSite.client_id == client))


def chosen(db, client):
    db.expire_all()
    return db.scalar(select(Site.gsc_site_url).where(Site.client_id == client))


def by_link(db, client, host="client.example", consent=True, doubt=False, install=True):
    """Доступ Google дан по ссылке."""
    db.execute(update(Connection).where(Connection.client_id == client, Connection.provider == "google").values(
        delegated_domain=host, write_consent_at=now() if consent else None))
    site = db.scalar(select(Site).where(Site.client_id == client))
    if install:
        db.add(SiteSetup(site_id=site.id, client_id=client, host=host, status="active", consent_version="t",
                         consent_actions=["install_wordpress"], consent_at=now()))
    db.commit()


# ---------- сквозной путь ----------

def test_new_wordpress_site_is_verified_added_and_chosen(db, world):
    """Сайта в аккаунте нет: код ставит плагин, Google подтверждает, сайт добавлен и выбран, первый сбор начат."""
    client, user = make(db, world)
    plugin(db, world, client, user, metrika_id="555")
    world.final = "https://www.client.example/glavnaya?utm=1"
    assert google_site.arm(db, client, user)
    assert google_site.run(client, world) == "done"
    assert world.writes == ["token", "verify", "verify", "add"]
    assert world.asked == "https://www.client.example/"  # адрес, на котором сайт открывается на самом деле
    assert world.sites == ["https://www.client.example/"] == [chosen(db, client)]
    assert world.plugin == {**EMPTY, "metrika_id": "555", "google_verification": TAG}  # чужие поля не тронуты
    assert world.metrics == [client]
    done = row(db, client)
    assert (done.status, done.need, done.next_at, done.lease_token) == ("done", None, None, None)
    assert google_site.view(db, client)["status"] == "done"
    names = set(db.scalars(select(AuditLog.action).where(AuditLog.client_id == client)))
    assert {"google_site.tag", "google_site.verified", "google_site.added", "google_site.chosen"} <= names
    assert google_site.run(client, world) == "skipped" and len(world.writes) == 4
    # тот же код несет главная страница блога клиента (Issue #499), пока подключение и адрес те же
    assert google_site.current_tag(db, client, "https://client.example") == TAG
    assert google_site.current_tag(db, client, "https://drugoy.example") == ""


def expire(db, client):
    """Вход Google истек: так подключение помечает обновление токена."""
    conn = connections.get(db, client, provider="google")
    assert connections.mark_needs_action(db, conn, "refresh_rejected", used=conn.access_token_enc)


def blog_tag(db, client):
    """Код, который уйдет на главную блога клиента (выгрузка `blog-export`)."""
    return blog.verification_codes(db, client, db.scalar(select(Site).where(Site.client_id == client))
                                   )["google_verification"]


def login_again(db, client, user, scope=READ):
    """Повторный вход в кабинете: сайт уже выбран, поэтому прав добавлять сайт не просят."""
    connections.save_tokens(db, client, user, "", y.Tokens("g-again", "r", 9999999999, scope), provider="google")
    google_site.after_connect(db, client, user, Now())


def test_blog_keeps_the_code_until_google_is_disconnected(db, world):
    """Решение 1793: истекший вход и повторный вход код не убирают, убирает только отключение (Issue #499)."""
    client, user = make(db, world)
    plugin(db, world, client, user)
    google_site.arm(db, client, user)
    assert google_site.run(client, world) == "done"
    expire(db, client)
    assert blog_tag(db, client) == TAG
    login_again(db, client, user)
    assert blog_tag(db, client) == TAG
    assert google_site.current_tag(db, client, "https://drugoy.example") == ""
    connections.revoke(db, client, "google")
    assert blog_tag(db, client) == ""
    login_again(db, client, user)
    assert blog_tag(db, client) == ""  # после отключения прежний код не возвращается


def confirmed(db, world):
    """Код подтвержден, потом выбор сайта сняли и в новом аккаунте сайта нет."""
    client, user = make(db, world)
    plugin(db, world, client, user)
    google_site.arm(db, client, user)
    assert google_site.run(client, world) == "done"
    world.sites, world.log = [], []
    db.execute(update(Site).where(Site.client_id == client).values(gsc_site_url=None))
    db.commit()
    return client, user


def new_login(db, client, user, scope=WRITE):
    connections.save_tokens(db, client, user, "", y.Tokens(uuid.uuid4().hex, "r", 9999999999, scope),
                            provider="google")
    return google_site.arm(db, client, user)


@pytest.mark.parametrize("why", ["unavailable", "scope_missing", "app_unavailable", "rejected"])
def test_verified_code_stays_while_google_refuses_the_new_one(db, world, why):
    client, user = confirmed(db, world)
    assert new_login(db, client, user) and blog_tag(db, client) == TAG
    world.fail["token"] = (ApiError(why), False)
    google_site.run(client, world)
    assert world.log == ["list", "token"] and blog_tag(db, client) == TAG
    world.log = []
    db.execute(update(GoogleSite).values(lease_until=None))
    db.commit()
    google_site.run(client, world)
    assert "token" in world.log  # прежний код за свой не берется и после отказа


def test_new_code_replaces_the_verified_one(db, world):
    client, user = confirmed(db, world)
    new_login(db, client, user)
    other = TAG[::-1]
    world.gsc_verify_token = lambda token, url: other
    google_site.run(client, world)
    assert blog_tag(db, client) == other


def test_verified_code_stays_after_a_login_without_the_right_to_add(db, world):
    """Новое добавление не прошло: вход без права, в том числе после ручного выбора сайта или через 30 дней."""
    client, user = confirmed(db, world)
    assert new_login(db, client, user) and new_login(db, client, user)
    assert not new_login(db, client, user, scope=READ) and blog_tag(db, client) == TAG
    assert row(db, client).next_at is None and google_site.view(db, client)["status"] != "active"
    assert new_login(db, client, user)
    db.execute(update(Site).where(Site.client_id == client).values(gsc_site_url="https://client.example/"))
    db.commit()
    assert not new_login(db, client, user) and blog_tag(db, client) == TAG
    db.execute(update(Site).where(Site.client_id == client).values(gsc_site_url=None))
    db.commit()
    assert new_login(db, client, user)
    db.execute(update(GoogleSite).values(deadline_at=now() - timedelta(days=1)))
    db.commit()
    google_site.run(client, world)
    assert row(db, client).status == "expired"
    assert not new_login(db, client, user, scope=READ) and blog_tag(db, client) == TAG
    connections.revoke(db, client, "google")
    assert blog_tag(db, client) == ""


@pytest.mark.parametrize("seen", [True, False])
def test_row_with_an_address_and_no_code_asks_for_one(db, world, seen):
    """Такие строки остались от прежнего порядка записи: адрес есть, а кода Google тогда не дал."""
    client, user = make(db, world, engine="tilda")
    world.engine = "tilda"
    google_site.arm(db, client, user)
    db.execute(update(GoogleSite).values(property_url="https://client.example/", url_seen=seen, tag=None))
    db.commit()
    assert google_site.run(client, world) == "install_code" and row(db, client).tag == TAG


def test_address_guessed_from_the_project_is_marked_seen_later_with_the_same_code(db, world):
    client, user = make(db, world, engine="tilda")
    world.engine = "tilda"
    google_site.arm(db, client, user)
    assert google_site.run(client, world) == "install_code"
    db.execute(update(GoogleSite).values(url_seen=False, lease_until=None))
    db.commit()
    assert google_site.run(client, world) == "install_code"
    assert row(db, client).url_seen and world.writes.count("token") == 1


def test_new_add_for_another_address_does_not_carry_the_code(db, world):
    """Строка прежнего сайта осталась: ее код к новому адресу не относится."""
    client, user = confirmed(db, world)
    db.execute(update(Site).where(Site.client_id == client).values(url="https://drugoy.example"))
    db.commit()
    assert google_site.arm(db, client, user)
    assert row(db, client).tag is None and google_site.current_tag(db, client, "https://drugoy.example") == ""


def test_disconnected_google_gives_no_code_even_if_the_row_is_left(db, world):
    client, user = make(db, world)
    plugin(db, world, client, user)
    google_site.arm(db, client, user)
    google_site.run(client, world)
    db.execute(update(Connection).where(Connection.client_id == client, Connection.provider == "google")
               .values(status="revoked"))
    db.commit()
    assert blog_tag(db, client) == ""


def test_unfinished_code_stays_on_the_blog_until_google_is_disconnected(db, world):
    client, user = make(db, world, engine="tilda")
    world.engine = "tilda"
    google_site.arm(db, client, user)
    assert google_site.run(client, world) == "install_code"
    assert blog_tag(db, client) == TAG
    expire(db, client)
    assert blog_tag(db, client) == TAG
    assert not new_login(db, client, user, scope=READ) and blog_tag(db, client) == TAG
    connections.revoke(db, client, "google")
    assert blog_tag(db, client) == ""


def test_no_code_when_the_site_was_already_in_the_account_or_is_malformed(db, world):
    """Сайт уже подтвержден в аккаунте: кода мы не получали. Негодное значение из базы на блог не идет."""
    client, user = make(db, world)
    world.sites = ["sc-domain:client.example"]
    google_site.arm(db, client, user)
    assert google_site.run(client, world) == "done"
    assert row(db, client).tag is None and blog_tag(db, client) == ""
    db.execute(update(GoogleSite).where(GoogleSite.client_id == client).values(tag='"><script>'))
    db.commit()
    assert blog_tag(db, client) == ""


def test_no_code_without_the_right_to_add_the_site(db, world):
    client, user = make(db, world, scope=READ)
    assert not google_site.arm(db, client, user)
    assert google_site.run(client, world) == "skipped"
    assert blog_tag(db, client) == ""


@pytest.mark.parametrize("engine", ["tilda", "bitrix", "other", "unknown"])
def test_other_engines_get_the_code_and_finish_after_it_is_pasted(db, world, engine):
    client, user = make(db, world, engine=engine)
    world.engine = engine
    google_site.arm(db, client, user)
    assert google_site.run(client, world) == "install_code"
    view = google_site.view(db, client)
    assert view["tag"] == '<meta name="google-site-verification" content="%s" />' % TAG and view["status"] == "active"
    assert world.sites == [] and chosen(db, client) is None and world.plugin_writes == 0
    world.tag_on_page = True
    assert google_site.run(client, world) == "done"
    assert world.sites == ["https://client.example/"] == [chosen(db, client)]
    assert world.writes.count("token") == 1  # код тот же: человек его уже поставил


@pytest.mark.parametrize("listed, expected", [
    ("sc-domain:client.example", "sc-domain:client.example"),
    ("https://www.client.example/", "https://www.client.example/"),
])
def test_ready_property_is_chosen_without_any_write(db, world, listed, expected):
    client, user = make(db, world)
    world.sites, world.verified = [listed], {listed}
    google_site.arm(db, client, user)
    assert google_site.run(client, world) == "done"
    assert chosen(db, client) == expected and world.writes == []


@pytest.mark.parametrize("listed", [
    "https://client.example/", "https://client.example/blog/", "sc-domain:other.example"])
def test_unverified_part_or_foreign_property_does_not_count(db, world, listed):
    client, user = make(db, world, engine="tilda")
    world.sites = [listed]
    if not listed.endswith("example/"):
        world.verified = {listed}
    google_site.arm(db, client, user)
    assert google_site.run(client, world) == "install_code"
    assert chosen(db, client) is None and "add" not in world.log


# ---------- выключатель, права, согласие ----------

@pytest.mark.parametrize("case", ["switch", "scope", "chosen", "none"])
def test_nothing_starts_without_switch_rights_or_need(db, world, monkeypatch, case):
    client, user = make(db, world, scope=READ if case == "scope" else WRITE)
    if case == "switch":
        monkeypatch.delenv(g.ADD_ENV)
    if case == "chosen":
        db.execute(update(Site).values(gsc_site_url="sc-domain:client.example"))
        db.commit()
    if case == "none":
        db.execute(update(Connection).where(Connection.provider == "google").values(status="needs_action"))
        db.commit()
    assert google_site.arm(db, client, user) is False
    assert google_site.run(client, world) == "skipped" and world.log == [] and row(db, client) is None


def test_switch_turned_off_midway_stops_before_the_next_write(db, world, monkeypatch):
    client, user = make(db, world)
    plugin(db, world, client, user)
    google_site.arm(db, client, user)
    world.hook["token"] = lambda: monkeypatch.setenv(g.ADD_ENV, "off")
    assert google_site.run(client, world) == "stopped"
    assert world.writes == ["token"] and world.plugin_writes == 0 and world.sites == []
    assert google_site.sweep_once(Now(), world) == 0
    assert google_site.view(db, client)["offered"] is False


def test_link_access_needs_consent_and_the_same_domain(db, world):
    client, user = make(db, world)
    by_link(db, client, consent=False)
    assert google_site.arm(db, client, user) is False
    db.execute(update(Connection).values(write_consent_at=now(), delegated_domain="other.example"))
    db.commit()
    assert google_site.arm(db, client, user) is False and world.log == []


def test_foreign_account_never_becomes_the_owner_until_staff_confirms(db, world, monkeypatch):
    """Доступ дан по ссылке, связи аккаунта с сайтом не видно: ссылку могли переслать."""
    client, user = make(db, world)
    plugin(db, world, client, user)
    by_link(db, client)
    monkeypatch.setattr(google_site, "_doubted", lambda db, conn: True)
    google_site.arm(db, client, user)
    assert google_site.run(client, world) == "check_account" and world.log == [] and world.plugin_writes == 0
    conn = connections.get(db, client, provider="google")
    with pytest.raises(google_site.Refused) as e:
        google_site.confirm_account(db, client, user, "другое подключение")
    assert e.value.code == "connection_changed"
    google_site.confirm_account(db, client, user, shown_version.of(conn))
    assert google_site.run(client, world) == "done" and world.sites == ["https://client.example/"]


def test_confirmation_does_not_pass_to_another_account(db, world, monkeypatch):
    client, user = make(db, world)
    by_link(db, client)
    monkeypatch.setattr(google_site, "_doubted", lambda db, conn: True)
    google_site.arm(db, client, user)
    google_site.confirm_account(db, client, user, shown_version.of(connections.get(db, client, provider="google")))
    connections.save_tokens(db, client, user, "", y.Tokens("чужой", "r", 9999999999, WRITE), provider="google")
    by_link(db, client, install=False)
    google_site.arm(db, client, user)
    assert row(db, client).account_checked is False
    assert google_site.run(client, world) == "check_account" and world.log == []


def test_by_link_plugin_needs_the_staff_consent_to_write(db, world):
    client, user = make(db, world)
    plugin(db, world, client, user)
    by_link(db, client, install=False)
    google_site.arm(db, client, user)
    assert google_site.run(client, world) == "install_code" and world.plugin_writes == 0


# ---------- WordPress ----------

@pytest.mark.parametrize("prepare, need", [
    (lambda w: setattr(w, "plugin", {**EMPTY, "google_verification": "chuzhoy-kod-klienta"}), "plugin_other_value"),
    (lambda w: setattr(w, "plugin", None), "install_plugin"),
    (lambda w: setattr(w, "plugin_can_write", False), "allow_plugin"),
])
def test_plugin_obstacles_are_named_and_the_code_is_offered(db, world, prepare, need):
    client, user = make(db, world)
    plugin(db, world, client, user)
    prepare(world)
    before = world.plugin
    google_site.arm(db, client, user)
    assert google_site.run(client, world) == need
    assert world.plugin == before and world.plugin_writes == 0 and world.sites == []
    assert TAG in google_site.view(db, client)["tag"]


def test_wordpress_without_access_asks_for_the_plugin(db, world):
    client, user = make(db, world)
    google_site.arm(db, client, user)
    assert google_site.run(client, world) == "install_plugin"
    wp_access(db, client, user, world)
    world.plugin = dict(EMPTY)
    google_site.nudge(db, client)
    db.commit()
    assert google_site.sweep_once(Now(), world) == 1 and chosen(db, client) == "https://client.example/"


@pytest.mark.parametrize("mode, writes", [("lost", 1), ("drop", 0), (409, 0), (503, 0)])
def test_unclear_write_to_the_site_is_settled_by_reading(db, world, mode, writes):
    client, user = make(db, world)
    plugin(db, world, client, user)
    world.plugin_mode = mode
    google_site.arm(db, client, user)
    assert google_site.run(client, world) == "later" and world.plugin_writes == writes
    world.plugin_mode = None
    assert google_site.run(client, world) == "done" and world.plugin_writes == 1


# ---------- сбои Google и повторы ----------

@pytest.mark.parametrize("step", ["list", "token", "verify", "add"])
@pytest.mark.parametrize("landed", [False, True])
def test_break_on_any_step_is_repeated_without_doubles(db, world, step, landed):
    client, user = make(db, world)
    plugin(db, world, client, user, google_verification=TAG)
    world.fail[step] = (ApiError("unavailable"), landed)
    google_site.arm(db, client, user)
    assert google_site.run(client, world) == "later" and chosen(db, client) is None
    waiting = row(db, client)
    assert waiting.status == "active" and waiting.next_at > now() and waiting.lease_token is None
    assert google_site.run(client, world) == "done"
    assert world.sites == ["https://client.example/"] == [chosen(db, client)] and world.metrics == [client]


@pytest.mark.parametrize("error, need", [
    (ApiError("scope_missing", 403), "grant"),
    (ApiError("app_unavailable", 403), "app"),
    (ApiError("forbidden", 403), "refused"),
    (ApiError("forbidden", 403, rate=True), "later"),
    (ApiError("rate_limited", 429), "later"),
])
def test_refusals_have_names(db, world, error, need):
    client, user = make(db, world)
    world.fail["token"] = (error, False)
    google_site.arm(db, client, user)
    assert google_site.run(client, world) == need and world.sites == []


def test_rejected_token_is_refreshed_once(db, world):
    client, user = make(db, world)
    plugin(db, world, client, user)
    world.fail["list"] = (ApiError("token_rejected"), False)
    google_site.arm(db, client, user)
    assert google_site.run(client, world) == "done" and world.refreshed == 1


def test_full_list_is_not_read_as_missing(db, world):
    client, user = make(db, world)
    world.sites = ["https://s%d.example/" % i for i in range(MAX_ITEMS)]
    google_site.arm(db, client, user)
    assert google_site.run(client, world) == "too_many" and world.writes == []


def test_closed_site_waits_then_takes_the_project_address(db, world):
    client, user = make(db, world, engine="tilda")
    world.probe_status = "unavailable"
    google_site.arm(db, client, user)
    for _ in range(google_site.BLIND):
        assert google_site.run(client, world) == "later" and world.writes == []
    assert google_site.run(client, world) == "install_code" and world.asked == "https://client.example/"


def test_redirect_to_another_domain_is_not_added(db, world):
    client, user = make(db, world, engine="tilda")
    world.final = "https://parking.example/"
    google_site.arm(db, client, user)
    assert google_site.run(client, world) == "later" and world.writes == []


def test_waiting_ends_after_the_deadline(db, world):
    client, user = make(db, world, engine="tilda")
    google_site.arm(db, client, user)
    db.execute(update(GoogleSite).values(deadline_at=now() - timedelta(seconds=1)))
    db.commit()
    assert google_site.run(client, world) == "skipped" and row(db, client).status == "expired"
    view = google_site.view(db, client)
    assert view["status"] == "expired" and view["can_start"]
    google_site.check_now(db, client, user)
    assert row(db, client).status == "active"


# ---------- все меняется во время прохода ----------

def _other_account(db, client, user):
    return lambda: connections.save_tokens(db, client, user, "", y.Tokens("чужой", "r", 9999999999, WRITE),
                                           provider="google")


def _run_sql(db, statement):
    def go():
        db.execute(statement)
        db.commit()
    return go


@pytest.mark.parametrize("step", ["token", "verify", "add"])
@pytest.mark.parametrize("change", ["account", "address", "revoked"])
def test_change_during_a_pass_stops_it(db, world, step, change):
    client, user = make(db, world)
    plugin(db, world, client, user, google_verification=TAG)
    google_site.arm(db, client, user)
    if change == "account":
        world.hook[step] = _other_account(db, client, user)
    elif change == "address":
        world.hook[step] = _run_sql(db, update(Site).where(Site.client_id == client).values(url="https://new.example"))
    else:
        world.hook[step] = lambda: (connections.erase_google_data(db, client), db.commit())
    assert google_site.run(client, world) in ("stopped", "error")
    after = world.writes[world.writes.index(step) + 1:]
    assert after == [] and chosen(db, client) is None and world.metrics == []


def test_two_passes_at_once_do_the_work_once(db, world):
    client, user = make(db, world)
    plugin(db, world, client, user)
    google_site.arm(db, client, user)
    second = []
    world.hook["token"] = lambda: second.append(google_site.run(client, world))
    assert google_site.run(client, world) == "done" and second == ["skipped"]
    assert world.writes.count("add") == 1


def test_person_chose_a_property_meanwhile(db, world):
    client, user = make(db, world)
    plugin(db, world, client, user, google_verification=TAG)
    google_site.arm(db, client, user)
    world.hook["add"] = _run_sql(db, update(Site).values(gsc_site_url="sc-domain:client.example"))
    assert google_site.run(client, world) == "done"
    assert chosen(db, client) == "sc-domain:client.example" and world.metrics == []


def test_held_client_is_left_alone(db, world, monkeypatch):
    client, user = make(db, world)
    google_site.arm(db, client, user)
    monkeypatch.setattr(google_site.service_hold, "is_held", lambda db, cid: True)
    assert google_site.run(client, world) == "skipped" and world.log == []
    with pytest.raises(google_site.Refused) as e:  # кнопка говорит об остановке, а не обещает итог
        google_site.check_now(db, client, user)
    assert e.value.code == "service_hold"


def test_address_change_and_disconnect_erase_the_code(db, world):
    client, user = make(db, world, engine="tilda")
    google_site.arm(db, client, user)
    google_site.run(client, world)
    google_site.on_site_changed(db, client, "http://www.client.example/x")  # тот же сайт
    db.commit()
    assert row(db, client).tag == TAG
    google_site.on_site_changed(db, client, "https://new.example")
    db.commit()
    assert row(db, client) is None
    google_site.arm(db, client, user)
    connections.erase_google_data(db, client)
    db.commit()
    assert row(db, client) is None


def test_two_clients_do_not_mix(db):
    first, second = World("client.example"), World("second.example")
    a, ua = make(db, first, "one", engine="tilda")
    b, ub = make(db, second, "two", engine="tilda")
    google_site.arm(db, a, ua)
    google_site.arm(db, b, ub)
    google_site.run(a, first)
    assert row(db, b).tag is None and second.log == [] and google_site.view(db, b)["tag"] is None
    google_site.forget(db, a)
    db.commit()
    assert row(db, b) is not None


# ---------- находки самопроверки ----------

@pytest.mark.parametrize("step", ["list", "token", "verify"])
def test_code_of_the_previous_account_never_reaches_the_new_connection(db, world, step):
    """Google подключили заново другим аккаунтом, пока шел проход прежнего: его код в новую строку не попадает."""
    client, user = make(db, world, engine="tilda")
    google_site.arm(db, client, user)

    def swap():
        _other_account(db, client, user)()
        assert google_site.arm(db, client, user)

    world.hook[step] = swap
    assert google_site.run(client, world) == ("install_code" if step == "verify" else "stopped")
    fresh = row(db, client)
    # код в строке несет блог, проход нового подключения за свой его не берет: property_url пуст, код спросит заново
    assert (fresh.property_url, fresh.need, fresh.lease_token) == (None, None, None)
    asked = world.writes.count("token")
    assert google_site.run(client, world) == "install_code" and world.writes.count("token") == asked + 1


def test_button_restarts_the_work_left_from_the_previous_connection(db, world):
    """Google подключили заново, а запуск после этого не дошел: служба перезапустилась. Кнопка начинает с нынешним."""
    client, user = make(db, world, engine="tilda")
    google_site.arm(db, client, user)
    _other_account(db, client, user)()
    assert google_site.run(client, world) == "stopped"
    google_site.check_now(db, client, user)
    assert google_site.run(client, world) == "install_code"


def test_revoked_access_stops_right_before_the_write_to_the_site(db, world, monkeypatch):
    client, user = make(db, world)
    plugin(db, world, client, user)
    google_site.arm(db, client, user)
    read = WordPressAdapter.connect_state

    def read_then_revoke(adapter):
        state = read(adapter)
        _run_sql(db, update(Connection).where(Connection.provider == "google").values(status="revoked"))()
        return state

    monkeypatch.setattr(WordPressAdapter, "connect_state", read_then_revoke)
    assert google_site.run(client, world) == "stopped" and world.plugin_writes == 0


def test_code_hidden_by_a_cache_ends_with_a_request_to_the_person(db, world):
    client, user = make(db, world)
    plugin(db, world, client, user)
    google_site.arm(db, client, user)
    world.gsc_verify_site = lambda token, url: False  # в плагине код есть, на странице его не видно
    got = [google_site.run(client, world) for _ in range(google_site.BLIND + 1)]
    assert got == ["waiting"] * google_site.BLIND + ["code_not_visible"]
    assert TAG in google_site.view(db, client)["tag"] and world.plugin_writes == 1


def test_rights_for_a_part_of_the_site_do_not_make_an_owner(db, world):
    """По ссылке вошел подрядчик, у которого в Search Console только раздел сайта."""
    client, user = make(db, world, engine="tilda")
    by_link(db, client)
    world.sites = ["https://client.example/blog/"]
    world.verified = set(world.sites)
    google_site.arm(db, client, user)
    assert google_site.run(client, world) == "check_account" and world.writes == []
    google_site.confirm_account(db, client, user, shown_version.of(connections.get(db, client, provider="google")))
    assert google_site.run(client, world) == "install_code"


def test_guessed_address_is_checked_again(db, world):
    client, user = make(db, world, engine="tilda")
    world.probe_status = "unavailable"
    google_site.arm(db, client, user)
    for _ in range(google_site.BLIND + 1):
        google_site.run(client, world)
    assert row(db, client).property_url == "https://client.example/" and not row(db, client).url_seen
    world.probe_status, world.final = "ok", "https://www.client.example/"
    assert google_site.run(client, world) == "install_code" and world.asked == "https://www.client.example/"
    world.final = "https://client.example/"  # адрес показал сам сайт: больше не меняем, код уже могли поставить
    google_site.run(client, world)
    assert row(db, client).property_url == "https://www.client.example/" and world.writes.count("token") == 2


def test_disabled_employee_stops_the_work_and_another_continues(db, world):
    client, user = make(db, world)
    plugin(db, world, client, user, google_verification=TAG)
    google_site.arm(db, client, user)
    _run_sql(db, update(AppUser).where(AppUser.id == user).values(disabled_at=now()))()
    assert google_site.run(client, world) == "restart" and world.log == []
    other = AppUser(id=uuid.uuid4(), yandex_uid="new", yandex_login="new", display_name="new")
    db.add(other)
    db.flush()
    db.add(Membership(user_id=other.id, client_id=client, role="owner"))
    db.commit()
    _run_sql(db, update(GoogleSite).values(checked_at=None))()
    google_site.check_now(db, client, other.id)
    assert google_site.run(client, world) == "done"


@pytest.mark.parametrize("change", ["hold", "disabled"])
def test_hold_and_dismissal_stop_before_the_next_write(db, world, monkeypatch, change):
    client, user = make(db, world)
    plugin(db, world, client, user, google_verification=TAG)
    google_site.arm(db, client, user)
    world.hook["verify"] = (
        (lambda: monkeypatch.setattr(google_site.service_hold, "is_held", lambda db, cid: True)) if change == "hold"
        else _run_sql(db, update(AppUser).where(AppUser.id == user).values(disabled_at=now())))
    assert google_site.run(client, world) == ("stopped" if change == "hold" else "restart")
    assert "add" not in world.log and chosen(db, client) is None


@pytest.mark.parametrize("change", [{"host": "other.example"}, {"status": "off", "consent_at": None},
                                    {"consent_actions": ["counter_create"]}])
def test_by_link_consent_must_be_for_this_site_and_this_action(db, world, change):
    client, user = make(db, world)
    plugin(db, world, client, user)
    by_link(db, client)
    _run_sql(db, update(SiteSetup).values(**change))()
    google_site.arm(db, client, user)
    assert google_site.run(client, world) == "install_code" and world.plugin_writes == 0


@pytest.mark.parametrize("stale", ["row", "connection"])
def test_confirmation_needs_both_the_shown_and_the_current_connection(db, world, stale):
    client, user = make(db, world)
    google_site.arm(db, client, user)
    seen_version = row(db, client).conn_version
    _other_account(db, client, user)()  # строка еще прежняя, подключение уже другое
    if stale == "row":
        seen_version = shown_version.of(connections.get(db, client, provider="google"))
    with pytest.raises(google_site.Refused):
        google_site.confirm_account(db, client, user, seen_version)
    assert row(db, client).account_checked is False


def test_site_setup_events_reach_the_google_part(db, world, monkeypatch):
    client, user = make(db, world, engine="tilda")
    google_site.arm(db, client, user)
    google_site.run(client, world)
    assert row(db, client).next_at > now()
    site_setup.nudge(db, client)
    db.commit()
    assert row(db, client).next_at <= now()
    site_setup.on_site_changed(db, client, "https://new.example")
    db.commit()
    assert row(db, client) is None
    google_site.arm(db, client, user)
    site_setup.on_owner_changed(db, client)
    db.commit()
    assert row(db, client) is None


def test_background_loop_continues_the_google_part(monkeypatch):
    calls = []

    def swept():
        calls.append("google")
        raise SystemExit  # выход из бесконечного обхода

    monkeypatch.setattr(google_site, "sweep_once", swept)
    monkeypatch.setattr(site_setup, "sweep_once", lambda: calls.append("setup"))
    with pytest.raises(SystemExit):
        site_setup._sweep_loop(0, 0)
    assert calls == ["setup", "google"]


# ---------- кабинет ----------

@pytest.fixture
def goo(web, world, monkeypatch):
    app.dependency_overrides[get_google_gateway] = lambda: world
    app.dependency_overrides[get_google_api] = lambda: world
    app.dependency_overrides[google_site.get_deps] = lambda: world
    app.dependency_overrides[site_setup.get_runner] = Now
    return world


@pytest.fixture
def staff(web, gw):
    gw.scope = "login:info"
    sign_in(web)
    gw.scope = None
    return create(web, "client.example")


def google_start(web, headers, **body):
    resp = web.post("/api/connections/google/start", json=body or None, headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()["url"]


def asked(url):
    return set(parse_qs(urlsplit(url).query)["scope"][0].split())


def test_write_rights_are_asked_only_by_the_new_button_and_with_the_switch(web, staff, goo, monkeypatch):
    assert web.get("/api/me", headers=staff).json()["google_site_add"] is True
    assert asked(google_start(web, staff, add=True)) == {g.GA4_SCOPE, *g.ADD_SCOPES}
    assert asked(google_start(web, staff)) == {g.GSC_SCOPE, g.GA4_SCOPE}  # вкладка с прежними словами
    monkeypatch.setenv(g.ADD_ENV, "off")
    assert asked(google_start(web, staff, add=True)) == {g.GSC_SCOPE, g.GA4_SCOPE}
    assert web.get("/api/me", headers=staff).json()["google_site_add"] is False


def test_cabinet_path_from_the_button_to_the_added_site(web, staff, goo, db):
    goo.engine = "tilda"
    url = google_start(web, staff, add=True)
    assert web.get("/auth/google/callback", params={"code": "c", "state": state_of(url)}).status_code == 302
    view = web.get(ADD, headers=staff).json()
    assert (view["status"], view["need"]) == ("active", "install_code") and TAG in view["tag"]
    assert web.post(ADD, headers=staff).status_code == 429  # не чаще раза в полминуты
    db.execute(update(GoogleSite).values(checked_at=func.now() - timedelta(minutes=5)))
    db.commit()
    goo.tag_on_page = True
    assert web.post(ADD, headers=staff).json()["status"] == "done"
    assert chosen(db, cid(staff)) == "https://client.example/"
    me = web.get("/api/me", headers=staff).json()
    assert me["site"]["gsc_site_url"] == "https://client.example/"


def test_unticked_right_is_named_and_nothing_is_written(web, staff, goo):
    goo.granted = READ
    url = google_start(web, staff, add=True)
    web.get("/auth/google/callback", params={"code": "c", "state": state_of(url)})
    view = web.get(ADD, headers=staff).json()
    assert view["need"] == "grant" and goo.writes == []
    assert web.post(ADD, headers=staff).json() == {"error": "not_available"}


def test_unticked_search_console_keeps_the_working_access(web, staff, goo, db):
    """Чтение и добавление у Google одна отметка: сняв ее, человек не должен потерять и числа."""
    goo.granted = READ
    web.get("/auth/google/callback", params={"code": "c", "state": state_of(google_start(web, staff))})
    before = connections.get(db, cid(staff), provider="google").access_token_enc
    goo.granted = " ".join((g.GA4_SCOPE, g.SITE_VERIFY_SCOPE))
    state = state_of(google_start(web, staff, add=True))
    back_to = web.get("/auth/google/callback", params={"code": "c", "state": state})
    assert "connect_error=gsc_unticked" in back_to.headers["location"]
    db.rollback()
    conn = connections.get(db, cid(staff), provider="google")
    db.refresh(conn)
    assert conn.access_token_enc == before and g.GSC_SCOPE in conn.scopes


def test_support_does_not_see_the_code(web, staff, goo, monkeypatch):
    goo.engine = "tilda"
    web.get("/auth/google/callback", params={"code": "c", "state": state_of(google_start(web, staff, add=True))})
    assert web.get(ADD, headers=staff).json()["tag"]
    outsider = SimpleNamespace(client=SimpleNamespace(id=cid(staff)), role="support", outsider=True)
    seen_view = google_routes.get_add(outsider, session_factory()())
    assert seen_view["tag"] is None and seen_view["need"] == "install_code"


def test_google_answer_with_the_write_right_counts_as_reading(monkeypatch):
    """Google отдает ровно выданные права: webmasters без webmasters.readonly. На чтении держатся все сборщики."""
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "id")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "secret")
    reply = {"access_token": "a", "refresh_token": "r", "expires_in": 3600, "scope": " ".join(g.ADD_SCOPES)}
    assert g.GSC_SCOPE not in g.ADD_SCOPES
    assert g.GSC_SCOPE in g.exchange_code("c", post=lambda *a: dict(reply), now=0).scope.split()
    assert g.GSC_SCOPE in g.refresh("r", post=lambda *a: dict(reply), now=0).scope.split()


def test_switch_does_nothing_when_search_console_is_not_offered(monkeypatch):
    assert g.add_enabled()
    monkeypatch.setenv(g.SCOPES_ENV, "ga4")
    assert not g.add_enabled()


def test_routes_are_for_the_project_only(web, staff, goo, db):
    other = create(web, "second.example")
    url = google_start(web, staff, add=True)
    web.get("/auth/google/callback", params={"code": "c", "state": state_of(url)})
    assert web.get(ADD, headers=other).json()["status"] == "off"
    assert web.post(ADD, headers=other).status_code == 409 and web.get(ADD).status_code in (200, 401, 409)
    assert web.post(ADD, headers={projects.HEADER: staff[projects.HEADER]}).status_code == 403  # без Origin
    assert browser().get(ADD).status_code == 401
    assert web.post(ADD + "/account", headers=staff, json={"version": "x"}).json() == {"error": "connection_changed"}


# ---------- ссылка клиенту ----------

def press(phone, token, **over):
    """Нажатие кнопки, у которой сказано про добавление сайта."""
    resp = phone.post("/access-link/start", headers=PHONE,
                      json={"token": token, "provider": "google", "create": True, "add": True, **over})
    assert resp.status_code == 200, resp.text
    return parse_qs(urlsplit(resp.json()["url"]).query)


def test_link_asks_write_rights_only_with_the_words(web, staff, goo, monkeypatch):
    phone, token = browser(), issue(web, staff, "client.example")
    assert seen(phone, token)["google_add"] is True
    assert set(press(phone, token)["scope"][0].split()) == {g.GA4_SCOPE, *g.ADD_SCOPES}
    assert set(press(phone, token, add=False)["scope"][0].split()) == {g.GSC_SCOPE, g.GA4_SCOPE}
    assert set(press(phone, token, create=False)["scope"][0].split()) == {g.GSC_SCOPE, g.GA4_SCOPE}
    monkeypatch.setenv(g.ADD_ENV, "off")
    assert set(press(phone, token)["scope"][0].split()) == {g.GSC_SCOPE, g.GA4_SCOPE}


def _link_google(web, staff, db, **values):
    db.execute(update(GoogleSite).where(GoogleSite.client_id == cid(staff)).values(**values))
    db.commit()
    link = web.get("/api/access-link", headers=staff).json()
    return link["reasons"]["google"], link["google_notes"]["gsc"]


def test_link_client_with_empty_google_waits_for_staff_then_pastes_the_code(web, staff, goo, db):
    """У клиента пустой аккаунт Google и Тильда: доступ сохранен, сотрудник подтверждает аккаунт, клиент видит код."""
    goo.engine = "tilda"
    db.execute(update(Site).where(Site.client_id == cid(staff)).values(engine="tilda"))
    db.commit()
    phone, token = browser(), issue(web, staff, "client.example")
    assert back(phone, press(phone, token)["state"][0], "google").status_code == 303
    assert seen(phone, token)["google"] == {"status": "connected", "reason": "unproven"}
    view = web.get(ADD, headers=staff).json()
    assert view["need"] == "check_account" and view["by_link"] and goo.writes == []
    link = web.get("/api/access-link", headers=staff).json()
    assert link["reasons"]["google"] == "unproven" and link["google_notes"]["gsc"] is None  # шаг называет карточка
    resp = web.post(ADD + "/account", headers=staff, json={"version": view["version"]})
    assert resp.status_code == 202 and resp.json()["need"] == "install_code"
    # аккаунт подтвержден: «прав на сайт не видно» и «выберите сайт» больше не говорим (№1206, замечание 53)
    link = web.get("/api/access-link", headers=staff).json()
    assert link["reasons"]["google"] is None and link["google_notes"]["gsc"] is None
    db.rollback()
    assert _link_google(web, staff, db, status="expired") == (None, "none")  # карточка больше не ведет сайт
    assert _link_google(web, staff, db, status="active", conn_version="old") == ("unproven", "none")  # другой доступ
    db.execute(update(GoogleSite).values(conn_version=view["version"]))
    db.commit()
    data = {"channel": "tilda"}
    out = {"code": None}
    access_site._google(db, cid(staff), data, out)
    assert TAG in out["google"]["text"] and out["google"]["steps"]
    assert db.scalar(select(func.count()).select_from(AuditLog)
                     .where(AuditLog.action == "google_site.account_checked")) == 1


def test_link_client_returns_a_lost_access_before_the_site_is_added(web, staff, goo, db):
    goo.engine = "tilda"
    phone, token = browser(), issue(web, staff, "client.example")
    back(phone, press(phone, token)["state"][0], "google")
    db.execute(update(Connection).where(Connection.provider == "google").values(status="needs_action"))
    db.commit()
    back(phone, press(phone, token)["state"][0], "google")
    assert seen(phone, token)["google"] == {"status": "connected", "reason": "unproven"}
    assert web.get(ADD, headers=staff).json()["need"] == "check_account" and goo.writes == []


@pytest.mark.parametrize("state", ["gap", "lost"])
def test_write_rights_are_not_asked_when_the_site_is_already_chosen(web, staff, goo, db, state):
    """Сайт Search Console выбран: недостающий GA4 или потерянный доступ возвращаем без прав на запись."""
    goo.sites = goo.verified = ["https://client.example/"]
    goo.verified = set(goo.verified)
    goo.granted = g.GSC_SCOPE
    phone, token = browser(), issue(web, staff, "client.example")
    back(phone, press(phone, token)["state"][0], "google")
    assert chosen(db, cid(staff)) == "https://client.example/"
    if state == "lost":
        db.execute(update(Connection).where(Connection.provider == "google").values(status="needs_action"))
        db.commit()
    page = seen(phone, token)
    assert page["google_add"] is False
    assert page["google"].get("gap") == ["ga4"] if state == "gap" else page["google"]["status"] == "lost"
    assert set(press(phone, token)["scope"][0].split()) == {g.GSC_SCOPE, g.GA4_SCOPE}
    assert asked(google_start(web, staff, add=True)) == {g.GSC_SCOPE, g.GA4_SCOPE}


def test_link_without_the_ticked_right_connects_nothing(web, staff, goo, db):
    goo.granted = READ
    phone, token = browser(), issue(web, staff, "client.example")
    back(phone, press(phone, token)["state"][0], "google")
    assert seen(phone, token)["google"] == {"status": "failed", "reason": "scopes"}
    assert connections.get(db, cid(staff), provider="google") is None and goo.writes == []


def test_link_with_a_ready_site_writes_nothing(web, staff, goo, db):
    goo.sites, goo.verified = ["https://client.example/"], {"https://client.example/"}
    phone, token = browser(), issue(web, staff, "client.example")
    back(phone, press(phone, token)["state"][0], "google")
    assert seen(phone, token)["google"] == OK and goo.writes == []
    assert chosen(db, cid(staff)) == "https://client.example/"


def test_nothing_is_written_after_restore(db, world):
    """Issue #1635: база из копии. Проход ждет решения человека, кнопка говорит об этом, посреди прохода стоим."""
    client, user = make(db, world)
    plugin(db, world, client, user, google_verification=TAG)
    google_site.arm(db, client, user)
    restore_hold(db)
    assert google_site.run(client, world) == "skipped" and world.log == []
    wait = row(db, client).next_at - now()
    assert timedelta(minutes=9) < wait <= timedelta(minutes=10)
    with pytest.raises(google_site.Refused) as e:
        google_site.check_now(db, client, user)
    assert e.value.code == "restore_hold"
    restore_hold(db, None)
    world.hook["verify"] = lambda: restore_hold(db, "manual")
    _run_sql(db, update(GoogleSite).values(next_at=now()))()
    assert google_site.run(client, world) == "stopped"
    assert "add" not in world.log and chosen(db, client) is None


def test_setup_task_carries_the_google_code(web, staff, goo, db, monkeypatch):
    """Issue #1778, п. 6: в задании сотруднику тот же код Google, что у клиента на странице ссылки. На WordPress код
    ставит плагин, поддержке код не показываем."""
    seen = {"tag": "<meta google>", "need": "install_code", "channel": "tilda"}
    monkeypatch.setattr(google_site, "view", lambda *a: seen)
    values = lambda c=web, h=staff: c.get("/api/site/setup", headers=h).json()["values"]  # noqa: E731
    assert values()["google_tag"] == "<meta google>"
    for change in ({"channel": "wordpress"}, {"need": "plugin"}, {"tag": None, "need": None}):
        seen.update({"tag": "<meta google>", "need": "install_code", "channel": "tilda", **change})
        assert values()["google_tag"] is None


@pytest.mark.parametrize("code, counted", [("unavailable", True), ("rate_limited", True), ("forbidden", False)])
def test_temporary_google_refusal_reaches_job_health(db, world, monkeypatch, code, counted):
    """Issue #1811: проход кончался «позже», и сбой Google команда не видела."""
    monkeypatch.setattr(google_site, "passes", job_health.Passes())
    client, _user = make(db, world)
    assert google_site.arm(db, client, _user)
    world.fail["list"] = (ApiError(code), False)
    google_site.run(client, world)
    if counted:
        with pytest.raises(job_health.AllFailed):
            google_site.passes.take()
    else:
        assert google_site.passes.take() == 1


def test_client_site_trouble_is_not_a_google_failure(db, world, monkeypatch):
    """Запись кода на сайт клиента осталась непонятной: проход кончается «позже», но Google не отказывал."""
    monkeypatch.setattr(google_site, "passes", job_health.Passes())
    client, user = make(db, world)
    plugin(db, world, client, user)
    assert google_site.arm(db, client, user)
    monkeypatch.setattr(WordPressAdapter, "connect_write", lambda self, have, want: {"values": have})
    assert google_site.run(client, world) == "later"
    assert google_site.passes.take() == 0


def test_stopped_setup_releases_lease_after_login_without_write_access(db, world):
    client, user = confirmed(db, world)
    assert new_login(db, client, user)
    db.execute(update(GoogleSite).where(GoogleSite.client_id == client).values(
        lease_token=uuid.uuid4(), lease_until=now() + timedelta(minutes=5)))
    db.commit()
    assert not new_login(db, client, user, scope=READ)
    stopped = row(db, client)
    assert (stopped.status, stopped.next_at, stopped.lease_token, stopped.lease_until) == ("expired", None, None, None)
    assert blog_tag(db, client) == TAG


def test_old_address_without_code_still_requests_it_when_site_is_down(db, world):
    client, user = make(db, world, engine="tilda")
    world.engine = "tilda"
    probes = []

    def unavailable(url):
        probes.append(url)
        return {"status": "unavailable"}

    world.probe = unavailable
    assert google_site.arm(db, client, user)
    db.execute(update(GoogleSite).where(GoogleSite.client_id == client).values(
        property_url="https://client.example/", url_seen=False, tag=None))
    db.commit()
    assert google_site.run(client, world) == "install_code"
    assert probes and world.asked == "https://client.example/"
    assert world.writes == ["token", "verify"]
    saved = row(db, client)
    assert not saved.url_seen and saved.tag == TAG
