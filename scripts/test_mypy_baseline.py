"""mypy только на новых ошибках (scripts/mypy_baseline.py): база это main, старые ошибки проходят, новые нет, и проверка не
зеленеет, когда mypy или git не отработали.

Без mypy и зависимостей: настоящий временный репозиторий git, а вместо mypy подставной разбор строк `ERR <текст>` в файлах.
Сам mypy гоняет задание CI `backend: типы`.
"""
import contextlib
import io
import re
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

import mypy_baseline as b

ROOT = Path(__file__).resolve().parent.parent
OLD = 'Item "None" of "Client | None" has no attribute "id"  [union-attr]'
OTHER = 'Need type annotation for "x"  [var-annotated]'


def fake_mypy(app, cache):
    """Ошибка на каждую строку `ERR <текст>` в app/echo_api, вывод той же формы, что у mypy. SYNTAX: mypy не дошел до конца."""
    out = []
    for p in sorted((app / "echo_api").rglob("*.py")):
        for n, line in enumerate(p.read_text().splitlines(), 1):
            if line == "SYNTAX":
                return 2, "echo_api/x.py:1: error: invalid syntax  [syntax]\nFound 1 error in 1 file (errors prevented further checking)\n"
            if line.startswith("ERR "):
                out.append("%s:%d: error: %s" % (p.relative_to(app).as_posix(), n, line[4:]))
    n = len(out)
    out.append("Found %d errors in 1 file (checked 2 source files)" % n if n else "Success: no issues found in 2 source files")
    return (1 if n else 0), "\n".join(out) + "\n"


class CompareTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.repo = Path(d.name)
        for patch in (mock.patch.object(b, "ROOT", self.repo), mock.patch.object(b, "run_mypy", fake_mypy)):
            patch.start()
            self.addCleanup(patch.stop)
        self.git("init", "-q", "-b", "main")

    def git(self, *args):
        cmd = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false", *args]
        return subprocess.run(cmd, cwd=self.repo, check=True, capture_output=True, text=True).stdout.strip()

    def put(self, name, *lines):
        p = self.repo / "app" / "echo_api" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("".join(s + "\n" for s in lines))

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", "c")
        return self.git("rev-parse", "HEAD")

    def base(self, **files):
        for name, lines in files.items():
            self.put(name + ".py", *lines)
        return self.commit()

    def check(self, *argv):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = b.main(list(argv))
        return code, buf.getvalue()

    def test_old_errors_pass_even_when_line_moves(self):
        base = self.base(a=["ERR " + OLD, "ERR " + OTHER])
        self.put("a.py", "# new", "# new", "ERR " + OLD, "ERR " + OTHER)
        code, text = self.check(base)
        self.assertEqual(code, 0, text)
        self.assertIn("в дереве 2, в базе %s было 2" % base[:12], text)

    def test_new_error_fails_and_is_named(self):
        base = self.base(a=["ERR " + OLD])
        for name, line in (("a.py", OTHER), ("new.py", OLD), ("a.py", OLD.replace('"id"', '"slug"')),
                           ("a.py", OLD.replace("union-attr", "misc"))):
            self.put("a.py", "ERR " + OLD)
            (self.repo / "app/echo_api/new.py").unlink(missing_ok=True)
            self.put(name, *(["ERR " + OLD] if name == "a.py" else []), "ERR " + line)
            code, text = self.check(base)
            self.assertEqual(code, 1, (name, line, text))
            self.assertIn("Новые ошибки типов: 1 (база ", text)
            self.assertIn("echo_api/%s:%d: error: %s" % (name, 2 if name == "a.py" else 1, line), text)

    def test_second_identical_and_swapped_errors_are_new(self):
        base = self.base(a=["ERR " + OLD])
        self.put("a.py", "ERR " + OLD, "ERR " + OLD)
        self.assertEqual(self.check(base)[0], 1)
        self.put("a.py", "ERR " + OTHER)
        self.assertEqual(self.check(base)[0], 1)

    def test_errors_already_in_base_are_not_blamed_on_the_branch(self):
        """Чужая ошибка, уже попавшая в main, не красит PR: в этом смысл сравнения с базой, а не с файлом."""
        self.base(a=["x = 1"])
        base = self.base(b=["ERR " + OLD])
        self.put("a.py", "x = 2")
        self.commit()
        self.assertEqual(self.check(base)[0], 0)
        self.assertEqual(self.check("HEAD^1")[0], 0)
        self.assertEqual(self.check("HEAD~2")[0], 1)  # а относительно базы без нее она новая

    def test_line_reference_inside_message_is_ignored(self):
        msg = 'ERR Name "x" already defined on line 12  [no-redef]'
        base = self.base(a=[msg])
        self.put("a.py", msg.replace("line 12", "line 13"))
        self.assertEqual(self.check(base)[0], 0)

    def test_renamed_file_keeps_its_old_errors(self):
        body = ["value_%d = %d" % (i, i) for i in range(40)]
        base = self.base(a=body + ["ERR " + OLD])
        (self.repo / "app/echo_api/pkg").mkdir()
        self.git("mv", "app/echo_api/a.py", "app/echo_api/pkg/moved.py")
        self.commit()
        code, text = self.check(base)
        self.assertEqual(code, 0, text)
        self.put("pkg/moved.py", *body, "ERR " + OLD, "ERR " + OTHER)
        self.commit()
        code, text = self.check(base)
        self.assertEqual(code, 1)
        self.assertIn("Новые ошибки типов: 1 (база ", text)

    def test_default_base_is_merge_base_with_origin_main(self):
        start = self.base(a=["x = 1"])
        self.base(b=["ERR " + OLD])  # ушедший вперед main: его ошибки в общий предок не входят
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.git("checkout", "-q", "-b", "feature", start)
        self.put("c.py", "ERR " + OLD)
        self.commit()
        code, text = self.check()
        self.assertEqual(code, 1, text)
        self.assertIn(start[:12], self.check(start)[1])

    def test_broken_head_or_git_is_not_green(self):
        base = self.base(a=["ERR " + OLD])
        self.assertEqual(self.check()[0], 2)  # origin/main нет
        for ref in ("nosuch", "0" * 40):
            self.assertEqual(self.check(ref)[0], 2, ref)
        for argv in (("--reset",), (base, base)):
            self.assertEqual(self.check(*argv)[0], 2, argv)
        real = b.git
        for name in ("archive", "diff"):
            def failing(*args, name=name):
                if args[0] == name:
                    raise b.Broken(name)
                return real(*args)
            with mock.patch.object(b, "git", failing):
                self.assertEqual(self.check(base)[0], 2, name)
        self.put("a.py", "SYNTAX")
        self.assertEqual(self.check(base)[0], 2)

    def test_timeout_is_not_green(self):
        base = self.base(a=["ERR " + OLD])
        self.put("a.py", "ERR " + OTHER)
        for on in ("head", "base"):
            def slow(app, cache, on=on):
                if (app == self.repo / "app") == (on == "head"):
                    raise subprocess.TimeoutExpired("mypy", 600)
                return fake_mypy(app, cache)
            with mock.patch.object(b, "run_mypy", slow):
                self.assertEqual(self.check(base)[0], 2, on)

    def test_killed_or_unclear_mypy_on_base_is_not_green(self):
        """Послабление только для кода 2 (mypy не смог разобрать main): убитый процесс или другой вывод это отказ."""
        base = self.base(a=["ERR " + OLD])
        self.put("a.py", "ERR " + OTHER)
        for result in ((-9, ""), (1, "Traceback\n"), (0, "")):
            def broken(app, cache, result=result):
                return fake_mypy(app, cache) if app == self.repo / "app" else result
            with mock.patch.object(b, "run_mypy", broken):
                self.assertEqual(self.check(base)[0], 2, result)

    def test_exit_code_reaches_the_shell(self):
        """Без sys.exit задание CI зеленело бы, напечатав ошибки."""
        done = subprocess.run([sys.executable, "-I", str(ROOT / "scripts" / "mypy_baseline.py"), "--nope"], capture_output=True)
        self.assertEqual(done.returncode, 2)

    def test_broken_base_only_warns(self):
        base = self.base(a=["SYNTAX"])
        self.put("a.py", "ERR " + OLD)
        code, text = self.check(base)
        self.assertEqual(code, 0, text)
        self.assertIn("::warning::База %s не проверяется mypy" % base[:12], text)


