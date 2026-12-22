"""Проба сайта в кабинете (Issue #110): POST и GET /api/site/probe, лимит частоты, краткий вид результата."""
import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from sqlalchemy import select, text

from echo_api import site_check
from echo_api import yandex_oauth as y
from echo_api.main import app
from echo_api.models import AppUser, Membership, SiteProbe
from echo_api.site_check import get_prober

H = {"Origin": ORIGIN}
CHECKED = "2026-12-09T10:00:00Z"


def probe_result(**over):
    base = {
        "checked_at": CHECKED,
        "status": "ok",
        "engine": {"value": "wordpress", "evidence": ["generator: WordPress 6.4"]},
        "metrika": {"status": "found", "ids": ["114964106", "12345678"]},
        "robots": {"status": "ok", "exists": True},
    }
    base.update(over)
    return base


NO_DOMAIN = {"provider": "no_data", "ns": [], "zone": None, "legacy": False, "reason": None,
             "domain_connect": {"status": "no_data", "value": None}}


class FakeProber:
    def __init__(self):
        self.result = probe_result()
        self.calls = []
        self.error = None

    def __call__(self, url):
        self.calls.append(url)
        if self.error:
            raise self.error
        return self.result


@pytest.fixture
def prober():
    p = FakeProber()
    app.dependency_overrides[get_prober] = lambda: p
    yield p


def second_client(gw, uid="2002", login="petr"):
    """Другой владелец: вход другим Яндекс-аккаунтом создает отдельного клиента."""
    gw.info = y.YandexUser(uid, login, "Петр")
    other = TestClient(app, follow_redirects=False)
    sign_in(other)
    return other


def expire(db):
    """Состарить пробу: прошло больше интервала лимита."""
    db.execute(text("UPDATE site_probe SET probed_at = now() - interval '1 hour'"))
    db.commit()


# ---- результат ---------------------------------------------------------------------------------

def test_owner_probe_returns_short_view_and_stores_it(web, db, gw, prober):
    sign_in(web)
    r = web.post("/api/site/probe", json={"url": "Example.RU"}, headers=H)
    assert r.status_code == 200, r.text
    assert r.json()["diagnostics"]["metrika"]["state"] == "unknown"
    assert r.json() == {
        "diagnostics": r.json()["diagnostics"], "freshness": "stale",
        "next_action": "retry_probe", "diagnostics_current": False,
        "url": "https://example.ru",
        "checked_at": CHECKED,
        "status": "ok",
        "reason": None,
        "engine": "wordpress",
        "generator": None,
        "counters": {"status": "found", "ids": ["114964106", "12345678"]},
        "ga4": {"status": "no_data", "ids": []},  # проба без блока GA4: нет данных, а не «нет»
        "verification": None,
        "domain": NO_DOMAIN,  # проба без блока domain: нет данных, а не «нет»
        "blog": {"status": "no_data", "url": None, "via": None},
    }
    assert prober.calls == ["https://example.ru"]  # проба получает уже проверенный адрес
    assert web.get("/api/site/probe").json() == r.json()
    assert "robots" not in r.text and "evidence" not in r.text  # полный ответ пробы наружу и в базу не идет


def test_get_probe_before_any_probe_is_null(web, db, gw):
    sign_in(web)
    r = web.get("/api/site/probe")
    assert r.status_code == 200 and r.json() is None


def test_unavailable_site_is_no_data_not_zero(web, db, gw, prober):
    sign_in(web)
    prober.result = {"checked_at": CHECKED, "status": "unavailable", "reason": "Сайт не отвечает"}
    r = web.post("/api/site/probe", json={"url": "example.ru"}, headers=H)
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "no_data" and body["reason"] == "Сайт не отвечает"
    assert body["engine"] is None and body["counters"] == {"status": "no_data", "ids": []}


