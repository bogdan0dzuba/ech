"""Карта кода (scripts/code_map.py): разбор областей, владение файлами и свежесть docs/CODE-MAP.md."""
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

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

    def test_web_test_arguments_find_tests(self):
        repo(self.root, {"a": ("-", "`admin/Team.*` `screens/Login*` `screens/Help*`", "-", "-")},
             web=("admin/Team.tsx", "admin/Team.test.tsx", "screens/LoginX.test.tsx", "screens/Help.tsx"))
        self.assertEqual(code_map.web_tests(code_map.load(self.root)[0], self.root),
                         ["src/admin/Team.test.ts*", "src/screens/Login*.test.ts*"])

    def test_stale_map_fails_check(self):
        repo(self.root, {"a": ("`one`", "-", "-", "-")}, server=("one",))
        self.assertTrue(code_map.check(self.root))
        (self.root / code_map.MAP).write_text(code_map.render(code_map.load(self.root), self.root), encoding="utf-8")
        self.assertEqual(code_map.check(self.root), [])
        with (self.root / code_map.MAP).open("a", encoding="utf-8") as f:
            f.write("x\n")
        self.assertTrue(code_map.check(self.root))

    def test_check_reports_pattern_errors_and_length(self):
        repo(self.root, {"a": ("`gone`", "-", "-", "-")})
        areas = code_map.load(self.root)
        (self.root / code_map.MAP).write_text(code_map.render(areas, self.root), encoding="utf-8")
        self.assertEqual(code_map.check(self.root), ["шаблон без файлов: a: Сервер `gone`"])
        limit, code_map.LIMIT = code_map.LIMIT, 3
        self.addCleanup(setattr, code_map, "LIMIT", limit)
        self.assertIn("карта длиннее 3 строк", code_map.check(self.root))

    def test_pattern_without_backticks_is_error(self):
        repo(self.root, {"a": ("finance/", "-", "-", "-")})
        self.assertIn("a: Сервер: вне обратных кавычек: finance/", self.problems()[0])

    def test_broken_area_file_is_error(self):
        repo(self.root, {"a": ("-", "-", "-", "-")})
        path = self.root / "docs/code-map/a.md"
        good = path.read_text(encoding="utf-8")
        for bad in (good.replace("# a", "a"), good.replace("Сервер: -\n", ""), good.replace("Сервер: -", "Сервер: "),
                    good + "Сервер: -\n"):
            path.write_text(bad, encoding="utf-8")
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                code_map.load(self.root)

    def test_exit_codes(self):
        for errors, rc in (([], 0), (["x"], 1)):
            with mock.patch.object(code_map, "check", return_value=errors), redirect_stdout(io.StringIO()):
                self.assertEqual(code_map.main(["--check"]), rc)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(code_map.main(["--chek"]), 2)


class RepositoryMapTests(unittest.TestCase):
    def test_repository_map_is_fresh_and_patterns_exist(self):
        self.assertEqual(code_map.check(), [])


if __name__ == "__main__":
    unittest.main()
