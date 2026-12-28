#!/usr/bin/env python3
"""Убирает старые ветки (docs/COORDINATION.md, раздел 2а; запускает .github/workflows/merged-branches.yml).

  python3 scripts/merged_branches.py            # только список
  python3 scripts/merged_branches.py --delete   # удалить и обновить задачу-список REPORT_ISSUE

Трогает только ветки с именем исполнителя (PREFIXES), на которых не стоит открытый PR.
1. Слитые: PR слит в main не меньше KEEP_DAYS суток назад, вершина ветки та же, что у слитого PR.
2. Брошенные: последнему коммиту не меньше IDLE_DAYS суток. Копия остается на GitHub: у ветки с PR это сам PR
   (refs/pull/N/head), иначе тег archive/<ветка>-<начало SHA>, он ставится одной операцией с удалением.
Брошенные заранее видны в задаче-списке вместе с открытыми PR без движения: по ним решает координатор.
Вершину GitHub сверяет еще раз в момент удаления (--force-with-lease). Нужен git со всей историей (fetch-depth: 0).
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
PREFIXES = ("claude/", "claude-d.b.a/", "codex/", "chatgpt/", "dependabot/", "docs/", "pilot/", "review/", "updates/")
KEEP_DAYS = 2  # тред сразу после слияния может продолжать в той же ветке
IDLE_DAYS = 7  # брошенная ветка уходит
WARN_DAYS = 2  # с этого дня ветка или открытый PR без движения видны в задаче-списке
BATCH = 50
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,200}")


def when(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def own(p):
    return (p["head"].get("repo") or {}).get("full_name") == REPO


def busy_names(pulls):
    return {side["ref"] for p in pulls if p["state"] == "open" for side in (p["head"], p["base"])}


def choose(heads, pulls, now):
    """[(ветка, вершина, номер PR)] слитых к удалению. heads: {ветка: SHA}; pulls: все PR в виде ответа GitHub."""
    busy = busy_names(pulls)
    border = now - timedelta(days=KEEP_DAYS)
    found = {}
    for p in pulls:
        name, sha = p["head"]["ref"], p["head"]["sha"]
        if (not p.get("merged_at") or p["base"]["ref"] != "main" or not own(p)
                or name in busy or not name.startswith(PREFIXES) or not NAME.fullmatch(name) or heads.get(name) != sha):
            continue
        if when(p["merged_at"]) <= border:
            found[name] = (name, sha, p["number"])
    return sorted(found.values())


def idle(heads, pulls, dates, now, skip=()):
    """[(ветка, вершина, номер PR или None, дата коммита)] без движения от WARN_DAYS суток, старые первыми.

    dates: {SHA: дата последнего коммита}. Ветки, у которой даты нет, здесь не будет. Номер PR стоит, только если
    вершина PR та же: тогда копия работы есть в самом PR.
    """
    busy, kept = busy_names(pulls), {(p["head"]["ref"], p["head"]["sha"]): p["number"] for p in pulls if own(p)}
    merged = {(p["head"]["ref"], p["head"]["sha"]) for p in pulls if own(p) and p.get("merged_at") and p["base"]["ref"] == "main"}
    return sorted(((n, sha, kept.get((n, sha)), dates[sha]) for n, sha in heads.items()
                   if n.startswith(PREFIXES) and NAME.fullmatch(n) and n not in busy and n not in skip and sha in dates
                   and (n, sha) not in merged and dates[sha] <= now - timedelta(days=WARN_DAYS)),
                  key=lambda b: (b[3], b[0]))


def gone(branches, now):
    return [b for b in branches if b[3] <= now - timedelta(days=IDLE_DAYS)]


def report(branches, pulls, now):
    """Текст задачи-списка: ветки, которые скоро уйдут, и открытые PR без движения."""
    lines = ["Refs #181. Список каждый день переписывает `merged-branches.yml` (docs/COORDINATION.md, раздел 2а). "
             "Руками не править, задачу не закрывать.", "",
             f"Обновлено {now:%d.%m.%Y %H:%M} UTC. Решает координатор: нужную работу довести через PR или записать задачей, "
             "остальное уйдет само.", "", "### Ветки без открытого PR", ""]
    lines += [f"- `{n}`, {f'PR #{number}' if number else 'без PR'}, последний коммит {d:%d.%m}, уйдет после "
              f"{d + timedelta(days=IDLE_DAYS):%d.%m}" for n, _, number, d in branches] or ["Нет."]
    quiet = sorted((when(p["updated_at"]), p["number"]) for p in pulls if p["state"] == "open"
                   and when(p["updated_at"]) <= now - timedelta(days=WARN_DAYS))
    lines += ["", f"### Открытые PR без движения {WARN_DAYS} суток и больше", ""]
    lines += [f"- #{number}, последнее движение {d:%d.%m}" for d, number in quiet] or ["Нет."]
    return "\n".join(lines)[:60000] + "\n"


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


def read_dates(heads):
    """{SHA: дата коммита} по локальному git. Вершины, которых в нем нет (запушены только что), пропускает."""
    out = subprocess.run(["git", "log", "--no-walk=unsorted", "--ignore-missing", "--format=%H %cI", "--stdin"],
                         input="\n".join(heads.values()), capture_output=True, text=True, check=True, timeout=60).stdout
    return {sha: datetime.fromisoformat(d) for sha, d in (line.split() for line in out.splitlines())}


def archive_args(name, sha, number):
    tag = [] if number else [f"{sha}:refs/tags/archive/{name}-{sha[:8]}"]
    return ["git", "push", "-q", "--atomic", f"--force-with-lease=refs/heads/{name}:{sha}", URL, *tag, f":refs/heads/{name}"]


def push(args, timeout):
    """Ошибку и зависание не считаем здесь: итог main() берет по тому, что осталось на GitHub."""
    try:
        subprocess.run(args, timeout=timeout)
    except subprocess.TimeoutExpired:
        print(f"::warning::git push дольше {timeout} с, иду дальше")


def push_args(batch):
    return ["git", "push", "-q", *(f"--force-with-lease=refs/heads/{n}:{sha}" for n, sha, _ in batch), URL,
            *(f":refs/heads/{n}" for n, _, _ in batch)]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--delete", action="store_true", help="удалить, а не только показать")
    args = ap.parse_args(argv)
    now = datetime.now(timezone.utc)
    heads = read_heads()  # раньше списка PR: ветка, появившаяся между чтениями, в список не попадет
    pulls = read_pulls()
    chosen = choose(heads, pulls, now)
    quiet = idle(heads, pulls, read_dates(heads), now, {n for n, _, _ in chosen})
    old = gone(quiet, now)
    print(f"Веток {len(heads)}, к удалению слитых {len(chosen)}, брошенных {len(old)}")
    for name, sha, number in chosen:
        print(f"{name} {sha} PR {number}")
    for name, sha, number, day in old:
        print(f"{name} {sha} {day:%Y-%m-%d} копия: {f'PR {number}' if number else 'тег archive/'}")
    if not args.delete:
        return 0
    for i in range(0, len(chosen), BATCH):
        push(push_args(chosen[i:i + BATCH]), 120)
    for name, sha, number, _ in old:
        push(archive_args(name, sha, number), 60)
    after = read_heads()
    everything = [(n, sha) for n, sha, *_ in [*chosen, *old]]
    left = [name for name, sha in everything if after.get(name) == sha]
    print(f"Удалено {sum(name not in after for name, _ in everything)}, осталось веток {len(after)}")
    if left:
        print(f"::error::не удалены: {', '.join(left[:20])}")
    write_report(report([b for b in quiet if b[0] in after], pulls, now))
    return 1 if left else 0


def write_report(text):
    if issue := os.environ.get("REPORT_ISSUE"):
        subprocess.run(["gh", "api", "-X", "PATCH", f"repos/{REPO}/issues/{int(issue)}", "-F", "body=@-", "--silent"],
                       input=text, text=True, check=True, timeout=60)


if __name__ == "__main__":
    sys.exit(main())
