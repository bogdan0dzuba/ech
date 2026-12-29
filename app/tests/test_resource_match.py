"""Ресурс аналитики подходит к сайту клиента и не занят другим проектом аккаунта (Issue #494, docs/CONNECT-AUTO.md 4.2):
правило resource_match, 422 resource_mismatch и 409 resource_in_other_project на сохранении, признаки discover."""
import uuid
from datetime import date
from urllib.parse import parse_qsl, urlsplit

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, TOKEN, sign_in
from sqlalchemy import select, update
from test_connections import FakeApi
from test_google import BOTH, G_ACCESS, G_REFRESH, FakeGoogleApi
from test_person_locks import meet

from echo_api import api_routes, google_routes
from echo_api import connections as conn_svc
from echo_api import resource_match as rm
from echo_api import yandex_oauth as y
from echo_api.google_api import get_google_api
from echo_api.google_oauth import get_google_gateway
from echo_api.main import app
from echo_api.models import AppUser, Client, Connection, Membership, Site, SiteProbe
from echo_api.yandex_api import METRIKA_NO_ROBOTS, ApiError, YandexApi, get_api, host_of

H = {"Origin": ORIGIN}
PROJECT = "X-Echo-Project"


def at(project_id):
    return {**H, PROJECT: str(project_id)}


class UnusedGoogle:
    def refresh(self, refresh_token):  # токены живут до 9999999999: обновление не нужно
        raise AssertionError("не должно вызываться")


@pytest.fixture
def yapi(web):
    fake = FakeApi()
    fake.counters = [
        {"id": 11, "name": "Основной", "site": "example.ru"},
        {"id": 12, "name": "Чужой", "site": "other.ru"},
        {"id": 13, "name": "Зеркало", "site": "old-name.ru", "mirrors": ["www.example.ru", "x.example.org"]},
        {"id": 14, "name": "Кириллица", "site": "xn--80atjc.xn--p1ai"},
        {"id": 15, "name": "По коду", "site": "elsewhere.ru"},
    ]
    app.dependency_overrides[get_api] = lambda: fake
    return fake


@pytest.fixture
def gapi(web):
    fake = FakeGoogleApi()
    fake.props = [
        {"property_id": "111", "name": "Сайт", "account": "Акк", "streams": [
            {"measurement_id": "G-ABC1234", "uri": "https://www.example.ru"}]},
        {"property_id": "222", "name": "Чужой", "account": "Акк", "streams": [
            {"measurement_id": "G-OTHER12", "uri": "https://other.ru"}]},
        {"property_id": "333", "name": "Второй поток", "account": "Акк", "streams": [
            {"measurement_id": "G-OTHER34", "uri": "https://other.ru"},
            {"measurement_id": "G-ABC5678", "uri": "https://example.ru/shop"}]},
        {"property_id": "444", "name": "Потоки не читались", "account": "Акк", "streams": None},
        {"property_id": "555", "name": "Без веб-потоков", "account": "Акк", "streams": []},
        {"property_id": "666", "name": "Кириллица", "account": "Акк", "streams": [
            {"measurement_id": None, "uri": "https://окна.рф"}]},
    ]
    app.dependency_overrides[get_google_api] = lambda: fake
    app.dependency_overrides[get_google_gateway] = lambda: UnusedGoogle()
    return fake


@pytest.fixture
def genv(env, monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "g-client.apps.googleusercontent.com")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "g-secret-value")


def user_id(db, uid="1001"):
    return db.scalar(select(AppUser.id).where(AppUser.yandex_uid == uid))


def client_of(web):
    return web.get("/api/me").json()["client"]["id"]


def attach(db, client_id, uid="1001", google=False, scope=None):
    """Подключение Яндекса или Google проекта без OAuth (токены в базе шифруются как обычно)."""
    if google:
        tokens = y.Tokens(G_ACCESS, G_REFRESH, 9999999999, scope or BOTH)
        conn_svc.save_tokens(db, client_id, user_id(db, uid), "", tokens, provider=conn_svc.GOOGLE)
    else:
        tokens = y.Tokens(TOKEN, "REFRESH-TOKEN-456", 9999999999, "login:info metrika:read webmaster:hostinfo")
        conn_svc.save_tokens(db, client_id, user_id(db, uid), "9001", tokens)


def put_site(web, url="example.ru", counter=None, headers=H):
    body = {"url": url, "metrika_counter_id": counter}
    return web.put("/api/site", json=body, headers=headers)


def new_project(web, name="Лида", site_url="lida-ai.ru"):
    r = web.post("/api/projects", json={"name": name, "site_url": site_url}, headers=H)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def set_probe(db, client_id, url, ids, status="ok", counters_status="found"):
    view = {"url": url, "checked_at": "2026-12-14T10:00:00Z", "status": status, "reason": None, "engine": "wordpress",
            "counters": {"status": counters_status, "ids": ids}}
    db.merge(SiteProbe(client_id=client_id, host="example.ru", result=view, running=False))
    db.commit()


def err(r):
    return r.status_code, r.json()


# ---- правило без базы -------------------------------------------------------------------------------

def test_rule_counter_domain_mirror_www_and_punycode():
    c = {"id": 1, "site": "www.Example.ru", "mirrors": ["shop.example.ru"]}
    assert rm.counter_fits(c, "https://example.ru")
    assert rm.counter_fits({"id": 2, "site": "x.ru", "mirrors": ["https://www.example.ru/page"]}, "https://example.ru")
    assert rm.counter_fits({"id": 3, "site": "окна.рф"}, "https://xn--80atjc.xn--p1ai")  # юникод и punycode
    assert rm.counter_fits({"id": 4, "site": "xn--80atjc.xn--p1ai"}, "https://окна.рф")
    assert not rm.counter_fits({"id": 5, "site": "example.ru.evil.com"}, "https://example.ru")
    assert not rm.counter_fits({"id": 6, "site": "shop.example.ru"}, "https://example.ru")  # поддомен это другое имя
    assert not rm.counter_fits({"id": 7, "site": ""}, "https://example.ru")
    assert not rm.counter_fits({"id": 8, "site": "example.ru"}, None)  # сайта нет: сверять не с чем
    assert not rm.counter_fits({"id": 9, "site": "example.ru"}, "")


def test_rule_probe_proves_only_for_the_same_site_and_only_found_ids():
    c = {"id": 15, "site": "elsewhere.ru"}
    assert rm.counter_fits(c, "https://example.ru", frozenset({"15"}))
    assert not rm.counter_fits(c, "https://example.ru", frozenset({"16"}))
    assert not rm.counter_fits(c, "https://example.ru", frozenset())  # пусто: ни «за», ни «против», решает домен


def test_rule_ga4_streams_unknown_is_none_not_false():
    assert rm.ga4_fits({"streams": [{"uri": "https://www.example.ru"}]}, "https://example.ru") is True
    assert rm.ga4_fits({"streams": [{"uri": "https://окна.рф"}]}, "https://xn--80atjc.xn--p1ai") is True
    assert rm.ga4_fits({"streams": [{"uri": "https://other.ru"}, {"uri": ""}]}, "https://example.ru") is False
    assert rm.ga4_fits({"streams": []}, "https://example.ru") is False
    assert rm.ga4_fits({"streams": None}, "https://example.ru") is None
    assert rm.ga4_fits({"streams": None}, None) is False  # у проекта нет сайта: ничему не подходит


# ---- Метрика: сохранение ------------------------------------------------------------------------------

def test_counter_of_another_site_is_refused_and_nothing_is_saved(web, db, gw, yapi):
    sign_in(web)
    assert err(put_site(web, counter=12)) == (422, {"error": "resource_mismatch"})
    assert err(put_site(web, counter=999)) == (422, {"error": "resource_mismatch"})  # счетчика нет у клиента
    assert db.scalar(select(Site)) is None


@pytest.mark.parametrize("counter,url", [
    (11, "example.ru"),  # домен главного адреса
    (11, "https://www.example.ru"),  # www не мешает
    (13, "example.ru"),  # зеркало счетчика (главный адрес другой)
    (14, "окна.рф"),  # punycode и юникод это один сайт
])
def test_counter_fits_by_domain_or_mirror_is_saved(web, db, gw, yapi, counter, url):
    sign_in(web)
    r = put_site(web, url, counter)
    assert r.status_code == 200 and r.json()["metrika_counter_id"] == str(counter)


def test_counter_fits_by_number_found_on_the_home_page(web, db, gw, yapi):
    sign_in(web)
    cid = client_of(web)
    assert put_site(web).status_code == 200
    assert err(put_site(web, counter=15)) == (422, {"error": "resource_mismatch"})  # пробы еще не было
    set_probe(db, cid, "https://example.ru", ["15"])
    assert put_site(web, counter=15).json()["metrika_counter_id"] == "15"
    set_probe(db, cid, "https://example.ru", ["15"], status="no_data", counters_status="no_data")  # сайт не открылся
    assert put_site(web, counter=12).status_code == 422  # проба не помогает чужому счетчику
    assert put_site(web, counter=15).status_code == 200  # уже сохраненный не сверяется заново
    set_probe(db, cid, "https://another.ru", ["12"])  # проба другого адреса не доказательство
    assert put_site(web, counter=12).status_code == 422


