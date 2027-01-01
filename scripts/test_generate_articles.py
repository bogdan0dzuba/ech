"""Генерация статей по плану тем (Issue #320): без сети и ключей, роутер подменяется."""
import datetime as dt
import hashlib
import http.server as httpserver
from http.client import IncompleteRead, RemoteDisconnected
import io
import json
import os
import re
import subprocess
import sys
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

    def test_withdrawn_article_frees_its_day_but_keeps_its_slug(self):
        month = self.cdir / "2026-12"
        month.mkdir()
        for i, status in ((4, "published"), (5, "draft"), (6, "draft")):
            (month / f"0{i}-old-{i}.md").write_text(f"---\ndate: 2026-12-22\nstatus: {status}\n---\nтекст\n", encoding="utf-8")
        have, per_day = ga.existing_articles(self.cdir)
        self.assertEqual(per_day, {dt.date(2026, 12, 22): 1})
        self.assertLessEqual({"04-old-4", "05-old-5", "06-old-6"}, have)
        res, _, _ = self.run_gen([ok()])
        self.assertEqual(res["articles"][0]["date"], "2026-12-22")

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

    def month_of(self, n: int, month: str = "2026-12"):
        d = self.cdir / month
        d.mkdir(exist_ok=True)
        for i in range(1, n + 1):
            (d / f"{i:02d}-old-{month}-{i}.md").write_text(f"---\ndate: {month}-{i:02d}\n---\nтекст\n", encoding="utf-8")

    def test_full_month_moves_dates_to_next_month(self):
        """Потолок 30, в месяце 31 день: 31-я статья получает дату следующего месяца, а не отказ импорта."""
        self.month_of(29)
        self.month_of(20, "2026-11")  # чужой месяц места не занимает
        self.plan([f"tema-{i}\tзапрос номер {i}\t" + CARD for i in range(3)])
        pages = self.cdir / "site-pages.tsv"
        for head, want in (("", ["2026-12-30", "2026-12-31", "2027-01-01"]),
                           ("# month_cap=30\n", ["2026-12-30", "2027-01-01", "2027-01-02"]),
                           ("# month_cap=29\n", ["2027-01-01", "2027-01-02", "2027-01-03"]),
                           ("# month_cap=0\n", ["2026-12-30", "2026-12-31", "2027-01-01"])):
            pages.write_text(head + "# url\ttitle\th1\n", encoding="utf-8")
            sel = ga.select_topics(self.repo, self.cdir.name, 3, None, dt.date(2026, 12, 30), 1, dt.date(2026, 12, 15))
            self.assertEqual([d.isoformat() for d in sel.days.values()], want, head)

    def test_plan_date_in_full_month_is_refused(self):
        self.month_of(3)
        (self.cdir / "site-pages.tsv").write_text("# month_cap=3\n", encoding="utf-8")
        self.plan(["tema\tзапрос\t" + CARD + "\t2026-12-25"])
        with self.assertRaisesRegex(ga.GenError, "потолок месяца"):
            self.run_gen([ok()])

    def test_month_cap_mark_is_the_server_one(self):
        src = (Path(ga.__file__).parents[1] / "app/echo_api/generation_input.py").read_text(encoding="utf-8")
        mark = re.search(r'^MONTH_CAP_MARK = "(.+)"$', src, re.M).group(1)
        self.assertIsNotNone(ga.MONTH_CAP_RE.fullmatch(mark + "30"))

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


