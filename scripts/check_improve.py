#!/usr/bin/env python3
"""Новые заголовки вышедших страниц до слияния (Issue #1605, docs/PAGE-IMPROVE.md, раздел 3; docs/CONTENT-QUEUE-RUN.md).

    python3 -E -s <ech>/scripts/check_improve.py open  --dir <content/slug>
    python3 -E -s <ech>/scripts/check_improve.py check --dir <content/slug> --file improve/<ГГГГ-ММ-ДД>[-n].json
    python3 -E -s <ech>/scripts/check_improve.py keep  --dir <content/slug> --file improve/... --id <номер> [--id ...]
    python3 -E -s <ech>/scripts/check_improve.py human --dir <content/slug> --file improve/... --id <номер> [--id ...]

open: JSON заданий без ответа (их и писать). check: код 0, если файл примет сервер: схема, номера заданий, по одному ответу
на задание, а каждый текст проходит те же правила, что `page_improve.accept` (improve_text.check). Замечания печатаются
как «номер: код», текстов в выводе нет. Ответ с прежними заголовком и описанием значит «оставить как есть»: сервер снимет
задание и попросит снова не раньше, чем через 14 дней. keep: заменить непрошедшие чтение ответы на «оставить как есть»;
human: отметить страницу sensitive, ее заголовок меняет только человек. Задание без ответа выдавалось бы снова и снова.
Сеть, база и модели не вызываются. Зависимость: snowballstemmer (scripts/requirements-articles.txt).
"""
import argparse
import json
import re
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from echo_api import improve_text  # noqa: E402

TASKS = "improve-tasks.json"  # как content_input.IMPROVE
FILE_RE = re.compile(r"improve/(\d{4}-\d{2}-\d{2})(-[1-9]\d?)?\.json")
FRESH_DAYS = 2  # дата в имени: сегодня или вчера-позавчера; файл старше 16 дней сервер не читает (improve_answers.FRESH)
FIELDS = {"id", "title", "description", "sensitive"}


def _load(path: Path, key: str) -> list:
    """Список key файла схемы 1; нет файла или он не того вида: ValueError."""
    if path.is_symlink() or not path.is_file():
        raise ValueError("нет файла")
    body = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(body, dict) or body.get("schema") != 1 or not isinstance(body.get(key), list) \
            or not all(isinstance(x, dict) and isinstance(x.get("id"), str) for x in body[key]):
        raise ValueError("не та схема")
    return body[key]


def open_tasks(cdir: Path) -> list:
    """Задания, на которые в main еще нет ответа. Испорченный файл ответов не мешает: его задания снова открыты."""
    try:
        tasks = _load(cdir / TASKS, "tasks")
    except (ValueError, OSError, RecursionError):
        return []
    done = set()
    folder = cdir / "improve"
    for path in sorted(folder.glob("*.json")) if folder.is_dir() and not folder.is_symlink() else []:
        try:
            done |= {a["id"] for a in _load(path, "answers")}
        except (ValueError, OSError, RecursionError):
            continue
    return [t for t in tasks if t["id"] not in done]


def kept(task: dict) -> dict:
    """Ответ «оставить как есть»."""
    return {"id": task["id"], "title": task["title"], "description": task["description"], "sensitive": False}


def check(cdir: Path, rel: str, today: date | None = None) -> list:
    """Замечания [(номер ответа или файл, код)]."""
    m = FILE_RE.fullmatch(rel)
    if not m:
        return [(rel, "bad_name")]
    today = today or datetime.now(UTC).date()
    try:
        if not today - timedelta(days=FRESH_DAYS) <= date.fromisoformat(m.group(1)) <= today:
            return [(rel, "bad_date")]
    except ValueError:
        return [(rel, "bad_date")]
    try:
        tasks = {t["id"]: t for t in _load(cdir / TASKS, "tasks")}
        answers = _load(cdir / rel, "answers")
    except (ValueError, OSError, RecursionError):
        return [(rel, "bad_json")]
    bad, seen = [], set()
    for a in answers:
        task = tasks.get(a["id"])
        if set(a) != FIELDS or not isinstance(a["sensitive"], bool):
            bad.append((a["id"], "bad_fields"))
        elif task is None or a["id"] in seen:
            bad.append((a["id"], "unknown_task" if task is None else "repeated"))
        elif not a["sensitive"] and a != kept(task):
            try:
                improve_text.check(a["title"], a["description"], before_title=task["title"],
                                   before_description=task["description"], page_text=task["text"],
                                   with_description=task["with_description"])
            except improve_text.TextError as e:
                bad.append((a["id"], e.code))
        seen.add(a["id"])
    return bad if answers else [(rel, "empty")]


def dump(answers: list) -> str:
    return json.dumps({"schema": 1, "answers": answers}, ensure_ascii=False, indent=1) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("command", choices=("open", "check", "keep", "human"))
    ap.add_argument("--dir", required=True, type=Path)
    ap.add_argument("--file", default="")
    ap.add_argument("--id", action="append", default=[])
    a = ap.parse_args(argv)
    if a.command == "open":
        print(json.dumps(open_tasks(a.dir), ensure_ascii=False, indent=1))
        return 0
    if a.command in ("keep", "human"):
        if not FILE_RE.fullmatch(a.file):
            print("%s: bad_name" % a.file)
            return 1
        answers = _load(a.dir / a.file, "answers")
        tasks = {t["id"]: t for t in _load(a.dir / TASKS, "tasks")}
        unknown = set(a.id) - {x["id"] for x in answers if x["id"] in tasks}
        if unknown or not a.id:
            print("нет такого ответа или задания: %d" % len(unknown))
            return 1
        out = [{**kept(tasks[x["id"]]), "sensitive": a.command == "human"} if x["id"] in a.id else x for x in answers]
        (a.dir / a.file).write_text(dump(out), encoding="utf-8")
        print("заменено %d из %d" % (len(set(a.id)), len(answers)))
        return 0
    bad = check(a.dir, a.file)
    for where, code in bad:
        print("%s: %s" % (where, code))
    print("замечаний: %d" % len(bad))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