def test_unreadable_probe_does_not_decide_against_a_domain_match(web, db, gw, yapi):
    sign_in(web)
    set_probe(db, client_of(web), "https://example.ru", [], status="no_data", counters_status="no_data")
    assert put_site(web, counter=11).status_code == 200  # решает домен


def test_same_saved_counter_is_not_checked_again_and_stays(web, db, gw, yapi):
    sign_in(web)
    assert put_site(web, counter=11).status_code == 200
    yapi.metrika_error = "unavailable"  # Яндекс упал: повторная правка сайта с тем же счетчиком не ломается
    r = put_site(web, counter=11)
    assert r.status_code == 200 and r.json()["metrika_counter_id"] == "11"
    # прежний неподходящий выбор (сайт сменился или счетчик сменил адрес) молча не снимается
    db.execute(Site.__table__.update().values(metrika_counter_id=12))
    db.commit()
    r = put_site(web, counter=12)
    assert r.status_code == 200 and r.json()["metrika_counter_id"] == "12"
    assert put_site(web, counter=11).status_code == 409  # а новый выбор сверяется, и без данных его нет


def test_no_data_to_check_is_a_refusal_and_keeps_the_saved_value(web, db, gw, yapi):
    sign_in(web)
    assert put_site(web, counter=11).status_code == 200
    for error in ("unavailable", "token_rejected", "rate_limited"):
        yapi.metrika_error = error
        assert err(put_site(web, counter=13)) == (409, {"error": "resource_unverifiable"})
    db.expire_all()
    assert db.scalar(select(Site.metrika_counter_id)) == 11  # сохраненное не тронуто
    yapi.metrika_error = None
    conn = conn_svc.get(db, client_of(web))
    conn_svc.revoke(db, conn.client_id)
    assert err(put_site(web, counter=13)) == (409, {"error": "not_connected"})
    assert put_site(web, counter=11).status_code == 200  # то же значение без сверки
    assert put_site(web).json()["metrika_counter_id"] is None  # пустое значение снимает выбор без сверки


def test_counter_list_cut_by_the_limit_is_unverifiable_not_foreign(web, db, gw, yapi):
    sign_in(web)
    yapi.counters = [{"id": 1000 + i, "name": "N", "site": "other.ru"} for i in range(100)]
    assert err(put_site(web, counter=11)) == (409, {"error": "resource_unverifiable"})
    yapi.counters = yapi.counters[:99]
    assert err(put_site(web, counter=11)) == (422, {"error": "resource_mismatch"})


def test_counter_checked_against_the_new_address_not_the_old_one(web, db, gw, yapi):
    sign_in(web)
    assert put_site(web, "other.ru", 12).status_code == 200
    assert put_site(web, "example.ru", 13).status_code == 200  # сверка по адресу из тела, не по прежнему сайту
    assert put_site(web, "other.ru", 11).status_code == 422


# ---- Метрика: тот же счетчик в другом проекте аккаунта; изоляция аккаунтов -------------------------------------

def test_counter_of_another_project_of_the_same_account_is_conflict(web, db, gw, yapi):
    sign_in(web)
    first = client_of(web)
    assert put_site(web, counter=11).status_code == 200
    second = new_project(web, "Лида", "lida-ai.ru")
    attach(db, second)
    yapi.counters.append({"id": 21, "name": "Лида", "site": "lida-ai.ru"})
    assert err(put_site(web, "lida-ai.ru", 11, at(second))) == (422, {"error": "resource_mismatch"})
    yapi.counters[0]["mirrors"] = ["lida-ai.ru"]  # теперь подходит и по домену, но занят первым проектом
    assert err(put_site(web, "lida-ai.ru", 11, at(second))) == (409, {"error": "resource_in_other_project"})
    assert put_site(web, "lida-ai.ru", 21, at(second)).status_code == 200  # свободный счетчик принимается
    db.expire_all()
    assert db.scalar(select(Site.metrika_counter_id).where(Site.client_id == first)) == 11
    # повтор тем же сохраненным значением в первом проекте работает
    assert put_site(web, counter=11, headers=at(first)).status_code == 200


def test_client_a_never_sees_or_collides_with_projects_of_client_b(web, db, gw, yapi):
    sign_in(web)
    mine = client_of(web)
    gw.info = y.YandexUser("2002", "petr", "Петр")
    other = TestClient(app, follow_redirects=False)
    sign_in(other)
    b = client_of(other)
    attach(db, b, "2002")
    db.get(Client, b).name = "СЕКРЕТНЫЙ-ПРОЕКТ-Б"
    db.commit()
    assert put_site(other, "example.ru", 11).status_code == 200  # у Б тот же счетчик (в этой модели Яндекс общий)
    # клиент А берет тот же номер: чужие аккаунты друг на друга не смотрят, конфликта нет
    assert put_site(web, "example.ru", 11).status_code == 200
    r = web.post("/api/connections/yandex/discover", headers=H)
    assert r.status_code == 200
    assert "СЕКРЕТНЫЙ-ПРОЕКТ-Б" not in r.text
    assert all(c["in_other_project"] is None for c in r.json()["metrika"]["items"])
    assert rm.other_projects(db, db.get(AppUser, user_id(db, "1001")), uuid.UUID(mine)) == {"metrika": {}, "ga4": {}}


# ---- Метрика: discover ------------------------------------------------------------------------------------

def test_discover_marks_fits_selected_and_other_project(web, db, gw, yapi):
    sign_in(web)
    first = client_of(web)
    set_probe(db, first, "https://example.ru", ["15"])
    assert put_site(web, counter=11).status_code == 200
    second = new_project(web, "Лида", "lida-ai.ru")
    attach(db, second)
    yapi.counters.append({"id": 21, "name": "Лида", "site": "lida-ai.ru"})
    assert put_site(web, "lida-ai.ru", 21, at(second)).status_code == 200
    r = web.post("/api/connections/yandex/discover", headers=at(first))
    items = {c["id"]: c for c in r.json()["metrika"]["items"]}
    assert {i: c["fits"] for i, c in items.items()} == {"11": True, "12": False, "13": True, "14": False, "15": True,
                                                       "21": False}
    assert items["11"]["selected"] is True and items["12"]["selected"] is False
    assert items["21"]["in_other_project"] == {"name": "Лида"} and items["11"]["in_other_project"] is None
    assert all("suggested" in c and "mirrors" not in c for c in items.values())  # зеркала наружу не отдаем
    assert [c["id"] for c in items.values() if c["suggested"]] == ["11"]
    hosts = {h["id"]: h for h in r.json()["webmaster"]["items"]}
    assert hosts["https:example.ru:443"]["fits"] is True and hosts["https:other.ru:443"]["fits"] is False
    assert hosts["https:example.ru:443"]["suggested"] is True


def test_discover_keeps_a_saved_foreign_choice_visible_as_selected_and_not_fitting(web, db, gw, yapi):
    sign_in(web)
    assert put_site(web, counter=11).status_code == 200
    db.execute(Site.__table__.update().values(metrika_counter_id=12))
    db.commit()
    items = {c["id"]: c for c in web.post("/api/connections/yandex/discover", headers=H).json()["metrika"]["items"]}
    assert items["12"]["selected"] is True and items["12"]["fits"] is False
    assert web.get("/api/me").json()["site"]["metrika_counter_id"] == "12"  # молча не снято


def test_discover_without_a_site_fits_nothing(web, db, gw, yapi):
    sign_in(web)
    items = web.post("/api/connections/yandex/discover", headers=H).json()["metrika"]["items"]
    assert [c["fits"] for c in items] == [False] * 5 and all(c["selected"] is False for c in items)


# ---- GA4 -------------------------------------------------------------------------------------------------

def put_google(web, body, headers=H):
    # ресурс GA4 сохраняется только с явным согласием клиента (решение 802): здесь проверяется сверка, согласие дано
    if body.get("ga4_property_id") and "ga4_consent" not in body:
        body = {**body, "ga4_consent": True}
    return web.put("/api/site/google", json=body, headers=headers)


def test_ga4_property_of_another_site_is_refused(genv, web, db, gw, gapi):
    sign_in(web)
    assert put_site(web).status_code == 200
    attach(db, client_of(web), google=True)
    for pid in ("222", "555", "777"):  # другой домен, нет веб-потоков, нет у клиента
        assert err(put_google(web, {"ga4_property_id": pid})) == (422, {"error": "resource_mismatch"}), pid
    assert db.scalar(select(Site.ga4_property_id)) is None


@pytest.mark.parametrize("pid", ["111", "333"])  # www; один из нескольких потоков
def test_ga4_property_fits_by_any_stream_domain(genv, web, db, gw, gapi, pid):
    sign_in(web)
    assert put_site(web).status_code == 200
    attach(db, client_of(web), google=True)
    r = put_google(web, {"ga4_property_id": pid})
    assert r.status_code == 200 and r.json()["ga4_property_id"] == pid


