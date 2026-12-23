#!/usr/bin/env python3
"""Открыть PR одной командой: номер решения, проверка документов, готовность, автослияние.

  python3 scripts/open_pr.py --title "Заголовок" --body /tmp/body.md [--draft]

Пока номера PR нет, пиши вместо него __PR__: в имени файла (docs/decisions/__PR__.md), в тексте документов docs/ и в описании PR.
Скрипт открывает черновик, подставляет номер, раскладывает правленые документы по фразе на строку
(scripts/doc_lines.py), проверяет документы, отправляет коммит, снимает черновик и включает
автослияние. После сбоя исправь, закоммить и запусти снова: открытый PR ветки он продолжит. С --draft PR становится
черновиком без автослияния, и уже открытый тоже. PR с миграциями автослияние не получает: его включает координатор.
"""
import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import doc_lines
from dev_check import ROOT, changed_files, git, manual_migrations

REPO = "repos/bogdan0dzuba/ech"
MARK = "__PR__"
FORBIDDEN = re.compile(r"\b(close[sd]?|fix(e[sd])?|resolve[sd]?)\b:?\s+([\w.-]+/[\w.-]+)?(#|GH-|https://github\.com/\S+/)\d+", re.I)


def api(method, path, **fields):
    data = ["--input", "-"] if fields else []
    done = subprocess.run(["gh", "api", "-X", method, f"{REPO}/{path}", *data], input=json.dumps(fields),
                          capture_output=True, text=True, cwd=ROOT)
    if done.returncode:
        raise SystemExit(f"GitHub отказал: {method} {path}\n{done.stdout}{done.stderr}")
    return json.loads(done.stdout) if done.stdout.strip() else {}


def body_errors(body):
    """Чего не хватает описанию: за это PR возвращает приемка (REVIEW.md, п. 4)."""
    errors = [f"нет «{w}»" for w in ("Refs #", "Карта:", "## Уровень приемки", "## Как проверено", "Самопроверка") if w not in body]
    if FORBIDDEN.search(body):
        errors.append("Closes, Fixes и Resolves закрывают задачу при слиянии: нужно Refs")
    return errors


def fill_number(number, files, root=ROOT):
    """Подставляет номер в содержимое и имена документов docs/ из правки; возвращает измененные пути."""
    done = []
    for name in files:
        path = root / name
        if not re.match(r"docs/.+\.md$", name) or path.is_symlink() or not path.is_file():
            continue
        data = path.read_bytes()
        target = root / name.replace(MARK, str(number))
        if MARK.encode() not in data and target == path:
            continue
        if target != path and target.exists():
            raise SystemExit(f"{target.relative_to(root)} уже есть")
        target.write_bytes(data.replace(MARK.encode(), str(number).encode()))
        if target != path:
            path.unlink()
        done.append(name)
    return done


def main(argv=None):
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--title", required=True)
    a.add_argument("--body", required=True, type=Path)
    a.add_argument("--draft", action="store_true")
    o = a.parse_args(argv)
    body = o.body.read_text(encoding="utf-8")
    branch = git("rev-parse", "--abbrev-ref", "HEAD").strip()
    errors = body_errors(body)
    if FORBIDDEN.search(git("log", "--format=%B", "origin/main..HEAD")):
        errors.append("Closes, Fixes или Resolves в сообщении коммита")
    if branch in ("main", "HEAD"):
        errors.append("нужна своя ветка")
    if git("status", "--porcelain").strip():
        errors.append("есть незакоммиченное")
    if errors:
        raise SystemExit("PR не открыт: " + "; ".join(errors))
    git("fetch", "-q", "origin", "main")
    if git("merge-base", "origin/main", "HEAD") != git("rev-parse", "origin/main"):
        raise SystemExit("PR не открыт: main ушел вперед, сначала python3 scripts/doc_lines.py --merge origin/main (REVIEW-TIERS §6, У7)")
    opened = api("GET", f"pulls?state=open&base=main&head={REPO.split('/')[1]}:{branch}")
    if opened:  # до push: новый коммит с миграцией или с --draft не должен слиться по прежнему согласию
        if opened[0]["auto_merge"]:
            api("DELETE", f"pulls/{opened[0]['number']}/ccr/auto_merge")
        if o.draft and not opened[0]["draft"]:
            api("POST", f"pulls/{opened[0]['number']}/ccr/convert_to_draft")
    subprocess.run(["git", "push", "-q", "-u", "origin", branch], cwd=ROOT, check=True)
    number = opened[0]["number"] if opened else api("POST", "pulls", title=o.title, head=branch, base="main", body=body, draft=True)["number"]
    print(f"{'Продолжаю' if opened else 'Черновик'}: https://github.com/bogdan0dzuba/ech/pull/{number}", flush=True)
    if opened or MARK in body + o.title:
        api("PATCH", f"pulls/{number}", title=o.title.replace(MARK, str(number)), body=body.replace(MARK, str(number)))
    changed = changed_files()
    filled = fill_number(number, changed)
    lined = [d for d in doc_lines.DOCS if d in changed and (ROOT / d).is_file() and doc_lines.lay_file(ROOT / d)]
    # с базой сверяется и номер решения: «Проверка документов» в CI слияние не держит
    if subprocess.run(["node", "scripts/check-docs.mjs"], cwd=ROOT,
                      env=dict(os.environ, ECHO_PR_NUMBER=str(number), ECHO_DOCS_BASE="origin/main")).returncode:
        raise SystemExit("Документы не прошли проверку: исправь, закоммить и запусти снова; автослияние не включено")
    if filled or lined:
        message = f"Номер решения {number}" if filled else "Документы по фразе на строку"
        trailers = git("log", "-1", "--format=%(trailers:only)").strip()
        subprocess.run(["git", "add", "-A"], cwd=ROOT, check=True)
        subprocess.run(["git", "commit", "-qm", message + ("\n\n" + trailers if trailers else "")], cwd=ROOT, check=True)
        subprocess.run(["git", "push", "-q", "origin", branch], cwd=ROOT, check=True)
    api("POST", f"issues/{number}/assignees", assignees=["bogdan0dzuba"])
    if o.draft:
        return 0
    if not opened or opened[0]["draft"]:
        api("POST", f"pulls/{number}/ccr/ready_for_review")
    if any(p.startswith("app/migrations/") for p in changed):
        print("Есть миграция: автослияние включает координатор")
        for why in manual_migrations(changed):
            print(f"Автовыкат ее не пропустит, напиши это координатору вместе с SHA: {why}")
    else:
        api("PUT", f"pulls/{number}/ccr/auto_merge", merge_method="squash")
        print("Автослияние включено")
    print(f"После слияния: python3 scripts/on_server.py {number} (на сервере ли правка и когда проверить снова)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
