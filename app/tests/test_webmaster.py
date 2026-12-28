"""Вебмастер: добавить сайт клиента и подтвердить права (Issue #113). Яндекс везде подменен: живых вызовов нет,
форматы запросов и ответов взяты из документации Яндекса и не проверены на живом аккаунте."""

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, TOKEN, sign_in
from sqlalchemy import select, text

from echo_api import webmaster as wm
from echo_api import yandex_oauth as y
from echo_api.main import app
from echo_api.models import AppUser, Connection, Membership, Site
from echo_api.yandex_api import ApiError, YandexApi, _http_call, get_api

H = {"Origin": ORIGIN}
UIN = "a1b2c3d4e5f60718"
HOST = "https:example.ru:443"


# ---- подмена Яндекса на уровне запросов: проверяем форматы -----------------------------------------------------


class Recorder:
    """request(method, url, headers, body): отвечает по очереди заранее заданными (статус, тело)."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []

    def __call__(self, method, url, headers, body=None):
        self.calls.append((method, url, headers, body))
        return self.replies.pop(0)


def api_with(*replies, user_id=77):
    rec = Recorder(*replies)
    user_calls = []

    def get(url, headers):
        user_calls.append(url)
        return {"user_id": user_id}

    return YandexApi(get=get, request=rec), rec, user_calls


def test_add_host_request_format_and_user_id_reused():
    api, rec, user_calls = api_with(
        (201, {"host_id": HOST}),
        (200, {"verification_state": "NONE", "verification_uin": UIN, "verification_type": "AUTO"}),
    )
    assert api.webmaster_add_host("T", "https://example.ru") == {"host_id": HOST, "already_added": False}
    api.webmaster_verification("T", HOST)
    method, url, headers, body = rec.calls[0]
    assert (method, url, body) == (
        "POST",
        "https://api.webmaster.yandex.net/v4/user/77/hosts",
        {"host_url": "https://example.ru"},
    )
    assert headers == {"Authorization": "OAuth T"}
    method, url, _, body = rec.calls[1]
    assert (method, url, body) == (
        "GET",
        "https://api.webmaster.yandex.net/v4/user/77/hosts/https:example.ru:443/verification",
        None,
    )
    assert len(user_calls) == 1  # номер пользователя запрошен один раз на оба вызова


def test_add_host_already_added_is_not_an_error():
    api, _, _ = api_with((409, {"error_code": "HOST_ALREADY_ADDED", "host_id": HOST, "verified": False}))
    assert api.webmaster_add_host("T", "https://example.ru") == {"host_id": HOST, "already_added": True}


@pytest.mark.parametrize(
    "reply, code",
    [
        ((409, {"error_code": "SOMETHING_ELSE", "host_id": HOST}), "unavailable"),
        ((403, {"error_code": "HOSTS_LIMIT_EXCEEDED"}), "hosts_limit"),
        ((403, {"error_code": "INVALID_USER_ID"}), "unavailable"),
        ((403, {"error_code": "FORBIDDEN"}), "forbidden"),
        ((403, {"error_code": "ACCESS_FORBIDDEN"}), "forbidden"),
        ((403, {"error_code": "INVALID_OAUTH_TOKEN"}), "token_rejected"),
        ((403, {}), "forbidden"),
        ((401, {}), "token_rejected"),
        ((400, {"error_code": "INVALID_URL"}), "bad_url"),
        ((400, {"error_code": "ENTITY_VALIDATION_ERROR"}), "bad_url"),
        ((201, {}), "bad_response"),
        ((201, {"host_id": "../../x"}), "bad_response"),
        ((201, {"host_id": "https:ex.ru:443/evil"}), "bad_response"),
        ((400, {"error_code": "ANY"}), "unavailable"),
    ],
)
def test_add_host_error_mapping(reply, code):
    api, _, _ = api_with(reply)
    with pytest.raises(ApiError) as e:
        api.webmaster_add_host("T", "https://example.ru")
    assert e.value.code == code


@pytest.mark.parametrize(
    "url", ["https://example.ru/path", "ftp://example.ru", "https://example.ru/?q=1", "", "example.ru"]
)
def test_add_host_refuses_non_origin_urls_before_any_request(url):
    api, rec, _ = api_with()
    with pytest.raises(ApiError) as e:
        api.webmaster_add_host("T", url)
    assert e.value.code == "bad_url" and rec.calls == []


def test_verification_fields_are_whitelisted():
    api, _, _ = api_with(
        (
            200,
            {
                "verification_state": "VERIFICATION_FAILED",
                "verification_uin": UIN,
                "verification_type": "META_TAG",
                "latest_verification_time": "2026-12-09T10:00:00,000Z",
                "fail_info": {"reason": "META_TAG_NOT_FOUND", "message": "<script>alert(1)</script>"},
                "secret_field": "x",
            },
        )
    )
    got = api.webmaster_verification("T", HOST)
    assert got == {
        "state": "VERIFICATION_FAILED",
        "uin": UIN,
        "method": "META_TAG",
        "fail_reason": "META_TAG_NOT_FOUND",
        "checked_at": "2026-12-09T10:00:00,000Z",
    }


def test_verification_reason_with_space_is_normalized_and_junk_dropped():
    reply = {
        "verification_state": "VERIFICATION_FAILED",
        "verification_uin": UIN,
        "fail_info": {"reason": "DELEGATION CANCELLED"},
    }
    api, _, _ = api_with((200, reply))
    assert api.webmaster_verification("T", HOST)["fail_reason"] == "DELEGATION_CANCELLED"
    reply["fail_info"] = {"reason": "<b>x</b>"}
    api, _, _ = api_with((200, reply))
    assert api.webmaster_verification("T", HOST)["fail_reason"] is None


@pytest.mark.parametrize(
    "reply",
    [
        {"verification_state": "MAYBE", "verification_uin": UIN},
        {"verification_uin": UIN},
        {"verification_state": "NONE", "verification_uin": '"><script>alert(1)</script>'},
        {"verification_state": "NONE", "verification_uin": 12345678},
        {"verification_state": "NONE", "verification_uin": "short"},
    ],
)
def test_verification_bad_replies(reply):
    api, _, _ = api_with((200, reply))
    with pytest.raises(ApiError) as e:
        api.webmaster_verification("T", HOST)
    assert e.value.code == "bad_response"


def test_verification_without_uin_is_allowed_for_verified_site():
    api, _, _ = api_with((200, {"verification_state": "VERIFIED", "verification_type": "DNS"}))
    got = api.webmaster_verification("T", HOST)
    assert got["state"] == "VERIFIED" and got["uin"] is None and got["method"] == "DNS"


def test_start_verification_request_format():
    api, rec, _ = api_with(
        (200, {"verification_state": "IN_PROGRESS", "verification_uin": UIN, "verification_type": "HTML_FILE"})
    )
    assert api.webmaster_start_verification("T", HOST, "HTML_FILE")["state"] == "IN_PROGRESS"
    method, url, headers, body = rec.calls[0]
    assert method == "POST" and body is None and headers == {"Authorization": "OAuth T"}
    assert (
        url
        == "https://api.webmaster.yandex.net/v4/user/77/hosts/https:example.ru:443/verification?verification_type=HTML_FILE"
    )


@pytest.mark.parametrize("method", ["AUTO", "TXT_FILE", "meta_tag", "", "DNS&x=1"])
def test_start_verification_only_explicit_methods(method):
    api, rec, _ = api_with()
    with pytest.raises(ApiError) as e:
        api.webmaster_start_verification("T", HOST, method)
    assert e.value.code == "bad_method" and rec.calls == []


@pytest.mark.parametrize(
    "host_id", ["../x", "https:x.ru:443/../../y", "https:x.ru:443?a=1", "x", "https:a b:443", "", None, "https:..:443"]
)
def test_host_id_must_be_strict_before_it_reaches_the_url(host_id):
    api, rec, user_calls = api_with()
    for call in (
        lambda: api.webmaster_verification("T", host_id),
        lambda: api.webmaster_start_verification("T", host_id, "DNS"),
    ):
        with pytest.raises(ApiError) as e:
            call()
        assert e.value.code == "bad_host_id"
    assert rec.calls == []


@pytest.mark.parametrize(
    "reply, code",
    [
        ((404, {"error_code": "HOST_NOT_FOUND"}), "host_not_found"),
        ((409, {"error_code": "VERIFICATION_ALREADY_IN_PROGRESS"}), "already_in_progress"),
        ((422, {"error_code": "NO_VERIFICATION_RECORD"}), "no_verification_record"),
        ((403, {"error_code": "FORBIDDEN"}), "forbidden"),
        ((403, {"error_code": "INVALID_OAUTH_TOKEN"}), "token_rejected"),
        ((401, {}), "token_rejected"),
        ((418, {}), "unavailable"),
    ],
)
def test_verification_error_mapping(reply, code):
    api, _, _ = api_with(reply)
    with pytest.raises(ApiError) as e:
        api.webmaster_start_verification("T", HOST, "META_TAG")
    assert e.value.code == code


# ---- настоящий HTTP-вызов на локальном сервере ------------------------------------------------------------------


def _until_body():
    from datetime import UTC, datetime, timedelta

    return json.dumps({"exceeded_until": (datetime.now(UTC) + timedelta(hours=1)).isoformat()}).encode()


class _Handler(BaseHTTPRequestHandler):
    seen = []

    def _answer(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        _Handler.seen.append(
            (self.command, self.path, self.headers.get("Authorization"), self.headers.get("Content-Type"), body)
        )
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/target")
            self.end_headers()
            return
        status, payload = {
            "/created": (201, b'{"host_id": "x"}'),
            "/conflict": (409, b'{"error_code": "HOST_ALREADY_ADDED"}'),
            "/boom": (500, b"oops"),
            "/limit": (429, b"{}"),
            "/limit-until": (429, _until_body()),
            "/text": (200, b"not json"),
            "/list": (200, b"[1, 2]"),
        }.get(self.path, (404, b"{}"))
        self.send_response(status)
        self.end_headers()
        self.wfile.write(payload)

    do_GET = do_POST = _answer

    def log_message(self, *args):
        pass


@pytest.fixture
def local_server():
    _Handler.seen = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield "http://127.0.0.1:%d" % server.server_port
    server.shutdown()
    server.server_close()


def test_http_call_sends_json_and_returns_error_bodies(local_server):
    assert _http_call(
        "POST", local_server + "/created", {"Authorization": "OAuth T"}, {"host_url": "https://ex.ru"}
    ) == (201, {"host_id": "x"})
    method, path, auth, ctype, body = _Handler.seen[-1]
    assert (method, auth, ctype, json.loads(body)) == (
        "POST",
        "OAuth T",
        "application/json",
        {"host_url": "https://ex.ru"},
    )
    assert _http_call("POST", local_server + "/conflict", {}) == (409, {"error_code": "HOST_ALREADY_ADDED"})
    assert _Handler.seen[-1][3] is None and _Handler.seen[-1][4] == b""  # без тела
    assert _http_call("GET", local_server + "/text", {}) == (200, {})  # не JSON: пустой ответ, не исключение
    assert _http_call("GET", local_server + "/list", {}) == (200, {})  # JSON не объект


def test_http_call_server_errors_and_limits(local_server):
    with pytest.raises(ApiError) as e:
        _http_call("GET", local_server + "/boom", {})
    # статус 5xx в подробности (решение 805, (6)): только для пробы методов Вебмастера, без тела ответа
    assert e.value.code == "unavailable" and re.fullmatch(r"http_5[0-9]{2}", e.value.detail)
    assert e.value.status == 500  # по нему сборщик называет ответ в итоге отправки Sitemap
    with pytest.raises(ApiError) as e:
        _http_call("GET", local_server + "/limit", {})
    assert e.value.code == "rate_limited"
    with pytest.raises(ApiError) as e:
        _http_call("GET", "http://127.0.0.1:9/", {})  # порт закрыт
    assert e.value.code == "unavailable"


def test_http_call_does_not_follow_redirects_so_token_stays_put(local_server):
    status, _ = _http_call("GET", local_server + "/redirect", {"Authorization": "OAuth SECRET"})
    assert status == 302 and [s[1] for s in _Handler.seen] == ["/redirect"]  # на /target запрос не ушел


# ---- инструкции -----------------------------------------------------------------------------------------------


def test_instructions_match_documented_formats():
    got = wm.instructions(UIN, "https://example.ru")
    assert got["META_TAG"]["code"] == '<meta name="yandex-verification" content="%s" />' % UIN
    assert got["HTML_FILE"]["file_name"] == "yandex_%s.html" % UIN
    assert got["HTML_FILE"]["url"] == "https://example.ru/yandex_%s.html" % UIN
    assert "<body>Verification: %s</body>" % UIN in got["HTML_FILE"]["content"]
    assert got["DNS"]["value"] == "yandex-verification: %s" % UIN and got["DNS"]["record_type"] == "TXT"
    assert "example.ru" in got["DNS"]["where"]


def test_instructions_refuse_unsafe_code():
    with pytest.raises(ValueError):
        wm.instructions('"><script>', "https://example.ru")


# ---- маршруты кабинета ------------------------------------------------------------------------------------------


class FakeWebmaster:
    def __init__(self):
        self.state = {"state": "NONE", "uin": UIN, "method": None, "fail_reason": None, "checked_at": None}
        self.calls = []
        self.tokens = []
        self.error = {}  # имя метода -> код ошибки ApiError
        self.already_added = False
        self.on_add = None
        self.read_result = True  # ответ списка сайтов (verified нашего сайта); ошибка: self.error["read"]
        # сводка сайта после списка (как первое чтение сборщика); ошибка: self.error["summary"]

    def _go(self, name, token):
        self.calls.append(name)
        self.tokens.append(token)
        if name in self.error:
            err = self.error[name]
            raise err if isinstance(err, ApiError) else ApiError(err)

    def webmaster_add_host(self, token, site_url):
        self._go("add", token)
        self.added_url = site_url
        if self.on_add:
            self.on_add()
        return {"host_id": "https:%s:443" % site_url.split("//")[1], "already_added": self.already_added}

    def webmaster_verification(self, token, host_id):
        self._go("get", token)
        self.host_seen = host_id
        return dict(self.state)

    def webmaster_host_verified(self, token, host_id):
        self._go("read", token)
        return self.read_result

    def webmaster_summary(self, token, host_id):
        self._go("summary", token)
        return {"searchable_pages": 5, "excluded_pages": 0}

    def webmaster_start_verification(self, token, host_id, method):
        self._go("start:" + method, token)
        self.state = {**self.state, "state": "IN_PROGRESS", "method": method}
        return dict(self.state)

    def webmaster_hosts(self, token):
        return []

    def metrika_counters(self, token):
        return []


@pytest.fixture
def fake():
    f = FakeWebmaster()
    app.dependency_overrides[get_api] = lambda: f
    yield f


def reset_limit(db):
    db.execute(text("UPDATE site SET wm_last_call_at = NULL"))
    db.commit()


def ready(web, url="example.ru"):
    sign_in(web)
    assert web.put("/api/site", json={"url": url, "engine": "wordpress"}, headers=H).status_code == 200


def test_state_before_any_check_is_no_data(web, db, gw, fake):
    ready(web)
    body = web.get("/api/site/webmaster").json()
    assert (
        body["state"] is None and body["checked_at"] is None and body["instructions"] is None
    )  # «нет данных», не «не подтвержден»
    assert body["host_id"] is None and body["site"] == "https://example.ru"
    assert fake.calls == []  # чтение состояния Яндекс не вызывает


def test_state_without_site_is_empty(web, db, gw, fake):
    sign_in(web)
    assert web.get("/api/site/webmaster").json()["state"] is None
    assert web.post("/api/site/webmaster/add", headers=H).json() == {"error": "no_site"}


def test_add_site_stores_host_code_and_shows_instructions(web, db, gw, fake):
    ready(web)
    r = web.post("/api/site/webmaster/add", headers=H)
    assert r.status_code == 200, r.text
    body = r.json()
    assert fake.calls == ["add", "get"] and fake.tokens == [TOKEN, TOKEN] and fake.added_url == "https://example.ru"
    assert body["host_id"] == HOST and body["state"] == "not_started" and body["checked_at"]
    assert body["instructions"]["META_TAG"]["code"] == '<meta name="yandex-verification" content="%s" />' % UIN
    assert web.get("/api/site/webmaster").json() == body
    assert web.get("/api/me").json()["site"]["webmaster_host_id"] == HOST
    assert TOKEN not in r.text and "REFRESH" not in r.text
    site = db.scalar(select(Site))
    assert site.wm_state == "NONE" and site.wm_uin == UIN


def test_add_site_twice_is_safe(web, db, gw, fake):
    ready(web)
    web.post("/api/site/webmaster/add", headers=H)
    reset_limit(db)
    fake.already_added = True
    r = web.post("/api/site/webmaster/add", headers=H)
    assert r.status_code == 200 and r.json()["host_id"] == HOST
    assert db.scalar(select(Connection)).status == "active"


def test_webmaster_calls_are_rate_limited_per_client(web, db, gw, fake):
    ready(web)
    assert web.post("/api/site/webmaster/add", headers=H).status_code == 200
    n = len(fake.calls)
    for path, body in (("add", None), ("check", None), ("verify", {"method": "META_TAG"})):
        r = web.post("/api/site/webmaster/" + path, headers=H, json=body)
        assert (
            r.status_code == 429
            and r.json() == {"error": "webmaster_rate_limited"}
            and r.headers["retry-after"] == str(wm.WEBMASTER_INTERVAL)
        )
    assert len(fake.calls) == n  # до Яндекса не дошли
    other = TestClient(app, follow_redirects=False)
    gw.info = y.YandexUser("2002", "petr", "Петр")
    ready(other, "other.ru")
    assert other.post("/api/site/webmaster/add", headers=H).status_code == 200  # лимит у каждого клиента свой
    reset_limit(db)
    assert web.post("/api/site/webmaster/check", headers=H).status_code == 200


def test_failed_token_step_does_not_use_the_slot(web, db, gw, fake):
    ready(web)
    db.execute(text("UPDATE connection SET status = 'revoked'"))
    db.commit()
    assert web.post("/api/site/webmaster/add", headers=H).json() == {"error": "not_connected"}
    assert db.scalar(select(Site)).wm_last_call_at is None


def test_check_needs_a_host_and_reads_state(web, db, gw, fake):
    ready(web)
    assert web.post("/api/site/webmaster/check", headers=H).json() == {"error": "no_host"}
    web.post("/api/site/webmaster/add", headers=H)
    reset_limit(db)
    fake.state = {"state": "VERIFIED", "uin": None, "method": "META_TAG", "fail_reason": None, "checked_at": None}
    body = web.post("/api/site/webmaster/check", headers=H).json()
    assert body["state"] == "verified" and body["instructions"] is None and body["method"] == "META_TAG"
    assert fake.host_seen == HOST


# ---- «Проверить права» читает сайт тем же вызовом, что сборщик (Issue #758) -----------------------------------------


def verified_site(web, db, fake):
    """Клиент с добавленным сайтом, Яндекс на проверку подтверждения отвечает «подтвержден»."""
    ready(web)
    web.post("/api/site/webmaster/add", headers=H)
    reset_limit(db)
    fake.calls.clear()
    fake.state = {"state": "VERIFIED", "uin": None, "method": "META_TAG", "fail_reason": None, "checked_at": None}


def rights_of(web):
    return web.get("/api/me").json()["site"]["webmaster_rights"]


def refusals(db):
    from echo_api.models import SiteMetric

    return sorted((m.source, m.status, m.error, m.subject) for m in db.scalars(select(SiteMetric)))


def test_check_reads_the_site_and_confirms(web, db, gw, fake):
    verified_site(web, db, fake)
    body = web.post("/api/site/webmaster/check", headers=H).json()
    assert body["state"] == "verified" and body["read"] == "ok"
    assert fake.calls == ["get", "read", "summary"]  # подтверждение, список сайтов, сводка: как первые чтения сборщика
    assert rights_of(web) == "ok" and refusals(db) == []


@pytest.mark.parametrize("failure, code", [(ApiError("forbidden", detail="access_forbidden"), "forbidden"),
                                           (ApiError("host_not_found"), "not_found")])
def test_check_read_refusal_is_remembered_like_the_collector_does(web, db, gw, fake, failure, code):
    verified_site(web, db, fake)
    fake.error["read"] = failure
    body = web.post("/api/site/webmaster/check", headers=H).json()
    assert body["state"] == "verified" and body["read"] == "refused"
    # отказ записан в три источника Вебмастера (как сборщик) и главнее подтверждения, пока его не снимет новая проверка
    assert refusals(db) == [(source, "error", code, HOST) for source in ("diagnostics", "indexing", "search")]
    assert rights_of(web) == ("needs_confirm" if code == "forbidden" else "host_missing")


@pytest.mark.parametrize("failure, code", [(ApiError("forbidden", detail="access_forbidden"), "forbidden"),
                                           (ApiError("host_not_found"), "not_found")])
def test_check_summary_refusal_is_remembered_although_the_list_confirms(web, db, gw, fake, failure, code):
    """Список подтверждает сайт, а сводку Яндекс не отдает (первое чтение сборщика): кнопка не обещает «читается»."""
    verified_site(web, db, fake)
    fake.error["summary"] = failure
    body = web.post("/api/site/webmaster/check", headers=H).json()
    assert body["state"] == "verified" and body["read"] == "refused"
    assert fake.calls == ["get", "read", "summary"]
    assert refusals(db) == [(source, "error", code, HOST) for source in ("diagnostics", "indexing", "search")]
    assert rights_of(web) == ("needs_confirm" if code == "forbidden" else "host_missing")


@pytest.mark.parametrize("failure", [ApiError("unavailable"), ApiError("rate_limited", 30), ApiError("token_rejected"),
                                     ApiError("bad_response")])
def test_check_summary_failure_other_than_refusal_writes_nothing(web, db, gw, fake, failure):
    verified_site(web, db, fake)
    fake.error["summary"] = failure
    assert web.post("/api/site/webmaster/check", headers=H).json()["read"] == "unknown"
    assert refusals(db) == [] and rights_of(web) == "ok"


def test_check_list_refusal_does_not_call_the_summary(web, db, gw, fake):
    verified_site(web, db, fake)
    fake.read_result = False
    web.post("/api/site/webmaster/check", headers=H)
    assert fake.calls == ["get", "read"]


def test_check_verified_flag_false_is_a_refusal(web, db, gw, fake):
    verified_site(web, db, fake)
    fake.read_result = False  # Яндекс по чтению сайта говорит «не подтвержден», хотя подтверждение вернуло VERIFIED
    body = web.post("/api/site/webmaster/check", headers=H).json()
    assert body["read"] == "refused" and rights_of(web) == "needs_confirm"


@pytest.mark.parametrize("failure", [ApiError("unavailable"), ApiError("rate_limited", 30), ApiError("token_rejected"),
                                     ApiError("bad_response")])
def test_check_read_failure_other_than_refusal_writes_nothing(web, db, gw, fake, failure):
    verified_site(web, db, fake)
    fake.error["read"] = failure
    body = web.post("/api/site/webmaster/check", headers=H).json()
    assert body["state"] == "verified" and body["read"] == "unknown"
    assert refusals(db) == [] and rights_of(web) == "ok"  # «нет данных», не «нет прав»


@pytest.mark.parametrize("code", ["not_loaded", "not_indexed"])
def test_check_read_without_data_at_yandex_is_pending_not_a_refusal(web, db, gw, fake, code):
    """Данных по сайту у Яндекса еще нет (№1206, хвост замечания 50): права есть, отказ не пишется."""
    verified_site(web, db, fake)
    fake.error["summary"] = ApiError(code)
    assert web.post("/api/site/webmaster/check", headers=H).json()["read"] == "pending"
    assert refusals(db) == [] and rights_of(web) == "ok"


def test_check_read_without_the_flag_is_unknown(web, db, gw, fake):
    verified_site(web, db, fake)
    fake.read_result = None
    assert web.post("/api/site/webmaster/check", headers=H).json()["read"] == "unknown"
    assert refusals(db) == []


def test_check_not_verified_does_not_read_and_has_no_read_verdict(web, db, gw, fake):
    verified_site(web, db, fake)
    fake.state = {**fake.state, "state": "NONE", "uin": UIN}
    body = web.post("/api/site/webmaster/check", headers=H).json()
    assert body["state"] == "not_started" and body["read"] is None
    assert fake.calls == ["get"] and refusals(db) == []


def test_new_check_after_a_refusal_clears_it_when_the_read_works(web, db, gw, fake):
    verified_site(web, db, fake)
    fake.error["read"] = ApiError("forbidden")
    assert web.post("/api/site/webmaster/check", headers=H).json()["read"] == "refused"
    assert rights_of(web) == "needs_confirm"
    reset_limit(db)
    del fake.error["read"]
    assert web.post("/api/site/webmaster/check", headers=H).json()["read"] == "ok"
    assert rights_of(web) == "ok"  # проверка свежее прежнего отказа


def test_check_refusal_is_per_client(web, db, gw, fake):
    """Отказ записан клиенту, нажавшему кнопку: строки второго клиента с тем же сайтом Вебмастера не появляются."""
    from echo_api.models import SiteMetric

    verified_site(web, db, fake)
    fake.error["read"] = ApiError("forbidden")
    web.post("/api/site/webmaster/check", headers=H)
    owner = db.scalar(select(Site.client_id))
    assert {m.client_id for m in db.scalars(select(SiteMetric))} == {owner}


def test_get_state_has_no_read_verdict_and_makes_no_yandex_call(web, db, gw, fake):
    verified_site(web, db, fake)
    assert "read" not in web.get("/api/site/webmaster").json() and fake.calls == []


def test_verify_starts_check_with_chosen_method(web, db, gw, fake):
    ready(web)
    web.post("/api/site/webmaster/add", headers=H)
    reset_limit(db)
    fake.calls.clear()
    r = web.post("/api/site/webmaster/verify", json={"method": "HTML_FILE"}, headers=H)
    assert r.status_code == 200 and r.json()["state"] == "checking" and r.json()["method"] == "HTML_FILE"
    assert fake.calls == ["get", "start:HTML_FILE"]  # сначала код (GET), потом запуск проверки


def test_verify_already_verified_does_not_restart(web, db, gw, fake):
    ready(web)
    web.post("/api/site/webmaster/add", headers=H)
    reset_limit(db)
    fake.state = {"state": "VERIFIED", "uin": UIN, "method": "DNS", "fail_reason": None, "checked_at": None}
    fake.calls.clear()
    r = web.post("/api/site/webmaster/verify", json={"method": "META_TAG"}, headers=H)
    assert r.json()["state"] == "verified" and fake.calls == ["get"]


def test_verify_in_progress_shows_current_state(web, db, gw, fake):
    ready(web)
    web.post("/api/site/webmaster/add", headers=H)
    reset_limit(db)
    fake.error["start:META_TAG"] = "already_in_progress"
    fake.calls.clear()
    r = web.post("/api/site/webmaster/verify", json={"method": "META_TAG"}, headers=H)
    assert r.status_code == 200 and fake.calls == ["get", "start:META_TAG", "get"]


@pytest.mark.parametrize("method", ["AUTO", "TXT_FILE", "", "meta_tag"])
def test_verify_rejects_other_methods(web, db, gw, fake, method):
    ready(web)
    r = web.post("/api/site/webmaster/verify", json={"method": method}, headers=H)
    assert r.status_code == 422 and r.json() == {"error": "bad_method"} and fake.calls == []
    assert web.post("/api/site/webmaster/verify", json={}, headers=H).status_code == 422


def test_failed_check_shows_reason_without_yandex_text(web, db, gw, fake):
    ready(web)
    web.post("/api/site/webmaster/add", headers=H)
    reset_limit(db)
    fake.state = {
        "state": "VERIFICATION_FAILED",
        "uin": UIN,
        "method": "META_TAG",
        "fail_reason": "META_TAG_NOT_FOUND",
        "checked_at": None,
    }
    body = web.post("/api/site/webmaster/check", headers=H).json()
    assert body["state"] == "failed" and body["fail_reason"] == "META_TAG_NOT_FOUND"
    assert "метатег" in body["fail_text"] and body["instructions"]["META_TAG"]  # инструкция остается, чтобы исправить


@pytest.mark.parametrize(
    "code, status, error",
    [
        ("forbidden", 403, "webmaster_forbidden"),
        ("hosts_limit", 409, "hosts_limit"),
        ("host_not_found", 409, "host_not_found"),
        ("rate_limited", 429, "yandex_rate_limited"),
        ("unavailable", 503, "yandex_unavailable"),
        ("bad_response", 503, "yandex_bad_reply"),
    ],
)
def test_yandex_errors_map_to_cabinet_errors_and_keep_connection(web, db, gw, fake, code, status, error):
    ready(web)
    fake.error["add"] = code
    r = web.post("/api/site/webmaster/add", headers=H)
    assert r.status_code == status and r.json() == {"error": error}
    assert db.scalar(select(Connection)).status == "active"
    site = db.scalar(select(Site))
    assert site.wm_state is None and site.webmaster_host_id is None  # ошибка не превращается в состояние


def test_rejected_token_requires_reconnect(web, db, gw, fake):
    """Решение 45: сначала одно обновление токена. Отказ в обновлении: «нужно действие»."""
    ready(web)
    fake.error["add"] = "token_rejected"
    gw.refresh = lambda token: (_ for _ in ()).throw(y.OAuthRejected("Яндекс OAuth HTTP 400 invalid_grant"))
    r = web.post("/api/site/webmaster/add", headers=H)
    assert r.status_code == 409 and r.json() == {"error": "reconnect_needed"}
    c = db.scalar(select(Connection))
    db.refresh(c)
    assert c.status == "needs_action" and c.reason == "refresh_rejected"


def test_rejected_token_is_refreshed_once_and_retry_asked(web, db, gw, fake):
    """Токен обновился: клиента не переподключаем, просим повторить (запись в Вебмастер сама не повторяется)."""
    ready(web)
    fake.error["add"] = "token_rejected"
    r = web.post("/api/site/webmaster/add", headers=H)
    assert r.status_code == 503 and r.json() == {"error": "yandex_unavailable"} and r.headers["Retry-After"] == "15"
    c = db.scalar(select(Connection))
    db.refresh(c)
    assert c.status == "active" and gw.refreshed == 1


def test_reconnect_during_webmaster_call_keeps_fresh_token(web, db, gw, fake):
    """Клиент подключился заново, пока шел вызов: отказ по старому токену не тратит refresh и не трогает новый."""
    from echo_api import connections as conn_svc
    from echo_api import crypto
    from echo_api.database import session_factory

    ready(web)
    c = db.scalar(select(Connection))

    def reconnect():
        with session_factory()() as second:
            conn_svc.save_tokens(second, c.client_id, c.created_by, c.provider_uid,
                                 y.Tokens("RECONNECTED", "R2", 9999999999, None))
        raise ApiError("token_rejected")  # Яндекс отверг уже старый токен

    fake.on_add = reconnect
    gw.refreshed = 0
    r = web.post("/api/site/webmaster/add", headers=H)
    assert r.status_code == 503
    db.refresh(c)
    assert c.status == "active" and gw.refreshed == 0
    assert crypto.decrypt(c.access_token_enc, c.client_id, "yandex", "access") == "RECONNECTED"


def test_site_changed_during_call_is_not_stored(web, db, gw, fake):
    ready(web)

    def change_site():
        db.execute(text("UPDATE site SET url = 'https://changed.ru'"))
        db.commit()

    fake.on_add = change_site
    r = web.post("/api/site/webmaster/add", headers=H)
    assert r.status_code == 409 and r.json() == {"error": "site_changed"}
    site = db.scalar(select(Site))
    db.refresh(site)
    assert site.url == "https://changed.ru" and site.webmaster_host_id is None and site.wm_state is None


def test_changing_site_or_host_resets_state_but_not_limiter(web, db, gw, fake):
    ready(web)
    web.post("/api/site/webmaster/add", headers=H)
    same = web.put("/api/site", json={"url": "example.ru", "engine": "tilda", "webmaster_host_id": HOST}, headers=H)
    assert same.status_code == 200
    assert web.get("/api/site/webmaster").json()["state"] == "not_started"  # адрес и сайт те же: состояние остается
    web.put("/api/site", json={"url": "new-site.ru", "webmaster_host_id": HOST}, headers=H)
    body = web.get("/api/site/webmaster").json()
    assert body["state"] is None and body["checked_at"] is None and body["instructions"] is None
    site = db.scalar(select(Site))
    db.refresh(site)
    assert site.wm_uin is None and site.wm_last_call_at is not None  # частоту вызовов сменой адреса не обойти
    assert web.post("/api/site/webmaster/add", headers=H).status_code == 429


def test_only_owner_changes_but_member_can_read(web, db, gw, fake):
    ready(web)
    web.post("/api/site/webmaster/add", headers=H)
    reset_limit(db)
    user = AppUser(yandex_uid="2002", yandex_login="petr", display_name="Петр")
    db.add(user)
    db.flush()
    db.add(Membership(user_id=user.id, client_id=db.scalar(select(Membership.client_id)), role="member"))
    db.commit()
    gw.info = y.YandexUser("2002", "petr", "Петр")
    member = TestClient(app, follow_redirects=False)
    sign_in(member)
    n = len(fake.calls)
    for path, body in (("add", None), ("check", None), ("verify", {"method": "DNS"})):
        r = member.post("/api/site/webmaster/" + path, headers=H, json=body)
        assert r.status_code == 403 and r.json() == {"error": "owner_only"}
    assert len(fake.calls) == n
    assert member.get("/api/site/webmaster").json()["state"] == "not_started"


def test_requires_session_and_origin(web, db, gw, fake):
    anon = TestClient(app, follow_redirects=False)
    assert anon.get("/api/site/webmaster").status_code == 401
    assert anon.post("/api/site/webmaster/add", headers=H).status_code == 401
    ready(web)
    assert web.post("/api/site/webmaster/add").status_code == 403  # без Origin
    assert fake.calls == []


def test_clients_are_isolated(web, db, gw, fake):
    ready(web)
    web.post("/api/site/webmaster/add", headers=H)
    gw.info = y.YandexUser("2002", "petr", "Петр")
    gw.scope = "login:info"  # у второго клиента подключения Яндекса нет
    other = TestClient(app, follow_redirects=False)
    sign_in(other)
    assert other.get("/api/site/webmaster").json()["state"] is None  # состояние чужого клиента не видно
    assert other.post("/api/site/webmaster/add", headers=H).json() == {"error": "no_site"}
    other.put("/api/site", json={"url": "b-site.ru"}, headers=H)
    for path, body in (("add", None), ("check", None), ("verify", {"method": "DNS"})):
        r = other.post("/api/site/webmaster/" + path, headers=H, json=body)
        assert r.status_code == 409 and r.json()["error"] in ("not_connected", "no_host")
    assert fake.tokens == [TOKEN, TOKEN]  # токен первого клиента второму не подставлялся


class FakePlacer:
    methods = ("META_TAG",)

    def __init__(self, ok=True):
        self.ok, self.placed = ok, []

    def place(self, method, uin, site):
        self.placed.append((method, uin, site.url))
        return self.ok


def test_placer_puts_code_before_check_only_for_supported_methods(web, db, gw, fake):
    ready(web)
    web.post("/api/site/webmaster/add", headers=H)
    placer = FakePlacer()
    app.dependency_overrides[wm.get_placer] = lambda: placer
    reset_limit(db)
    assert web.post("/api/site/webmaster/verify", json={"method": "META_TAG"}, headers=H).status_code == 200
    assert placer.placed == [("META_TAG", UIN, "https://example.ru")]
    reset_limit(db)
    web.post("/api/site/webmaster/verify", json={"method": "DNS"}, headers=H)
    assert len(placer.placed) == 1  # DNS адаптер не умеет: код ставит клиент по инструкции


def test_placement_failure_stops_before_yandex_check(web, db, gw, fake):
    ready(web)
    web.post("/api/site/webmaster/add", headers=H)
    app.dependency_overrides[wm.get_placer] = lambda: FakePlacer(ok=False)
    reset_limit(db)
    fake.calls.clear()
    r = web.post("/api/site/webmaster/verify", json={"method": "META_TAG"}, headers=H)
    assert r.status_code == 409 and r.json() == {"error": "placement_failed"}
    assert fake.calls == ["get"]  # проверку не запускали: кода на сайте нет


def test_no_placer_by_default():
    assert wm.get_placer() is None


def test_site_wm_state_check_constraint(db):
    from echo_api.models import Client

    c = Client(name="x", slug="x")
    db.add(c)
    db.flush()
    db.add(Site(client_id=c.id, url="https://x.ru", wm_state="BOGUS"))
    with pytest.raises(Exception):
        db.commit()
    db.rollback()


def test_instructions_follow_the_host_yandex_verifies_not_the_site_address(web, db, gw, fake):
    ready(web)
    web.put("/api/site", json={"url": "example.ru", "webmaster_host_id": "https:www.example.ru:443"}, headers=H)
    db.execute(text("UPDATE site SET wm_state = 'NONE', wm_uin = :u, wm_checked_at = now()"), {"u": UIN})
    db.commit()
    body = web.get("/api/site/webmaster").json()
    assert body["host_url"] == "https://www.example.ru"
    assert body["instructions"]["HTML_FILE"]["url"] == "https://www.example.ru/yandex_%s.html" % UIN
    assert "www.example.ru" in body["instructions"]["DNS"]["where"]


@pytest.mark.parametrize(
    "host_id, origin",
    [
        ("https:example.ru:443", "https://example.ru"),
        ("http:example.ru:80", "http://example.ru"),
        ("https:blog.example.ru:8443", "https://blog.example.ru:8443"),
        ("https:xn--80aswg.xn--p1ai:443", "https://xn--80aswg.xn--p1ai"),
        ("../x", None),
        (None, None),
    ],
)
def test_origin_of_host_id(host_id, origin):
    assert wm.origin_of(host_id) == origin


def test_host_choice_changed_during_call_is_not_overwritten(web, db, gw, fake):
    ready(web)
    web.put("/api/site", json={"url": "example.ru", "webmaster_host_id": HOST}, headers=H)

    def choose_other():
        db.execute(text("UPDATE site SET webmaster_host_id = 'https:other.ru:443'"))
        db.commit()

    original = fake.webmaster_verification

    def slow(token, host_id):
        choose_other()  # владелец выбрал другой сайт Вебмастера, пока шел вызов
        return original(token, host_id)

    fake.webmaster_verification = slow
    r = web.post("/api/site/webmaster/check", headers=H)
    assert r.status_code == 409 and r.json() == {"error": "site_changed"}
    site = db.scalar(select(Site))
    db.refresh(site)
    assert site.webmaster_host_id == "https:other.ru:443" and site.wm_state is None


def test_add_remembers_host_even_if_reading_the_code_fails(web, db, gw, fake):
    ready(web)
    fake.error["get"] = "unavailable"
    assert web.post("/api/site/webmaster/add", headers=H).status_code == 503
    site = db.scalar(select(Site))
    assert site.webmaster_host_id == HOST and site.wm_state is None  # сайт добавлен, состояния еще нет: «нет данных»
    reset_limit(db)
    fake.error.clear()
    assert web.post("/api/site/webmaster/check", headers=H).json()["state"] == "not_started"


def test_add_with_another_host_drops_old_state(web, db, gw, fake):
    ready(web)
    web.put("/api/site", json={"url": "example.ru", "webmaster_host_id": "https:old.ru:443"}, headers=H)
    db.execute(text("UPDATE site SET wm_state = 'VERIFIED', wm_checked_at = now()"))
    db.commit()
    fake.error["get"] = "unavailable"
    web.post("/api/site/webmaster/add", headers=H)
    site = db.scalar(select(Site))
    assert site.webmaster_host_id == HOST and site.wm_state is None


def test_verify_without_code_from_yandex_is_an_error_not_silent_success(web, db, gw, fake):
    ready(web)
    web.post("/api/site/webmaster/add", headers=H)
    reset_limit(db)
    fake.state = {"state": "NONE", "uin": None, "method": None, "fail_reason": None, "checked_at": None}
    fake.calls.clear()
    r = web.post("/api/site/webmaster/verify", json={"method": "META_TAG"}, headers=H)
    assert r.status_code == 409 and r.json() == {"error": "verification_not_ready"}
    assert fake.calls == ["get"]


def test_view_has_the_same_keys_with_and_without_site(web, db, gw, fake):
    sign_in(web)
    empty = web.get("/api/site/webmaster").json()
    web.put("/api/site", json={"url": "example.ru"}, headers=H)
    assert set(web.get("/api/site/webmaster").json()) == set(empty)


def test_put_site_without_host_field_keeps_host_and_state(web, db, gw, fake):
    ready(web)
    web.post("/api/site/webmaster/add", headers=H)
    r = web.put(
        "/api/site", json={"url": "example.ru", "engine": "tilda"}, headers=H
    )  # старая форма без поля сайта Вебмастера
    assert r.json()["webmaster_host_id"] == HOST
    assert web.get("/api/site/webmaster").json()["state"] == "not_started"
    r = web.put("/api/site", json={"url": "example.ru", "webmaster_host_id": None}, headers=H)  # явная очистка
    assert r.json()["webmaster_host_id"] is None
    assert web.get("/api/site/webmaster").json()["state"] is None


# ---- привязка подтверждения к адресу сайта клиента (проверка 1, B1) ---------------------------------------------


def test_cannot_pick_webmaster_site_of_another_domain(web, db, gw, fake):
    sign_in(web)
    r = web.put("/api/site", json={"url": "victim.ru", "webmaster_host_id": "https:mine.ru:443"}, headers=H)
    assert r.status_code == 422 and r.json() == {"error": "host_mismatch"}
    assert db.scalar(select(Site)) is None
    for ok in ("https:victim.ru:443", "https:www.victim.ru:443", "http:victim.ru:80"):
        assert web.put("/api/site", json={"url": "victim.ru", "webmaster_host_id": ok}, headers=H).status_code == 200
    blog = {"url": "victim.ru", "webmaster_host_id": "https:blog.victim.ru:443"}
    assert web.put("/api/site", json=blog, headers=H).status_code == 422


def test_mismatched_host_never_shows_verified_for_the_clients_site(web, db, gw, fake):
    ready(web, "victim.ru")
    # значение из базы, как у старой записи или после правки в обход PUT
    db.execute(
        text("UPDATE site SET webmaster_host_id = 'https:mine.ru:443', wm_state = 'VERIFIED', wm_checked_at = now()")
    )
    db.commit()
    body = web.get("/api/site/webmaster").json()
    assert body["site"] == "https://victim.ru" and body["host_mismatch"] is True
    assert body["state"] is None and body["instructions"] is None  # «подтвержден» про чужой домен не отдаем
    for path, payload in (("check", None), ("verify", {"method": "DNS"})):
        r = web.post("/api/site/webmaster/" + path, headers=H, json=payload)
        assert r.status_code == 409 and r.json() == {"error": "host_mismatch"}
    assert fake.calls == []


def test_url_change_with_stale_host_from_old_form_clears_host(web, db, gw, fake):
    ready(web)
    web.post("/api/site/webmaster/add", headers=H)
    stale = {"url": "other.ru", "webmaster_host_id": HOST}  # форма шлет старое значение
    r = web.put("/api/site", json=stale, headers=H)
    assert r.status_code == 200 and r.json()["webmaster_host_id"] is None
    assert web.get("/api/site/webmaster").json()["state"] is None


def test_host_of_same_domain_survives_url_change_to_www(web, db, gw, fake):
    ready(web)
    web.post("/api/site/webmaster/add", headers=H)
    r = web.put("/api/site", json={"url": "www.example.ru", "webmaster_host_id": HOST}, headers=H)
    assert r.json()["webmaster_host_id"] == HOST  # то же имя без www: сайт Вебмастера подходит
    assert web.get("/api/site/webmaster").json()["state"] is None  # но адрес сменился: состояние прочитать заново


# ---- мелкие пункты проверок ---------------------------------------------------------------------------------------


def test_reconnecting_other_yandex_account_drops_old_webmaster_state(web, db, gw, fake):
    ready(web)
    web.post("/api/site/webmaster/add", headers=H)
    gw.info = y.YandexUser("9009", "other-account", "Другой")
    url = web.post("/api/connections/yandex/start", headers=H).json()["url"]
    from helpers import state_of

    web.get("/auth/yandex/callback", params={"code": "c2", "state": state_of(url)})
    assert db.scalar(select(Connection)).provider_uid == "9009"
    site = db.scalar(select(Site))
    db.refresh(site)
    assert site.webmaster_host_id is None and site.wm_state is None and site.wm_uin is None
    assert site.url == "https://example.ru"


def test_disconnect_during_add_does_not_store_result(web, db, gw, fake):
    ready(web)

    def disconnect():
        db.execute(text("UPDATE connection SET status = 'revoked'"))
        db.commit()

    fake.on_add = disconnect
    r = web.post("/api/site/webmaster/add", headers=H)
    assert r.status_code == 409 and r.json() == {"error": "not_connected"}
    site = db.scalar(select(Site))
    db.refresh(site)
    assert site.webmaster_host_id is None and site.wm_state is None
    assert fake.calls == ["add"]  # следующий вызов с записью по отозванному токену не пошел


def test_yandex_429_wait_is_passed_to_the_client(web, db, gw, fake):
    ready(web)
    fake.error["add"] = ApiError("rate_limited", 3600)
    r = web.post("/api/site/webmaster/add", headers=H)
    assert r.status_code == 429 and r.json() == {"error": "yandex_rate_limited"} and r.headers["retry-after"] == "3600"
    reset_limit(db)
    fake.error["add"] = ApiError("rate_limited")
    assert web.post("/api/site/webmaster/add", headers=H).headers["retry-after"] == "60"


def test_retry_after_from_exceeded_until():
    from datetime import UTC, datetime, timedelta

    from echo_api.yandex_api import _retry_after

    later = (datetime.now(UTC) + timedelta(hours=2)).isoformat()
    assert 7100 <= _retry_after(json.dumps({"exceeded_until": later}).encode()) <= 7200
    past = (datetime.now(UTC) - timedelta(hours=2)).isoformat()
    assert _retry_after(json.dumps({"exceeded_until": past}).encode()) == 1
    far = (datetime.now(UTC) + timedelta(days=30)).isoformat()
    assert _retry_after(json.dumps({"exceeded_until": far}).encode()) == 86400
    for junk in (b"", b"[]", b"{}", b'{"exceeded_until": 5}', b'{"exceeded_until": "tomorrow"}', b"not json"):
        assert _retry_after(junk) is None


def test_real_429_carries_wait_from_response_body(local_server):
    with pytest.raises(ApiError) as e:
        _http_call("GET", local_server + "/limit-until", {})
    assert e.value.code == "rate_limited" and 3500 <= e.value.retry_after <= 3600


def test_pdd_verification_type_is_known_but_not_a_chosen_method():
    api, _, _ = api_with((200, {"verification_state": "VERIFIED", "verification_type": "PDD"}))
    assert api.webmaster_verification("T", HOST)["method"] == "PDD"


def test_trailing_newline_is_not_accepted_in_code_or_host_id():
    api, _, _ = api_with((200, {"verification_state": "NONE", "verification_uin": UIN + "\n"}))
    with pytest.raises(ApiError) as e:
        api.webmaster_verification("T", HOST)
    assert e.value.code == "bad_response"
    api, rec, _ = api_with()
    with pytest.raises(ApiError) as e:
        api.webmaster_verification("T", HOST + "\n")
    assert e.value.code == "bad_host_id" and rec.calls == []
    assert wm.origin_of(HOST + "\n") is None
    with pytest.raises(ValueError):
        wm.instructions(UIN + "\n", "https://example.ru")


@pytest.mark.parametrize("status", [200, 201, 202])
def test_any_2xx_with_verification_body_is_success(status):
    api, _, _ = api_with((status, {"verification_state": "IN_PROGRESS", "verification_uin": UIN}))
    assert api.webmaster_start_verification("T", HOST, "DNS")["state"] == "IN_PROGRESS"


def test_dns_instruction_uses_host_name_without_port():
    got = wm.instructions(UIN, "https://example.ru:8443")
    assert "example.ru" in got["DNS"]["where"] and "8443" not in got["DNS"]["where"]


@pytest.mark.parametrize("where, wait", [("read", 1800), ("summary", 1800), ("get", 1800), ("read", None), ("read", 5)])
def test_429_on_the_button_holds_the_collector_too(web, db, gw, fake, where, wait):
    """Issue #782, Ж6: срок ожидания записан там же, где его читает сборщик; более поздний срок не сокращаем."""
    from datetime import UTC, datetime, timedelta

    from echo_api.models import WmSync

    verified_site(web, db, fake)
    fake.error[where] = ApiError("rate_limited", wait)
    started = datetime.now(UTC)
    r = web.post("/api/site/webmaster/check", headers=H)
    assert r.status_code == 429 if where == "get" else r.json()["read"] == "unknown"
    row = db.scalar(select(WmSync).execution_options(populate_existing=True))
    seconds = max(wait or 0, 60)
    assert timedelta(seconds=seconds) <= row.retry_after_at - started < timedelta(seconds=seconds + 60)
    assert row.host_id == HOST
    later = started + timedelta(hours=20)
    row.retry_after_at = later
    db.commit()
    reset_limit(db)
    web.post("/api/site/webmaster/check", headers=H)
    assert db.scalar(select(WmSync.retry_after_at)) == later


def test_429_before_the_site_is_added_writes_nothing(web, db, gw, fake):
    from echo_api.models import WmSync

    ready(web)
    fake.error["add"] = ApiError("rate_limited", 3600)
    assert web.post("/api/site/webmaster/add", headers=H).status_code == 429
    assert db.scalar(select(WmSync)) is None