def test_ga4_punycode_site(genv, web, db, gw, gapi):
    sign_in(web)
    assert put_site(web, "xn--80atjc.xn--p1ai").status_code == 200
    attach(db, client_of(web), google=True)
    assert put_google(web, {"ga4_property_id": "666"}).status_code == 200


def test_ga4_unread_streams_and_missing_data_are_unverifiable_and_keep_the_saved_value(genv, web, db, gw, gapi):
    sign_in(web)
    assert put_site(web).status_code == 200
    assert err(put_google(web, {"ga4_property_id": "111"})) == (409, {"error": "not_connected"})
    attach(db, client_of(web), google=True)
    assert put_google(web, {"ga4_property_id": "111"}).status_code == 200
    assert err(put_google(web, {"ga4_property_id": "444"})) == (409, {"error": "resource_unverifiable"})
    gapi.ga_error = "unavailable"
    assert err(put_google(web, {"ga4_property_id": "333"})) == (409, {"error": "resource_unverifiable"})
    gapi.ga_error = "token_rejected"
    assert err(put_google(web, {"ga4_property_id": "333"})) == (409, {"error": "resource_unverifiable"})
    gapi.ga_error = None
    db.expire_all()
    assert db.scalar(select(Site.ga4_property_id)) == "111"


def test_ga4_scope_not_granted_is_a_separate_permanent_code_and_asks_nothing_from_google(genv, web, db, gw, gapi):
    """Нет права GA4 в выданных: постоянная причина, свой код (кабинет просит выдать доступ заново)."""
    sign_in(web)
    assert put_site(web).status_code == 200
    assert put_google(web, {"ga4_property_id": "111"}).status_code == 409  # Google не подключен: not_connected
    attach(db, client_of(web), google=True, scope=BOTH.split()[0])  # только Search Console
    assert err(put_google(web, {"ga4_property_id": "111"})) == (409, {"error": "ga4_not_granted"})
    assert err(put_google(web, {"ga4_property_id": "444"})) == (409, {"error": "ga4_not_granted"})
    assert gapi.tokens == [] and gapi.point_calls == []  # к Google не обращались
    # временные причины остаются прежним кодом
    attach(db, client_of(web), google=True)
    gapi.ga_error = "unavailable"
    assert err(put_google(web, {"ga4_property_id": "111"})) == (409, {"error": "resource_unverifiable"})
    # снятие выбора и выбор сайта Search Console права GA4 не требуют
    gapi.ga_error = None
    attach(db, client_of(web), google=True, scope=BOTH.split()[0])
    assert put_google(web, {"ga4_property_id": None}).status_code == 200
    assert put_google(web, {"gsc_site_url": "sc-domain:example.ru"}).status_code == 200
    db.expire_all()
    assert db.scalar(select(Site.ga4_property_id)) is None


# ---- точечный запрос потоков одного ресурса (Issue #494, пункт д) -----------------------------------------------
def fill_to_the_limit(gapi, extra=0):
    """Список как у аккаунта с большим числом ресурсов: ровно MAX_ITEMS записей чужих сайтов (список обрезан)."""
    from echo_api import google_api as gapi_mod
    gapi.props = [{"property_id": str(9000 + i), "name": "Ф", "account": "Акк", "streams": [
        {"measurement_id": None, "uri": "https://filler.ru"}]} for i in range(gapi_mod.MAX_ITEMS + extra)]


def test_ga4_unread_streams_point_lookup_fits_by_domain(genv, web, db, gw, gapi):
    sign_in(web)
    assert put_site(web).status_code == 200
    attach(db, client_of(web), google=True)
    gapi.point["444"] = [{"measurement_id": "G-NEW0001", "uri": "https://www.example.ru"}]
    r = put_google(web, {"ga4_property_id": "444"})
    assert r.status_code == 200 and r.json()["ga4_property_id"] == "444"
    assert gapi.point_calls == ["444"]  # ровно один точечный запрос


def test_ga4_unread_streams_point_lookup_other_domain_is_mismatch(genv, web, db, gw, gapi):
    sign_in(web)
    assert put_site(web).status_code == 200
    attach(db, client_of(web), google=True)
    gapi.point["444"] = [{"measurement_id": "G-NEW0001", "uri": "https://other.ru"}]
    assert err(put_google(web, {"ga4_property_id": "444"})) == (422, {"error": "resource_mismatch"})
    assert gapi.point_calls == ["444"]
    db.expire_all()
    assert db.scalar(select(Site.ga4_property_id)) is None


def test_ga4_point_lookup_fits_by_the_stream_id_found_on_the_home_page(genv, web, db, gw, gapi):
    sign_in(web)
    cid = client_of(web)
    assert put_site(web).status_code == 200
    attach(db, cid, google=True)
    gapi.point["444"] = [{"measurement_id": "G-PROBE01", "uri": ""}]
    assert put_google(web, {"ga4_property_id": "444"}).status_code == 422  # пробы нет
    set_probe_ga4(db, cid, "https://example.ru", ["G-PROBE01"])
    assert put_google(web, {"ga4_property_id": "444"}).status_code == 200


def test_ga4_point_lookup_without_web_streams_is_mismatch(genv, web, db, gw, gapi):
    sign_in(web)
    assert put_site(web).status_code == 200
    attach(db, client_of(web), google=True)
    gapi.point["444"] = []  # читалось, веб-потоков нет: это «не подходит», не «нет данных»
    assert err(put_google(web, {"ga4_property_id": "444"})) == (422, {"error": "resource_mismatch"})


@pytest.mark.parametrize("code,expected", [
    # ресурс ЕСТЬ в списке клиента, потоки не читались: отказ на потоки это «нет данных», а не «чужой ресурс»
    ("forbidden", (409, "resource_unverifiable")),
    ("not_found", (409, "resource_unverifiable")),
    ("rate_limited", (409, "resource_unverifiable")),  # 403 с причиной лимита приходит из GoogleApi как rate_limited
    ("unavailable", (409, "resource_unverifiable")),  # сеть, 5xx
    ("token_rejected", (409, "resource_unverifiable")),
    ("app_unavailable", (409, "resource_unverifiable")),  # сбой нашего приложения, не про ресурс
    ("bad_id", (409, "resource_unverifiable")),
    ("scope_missing", (409, "ga4_not_granted")),  # постоянная причина: права Analytics нет
])
def test_ga4_resource_in_the_list_with_unread_streams_point_errors(genv, web, db, gw, gapi, code, expected):
    sign_in(web)
    assert put_site(web).status_code == 200
    attach(db, client_of(web), google=True)
    assert put_google(web, {"ga4_property_id": "111"}).status_code == 200  # прежний выбор должен остаться
    gapi.point["444"] = code  # 444 есть в списке клиента, потоки списком не читались
    assert err(put_google(web, {"ga4_property_id": "444"})) == (expected[0], {"error": expected[1]})
    assert gapi.point_calls == ["444"]
    db.expire_all()
    assert db.scalar(select(Site.ga4_property_id)) == "111"


@pytest.mark.parametrize("code,expected", [
    # ресурса НЕТ в списке клиента (список обрезан): только отказ по доступу дает «ресурса нет у клиента»
    ("forbidden", (422, "resource_mismatch")),
    ("not_found", (422, "resource_mismatch")),
    ("rate_limited", (409, "resource_unverifiable")),
    ("unavailable", (409, "resource_unverifiable")),
    ("token_rejected", (409, "resource_unverifiable")),
    ("app_unavailable", (409, "resource_unverifiable")),
    ("scope_missing", (409, "ga4_not_granted")),
])
def test_ga4_resource_outside_the_cut_list_point_errors(genv, web, db, gw, gapi, code, expected):
    sign_in(web)
    assert put_site(web).status_code == 200
    attach(db, client_of(web), google=True)
    assert put_google(web, {"ga4_property_id": "111"}).status_code == 200
    fill_to_the_limit(gapi)
    gapi.point["999"] = code
    assert err(put_google(web, {"ga4_property_id": "999"})) == (expected[0], {"error": expected[1]})
    assert gapi.point_calls == ["999"]
    db.expire_all()
    assert db.scalar(select(Site.ga4_property_id)) == "111"


def test_ga4_scope_missing_when_reading_the_list_is_not_granted_other_errors_are_temporary(genv, web, db, gw, gapi):
    sign_in(web)
    assert put_site(web).status_code == 200
    attach(db, client_of(web), google=True)
    for code, expected in (("scope_missing", "ga4_not_granted"), ("forbidden", "resource_unverifiable"),
                           ("rate_limited", "resource_unverifiable"), ("unavailable", "resource_unverifiable"),
                           ("token_rejected", "resource_unverifiable")):
        gapi.ga_error = code
        assert err(put_google(web, {"ga4_property_id": "111"})) == (409, {"error": expected}), code
    assert gapi.point_calls == []


