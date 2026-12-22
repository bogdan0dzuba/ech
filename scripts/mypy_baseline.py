#!/usr/bin/env python3
"""mypy по app/echo_api: падает только на ошибках, которых нет в базе (Т2, Issue #1352, решение 1360).

Базовая линия это сам main: mypy проходит по базе и по рабочему дереву с одними настройками и библиотеками, и сравниваются
два прогона. Файла с известными ошибками нет: он устаревал бы с каждым слиянием и красил бы чужие PR.

Ошибки сравниваются по файлу, коду и тексту без номера строки (правка выше по файлу не делает старую ошибку новой), с
учетом повторов: вторая такая же в том же файле новая. Переименование файла находит git. Пределы: исправить одну ошибку и
внести в тот же файл другую с тем же кодом и текстом проверка не заметит; режим по умолчанию не проверяет тела функций
без аннотаций; `# type: ignore` в конце строки гасит ошибку.

Запуск из корня репозитория в окружении с app/requirements.lock и app/requirements-types.lock:
  python3 -I scripts/mypy_baseline.py          база это общий предок с origin/main (сначала git fetch origin main)
  python3 -I scripts/mypy_baseline.py HEAD^1   база задана явно (так идет задание CI `backend: типы` на коммите слияния)
Код выхода: 0 новых ошибок нет; 1 есть новые; 2 проверка не выполнена (git, mypy или непонятный вывод).
"""
from __future__ import annotations

import collections
import io
import os
import re
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LINE = re.compile(r"^(?P<path>[^:]+):(?P<line>\d+): (?P<level>error|note): (?P<message>.*?)(?:  \[(?P<code>[a-z0-9-]+)\])?$")
FOUND = re.compile(r"^Found (\d+) errors? in \d+ files? \(checked \d+ source files?\)$")
CLEAN = re.compile(r"^Success: no issues found in \d+ source files?$")
LINE_REF = re.compile(r"\bline \d+\b")  # «already defined on line 12»: номер меняется от правки выше по файлу


class Broken(Exception):
    """git или mypy не отработал: это не «новых ошибок нет»."""


def git(*args: str) -> bytes:
    done = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, timeout=120)
    if done.returncode:
        raise Broken("git %s: %s" % (" ".join(args), done.stderr.decode(errors="replace").strip()))
    return done.stdout


def run_mypy(app: Path, cache: Path) -> tuple[int, str]:
    """mypy в каталоге app (files из настроек считаются от него) с настройками рабочего дерева."""
    env = {k: v for k, v in os.environ.items() if k not in ("MYPY_FORCE_COLOR", "FORCE_COLOR", "MYPYPATH")}
    done = subprocess.run(
        [sys.executable, "-m", "mypy", "--config-file", str(ROOT / "app" / "pyproject.toml"), "--cache-dir", str(cache),
         "--no-pretty", "--no-color-output", "--show-error-codes", "--hide-column-numbers", "--hide-error-context",
         "--error-summary"],
        cwd=app, env=env, capture_output=True, text=True, timeout=600)
    return done.returncode, done.stdout + done.stderr


def parse(returncode: int, output: str) -> list[tuple[tuple[str, str], str]]:
    """[((файл, «[код] текст»), строка вывода mypy)] по всем ошибкам. Любое сомнение в выводе: Broken."""
    lines = [s for s in output.splitlines() if s.strip()]
    if returncode not in (0, 1) or not lines:
        raise Broken("mypy завершился с кодом %s:\n%s" % (returncode, output.strip()))
    *body, summary = lines
    found = FOUND.match(summary)
    if not (found if returncode == 1 else CLEAN.match(summary)):
        raise Broken("нет итоговой строки mypy для кода %s:\n%s" % (returncode, output.strip()))
    errors = []
    for text in body:
        m = LINE.match(text)
        if not m:
            raise Broken("непонятная строка вывода mypy: %s" % text)
        if m["level"] == "error":
            message = "[%s] %s" % (m["code"] or "-", LINE_REF.sub("line _", m["message"]))
            errors.append(((m["path"], message), text))
    expected = int(found[1]) if found else 0
    if len(errors) != expected:
        raise Broken("разобрано ошибок %d, mypy насчитал %d" % (len(errors), expected))
    return errors


def renames(base: str) -> dict[str, str]:
    """{путь в базе: путь в рабочем дереве} внутри app/, без префикса app/ (так пути печатает mypy)."""
    fields = git("diff", "--name-status", "-z", "--find-renames", "--diff-filter=R", base, "--", "app").decode().split("\0")
    return {old.removeprefix("app/"): new.removeprefix("app/") for old, new in zip(fields[1::3], fields[2::3])}


def base_errors(base: str, tmp: Path) -> collections.Counter:
    """Ошибки базы под путями рабочего дерева. Broken означает только «mypy не смог разобрать базу» (код 2). Отказ git,
    убитый процесс или непонятный вывод это несделанная проверка, они идут как OSError."""
    try:
        archive = git("archive", "--format=tar", base, "app")
        moved = renames(base)
    except Broken as e:
        raise OSError(str(e)) from e
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(tmp, filter="data")
    code, output = run_mypy(tmp / "app", tmp / "base-cache")
    try:
        errors = parse(code, output)
    except Broken as e:
        if code == 2:
            raise
        raise OSError(str(e)) from e
    return collections.Counter((moved.get(path, path), message) for (path, message), _ in errors)


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) > 1 or (argv and argv[0].startswith("-")):
        print(__doc__)
        return 2
    try:
        if argv:
            base = git("rev-parse", "--verify", "--end-of-options", "%s^{commit}" % argv[0]).decode().strip()
        else:
            base = git("merge-base", "HEAD", "origin/main").decode().strip()
        with tempfile.TemporaryDirectory() as d:
            errors = parse(*run_mypy(ROOT / "app", Path(d) / "head-cache"))
            if not errors:
                print("Ошибок типов нет")
                return 0
            try:
                known = base_errors(base, Path(d))
            except Broken as e:
                # база это коммит main, PR на нее не влияет: сломанный синтаксисом main не должен запирать PR с починкой
                print("::warning::База %s не проверяется mypy, новые ошибки не сравнить: %s" % (base[:12], e))
                return 0
    except (Broken, subprocess.TimeoutExpired, OSError, tarfile.TarError) as e:
        print("Проверка типов не выполнена. %s" % e)
        return 2
    new = collections.Counter(key for key, _ in errors) - known
    if not new:
        print("Новых ошибок типов нет (в дереве %d, в базе %s было %d)" % (len(errors), base[:12], sum(known.values())))
        return 0
    print("Новые ошибки типов: %d (база %s). Исправьте их; если одинаковых строк несколько, новая любая из показанных."
          % (sum(new.values()), base[:12]))
    for key, text in errors:
        if key in new:
            print("  " + text)
    return 1


if __name__ == "__main__":
    sys.exit(main())
