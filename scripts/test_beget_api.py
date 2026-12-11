"""Тесты scripts/beget_api.py на заглушках (сеть не нужна): python3 -I -m unittest discover -s scripts -p 'test_beget_api.py'"""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
from email.message import Message
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import beget_api as B  # noqa: E402

LOGIN = "echo_login_x7"
PW = "S3cr#t&pass=word+%"
TOKEN = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ0ZXN0In0.c2lnbmF0dXJlX3NlY3JldA"
ECHO_ID = "vps-echo-42"


class Resp:
    def __init__(self, status, body):
        self.status = status
        self._b = body if isinstance(body, bytes) else json.dumps(body).encode()

    def read(self, n=-1):
        return self._b

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def http_error(url, code, body=b"", location=None):
    h = Message()
    if location:
        h["Location"] = location
    return urllib.error.HTTPError(url, code, "err", h, io.BytesIO(body if isinstance(body, bytes) else json.dumps(body).encode()))


class FakeBeget:
    """Имитация обоих API. Записывает все запросы."""

    def __init__(self, hosting_ok=True, cloud_ok=True, echo_present=True, inner_error=None, challenge=False,
                 echo_password_in_error=False, hosting_fail_methods=()):
        self.reqs = []
        self.hosting_ok, self.cloud_ok, self.echo_present = hosting_ok, cloud_ok, echo_present
        self.inner_error, self.challenge = inner_error, challenge
        self.echo_password_in_error = echo_password_in_error
        self.hosting_fail_methods = set(hosting_fail_methods)
        self.challenged = False

    def open(self, req, timeout=None):
        url = req.full_url
        body = req.data.decode() if req.data else ""
        self.reqs.append({"method": req.get_method(), "url": url, "body": body, "headers": dict(req.header_items())})
        u = urllib.parse.urlsplit(url)
        if u.netloc == "cp.beget.com":
            if self.challenge and not self.challenged:
                self.challenged = True
                return Resp(200, b"<html><script>document.cookie='beget=begetok'+'; expires=1'; location.reload();</script></html>")
            f = dict(urllib.parse.parse_qsl(body))
            method = u.path[len("/api/"):]
            if not self.hosting_ok or f.get("passwd") != PW or f.get("login") != LOGIN:
                txt = "Username/password incorrect"
                if self.echo_password_in_error:
                    txt += f" for {f.get('login')} with {f.get('passwd')}"
                return Resp(200, {"status": "error", "error_text": txt, "error_code": "AUTH_ERROR"})
            if method in self.hosting_fail_methods or (self.inner_error and method == self.inner_error):
                return Resp(200, {"status": "success", "answer": {"status": "error", "errors": [
                    {"error_code": "METHOD_FAILED", "error_text": "Failed"}]}})
            result = {
                "user/getAccountInfo": {"user_balance": 12345.6, "plan_name": "secret-plan", "user_email": "x@y.z"},
                "domain/getList": [{"id": 1, "fqdn": "echo-ai.tech"}, {"id": 2, "fqdn": "other-project.ru"}],
                "domain/getSubdomainList": [{"fqdn": "app.echo-ai.tech"}, {"fqdn": "shop.other-project.ru"}],
                "dns/getData": {"fqdn": "echo-ai.tech", "records": {"A": [{"value": "159.194.252.11"}],
                                                                   "MX": [{"value": "mx1"}, {"value": "mx2"}], "TXT": []}},
            }.get(method, [{"id": 1}, {"id": 2}])
            return Resp(200, {"status": "success", "answer": {"status": "success", "result": result}})
        if u.netloc == "api.beget.com":
            if u.path == "/v1/auth":
                d = json.loads(body)
                if self.cloud_ok and d.get("password") == PW and d.get("login") == LOGIN:
                    return Resp(200, {"token": TOKEN})
                return Resp(200, {"error": "INCORRECT_CREDENTIALS"})
            if u.path == "/v1/auth/logout":
                return Resp(200, {})
            if req.headers.get("Authorization") != f"Bearer {TOKEN}":
                raise http_error(url, 401, {"error": "UNAUTHENTICATED"})
            if u.path == "/v1/vps/server/list":
                vps = [{"id": "other", "ip_address": "10.0.0.1", "status": "RUNNING"}]
                if self.echo_present:
                    vps.append({"id": ECHO_ID, "ip_address": "159.194.252.11", "status": "RUNNING", "region": "spb",
                                "hostname": "secret-host", "configuration": {"cpu_count": 4, "memory": 6144,
                                                                             "disk_size": 30720, "price_month": 999}})
                return Resp(200, {"vps": vps, "total_count": len(vps)})
            if u.path.startswith("/v1/vps/statistic/"):
                assert u.path.endswith("/" + ECHO_ID), u.path
                return Resp(200, {"cpu": {"points": [{"ts": 1, "value": 3.5}, {"ts": 2, "value": 7.25}]}})
            if u.path == "/v1/cloud":
                return Resp(200, {"service": [{"type": "S_3", "status": "RUNNING", "status_details": "_",
                                               "display_name": "backups-secret"}], "total_count": 1})
            return Resp(200, {"items": []})
        raise AssertionError(f"неожиданный адрес {url}")


