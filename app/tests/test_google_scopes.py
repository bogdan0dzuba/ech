"""Набор прав Google из настройки сервера и флаги возможностей по выданным правам (Issue #354, часть A)."""
import logging
from urllib.parse import parse_qs, urlparse

import pytest
from helpers import ORIGIN, sign_in, state_of
from sqlalchemy import select
from test_google import BOTH, G_ACCESS, FakeGoogle, FakeGoogleApi, gconn, put_site
from test_person_locks import act, meet

from echo_api import google_oauth as g
from echo_api import site_setup
from echo_api import yandex_oauth as y
from echo_api.google_api import get_google_api
from echo_api.google_oauth import get_google_gateway
from echo_api.main import app
from echo_api.models import AppUser, Client

H = {"Origin": ORIGIN}
ENV = g.SCOPES_ENV


@pytest.fixture
def genv(env, monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "g-client.apps.googleusercontent.com")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "g-secret-value")
    monkeypatch.delenv(ENV, raising=False)


@pytest.fixture
def ggw(web):
    fake = FakeGoogle()
    app.dependency_overrides[get_google_gateway] = lambda: fake
    return fake


@pytest.fixture
def gapi(web):
    fake = FakeGoogleApi()
    app.dependency_overrides[get_google_api] = lambda: fake
    return fake


def connect(web, ga4=False):
    r = web.post("/api/connections/google/start", json={"ga4": True} if ga4 else None, headers=H)
    assert r.status_code == 200, r.text
    return web.get("/auth/google/callback", params={"code": "c", "state": state_of(r.json()["url"])})


# ---- разбор настройки ---------------------------------------------------------------------------

@pytest.mark.parametrize("raw,expected", [
    (None, ("gsc", "ga4")),  # не задана: как до настройки, оба права
    ("", ("gsc", "ga4")),
    ("   ", ("gsc", "ga4")),
    ("gsc", ("gsc",)),
    ("GSC", ("gsc",)),
    ("  gsc , ga4 ", ("gsc", "ga4")),
    ("ga4,gsc", ("gsc", "ga4")),  # порядок нормализуется
    ("gsc,gsc", ("gsc",)),
    ("ga4", ("ga4",)),
])
def test_offered_parses_and_normalizes(monkeypatch, raw, expected):
    if raw is None:
        monkeypatch.delenv(ENV, raising=False)
    else:
        monkeypatch.setenv(ENV, raw)
    assert g.offered() == expected


@pytest.mark.parametrize("raw", ["gsc;ga4", "gsc,,ga4", "gsc,", "all", "gsc ga4", "gsc,ga4,gtm", "webmasters", "0"])
def test_offered_invalid_is_none(monkeypatch, raw):
    monkeypatch.setenv(ENV, raw)
    assert g.offered() is None


def test_env_is_read_at_call_not_at_import(monkeypatch):
    monkeypatch.setenv(ENV, "gsc")
    assert g.offered() == ("gsc",)
    monkeypatch.setenv(ENV, "gsc,ga4")
    assert g.offered() == ("gsc", "ga4")


def test_invalid_setting_warns_once_without_secrets(genv, monkeypatch, caplog):
    monkeypatch.setenv(ENV, "gsc;bad")
    g._warned.clear()
    with caplog.at_level(logging.WARNING, logger="echo_api.google_oauth"):
        for _ in range(3):
            assert g.configured() is False
    lines = [r for r in caplog.records if ENV in r.getMessage()]
    assert len(lines) == 1
    assert "g-secret-value" not in lines[0].getMessage() and "g-client" not in lines[0].getMessage()


def test_invalid_setting_never_logs_the_value(genv, monkeypatch, caplog):
    monkeypatch.setenv(ENV, "gsc GOOGLE_CLIENT_SECRET=GOCSPX-abcdef")  # слитая строка env-файла (F6 приемки)
    g._warned.clear()
    with caplog.at_level(logging.WARNING, logger="echo_api.google_oauth"):
        assert g.configured() is False
    text = " ".join(r.getMessage() for r in caplog.records)
    assert ENV in text and "GOCSPX" not in text and "gsc GOOGLE" not in text


def test_configured_needs_keys_and_valid_setting(genv, monkeypatch):
    assert g.configured() is True
    monkeypatch.setenv(ENV, "gsc")
    assert g.configured() is True
    monkeypatch.setenv(ENV, "nonsense")
    assert g.configured() is False
    monkeypatch.setenv(ENV, "gsc")
    monkeypatch.delenv("GOOGLE_CLIENT_SECRET")
    assert g.configured() is False


