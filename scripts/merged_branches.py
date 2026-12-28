#!/usr/bin/env python3
"""Удаляет ветки слитых PR (docs/COORDINATION.md, раздел 2а; запускает .github/workflows/merged-branches.yml).

  python3 scripts/merged_branches.py            # только список
  python3 scripts/merged_branches.py --delete   # удалить

Ветка уходит, если все верно: имя начинается с имени исполнителя (PREFIXES); PR из этой ветки слит в main не меньше
KEEP_DAYS суток назад; вершина ветки та же, что у слитого PR, то есть после слияния в нее ничего не добавили; ни один
открытый PR на ней не стоит. Остальное остается: ветки без PR, с PR без слияния и с новой работой после слияния.
Вершину GitHub сверяет еще раз в момент удаления (--force-with-lease). Вернуть ветку: кнопка Restore branch в ее PR.
"""
import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone

REPO = os.environ.get("GITHUB_REPOSITORY") or "bogdan0dzuba/ech"
URL = f"https://github.com/{REPO}"
PREFIXES = ("claude/", "claude-d.b.a/", "codex/", "chatgpt/", "dependabot/")
KEEP_DAYS = 2  # тред сразу после слияния может продолжать в той же ветке
BATCH = 50
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,200}")


def choose(heads, pulls, now):
    """[(ветка, вершина, номер PR)] к удалению. heads: {ветка: SHA}; pulls: все PR в виде ответа GitHub."""
    busy = {side["ref"] for p in pulls if p["state"] == "open" for side in (p["head"], p["base"])}
    border = now - timedelta(days=KEEP_DAYS)
    found = {}
    for p in pulls:
        name, sha = p["head"]["ref"], p["head"]["sha"]
        if (not p.get("merged_at") or p["base"]["ref"] != "main" or (p["head"].get("repo") or {}).get("full_name") != REPO
                or name in busy or not name.startswith(PREFIXES) or not NAME.fullmatch(name) or heads.get(name) != sha):
            continue
        if datetime.fromisoformat(p["merged_at"].replace("Z", "+00:00")) <= border:
            found[name] = (name, sha, p["number"])
    return sorted(found.values())


def read_pulls():
    pulls, page = [], 1
    while True:
        out = subprocess.run(["gh", "api", f"repos/{REPO}/pulls?state=all&sort=created&direction=asc&per_page=100&page={page}"],
                             capture_output=True, text=True, check=True, timeout=60).stdout
        part = json.loads(out)
        pulls += part
        if len(part) < 100:
            return pulls
        page += 1


def read_heads():
    out = subprocess.run(["git", "ls-remote", "--heads", URL], capture_output=True, text=True, check=True, timeout=60).stdout
    return {ref.removeprefix("refs/heads/"): sha for sha, ref in (line.split("\t") for line in out.splitlines())}


def push_args(batch):
    return ["git", "push", "-q", *(f"--force-with-lease=refs/heads/{n}:{sha}" for n, sha, _ in batch), URL,
            *(f":refs/heads/{n}" for n, _, _ in batch)]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--delete", action="store_true", help="удалить, а не только показать")
    args = ap.parse_args(argv)
    heads = read_heads()  # раньше списка PR: ветка, появившаяся между чтениями, в список не попадет
    chosen = choose(heads, read_pulls(), datetime.now(timezone.utc))
    print(f"Веток {len(heads)}, к удалению {len(chosen)}")
    for name, sha, number in chosen:
        print(f"{name} {sha} PR {number}")
    if not args.delete or not chosen:
        return 0
    for i in range(0, len(chosen), BATCH):
        subprocess.run(push_args(chosen[i:i + BATCH]), timeout=120)  # итог ниже: по тому, что осталось на GitHub
    after = read_heads()
    left = [name for name, sha, _ in chosen if after.get(name) == sha]
    print(f"Удалено {sum(name not in after for name, _, _ in chosen)}, осталось веток {len(after)}")
    if left:
        print(f"::error::не удалены: {', '.join(left[:20])}")
    return 1 if left else 0


if __name__ == "__main__":
    sys.exit(main())