@pytest.mark.parametrize(
    "metrika,expected",
    [
        ({"status": "not_found_in_html", "ids": [], "reason": "x"}, "not_in_html"),
        ({"status": "not_determined", "ids": [], "tag_managers": ["Google Tag Manager"]}, "not_determined"),
        ({"status": "found", "ids": []}, "no_data"),  # «найден» без номеров не принимаем на веру
        ({"status": "что-то новое", "ids": ["1"]}, "no_data"),
        (None, "no_data"),
    ],
)
def test_counter_statuses_map_honestly(web, db, gw, prober, metrika, expected):
    sign_in(web)
    prober.result = probe_result(metrika=metrika)
    body = web.post("/api/site/probe", json={"url": "example.ru"}, headers=H).json()
    assert body["counters"]["status"] == expected and body["counters"]["ids"] == []


def test_counter_ids_are_digits_only_and_capped():
    ids = ["12345", "<script>", "1", "x" * 8, "22222", "33333", "44444", "55555", "66666"]
    result = probe_result(metrika={"status": "found", "ids": ids})
    view = site_check.view_of(result, "https://example.ru")
    assert view["counters"] == {"status": "found", "ids": ["12345", "22222", "33333", "44444", "55555"],
                                "unsure": "truncated"}  # шестой не показан


def test_unknown_engine_stays_unknown_and_garbage_is_no_data():
    assert site_check.view_of(probe_result(engine={"value": "unknown"}), "u")["engine"] == "unknown"
    assert site_check.view_of(probe_result(engine={"value": "joomla"}), "u")["engine"] is None
    assert site_check.view_of(probe_result(engine=None), "u")["engine"] is None


def test_probe_crash_gives_no_data_without_details(web, db, gw, prober):
    sign_in(web)
    prober.error = RuntimeError("секрет внутри /etc/echo/token.env")
    r = web.post("/api/site/probe", json={"url": "example.ru"}, headers=H)
    assert r.status_code == 200 and r.json()["status"] == "no_data"
    assert "token.env" not in r.text and "секрет" not in r.text


BAD_URLS = ["", "localhost", "127.0.0.1", "http://10.0.0.5/", "ftp://example.ru", "a b.ru", "x" * 400]


@pytest.mark.parametrize("url", BAD_URLS)
def test_bad_urls_are_rejected_before_any_request(web, db, gw, prober, url):
    sign_in(web)
    r = web.post("/api/site/probe", json={"url": url}, headers=H)
    assert r.status_code == 422
    assert prober.calls == []
    assert db.scalar(select(SiteProbe)) is None  # слот не занят


# ---- доступ ------------------------------------------------------------------------------------

def test_anonymous_gets_401(web, db, gw, prober):
    assert web.post("/api/site/probe", json={"url": "example.ru"}, headers=H).status_code == 401
    assert web.get("/api/site/probe").status_code == 401
    assert prober.calls == []


def test_member_cannot_probe_but_can_read(web, db, gw, prober):
    sign_in(web)
    web.post("/api/site/probe", json={"url": "example.ru"}, headers=H)
    client_id = db.scalar(select(Membership.client_id))
    user = AppUser(yandex_uid="3003", yandex_login="olga", display_name="Ольга")
    db.add(user)
    db.flush()
    db.add(Membership(user_id=user.id, client_id=client_id, role="member"))
    db.commit()
    gw.info = y.YandexUser("3003", "olga", "Ольга")
    member = TestClient(app, follow_redirects=False)
    sign_in(member)
    expire(db)
    r = member.post("/api/site/probe", json={"url": "example.ru"}, headers=H)
    assert r.status_code == 403 and r.json() == {"error": "owner_only"}
    assert len(prober.calls) == 1
    assert member.get("/api/site/probe").json()["engine"] == "wordpress"