class ParseTest(unittest.TestCase):
    def test_notes_are_not_errors(self):
        out = 'echo_api/a.py:1: error: X  [misc]\necho_api/a.py:1: note: See docs\nFound 1 error in 1 file (checked 2 source files)\n'
        self.assertEqual([key for key, _ in b.parse(1, out)], [("echo_api/a.py", "[misc] X")])
        self.assertEqual(b.parse(0, "Success: no issues found in 2 source files\n"), [])

    def test_unclear_output_is_broken(self):
        old = "echo_api/a.py:1: error: " + OLD
        tail = "Found 1 errors in 1 file (checked 2 source files)"
        for code, out in (
            (2, "echo_api/a.py:1: error: invalid syntax  [syntax]\nFound 1 error in 1 file (errors prevented further checking)\n"),
            (1, "/usr/bin/python: No module named mypy\n"),
            (-9, ""),
            (0, ""),
            (2, "Success: no issues found in 2 source files\n"),
            (-9, "Success: no issues found in 2 source files\n"),
            (2, old + "\n" + tail),
            (1, old + "\n"),
            (1, old + "\n" + old.replace("a.py", "b.py") + "\n" + tail),
            (1, old + "\nFound 2 errors in 1 file (checked 2 source files)"),  # одна ошибка потерялась
            (1, "Traceback (most recent call last):\n" + old + "\n" + tail),
            (0, old + "\n" + tail),
            (1, "Success: no issues found in 2 source files"),
        ):
            with self.assertRaises(b.Broken, msg=(code, out)):
                b.parse(code, out)


class CommandTest(unittest.TestCase):
    def test_mypy_is_called_without_relaxing_flags(self):
        done = mock.Mock(returncode=1, stdout="out\n", stderr="err\n")
        env = {"MYPYPATH": "x", "MYPY_FORCE_COLOR": "1", "FORCE_COLOR": "1", "KEEP": "y"}
        with mock.patch.dict(b.os.environ, env), mock.patch.object(b.subprocess, "run", return_value=done) as run:
            self.assertEqual(b.run_mypy(Path("/base/app"), Path("/c")), (1, "out\nerr\n"))
        args, kwargs = run.call_args
        self.assertEqual(args[0], [sys.executable, "-m", "mypy", "--config-file", str(ROOT / "app" / "pyproject.toml"),
                                   "--cache-dir", "/c", "--no-pretty", "--no-color-output", "--show-error-codes",
                                   "--hide-column-numbers", "--hide-error-context", "--error-summary"])
        self.assertEqual(kwargs["cwd"], Path("/base/app"))  # и база, и дерево проверяются настройками дерева
        self.assertEqual(kwargs["env"]["KEEP"], "y")
        self.assertFalse({"MYPYPATH", "MYPY_FORCE_COLOR", "FORCE_COLOR"} & set(kwargs["env"]))


class RepositoryTest(unittest.TestCase):
    def test_no_file_turns_the_check_off(self):
        """Директива в файле гасит весь модуль мимо сравнения с базой: `# mypy: ...`, отдельная строка `# type: ignore`,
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
        """Любое послабление (exclude, ignore_errors, overrides, disable_error_code) прячет новые ошибки от сравнения с базой."""
        conf = tomllib.loads((ROOT / "app" / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertEqual(conf["tool"]["mypy"], {"python_version": "3.14", "platform": "linux", "files": ["echo_api"]})
        for name in ("mypy.ini", ".mypy.ini", "setup.cfg"):
            self.assertFalse((ROOT / "app" / name).exists(), name)

    def test_check_tools_stay_off_the_server(self):
        """На сервер едет только requirements.lock (deploy.yml): общие пакеты трех файлов одной версии, инструменты проверок в него не входят."""
        def pins(name):
            lines = (ROOT / "app" / name).read_text(encoding="utf-8").splitlines()
            return dict(s.split()[0].split("==") for s in lines if "==" in s and s[:1].isalnum())

        app = pins("requirements.lock")
        for name, tools in (("requirements-types.lock", {"mypy"}), ("requirements-test.lock", {"pytest", "pytest-xdist", "ruff"})):
            with self.subTest(name):
                extra = pins(name)
                self.assertLessEqual(tools, extra.keys())
                self.assertFalse(tools & app.keys())
                self.assertEqual({k: v for k, v in extra.items() if k in app and app[k] != v}, {})


if __name__ == "__main__":
    unittest.main()
