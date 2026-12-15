"""Генерация статей по плану тем (Issue #320): без сети и ключей, роутер подменяется."""
import datetime as dt
import hashlib
import http.server as httpserver
from http.client import IncompleteRead, RemoteDisconnected
import io
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import check_articles as ca
import generate_articles as ga

TODAY = dt.date(2026, 12, 15)
BRIEF = "# Бриф\n\nКомпания делает кухни на заказ. Срок изготовления 21 день.\n"
CARD = "обучение\tтаблица размеров кухонных модулей и порядок замера\tновая\tнет\tнет данных\tнет"
TITLE = "Кухня на заказ: размеры модулей и порядок замера"  # 49 знаков, добиваем до 50+
TITLE = TITLE + " шаг"
ANSWER = (f"# {TITLE}\nОписание: Таблица размеров модулей и порядок замера кухни перед заказом.\n\n"
          "Вводный абзац о том, как подготовиться к замеру кухни на заказ.\n\n## Размеры модулей\n\n"
          "| Модуль | Ширина |\n|---|---|\n| Нижний | по проекту |\n\n## Порядок замера\n\n"
          "- Измерить стены.\n- Отметить трубы.\n\n## Вывод\n\nСрок изготовления 21 день, ёлка не нужна.\n")


def models():
    return {"data": [{"id": "google/gemini-3.7-flash", "pricing": {"prompt": 1, "completion": 2}},
                     {"id": "google/gemini-3.8-flash", "pricing": {"prompt": 0.3, "completion": 2.5}},
                     {"id": "google/gemini-3.8-flash-lite"}, {"id": "anthropic/claude-sonnet-5.5"}]}


def fake(answers):
    """Транспорт: /models и по очереди ответы (dict или исключение) на /chat/completions."""
    calls = []

    def send(method, path, payload):
        calls.append((method, path, payload))
        if path == "/models":
            return models()
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a
    return send, calls


def ok(text=ANSWER, usage=True):
    r = {"choices": [{"message": {"content": text}, "finish_reason": "stop"}]}
    if usage:
        r["usage"] = {"prompt_tokens": 1000, "completion_tokens": 2000}
    return r


def http(code):
    return urllib.error.HTTPError("https://x", code, "err", {}, io.BytesIO(b"secret-in-body"))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)
        self.cdir = self.repo / "content" / "c-1a2b3c4d"
        self.cdir.mkdir(parents=True)
        (self.cdir / "brief-public.md").write_text(BRIEF, encoding="utf-8")
        self.plan(["kuhnya-na-zakaz-razmery\tкухня на заказ размеры\t" + CARD])
        self.out = self.repo / "out"

    def tearDown(self):
        self.tmp.cleanup()

    def plan(self, rows):
        (self.cdir / "plan.tsv").write_text("# slug\tquery\n" + "\n".join(rows) + "\n", encoding="utf-8")

    def run_gen(self, answers, max_articles=1, unit="per_1m", max_requests=None, **kw):
        send, calls = fake(answers)
        cap = max_articles * ga.REQUESTS_PER_ARTICLE if max_requests is None else max_requests
        router = ga.Router(key="sk-test-key", max_requests=cap, transport=send,
                           sleep=lambda s: None)
        res = ga.run(self.repo, "c-1a2b3c4d", max_articles, kw.pop("model", ""), None, self.out, router,
                     today=TODAY, price_unit=unit, **kw)
        return res, router, calls