def run_main(argv, fake, env=None):
    env = {"BEGET_API_LOGIN": LOGIN, "BEGET_API_PASSWORD": PW, **(env or {})}
    out = io.StringIO()
    keep = {k: os.environ.get(k) for k in B.SECRET_NAMES + ("GITHUB_ACTIONS",)}
    try:
        for k in keep:
            os.environ.pop(k, None)
        os.environ.update(env)
        B._SENSITIVE.clear()
        with contextlib.redirect_stdout(out):
            rc = B.main(argv, transport=B.Transport(opener=fake, sleep=lambda s: None), sleep=lambda s: None)
    finally:
        for k, v in keep.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    return rc, out.getvalue()


def assert_no_secrets(tc, text):
    for s in (PW, urllib.parse.quote_plus(PW), TOKEN, LOGIN, "secret-plan", "x@y.z", "12345.6", "secret-host",
              "other-project", "backups-secret", "999"):
        tc.assertNotIn(s, text)


class RegistryTests(unittest.TestCase):
    def test_read_ops_are_really_reads(self):
        for o in B.OPS:
            if o.cls != B.READ:
                continue
            if o.api == "cloud":
                self.assertTrue(o.call.startswith("GET "), o.name)
            else:
                self.assertRegex(o.call.split("/")[1], r"^(get|is)[A-Z]", o.name)

    def test_only_read_allowed(self):
        self.assertEqual(B.ALLOWED_CLASSES, frozenset({B.READ}))

    def test_base_url_check(self):
        for bad in ("http://cp.beget.com/api/", "https://beget.com.evil.org/", "https://evil.org/beget.com/",
                    "https://cp.beget.community/"):
            self.assertIsNone(B.BASE_RE.match(bad), bad)
        self.assertTrue(B.BASE_RE.match("https://cp.beget.com/api/"))


class ForbiddenTests(unittest.TestCase):
    def test_non_read_ops_never_touch_network(self):
        fake = FakeBeget()
        t = B.Transport(opener=fake, sleep=lambda s: None)
        j = B.Journal()
        r = B.Runner(B.HostingClient(LOGIN, PW, t), B.CloudClient(LOGIN, PW, t), j, sleep=lambda s: None)
        for o in B.OPS:
            if o.cls == B.READ:
                continue
            with self.assertRaises(B.Forbidden):
                r.run(o.name)
        self.assertEqual(fake.reqs, [])
        self.assertTrue(all(e["outcome"] == "forbidden" for e in j.entries))

    def test_cli_refuses_change_op(self):
        fake = FakeBeget()
        rc, out = run_main(["--action", "op", "--op", "cloud.vps_reboot"], fake)
        self.assertEqual(rc, 2)
        self.assertEqual(fake.reqs, [])
        rc, _ = run_main(["--action", "op", "--op", "nope"], fake)
        self.assertEqual(rc, 2)