# ---- start запрашивает только настроенные права ---------------------------------------------------

def scope_of(url):
    return parse_qs(urlparse(url).query)["scope"][0]


def test_start_default_asks_only_search_console(genv):
    # GA4 необязателен и просится только по явному согласию (решение 802)
    url, _ = g.start(b"k" * 40, "c1", "s1", y.MemoryNonceStore())
    assert scope_of(url) == g.GSC_SCOPE


def test_start_with_ga4_consent_asks_both(genv):
    url, _ = g.start(b"k" * 40, "c1", "s1", y.MemoryNonceStore(), ga4=True)
    assert scope_of(url) == BOTH


def test_start_gsc_setting_never_asks_ga4_even_with_consent(genv, monkeypatch):
    monkeypatch.setenv(ENV, "gsc")
    url, _ = g.start(b"k" * 40, "c1", "s1", y.MemoryNonceStore(), ga4=True)
    assert scope_of(url) == g.GSC_SCOPE


def test_start_gsc_only_asks_only_webmasters_readonly(genv, monkeypatch):
    monkeypatch.setenv(ENV, "gsc")
    url, _ = g.start(b"k" * 40, "c1", "s1", y.MemoryNonceStore())
    q = parse_qs(urlparse(url).query)
    assert q["scope"] == [g.GSC_SCOPE] and q["include_granted_scopes"] == ["false"]


def test_start_ga4_only(genv, monkeypatch):
    monkeypatch.setenv(ENV, "ga4")
    with pytest.raises(y.OAuthError):  # без согласия на GA4 просить нечего
        g.start(b"k" * 40, "c1", "s1", y.MemoryNonceStore())
    url, _ = g.start(b"k" * 40, "c1", "s1", y.MemoryNonceStore(), ga4=True)
    assert scope_of(url) == g.GA4_SCOPE


def test_start_route_ga4_only_setting_asks_ga4_without_consent(genv, web, db, gw, monkeypatch):
    """Решение владельца 19.12: подключение сразу просит все предлагаемые права чтения, согласие на GA4 не нужно."""
    monkeypatch.setenv(ENV, "ga4")
    sign_in(web)
    r = web.post("/api/connections/google/start", headers=H)
    assert r.status_code == 200 and scope_of(r.json()["url"]) == g.GA4_SCOPE


def test_start_route_asks_search_console_and_ga4_at_once(genv, web, db, gw, ggw, gapi):
    """Решение владельца 19.12: при подключении берем все, что нужно для работы. Тело {"ga4": ...} принимается для
    совместимости и набор не меняет; неверный тип по-прежнему 422."""
    sign_in(web)
    put_site(web)
    for body in (None, {}, {"ga4": False}, {"ga4": True}):
        kw = {} if body is None else {"json": body}
        assert scope_of(web.post("/api/connections/google/start", headers=H, **kw).json()["url"]) == BOTH, body
    for bad in ({"ga4": "yes"}, {"ga4": 1}):
        assert web.post("/api/connections/google/start", json=bad, headers=H).status_code == 422


def test_put_site_google_ga4_property_without_consent_flag(genv, web, db, gw, ggw, gapi):
    """Решение владельца 19.12: выбор уже установленного ресурса GA4 согласия не требует; флаг ga4_consent
    принимается для совместимости, строгий тип остается."""
    sign_in(web)
    put_site(web)
    connect(web, ga4=True)
    r = web.put("/api/site/google", json={"ga4_property_id": "111"}, headers=H)
    assert r.status_code == 200 and r.json()["ga4_property_id"] == "111", r.text
    loose = {"ga4_property_id": "111", "ga4_consent": "true"}  # строка вместо true: StrictBool не принимает
    assert web.put("/api/site/google", json=loose, headers=H).status_code == 422
    assert web.put("/api/site/google", json={"ga4_property_id": None}, headers=H).status_code == 200
    r = web.put("/api/site/google", json={"ga4_property_id": "111", "ga4_consent": False}, headers=H)
    assert r.status_code == 200


def test_start_route_invalid_setting_is_not_configured(genv, web, db, gw, monkeypatch):
    monkeypatch.setenv(ENV, "gsc;ga4")
    sign_in(web)
    r = web.post("/api/connections/google/start", headers=H)
    assert r.status_code == 503 and r.json() == {"error": "not_configured"}
    me = web.get("/api/me").json()
    assert me["google_available"] is False and me["google_offered"] == []


def test_start_route_asks_configured_scope(genv, web, db, gw, ggw, monkeypatch):
    monkeypatch.setenv(ENV, "gsc")
    sign_in(web)
    url = web.post("/api/connections/google/start", headers=H).json()["url"]
    assert scope_of(url) == g.GSC_SCOPE