def test_ga4_resource_outside_the_cut_list_is_found_by_the_point_lookup(genv, web, db, gw, gapi):
    sign_in(web)
    assert put_site(web).status_code == 200
    attach(db, client_of(web), google=True)
    fill_to_the_limit(gapi)
    gapi.point["999"] = [{"measurement_id": "G-OUT0001", "uri": "https://example.ru"}]
    gapi.point["998"] = [{"measurement_id": "G-OUT0002", "uri": "https://other.ru"}]
    r = put_google(web, {"ga4_property_id": "999"})
    assert r.status_code == 200 and r.json()["ga4_property_id"] == "999"
    assert err(put_google(web, {"ga4_property_id": "998"})) == (422, {"error": "resource_mismatch"})
    assert err(put_google(web, {"ga4_property_id": "997"})) == (
        409, {"error": "resource_unverifiable"})  # сбой по умолчанию
    gapi.point["996"] = "forbidden"  # вне списка: Google не дает его потоки (нет у клиента)
    assert err(put_google(web, {"ga4_property_id": "996"})) == (422, {"error": "resource_mismatch"})
    gapi.point["995"] = "not_found"
    assert err(put_google(web, {"ga4_property_id": "995"})) == (422, {"error": "resource_mismatch"})
    assert gapi.point_calls == ["999", "998", "997", "996", "995"]  # по одному на каждый PUT


def test_ga4_full_list_without_the_resource_is_not_cut_and_needs_no_point_lookup(genv, web, db, gw, gapi):
    """Список короче предела: ресурса в нем нет значит нет у клиента, лишний запрос не нужен."""
    sign_in(web)
    assert put_site(web).status_code == 200
    attach(db, client_of(web), google=True)
    gapi.point["777"] = [{"measurement_id": "G-OUT0001", "uri": "https://example.ru"}]  # не должен быть прочитан
    assert err(put_google(web, {"ga4_property_id": "777"})) == (422, {"error": "resource_mismatch"})
    assert gapi.point_calls == []


def test_ga4_resource_with_read_streams_needs_no_point_lookup(genv, web, db, gw, gapi):
    sign_in(web)
    assert put_site(web).status_code == 200
    attach(db, client_of(web), google=True)
    for pid in ("111", "333", "222", "555"):  # подходят и не подходят, но потоки уже прочитаны списком
        put_google(web, {"ga4_property_id": pid})
    assert gapi.point_calls == []
    # и у обрезанного списка найденный с потоками ресурс не вызывает точечный запрос
    fill_to_the_limit(gapi)
    gapi.props[0]["streams"] = [{"measurement_id": None, "uri": "https://example.ru"}]
    assert put_google(web, {"ga4_property_id": gapi.props[0]["property_id"]}).status_code == 200
    assert gapi.point_calls == []


def test_discover_never_makes_the_point_lookup(genv, web, db, gw, gapi):
    sign_in(web)
    assert put_site(web).status_code == 200
    attach(db, client_of(web), google=True)
    fill_to_the_limit(gapi)
    gapi.props[0]["streams"] = None  # потоки не читались
    gapi.point[gapi.props[0]["property_id"]] = [{"measurement_id": None, "uri": "https://example.ru"}]
    body = web.post("/api/connections/google/discover", headers=H).json()
    first = body["analytics"]["items"][0]
    assert first["fits"] is None  # нет данных остается нет данных
    assert gapi.point_calls == []


def test_ga4_after_the_twentieth_resource_with_the_real_api_makes_exactly_one_extra_request(genv, web, db, gw, gapi):
    """Настоящий GoogleApi с подмененной сетью: 25 ресурсов, потоки читаются у первых 20; 25-й проверяется одним
    дополнительным запросом его потоков."""
    from echo_api.google_api import GA_ACCOUNTS, GA_STREAMS, MAX_STREAM_LOOKUPS, GoogleApi
    sign_in(web)
    assert put_site(web).status_code == 200
    attach(db, client_of(web), google=True)
    calls = []
    streams_of = {"2025": "https://example.ru", "2024": "https://other.ru"}

    def request(method, url, headers, body=None):
        calls.append(url)
        if url.startswith(GA_ACCOUNTS):
            return {"accountSummaries": [{"displayName": "Акк", "propertySummaries": [
                {"property": "properties/%d" % (2000 + i), "displayName": "П%d" % i} for i in range(1, 26)]}]}
        pid = url.split("/properties/")[1].split("/")[0]
        host = streams_of.get(pid, "https://filler.ru")
        web_stream = {"measurementId": "G-REAL%s" % pid, "defaultUri": host}
        return {"dataStreams": [{"type": "WEB_DATA_STREAM", "webStreamData": web_stream}]}

    app.dependency_overrides[get_google_api] = lambda: GoogleApi(request=request)
    assert MAX_STREAM_LOOKUPS == 20
    assert put_google(web, {"ga4_property_id": "2025"}).status_code == 200  # 25-й, потоки списком не читались
    assert calls.count(GA_STREAMS % "2025") == 1  # один запрос потоков именно этого ресурса
    assert len([u for u in calls if "/dataStreams" in u]) == 21  # 20 списком и один точечный
    calls.clear()
    # 24-й, чужой сайт
    assert err(put_google(web, {"ga4_property_id": "2024"})) == (422, {"error": "resource_mismatch"})
    assert calls.count(GA_STREAMS % "2024") == 1
    assert len([u for u in calls if "/dataStreams" in u]) == 21
    db.expire_all()
    assert db.scalar(select(Site.ga4_property_id)) == "2025"


def test_ga4_same_saved_property_is_not_checked_again_and_clearing_needs_no_data(genv, web, db, gw, gapi):
    sign_in(web)
    assert put_site(web).status_code == 200
    attach(db, client_of(web), google=True)
    assert put_google(web, {"ga4_property_id": "111"}).status_code == 200
    gapi.ga_error = "unavailable"
    assert put_google(web, {"ga4_property_id": "111", "gsc_site_url": "sc-domain:example.ru"}).status_code == 200
    db.execute(Site.__table__.update().values(ga4_property_id="222"))  # прежний неподходящий выбор
    db.commit()
    assert put_google(web, {"ga4_property_id": "222"}).json()["ga4_property_id"] == "222"
    assert put_google(web, {"ga4_property_id": None}).json()["ga4_property_id"] is None  # снять можно всегда


def test_ga4_refusal_does_not_apply_the_other_field_of_the_same_request(genv, web, db, gw, gapi):
    sign_in(web)
    assert put_site(web).status_code == 200
    attach(db, client_of(web), google=True)
    r = put_google(web, {"gsc_site_url": "sc-domain:example.ru", "ga4_property_id": "222"})
    assert r.status_code == 422
    db.expire_all()
    assert db.scalar(select(Site.gsc_site_url)) is None


def test_ga4_property_of_another_project_of_the_same_account_is_conflict(genv, web, db, gw, gapi):
    sign_in(web)
    assert put_site(web).status_code == 200
    attach(db, client_of(web), google=True)
    assert put_google(web, {"ga4_property_id": "111"}).status_code == 200
    second = new_project(web, "Лида", "lida-ai.ru")
    attach(db, second, google=True)
    gapi.props[0]["streams"].append({"measurement_id": None, "uri": "https://lida-ai.ru"})  # подходит и Лиде по домену
    assert err(put_google(web, {"ga4_property_id": "111"}, at(second))) == (409, {"error": "resource_in_other_project"})
    gapi.props.append({"property_id": "888", "name": "Лида", "account": "Акк", "streams": [
        {"measurement_id": None, "uri": "https://lida-ai.ru"}]})
    assert put_google(web, {"ga4_property_id": "888"}, at(second)).status_code == 200
    assert put_google(web, {"ga4_property_id": "222"}, at(second)).status_code == 422  # чужой домен: 422 раньше 409


def test_ga4_property_chosen_in_two_projects_at_once_goes_to_one(genv, web, db, gw, gapi):
    """Оба проекта сверили ресурс, пока он был свободен. Второй ждет строку человека и видит, что ресурс уже занят."""
    sign_in(web)
    assert put_site(web).status_code == 200
    first = client_of(web)
    attach(db, first, google=True)
    second = new_project(web, "Лида", "lida-ai.ru")
    attach(db, second, google=True)
    gapi.props[0]["streams"].append({"measurement_id": None, "uri": "https://lida-ai.ru"})
    body = {"ga4_property_id": "111"}
    one, two = meet(db, lambda: put_google(web, body, at(first)), r"^UPDATE site SET",
                    lambda: put_google(web, body, at(second)))
    assert one.status_code == 200 and err(two) == (409, {"error": "resource_in_other_project"})


def test_ga4_client_a_does_not_collide_with_client_b(genv, web, db, gw, gapi):
    sign_in(web)
    assert put_site(web).status_code == 200
    attach(db, client_of(web), google=True)
    gw.info = y.YandexUser("2002", "petr", "Петр")
    other = TestClient(app, follow_redirects=False)
    sign_in(other)
    attach(db, client_of(other), "2002", google=True)
    assert put_site(other).status_code == 200
    assert put_google(other, {"ga4_property_id": "111"}).status_code == 200
    r = put_google(web, {"ga4_property_id": "111"})
    assert r.status_code == 200 and r.json()["ga4_property_id"] == "111"
    d = web.post("/api/connections/google/discover", headers=H)
    assert all(p["in_other_project"] is None for p in d.json()["analytics"]["items"])


