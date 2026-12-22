"""Карта кода (scripts/code_map.py): разбор областей, владение файлами и свежесть docs/CODE-MAP.md."""
import io
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import yaml

import code_map

AREA = """# %s

Назначение: Проверка.
Сервер: %s
Кабинет: %s
Документы: %s
Тесты: %s
"""


def repo(root, areas, server=(), web=(), tests=(), docs=("A.md",)):
    for rel in (["app/echo_api/%s.py" % n for n in server] + ["web/src/" + n for n in web]
                + ["app/tests/%s.py" % n for n in tests] + ["docs/" + d for d in docs]):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text("", encoding="utf-8")
    for d in ("app/echo_api", "app/tests", "web/src", "docs/code-map"):
        (root / d).mkdir(parents=True, exist_ok=True)
    for slug, (srv, scr, doc, tst) in areas.items():
        (root / "docs/code-map" / (slug + ".md")).write_text(AREA % (slug, srv, scr, doc, tst), encoding="utf-8")


class CodeMapTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def problems(self):
        return code_map.problems(code_map.load(self.root), self.root)

    def test_exact_name_wins_over_prefix(self):
        repo(self.root, {"a": ("`site_*`", "-", "-", "-"), "b": ("`site_off`", "-", "-", "-")},
             server=("site_off", "site_plan"))
        self.assertEqual(self.problems(), ([], []))

    def test_two_prefixes_on_one_file_is_error(self):
        repo(self.root, {"a": ("`site_*`", "-", "-", "-"), "b": ("`site_p*`", "-", "-", "-")}, server=("site_plan",))
        self.assertIn("две области у Сервер site_plan: a, b", self.problems()[0])

    def test_dead_pattern_and_missing_doc_are_errors(self):
        repo(self.root, {"a": ("`gone`", "`screens/Gone*`", "`B.md`", "`test_gone`")})
        errors = self.problems()[0]
        self.assertEqual(len(errors), 4, errors)

    def test_new_file_is_listed_but_not_error(self):
        repo(self.root, {"a": ("`one`", "-", "-", "-")}, server=("one", "two"), web=("screens/New.tsx",))
        errors, unlisted = self.problems()
        self.assertEqual(errors, [])
        self.assertEqual(unlisted, ["Сервер: two", "Кабинет: screens/New.tsx"])

    def test_prefix_does_not_cross_directories(self):
        repo(self.root, {"a": ("-", "`s*`", "-", "-")}, web=("s.ts", "screens/brief.ts"))
        self.assertEqual(self.problems()[1], ["Кабинет: screens/brief.ts"])

    def test_web_filters_come_from_patterns_not_from_tree(self):
        repo(self.root, {"a": ("-", "`admin/Team.*` `screens/Login*` `screens/articles/` `admin/a.css`", "-", "-")})
        self.assertEqual(code_map.web_tests(code_map.load(self.root)[0]),
                         ["src/admin/Team.", "src/screens/Login", "src/screens/articles/"])

    def build(self):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return code_map.main([], self.root)

    def check_cli(self):
        out = io.StringIO()
        with redirect_stdout(out):
            return code_map.main(["--check"], self.root), out.getvalue()

    def test_stale_map_fails_check(self):
        repo(self.root, {"a": ("`one`", "-", "-", "-")}, server=("one",))
        self.assertTrue(code_map.check(self.root))
        self.assertEqual(self.build(), 0)
        self.assertEqual(code_map.check(self.root), [])
        with (self.root / code_map.MAP).open("a", encoding="utf-8") as f:
            f.write("x\n")
        self.assertEqual(self.check_cli()[0], 1)

    def test_foreign_change_warns_but_does_not_fail(self):
        repo(self.root, {"a": ("`one`", "`screens/Sec*` `analysis.*`", "`A.md`", "-"), "b": ("`two*`", "-", "-", "-")},
             server=("one",), web=("screens/Sec.tsx", "analysis.ts"))
        (self.root / "app/echo_api/two.py").write_text("", encoding="utf-8")
        self.build()
        (self.root / "web/src/screens/Sec.test.tsx").write_text("", encoding="utf-8")
        (self.root / "web/src/analysis.ts").rename(self.root / "web/src/stages.ts")
        (self.root / "docs/A.md").unlink()
        rc, out = self.check_cli()
        self.assertEqual(rc, 0, out)
        self.assertIn("::warning::карта кода: шаблон без файлов: a: Кабинет `analysis.*`", out)
        self.assertIn("::warning::карта кода: a: нет документа docs/A.md", out)

    def test_build_returns_error_code_on_bad_pattern(self):
        for server, note in (("`gone`", "шаблон без файлов"), ("finance/", "вне обратных кавычек")):
            repo(self.root, {"a": (server, "-", "-", "-")})
            err = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(err):
                self.assertEqual(code_map.main([], self.root), 1)
            self.assertIn(note, err.getvalue())

    def test_unlisted_prints_notes_and_files(self):
        repo(self.root, {"a": ("`gone`", "-", "-", "-")}, server=("one",))
        out = io.StringIO()
        with redirect_stdout(out):
            code_map.main(["--unlisted"], self.root)
        self.assertIn("шаблон без файлов", out.getvalue())
        self.assertIn("Сервер: one", out.getvalue())

    def test_too_long_map_is_error(self):
        repo(self.root, {"a": ("-", "-", "-", "-")})
        self.build()
        limit, code_map.LIMIT = code_map.LIMIT, 3
        self.addCleanup(setattr, code_map, "LIMIT", limit)
        self.assertEqual(code_map.check(self.root), ["карта длиннее 3 строк"])

    def test_pattern_without_backticks_is_error(self):
        for i, key in enumerate(("Сервер", "Кабинет", "Документы", "Тесты")):
            values = ["-"] * 4
            values[i] = "finance/"
            repo(self.root, {"a": tuple(values)})
            self.assertIn("a: %s: вне обратных кавычек: finance/" % key, code_map.check(self.root))

    def test_broken_area_file_is_error(self):
        repo(self.root, {"a": ("-", "-", "-", "-")})
        path = self.root / "docs/code-map/a.md"
        good = path.read_text(encoding="utf-8")
        for bad in (good.replace("# a", "a"), good.replace("Сервер: -\n", ""), good.replace("Сервер: -", "Сервер: "),
                    good + "Сервер: -\n"):
            path.write_text(bad, encoding="utf-8")
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                code_map.load(self.root)

    def test_unknown_argument(self):
        with redirect_stdout(io.StringIO()):
            self.assertEqual(code_map.main(["--chek"]), 2)