# ---- complete и состав выданных прав ----------------------------------------------------------------

def test_complete_counts_known_read_scopes_regardless_of_setting(monkeypatch):
    monkeypatch.setenv(ENV, "gsc")
    assert g.complete(g.GA4_SCOPE) is True  # клиент, раньше выдавший GA4, не ломается после переключения
    assert g.complete(g.GSC_SCOPE) is True
    assert g.complete("openid email") is False and g.complete(None) is False


def test_old_ga4_client_keeps_working_after_switch_to_gsc(genv, web, db, gw, ggw, gapi, monkeypatch):
    sign_in(web)
    put_site(web)
    connect(web)  # настройка не задана: выданы оба права
    monkeypatch.setenv(ENV, "gsc")
    c = gconn(db)
    assert c.status == "active" and g.GA4_SCOPE in c.scopes
    body = web.post("/api/connections/google/discover", headers=H).json()
    assert body["analytics"]["status"] == "ok"  # выданное право работает, хотя больше не запрашивается
    me = web.get("/api/me").json()
    assert me["google_offered"] == ["gsc"]
    assert me["google_capabilities"]["ga4_read"] is True and me["google_capabilities"]["gsc_read"] is True


def test_removed_ga4_is_remembered_and_not_chosen_again(genv, web, db, gw, ggw, gapi):
    """#1046: отказ человека помнится, стирание системой им не считается, новый выбор отказ снимает."""
    sign_in(web)
    put_site(web)
    gapi.props = gapi.props[:1]  # все потоки прочитаны и подходит один: сервер берет его сам
    connect(web)

    def site():
        return web.get("/api/me").json()["site"]

    def declined():
        return site().get("ga4_declined", False)

    def choose(value):
        assert web.put("/api/site/google", json={"ga4_property_id": value}, headers=H).status_code == 200

    assert site()["ga4_property_id"] == "111" and declined() is False  # взято само (решение 1322)
    assert web.delete("/api/connections/google", headers=H).status_code == 200  # стерла система, не человек
    connect(web)
    assert site()["ga4_property_id"] == "111" and declined() is False

    choose(None)
    assert site()["ga4_property_id"] is None and declined() is True
    connect(web)  # после нового согласия снятое не возвращается, Search Console берется как раньше
    assert site()["ga4_property_id"] is None and site()["gsc_site_url"] is not None

    choose("111")
    assert declined() is False
    assert web.delete("/api/connections/google", headers=H).status_code == 200
    connect(web)
    assert site()["ga4_property_id"] == "111"


def test_removing_ga4_meets_site_setup_without_deadlock(genv, web, db, gw, ggw, gapi):
    """Запись отказа ссылается на клиента: клиент берется до сайта, иначе встречный запуск настройки дает 500."""
    sign_in(web)
    put_site(web)
    connect(web)
    cid, uid = db.scalar(select(Client.id)), db.scalar(select(AppUser.id))

    def setup(s):
        site_setup.start(s, cid, user_id=uid, actions=["webmaster_add"], version=site_setup.CONSENT_VERSION)

    _, saved = meet(db, act(db, setup), r"FROM site .*FOR UPDATE$",
                    lambda: web.put("/api/site/google", json={"ga4_property_id": None}, headers=H))
    assert saved.status_code == 200, saved.text


# ---- флаги возможностей ---------------------------------------------------------------------------

def test_capabilities_from_granted_scopes():
    off = {"gsc_read": False, "ga4_read": False, "gsc_write": False, "site_verify": False, "ga4_edit": False}
    assert g.capabilities(None) == off and g.capabilities("") == off
    assert g.capabilities(g.GSC_SCOPE) == dict(off, gsc_read=True)
    assert g.capabilities(g.GA4_SCOPE) == dict(off, ga4_read=True)
    assert g.capabilities(BOTH) == dict(off, gsc_read=True, ga4_read=True)
    assert g.capabilities("openid email profile") == off
    # резерв ступени 2 считается по правам: часть B добавит только права в запрос
    assert g.capabilities(g.GSC_WRITE_SCOPE)["gsc_write"] is True
    assert g.capabilities(g.SITE_VERIFY_SCOPE)["site_verify"] is True
    assert g.capabilities(g.GA4_EDIT_SCOPE)["ga4_edit"] is True