def test_google_discover_fits_and_in_other_project(genv, web, db, gw, gapi):
    sign_in(web)
    assert put_site(web).status_code == 200
    attach(db, client_of(web), google=True)
    second = new_project(web, "Лида", "lida-ai.ru")
    attach(db, second, google=True)
    gapi.props[0]["streams"].append({"measurement_id": None, "uri": "https://lida-ai.ru"})
    assert put_google(web, {"ga4_property_id": "111"}, at(second)).status_code == 200
    first = db.scalar(select(Client.id).order_by(Client.created_at))
    gapi.sites = [
        {"site_url": "sc-domain:example.ru", "permission": "siteOwner", "verified": True},
        {"site_url": "https://other.ru/", "permission": "siteFullUser", "verified": True},
        {"site_url": "https://example.ru/", "permission": "siteUnverifiedUser", "verified": False},
    ]
    body = web.post("/api/connections/google/discover", headers=at(first)).json()
    sites = body["search_console"]["items"]
    assert [s["fits"] for s in sites] == [True, False, True]  # fits про принадлежность; suggested просит подтверждения
    assert [s["suggested"] for s in sites] == [True, False, False]
    props = {p["property_id"]: p for p in body["analytics"]["items"]}
    assert {i: p["fits"] for i, p in props.items()} == {
        "111": True, "222": False, "333": True, "444": None, "555": False, "666": False}
    assert props["111"]["in_other_project"] == {"name": "Лида"}
    assert props["333"]["in_other_project"] is None
    assert [p["suggested"] for p in props.values()] == [True, False, True, False, False, False]  # как раньше
    assert props["111"]["selected"] is False


# ---- смена адреса сайта с тем же счетчиком; запасной запрос без зеркал; роли ---------------------------------------

def test_saved_counter_is_checked_again_when_the_site_domain_changes(web, db, gw, yapi):
    sign_in(web)
    assert put_site(web, "example.ru", 11).status_code == 200
    # кабинет шлет сохраненный счетчик при каждом сохранении: на другом сайте он чужой
    assert err(put_site(web, "other-site.ru", 11)) == (422, {"error": "resource_mismatch"})
    db.expire_all()
    row = db.scalar(select(Site))
    assert row.url == "https://example.ru" and row.metrika_counter_id == 11  # отказ ничего не записал
    yapi.counters[0]["mirrors"] = ["other-site.ru"]
    assert put_site(web, "other-site.ru", 11).json()["metrika_counter_id"] == "11"  # зеркало подходит
    # тот же домен (www, схема): сверки нет, Яндекс может быть недоступен
    yapi.metrika_error = "unavailable"
    assert put_site(web, "https://www.other-site.ru", 11).status_code == 200
    # смена домена без данных для сверки это отказ, прежний сайт и счетчик остаются
    assert err(put_site(web, "third.ru", 11)) == (409, {"error": "resource_unverifiable"})
    db.expire_all()
    assert db.scalar(select(Site.url)) == "https://www.other-site.ru"
    # смена домена без счетчика в теле снимает счетчик без сверки, как раньше
    assert web.put("/api/site", json={"url": "third.ru"}, headers=H).json()["metrika_counter_id"] is None


def test_domain_change_with_the_same_counter_is_checked_for_other_projects_too(web, db, gw, yapi):
    sign_in(web)
    first = client_of(web)
    assert put_site(web, "example.ru", 11).status_code == 200
    second = new_project(web, "Лида", "lida-ai.ru")
    attach(db, second)
    db.execute(Site.__table__.update().where(Site.client_id == second).values(metrika_counter_id=11))  # старый дубль
    db.commit()
    yapi.counters[0]["mirrors"] = ["lida-ai.ru", "example.com"]
    # смена домена сверяет счетчик как новый: по домену подходит, но занят другим проектом аккаунта
    assert err(put_site(web, "example.com", 11, at(first))) == (409, {"error": "resource_in_other_project"})
    assert put_site(web, "https://www.example.ru", 11, at(first)).status_code == 200  # тот же домен: без сверки


def test_ga4_and_gsc_do_not_survive_a_domain_change(genv, web, db, gw, gapi):
    sign_in(web)
    assert put_site(web).status_code == 200
    attach(db, client_of(web), google=True)
    r = put_google(web, {"ga4_property_id": "111", "gsc_site_url": "sc-domain:example.ru"})
    assert r.status_code == 200
    assert put_site(web, "other.ru").status_code == 200
    db.expire_all()
    row = db.scalar(select(Site))
    assert row.ga4_property_id is None and row.gsc_site_url is None  # сняты явно при смене домена, не пересвязаны


def test_counters_request_retries_once_without_the_mirrors_parameter():
    calls = []

    def get(url, headers):
        calls.append(url)
        if "field=mirrors" in url:
            raise ApiError("unavailable")
        return {"counters": [{"id": 5, "name": "N", "site2": {"site": "ex.ru"}, "mirrors2": [{"site": "m.ru"}]}]}

    assert YandexApi(get).metrika_counters("T") == [{"id": 5, "name": "N", "site": "ex.ru", "mirrors": ["m.ru"]}]
    assert len(calls) == 2 and "field=mirrors" in calls[0] and "field" not in calls[1]


def test_counters_request_does_not_retry_a_rejected_token_and_gives_up_after_the_second_failure():
    calls = []

    def rejected(url, headers):
        calls.append(url)
        raise ApiError("token_rejected")

    with pytest.raises(ApiError) as e:
        YandexApi(rejected).metrika_counters("T")
    assert e.value.code == "token_rejected" and len(calls) == 1
    calls.clear()

    def down(url, headers):
        calls.append(url)
        raise ApiError("unavailable")

    with pytest.raises(ApiError) as e:
        YandexApi(down).metrika_counters("T")
    assert e.value.code == "unavailable" and len(calls) == 2


def test_resource_held_by_a_project_where_the_person_is_only_a_member_does_not_block(web, db, gw, yapi):
    sign_in(web)
    mine = client_of(web)
    gw.info = y.YandexUser("2002", "petr", "Петр")
    other = TestClient(app, follow_redirects=False)
    sign_in(other)
    foreign = client_of(other)
    assert put_site(other, "example.ru", 11).status_code == 200  # чужой проект, в нем Иван участник
    db.add(Membership(user_id=user_id(db, "1001"), client_id=foreign, role="member"))
    db.commit()
    assert rm.other_projects(db, db.get(AppUser, user_id(db, "1001")), uuid.UUID(mine)) == {"metrika": {}, "ga4": {}}
    yapi.counters[0]["mirrors"] = ["mine-site.ru"]
    # у Ивана теперь два проекта: запись только с проектом вкладки (A10-01, Issue #623)
    tab = {**H, "X-Echo-Project": mine}
    assert put_site(web, "mine-site.ru", 11).status_code == 400  # без заголовка: 400 project_required
    assert put_site(web, "mine-site.ru", 11, headers=tab).status_code == 200  # освободить чужой не может, не блокирует
    items = web.post("/api/connections/yandex/discover", headers=tab).json()["metrika"]["items"]
    assert all(c["in_other_project"] is None for c in items)


# ---- гонки в окне сверки (приемка PR #525), формат старого поля mirrors -------------------------------------------

class RacingApi:
    """Подмена Яндекса: при первом чтении счетчиков (сверка идет до блокировок) выполняет другие запросы."""

    def __init__(self, base, during):
        self.base, self.during, self.fired = base, during, False

    def metrika_counters(self, token):
        if not self.fired:
            self.fired = True
            self.during()
        return self.base.metrika_counters(token)

    def webmaster_hosts(self, token):
        return self.base.webmaster_hosts(token)


def test_race_domain_change_cannot_put_a_duplicate_through_the_check_window(web, db, gw, yapi):
    sign_in(web)
    first = client_of(web)
    yapi.counters[0]["mirrors"] = ["lida-ai.ru", "example.com"]
    assert put_site(web, "example.ru", 11).status_code == 200
    second = new_project(web, "Лида", "lida-ai.ru")
    attach(db, second)
    inner = TestClient(app, follow_redirects=False)
    inner.cookies.update(web.cookies)

    def during():
        app.dependency_overrides[get_api] = lambda: yapi
        assert put_site(inner, "example.ru", 13, at(first)).status_code == 200  # 11 освобожден
        assert put_site(inner, "lida-ai.ru", 11, at(second)).status_code == 200  # второй проект берет 11
        app.dependency_overrides[get_api] = lambda: racing

    racing = RacingApi(yapi, during)
    app.dependency_overrides[get_api] = lambda: racing
    assert err(put_site(web, "example.com", 11, at(first))) == (409, {"error": "site_changed"})
    db.expire_all()
    holders = list(db.execute(select(Site.client_id).where(Site.metrika_counter_id == 11)).scalars())
    assert holders == [uuid.UUID(second)]