class HostingTests(unittest.TestCase):
    def test_password_in_post_body_not_url(self):
        fake = FakeBeget()
        rc, out = run_main(["--action", "op", "--op", "hosting.domains"], fake)
        self.assertEqual(rc, 0)
        for rq in fake.reqs:
            self.assertEqual(rq["method"], "POST")
            self.assertNotIn(urllib.parse.quote_plus(PW), rq["url"])
            self.assertTrue(rq["url"].startswith("https://cp.beget.com/api/"))
        self.assertIn("доменов", out)
        self.assertIn("\"echo-ai.tech в аккаунте\": true", out)
        assert_no_secrets(self, out)

    def test_no_input_data_without_params_and_json_with_params(self):
        fake = FakeBeget()
        run_main(["--action", "op", "--op", "hosting.dns"], fake)
        body = dict(urllib.parse.parse_qsl(fake.reqs[-1]["body"]))
        self.assertEqual(json.loads(body["input_data"]), {"fqdn": "echo-ai.tech"})
        fake = FakeBeget()
        run_main(["--action", "op", "--op", "hosting.domains"], fake)
        self.assertNotIn("input_data", dict(urllib.parse.parse_qsl(fake.reqs[-1]["body"])))

    def test_inner_error_in_success_envelope(self):
        c = B.HostingClient(LOGIN, PW, B.Transport(opener=FakeBeget(inner_error="dns/getData"), sleep=lambda s: None))
        with self.assertRaises(B.BegetError) as cm:
            c.call("dns/getData", {"fqdn": "echo-ai.tech"})
        self.assertEqual(cm.exception.code, "METHOD_FAILED")

    def test_cookie_challenge(self):
        fake = FakeBeget(challenge=True)
        rc, out = run_main(["--action", "op", "--op", "hosting.domains"], fake)
        self.assertEqual(rc, 0)
        self.assertEqual(len(fake.reqs), 2)
        self.assertEqual(fake.reqs[1]["headers"].get("Cookie"), "beget=begetok")

    def test_auth_failure_skips_rest_and_scrubs(self):
        fake = FakeBeget(hosting_ok=False, echo_password_in_error=True)
        rc, out = run_main(["--action", "probe"], fake, env={"BEGET_CLOUD_PASSWORD": "wrong-cloud"})
        self.assertEqual(rc, 0)
        hosting_reqs = [r for r in fake.reqs if "cp.beget.com" in r["url"]]
        self.assertEqual(len(hosting_reqs), 2)  # два метода, дальше пропуск
        self.assertIn("Авторизация хостинга: AUTH_ERROR", out)
        self.assertIn("skipped", out)
        assert_no_secrets(self, out)
        self.assertNotIn("wrong-cloud", out)

    def test_partial_api_one_method_disabled(self):
        fake = FakeBeget(hosting_fail_methods={"user/getAccountInfo"})
        rc, out = run_main(["--action", "probe"], fake)
        self.assertIn("Авторизация хостинга: ok", out)
        self.assertGreater(len([r for r in fake.reqs if "cp.beget.com" in r["url"]]), 5)

    def test_redirect_not_followed(self):
        class Loop:
            reqs = []

            def open(self, req, timeout=None):
                self.reqs.append(req.full_url)
                raise http_error(req.full_url, 301, b"", location=req.full_url)
        t = B.Transport(opener=Loop(), sleep=lambda s: None)
        with self.assertRaises(B.BegetError) as cm:
            B.HostingClient(LOGIN, PW, t).call("domain/getList")
        self.assertEqual(cm.exception.code, "REDIRECT")
        self.assertIn("тот же адрес", str(cm.exception))
        self.assertEqual(len(Loop.reqs), 1)

    def test_real_opener_does_not_follow_redirects(self):
        h = B._NoRedirect()
        self.assertIsNone(h.redirect_request(None, None, 301, "x", {}, "https://evil.org/"))

    def test_retry_once_on_429(self):
        class Busy:
            n = 0

            def open(self, req, timeout=None):
                Busy.n += 1
                raise http_error(req.full_url, 429, {"error": "LIMIT"})
        t = B.Transport(opener=Busy(), sleep=lambda s: None)
        st, data, _ = t.request("POST", "https://cp.beget.com/api/domain/getList", b"x", {}, "x")
        self.assertEqual((st, Busy.n), (429, 2))