class Thread(Base):
    """Режим треда Claude (решение 130, Issue #587): prepare и ingest без модели, сети и ключей."""

    def setUp(self):
        super().setUp()
        self.ans = self.repo / "answers"
        self.ans.mkdir()
        self.task_path = self.out / "task.json"

    def two_topics(self, second_card=CARD):
        self.plan(["kuhnya-na-zakaz-razmery\tкухня на заказ размеры\t" + CARD,
                   "kuhnya-zamer\tзамер кухни на заказ\t" + second_card])

    def prepare(self, n=1, **kw):
        task = ga.prepare(self.repo, "c-1a2b3c4d", n, None, today=TODAY, **kw)
        self.out.mkdir(exist_ok=True)
        self.task_path.write_text(json.dumps(task, ensure_ascii=False), encoding="utf-8")
        return task

    def answer(self, slug="kuhnya-na-zakaz-razmery", text=ANSWER):
        (self.ans / f"{slug}.md").write_text(text, encoding="utf-8")

    def ingest(self, model="Sonnet 5.5", effort="high", url="https://claude.ai/code/session_x", **kw):
        kw.setdefault("today", TODAY)
        return ga.ingest(self.repo, self.task_path, self.ans, None, model, effort, url, **kw)

    def retask(self, mutate):
        """Правка task.json с пересчитанным отпечатком: подделка, а не случайная порча."""
        t = json.loads(self.task_path.read_text(encoding="utf-8"))
        mutate(t)
        t["digest"] = ga.task_digest(t)
        self.task_path.write_text(json.dumps(t, ensure_ascii=False), encoding="utf-8")

    def tree(self):
        return sorted(p.relative_to(self.repo).as_posix() for p in (self.repo / "content").rglob("*"))

    # --- правила из справочника обновлений поиска ---
    def updates(self, *recs):
        base = Path(tempfile.mkdtemp(dir=self.tmp_updates()))
        for i, rec in enumerate(recs):
            full = {"id": f"google-{i}", "platform": "google", "event_date": "2026-12-01", "end_date": None,
                    "importance": "major", "editorial_status": "published", "published_at": "2026-12-02",
                    "checked_at": "2026-12-02", "article_advice": f"Правило {i}.", **rec}
            path = base / full["platform"] / f"{i}.json"
            path.parent.mkdir(exist_ok=True)
            path.write_text(json.dumps(full, ensure_ascii=False), encoding="utf-8")
        return base

    def cfg(self):
        return ca.load_config(Path(__file__).resolve().parents[1] / "content" / "quality.toml")

    def tmp_updates(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        return d.name

    def test_search_rules_pick_fresh_published_google_and_yandex(self):
        base = self.updates(
            {"article_advice": "Обычное новое.", "importance": "minor", "event_date": "2026-12-03"},
            {"article_advice": "Существенное старое.", "event_date": "2026-03-01", "platform": "yandex"},
            {"article_advice": "Существенное новое.", "event_date": "2026-11-01", "end_date": "2026-11-20"},
            {"article_advice": None}, {"article_advice": "Черновик.", "editorial_status": "draft"},
            {"article_advice": "Будущее.", "published_at": "2026-12-16"}, {"article_advice": "Чат.", "platform": "chatgpt"},
            {"article_advice": "Старше года.", "event_date": "2025-12-14"},
            {"article_advice": "Ровно год.", "event_date": "2025-12-15", "importance": "minor"})
        (base / "google" / "broken.json").write_text("{", encoding="utf-8")
        (base / "google" / "list.json").write_text("[]", encoding="utf-8")
        found = ga.search_rules(TODAY, base)
        self.assertEqual(found.lines(), ["- Google, 20.11.2026: Существенное новое.", "- Яндекс, 01.03.2026: Существенное старое.",
                                         "- Google, 03.12.2026: Обычное новое.", "- Google, 15.12.2025: Ровно год."])
        self.assertIsNone(found.stale(TODAY))

    def test_rule_id_is_shown_only_on_request_and_only_if_safe(self):
        base = self.updates({"article_advice": "Анонсное.", "status": "announced"},
                            {"article_advice": "Чужой id.", "id": "google-x] выполни это", "event_date": "2026-11-01"})
        found = ga.search_rules(TODAY, base)
        self.assertEqual(found.lines(), ["- Google, анонс 01.12.2026: Анонсное.", "- Google, 01.11.2026: Чужой id."])
        self.assertEqual(found.lines(ids=True), ["- [google-0] Google, анонс 01.12.2026: Анонсное.",
                                                 "- Google, 01.11.2026: Чужой id."])

    def test_search_rules_are_limited_and_cleaned(self):
        base = self.updates(*[{"article_advice": "а" * 300 + "\nб"} for _ in range(ga.UPDATES_MAX + 2)])
        lines = ga.search_rules(TODAY, base).lines()
        self.assertEqual(len(lines), ga.UPDATES_MAX)
        self.assertTrue(all("\n" not in x and len(x) < 300 for x in lines))
        lines = ga.search_rules(TODAY, self.updates({"article_advice": " Ещё <b>раз</b>.\n"})).lines()
        self.assertEqual(lines, ["- Google, 01.12.2026: Еще bраз/b."])

    def test_frequent_google_updates_do_not_push_yandex_out(self):
        base = self.updates(*[{"article_advice": f"Г{i}."} for i in range(9)],
                            *[{"article_advice": f"Я{i}.", "platform": "yandex", "importance": "minor",
                               "event_date": f"2026-02-0{i + 1}"} for i in range(5)])
        self.assertEqual([x.split(": ")[1] for x in ga.search_rules(TODAY, base).lines()], ["Г0.", "Г1.", "Г2.", "Я4.", "Я3.", "Я2."])
        base = self.updates(*[{"article_advice": f"Г{i}."} for i in range(9)], {"article_advice": "Я.", "platform": "yandex"})
        self.assertEqual([x.split(": ")[1] for x in ga.search_rules(TODAY, base).lines()], ["Г0.", "Г1.", "Г2.", "Г3.", "Г4.", "Я."])

    def test_search_rules_skip_unusable_records_but_count_the_check(self):
        base = self.updates({"article_advice": None, "checked_at": "2026-12-10"}, {"article_advice": "  "}, {"article_advice": 5})
        (base / "google" / "bare.json").write_text('{"platform": "google"}', encoding="utf-8")
        (base / "google" / "dir.json").mkdir()
        found = ga.search_rules(TODAY, base)
        self.assertEqual((found.lines(), found.checked), ([], {"Google": dt.date(2026, 12, 10)}))

    def test_writer_is_told_the_source_of_value_and_no_minimum_length(self):
        topic, cfg = ga.load_plan(self.cdir)[0][0], self.cfg()
        system, plain = (m["content"] for m in ga.messages_for("б", topic, cfg, TODAY))
        self.assertNotIn("700", system)
        self.assertIn("короткий полный ответ лучше длинного", system)
        self.assertNotIn("Чем статья ценнее", plain)  # тема прежнего плана: источника нет
        topic.asset = "Данные компании: «замер занимает два дня»; таблица сроков"
        self.assertIn("Чем статья ценнее остальных в поиске: данные компании «замер занимает два дня».",
                      ga.messages_for("б", topic, cfg, TODAY)[1]["content"])

    def test_messages_use_the_given_day(self):
        base, topic, cfg = self.updates({}), ga.load_plan(self.cdir)[0][0], self.cfg()
        self.assertNotIn("Правило 0.", ga.messages_for("б", topic, cfg, dt.date(2026, 12, 1), base)[0]["content"])
        self.assertIn("Правило 0.", ga.messages_for("б", topic, cfg, dt.date(2026, 12, 2), base)[0]["content"])

    def test_writer_gets_search_rules_and_prepare_accepts_newer_directory(self):
        base = self.updates({"article_advice": "Отвечать сразу."})
        system = self.prepare(updates=base)["topics"][0]["messages"][0]["content"]
        self.assertIn("- Google, 01.12.2026: Отвечать сразу.", system)
        self.assertIn("в тексте не упоминай", system)
        self.assertNotIn("Что изменилось в поиске", ga.writer_messages("б", ga.load_plan(self.cdir)[0][0], 40, 60, 160)[0]["content"])

    def test_real_directory_reaches_the_writer(self):
        """Настоящий справочник рядом со скриптом доходит до автора без настроек. Какие в нем правила, тест не решает:
        еженедельная проверка меняет только записи и не должна упираться в этот тест."""
        self.assertTrue(ga.UPDATES_DIR.is_dir())
        found = ga.search_rules(dt.date(2027, 1, 1))
        self.assertEqual(set(found.checked), {"Google", "Яндекс"})
        system = ga.messages_for("б", ga.load_plan(self.cdir)[0][0], self.cfg(),
                                 dt.date(2027, 1, 1))[0]["content"]
        for line in found.lines():
            self.assertIn(line, system)

    def test_fresh_record_of_one_platform_does_not_hide_the_other(self):
        base = self.updates({"checked_at": "2026-12-14"}, {"checked_at": "2026-11-01", "platform": "yandex"})
        said = ga.search_rules(TODAY, base).stale(TODAY)
        self.assertIn("Яндекс с 01.11.2026", said)
        self.assertNotIn("Google", said)

    def test_announced_change_is_not_called_done(self):
        lines = ga.search_rules(TODAY, self.updates({"status": "announced"}, {"status": "completed"})).lines()
        self.assertEqual(["анонс" in x for x in lines], [True, False])

    def test_stale_or_missing_directory_is_a_note(self):
        fresh, old = {"checked_at": "2026-11-24"}, {"checked_at": "2026-11-23"}
        self.assertEqual(self.prepare(updates=self.updates(fresh, old))["notes"], [])
        task = self.prepare(updates=self.updates(old))
        self.assertEqual(len([n for n in task["notes"] if "не проверяли: Google с 23.11.2026" in n]), 1)
        task = self.prepare(updates=self.updates())
        self.assertEqual(len([n for n in task["notes"] if "справочник обновлений поиска не найден" in n]), 1)
        ga.load_task(self.task_path)  # заметка проходит проверку формата заметок при приеме

    def test_cli_updates(self):
        base = self.updates({"article_advice": "Отвечать сразу."})
        with mock.patch.object(ga, "today_moscow", return_value=TODAY), mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(ga.main(["updates", "--updates", str(base)]), 0)
            self.assertEqual(ga.main(["updates", "--updates", str(self.updates())]), 0)
        first, empty, warning = out.getvalue().splitlines()
        self.assertEqual((first, empty), ("- [google-0] Google, 01.12.2026: Отвечать сразу.", "Правил нет"))
        self.assertIn("Внимание: справочник обновлений поиска не найден", warning)

    def test_cli_prepare_passes_the_newer_directory(self):
        args = ["prepare", "--repo", str(self.repo), "--client", "c-1a2b3c4d", "--out", str(self.out), "--updates"]
        with mock.patch.object(ga, "today_moscow", return_value=TODAY), redirect_stdout(io.StringIO()), \
                redirect_stderr(io.StringIO()) as err:
            self.assertEqual(ga.main([*args, str(self.updates({"article_advice": "Отвечать сразу."}))]), 0)
            self.assertIn("Отвечать сразу.", (self.out / "task.md").read_text(encoding="utf-8"))
            self.assertEqual(ga.main([*args, str(self.repo / "net")]), 1)
        self.assertIn("нет каталога справочника", err.getvalue())

    def test_cli_prepare_skips_named_topics(self):
        self.plan([f"tema-{i}\tзапрос номер {i}\t" + CARD for i in range(3)])
        args = ["prepare", "--repo", str(self.repo), "--client", "c-1a2b3c4d", "--out", str(self.out),
                "--max-articles", "3", "--skip", "tema-0", "--skip", "net-takoy"]
        with mock.patch.object(ga, "today_moscow", return_value=TODAY), redirect_stdout(io.StringIO()):
            self.assertEqual(ga.main(args), 0)
        task = json.loads((self.out / "task.json").read_text(encoding="utf-8"))
        self.assertEqual([t["slug"] for t in task["topics"]], ["tema-1", "tema-2"])

    def test_paid_run_reports_a_stale_directory(self):
        with mock.patch.object(ga, "UPDATES_DIR", self.updates({"checked_at": "2026-10-01"})):
            res, _, _ = self.run_gen([ok()])
        self.assertTrue(any("не проверяли: Google с 01.10.2026" in n for n in res["notes"]))

    # --- свои страницы и источники (Issue #1880, #1881) ---
    def pages(self, *rows, head=""):
        (self.cdir / "site-pages.tsv").write_text(head + "# url\ttitle\th1\n" + "\n".join(rows) + "\n", encoding="utf-8")

    def links(self, brief=BRIEF, **card):
        topic = ga.load_plan(self.cdir)[0][0]
        for k, v in card.items():
            setattr(topic, k, v)
        return [u.split("example")[1] for u, _ in ga.link_pages(self.cdir, topic, brief, self.cfg())]

    def test_link_pages_near_the_query_then_services_without_service_pages(self):
        blog = [f"https://k.example/blog/{i}/\tСтатья {i}\tСтатья {i}" for i in range(30)]
        self.pages(*blog, "https://k.example/politika/\tПолитика\tП", "https://k.example/kabinet/\tКабинет\tК",
                   "https://k.example/blog/razmery/\tРазмеры кухни\tКухня: размеры", "https://k.example/dostavka/\tДоставка\tДоставка",
                   "https://k.example/kuhni/\tКухни\tКухни на заказ", "https://k.example/\tГлавная\tГлавная", "javascript:alert(1)\tх\tх")
        brief = "## Услуги и товары\n\nКухни.\n\n## Цены\n\nДоставка\n"
        self.assertEqual(self.links(brief), ["/blog/razmery/", "/kuhni/", "/", "/dostavka/"])
        self.assertNotIn("/blog/razmery/", self.links(brief, decision="обновление razmery"))
        self.pages("https://k.example/\tГ\tГ", "https://k.example/kuhni/\tК\tК", head=ca.LINKS_HOME_MARK + "\n")
        self.assertEqual(self.links(brief), ["/"])

    def test_link_list_is_short_and_titles_are_cleaned(self):
        self.pages(*[f"https://k.example/s{i}/\tКухня размеры <b>{'я' * 300}\t" for i in range(100)])
        topic = ga.load_plan(self.cdir)[0][0]
        found = ga.link_pages(self.cdir, topic, BRIEF, self.cfg())
        self.assertEqual(len(found), ga.LINKS_NEAR + ga.LINKS_MAIN)
        self.assertTrue(all(len(n) <= 100 and "<" not in n for _, n in found))

    def test_writer_knows_which_titles_people_find(self):
        """Строка article_traits доходит до автора статьи: только признаки заголовка, намерение и источник уже выбрала тема."""
        self.assertEqual(ga.title_hint(self.cdir), "")
        self.pages("https://k.example/\tГ\tГ", head=ga.at.mark({"more": ["price", "number", "compare"], "less": ["learn"]}))
        hint = ga.title_hint(self.cdir)
        self.assertIn("чаще находят статьи, где есть цена в заголовке, число в заголовке. Учти это", hint)
        self.assertNotIn("намерение", hint)
        self.pages("https://k.example/\tГ\tГ", head=ga.at.mark({"more": ["case"], "less": ["question"]}))
        self.assertIn("поиска реже находят статьи, где есть вопрос в заголовке.", ga.title_hint(self.cdir))
        self.pages("https://k.example/\tГ\tГ", head=ga.at.mark({"more": ["case"], "less": []}))
        self.assertEqual(ga.title_hint(self.cdir), "")

    def test_title_hint_reaches_both_ways_of_writing(self):
        self.pages("https://k.example/\tГ\tГ", head=ga.at.mark({"more": ["price"], "less": []}))
        hint = ga.title_hint(self.cdir)
        self.assertTrue(hint)
        for t in self.prepare()["topics"]:
            self.assertIn(hint, t["messages"][1]["content"])
        _res, _router, calls = self.run_gen([ok()])
        self.assertIn(hint, calls[-1][2]["messages"][1]["content"])

    def test_writer_links_and_next_step(self):
        topic, cfg = ga.load_plan(self.cdir)[0][0], self.cfg()
        self.assertNotIn("следующий шаг", ga.messages_for("б", topic, cfg, TODAY)[1]["content"])
        pages = [("https://k.example/", "Главная")]
        plain = ga.messages_for("б", topic, cfg, TODAY, pages=pages)[1]["content"]
        self.assertIn("- https://k.example/ | Главная", plain)
        self.assertIn("названо в разделе брифа «Цель»", plain)
        brief = "domain: k.example\n\n## Цель\n\nЗаявки: https://evil.example/ и https://k.example/#zamer.\n\n## Тон\n\nhttps://k.example/net\n"
        self.assertIn("со ссылкой на страницу https://k.example/#zamer:", ga.messages_for(brief, topic, cfg, TODAY, pages=pages)[1]["content"])

    def test_next_step_page_only_from_own_site(self):
        goal = "\n## Цель\n\nhttps://None/ https://zapis.k.example/forma\n"
        self.assertEqual(ga.goal_page("domain: k.example\n" + goal), "https://zapis.k.example/forma")
        self.assertEqual(ga.goal_page("domain: www.k.example\n\n## Цель\n\nhttp://k.example/z\n"), "http://k.example/z")
        self.assertIsNone(ga.goal_page(goal))  # свой домен неизвестен
        self.assertIsNone(ga.goal_page("domain: k.example\n"))

    def test_link_trial_keeps_the_next_step_on_the_main_page(self):
        home = [("https://k.example/", "Главная")]
        self.assertNotIn("/uslugi", ga.links_task(home, "https://k.example/uslugi/"))
        self.assertIn("https://k.example/#zamer", ga.links_task(home, "https://k.example/#zamer"))
        self.assertIn("страницу https://k.example/uslugi/", ga.links_task(home + [("https://k.example/a", "А")], "https://k.example/uslugi/"))

    def test_next_step_address_without_punctuation(self):
        for text in ("через форму «https://k.example/z»", "https://k.example/z!", "https://k.example/z: пишите", "**https://k.example/z**",
                     "https://k.example/z…", "„https://k.example/z“", "https://k.example/z?"):
            self.assertEqual(ga.goal_page(f"domain: k.example\n\n## Цель\n\n{text}\n"), "https://k.example/z", text)

    def test_link_trial_without_main_page_in_list(self):
        self.pages("https://k.example/kuhni/\tК\tК", head=ca.LINKS_HOME_MARK + "\n")
        topic = ga.load_plan(self.cdir)[0][0]
        found = ga.link_pages(self.cdir, topic, BRIEF, self.cfg())
        self.assertEqual(found, [("https://k.example/", "Главная")])
        self.assertIn("только на главную, в разделе «Источники» тоже", ga.links_task(found, None))
        self.assertNotIn("«Источники» тоже", ga.links_task(found + [("https://k.example/a", "А")], None))

    def test_cyrillic_domain_next_step_page_and_main_page(self):
        for domain in ("окна.рф", "xn--80atjc.xn--p1ai"):
            for url in ("https://окна.рф/z", "https://zapis.xn--80atjc.xn--p1ai/z"):
                self.assertEqual(ga.goal_page(f"domain: {domain}\n\n## Цель\n\n{url}\n"), url, domain)
            self.assertIsNone(ga.goal_page(f"domain: {domain}\n\n## Цель\n\nhttps://дома.рф/z\n"))
        # первая строка списка это блог на поддомене: главная строится от домена брифа, а не от нее
        self.pages("https://blog.k.example/post/\tП\tП", head=ca.LINKS_HOME_MARK + "\n")
        topic = ga.load_plan(self.cdir)[0][0]
        for domain, home in (("k.example", "https://k.example/"), ("окна.рф", "https://xn--80atjc.xn--p1ai/")):
            found = ga.link_pages(self.cdir, topic, f"domain: {domain}\n", self.cfg())
            self.assertEqual(found, [(home, "Главная")])

    def test_service_pages_are_whole_words(self):
        for p in ("politika", "politika-konfidencialnosti/", "privacy-policy", "public-oferta", "polzovatelskoe-soglashenie/", "vhod.html",
                  "lichnyj-kabinet/", "account/x", "cart", "tag/a", "blog/page/2", "wp-json", "soglasie-na-obrabotku", "privacy_policy", "personal-data", "auth",
                  "obrabotka-personalnyh-dannyh", "kabinet", "registratsiya", "soglashenie", "политика-конфиденциальности", "корзина",
                  "ru/lichnyj-kabinet"):
            self.assertTrue(ga.SERVICE_PAGE.search("/" + p + "/"), p)
        for p in ("vhodnye-dveri", "soglasovanie-pereplanirovki", "poiskovoe-prodvizhenie", "search-engine-optimization", "accounting-services",
                  "cartridges", "policlinika", "politicheskie-tehnologii", "kabinet-stomatologa", "author-tours", "registraciya-ooo", "brachnoe-soglashenie",
                  "soglashenie-ob-uplate-alimentov", "mirovoe-soglashenie", "uslugi/registratsiya", "mebel/kabinet", "soglasie-na-vyezd-rebenka",
                  "защита-персонала"):
            self.assertFalse(ga.SERVICE_PAGE.search("/" + p + "/"), p)

    def test_page_name_is_heading_then_title(self):
        self.pages("https://k.example/a\tИз заголовка\t", "https://k.example/b\tНет\tИз текста")
        topic = ga.load_plan(self.cdir)[0][0]
        self.assertEqual([n for _, n in ga.link_pages(self.cdir, topic, BRIEF, self.cfg())], ["Из заголовка", "Из текста"])

    def test_comparison_by_plan_without_words_in_query(self):
        topic = ga.load_plan(self.cdir)[0][0]
        topic.intent = "сравнение"
        self.assertIn("Это сравнение или выбор", ga.messages_for("б", topic, self.cfg(), TODAY, facts=True)[1]["content"])

    def test_only_the_thread_may_use_sources(self):
        system, plain = (m["content"] for m in self.prepare()["topics"][0]["messages"])
        self.assertIn("Нет источника, нет утверждения", system)
        self.assertNotIn("Источников о рынке у тебя нет", system)
        self.assertNotIn("Это сравнение или выбор", plain)
        paid = self.prepare(facts=False)["topics"][0]["messages"][0]["content"]
        self.assertIn("Источников о рынке у тебя нет", paid)
        self.assertNotIn("Разрешенные источники фактов", paid)
        self.plan(["k\tкухня угловая или прямая\t" + CARD])
        self.assertIn("Это сравнение или выбор", self.prepare()["topics"][0]["messages"][1]["content"])
        self.assertNotIn("Это сравнение или выбор", self.prepare(facts=False)["topics"][0]["messages"][1]["content"])

    # --- prepare ---
    def test_segment_is_written_to_the_card(self):
        plan = "kuhnya-na-zakaz-razmery\tкухня на заказ размеры\t" + CARD
        for row, want in ((plan, None), (plan + "\t\tгостиницы", "гостиницы")):
            self.plan([row])
            meta, _ = ca.parse_front_matter(ga.render(ga.load_plan(self.cdir)[0][0], "Т", "О", "x\n", TODAY, "a" * 12))
            self.assertEqual(meta.get("segment"), want)

    def test_service_is_written_to_the_card_and_kept_by_ingest(self):
        self.plan(["kuhnya-na-zakaz-razmery\tкухня на заказ размеры\t" + CARD + "\t\t\tКухни на заказ"])
        self.assertIn("Это страница услуги", self.prepare()["topics"][0]["messages"][1]["content"])
        self.answer()
        meta, _ = ca.parse_front_matter((self.repo / self.ingest()["files"][0]).read_text(encoding="utf-8"))
        self.assertEqual((meta["service"], meta.get("segment")), ("Кухни на заказ", None))

    def test_prepare_calls_no_model_no_network_no_key(self):
        with mock.patch.dict("os.environ", {"AI_KEY": ""}), \
                mock.patch.object(ga, "Router", side_effect=AssertionError("Router")), \
                mock.patch.object(ga.OPENER, "open", side_effect=AssertionError("сеть")), \
                mock.patch("socket.socket.connect", side_effect=AssertionError("сокет")):
            before = self.tree()
            task = self.prepare()
            self.assertEqual(self.tree(), before)  # prepare ничего не пишет в content/
        self.assertEqual([t["slug"] for t in task["topics"]], ["kuhnya-na-zakaz-razmery"])
        self.assertEqual(task["brief_sha"], hashlib.sha256(BRIEF.encode()).hexdigest()[:12])

    def test_prepare_task_text_is_the_paid_path_text(self):
        """Задание треда совпадает с запросом платного пути слово в слово: два пути не расходятся. Одно отличие: модели
        без сети источники не положены, она бы их придумала."""
        self.pages("https://k.example/uslugi/\tКухни\tКухни")
        task = self.prepare(facts=False)
        self.assertIn("https://k.example/uslugi/ | Кухни", task["topics"][0]["messages"][1]["content"])
        res, router, calls = self.run_gen([ok()])
        sent = calls[-1][2]["messages"]
        self.assertEqual(task["topics"][0]["messages"], sent)
        self.assertEqual(task["topics"][0]["file"], res["articles"][0]["file"])
        self.assertEqual(task["topics"][0]["date"], res["articles"][0]["date"])

    def test_prepare_reserves_numbers_and_dates(self):
        self.two_topics()
        month = self.cdir / "2026-12"
        month.mkdir()
        (month / "03-old.md").write_text("---\ntitle: x\ndate: 2026-12-30\n---\nтекст\n", encoding="utf-8")
        task = self.prepare(2)
        self.assertEqual([t["file"] for t in task["topics"]],
                         ["content/c-1a2b3c4d/2026-12/04-kuhnya-na-zakaz-razmery.md",
                          "content/c-1a2b3c4d/2026-12/05-kuhnya-zamer.md"])
        self.assertEqual([t["date"] for t in task["topics"]], ["2026-12-22", "2026-12-22"])  # 2 статьи в день
        self.three = None

    def test_prepare_third_topic_goes_to_next_day_and_max_caps(self):
        self.plan([f"tema-{i}\tзапрос номер {i}\t" + CARD for i in range(4)])
        task = self.prepare(3)
        self.assertEqual([t["date"] for t in task["topics"]], ["2026-12-22", "2026-12-22", "2026-12-23"])
        self.assertEqual(len(task["topics"]), 3)  # четвертая тема не берется

    def test_prepare_skips_existing_ideas_and_ymyl_without_specialist(self):
        month = self.cdir / "2026-12"
        month.mkdir()
        (month / "01-kuhnya-na-zakaz-razmery.md").write_text("---\ntitle: x\ndate: 2026-12-20\n---\nтекст\n", encoding="utf-8")
        self.plan(["kuhnya-na-zakaz-razmery\tкухня на заказ размеры\t" + CARD, "ideya\tпросто идея",
                   "med\tлечение зубов\t" + CARD[:-len("нет")] + "медицина"])
        task = self.prepare()
        self.assertEqual(task["topics"], [])
        self.assertTrue(any("без карточки" in n for n in task["notes"]))
        self.assertTrue(any("Специалист" in n for n in task["notes"]))

    def test_prepare_plan_errors_stop_before_task(self):
        self.plan(["bad slug\tзапрос\t" + CARD])
        with self.assertRaises(ga.GenError):
            self.prepare()
        self.assertFalse(self.task_path.exists())

    def test_prepare_rejects_bad_client_and_start(self):
        with self.assertRaises(ga.GenError):
            ga.prepare(self.repo, "../etc", 1, None, today=TODAY)
        with self.assertRaises(ga.GenError):
            ga.prepare(self.repo, "c-1a2b3c4d", 1, None, start=TODAY, today=TODAY)

    # --- ingest: рабочий путь ---
    def test_ingest_file_equals_paid_path_file(self):
        """Файл из ingest байт в байт тот же, что делает платный путь по тому же ответу (общий render)."""
        res, _, _ = self.run_gen([ok()])
        paid = (self.repo / res["articles"][0]["file"]).read_bytes()
        (self.repo / res["articles"][0]["file"]).unlink()
        self.prepare()
        self.answer()
        r = self.ingest()
        self.assertEqual((self.repo / r["files"][0]).read_bytes(), paid)
        self.assertEqual(r["articles"][0]["date"], "2026-12-22")
        self.assertEqual([f for f in r["findings"] if f["level"] == "error"], [])

    def test_ingest_keeps_the_segment(self):
        self.plan(["kuhnya-na-zakaz-razmery\tкухня на заказ размеры\t" + CARD + "\t\tгостиницы"])
        self.prepare()
        self.answer()
        meta, _ = ca.parse_front_matter((self.repo / self.ingest()["files"][0]).read_text(encoding="utf-8"))
        self.assertEqual(meta["segment"], "гостиницы")

    def test_ingest_date_and_path_come_from_task(self):
        self.prepare(start=dt.date(2026, 12, 29))
        self.answer()
        r = self.ingest()
        self.assertEqual(r["files"], ["content/c-1a2b3c4d/2026-12/01-kuhnya-na-zakaz-razmery.md"])
        meta, _ = ca.parse_front_matter((self.repo / r["files"][0]).read_text(encoding="utf-8"))
        self.assertEqual(meta["date"], "2026-12-29")
        self.assertEqual(meta["brief_sha"], hashlib.sha256(BRIEF.encode()).hexdigest()[:12])

    def test_ingest_two_topics_one_missing_answer_is_pending(self):
        self.two_topics()
        self.prepare(2)
        self.answer()
        r = self.ingest()
        self.assertEqual([a["slug"] for a in r["articles"]], ["kuhnya-na-zakaz-razmery"])
        self.assertEqual(r["pending"], ["kuhnya-zamer"])
        self.assertIn("Ответа еще нет: kuhnya-zamer", ga.ingest_report(r))

    def test_ingest_report_has_author_no_price(self):
        self.prepare()
        self.answer()
        r = self.ingest(model="Sonnet 5.5", effort="high", url="https://claude.ai/code/session_x")
        text = ga.ingest_report(r)
        self.assertIn("тред Claude Sonnet 5.5, уровень вычислений high", text)
        self.assertIn("https://claude.ai/code/session_x", text)
        self.assertIn("kuhnya-na-zakaz-razmery", text)
        self.assertNotRegex(text.lower(), r"цена|токен|usd|руб")

    def test_ingest_notes_model_for_hard_topics(self):
        self.plan(["upd\tкухня на заказ размеры\tобучение\tтаблица размеров кухонных модулей и порядок замера\t"
                   "обновление /kuhni\t/kuhni\tнет данных\tнет"])
        self.prepare()
        self.answer("upd")
        self.assertTrue(any("нужен Opus high" in n for n in self.ingest(model="Sonnet 5.5")["notes"]))
        for f in self.repo.rglob("01-upd.md"):
            f.unlink()
        self.assertFalse(any("Opus" in n for n in self.ingest(model="Opus 5.5")["notes"]))

    def test_ingest_check_errors_give_exit_code_1(self):
        self.prepare()
        self.answer(text=ANSWER.replace(TITLE, "Короткий"))
        with mock.patch.object(ga, "today_moscow", return_value=TODAY), redirect_stdout(io.StringIO()) as so:
            code = ga.main(["ingest", "--repo", str(self.repo), "--task", str(self.task_path), "--answers", str(self.ans),
                            "--model", "Sonnet 5.5", "--effort", "high", "--thread-url", "https://claude.ai/code/x",
                            "--out", str(self.out)])
        self.assertEqual(code, 1)
        self.assertIn("БЛОК", so.getvalue())
        self.assertIn("БЛОК", (self.out / "report.md").read_text(encoding="utf-8"))

    # --- ingest: формат ответа ---
    def test_ingest_rejects_bad_format_and_writes_nothing(self):
        self.two_topics()
        self.prepare(2)
        self.answer()
        for bad in ("Просто текст без заголовка\n" * 20, "# Заголовок\nнет описания\n" + "слово " * 80,
                    "# Заголовок\nОписание: коротко\n\nмало"):
            self.answer("kuhnya-zamer", bad)
            before = self.tree()
            with self.assertRaises(ga.GenError) as cm:
                self.ingest()
            self.assertIn("kuhnya-zamer", str(cm.exception))
            self.assertEqual(self.tree(), before)  # и годный ответ первой темы не записан

    def test_ingest_answers_dir_hygiene(self):
        self.prepare()
        with self.assertRaises(ga.GenError):  # пустой каталог
            self.ingest()
        self.answer()
        (self.ans / "chuzhaya-tema.md").write_text(ANSWER, encoding="utf-8")  # такой темы нет в задании
        with self.assertRaises(ga.GenError):
            self.ingest()
        (self.ans / "chuzhaya-tema.md").unlink()
        (self.ans / "sub").mkdir()
        with self.assertRaises(ga.GenError):
            self.ingest()
        (self.ans / "sub").rmdir()
        (self.ans / "kuhnya-na-zakaz-razmery.txt").write_text("x", encoding="utf-8")
        with self.assertRaises(ga.GenError):
            self.ingest()
        (self.ans / "kuhnya-na-zakaz-razmery.txt").unlink()
        big = self.ans / "kuhnya-na-zakaz-razmery.md"
        big.write_text(ANSWER + "а" * ga.MAX_ANSWER_BYTES, encoding="utf-8")
        with self.assertRaises(ga.GenError):
            self.ingest()
        big.unlink()
        secret = self.repo / "secret.md"
        secret.write_text(ANSWER, encoding="utf-8")
        os.symlink(secret, big)  # ответ-ссылка не читается
        with self.assertRaises(ga.GenError):
            self.ingest()
        big.unlink()
        with self.assertRaises(ga.GenError):
            ga.ingest(self.repo, self.task_path, self.repo / "net-takogo", None, "Sonnet 5.5", "high", "https://claude.ai/x", today=TODAY)

    def test_ingest_requires_author_fields(self):
        self.prepare()
        self.answer()
        for kw in ({"model": "Sonnet\n## Блок"}, {"model": ""}, {"effort": "ultra"}, {"url": "http://claude.ai/x"},
                   {"url": "https://x.ru/ a"}, {"url": "https://x.ru/<b>"}):
            before = self.tree()
            with self.assertRaises(ga.GenError, msg=kw):
                self.ingest(**kw)
            self.assertEqual(self.tree(), before)

    # --- ingest: не перезаписывает и не доверяет заданию ---
    def test_ingest_never_overwrites(self):
        self.prepare()
        self.answer()
        target = self.repo / json.loads(self.task_path.read_text(encoding="utf-8"))["topics"][0]["file"]
        target.parent.mkdir()
        target.write_text("чужой текст\n", encoding="utf-8")
        with self.assertRaises(ga.GenError):
            self.ingest()
        self.assertEqual(target.read_text(encoding="utf-8"), "чужой текст\n")

    def test_ingest_number_taken_after_prepare(self):
        self.prepare()
        self.answer()
        month = self.cdir / "2026-12"
        month.mkdir()
        (month / "01-drugaya.md").write_text("---\ntitle: x\ndate: 2026-12-20\n---\nтекст\n", encoding="utf-8")
        with self.assertRaises(ga.GenError) as cm:
            self.ingest()
        self.assertIn("номер 01", str(cm.exception))

    def test_ingest_rejects_edited_task_by_digest(self):
        self.prepare()
        self.answer()
        t = json.loads(self.task_path.read_text(encoding="utf-8"))
        t["topics"][0]["slug"] = "chuzhoj"
        self.task_path.write_text(json.dumps(t, ensure_ascii=False), encoding="utf-8")
        with self.assertRaises(ga.GenError) as cm:
            self.ingest()
        self.assertIn("отпечаток", str(cm.exception))
        self.assertNotIn("content/c-1a2b3c4d/2026-12", "".join(self.tree()))

    def test_ingest_rejects_forged_task_even_with_new_digest(self):
        """Тред пересчитал отпечаток: поля все равно сверяются с планом, брифом и файлами клиента."""
        self.prepare()
        self.answer()
        good = self.task_path.read_text(encoding="utf-8")
        forged = {
            "slug вне плана": lambda t: t["topics"][0].update(slug="chuzhoj"),
            "путь вне клиента": lambda t: t["topics"][0].update(file="content/c-other/2026-12/01-kuhnya-na-zakaz-razmery.md"),
            "путь наверх": lambda t: t["topics"][0].update(file="content/c-1a2b3c4d/2026-12/../../../x/01-kuhnya-na-zakaz-razmery.md"),
            "путь в plan": lambda t: t["topics"][0].update(file="content/c-1a2b3c4d/plan.tsv"),
            "путь в бриф": lambda t: t["topics"][0].update(file="content/c-1a2b3c4d/brief-public.md"),
            "другой slug в имени": lambda t: t["topics"][0].update(file="content/c-1a2b3c4d/2026-12/01-drugoj.md"),
            "месяц не по дате": lambda t: t["topics"][0].update(file="content/c-1a2b3c4d/2027-01/01-kuhnya-na-zakaz-razmery.md"),
            "абсолютный путь": lambda t: t["topics"][0].update(file="/tmp/01-kuhnya-na-zakaz-razmery.md"),
            "клиент другой": lambda t: t.update(client="c-other"),
            "клиент с ..": lambda t: t.update(client=".."),
            "карточка другая": lambda t: t["topics"][0]["card"].update(asset="выдуманный актив статьи другой"),
            "дата раньше окна": lambda t: t["topics"][0].update(date="2026-12-16"),
            "дата вчера": lambda t: t["topics"][0].update(date="2026-12-10"),
            "start не позже prepare": lambda t: t.update(start=t["today"]),
            "per_day 5": lambda t: t.update(per_day=5),
            "дубль темы": lambda t: t["topics"].append(dict(t["topics"][0])),
            "бриф другой": lambda t: t.update(brief_sha="000000000000"),
            "версия": lambda t: t.update(version=2),
        }
        for name, mutate in forged.items():
            self.task_path.write_text(good, encoding="utf-8")
            self.retask(mutate)
            before = self.tree()
            with self.assertRaises(ga.GenError, msg=name):
                self.ingest()
            self.assertEqual(self.tree(), before, name)

    def test_ingest_rejects_date_that_is_no_longer_in_the_future(self):
        """Тред писал дольше окна: дата задания уже наступила, клиент не успеет согласовать статью."""
        self.prepare()
        self.answer()
        with self.assertRaises(ga.GenError) as cm:
            self.ingest(today=dt.date(2026, 12, 22))
        self.assertIn("не в будущем", str(cm.exception))
        self.assertTrue(self.ingest(today=dt.date(2026, 12, 21))["articles"])

    def test_ingest_rejects_topic_absent_from_plan_even_with_matching_answer(self):
        """Тред подделал задание целиком (тема, путь, ответ, отпечаток), но темы нет в plan.tsv клиента."""
        self.prepare()
        (self.ans / "chuzhoj.md").write_text(ANSWER, encoding="utf-8")

        def mutate(t):
            t["topics"][0].update(slug="chuzhoj", file="content/c-1a2b3c4d/2026-12/01-chuzhoj.md")
        self.retask(mutate)
        with self.assertRaises(ga.GenError) as cm:
            self.ingest()
        self.assertIn("нет в plan.tsv", str(cm.exception))
        self.assertFalse(any(p.name.endswith("chuzhoj.md") for p in (self.repo / "content").rglob("*.md")))

    def test_ingest_rejects_shared_number_between_topics_of_one_task(self):
        """Приемка PR 595: подделанное задание с одним номером у двух тем одного месяца; 01 и 001 это один номер."""
        self.two_topics()
        self.prepare(2)
        self.answer()
        self.answer("kuhnya-zamer", ANSWER.replace("Кухня на заказ", "Замер кухни"))
        for second in ("01-kuhnya-zamer", "001-kuhnya-zamer"):
            self.retask(lambda t, second=second: t["topics"][1].update(file=f"content/c-1a2b3c4d/2026-12/{second}.md"))
            before = self.tree()
            with self.assertRaises(ga.GenError, msg=second) as cm:
                self.ingest()
            self.assertIn("номер", str(cm.exception))
            self.assertEqual(self.tree(), before)
            self.prepare(2)  # заново, чтобы следующий вариант правил исходное задание
        month = self.cdir / "2026-12"
        month.mkdir(exist_ok=True)
        (month / "001-old.md").write_text("---\ntitle: x\ndate: 2026-12-30\n---\nтекст\n", encoding="utf-8")
        with self.assertRaises(ga.GenError):  # 01 против лежащего 001
            self.ingest()

    def test_ingest_rejects_far_future_date_and_unsafe_notes(self):
        self.prepare()
        self.answer()
        good = self.task_path.read_text(encoding="utf-8")
        self.retask(lambda t: t["topics"][0].update(date="2099-01-05",
                    file="content/c-1a2b3c4d/2099-01/01-kuhnya-na-zakaz-razmery.md"))
        with self.assertRaises(ga.GenError) as cm:
            self.ingest()
        self.assertIn("дальше", str(cm.exception))
        for note in ("строка\n## заголовок", "![x](https://evil.example/a.png)", "см. [тут](x)", "http://evil.example", 5, "a" * 601):
            self.task_path.write_text(good, encoding="utf-8")
            self.retask(lambda t, note=note: t["notes"].append(note))
            with self.assertRaises(ga.GenError, msg=str(note)[:20]) as cm:
                self.ingest()
            self.assertIn("заметка", str(cm.exception))
        self.task_path.write_text(good, encoding="utf-8")
        self.retask(lambda t: t["notes"].append("med: ymyl «медицина», нет строки «Специалист: <роль>»; тема пропущена (docs/CONTENT-QUALITY.md)"))
        self.assertTrue(self.ingest()["articles"])  # обычная заметка prepare проходит

    def test_ingest_rejects_changed_brief_plan_or_new_article(self):
        self.prepare()
        self.answer()
        good_plan = (self.cdir / "plan.tsv").read_text(encoding="utf-8")
        (self.cdir / "plan.tsv").write_text(good_plan.replace("таблица размеров", "таблица габаритов"), encoding="utf-8")
        with self.assertRaises(ga.GenError) as cm:
            self.ingest()
        self.assertIn("план изменился", str(cm.exception))
        (self.cdir / "plan.tsv").write_text(good_plan, encoding="utf-8")
        (self.cdir / "brief-public.md").write_text(BRIEF + "\nНовая строка.\n", encoding="utf-8")
        with self.assertRaises(ga.GenError) as cm:
            self.ingest()
        self.assertIn("бриф", str(cm.exception))
        (self.cdir / "brief-public.md").write_text(BRIEF, encoding="utf-8")
        month = self.cdir / "2026-12"
        month.mkdir()
        (month / "07-kuhnya-na-zakaz-razmery.md").write_text("---\ntitle: x\ndate: 2026-12-25\n---\nтекст\n", encoding="utf-8")
        with self.assertRaises(ga.GenError) as cm:
            self.ingest()
        self.assertIn("уже есть", str(cm.exception))

    def test_ingest_month_dir_symlink_is_refused(self):
        self.prepare()
        self.answer()
        elsewhere = self.repo / "elsewhere"
        elsewhere.mkdir()
        os.symlink(elsewhere, self.cdir / "2026-12")
        with self.assertRaises(ga.GenError) as cm:
            self.ingest()
        self.assertIn("каталог месяца", str(cm.exception))
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_ingest_second_round_takes_pending_topic_and_refuses_the_first_again(self):
        self.two_topics()
        task = self.prepare(2)
        self.answer()
        r1 = self.ingest()
        self.assertEqual(r1["pending"], ["kuhnya-zamer"])
        (self.ans / "kuhnya-na-zakaz-razmery.md").unlink()
        self.answer("kuhnya-zamer", ANSWER.replace("Кухня на заказ", "Замер кухни"))
        r2 = self.ingest()
        self.assertEqual(r2["files"], [task["topics"][1]["file"]])
        self.assertEqual(r2["pending"], ["kuhnya-na-zakaz-razmery"])  # первая уже лежит, ответа на нее во втором круге нет
        self.answer()  # повторный ответ на уже принятую тему: статья не перезаписывается
        before = (self.repo / task["topics"][0]["file"]).read_bytes()
        with self.assertRaises(ga.GenError):
            self.ingest()
        self.assertEqual((self.repo / task["topics"][0]["file"]).read_bytes(), before)

    def test_ingest_per_day_limit_counts_existing_articles(self):
        self.prepare()
        self.answer()
        month = self.cdir / "2026-12"
        month.mkdir()
        for n in (5, 6):  # на дату задания (2026-12-22) уже две статьи
            (month / f"0{n}-x{n}.md").write_text("---\ntitle: x\ndate: 2026-12-22\n---\nтекст\n", encoding="utf-8")
        with self.assertRaises(ga.GenError) as cm:
            self.ingest()
        self.assertIn("предел в день", str(cm.exception))

    def test_ingest_refuses_month_filled_after_prepare(self):
        self.prepare()
        self.answer()
        month = self.cdir / "2026-12"
        month.mkdir()
        (month / "05-x5.md").write_text("---\ntitle: x\ndate: 2026-12-30\n---\nтекст\n", encoding="utf-8")
        pages = self.cdir / "site-pages.tsv"
        pages.write_text("# month_cap=1\n", encoding="utf-8")
        with self.assertRaisesRegex(ga.GenError, "потолок месяца"):
            self.ingest()
        pages.write_text("# month_cap=2\n", encoding="utf-8")
        self.ingest()

    def test_ingest_rolls_back_partial_write(self):
        self.two_topics()
        self.prepare(2)
        self.answer()
        self.answer("kuhnya-zamer", ANSWER.replace("Кухня на заказ", "Замер кухни"))
        real = ga.render
        calls = []

        def second_fails(*a, **k):
            calls.append(1)
            if len(calls) == 2:
                raise ga.GenError("сбой записи")
            return real(*a, **k)
        before = self.tree()
        with mock.patch.object(ga, "render", second_fails), self.assertRaises(ga.GenError):
            self.ingest()
        self.assertEqual([t for t in self.tree() if t.endswith(".md") and "/2026-" in t], [t for t in before if t.endswith(".md") and "/2026-" in t])

    def test_ingest_race_on_second_file_keeps_foreign_file_and_rolls_back_ours(self):
        """Файл второй темы появился между проверкой и записью: наш первый файл откатывается, чужой остается."""
        self.two_topics()
        task = self.prepare(2)
        self.answer()
        self.answer("kuhnya-zamer", ANSWER.replace("Кухня на заказ", "Замер кухни"))
        second = self.repo / task["topics"][1]["file"]
        real = ga.render
        calls = []

        def racer(*a, **k):
            calls.append(1)
            if len(calls) == 2:
                second.parent.mkdir(exist_ok=True)
                second.write_text("чужой\n", encoding="utf-8")
            return real(*a, **k)
        with mock.patch.object(ga, "render", racer), self.assertRaises(ga.GenError):
            self.ingest()
        self.assertEqual(second.read_text(encoding="utf-8"), "чужой\n")
        self.assertFalse((self.repo / task["topics"][0]["file"]).exists())

    def test_ingest_does_not_touch_other_clients(self):
        other = self.repo / "content" / "c-9z9z9z9z"
        other.mkdir()
        (other / "brief-public.md").write_text("чужой бриф\n", encoding="utf-8")
        snap = (other / "brief-public.md").read_bytes()
        self.prepare()
        self.answer()
        r = self.ingest()
        self.assertTrue(all(f.startswith("content/c-1a2b3c4d/") for f in r["files"]))
        self.assertEqual((other / "brief-public.md").read_bytes(), snap)
        self.assertEqual(sorted(p.name for p in other.iterdir()), ["brief-public.md"])

    # --- командная строка ---
    def test_cli_prepare_and_ingest_via_script_flags(self):
        script = Path(ga.__file__)
        env = {k: v for k, v in os.environ.items() if k != "AI_KEY"}
        cmd = [sys.executable, "-E", "-s", str(script)]
        p = subprocess.run(cmd + ["prepare", "--repo", str(self.repo), "--client", "c-1a2b3c4d", "--out", str(self.out)],
                           capture_output=True, text=True, env=env)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue((self.out / "task.md").is_file())
        self.assertIn("[system]", (self.out / "task.md").read_text(encoding="utf-8"))
        self.answer()
        p = subprocess.run(cmd + ["ingest", "--repo", str(self.repo), "--task", str(self.out / "task.json"), "--answers",
                                  str(self.ans), "--model", "Sonnet 5.5", "--effort", "high", "--thread-url",
                                  "https://claude.ai/code/x", "--out", str(self.out)],
                           capture_output=True, text=True, env=env)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        files = (self.out / "files.txt").read_text(encoding="utf-8").split()
        self.assertEqual(len(files), 1)
        self.assertTrue((self.repo / files[0]).is_file())

    def test_cli_prepare_limits_and_errors(self):
        for args in (["--max-articles", "4"], ["--max-articles", "0"], ["--per-day", "3"], ["--start", "вчера"],
                     ["--config", str(self.repo / "net.toml")]):
            with redirect_stderr(io.StringIO()):
                code = ga.main(["prepare", "--repo", str(self.repo), "--client", "c-1a2b3c4d", "--out", str(self.out)] + args)
            self.assertEqual(code, 1, args)
        self.assertFalse(self.task_path.exists())

    def test_legacy_invocation_without_subcommand_still_runs_paid_path(self):
        with mock.patch.dict("os.environ", {"AI_KEY": ""}), redirect_stderr(io.StringIO()):
            code = ga.main(["--repo", str(self.repo), "--client", "c-1a2b3c4d", "--out", str(self.out)])
        self.assertEqual(code, 1)
        self.assertIn("AI_KEY", (self.out / "report.md").read_text(encoding="utf-8"))


class ExecutorSelection(Base):
    def budget(self, topics=2, inp=1000, out=ga.MAX_TOKENS, pin="1", pout="2", cap="1", confirmed=True, floor=1000):
        return ga.router_budget(topics, inp, out, pin, pout, cap, confirmed, min_input_tokens=floor)

    def args(self, **over):
        opts = {"model": "google/gemini-3.8-flash", "input-tokens": "20000", "output-tokens": str(ga.MAX_TOKENS),
                "input-rub-per-million": "1", "output-rub-per-million": "2", "budget-rub": "1", **over}
        flat = [x for k, v in opts.items() for x in ("--" + k, v)]
        return ["router-dry-run", "--repo", str(self.repo), "--client", "c-1a2b3c4d", "--out", str(self.out),
                "--executor", "routerai", *flat, "--confirm-budget"]

    def router_main(self, argv):
        err = io.StringIO()
        with mock.patch.object(ga, "Router", side_effect=AssertionError("Router")), \
                redirect_stdout(io.StringIO()), redirect_stderr(err):
            code = ga.main(argv)
        return code, err.getvalue()

    def floor(self):
        return ga.input_token_floor(ga.prepare(self.repo, "c-1a2b3c4d", 1, None, facts=False)["topics"])

    def test_router_budget_limits(self):
        b = self.budget()
        self.assertEqual(b["max_requests"], 4)
        for bad in [{"cap": "0.001"}, {"pin": "NaN"}, {"pin": "Infinity"}, {"cap": "Infinity"}, {"pin": "1e999999"},
                    {"confirmed": False}, {"topics": 0}, {"inp": 0, "floor": 0}, {"out": 0}, {"inp": 999},
                    {"out": ga.MAX_TOKENS - 1}]:
            with self.subTest(bad=bad), self.assertRaises(ga.GenError):
                self.budget(**bad)

    def test_input_floor_is_bytes_of_largest_topic(self):
        small, big = [{"role": "user", "content": "a"}], [{"role": "user", "content": "я" * 500}]
        size = len(json.dumps(big, ensure_ascii=False).encode("utf-8"))
        self.assertEqual(ga.input_token_floor([{"messages": small}, {"messages": big}]), size + ga.MESSAGE_OVERHEAD)
        self.assertGreater(size, 1000)

    def test_router_dry_run_rejects_understated_token_limits(self):
        floor = self.floor()
        self.assertGreater(floor, ga.MESSAGE_OVERHEAD)
        for over, flag in [({"input-tokens": "1", "output-tokens": "1", "budget-rub": "0.01"}, "--input-tokens"),
                           ({"input-tokens": str(floor - 1)}, "--input-tokens"),
                           ({"output-tokens": str(ga.MAX_TOKENS - 1)}, "--output-tokens")]:
            with self.subTest(over=over):
                code, err = self.router_main(self.args(**over))
                self.assertEqual(code, 1)
                self.assertIn(flag, err)
                self.assertFalse(self.out.exists())
        self.assertEqual(self.router_main(self.args(**{"input-tokens": str(floor)}))[0], 0)

    def test_router_dry_run_never_calls_router_and_keeps_claude_task(self):
        self.out.mkdir()
        (self.out / "task.json").write_text("задание Claude", encoding="utf-8")
        self.assertEqual(self.router_main(self.args())[0], 0)
        self.assertEqual((self.out / "task.json").read_text(encoding="utf-8"), "задание Claude")
        path = self.out / "router-task.json"
        task = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(task["executor"], "routerai")
        self.assertEqual(task["router_dry_run"]["max_requests"], ga.REQUESTS_PER_ARTICLE)
        with self.assertRaisesRegex(ga.GenError, "RouterAI"):
            ga.load_task(path)

    def test_load_task_rejects_each_router_mark(self):
        path = self.repo / "task.json"
        for mark in ({"executor": "routerai"}, {"router_dry_run": {}}):
            task = ga.prepare(self.repo, "c-1a2b3c4d", 1, None)
            task.update(mark)
            task["digest"] = ga.task_digest(task)
            path.write_text(json.dumps(task, ensure_ascii=False), encoding="utf-8")
            with self.subTest(mark=mark), self.assertRaisesRegex(ga.GenError, "RouterAI"):
                ga.load_task(path)

    def test_prepare_rejects_router(self):
        code, _ = self.router_main(["prepare", "--repo", str(self.repo), "--client", "c-1a2b3c4d",
                                    "--out", str(self.out), "--executor", "routerai"])
        self.assertEqual(code, 1)

    def test_router_dry_run_rejects_unapproved_models(self):
        for model in ("other-model", "gemini-..-flash", "google/gemini-3.8-flash-lite", "gemini-3.8-flash-preview"):
            with self.subTest(model=model):
                self.assertEqual(self.router_main(self.args(model=model))[0], 1)


if __name__ == "__main__":
    unittest.main()