def test_ga4_race_site_changed_during_check(genv, web, db, gw, gapi):
    sign_in(web)
    assert put_site(web).status_code == 200
    attach(db, client_of(web), google=True)
    inner = TestClient(app, follow_redirects=False)
    inner.cookies.update(web.cookies)
    base = gapi

    class Racing:
        def ga4_properties(self, token):
            assert put_site(inner, "other.ru").status_code == 200  # сайт сменили, пока шла сверка
            return base.ga4_properties(token)

        def gsc_sites(self, token):
            return base.gsc_sites(token)

    app.dependency_overrides[get_google_api] = lambda: Racing()
    assert err(put_google(web, {"ga4_property_id": "111"})) == (409, {"error": "site_changed"})
    db.expire_all()
    assert db.scalar(select(Site.ga4_property_id)) is None


def test_old_mirrors_field_accepts_strings_and_objects():
    def get(url, headers):
        return {"counters": [
            {"id": 5, "name": "N", "site": "old.ru", "mirrors": ["example.ru", 7, ""]},
            {"id": 6, "name": "N", "site": "old.ru", "mirrors": [{"site": "example.ru"}]},
            {"id": 7, "name": "N", "site": "old.ru", "mirrors2": [{"site": "a.ru"}], "mirrors": ["b.ru"]},
        ]}

    items = YandexApi(get).metrika_counters("T")
    assert [c["mirrors"] for c in items] == [["example.ru"], ["example.ru"], ["a.ru", "b.ru"]]
    assert rm.counter_fits(items[0], "https://example.ru") and rm.counter_fits(items[1], "https://example.ru")


# ---- идентификатор потока G-... из пробы главной; снимок без сверки; битый адрес ------

def set_probe_ga4(db, client_id, url, ids, status="ok", ga4_status="found"):
    view = {"url": url, "checked_at": "2026-12-14T10:00:00Z", "status": status, "reason": None, "engine": "wordpress",
            "counters": {"status": "no_data", "ids": []}, "ga4": {"status": ga4_status, "ids": ids},
            "verification": None}
    db.merge(SiteProbe(client_id=client_id, host="example.ru", result=view, running=False))
    db.commit()


def test_rule_ga4_stream_id_from_the_probe_proves_without_a_stream_address():
    prop = {"streams": [{"measurement_id": "G-PROBE01", "uri": ""}]}
    assert rm.ga4_fits(prop, "https://example.ru") is False  # пробы нет: решает домен, а адреса у потока нет
    assert rm.ga4_fits(prop, "https://example.ru", frozenset({"G-PROBE01"})) is True
    assert rm.ga4_fits(prop, "https://example.ru", frozenset({"G-OTHER99"})) is False
    # домен потока достаточен и без пробы
    by_domain = {"streams": [{"measurement_id": None, "uri": "https://example.ru"}]}
    assert rm.ga4_fits(by_domain, "https://example.ru") is True
    # потоки не читались: идентификатор из пробы сверить не с чем
    assert rm.ga4_fits({"streams": None}, "https://example.ru", frozenset({"G-PROBE01"})) is None


def test_ga4_stream_id_found_on_the_home_page_makes_the_property_fit(genv, web, db, gw, gapi):
    sign_in(web)
    cid = client_of(web)
    assert put_site(web).status_code == 200
    attach(db, cid, google=True)
    gapi.props.append({"property_id": "777", "name": "Без адреса", "account": "Акк", "streams": [
        {"measurement_id": "G-PROBE01", "uri": ""}]})
    assert err(put_google(web, {"ga4_property_id": "777"})) == (422, {"error": "resource_mismatch"})  # пробы нет
    set_probe_ga4(db, cid, "https://another.ru", ["G-PROBE01"])  # проба другого адреса не доказывает
    assert put_google(web, {"ga4_property_id": "777"}).status_code == 422
    set_probe_ga4(db, cid, "https://example.ru", [], status="no_data", ga4_status="no_data")  # сайт не открылся
    assert put_google(web, {"ga4_property_id": "777"}).status_code == 422
    assert put_google(web, {"ga4_property_id": "111"}).status_code == 200  # домен решает и без пробы
    set_probe_ga4(db, cid, "https://example.ru", ["G-PROBE01"])
    body = web.post("/api/connections/google/discover", headers=H).json()
    props = {p["property_id"]: p for p in body["analytics"]["items"]}
    assert props["777"]["fits"] is True and props["222"]["fits"] is False
    assert put_google(web, {"ga4_property_id": "777"}).json()["ga4_property_id"] == "777"


def _after_site_read(monkeypatch, module, inner_request):
    """Один раз после чтения сайта (снимок взят, блокировок еще нет) выполняет чужой запрос того же человека."""
    original, fired = module._site, []

    def wrapper(db, client_id):
        site = original(db, client_id)
        if not fired:
            fired.append(1)
            assert inner_request().status_code == 200
        return site

    monkeypatch.setattr(module, "_site", wrapper)


def test_put_site_without_a_check_does_not_write_the_old_counter_back(web, db, gw, yapi, monkeypatch):
    sign_in(web)
    assert put_site(web, "example.ru", 11).status_code == 200
    inner = TestClient(app, follow_redirects=False)
    inner.cookies.update(web.cookies)
    _after_site_read(monkeypatch, api_routes, lambda: put_site(inner, "example.ru", 13))
    # тот же счетчик и домен: сверки нет, но пока шло ожидание, счетчик сменили: молча вернуть 11 нельзя
    assert err(put_site(web, "example.ru", 11)) == (409, {"error": "site_changed"})
    db.expire_all()
    assert db.scalar(select(Site.metrika_counter_id)) == 13


def test_put_site_google_without_a_check_does_not_write_the_old_resource_back(genv, web, db, gw, gapi, monkeypatch):
    sign_in(web)
    assert put_site(web).status_code == 200
    attach(db, client_of(web), google=True)
    assert put_google(web, {"ga4_property_id": "111"}).status_code == 200
    inner = TestClient(app, follow_redirects=False)
    inner.cookies.update(web.cookies)
    _after_site_read(monkeypatch, google_routes, lambda: put_google(inner, {"ga4_property_id": None}))
    assert err(put_google(web, {"ga4_property_id": "111"})) == (409, {"error": "site_changed"})
    db.expire_all()
    assert db.scalar(select(Site.ga4_property_id)) is None


def test_broken_address_is_no_host_and_does_not_break_discover(genv, web, db, gw, yapi, gapi):
    assert host_of("http://[x") == "" and host_of("https://[::1") == ""
    sign_in(web)
    assert put_site(web, counter=11).status_code == 200
    yapi.counters.append({"id": 30, "name": "Битый", "site": "http://[x"})
    items = {c["id"]: c for c in web.post("/api/connections/yandex/discover", headers=H).json()["metrika"]["items"]}
    assert items["30"]["fits"] is False
    attach(db, client_of(web), google=True)
    gapi.sites.append({"site_url": "https://[x/", "permission": "siteOwner", "verified": True})
    gapi.props.append({"property_id": "778", "name": "Битый", "account": "Акк", "streams": [
        {"measurement_id": None, "uri": "http://[x"}]})
    r = web.post("/api/connections/google/discover", headers=H)
    assert r.status_code == 200
    assert [s["fits"] for s in r.json()["search_console"]["items"]][-1] is False
    assert {p["property_id"]: p["fits"] for p in r.json()["analytics"]["items"]}["778"] is False


# ---- занят только тем проектом, к сайту которого ресурс подходит (решение 814, Лида и Echo AI 17.12.2026) -----------

def metrika_items(web, project):
    r = web.post("/api/connections/yandex/discover", headers=at(project))
    return {c["id"]: c for c in r.json()["metrika"]["items"]}


def _echo_holds_lida_counter(web, db, yapi):
    """Старший проект «Echo AI» (echo-ai.tech) хранит счетчик Лиды из времени до сверки #494; младший «Лида»."""
    sign_in(web)
    first = client_of(web)
    db.get(Client, uuid.UUID(first)).name = "Echo AI"
    db.commit()
    assert put_site(web, "echo-ai.tech").status_code == 200
    second = new_project(web, "Лида", "lida-ai.ru")
    attach(db, second)
    yapi.counters.append({"id": 21, "name": "Лида - lida-ai.ru", "site": "lida-ai.ru"})
    db.execute(Site.__table__.update().where(Site.client_id == first).values(metrika_counter_id=21))  # старый выбор
    db.commit()
    return first, second


