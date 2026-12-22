#!/usr/bin/env python3
"""mypy по app/echo_api с базовой линией: падает только на новых ошибках (Т2, Issue #1352).

Линия app/mypy-baseline.txt это ошибки, известные на момент ее записи: по строке на ошибку, без номера строки файла
(правка выше по файлу не делает старую ошибку новой). Совпадают файл, код и текст ошибки, и считаются повторы: вторая
такая же ошибка в том же файле новая. Ограничения: исправленная, но не убранная из линии ошибка остается запасом, и та
же ошибка (файл, код, текст) может вернуться, пока линию не обновят; режим по умолчанию не проверяет тела функций без
аннотаций; `# type: ignore` в конце строки гасит ошибку.

Запуск из корня репозитория в окружении с app/requirements.lock и app/requirements-types.lock:
  python3 -I scripts/mypy_baseline.py            проверка (так идет задание CI backend-types)
  python3 -I scripts/mypy_baseline.py --update   убрать из линии исправленное; новые ошибки не добавляет
  python3 -I scripts/mypy_baseline.py --reset    записать линию заново: только когда сменился сам текст старых ошибок
                                                 (перенос файлов, переименование, версия mypy и библиотек),
                                                 причина пишется в PR
Код выхода: 0 новых ошибок нет; 1 есть новые; 2 mypy не отработал или вывод не разобран.
"""
from __future__ import annotations

import collections
import os
import re
import subprocess
import sys
from pathlib import Path

APP = Path(__file__).resolve().parent.parent / "app"
BASELINE = APP / "mypy-baseline.txt"
HEADER = (
    "# Известные ошибки mypy (scripts/mypy_baseline.py). Строки руками не добавлять: новую ошибку исправить.\n"
    "# Убрать исправленное: python3 -I scripts/mypy_baseline.py --update\n"
)
LINE = re.compile(r"^(?P<path>[^:]+):(?P<line>\d+): (?P<level>error|note): (?P<message>.*?)(?:  \[(?P<code>[a-z0-9-]+)\])?$")
FOUND = re.compile(r"^Found (\d+) errors? in \d+ files? \(checked \d+ source files?\)$")
CLEAN = re.compile(r"^Success: no issues found in \d+ source files?$")
LINE_REF = re.compile(r"\bline \d+\b")  # «already defined on line 12»: номер меняется от правки выше по файлу


class Broken(Exception):
    """mypy не отработал до конца: сравнивать с линией нечего, это не «новых ошибок нет»."""


def run_mypy() -> tuple[int, str]:
    env = {k: v for k, v in os.environ.items() if k not in ("MYPY_FORCE_COLOR", "FORCE_COLOR", "MYPYPATH")}
    done = subprocess.run(
        [sys.executable, "-m", "mypy", "--config-file", "pyproject.toml", "--no-pretty", "--no-color-output",
         "--show-error-codes", "--hide-column-numbers", "--hide-error-context", "--error-summary"],
        cwd=APP, env=env, capture_output=True, text=True, timeout=600)
    return done.returncode, done.stdout + done.stderr


def parse(returncode: int, output: str) -> list[tuple[str, str]]:
    """[(ключ линии, строка вывода mypy)] по всем ошибкам. Любое сомнение в выводе: Broken."""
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
            key = "%s: [%s] %s" % (m["path"], m["code"] or "-", LINE_REF.sub("line _", m["message"]))
            errors.append((key, text))
    expected = int(found[1]) if found else 0
    if len(errors) != expected:
        raise Broken("разобрано ошибок %d, mypy насчитал %d" % (len(errors), expected))
    return errors


def read_baseline() -> collections.Counter:
    if not BASELINE.exists():
        raise Broken("нет файла линии %s" % BASELINE)
    return collections.Counter(s for s in BASELINE.read_text(encoding="utf-8").splitlines() if s and not s.startswith("#"))


def write_baseline(counts: collections.Counter) -> None:
    BASELINE.write_text(HEADER + "".join(key + "\n" for key in sorted(counts.elements())), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv not in ([], ["--update"], ["--reset"]):
        print(__doc__)
        return 2
    try:
        errors = parse(*run_mypy())
        current = collections.Counter(key for key, _ in errors)
        if argv == ["--reset"]:
            write_baseline(current)
            print("Линия записана заново: %d ошибок" % sum(current.values()))
            return 0
        known = read_baseline()
    except (Broken, subprocess.TimeoutExpired) as e:
        print("Проверка типов не выполнена. %s" % e)
        return 2
    new, fixed = current - known, known - current
    if argv == ["--update"]:
        write_baseline(known & current)
        print("Убрано из линии исправленных ошибок: %d, осталось %d" % (sum(fixed.values()), sum((known & current).values())))
    elif fixed:
        print("Исправленных ошибок в линии: %d. Убрать их: python3 -I scripts/mypy_baseline.py --update" % sum(fixed.values()))
    if not new:
        print("Новых ошибок типов нет (известных: %d)" % sum((known & current).values()))
        return 0
    print("Новые ошибки типов: %d. Исправьте их; если одинаковых строк несколько, новая любая из показанных." % sum(new.values()))
    for key, text in errors:
        if key in new:
            print("  " + text)
    return 1


if __name__ == "__main__":
    sys.exit(main())