def test_start_never_requests_write_scopes(genv, monkeypatch):
    for raw in (None, "gsc", "ga4", "gsc,ga4"):
        if raw is None:
            monkeypatch.delenv(ENV, raising=False)
        else:
            monkeypatch.setenv(ENV, raw)
        url, _ = g.start(b"k" * 40, "c1", "s1", y.MemoryNonceStore(), ga4=True)
        granted = scope_of(url).split()
        assert set(granted) <= set(g.SCOPES)
        caps = g.capabilities(" ".join(granted))
        assert not (caps["gsc_write"] or caps["site_verify"] or caps["ga4_edit"])


def test_me_offered_empty_without_app_keys(env, web, db, gw, monkeypatch):
    monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
    monkeypatch.delenv(ENV, raising=False)
    sign_in(web)
    me = web.get("/api/me").json()
    assert me["google_available"] is False and me["google_offered"] == []  # поля не расходятся


def test_me_without_connection(genv, web, db, gw):
    sign_in(web)
    me = web.get("/api/me").json()
    assert me["google_available"] is True and me["google_offered"] == ["gsc", "ga4"]
    assert not any(me["google_capabilities"].values()) and len(me["google_capabilities"]) == 5


def test_me_capabilities_follow_actual_grant(genv, web, db, gw, ggw, monkeypatch):
    monkeypatch.setenv(ENV, "gsc")
    sign_in(web)
    ggw.scope = g.GSC_SCOPE
    connect(web)
    me = web.get("/api/me").json()
    assert me["google_offered"] == ["gsc"]
    assert me["google_capabilities"] == {
        "gsc_read": True, "ga4_read": False, "gsc_write": False, "site_verify": False, "ga4_edit": False}
    assert me["connections"][-1]["scopes"] == [g.GSC_SCOPE]  # прежние поля не тронуты


def test_me_capabilities_off_after_disconnect(genv, web, db, gw, ggw):
    sign_in(web)
    connect(web)
    assert web.get("/api/me").json()["google_capabilities"]["gsc_read"] is True
    assert web.delete("/api/connections/google", headers=H).status_code == 200
    assert not any(web.get("/api/me").json()["google_capabilities"].values())


# ---- discover: not_offered вместо not_granted -----------------------------------------------------

def test_discover_ga4_not_offered_when_setting_excludes_it(genv, web, db, gw, ggw, gapi, monkeypatch):
    monkeypatch.setenv(ENV, "gsc")
    sign_in(web)
    ggw.scope = g.GSC_SCOPE
    connect(web)
    body = web.post("/api/connections/google/discover", headers=H).json()
    assert body["analytics"] == {"status": "not_offered", "items": []}
    assert body["search_console"]["status"] == "ok"
    assert gapi.tokens == [G_ACCESS]  # к GA4 без права не ходим


def test_discover_ga4_not_granted_when_offered_but_declined(genv, web, db, gw, ggw, gapi):
    sign_in(web)
    ggw.scope = g.GSC_SCOPE
    connect(web)
    body = web.post("/api/connections/google/discover", headers=H).json()
    assert body["analytics"] == {"status": "not_granted", "items": []}


def test_discover_invalid_setting_keeps_not_granted(genv, web, db, gw, ggw, gapi, monkeypatch):
    sign_in(web)
    ggw.scope = g.GSC_SCOPE
    connect(web)
    monkeypatch.setenv(ENV, "gsc;ga4")  # ошибка оператора после подключения: не говорим «не предлагается»
    body = web.post("/api/connections/google/discover", headers=H).json()
    assert body["analytics"] == {"status": "not_granted", "items": []}


def test_discover_not_offered_both_when_setting_changes_from_ga4_only(genv, web, db, gw, ggw, gapi, monkeypatch):
    monkeypatch.setenv(ENV, "ga4")
    sign_in(web)
    ggw.scope = g.GA4_SCOPE
    connect(web, ga4=True)
    body = web.post("/api/connections/google/discover", headers=H).json()
    assert body["search_console"] == {"status": "not_offered", "items": []}
    assert body["analytics"]["status"] == "ok"


def test_save_without_scope_list_counts_all_requested(genv, db):
    """Google не прислал scope (запасной путь connections._requested): выданным считаем весь запрошенный набор, с
    решения владельца 19.12 это Search Console и GA4 (согласие просит оба)."""
    import uuid

    from echo_api import connections
    from echo_api.models import Client

    client = Client(name="no-scope", slug="no-scope-" + uuid.uuid4().hex[:6])
    db.add(client)
    db.commit()
    conn = connections.save_tokens(db, client.id, None, "", y.Tokens("a0", "r0", 9999999999, None), provider="google")
    assert set(conn.scopes.split()) == {g.GSC_SCOPE, g.GA4_SCOPE}
