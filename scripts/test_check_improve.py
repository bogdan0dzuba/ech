"""Проверка новых заголовков до слияния (docs/PAGE-IMPROVE.md, раздел 3)."""
import contextlib
import io
import json
import re
import tempfile
import unittest
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import check_improve as ci

ROOT = Path(__file__).resolve().parents[1]
TEXT = "Размеры шкафов и техники собраны в таблицу: ширина 60 см, глубина 56 см. Сначала измерьте стену, потом выбирайте кухню."
TASK = {"id": "a", "url": "https://kuhni.example/blog/x/", "title": "Кухни", "description": "Старое", "with_description": True,
        "text": TEXT}
TITLE = "Кухни: размеры шкафов и техники в таблице"
GOOD = {"id": "a", "title": TITLE, "description": None, "sensitive": False}
TODAY = datetime.now(UTC).date()
NAME = "improve/%s.json" % TODAY
KEEP = {"id": "a", "title": "Кухни", "description": "Старое", "sensitive": False}


class Check(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.put(ci.TASKS, {"schema": 1, "tasks": [TASK, {**TASK, "id": "b"}]})

    def put(self, rel, body):
        p = self.dir / rel
        p.parent.mkdir(exist_ok=True)
        p.write_text(body if isinstance(body, str) else json.dumps(body, ensure_ascii=False), encoding="utf-8")

    def codes(self, *answers):
        self.put(NAME, {"schema": 1, "answers": list(answers)})
        return [c for _, c in ci.check(self.dir, NAME)]

    def run_main(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = ci.main([args[0], "--dir", str(self.dir), *args[1:]])
        return rc, out.getvalue()

    def test_good_and_sensitive(self):
        self.assertEqual(self.codes(GOOD, {"id": "b", "title": "", "description": None, "sensitive": True}), [])
        self.assertEqual(self.run_main("check", "--file", NAME), (0, "замечаний: 0\n"))

    def test_refusals(self):
        for over, code in (({"title": "Кухня"}, "bad_length"), ({"title": "Кухни"}, "bad_length"), ({"title": TITLE + " за 7 дней"}, "new_number"),
                           ({"title": "Лучшие кухни: размеры шкафов и техники"}, "new_claim"),
                           ({"title": "Ремонт ванной комнаты своими руками"}, "other_topic"), ({"title": 5}, "bad_value"),
                           ({"id": "z"}, "unknown_task"), ({"sensitive": "нет"}, "bad_fields"), ({"note": 1}, "bad_fields")):
            self.assertEqual(self.codes({**GOOD, **over}), [code], over)
        self.assertEqual(self.codes(GOOD, GOOD), ["repeated"])
        self.assertEqual(self.codes(), ["empty"])

    def test_wrong_file(self):
        for body in ("{", "[]", {"schema": 2, "answers": [GOOD]}, {"schema": 1, "answers": [5]}, "[" * 100000):
            self.put(NAME, body)
            self.assertEqual(ci.check(self.dir, NAME), [(NAME, "bad_json")])
        for name in ("improve/../plan.tsv", "improve/2026-12-24-0.json", "topics/2026-12-24.json", "improve/2026-12-24.json\n"):
            self.assertEqual(ci.check(self.dir, name), [(name, "bad_name")])

    def test_output_has_no_text(self):
        self.codes({**GOOD, "title": "Лучшие кухни: размеры шкафов и техники"})
        rc, out = self.run_main("check", "--file", NAME)
        self.assertEqual((rc, out), (1, "a: new_claim\nзамечаний: 1\n"))

    def answers(self):
        return json.loads((self.dir / NAME).read_text(encoding="utf-8"))["answers"]

    def test_open(self):
        self.codes(GOOD)
        self.assertEqual([t["id"] for t in json.loads(self.run_main("open")[1])], ["b"])
        self.codes(GOOD, {**GOOD, "id": "b"})
        self.assertEqual(json.loads(self.run_main("open")[1]), [])

    def test_refused_text_becomes_keep_as_is_and_the_task_is_closed(self):
        self.assertEqual(self.codes(KEEP), [])
        self.assertEqual(self.codes({**KEEP, "description": None}), ["bad_length"])  # не то же самое: обычная проверка
        bad = {**GOOD, "title": "Лучшие кухни: размеры шкафов и техники"}
        self.assertEqual(self.codes(bad, {**GOOD, "id": "b"}), ["new_claim"])
        self.assertEqual(self.run_main("keep", "--file", NAME, "--id", "a"), (0, "заменено 1 из 2\n"))
        self.assertEqual(self.answers(), [KEEP, {**GOOD, "id": "b"}])
        self.assertEqual(self.run_main("check", "--file", NAME)[0], 0)
        self.assertEqual(json.loads(self.run_main("open")[1]), [])
        self.assertEqual(self.run_main("human", "--file", NAME, "--id", "b")[0], 0)
        self.assertEqual(self.answers(), [KEEP, {**KEEP, "id": "b", "sensitive": True}])

    def test_keep_needs_a_known_answer(self):
        self.codes(GOOD)
        for args in ((), ("--id", "b"), ("--id", "a", "--id", "z")):
            self.assertEqual(self.run_main("keep", "--file", NAME, *args)[0], 1, args)
        self.assertEqual(self.run_main("keep", "--file", "plan.tsv", "--id", "a")[0], 1)
        self.assertEqual(self.answers(), [GOOD])

    def test_date_the_server_would_not_read(self):
        self.codes(GOOD)
        for day, code in ((TODAY - timedelta(days=2), None), (TODAY - timedelta(days=3), "bad_date"),
                          (TODAY + timedelta(days=1), "bad_date"), ("2026-02-30", "bad_date")):
            name = "improve/%s.json" % day
            self.put(name, {"schema": 1, "answers": [GOOD]})
            self.assertEqual([c for _, c in ci.check(self.dir, name)], [code] if code else [], day)
        self.assertEqual(ci.check(self.dir, NAME, date(2020, 1, 1)), [(NAME, "bad_date")])

    def test_names_equal_server(self):
        src = (ROOT / "app/echo_api/content_input.py").read_text(encoding="utf-8")
        self.assertIn('IMPROVE = "%s"' % ci.TASKS, src)
        src = (ROOT / "app/echo_api/publishing/improve_answers.py").read_text(encoding="utf-8")
        for name in ("2026-12-24.json", "2026-12-24-2.json", "2026-12-24-0.json", "2026-12-24-123.json", "x.json"):
            m = re.search(r'^NAME_RE = re.compile\(r"(.+)"\)$', src, re.M)
            self.assertEqual(bool(re.fullmatch(m.group(1), name)), bool(ci.FILE_RE.fullmatch("improve/" + name)), name)


if __name__ == "__main__":
    unittest.main()