class CloudTests(unittest.TestCase):
    def test_full_probe_ok(self):
        fake = FakeBeget()
        with tempfile.TemporaryDirectory() as d:
            jpath, mdpath = os.path.join(d, "j.jsonl"), os.path.join(d, "s.md")
            rc, out = run_main(["--action", "probe", "--journal", jpath, "--summary-md", mdpath], fake)
            journal, md = Path(jpath).read_text(), Path(mdpath).read_text()
        self.assertEqual(rc, 0)
        self.assertIn("Авторизация облака: ok", out)
        self.assertIn("\"сервер Echo AI найден\": true", out)
        self.assertIn("RUNNING", out)
        self.assertIn("\"последняя точка\": {\"value\": 7.25, \"ts\": 2}", out)
        self.assertIn("S_3:RUNNING", out)
        for text in (out, journal, md):
            assert_no_secrets(self, text)
            self.assertNotIn(ECHO_ID, text)
        cloud = [r for r in fake.reqs if "api.beget.com" in r["url"]]
        posts = [urllib.parse.urlsplit(r["url"]).path for r in cloud if r["method"] != "GET"]
        self.assertEqual(posts, ["/v1/auth", "/v1/auth/logout"])
        self.assertEqual([json.loads(line)["op"] for line in journal.splitlines()][:3],
                         ["hosting.account", "cloud.auth", "hosting.domains"])
        self.assertIn("| Секрет | Состояние |", md)

    def test_add_mask_in_actions(self):
        fake = FakeBeget()
        rc, out = run_main(["--action", "op", "--op", "cloud.vps_list"], fake, env={"GITHUB_ACTIONS": "true"})
        self.assertIn(f"::add-mask::{TOKEN}", out)
        self.assertEqual(out.count(TOKEN), 1)  # только в команде маскирования

    def test_cloud_auth_failure_skips_cloud(self):
        fake = FakeBeget(cloud_ok=False)
        rc, out = run_main(["--action", "probe"], fake)
        self.assertIn("Авторизация облака: INCORRECT_CREDENTIALS", out)
        cloud = [r for r in fake.reqs if "api.beget.com" in r["url"]]
        self.assertEqual([urllib.parse.urlsplit(r["url"]).path for r in cloud], ["/v1/auth"])

    def test_cloud_password_separate_secret(self):
        fake = FakeBeget()
        rc, out = run_main(["--action", "op", "--op", "cloud.vps_list"], fake, env={"BEGET_CLOUD_PASSWORD": "other"})
        self.assertIn("Авторизация облака: INCORRECT_CREDENTIALS", out)
        self.assertIn("BEGET_CLOUD_PASSWORD задан", out)

    def test_echo_server_absent(self):
        fake = FakeBeget(echo_present=False)
        rc, out = run_main(["--action", "op", "--op", "cloud.stat_cpu"], fake)
        self.assertIn("ECHO_VPS_NOT_FOUND", out)
        self.assertFalse(any("/statistic/" in r["url"] for r in fake.reqs))

    def test_token_scrubbed_from_errors(self):
        self.assertNotIn(TOKEN, B.scrub(f"bad {TOKEN} here"))