def test_counter_saved_in_a_project_of_another_site_does_not_block_its_own_site(web, db, gw, yapi):
    first, second = _echo_holds_lida_counter(web, db, yapi)
    items = metrika_items(web, second)
    assert items["21"]["fits"] is True and items["21"]["in_other_project"] is None  # Лида его видит выбираемым
    assert put_site(web, "lida-ai.ru", 21, at(second)).json()["metrika_counter_id"] == "21"
    # в «Echo AI» он чужой: виден выбранным раньше и неподходящим, молча не снимается, выбрать заново нельзя
    items = metrika_items(web, first)
    assert items["21"]["fits"] is False and items["21"]["selected"] is True
    assert put_site(web, "echo-ai.tech", headers=at(first)).json()["metrika_counter_id"] is None  # «Отключить»
    assert err(put_site(web, "echo-ai.tech", 21, at(first))) == (422, {"error": "resource_mismatch"})
    db.expire_all()
    holders = list(db.execute(select(Site.client_id).where(Site.metrika_counter_id == 21)).scalars())
    assert holders == [uuid.UUID(second)]


def test_counter_that_fits_the_holding_project_still_blocks(web, db, gw, yapi):
    first, second = _echo_holds_lida_counter(web, db, yapi)
    set_probe(db, first, "https://echo-ai.tech", ["21"])  # номер найден в коде главной echo-ai.tech: подходит и туда
    items = metrika_items(web, second)
    assert items["21"]["in_other_project"] == {"name": "Echo AI"}
    assert err(put_site(web, "lida-ai.ru", 21, at(second))) == (409, {"error": "resource_in_other_project"})
    set_probe(db, first, "https://other-site.ru", ["21"])  # проба другого адреса ничего не доказывает
    assert put_site(web, "lida-ai.ru", 21, at(second)).status_code == 200


def test_ga4_property_saved_in_a_project_of_another_site_does_not_block_its_own_site(genv, web, db, gw, gapi):
    sign_in(web)
    first = client_of(web)
    assert put_site(web, "echo-ai.tech").status_code == 200
    second = new_project(web, "Лида", "lida-ai.ru")
    attach(db, second, google=True)
    gapi.props.append({"property_id": "888", "name": "Лида", "account": "Акк", "streams": [
        {"measurement_id": None, "uri": "https://lida-ai.ru"}]})
    db.execute(Site.__table__.update().where(Site.client_id == first).values(ga4_property_id="888"))
    db.commit()
    d = web.post("/api/connections/google/discover", headers=at(second)).json()
    assert {p["property_id"]: p for p in d["analytics"]["items"]}["888"]["in_other_project"] is None
    assert put_google(web, {"ga4_property_id": "888"}, at(second)).json()["ga4_property_id"] == "888"


def test_ga4_holder_without_read_streams_still_blocks(web, db, gw, yapi):
    sign_in(web)
    first = client_of(web)
    assert put_site(web, "echo-ai.tech").status_code == 200
    second = new_project(web, "Лида", "lida-ai.ru")
    db.execute(Site.__table__.update().where(Site.client_id == first).values(ga4_property_id="444"))
    db.commit()
    others = rm.other_projects(db, db.get(AppUser, user_id(db, "1001")), uuid.UUID(second))
    assert rm.ga4_holder(db, others, {"property_id": "444", "streams": None}) is not None  # нет данных не освобождает
    assert rm.ga4_holder(db, others, {"property_id": "444", "streams": [
        {"measurement_id": None, "uri": "https://lida-ai.ru"}]}) is None


# ---------- старое окно (раунд 13, решение 1418) ----------

SEEN = {"url": "https://example.ru", "engine": "tilda", "metrika_counter_id": "11", "webmaster_host_id": None}


@pytest.mark.parametrize("expected, status", [
    (SEEN, 200), (None, 200), ({}, 200), ({"metrika_counter_id": "11"}, 200),
    ({**SEEN, "url": "https://www.example.ru"}, 409),
    ({**SEEN, "engine": "wordpress"}, 409), ({**SEEN, "metrika_counter_id": "13"}, 409),
    ({"metrika_counter_id": None}, 409), ({**SEEN, "webmaster_host_id": "https:example.ru:443"}, 409)])
def test_old_window_does_not_overwrite_the_site(web, db, yapi, expected, status):
    sign_in(web)
    base = {"url": "example.ru", "engine": "tilda", "metrika_counter_id": 11}
    assert web.put("/api/site", headers=H, json=base).status_code == 200
    body = {**base, "metrika_counter_id": None, "expected": expected}
    r = web.put("/api/site", headers=H, json=body)
    assert r.status_code == status, r.text
    db.expire_all()
    assert db.scalar(select(Site.metrika_counter_id)) == (
        None if status == 200 else 11)


def test_counter_is_chosen_at_once_after_setup_added_the_webmaster_site(web, db, yapi):
    """Проход настройки сам записал сайт Вебмастера: выбор счетчика его не меняет, поэтому не сверяет и не стирает."""
    sign_in(web)
    base = {"url": "example.ru", "engine": "tilda", "metrika_counter_id": None}
    assert web.put("/api/site", headers=H, json=base).status_code == 200
    db.execute(update(Site).values(webmaster_host_id="https:example.ru:443"))
    db.commit()
    expected = {"url": "https://example.ru", "engine": "tilda", "metrika_counter_id": None}
    r = web.put("/api/site", headers=H, json={**base, "metrika_counter_id": 11, "expected": expected})
    assert r.status_code == 200, r.text
    db.expire_all()
    site = db.scalar(select(Site))
    assert (site.metrika_counter_id, site.webmaster_host_id) == (11, "https:example.ru:443")


def test_old_window_loses_the_race_too(web, db, gw, yapi, monkeypatch):
    """Счетчик сменили, пока запрос на отключение прежнего ждал блокировку: отключать нечего."""
    sign_in(web)
    assert put_site(web, "example.ru", 11).status_code == 200
    inner = TestClient(app, follow_redirects=False)
    inner.cookies.update(web.cookies)
    _after_site_read(monkeypatch, api_routes, lambda: put_site(inner, "example.ru", 13))
    body = {"url": "example.ru", "metrika_counter_id": None, "expected": {"metrika_counter_id": "11"}}
    assert err(web.put("/api/site", headers=H, json=body)) == (409, {"error": "site_changed"})
    db.expire_all()
    assert db.scalar(select(Site.metrika_counter_id)) == 13


# ---------- счетчик по данным за 28 дней (Issue #494, условие 3) ----------

def counters_of(web, headers=H, db=None):
    db.execute(update(Connection).values(last_discover_at=None))  # предел «поиск раз в 15 секунд» здесь не проверяем
    db.commit()
    items = web.post("/api/connections/yandex/discover", headers=headers).json()["metrika"]["items"]
    return {c["id"]: c for c in items}


@pytest.mark.parametrize("hosts, ours", [
    ({"www.example.ru": 3, "example.ru": 2, "other.ru": 5}, True), ({"example.ru": 5, "other.ru": 6}, False),
    ({"other.ru": 9}, False), ({}, False), ({"example.ru": 0}, False)])
def test_visits_prove_the_counter_only_when_half_of_them_start_on_the_site(hosts, ours):
    fake = FakeApi()
    fake.visits = {12: hosts}
    assert rm.visits_here(fake, "t", 12, "https://example.ru") is ours


def test_visits_of_the_rows_outside_the_report_count_too():
    class Cut(FakeApi):
        def metrika_table(self, *args, **page):
            return {**super().metrika_table(*args, **page), "totals": [100]}

    fake = Cut()
    fake.visits = {12: {"example.ru": 40}}
    assert rm.visits_here(fake, "t", 12, "https://example.ru") is False


def test_visits_request_with_the_real_api():
    seen = []

    def request(method, url, headers, body=None):
        seen.append(dict(parse_qsl(urlsplit(url).query)))
        return 200, {"data": [{"dimensions": [{"name": "example.ru"}], "metrics": [7.0]}], "total_rows": 1,
                     "totals": [7.0], "sampled": False}

    assert rm.visits_here(YandexApi(request=request), "t", 12, "https://example.ru") is True
    asked = seen[0]
    assert (asked["ids"], asked["dimensions"], asked["filters"]) == ("12", "ym:s:startURLDomain", METRIKA_NO_ROBOTS)
    assert (date.fromisoformat(asked["date2"]) - date.fromisoformat(asked["date1"])).days == 27


def test_counter_with_the_visits_of_the_site_is_offered_and_saved_but_not_marked_as_fitting(web, db, gw, yapi):
    sign_in(web)
    assert put_site(web, "gtm-site.ru").status_code == 200
    yapi.visits = {12: {"gtm-site.ru": 9, "other.ru": 1}, 15: {"elsewhere.ru": 5}}
    items = counters_of(web, db=db)
    assert {i for i, c in items.items() if c["by_data"]} == {"12"}
    assert items["12"]["fits"] is False and items["12"]["suggested"] is False
    assert err(put_site(web, "gtm-site.ru", 15)) == (422, {"error": "resource_mismatch"})
    assert put_site(web, "gtm-site.ru", 12).json()["metrika_counter_id"] == "12"
    # выбран по визитам: и дальше виден своим, а не «относится к другому сайту»
    assert counters_of(web, db=db)["12"]["by_data"] is True


