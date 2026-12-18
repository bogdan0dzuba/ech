#!/usr/bin/env python3
"""Граница клиента для PR генерации статей в закрытом репозитории содержимого (Issue #587, решения 83, 130).

У тредов Claude доступ ко всему `ech-content` (один репозиторий на всех клиентов, защиты ветки на бесплатном тарифе
GitHub нет). Ветка генерации `gen/<slug клиента>/<имя>` обязана менять только новые статьи этого клиента:
    A  content/<slug>/<ГГГГ-ММ>/NN-<slug темы>.md
    A  content/<slug>/<ГГГГ-ММ>/channels/NN-<slug темы>.<код>.md
    A  content/<slug>/<ГГГГ-ММ>/NN-<slug темы>.media/<имя>.(webp|jpg|jpeg|png)   (картинки статьи, Issue 806, решение 888;
    только вместе со статьей NN-<slug темы>.md, добавляемой в этой же ветке)
Любое другое изменение в такой ветке это ошибка: правка брифа, цен, плана, статьи другого клиента, удаление или
правка уже влитого файла, ссылка, исполняемый файл, ech.sha, workflow. Ветки с другим именем не проверяются здесь
(план `plan/<slug>/...`, ech.sha и прочее идут обычным путем и проверяющим).

Запуск из content-ci.yml (правила берутся из ech по SHA из ech.sha, как check_articles.py):
  python -I ech/scripts/check_gen_branch.py --repo . --base origin/main --branch "$HEAD_BRANCH"
Код выхода: 0 граница соблюдена или ветка не gen/, 1 нарушена, 2 не удалось сравнить (закрыто по умолчанию).
Предел: PR запускает workflow из своей же ветки, поэтому ветка, удалившая этот шаг из content-ci.yml, отключит проверку
для себя (путь workflow не из списка выше, но запись о нем есть только в diff). Это ловит проверяющий первым пунктом
(`git diff --name-status`, docs/CONTENT-GENERATION.md, 2а): защиты ветки на бесплатном тарифе нет.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

BRANCH_RE = re.compile(r"^gen/([a-z0-9][a-z0-9-]{0,62})/[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")
SLUG = r"[0-9]{2,3}-[a-z0-9]+(?:-[a-z0-9]+)*"
MEDIA_NAME = r"[a-z0-9][a-z0-9-]{0,59}\.(?:webp|jpg|jpeg|png)"   # как NAME_RE в app/echo_api/publishing/media.py
MAX_SHOWN = 20


def is_gen(branch: str) -> bool:
    return branch.startswith("gen/")


def allowed_path(client: str) -> re.Pattern:
    return re.compile(rf"^content/{re.escape(client)}/[0-9]{{4}}-(?:0[1-9]|1[0-2])/"
                      rf"(?:{SLUG}\.md|channels/{SLUG}\.[a-z0-9]+\.md|{SLUG}\.media/{MEDIA_NAME})$")


def changes(repo: Path, base: str) -> list[tuple[str, str, str]]:
    """(статус, режим файла после, путь) для каждого изменения ветки относительно base (три точки: от общего предка)."""
    p = subprocess.run(["git", "-C", str(repo), "diff", "--raw", "-z", "--no-renames", "--no-abbrev", f"{base}...HEAD"],
                       capture_output=True)
    if p.returncode != 0:
        raise RuntimeError("git diff не выполнен: " + p.stderr.decode("utf-8", "replace").strip()[:200])
    parts = p.stdout.decode("utf-8", "surrogateescape").split("\0")
    out, i = [], 0
    while i < len(parts) and parts[i]:
        meta = parts[i].split()
        if len(meta) != 5 or not meta[0].startswith(":") or i + 1 >= len(parts):
            raise RuntimeError("неожиданный вывод git diff")
        out.append((meta[4], meta[1], parts[i + 1]))
        i += 2
    return out


def check(repo: Path, base: str, branch: str) -> list[str]:
    """Нарушения границы (пусто: все хорошо). Ветка не gen/: проверка не применяется."""
    if not is_gen(branch):
        return []
    m = BRANCH_RE.fullmatch(branch)
    if not m:
        return ["имя ветки gen/ не по формату gen/<slug клиента>/<имя>"]
    ok = allowed_path(m.group(1))
    bad = []
    changed = changes(repo, base)
    added_articles = {path for status, _mode, path in changed if status == "A" and path.endswith(".md")}
    for status, mode, path in changed:
        if status != "A":
            bad.append(f"{status} {path}: ветка генерации только добавляет файлы")
        elif mode != "100644":
            bad.append(f"A {path}: режим {mode}, нужен обычный файл 100644 (не ссылка и не исполняемый)")
        elif not ok.fullmatch(path):
            bad.append(f"A {path}: вне content/{m.group(1)}/<ГГГГ-ММ>/[channels/]NN-<slug>.md и NN-<slug>.media/<имя картинки>")
        elif ".media/" in path and path.rsplit(".media/", 1)[0] + ".md" not in added_articles:
            bad.append(f"A {path}: картинка без статьи {path.rsplit('.media/', 1)[0].rsplit('/', 1)[1]}.md, добавленной в этой же ветке")
    return bad


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--repo", default=".", help="корень закрытого репозитория (полная история)")
    ap.add_argument("--base", required=True, help="git-ссылка базы PR, например origin/main")
    ap.add_argument("--branch", required=True, help="имя ветки PR (github.head_ref)")
    args = ap.parse_args(argv)
    try:
        bad = check(Path(args.repo), args.base, args.branch)
    except (RuntimeError, OSError) as e:
        print(f"::error::граница клиента не проверена: {json.dumps(str(e), ensure_ascii=False)[:300]}")
        return 2
    if not is_gen(args.branch):
        print("Ветка не gen/: граница клиента здесь не проверяется.")
        return 0
    if bad:
        for line in bad[:MAX_SHOWN]:  # путь выводится через json: перевод строки в имени файла не подделает команду workflow
            print("::error::" + json.dumps(line, ensure_ascii=False)[1:-1])
        if len(bad) > MAX_SHOWN:
            print(f"::error::и еще нарушений: {len(bad) - MAX_SHOWN}")
        return 1
    print("Граница клиента соблюдена: только новые статьи одного клиента.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