class LeakTests(unittest.TestCase):
    """Б1, Б2 приемки PR 251: id сервера, ключи и тексты ответов Beget не попадают в публичный журнал."""

    def _probe(self, fake, *argv):
        with tempfile.TemporaryDirectory() as d:
            jpath, mdpath = os.path.join(d, "j.jsonl"), os.path.join(d, "s.md")
            rc, out = run_main((list(argv) or ["--action", "probe"]) + ["--journal", jpath, "--summary-md", mdpath], fake)
            return out + Path(jpath).read_text() + Path(mdpath).read_text()

    def test_b1_vps_id_not_in_errors(self):
        class StatFails(FakeBeget):
            def open(self, req, timeout=None):
                if "/v1/vps/statistic/" in req.full_url or "/history" in req.full_url:
                    self.reqs.append({"method": "GET", "url": req.full_url, "body": "", "headers": {}})
                    raise http_error(req.full_url, 404, {"error": f"server {ECHO_ID} not found"})
                return super().open(req, timeout)
        text = self._probe(StatFails())
        self.assertIn("HTTP_404", text)
        self.assertNotIn(ECHO_ID, text)
        self.assertNotIn("not found", text)

    def test_b1_network_error_label_has_no_path(self):
        class Down(FakeBeget):
            def open(self, req, timeout=None):
                if "/v1/vps/statistic/" in req.full_url:
                    raise urllib.error.URLError(OSError("reset"))
                return super().open(req, timeout)
        text = self._probe(Down())
        self.assertIn("NETWORK", text)
        self.assertNotIn(ECHO_ID, text)

    def test_b2_unknown_shape_prints_no_keys(self):
        class DictSites(FakeBeget):
            def open(self, req, timeout=None):
                if req.full_url.endswith("/site/getList") or req.full_url.endswith("/v1/cloud/s3/quota"):
                    self.reqs.append({"method": req.get_method(), "url": req.full_url, "body": "", "headers": {}})
                    result = {"client-secret-shop.ru": {"id": 1}, "other-client.com": {"id": 2}}
                    if "cp.beget.com" in req.full_url:
                        return Resp(200, {"status": "success", "answer": {"status": "success", "result": result}})
                    return Resp(200, result)
                return super().open(req, timeout)
        text = self._probe(DictSites())
        for leak in ("client-secret-shop", "other-client", "user_balance", "plan_name", "user_email"):
            self.assertNotIn(leak, text)
        self.assertIn("\"ключей\": 2", text)

    def test_b2_error_texts_not_printed(self):
        class Wordy(FakeBeget):
            def open(self, req, timeout=None):
                if req.full_url.endswith("/cron/getList"):
                    return Resp(200, {"status": "success", "answer": {"status": "error", "errors": [
                        {"error_code": "METHOD_FAILED", "error_text": "client-secret-shop.ru debt 5000 RUB"}]}})
                if req.full_url.endswith("/ftp/getList"):
                    return Resp(200, {"status": "error", "error_code": "weird code client-secret-shop.ru",
                                      "error_text": "client-secret-shop.ru"})
                if req.full_url.endswith("/v1/vps/snapshot"):
                    raise http_error(req.full_url, 500, {"error": {"domain": "client-secret-shop.ru"}})
                return super().open(req, timeout)
        text = self._probe(Wordy())
        self.assertNotIn("client-secret-shop", text)
        self.assertNotIn("5000", text)
        self.assertIn("METHOD_FAILED", text)
        self.assertIn("UNRECOGNIZED", text)
        self.assertIn("HTTP_500", text)

    def test_b2_cloud_auth_error_object(self):
        class OddAuth(FakeBeget):
            def open(self, req, timeout=None):
                if req.full_url.endswith("/v1/auth"):
                    return Resp(200, {"error": {"msg": "client-secret-shop.ru"}})
                return super().open(req, timeout)
        text = self._probe(OddAuth())
        self.assertNotIn("client-secret-shop", text)
        self.assertIn("Авторизация облака: UNRECOGNIZED", text)

    def test_multiline_secret_masked_per_line(self):
        out = io.StringIO()
        os.environ["GITHUB_ACTIONS"] = "true"
        try:
            with contextlib.redirect_stdout(out):
                B.remember_sensitive("line-one\nline-two")
        finally:
            os.environ.pop("GITHUB_ACTIONS", None)
            B._SENSITIVE.clear()
        self.assertIn("::add-mask::line-one\n", out.getvalue())
        self.assertIn("::add-mask::line-two\n", out.getvalue())