class Generate(Base):
    def test_writes_article_with_card_and_passes_checks(self):
        res, router, calls = self.run_gen([ok()])
        self.assertEqual(res["model"], "google/gemini-3.8-flash")  # новейшая Flash без lite
        self.assertEqual(len(res["articles"]), 1)
        a = res["articles"][0]
        self.assertEqual(a["file"], "content/c-1a2b3c4d/2026-12/01-kuhnya-na-zakaz-razmery.md")
        self.assertEqual(a["date"], "2026-12-22")  # через 7 дней
        text = (self.repo / a["file"]).read_text(encoding="utf-8")
        meta, body = ca.parse_front_matter(text)
        self.assertEqual(meta["brief_sha"], hashlib.sha256(BRIEF.encode()).hexdigest()[:12])
        self.assertEqual(meta["status"], "published")
        self.assertEqual(meta["primary_query"], "кухня на заказ размеры")
        self.assertNotIn("ё", text)
        self.assertNotRegex(body, r"(?m)^#\s")
        errors = [f for f in res["findings"] if f["level"] == "error"]
        self.assertEqual(errors, [], errors)
        # цена: (1000*0.3 + 2000*2.5)/1e6
        self.assertAlmostEqual(a["cost"], 0.0053)
        self.assertEqual(len(router.attempts), 1)
        sent = json.dumps(calls[-1][2], ensure_ascii=False)
        self.assertIn("Срок изготовления 21 день", sent)  # бриф уходит в модель
        self.assertNotIn("sk-test-key", sent)

    def test_skips_existing_slug_and_idea_rows(self):
        month = self.cdir / "2026-12"
        month.mkdir()
        (month / "03-kuhnya-na-zakaz-razmery.md").write_text("---\ntitle: x\ndate: 2026-12-20\n---\nтекст\n", encoding="utf-8")
        self.plan(["kuhnya-na-zakaz-razmery\tкухня на заказ размеры\t" + CARD, "ideya\tпросто идея"])
        res, router, calls = self.run_gen([])
        self.assertEqual(res["articles"], [])
        self.assertEqual(calls, [])  # модель и /models не вызывались
        self.assertTrue(any("без карточки" in n for n in res["notes"]))

    def test_ymyl_topic_without_specialist_is_skipped_before_model(self):
        self.plan(["med\tлечение зубов\t" + CARD[:-len("нет")] + "медицина"])
        res, router, calls = self.run_gen([])
        self.assertEqual(res["articles"], [])
        self.assertEqual(calls, [])  # модель и /models не вызывались
        self.assertTrue(any("med: ymyl «медицина»" in n and "Специалист" in n for n in res["notes"]), res["notes"])
        self.assertIn("тема пропущена до вызова модели", ga.report(res))

    def test_ymyl_topic_with_specialist_is_written(self):
        (self.cdir / "brief-public.md").write_text(BRIEF + "\n- Специалист: практикующий врач\n", encoding="utf-8")
        self.plan(["kuhnya-na-zakaz-razmery\tкухня на заказ размеры\t" + CARD[:-len("нет")] + "медицина"])
        res, _, _ = self.run_gen([ok()])
        self.assertEqual(len(res["articles"]), 1)

    def test_placeholder_role_does_not_unlock_and_skipped_topic_keeps_quota(self):
        (self.cdir / "brief-public.md").write_text(BRIEF + "\nСпециалист: <роль>\n", encoding="utf-8")
        self.plan(["med\tлечение зубов\t" + CARD[:-len("нет")] + "медицина",
                   "kuhnya-na-zakaz-razmery\tкухня на заказ размеры\t" + CARD])
        res, _, calls = self.run_gen([ok()])
        self.assertEqual([a["slug"] for a in res["articles"]], ["kuhnya-na-zakaz-razmery"])  # квота не потрачена на пропуск
        self.assertTrue(any(n.startswith("med:") for n in res["notes"]))

    def test_numbering_and_per_day_limit(self):
        month = self.cdir / "2026-12"
        month.mkdir()
        for i, d in ((4, "2026-12-22"), (5, "2026-12-22")):
            (month / f"0{i}-old-{i}.md").write_text(f"---\ndate: {d}\n---\nтекст\n", encoding="utf-8")
        res, _, _ = self.run_gen([ok()])
        a = res["articles"][0]
        self.assertEqual(a["date"], "2026-12-23")  # 22-го уже две статьи
        self.assertTrue(a["file"].endswith("/06-kuhnya-na-zakaz-razmery.md"))

    def test_bad_plan_stops_before_model(self):
        self.plan(["Bad Slug\tзапрос\tпокупка\tнет\tновая\tнет\tмного\tнет"])
        with self.assertRaises(ga.GenError) as e:
            self.run_gen([ok()])
        self.assertIn("модель не вызывалась", str(e.exception))
        self.assertIn("asset", str(e.exception))
        self.assertIn("demand", str(e.exception))

    def test_plan_date_before_start_stops_before_model(self):
        for d in ("2026-12-15", "2026-12-16", "2026-12-21"):  # сегодня, завтра, накануне --start (через 7 дней)
            self.plan(["kuhnya-na-zakaz-razmery\tкухня на заказ размеры\t" + CARD + "\t" + d])
            with self.assertRaises(ga.GenError) as e:
                self.run_gen([ok()])
            self.assertIn("не успеет", str(e.exception))
        self.plan(["kuhnya-na-zakaz-razmery\tкухня на заказ размеры\t" + CARD + "\t2026-12-22"])
        res, _, _ = self.run_gen([ok()])
        self.assertEqual(res["articles"][0]["date"], "2026-12-22")

    def test_plan_date_respects_per_day_limit(self):
        d = "2026-12-25"
        self.plan([f"tema-{i}\tзапрос номер {i}\t" + CARD + "\t" + d for i in range(3)])
        with self.assertRaises(ga.GenError) as e:
            self.run_gen([ok(), ok(), ok()], max_articles=3)
        self.assertIn("предел в день", str(e.exception))
        self.assertEqual(list(self.cdir.rglob("*.md")), [p for p in self.cdir.rglob("*.md") if p.name == "brief-public.md"])

    def test_no_brief_no_article(self):
        (self.cdir / "brief-public.md").unlink()
        with self.assertRaises(ga.GenError) as e:
            self.run_gen([ok()])
        self.assertIn("без фактов", str(e.exception))

    def test_bad_client_name(self):
        send, _ = fake([])
        router = ga.Router(key="k", max_requests=2, transport=send)
        for bad in ("../x", "C-1", "", "a/b"):
            with self.assertRaises(ga.GenError):
                ga.run(self.repo, bad, 1, "", None, self.out, router, today=TODAY)

    def test_answer_without_format_is_not_written(self):
        res, router, _ = self.run_gen([ok("Просто текст без заголовка " * 20)])
        self.assertEqual(res["articles"], [])
        self.assertEqual(len(res["failed"]), 1)
        self.assertIsNotNone(res["failed"][0]["cost"])  # брак тоже стоит денег
        self.assertFalse((self.cdir / "2026-12").exists() and any((self.cdir / "2026-12").iterdir()))

    def test_fenced_answer_and_h1_in_body(self):
        res, _, _ = self.run_gen([ok("```markdown\n" + ANSWER + "\n# Лишний заголовок\n```")])
        body = (self.repo / res["articles"][0]["file"]).read_text(encoding="utf-8")
        self.assertIn("## Лишний заголовок", body)
        self.assertNotIn("```", body)

    def test_retry_on_429_counts_both_attempts(self):
        res, router, _ = self.run_gen([http(429), ok()])
        self.assertEqual(len(res["articles"]), 1)
        self.assertEqual([a["outcome"] for a in router.attempts], ["http_429", "ok"])
        self.assertEqual(res["articles"][0]["attempts"], 2)
        self.assertIsNone(res["articles"][0]["cost"])  # у попытки 429 нет usage: цена «нет данных», не частичная

    def test_server_error_twice_fails_topic(self):
        res, router, _ = self.run_gen([http(500), http(500), ok()])
        self.assertEqual(router.requests, 2)
        self.assertEqual(res["articles"], [])
        self.assertIn("HTTP 500", res["failed"][0]["reason"])

    def test_ceiling_stops_run(self):
        self.plan([f"tema-{i}\tзапрос номер {i}\t" + CARD for i in range(3)])
        res, router, _ = self.run_gen([http(500), ok(), ok()], max_articles=3, max_requests=1)
        self.assertEqual(router.requests, 1)
        self.assertEqual(res["articles"], [])
        self.assertEqual(len(res["failed"]), 1)  # после потолка следующие темы не пробуются
        self.assertIn("потолок", res["failed"][0]["reason"])

    def test_unknown_unit_means_no_data(self):
        res, _, _ = self.run_gen([ok()], unit="")
        self.assertIsNone(res["articles"][0]["cost"])
        self.assertIn("нет данных", ga.report(res))

    def test_explicit_model_only_gemini_flash(self):
        with self.assertRaises(ga.GenError):
            self.run_gen([ok()], model="google/gemini-9.9-flash")  # нет в /v1/models
        for other in ("anthropic/claude-sonnet-5.5", "google/gemini-3.8-flash-lite"):
            with self.assertRaises(ga.GenError) as e:
                self.run_gen([ok()], model=other)  # другая модель: цена и качество не согласованы (Д3)
            self.assertIn("Gemini Flash", str(e.exception))
        res, _, _ = self.run_gen([ok()], model="google/gemini-3.7-flash")
        self.assertEqual(res["model"], "google/gemini-3.7-flash")

    def test_does_not_overwrite(self):
        month = self.cdir / "2026-12"
        month.mkdir()
        (month / "01-other.md").write_text("---\ndate: 2026-12-01\n---\nтекст\n", encoding="utf-8")
        res, _, _ = self.run_gen([ok()])
        self.assertTrue(res["articles"][0]["file"].endswith("/02-kuhnya-na-zakaz-razmery.md"))
        self.assertIn("2026-12-01", (month / "01-other.md").read_text(encoding="utf-8"))


