"""Тесты учета цены пилота (A-COST-01): корректор, все попытки, неизвестный usage = «нет данных»."""
import http.server, io, json, os, sys, tempfile, threading, unittest
from unittest import mock

os.environ.setdefault("AI_KEY", "test-key")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run_pilot as rp

PRICE = {"in": 1.0, "out": 2.0}
TITLE = "Заходы ChatGPT на сайт: как отличить робота от человека"


class Resp(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *a): return False


def resp(content, usage="default"):
    body = {"choices": [{"message": {"content": content}}]}
    if usage == "default": body["usage"] = {"prompt_tokens": 1000, "completion_tokens": 500}
    elif usage is not None: body["usage"] = usage
    return Resp(json.dumps(body).encode())


class Helpers(unittest.TestCase):
    def test_usage_missing_is_none_not_zero(self):
        self.assertIsNone(rp.usage_of({"choices": []}))
        self.assertIsNone(rp.usage_of({"usage": {"completion_tokens": 5}}))  # нет входа: ноль не подставляем
        self.assertIsNone(rp.usage_of({"usage": {"prompt_tokens": None, "completion_tokens": 5}}))
        self.assertEqual(rp.usage_of({"usage": {"prompt_tokens": 0, "completion_tokens": 5}})["prompt_tokens"], 0)

    def test_stage_cost(self):
        u = {"prompt_tokens": 1000, "completion_tokens": 500}
        self.assertEqual(rp.stage_cost(u, PRICE, "per_token"), 2000.0)
        self.assertAlmostEqual(rp.stage_cost(u, PRICE, "per_1m"), 0.002)
        self.assertIsNone(rp.stage_cost(None, PRICE, "per_1m"))
        self.assertIsNone(rp.stage_cost(u, PRICE, ""))
        self.assertIsNone(rp.stage_cost(u, {"in": None, "out": 2.0}, "per_1m"))

    def test_sum_known(self):
        self.assertEqual(rp.sum_known([1.0, 2.0]), 3.0)
        self.assertIsNone(rp.sum_known([1.0, None]))
        self.assertIsNone(rp.sum_known([]))


class Scenario(unittest.TestCase):
    """Сценарий карточки: автор + корректор, брак и повтор; цена принятой включает все этапы и попытки."""

    def run_main(self, responses, judge="judge-1", unit="per_1m"):
        models = {"data": [
            {"id": "google/gemini-3-flash", "pricing": {"prompt": 1.0, "completion": 2.0}},
            {"id": "judge-1", "pricing": {"prompt": 10.0, "completion": 20.0}}]}
        seq = iter([Resp(json.dumps(models).encode())] + responses)
        out = tempfile.mkdtemp()
        env = {"PILOT_OUT": out, "JUDGE_MODEL": judge, "PRICE_UNIT": unit, "ONLY_FAMILY": "gemini-flash"}
        rp.ATTEMPTS.clear(); rp.REQUESTS = 0
        with mock.patch.object(rp, "OUT", out), mock.patch.dict(os.environ, env), \
             mock.patch.object(rp, "MAX_REQUESTS", 20), mock.patch("urllib.request.urlopen", lambda *a, **k: next(seq)), \
             mock.patch("time.sleep"), mock.patch("builtins.print"):
            rp.main()
        return json.load(open(f"{out}/results.json", encoding="utf-8")), json.load(open(f"{out}/attempts.json", encoding="utf-8")), open(f"{out}/report.md", encoding="utf-8").read()

    def test_judge_cost_included_and_logged(self):
        text = "# " + TITLE + "\n\nТекст."
        ok = '{"errors": []}'
        res, att, _ = self.run_main([x for _ in range(3) for x in (resp(text), resp(ok))])
        r = res["results"][0]
        self.assertAlmostEqual(r["cost_author"], (1000 * 1.0 + 500 * 2.0) / 1e6)
        self.assertAlmostEqual(r["cost_judge"], (1000 * 10.0 + 500 * 20.0) / 1e6)
        self.assertAlmostEqual(r["cost"], r["cost_author"] + r["cost_judge"])
        self.assertEqual([a["stage"] for a in att], ["author", "judge"] * 3)
        self.assertEqual(att[1]["model"], "judge-1")

    def test_unknown_usage_gives_no_data(self):
        text = "# " + TITLE + "\n\nТекст."
        res, _, report = self.run_main([x for _ in range(3) for x in (resp(text, usage=None), resp('{"errors": []}'))])
        r = res["results"][0]
        self.assertIsNone(r["cost_author"]); self.assertIsNone(r["cost"])
        self.assertIsNone(r["completion_tokens"]); self.assertFalse(r["usage_confirmed"])
        self.assertGreater(r["completion_tokens_estimate"], 0)
        self.assertIn("нет данных", report.splitlines()[-1])
        self.assertNotIn("0.0000", report)

    def test_no_unit_gives_no_data(self):
        text = "# " + TITLE + "\n\nТекст."
        res, _, _ = self.run_main([x for _ in range(3) for x in (resp(text), resp('{"errors": []}'))], unit="")
        self.assertIsNone(res["results"][0]["cost"])

    def test_rejected_article_cost_stays_in_total(self):
        bad = "# " + TITLE + "\n\nЭто уникальный текст."  # запретное слово
        res, _, report = self.run_main([x for _ in range(3) for x in (resp(bad), resp('{"errors": []}'))])
        r = res["results"][0]
        self.assertFalse(r["accepted"])
        self.assertTrue(any("уникальный" in x for x in r["reject_reasons"]))
        self.assertIn("нет принятых", report)  # цена брака не исчезает, но делить не на что

    def test_failed_attempt_logged_and_cost_unknown(self):
        import urllib.error
        text = "# " + TITLE + "\n\nТекст."
        err = urllib.error.HTTPError("u", 503, "x", {}, io.BytesIO(b"busy"))
        seq = [err, resp(text), resp('{"errors": []}')] + [x for _ in range(2) for x in (resp(text), resp('{"errors": []}'))]
        models = {"data": [{"id": "google/gemini-3-flash", "pricing": {"prompt": 1.0, "completion": 2.0}}, {"id": "judge-1", "pricing": {"prompt": 1.0, "completion": 2.0}}]}
        it = iter([Resp(json.dumps(models).encode())] + seq)
        def fake(*a, **k):
            v = next(it)
            if isinstance(v, Exception): raise v
            return v
        out = tempfile.mkdtemp()
        rp.ATTEMPTS.clear(); rp.REQUESTS = 0
        with mock.patch.object(rp, "OUT", out), mock.patch.dict(os.environ, {"JUDGE_MODEL": "judge-1", "PRICE_UNIT": "per_1m", "ONLY_FAMILY": "gemini-flash"}), \
             mock.patch.object(rp, "MAX_REQUESTS", 20), mock.patch("urllib.request.urlopen", fake), mock.patch("time.sleep"), mock.patch("builtins.print"):
            rp.main()
        res = json.load(open(f"{out}/results.json", encoding="utf-8"))["results"][0]
        self.assertEqual(res["attempts"], 3); self.assertEqual(res["attempts_without_usage"], 1)
        self.assertIsNone(res["cost"])  # попытка без usage: фактическая цена неизвестна