def test_probe_needs_cabinet_origin(web, db, gw, prober):
    sign_in(web)
    r = web.post("/api/site/probe", json={"url": "example.ru"}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403 and prober.calls == []


def test_clients_do_not_see_each_others_probe(web, db, gw, prober):
    sign_in(web)
    web.post("/api/site/probe", json={"url": "first.ru"}, headers=H)
    other = second_client(gw)
    assert other.get("/api/site/probe").json() is None
    prober.result = probe_result(engine={"value": "tilda"})
    other.post("/api/site/probe", json={"url": "second.ru"}, headers=H)
    assert web.get("/api/site/probe").json()["url"] == "https://first.ru"
    assert other.get("/api/site/probe").json()["engine"] == "tilda"


# ---- лимит частоты -----------------------------------------------------------------------------

def test_client_limit_blocks_second_probe_until_interval_passes(web, db, gw, prober):
    sign_in(web)
    assert web.post("/api/site/probe", json={"url": "example.ru"}, headers=H).status_code == 200
    r = web.post("/api/site/probe", json={"url": "other.ru"}, headers=H)
    assert r.status_code == 429 and r.json() == {"error": "rate_limited"}
    assert r.headers["retry-after"] == str(site_check.PROBE_INTERVAL)
    assert len(prober.calls) == 1
    assert web.get("/api/site/probe").json()["url"] == "https://example.ru"  # отказ не затирает прошлый результат
    expire(db)
    assert web.post("/api/site/probe", json={"url": "other.ru"}, headers=H).status_code == 200
    assert len(prober.calls) == 2


def test_other_clients_fresh_result_is_reused_without_new_request_to_the_site(web, db, gw, prober):
    """Чужой запуск не закрывает клиенту проверку его сайта: свежий результат по домену отдается без обхода сайта."""
    sign_in(web)
    first = web.post("/api/site/probe", json={"url": "example.ru"}, headers=H).json()
    other = second_client(gw)
    r = other.post("/api/site/probe", json={"url": "www.example.ru"}, headers=H)
    assert r.status_code == 200
    assert r.json() == dict(first, url="https://www.example.ru")
    assert len(prober.calls) == 1  # сайт второй раз не трогали
    assert other.get("/api/site/probe").json()["engine"] == "wordpress"  # у клиента своя запись
    again = other.post("/api/site/probe", json={"url": "example.ru"}, headers=H)  # его собственный лимит действует
    assert again.status_code == 429
    assert other.post("/api/site/probe", json={"url": "another.ru"}, headers=H).status_code == 429  # свой интервал
    expire(db)
    assert other.post("/api/site/probe", json={"url": "another.ru"}, headers=H).status_code == 200
    assert len(prober.calls) == 2


def test_other_clients_probe_in_flight_blocks_same_domain(web, db, gw, prober):
    """Пока чужая проба домена идет (слот занят, результата еще нет), вторая не стартует: нагрузка на сайт одна."""
    from echo_api.database import session_factory

    sign_in(web)
    other = second_client(gw)
    web_client_id = db.scalar(select(Membership.client_id).join(AppUser).where(AppUser.yandex_login == "ivan"))
    with session_factory()() as s:
        started = site_check.claim(s, web_client_id, "example.ru", "https://example.ru")  # идет, не закончена
    assert started.kind == "run"
    r = other.post("/api/site/probe", json={"url": "example.ru"}, headers=H)
    assert r.status_code == 429 and prober.calls == []
    assert other.post("/api/site/probe", json={"url": "another.ru"}, headers=H).status_code == 200


def test_simultaneous_claims_for_one_domain_give_exactly_one_run(web, db, gw):
    """Гонка из ревью: несколько клиентов одновременно проверяют один домен, обход сайта получает ровно один."""
    import threading

    from echo_api.database import session_factory
    from echo_api.models import Client

    ids = []
    for i in range(6):
        c = Client(name="Клиент %d" % i, slug="race-%d" % i)
        db.add(c)
        db.flush()
        ids.append(c.id)
    db.commit()
    gate, kinds = threading.Barrier(len(ids)), []

    def work(cid):
        with session_factory()() as s:
            gate.wait()
            kinds.append(site_check.claim(s, cid, "race.example.ru", "https://race.example.ru").kind)

    threads = [threading.Thread(target=work, args=(cid,)) for cid in ids]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(kinds) == ["limited"] * 5 + ["run"]


def test_total_probe_concurrency_is_capped(web, db, gw, prober, monkeypatch):
    sign_in(web)
    taken = [site_check.try_acquire() for _ in range(site_check.PROBE_CONCURRENCY)]
    try:
        assert all(taken) and not site_check.try_acquire()
        r = web.post("/api/site/probe", json={"url": "example.ru"}, headers=H)
        assert r.status_code == 503 and r.json() == {"error": "busy"}
        assert prober.calls == [] and db.scalar(select(SiteProbe)) is None  # лимит клиента не потрачен
    finally:
        for _ in taken:
            site_check.release()
    assert web.post("/api/site/probe", json={"url": "example.ru"}, headers=H).status_code == 200


def test_previous_result_survives_while_new_probe_runs(web, db, gw, prober):
    sign_in(web)
    web.post("/api/site/probe", json={"url": "example.ru"}, headers=H)
    expire(db)
    from echo_api.database import session_factory

    client_id = db.scalar(select(Membership.client_id))
    with session_factory()() as s:
        assert site_check.claim(s, client_id, "example.ru", "https://example.ru").kind == "run"
    assert web.get("/api/site/probe").json()["engine"] == "wordpress"  # проба идет, прежний результат на месте


def test_interval_counts_from_the_end_of_the_probe(web, db, gw, prober):
    sign_in(web)
    web.post("/api/site/probe", json={"url": "example.ru"}, headers=H)
    row = db.scalar(select(SiteProbe))
    assert row.result_at is not None and row.result_at >= row.probed_at

def test_slot_is_taken_before_the_request_to_the_site(web, db, gw, prober):
    """Проба упала: слот все равно занят (иначе сбойный сайт можно долбить без лимита)."""
    sign_in(web)
    prober.error = RuntimeError("boom")
    web.post("/api/site/probe", json={"url": "example.ru"}, headers=H)
    assert web.post("/api/site/probe", json={"url": "example.ru"}, headers=H).status_code == 429


def test_late_result_does_not_overwrite_newer_probe(web, db, gw, prober):
    sign_in(web)
    web.post("/api/site/probe", json={"url": "example.ru"}, headers=H)
    row = db.scalar(select(SiteProbe))
    stale = row.probed_at.replace(year=2020)
    site_check.store(db, row.client_id, stale, {"status": "ok", "engine": "bitrix"})
    db.refresh(row)
    assert row.result["engine"] == "wordpress"


def test_claim_is_atomic_for_one_client_in_two_sessions(web, db, gw, prober):
    from echo_api.database import session_factory

    sign_in(web)
    client_id = db.scalar(select(Membership.client_id))
    with session_factory()() as a, session_factory()() as b:
        first = site_check.claim(a, client_id, "example.ru", "https://example.ru")
        second = site_check.claim(b, client_id, "example.ru", "https://example.ru")
    assert first.kind == "run" and second.kind == "limited"


def test_probe_table_is_client_scoped(db):
    assert SiteProbe.__table__.c.client_id.nullable is False


# ---- замечания независимой проверки PR 134 -------------------------------------------------------

def test_copy_keeps_source_time_so_shared_result_cannot_be_frozen(web, db, gw, prober):
    """N1: копия чужого результата не продлевает его свежесть: время копии = время исходной пробы."""
    sign_in(web)
    web.post("/api/site/probe", json={"url": "example.ru"}, headers=H)
    db.execute(text("UPDATE site_probe SET result_at = now() - interval '20 seconds'"))
    db.commit()
    other = second_client(gw)
    assert other.post("/api/site/probe", json={"url": "example.ru"}, headers=H).status_code == 200
    rows = db.execute(text("SELECT result_at, probed_at FROM site_probe ORDER BY probed_at")).all()
    assert rows[0].result_at == rows[1].result_at and rows[1].probed_at > rows[1].result_at
    assert len(prober.calls) == 1
    # исходному результату больше 30 секунд: ни одна копия его уже не отдаст, сайт проверяется заново
    old = "now() - interval '40 seconds'"
    db.execute(text("UPDATE site_probe SET result_at = %s, probed_at = %s" % (old, old)))
    db.commit()
    third = second_client(gw, uid="3003", login="olga")
    assert third.post("/api/site/probe", json={"url": "example.ru"}, headers=H).status_code == 200
    assert len(prober.calls) == 2


def test_result_of_previous_site_is_never_shared_while_probe_of_new_site_runs(web, db, gw, prober):
    """N2: у клиента идет проба нового адреса, его прежний результат другому клиенту под видом нового не уходит."""
    from echo_api.database import session_factory

    sign_in(web)
    web.post("/api/site/probe", json={"url": "old.example.ru"}, headers=H)
    client_id = db.scalar(select(Membership.client_id))
    expire(db)
    with session_factory()() as s:
        assert site_check.claim(s, client_id, "new.example.ru", "https://new.example.ru").kind == "run"
    other = second_client(gw)
    assert other.post("/api/site/probe", json={"url": "new.example.ru"}, headers=H).status_code == 429
    assert len(prober.calls) == 1  # старый результат под видом нового не выдан, второй обход не начат


def test_unicode_and_punycode_domain_are_one_site():
    """N3: окна.рф из Яндекса и xn-- адрес клиента сравниваются как один сайт."""
    from echo_api.yandex_api import host_of

    assert host_of("https://окна.рф") == host_of("xn--80atjc.xn--p1ai") == "xn--80atjc.xn--p1ai"
    assert host_of("https://www.Example.RU/path") == "example.ru"
    assert host_of("") == ""


def test_no_data_reason_survives_for_error_pages_and_bot_walls():
    """N4: причина из вложенного блока (ошибка 503, стена от ботов) доходит до клиента."""
    code = {"status": "no_data", "reason": "Главная ответила кодом 503"}
    nested = {"checked_at": CHECKED, "status": "bad_response", "metrika": code}
    assert site_check.view_of(nested, "u")["reason"] == "Главная ответила кодом 503"
    bots = {"status": "no_data", "reason": "Сайт закрыт проверкой от ботов"}
    wall = {"checked_at": CHECKED, "status": "bot_check", "metrika": bots}
    view = site_check.view_of(wall, "u")
    assert view["reason"] == "Сайт закрыт проверкой от ботов" and view["engine"] is None
    assert site_check.view_of({"status": "unavailable"}, "u")["reason"] == "Сайт не удалось проверить"


def test_ga4_and_verification_view():
    result = probe_result()
    result["ga4"] = {"status": "found", "ids": ["G-ABC1234", "<b>", "UA-1-1", "G-ZZZZ999"]}
    result["verification"] = {"google": True, "yandex": "yes"}
    view = site_check.view_of(result, "https://example.ru")
    assert view["ga4"] == {"status": "found", "ids": ["G-ABC1234", "G-ZZZZ999"]}
    assert view["verification"] == {"google": True, "yandex": False}  # только явное True
    result["ga4"] = {"status": "not_found_in_html", "ids": []}
    assert site_check.view_of(result, "u")["ga4"] == {"status": "not_in_html", "ids": []}
    result["ga4"] = {"status": "found", "ids": []}
    assert site_check.view_of(result, "u")["ga4"]["status"] == "no_data"


def test_domain_and_blog_view():
    """Issue #496: поля domain и blog проходят через белый список; нет поля (старая проба) = «нет данных»."""
    result = probe_result()
    view = site_check.view_of(result, "https://example.ru")
    assert view["domain"] == NO_DOMAIN and view["blog"] == {"status": "no_data", "url": None, "via": None}
    domain = {"provider": "beget", "ns": ["ns1.beget.com", "ns2.beget.com"], "zone": "example.ru", "legacy": False,
              "reason": None, "domain_connect": {"status": "not_found", "value": None}}
    blog = {"status": "found", "url": "https://example.ru/blog/", "via": "link", "reason": "лишнее", "secret": "x"}
    view = site_check.view_of(dict(result, domain=domain, blog=blog), "https://example.ru")
    assert view["domain"] == domain
    assert view["blog"] == {"status": "found", "url": "https://example.ru/blog/", "via": "link"}


def test_domain_and_blog_view_drops_hostile_values():
    result = probe_result(
        domain={"provider": "<b>", "ns": ["ns1.beget.com", "<script>"], "zone": "x y", "legacy": True,
                "domain_connect": {"status": "found", "value": "javascript:alert(1)"}},
        blog={"status": "found", "url": "javascript:alert(1)", "via": "evil"})
    view = site_check.view_of(result, "u")
    assert view["domain"]["provider"] == "no_data" and view["domain"]["ns"] == ["ns1.beget.com"]
    assert view["domain"]["zone"] is None and view["domain"]["legacy"] is False
    assert view["domain"]["domain_connect"] == {"status": "no_data", "value": None}
    assert view["blog"] == {"status": "found", "url": None, "via": None}
    assert site_check.view_of(probe_result(blog={"status": "weird"}), "u")["blog"]["status"] == "no_data"
    # нет блога и поддомена: адреса быть не может
    assert site_check.view_of(probe_result(blog={"status": "none", "url": "https://x.ru/"}), "u")["blog"] == {
        "status": "none", "url": None, "via": None}


def test_domain_survives_unavailable_site_but_blog_does_not():
    domain = {"provider": "timeweb", "ns": ["ns1.timeweb.ru"], "zone": "example.ru", "legacy": False, "reason": None,
              "domain_connect": {"status": "no_data", "value": None}}
    view = site_check.view_of({"checked_at": CHECKED, "status": "unavailable", "reason": "Сайт недоступен",
                               "domain": domain, "blog": {"status": "found", "url": "https://example.ru/blog/"}}, "u")
    assert view["status"] == "no_data" and view["domain"] == domain
    assert view["blog"] == {"status": "no_data", "url": None, "via": None}
    assert site_check.view_of({"status": "unavailable"}, "u")["domain"] == NO_DOMAIN


def test_run_probe_enables_discovery(monkeypatch):
    seen = {}

    def fake(url, **kw):
        seen.update(kw)
        return {}
    monkeypatch.setattr(site_check.site_probe, "probe", fake)
    site_check.run_probe("https://example.ru")
    assert seen["discover"] is True and seen["dns_resolver"].servers


def test_running_window_covers_whole_probe():
    """Окно «проба идет» не короче верхней границы пробы кабинета (HTTP и DNS): иначе claim выдал бы слот второй раз
    и пустил параллельную пробу того же домена. И не короче интервала лимита."""
    from echo_api import domain_info

    upper = site_check.site_probe.TOTAL_TIMEOUT + domain_info.DNS_BUDGET
    assert site_check.RUNNING_WINDOW > upper
    assert site_check.RUNNING_WINDOW >= site_check.PROBE_INTERVAL


def test_blog_view_url_scheme_check_is_independent():
    """Адрес из чужой страницы показывается только с http или https: javascript://%0a... проходит проверку «://» и
    отсекается именно схемой."""
    for url in ("javascript://%0aalert(1)", "data://x", "ftp://example.ru/blog/", "file:///etc/passwd",
                "//example.ru/blog/", "HTTP://example.ru/<b>", "https://example.ru/\n", "x" * 400):
        view = site_check.view_of(probe_result(blog={"status": "found", "url": url, "via": "link"}), "u")
        assert view["blog"]["url"] is None, url
    for url in ("https://example.ru/blog/", "http://example.ru/news/", "HTTPS://example.ru/blog/"):
        view = site_check.view_of(probe_result(blog={"status": "found", "url": url, "via": "link"}), "u")
        assert view["blog"]["url"] == url, url


# ---- окно «проба идет» в claim (RUNNING_WINDOW, Issue #496) ---------------------------------------------------------

def _clients(db, n, prefix):
    from echo_api.models import Client

    ids = []
    for i in range(n):
        client = Client(name="Клиент %s %d" % (prefix, i), slug="%s-%d" % (prefix, i))
        db.add(client)
        db.flush()
        ids.append(client.id)
    db.commit()
    return ids


def _age(db, client_id, seconds, running=None):
    """Состарить пробу клиента: probed_at на seconds секунд назад (running при необходимости сбросить или поставить)."""
    sql = "UPDATE site_probe SET probed_at = now() - interval '%d seconds'" % seconds
    if running is not None:
        sql += ", running = %s" % ("true" if running else "false")
    db.execute(text(sql + " WHERE client_id = :c"), {"c": client_id})
    db.commit()


def _claim(client_id, host="window.example.ru"):
    from echo_api.database import session_factory

    with session_factory()() as s:
        return site_check.claim(s, client_id, host, "https://" + host)


def test_claim_running_window_own_slot_and_foreign_client(db):
    """Пока проба идет, ее не перезапускают ни сам клиент (после интервала 30 с, но внутри окна), ни другой клиент того
    же домена; после окна слот освобождается. Без окна у своего слота (N11) или с интервалом вместо окна у чужой пробы
    (N12) здесь был бы второй параллельный запуск."""
    a, b = _clients(db, 2, "window")
    assert _claim(a).kind == "run"
    assert _claim(a).kind == "limited" and _claim(b).kind == "limited"
    window = site_check.RUNNING_WINDOW
    _age(db, a, site_check.PROBE_INTERVAL + 5)  # интервал лимита прошел, проба еще идет
    assert _claim(a).kind == "limited"  # свой слот держится до конца окна
    assert _claim(b).kind == "limited"  # домен занят идущей пробой
    _age(db, a, window - 2)
    assert _claim(a).kind == "limited" and _claim(b).kind == "limited"
    _age(db, a, window + 2)  # окно кончилось: проба считается оборванной
    assert _claim(b).kind == "run"
    assert _claim(a).kind == "limited"  # домен теперь занят пробой другого клиента
    _age(db, b, window + 2)
    assert _claim(a).kind == "run"


def test_claim_finished_probe_frees_own_slot_after_interval_not_window(db):
    """Законченная проба (running false) освобождает слот через интервал, окно 45 с к ней не относится."""
    from echo_api.database import session_factory

    (a,) = _clients(db, 1, "done")
    claim = _claim(a)
    with session_factory()() as s:
        site_check.store(s, a, claim.slot, {"status": "ok"})
    _age(db, a, site_check.PROBE_INTERVAL - 5)
    assert _claim(a).kind == "limited"
    _age(db, a, site_check.PROBE_INTERVAL + 1)
    assert _claim(a).kind == "run"


def test_claim_crashed_probe_gives_429_only_until_window_end(db):
    """Проба оборвана без store: 429 не бесконечен, после окна слот свободен."""
    (a,) = _clients(db, 1, "crash")
    assert _claim(a).kind == "run"
    for age, kind in ((0, "limited"), (31, "limited"), (site_check.RUNNING_WINDOW - 1, "limited"),
                      (site_check.RUNNING_WINDOW + 1, "run")):
        _age(db, a, age)
        assert _claim(a).kind == kind, age


def test_claim_foreign_client_gets_result_after_store(db):
    from echo_api.database import session_factory

    a, b = _clients(db, 2, "share")
    first = _claim(a)
    assert first.kind == "run" and _claim(b).kind == "limited"
    with session_factory()() as s:
        site_check.store(s, a, first.slot, {"status": "ok", "engine": {"value": "tilda"}})
    got = _claim(b)
    assert got.kind == "cached" and got.view["engine"] == {"value": "tilda"}