class CiStepTests(unittest.TestCase):
    """Шаг ci.yml: устаревшая карта роняет только PR, который меняет карту."""

    def step(self, event, diff_rc, check_rc):
        ci = yaml.safe_load((code_map.ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
        run = next(s["run"] for s in ci["jobs"]["public-content"]["steps"] if "code_map.py" in s.get("run", ""))
        with tempfile.TemporaryDirectory() as d:
            for name, rc in (("git", diff_rc), ("python3", check_rc)):
                (Path(d) / name).write_text("#!/bin/sh\nexit %d\n" % rc, encoding="utf-8")
                (Path(d) / name).chmod(0o755)
            env = dict(os.environ, PATH=d + os.pathsep + os.environ["PATH"], EVENT=event, BASE_REF="main")
            return subprocess.run(["bash", "-e", "-c", run], env=env, capture_output=True).returncode

    def test_step_fails_only_for_pull_request_touching_map(self):
        self.assertEqual(self.step("pull_request", 1, 1), 1)
        self.assertEqual(self.step("pull_request", 128, 1), 1)  # git не смог сравнить: строгая проверка
        self.assertEqual(self.step("pull_request", 0, 1), 0)
        self.assertEqual(self.step("push", 1, 1), 0)
        self.assertEqual(self.step("pull_request", 1, 0), 0)


if __name__ == "__main__":
    unittest.main()