class Interrupted(unittest.TestCase):
    """Прерванный запуск не теряет журнал: брак и обрывы тоже стоят денег."""

    def run_entry(self, responses, max_requests="20"):
        import runpy
        models = {"data": [{"id": "google/gemini-3-flash", "pricing": {"prompt": 1.0, "completion": 2.0}}]}
        it = iter([Resp(json.dumps(models).encode())] + responses)
        out = tempfile.mkdtemp()
        env = {"PILOT_OUT": out, "MAX_REQUESTS": max_requests, "AI_KEY": "k", "JUDGE_MODEL": "", "ONLY_FAMILY": "gemini-flash"}
        with mock.patch.dict(os.environ, env), mock.patch("urllib.request.urlopen", lambda *a, **k: next(it)), \
             mock.patch("time.sleep"), mock.patch("builtins.print"):
            try:
                runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "run_pilot.py"), run_name="__main__")
            except BaseException as e:
                self.exc = e
        with open(f"{out}/attempts.json", encoding="utf-8") as f:
            return json.load(f)

    def test_request_limit_keeps_journal(self):
        text = "# " + TITLE + "\n\nТекст."
        att = self.run_entry([resp(text), resp(text)], max_requests="2")
        self.assertIsInstance(self.exc, SystemExit)
        self.assertEqual(len(att), 2)
        self.assertTrue(all(a["usage"] for a in att))

    def test_response_without_choices_keeps_journal(self):
        att = self.run_entry([resp("ok"), Resp(b'{"usage": {"prompt_tokens": 5, "completion_tokens": 5}}')])
        self.assertIsInstance(self.exc, KeyError)
        self.assertEqual(len(att), 2)


class _Hits(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def do_GET(self):
        self.server.seen.append(self.headers.get("Authorization"))
        if self.server.redirect_to:
            self.send_response(302)
            self.send_header("Location", self.server.redirect_to + self.path)
            self.end_headers()
        else:
            body = b'{"data": []}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    do_POST = do_GET


class Redirect(unittest.TestCase):
    """Ключ не уходит по переадресации на другой адрес; 3xx = ошибка без повтора."""

    def serve(self, redirect_to=None):
        srv = http.server.HTTPServer(("127.0.0.1", 0), _Hits)
        srv.seen, srv.redirect_to = [], redirect_to
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        self.addCleanup(srv.server_close)
        return srv, f"http://127.0.0.1:{srv.server_address[1]}"

    def test_redirect_refused_and_key_not_forwarded(self):
        trap, trap_url = self.serve()
        router, router_url = self.serve(redirect_to=trap_url)
        with mock.patch.object(rp, "BASE", router_url), mock.patch.object(rp, "KEY", "sk-secret-redirect"), \
             mock.patch.object(rp, "OUT", tempfile.mkdtemp()), mock.patch("time.sleep") as slp:
            with self.assertRaises(SystemExit) as e:
                rp.call("/models")
        self.assertIn("302", str(e.exception))
        self.assertEqual(len(router.seen), 1)  # 3xx не повторяется
        slp.assert_not_called()
        self.assertEqual(trap.seen, [])  # на второй сервер не пришло ничего, тем более ключа

    def test_direct_answer_works(self):
        srv, url = self.serve()
        with mock.patch.object(rp, "BASE", url), mock.patch.object(rp, "KEY", "k"):
            self.assertEqual(rp.call("/models"), {"data": []})
        self.assertEqual(srv.seen, ["Bearer k"])


if __name__ == "__main__":
    unittest.main()