def test_metrika_silent_about_visits_is_no_data_neither_yes_nor_no(web, db, gw, yapi):
    sign_in(web)
    assert put_site(web, "gtm-site.ru").status_code == 200
    yapi.visits = {11: "token_rejected", 12: {"gtm-site.ru": 9}, 13: "unavailable"}
    items = counters_of(web, db=db)  # нет прав на один счетчик остальных не держит, сбой Метрики останавливает
    assert [items[i]["by_data"] for i in ("11", "12", "13", "14")] == [None, True, None, None]
    assert yapi.visits_asked == [11, 12, 13]
    db.execute(update(Site).values(metrika_counter_id=15))
    db.commit()
    counters_of(web, db=db)
    assert yapi.visits_asked[3:] == [15, 11, 12, 13]  # выбранный первым: до конца списка можем не дойти
    db.execute(update(Site).values(metrika_counter_id=None))
    db.commit()
    assert err(put_site(web, "gtm-site.ru", 13)) == (409, {"error": "resource_unverifiable"})
    db.expire_all()
    assert db.scalar(select(Site.metrika_counter_id)) is None


@pytest.mark.parametrize("refusal", [y.OAuthError("сбой"), y.OAuthRejected("отказ")])
def test_counters_stay_in_the_answer_when_the_token_dies_on_webmaster(web, db, gw, yapi, monkeypatch, refusal):
    sign_in(web)
    assert put_site(web, "gtm-site.ru").status_code == 200
    yapi.webmaster_error = "token_rejected"

    def refresh(*args):
        raise refusal

    monkeypatch.setattr(conn_svc, "refresh", refresh)
    assert {c["by_data"] for c in counters_of(web, db=db).values()} == {None} and yapi.visits_asked == []


def test_visits_are_read_only_when_no_counter_fits_and_for_a_saved_stranger(web, db, gw, yapi):
    sign_in(web)
    assert put_site(web, "example.ru", 11).status_code == 200
    assert all(c["by_data"] is False for c in counters_of(web, db=db).values()) and yapi.visits_asked == []
    db.execute(update(Site).values(metrika_counter_id=12))
    db.commit()
    assert counters_of(web, db=db)["12"]["by_data"] is False and yapi.visits_asked == [12]


def test_visits_lookups_are_limited_in_number_and_time(monkeypatch):
    fake = FakeApi()
    ids = [str(i) for i in range(1, 31)]
    out = rm.by_visits(fake, "t", ids, "https://example.ru")
    assert len(fake.visits_asked) == rm.DATA_LOOKUPS == 20
    assert out["20"] is False and out["21"] is None and list(out) == ids
    clock = iter([0.0, 1.0, 11.0])
    monkeypatch.setattr(rm.time, "monotonic", lambda: next(clock))
    assert rm.by_visits(fake, "t", ids[:3], "https://example.ru") == {"1": False, "2": None, "3": None}


def test_counter_proved_by_visits_is_held_by_any_project_that_chose_it(web, db, gw, yapi):
    """Доказательство слабое: устаревший выбор другого проекта, который домену уступил бы (решение 814), визитам нет."""
    first, second = _echo_holds_lida_counter(web, db, yapi)
    yapi.counters[-1]["site"] = "old-lida.ru"
    yapi.visits = {21: {"lida-ai.ru": 5}}
    item = counters_of(web, at(second), db)["21"]
    assert item["by_data"] is True and item["in_other_project"] == {"name": "Echo AI"}
    assert err(put_site(web, "lida-ai.ru", 21, at(second))) == (409, {"error": "resource_in_other_project"})
    assert put_site(web, "echo-ai.tech", headers=at(first)).status_code == 200  # «Отключить» там
    assert put_site(web, "lida-ai.ru", 21, at(second)).status_code == 200


def test_access_by_link_to_one_domain_does_not_offer_counters_by_visits(web, db, gw, yapi):
    sign_in(web)
    assert put_site(web, "gtm-site.ru").status_code == 200
    db.execute(update(Connection).values(delegated_domain="gtm-site.ru"))
    db.commit()
    yapi.visits = {12: {"gtm-site.ru": 9}}
    counters_of(web, db=db)
    assert err(put_site(web, "gtm-site.ru", 12)) == (422, {"error": "resource_mismatch"})
    assert yapi.visits_asked == []


def test_visits_of_the_previous_address_say_nothing_about_the_new_one(web, db, gw, yapi):
    sign_in(web)
    assert put_site(web, "gtm-site.ru").status_code == 200
    inner = TestClient(app, follow_redirects=False)
    inner.cookies.update(web.cookies)
    plain, moved = yapi.metrika_table, []

    def table(*args, **page):
        if not moved:
            moved.append(1)
            assert put_site(inner, "new-site.ru").status_code == 200  # сайт сменили, пока читали визиты
        return plain(*args, **page)

    yapi.metrika_table = table
    yapi.visits = {12: {"gtm-site.ru": 9}}
    assert counters_of(web, db=db)["12"]["by_data"] is False


# ---------- остатки приемок PR 814 и 532 (Issue #815, #494) ----------

def test_counter_that_fits_the_holding_project_only_by_a_mirror_is_shown_as_taken(web, db, gw, yapi):
    first, second = _echo_holds_lida_counter(web, db, yapi)
    yapi.counters[-1]["mirrors"] = ["echo-ai.tech"]
    assert metrika_items(web, second)["21"]["in_other_project"] == {"name": "Echo AI"}


def test_ga4_holder_is_proved_by_the_stream_id_on_its_own_home_page(genv, web, db, gw, gapi):
    sign_in(web)
    first = client_of(web)
    assert put_site(web, "echo-ai.tech").status_code == 200
    second = new_project(web, "Лида", "lida-ai.ru")
    attach(db, second, google=True)
    gapi.props.append({"property_id": "888", "name": "Общий", "account": "Акк", "streams": [
        {"measurement_id": "G-SHARED12", "uri": "https://lida-ai.ru"}]})
    db.execute(Site.__table__.update().where(Site.client_id == first).values(ga4_property_id="888"))
    db.commit()
    set_probe_ga4(db, first, "https://echo-ai.tech", ["G-SHARED12"])
    assert err(put_google(web, {"ga4_property_id": "888"}, at(second))) == (409, {"error": "resource_in_other_project"})
    set_probe_ga4(db, first, "https://echo-ai.tech", ["G-OTHER999"])
    assert put_google(web, {"ga4_property_id": "888"}, at(second)).status_code == 200


def test_counter_chosen_in_two_projects_at_once_goes_to_one(web, db, gw, yapi):
    """Оба проекта сверили счетчик, пока он был свободен. Второй ждет строку человека и видит, что счетчик занят."""
    sign_in(web)
    assert put_site(web).status_code == 200
    first = client_of(web)
    second = new_project(web, "Лида", "lida-ai.ru")
    attach(db, second)
    yapi.counters[0]["mirrors"] = ["lida-ai.ru"]
    one, two = meet(db, lambda: put_site(web, "example.ru", 11, at(first)), r"^UPDATE site SET",
                    lambda: put_site(web, "lida-ai.ru", 11, at(second)))
    assert one.status_code == 200 and err(two) == (409, {"error": "resource_in_other_project"})


def test_ga4_with_unread_streams_is_left_to_the_check_on_saving(genv, web, db, gw, gapi):
    """Экран и сервер отвечают одинаково: занят ли такой ресурс, видно только после точечного чтения его потоков."""
    sign_in(web)
    first = client_of(web)
    assert put_site(web, "echo-ai.tech").status_code == 200
    second = new_project(web, "Лида", "lida-ai.ru")
    attach(db, second, google=True)
    db.execute(Site.__table__.update().where(Site.client_id == first).values(ga4_property_id="444"))
    db.commit()
    body = web.post("/api/connections/google/discover", headers=at(second)).json()
    item = next(p for p in body["analytics"]["items"] if p["property_id"] == "444")
    assert item["fits"] is None and item["in_other_project"] is None
    gapi.point["444"] = [{"measurement_id": None, "uri": u} for u in ("https://lida-ai.ru", "https://echo-ai.tech")]
    assert err(put_google(web, {"ga4_property_id": "444"}, at(second))) == (409, {"error": "resource_in_other_project"})
    gapi.point["444"].pop()
    assert put_google(web, {"ga4_property_id": "444"}, at(second)).status_code == 200


def test_put_site_google_does_not_write_the_old_search_console_site_back(genv, web, db, gw, gapi, monkeypatch):
    sign_in(web)
    assert put_site(web).status_code == 200
    attach(db, client_of(web), google=True)
    assert put_google(web, {"gsc_site_url": "sc-domain:example.ru"}).status_code == 200
    inner = TestClient(app, follow_redirects=False)
    inner.cookies.update(web.cookies)
    _after_site_read(monkeypatch, google_routes, lambda: put_google(inner, {"gsc_site_url": None}))
    assert err(put_google(web, {"gsc_site_url": "sc-domain:example.ru"})) == (409, {"error": "site_changed"})
    db.expire_all()
    assert db.scalar(select(Site.gsc_site_url)) is None