class LeakTests3(unittest.TestCase):
    """Б3 приемки PR 251: status_details и поля сервера с данными, коды из одних цифр."""

    def test_b3_cloud_and_vps_values(self):
        class Odd(FakeBeget):
            def open(self, req, timeout=None):
                if req.full_url.endswith("/v1/cloud"):
                    self.reqs.append({"method": "GET", "url": req.full_url, "body": "", "headers": {}})
                    return Resp(200, {"service": [
                        {"type": "S_3", "status": "SUSPENDED", "status_details": "client-secret-shop.ru +79991234567"},
                        {"type": "client-secret-shop.ru", "status": "79991234567"},
                        {"type": "S_3", "status": "SUSPENDED", "status_details": "SUSPENDED_INSUFFICIENT_FUNDS"}]})
                if req.full_url.endswith("/v1/vps/server/list"):
                    self.reqs.append({"method": "GET", "url": req.full_url, "body": "", "headers": {}})
                    return Resp(200, {"vps": [{"id": ECHO_ID, "ip_address": "159.194.252.11",
                                               "status": "client-secret-shop.ru", "region": "+7 999 123-45-67",
                                               "disk_used": "client-secret-shop.ru", "disk_left": "12.5 GB",
                                               "rescue_mode": "79991234567",
                                               "configuration": {"cpu_count": "79991234567", "memory": 6144}}]})
                return super().open(req, timeout)
        with tempfile.TemporaryDirectory() as d:
            j, m = os.path.join(d, "j"), os.path.join(d, "m")
            rc, out = run_main(["--action", "probe", "--journal", j, "--summary-md", m], Odd())
            text = out + Path(j).read_text() + Path(m).read_text()
        for leak in ("client-secret-shop", "79991234567", "999 123", ECHO_ID):
            self.assertNotIn(leak, text)
        self.assertIn("S_3:SUSPENDED:SUSPENDED_INSUFFICIENT_FUNDS", text)
        self.assertIn("12.5 GB", text)
        self.assertIn("скрыто", text)

    def test_b3_digit_only_codes_rejected(self):
        self.assertEqual(B.safe_code("79991234567"), "UNRECOGNIZED")
        self.assertEqual(B.safe_code(404), "UNRECOGNIZED")
        self.assertEqual(B.safe_code("_X"), "UNRECOGNIZED")
        self.assertEqual(B.safe_code("METHOD_FAILED"), "METHOD_FAILED")
        self.assertEqual(B.safe_code("HTTP_404"), "HTTP_404")

        class NumErr(FakeBeget):
            def open(self, req, timeout=None):
                if req.full_url.endswith("/cron/getList"):
                    return Resp(200, {"status": "success", "answer": {"status": "error", "errors": [
                        {"error_code": "79991234567", "error_text": "x"}]}})
                return super().open(req, timeout)
        rc, out = run_main(["--action", "probe"], NumErr())
        self.assertNotIn("79991234567", out)