class Hardening(Base):
    """Замечания приемки «сломай» PR 461 (Д1-Д4, З1-З8) и выжившие мутации."""

    def test_truncated_answer_is_not_written(self):
        for reason in ("length", "content_filter", None):
            r = ok()
            r["choices"][0]["finish_reason"] = reason
            res, router, _ = self.run_gen([r])
            self.assertEqual(res["articles"], [], reason)
            self.assertIn("не завершен", res["failed"][0]["reason"])
            self.assertEqual(router.attempts[0]["outcome"], "ok")  # попытка оплачена и в журнале
        self.assertFalse((self.cdir / "2026-12").exists() and any((self.cdir / "2026-12").iterdir()))

    def test_max_tokens_in_every_call(self):
        _, _, calls = self.run_gen([ok()])
        posts = [c[2] for c in calls if c[1] == "/chat/completions"]
        self.assertEqual([p["max_tokens"] for p in posts], [ga.MAX_TOKENS])
        self.assertLessEqual(ga.MAX_TOKENS, 8192)

    def test_bad_json_on_200_is_not_retried(self):
        res, router, calls = self.run_gen([ValueError("bad json"), ok()])
        self.assertEqual(res["articles"], [])
        self.assertEqual(len([c for c in calls if c[1] == "/chat/completions"]), 1)
        self.assertEqual([a["outcome"] for a in router.attempts], ["bad_json"])

    def test_incomplete_read_on_200_is_logged_not_retried(self):
        res, router, calls = self.run_gen([IncompleteRead(b"ab"), ok()])
        self.assertEqual(res["articles"], [])
        self.assertEqual(len([c for c in calls if c[1] == "/chat/completions"]), 1)
        self.assertEqual([a["outcome"] for a in router.attempts], ["bad_json"])

    def _http_run(self, open_effect, read_effect=None):
        """Реальный Router._http: open() и read() подменены, считаем POST."""
        posts = []

        class Resp:
            def __enter__(s): return s
            def __exit__(s, *a): return False
            def read(s):
                if read_effect is not None:
                    raise read_effect
                return json.dumps(ok()).encode()

        def opener_open(req, timeout=None):
            if req.get_method() == "GET":
                return _Models()
            posts.append(1)
            if open_effect is not None:
                raise open_effect
            return Resp()

        class _Models(Resp):
            def read(s): return json.dumps(models()).encode()
        router = ga.Router(key="k", max_requests=2, sleep=lambda n: None)
        with mock.patch.object(ga.OPENER, "open", opener_open):
            res = ga.run(self.repo, "c-1a2b3c4d", 1, "", None, self.out, router, today=TODAY, price_unit="per_1m")
        return res, router, posts

    def test_paid_body_failures_are_not_retried(self):
        for exc in (TimeoutError("read"), ConnectionResetError("rst"), IncompleteRead(b"a")):
            res, router, posts = self._http_run(None, exc)
            self.assertEqual(len(posts), 1, exc)
            self.assertEqual(res["articles"], [])
            self.assertEqual([a["outcome"] for a in router.attempts], ["bad_json"], exc)

    def test_bad_status_line_before_answer_is_retried(self):
        from http.client import BadStatusLine
        res, router, posts = self._http_run(BadStatusLine("x"))
        self.assertEqual(len(posts), 2)
        self.assertEqual([a["outcome"] for a in router.attempts], ["BadStatusLine"] * 2)

    def test_failure_before_status_is_retried(self):
        res, router, posts = self._http_run(RemoteDisconnected("closed"))
        self.assertEqual(len(posts), 2)
        self.assertEqual([a["outcome"] for a in router.attempts], ["RemoteDisconnected"] * 2)

    def test_504_is_retried(self):
        res, router, _ = self.run_gen([http(504), ok()])
        self.assertEqual(len(res["articles"]), 1)
        self.assertEqual([a["outcome"] for a in router.attempts], ["http_504", "ok"])
        for code in (400, 401, 403, 404):
            self.assertNotIn(code, ga.RETRY_CODES)

    def test_model_variants_are_not_chosen(self):
        ms = [{"id": i} for i in ("google/gemini-3.7-flash", "google/gemini-3.9-flash:online",
                                   "google/gemini-3.9-flash-thinking-exp", "google/gemini-4.0-flash-exp")]
        self.assertEqual(ga.pick_model(ms, "")["id"], "google/gemini-3.7-flash")
        for bad in ("google/gemini-3.9-flash:online", "google/gemini-3.9-flash-thinking-exp"):
            with self.assertRaises(ga.GenError):
                ga.pick_model(ms, bad)

    def test_call_timeout_not_above_time_left(self):
        r = ga.Router(key="k", max_requests=1, deadline=time.monotonic() + 100)
        self.assertLessEqual(r._timeout(), 100)
        self.assertGreater(r._timeout(), 90)
        self.assertEqual(ga.Router(key="k", max_requests=1)._timeout(), ga.CALL_TIMEOUT)

    def test_network_error_is_retried_once(self):
        res, router, _ = self.run_gen([urllib.error.URLError("reset"), ok()])
        self.assertEqual(len(res["articles"]), 1)
        self.assertEqual([a["outcome"] for a in router.attempts], ["URLError", "ok"])

    def test_control_chars_in_title_are_cleaned(self):
        bad = ANSWER.replace("# Кухня", "# Кух\x01ня", 1).replace("Описание: Таблица", "Описание: Таб\x85лица", 1)
        res, _, _ = self.run_gen([ok(bad)])
        text = (self.repo / res["files"][0]).read_text(encoding="utf-8")
        self.assertNotRegex(text, r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
        self.assertEqual([f for f in res["findings"] if f["code"] == "front-matter"], [])

    def test_existing_target_file_is_not_overwritten(self):
        month = self.cdir / "2026-12"
        month.mkdir()
        target = month / "01-kuhnya-na-zakaz-razmery-old.md"
        target.write_text("старое", encoding="utf-8")
        with mock.patch.object(ga, "next_path", return_value=target):
            res, _, _ = self.run_gen([ok()])
        self.assertEqual(target.read_text(encoding="utf-8"), "старое")
        self.assertIn("уже есть", res["failed"][0]["reason"])

    def test_plan_slug_must_be_safe(self):
        for bad in ("../x", "Kuhnya", "a--b", "x" * 151):
            self.plan([bad + "\tзапрос\t" + CARD])
            with self.assertRaises(ga.GenError) as e:
                self.run_gen([ok()])
            self.assertIn("slug:", str(e.exception), bad)

    def test_plan_duplicate_slug(self):
        self.plan(["tema\tзапрос один\t" + CARD, "tema\tзапрос два\t" + CARD])
        with self.assertRaises(ga.GenError) as e:
            self.run_gen([ok()])
        self.assertIn("повторяется", str(e.exception))

    def test_plan_control_chars_and_quotes(self):
        for bad in ("запрос\x01", 'запрос "кавычки"', "запрос <b>"):
            self.plan(["tema\t" + bad + "\t" + CARD])
            with self.assertRaises(ga.GenError) as e:
                self.run_gen([ok()])
            self.assertIn("управляющие", str(e.exception), bad)

    def test_client_name_checked_even_if_dir_exists(self):
        (self.repo / "content" / "Bad_Client").mkdir()
        with self.assertRaises(ga.GenError) as e:
            self.run_gen([ok()]) if False else ga.run(self.repo, "Bad_Client", 1, "", None, self.out,
                                                     ga.Router(key="k", max_requests=2, transport=fake([])[0]), today=TODAY)
        self.assertIn("имя клиента", str(e.exception))

    def test_symlinked_client_dir_and_brief_refused(self):
        other = self.repo / "other"
        other.mkdir()
        (other / "brief-public.md").write_text(BRIEF, encoding="utf-8")
        (self.repo / "content" / "c-link").symlink_to(other, target_is_directory=True)
        with self.assertRaises(ga.GenError) as e:
            ga.run(self.repo, "c-link", 1, "", None, self.out, ga.Router(key="k", max_requests=2, transport=fake([])[0]),
                   today=TODAY)
        self.assertIn("нет каталога", str(e.exception))
        (self.cdir / "brief-public.md").unlink()
        (self.cdir / "brief-public.md").symlink_to(other / "brief-public.md")
        with self.assertRaises(ga.GenError) as e:
            self.run_gen([ok()])
        self.assertIn("брифа", str(e.exception))

    def test_deadline_stops_new_calls(self):
        send, calls = fake([ok()])
        router = ga.Router(key="k", max_requests=2, transport=send, deadline=time.monotonic() + 5)
        res = ga.run(self.repo, "c-1a2b3c4d", 1, "", None, self.out, router, today=TODAY, price_unit="per_1m")
        self.assertEqual(router.requests, 0)
        self.assertIn("срок", res["failed"][0]["reason"])
        self.assertLess(ga.DEADLINE, 30 * 60 - 120)  # меньше timeout-minutes работы с запасом на выгрузку журнала


class _Hits(httpserver.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        self.server.seen.append(self.headers.get("Authorization"))
        if self.server.redirect_to:
            self.send_response(302)
            self.send_header("Location", self.server.redirect_to + self.path)
            self.end_headers()
        else:
            body = json.dumps(models()).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    do_POST = do_GET


class Redirect(unittest.TestCase):
    """Д1: ключ не уходит по переадресации ни на другой хост, ни на тот же."""

    def serve(self, redirect_to=None):
        srv = httpserver.HTTPServer(("127.0.0.1", 0), _Hits)
        srv.seen, srv.redirect_to = [], redirect_to
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        return srv, f"http://127.0.0.1:{srv.server_address[1]}"

    def test_redirect_refused_and_key_not_forwarded(self):
        trap, trap_url = self.serve()
        _, router_url = self.serve(redirect_to=trap_url)
        router = ga.Router(key="sk-secret-redirect", max_requests=2, base=router_url, sleep=lambda s: None)
        with self.assertRaises(urllib.error.HTTPError) as e:
            router.models()
        self.assertEqual(e.exception.code, 302)
        with self.assertRaises(ga.GenError) as e2:
            router.chat({"model": "m"}, "t")
        self.assertIn("302", str(e2.exception))
        self.assertEqual(router.requests, 1)  # 3xx не повторяется
        self.assertEqual(trap.seen, [])  # ни одного запроса, тем более с ключом

    def test_direct_answer_works(self):
        _, url = self.serve()
        router = ga.Router(key="k", max_requests=2, base=url)
        self.assertIn("google/gemini-3.8-flash", [m["id"] for m in router.models()])


class Main(Base):
    def test_main_without_key_writes_report_and_fails(self):
        with mock.patch.dict("os.environ", {"AI_KEY": ""}), redirect_stderr(io.StringIO()):
            code = ga.main(["--repo", str(self.repo), "--client", "c-1a2b3c4d", "--out", str(self.out)])
        self.assertEqual(code, 1)
        self.assertIn("AI_KEY", (self.out / "report.md").read_text(encoding="utf-8"))
        self.assertEqual(json.loads((self.out / "attempts.json").read_text()), [])

    def test_main_limits_articles(self):
        with mock.patch.dict("os.environ", {"AI_KEY": "k"}), redirect_stderr(io.StringIO()):
            code = ga.main(["--repo", str(self.repo), "--client", "c-1a2b3c4d", "--out", str(self.out), "--max-articles", "4"])
        self.assertEqual(code, 1)

    def test_main_masks_key_and_writes_files_list(self):
        send, _ = fake([http(401)])
        with mock.patch.dict("os.environ", {"AI_KEY": "sk-secret-123456"}), \
                mock.patch.object(ga.Router, "_http", lambda self, m, p, pl: send(m, p, pl)), \
                mock.patch.object(ga, "today_moscow", return_value=TODAY), \
                redirect_stdout(io.StringIO()) as so, redirect_stderr(io.StringIO()) as se:
            code = ga.main(["--repo", str(self.repo), "--client", "c-1a2b3c4d", "--out", str(self.out)])
        self.assertEqual(code, 1)
        everything = so.getvalue() + se.getvalue() + "".join(p.read_text(encoding="utf-8") for p in self.out.iterdir())
        self.assertNotIn("sk-secret-123456", everything)
        self.assertNotIn("secret-in-body", everything)
        self.assertEqual((self.out / "files.txt").read_text(), "")
        self.assertIn("HTTP 401", (self.out / "report.md").read_text(encoding="utf-8"))

    def test_main_request_ceiling(self):
        """Боевой путь потолка (мутация M16): main() сам задает 2 запроса на статью, не больше 6."""
        self.plan([f"tema-{i}\tзапрос номер {i}\t" + CARD for i in range(4)])
        for n, expected in (("1", 2), ("3", 6)):
            posts = []

            def http500(router, method, path, payload, posts=posts):
                if path == "/models":
                    return models()
                posts.append(path)
                raise http(500)
            with mock.patch.dict("os.environ", {"AI_KEY": "k"}), mock.patch.object(ga.Router, "_http", http500), \
                    mock.patch.object(ga, "today_moscow", return_value=TODAY), mock.patch.object(ga.time, "sleep"), \
                    redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                code = ga.main(["--repo", str(self.repo), "--client", "c-1a2b3c4d", "--out", str(self.out), "--max-articles", n])
            self.assertEqual(code, 1)
            self.assertEqual(len(posts), expected, n)
            self.assertEqual(len(json.loads((self.out / "attempts.json").read_text())), expected)
        caps = []
        real = ga.Router

        def spy(**kw):
            caps.append(kw["max_requests"])
            return real(**kw)
        for n in ("1", "2", "3"):
            with mock.patch.dict("os.environ", {"AI_KEY": "k"}), mock.patch.object(ga, "Router", spy), \
                    mock.patch.object(ga, "run", side_effect=ga.GenError("стоп")), redirect_stderr(io.StringIO()):
                ga.main(["--repo", str(self.repo), "--client", "c-1a2b3c4d", "--out", str(self.out), "--max-articles", n])
        self.assertEqual(caps, [2, 4, 6])

    def test_main_sets_run_deadline(self):
        """Боевой срок запуска (мутация M31): main() задает deadline около DEADLINE секунд."""
        seen = []
        real = ga.Router

        def spy(**kw):
            seen.append(kw.get("deadline"))
            return real(**kw)
        with mock.patch.dict("os.environ", {"AI_KEY": "k"}), mock.patch.object(ga, "Router", spy), \
                mock.patch.object(ga, "run", side_effect=ga.GenError("стоп")), redirect_stderr(io.StringIO()):
            ga.main(["--repo", str(self.repo), "--client", "c-1a2b3c4d", "--out", str(self.out)])
        left = seen[0] - time.monotonic()
        self.assertTrue(ga.DEADLINE - 60 < left <= ga.DEADLINE, left)

    def test_main_refuses_http_base(self):
        """Мутация M30: адрес роутера только https, ключ по http не уходит."""
        real = ga.Router
        with mock.patch.dict("os.environ", {"AI_KEY": "k"}), \
                mock.patch.object(real, "_http", side_effect=AssertionError("вызов")), \
                mock.patch.object(ga, "Router", lambda **kw: real(base="http://router.example", **kw)), \
                redirect_stderr(io.StringIO()):
            code = ga.main(["--repo", str(self.repo), "--client", "c-1a2b3c4d", "--out", str(self.out)])
        self.assertEqual(code, 1)
        self.assertIn("https", (self.out / "report.md").read_text(encoding="utf-8"))

    def test_main_masks_key_in_any_message(self):
        with mock.patch.dict("os.environ", {"AI_KEY": "sk-secret-777777"}), \
                mock.patch.object(ga, "run", side_effect=ga.GenError("сбой sk-secret-777777")), \
                redirect_stdout(io.StringIO()) as so, redirect_stderr(io.StringIO()) as se:
            ga.main(["--repo", str(self.repo), "--client", "c-1a2b3c4d", "--out", str(self.out)])
        everything = so.getvalue() + se.getvalue() + (self.out / "report.md").read_text(encoding="utf-8")
        self.assertNotIn("sk-secret-777777", everything)
        self.assertIn("***", everything)


if __name__ == "__main__":
    unittest.main()
