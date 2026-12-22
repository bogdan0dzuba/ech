"""Линия mypy (scripts/mypy_baseline.py): падает на новых ошибках, не на старых, и не зеленеет, когда mypy не отработал.

Без mypy и зависимостей: вывод подставной, сам mypy гоняет задание CI backend-types.
"""
import collections
import contextlib
import io
import re
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

import mypy_baseline as b

ROOT = Path(__file__).resolve().parent.parent
OLD = 'echo_api/a.py:10: error: Item "None" of "Client | None" has no attribute "id"  [union-attr]'
NOTE = "echo_api/a.py:11: note: See https://example.invalid/mypy"
OTHER = "echo_api/b.py:3: error: Need type annotation for \"x\"  [var-annotated]"


def out(*lines):
    n = sum(": error: " in s for s in lines)
    tail = "Found %d errors in 1 file (checked 2 source files)" % n if n else "Success: no issues found in 2 source files"
    return (1 if n else 0), "\n".join((*lines, tail)) + "\n"


class BaselineTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.file = Path(d.name) / "baseline.txt"
        patch = mock.patch.object(b, "BASELINE", self.file)
        patch.start()
        self.addCleanup(patch.stop)

    def run_main(self, result, *argv):
        buf = io.StringIO()
        with mock.patch.object(b, "run_mypy", return_value=result), contextlib.redirect_stdout(buf):
            code = b.main(list(argv))
        return code, buf.getvalue()

    def record(self, *lines):
        self.assertEqual(self.run_main(out(*lines), "--reset")[0], 0)

    def keys(self):
        return b.read_baseline()

    def test_known_errors_pass_even_when_line_moves(self):
        self.record(OLD, NOTE, OTHER)
        self.assertEqual(sum(self.keys().values()), 2)
        self.assertEqual(self.run_main(out(OLD.replace(":10:", ":999:"), NOTE, OTHER))[0], 0)

    def test_new_error_fails_and_is_named(self):
        self.record(OLD)
        for new in (OTHER, OLD.replace("a.py", "c.py"), OLD.replace('"id"', '"slug"'), OLD.replace("union-attr", "misc")):
            code, text = self.run_main(out(OLD, new))
            self.assertEqual(code, 1, new)
            self.assertIn(new, text)

    def test_second_identical_error_is_new(self):
        self.record(OLD)
        code, text = self.run_main(out(OLD, OLD.replace(":10:", ":20:")))
        self.assertEqual(code, 1)
        self.assertIn("Новые ошибки типов: 1.", text)

    def test_swap_of_errors_is_new(self):
        self.record(OLD)
        self.assertEqual(self.run_main(out(OTHER))[0], 1)

    def test_line_reference_inside_message_is_ignored(self):
        msg = 'echo_api/a.py:40: error: Name "x" already defined on line 12  [no-redef]'
        self.record(msg)
        self.assertEqual(self.run_main(out(msg.replace("line 12", "line 13")))[0], 0)

    def test_fixed_error_passes_and_update_only_removes(self):
        self.record(OLD, OTHER)
        code, text = self.run_main(out(OLD))
        self.assertEqual(code, 0)
        self.assertIn("--update", text)
        new = OLD.replace("a.py", "new.py")
        self.assertEqual(self.run_main(out(OLD, new), "--update")[0], 1)
        self.assertEqual(list(self.keys().elements()), [b.parse(*out(OLD))[0][0]])

    def test_clean_run_and_empty_baseline(self):
        self.record()
        self.assertEqual(self.keys(), collections.Counter())
        self.assertEqual(self.run_main(out())[0], 0)
        self.assertEqual(self.run_main(out(OLD))[0], 1)

    def test_broken_mypy_is_not_green_and_keeps_baseline(self):
        self.record(OLD)
        before = self.file.read_bytes()
        tail = "Found 1 errors in 1 file (checked 2 source files)"
        for result in (
            (2, "echo_api/a.py:1: error: invalid syntax  [syntax]\nFound 1 error in 1 file (errors prevented further checking)\n"),
            (1, "/usr/bin/python: No module named mypy\n"),
            (-9, ""),
            (2, "Success: no issues found in 2 source files\n"),
            (-9, "Success: no issues found in 2 source files\n"),
            (2, OLD + "\nFound 1 error in 1 file (checked 2 source files)\n"),
            (0, ""),
            (1, OLD + "\n"),
            (1, OLD + "\n" + OTHER + "\n" + tail),
            (1, "Traceback (most recent call last):\n" + OLD + "\n" + tail),
            (0, OLD + "\n" + tail),
            (1, "Success: no issues found in 2 source files"),
        ):
            for argv in ((), ("--update",), ("--reset",)):
                self.assertEqual(self.run_main(result, *argv)[0], 2, (result, argv))
                self.assertEqual(self.file.read_bytes(), before, (result, argv))

    def test_no_baseline_file_and_unknown_argument(self):
        self.assertEqual(self.run_main(out(OLD))[0], 2)
        self.assertFalse(self.file.exists())
        self.assertEqual(self.run_main(out(OLD), "--upadte")[0], 2)


