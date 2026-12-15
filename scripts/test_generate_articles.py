"""Генерация статей по плану тем (Issue #320): без сети и ключей, роутер подменяется."""
import datetime as dt
import hashlib
import io
import json
import tempfile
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
    r = {"choices": [{"message": {"content": text}}]}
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

    def test_past_date_stops_before_model(self):
        self.plan(["kuhnya-na-zakaz-razmery\tкухня на заказ размеры\t" + CARD + "\t2026-12-15"])
        with self.assertRaises(ga.GenError):
            self.run_gen([ok()])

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

    def test_explicit_model_must_exist(self):
        with self.assertRaises(ga.GenError):
            self.run_gen([ok()], model="no/such-model")
        res, _, _ = self.run_gen([ok()], model="anthropic/claude-sonnet-5.5")
        self.assertEqual(res["model"], "anthropic/claude-sonnet-5.5")

    def test_does_not_overwrite(self):
        month = self.cdir / "2026-12"
        month.mkdir()
        (month / "01-other.md").write_text("---\ndate: 2026-12-01\n---\nтекст\n", encoding="utf-8")
        res, _, _ = self.run_gen([ok()])
        self.assertTrue(res["articles"][0]["file"].endswith("/02-kuhnya-na-zakaz-razmery.md"))
        self.assertIn("2026-12-01", (month / "01-other.md").read_text(encoding="utf-8"))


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


if __name__ == "__main__":
    unittest.main()