class AltLoginTests(unittest.TestCase):
    """Логины BEGET_API_LOGIN и BEGET_LOGIN различаются: одна запасная попытка с BEGET_LOGIN в каждом API."""

    def test_alt_login_used_when_main_wrong(self):
        fake = FakeBeget()
        rc, out = run_main(["--action", "probe"], fake, env={"BEGET_API_LOGIN": "wrong-login", "BEGET_LOGIN": LOGIN})
        self.assertIn("различаются", out)
        self.assertIn("Авторизация хостинга: ok (логин BEGET_LOGIN)", out)
        self.assertIn("Авторизация облака: ok (логин BEGET_LOGIN)", out)
        self.assertIn("сервер Echo AI найден", out)
        self.assertNotIn("wrong-login", out)
        assert_no_secrets(self, out)
        auths = [r for r in fake.reqs if r["url"].endswith("/v1/auth")]
        self.assertEqual(len(auths), 2)

    def test_no_alt_attempt_when_same_or_absent(self):
        fake = FakeBeget(hosting_ok=False, cloud_ok=False)
        rc, out = run_main(["--action", "probe"], fake, env={"BEGET_LOGIN": LOGIN})
        self.assertIn("совпадают", out)
        self.assertEqual(len([r for r in fake.reqs if "cp.beget.com" in r["url"]]), 2)
        self.assertEqual(len([r for r in fake.reqs if r["url"].endswith("/v1/auth")]), 1)

    def test_single_op_retries_same_op(self):
        fake = FakeBeget()
        rc, out = run_main(["--action", "op", "--op", "hosting.dns"], fake,
                           env={"BEGET_API_LOGIN": "wrong-login", "BEGET_LOGIN": LOGIN})
        methods = [urllib.parse.urlsplit(r["url"]).path for r in fake.reqs]
        self.assertEqual(methods, ["/api/dns/getData", "/api/dns/getData"])
        self.assertIn("Авторизация хостинга: ok (логин BEGET_LOGIN)", out)
        self.assertRegex(out, r"hosting\.dns +ok")

    def test_at_most_two_failed_hosting_logins(self):
        for env in ({"BEGET_API_LOGIN": "wrong-1", "BEGET_LOGIN": "wrong-2"}, {"BEGET_API_LOGIN": "wrong-1"}):
            fake = FakeBeget()
            rc, out = run_main(["--action", "probe"], fake, env=env)
            self.assertEqual(len([r for r in fake.reqs if "cp.beget.com" in r["url"]]), 2, env)
            self.assertIn("Авторизация хостинга: AUTH_ERROR", out)

    def test_disabled_method_then_next_method(self):
        fake = FakeBeget(hosting_fail_methods={"user/getAccountInfo"})
        rc, out = run_main(["--action", "probe"], fake, env={"BEGET_LOGIN": "other-login"})
        hosting = [urllib.parse.urlsplit(r["url"]).path for r in fake.reqs if "cp.beget.com" in r["url"]]
        self.assertEqual(hosting[:2], ["/api/user/getAccountInfo", "/api/domain/getList"])
        self.assertIn("Авторизация хостинга: ok", out)
        self.assertEqual(hosting.count("/api/user/getAccountInfo"), 1)

    def test_no_second_cloud_attempt_on_2fa(self):
        class TwoFA(FakeBeget):
            def open(self, req, timeout=None):
                if req.full_url.endswith("/v1/auth"):
                    self.reqs.append({"method": "POST", "url": req.full_url, "body": "", "headers": {}})
                    return Resp(200, {"error": "CODE_REQUIRED_SMS"})
                return super().open(req, timeout)
        fake = TwoFA()
        rc, out = run_main(["--action", "probe"], fake, env={"BEGET_API_LOGIN": "wrong-login", "BEGET_LOGIN": LOGIN})
        self.assertIn("Авторизация облака: CODE_REQUIRED_SMS", out)
        self.assertEqual(len([r for r in fake.reqs if r["url"].endswith("/v1/auth")]), 1)


class SecretsTests(unittest.TestCase):
    def test_missing_secrets(self):
        fake = FakeBeget()
        rc, out = run_main(["--action", "probe"], fake, env={"BEGET_API_LOGIN": "", "BEGET_API_PASSWORD": ""})
        self.assertEqual(rc, 1)
        self.assertEqual(fake.reqs, [])
        self.assertIn("BEGET_API_PASSWORD не задан", out)

    def test_legacy_login_name(self):
        fake = FakeBeget()
        rc, out = run_main(["--action", "op", "--op", "hosting.domains"], fake,
                           env={"BEGET_API_LOGIN": "", "BEGET_LOGIN": LOGIN})
        self.assertEqual(rc, 0)
        self.assertIn("BEGET_LOGIN задан", out)


if __name__ == "__main__":
    unittest.main()