class CommandTest(unittest.TestCase):
    def test_mypy_is_called_without_relaxing_flags(self):
        done = mock.Mock(returncode=1, stdout="out\n", stderr="err\n")
        env = {"MYPYPATH": "x", "MYPY_FORCE_COLOR": "1", "FORCE_COLOR": "1", "KEEP": "y"}
        with mock.patch.dict(b.os.environ, env), mock.patch.object(b.subprocess, "run", return_value=done) as run:
            self.assertEqual(b.run_mypy(), (1, "out\nerr\n"))
        args, kwargs = run.call_args
        self.assertEqual(args[0], [sys.executable, "-m", "mypy", "--config-file", "pyproject.toml", "--no-pretty",
                                   "--no-color-output", "--show-error-codes", "--hide-column-numbers",
                                   "--hide-error-context", "--error-summary"])
        self.assertEqual(kwargs["cwd"], ROOT / "app")
        self.assertEqual(kwargs["env"]["KEEP"], "y")
        self.assertFalse({"MYPYPATH", "MYPY_FORCE_COLOR", "FORCE_COLOR"} & set(kwargs["env"]))


class RepositoryTest(unittest.TestCase):
    def test_no_file_turns_the_check_off(self):
        """Директива в файле гасит весь модуль мимо линии: `# mypy: ...`, отдельная строка `# type: ignore`,
        no_type_check и файл .pyi рядом с модулем. Точечный `# type: ignore` в конце строки кода виден в diff."""
        off = re.compile(r"^\s*#\s*(mypy\s*:|type\s*:\s*ignore)|\bno_type_check\b")
        for line in ("# mypy: ignore-errors", '# mypy: disable-error-code="misc"', "  # type: ignore", "@typing.no_type_check"):
            self.assertRegex(line, off)
        self.assertNotRegex("x = f()  # type: ignore[arg-type]", off)
        base = ROOT / "app" / "echo_api"
        files = sorted(base.rglob("*.py"))
        self.assertGreater(len(files), 200)
        found = ["%s:%d" % (p.relative_to(ROOT), n) for p in files
                 for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1) if off.search(line)]
        self.assertEqual(found, [])
        self.assertEqual(list(base.rglob("*.pyi")), [])

    def test_mypy_config_is_not_relaxed(self):
        """Любое послабление (exclude, ignore_errors, overrides, disable_error_code) прячет новые ошибки от линии."""
        conf = tomllib.loads((ROOT / "app" / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertEqual(conf["tool"]["mypy"], {"python_version": "3.14", "platform": "linux", "files": ["echo_api"]})
        for name in ("mypy.ini", ".mypy.ini", "setup.cfg"):
            self.assertFalse((ROOT / "app" / name).exists(), name)

    def test_types_lock_agrees_with_app_lock(self):
        def pins(name):
            lines = (ROOT / "app" / name).read_text(encoding="utf-8").splitlines()
            return dict(s.split()[0].split("==") for s in lines if "==" in s and s[:1].isalnum())

        app, types = pins("requirements.lock"), pins("requirements-types.lock")
        self.assertIn("mypy", types)
        self.assertNotIn("mypy", app)  # на сервер не ставится
        self.assertEqual({k: v for k, v in types.items() if k in app and app[k] != v}, {})


if __name__ == "__main__":
    unittest.main()
