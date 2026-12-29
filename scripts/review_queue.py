#!/usr/bin/env python3
"""Живая очередь приемки: какому открытому PR не хватает роли на текущем head, сколько он ждет и кто его взял.

  python3 scripts/review_queue.py                                    очередь и сколько приемщиков нужно сейчас (только чтение)
  python3 scripts/review_queue.py --take сломай --session session_…  взять самый старый свободный PR (комментарий-заявка в PR)

Порядок работы: docs/COORDINATION.md, раздел 3. Роли и уровень считает review_gate.py, те же ворота, что ставят «Приемка»;
сама очередь ничего не принимает и не сливает. Заявка живет CLAIM_MINUTES минут, пока не сменился head и роль не ответила.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import datetime as dt
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field

import pr_review_snapshot as snapshot
import review_gate as gate

CLAIM_MINUTES = 30
PER_REVIEWER = 3  # PR на одного приемщика: около 5 минут на вердикт (замер 29.12.2026), значит последний ждет до 15 минут
CLAIM = re.compile(r"^Беру приемку \| head (" + gate.SHA + r") \| роль: «(сломай|документы)»[ \t]*$")
SESSION = re.compile(r"session_[0-9A-Za-z]{8,}")
RED = frozenset(("failure", "timed_out", "action_required", "startup_failure"))


def moment(value: str) -> dt.datetime:
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))


@dataclass
class Claim:
    cid: int
    role: str
    session: str
    time: dt.datetime


@dataclass
class Item:
    number: int
    title: str
    head: str = ""
    level: str = "?"
    since: dt.datetime | None = None
    need: list[str] = field(default_factory=list)  # роли без решающего вердикта на текущем head
    claims: dict[str, Claim] = field(default_factory=dict)
    seen: set[str] = field(default_factory=set)  # сессии автора: им этот PR брать нельзя
    by_role: dict[str, set[str]] = field(default_factory=dict)  # кто какую роль уже смотрел в этом PR
    author: str = ""  # почему ход за автором
    error: str = ""

    def free(self) -> list[str]:
        return [r for r in self.need if r not in self.claims]


def claims_of(comments: list[dict], head: str, now: dt.datetime) -> dict[str, Claim]:
    """Действующие заявки по ролям. Одну роль держит самая ранняя заявка: вторая опоздала."""
    out: dict[str, Claim] = {}
    for c in sorted(comments, key=lambda c: int(c["id"])):
        if not gate.is_trusted(c):
            continue
        lines = (c.get("body") or "").replace("\r", "").split("\n")
        m, s = CLAIM.match(lines[0]), gate.SESSION_LINE.match(lines[1]) if len(lines) > 1 else None
        if not m or not s or m.group(1).lower() != head:
            continue
        made = moment(c["created_at"])
        if now - made < dt.timedelta(minutes=CLAIM_MINUTES):
            out.setdefault(m.group(2), Claim(int(c["id"]), m.group(2), s.group(1), made))
    return out


def missing_roles(calc: gate.Gate) -> tuple[str, list[str], bool]:
    """(уровень, недостающие роли, есть ли отказ на этом head)."""
    level = calc.level()[0]
    roles = calc.roles_at(calc.head)
    refused = any(r.verdict == gate.CHANGES for r in roles.values())
    if level == "легкий":  # одна приемка любой ролью; очередь отдает ее «документам»
        return level, [] if roles else ["документы"], refused
    return level, [r for r in gate.ROLES if r not in roles], refused


def red_checks(api, sha: str) -> list[str]:
    checks = snapshot.head_checks(api, sha)
    return sorted({c["name"] for c in checks if c["source"] == "check_run" and c["state"] in RED})


def read_item(api, number: int, now: dt.datetime) -> Item:
    base = "/repos/%s" % api.repo
    pr = api.get("%s/pulls/%d" % (base, number))
    item = Item(number, " ".join(pr["title"].split()), pr["head"]["sha"].lower())
    if pr.get("draft"):
        item.author = "черновик"
        return item
    files, commits, comments = (api.pages(base + path % number) for path in
                                ("/pulls/%d/files", "/pulls/%d/commits", "/issues/%d/comments"))
    calc = gate.Gate(api, pr, files, commits, comments)
    item.level, item.need, refused = missing_roles(calc)
    pushed = [c["commit"]["committer"]["date"] for c in commits if c["sha"].lower() == item.head]
    item.since = max(moment(t) for t in [pr["created_at"], *pushed])
    item.claims = claims_of(comments, item.head, now)
    item.seen = {s.lower() for s in calc.author}
    for v in calc.verdicts:
        for r in gate.ROLES if v.role == gate.BOTH else (v.role,):
            item.by_role.setdefault(r, set()).add(v.session.lower())
    if refused:
        item.author = "отказ на этом head"
    elif pr.get("mergeable") is False:
        item.author = "конфликт с main"
    elif item.need and (red := red_checks(api, item.head)):
        item.author = "красные проверки: " + ", ".join(red[:3])
    return item


def read_queue(api, now: dt.datetime) -> list[Item]:
    def one(number: int) -> Item:
        try:
            return read_item(api, number, now)
        except (gate.ApiError, KeyError, TypeError, ValueError, AttributeError, subprocess.SubprocessError, OSError) as exc:
            return Item(number, "", error="не прочитан: %s" % str(exc)[:160])
    numbers = snapshot.open_numbers(api)
    with cf.ThreadPoolExecutor(8) as pool:
        items = list(pool.map(one, numbers))
    return sorted(items, key=lambda i: (i.since or now, i.number))


def reviewers_needed(waiting: int) -> int:
    return -(-waiting // PER_REVIEWER)


def render(items: list[Item], now: dt.datetime) -> str:
    lines = []
    work = [i for i in items if i.need and not i.author and not i.error]
    for role in gate.ROLES:
        mine = [i for i in work if role in i.need]
        free = [i for i in mine if role not in i.claims]
        lines.append("«%s»: ждут %d, из них свободны %d; приемщиков нужно %d" % (
            role, len(mine), len(free), reviewers_needed(len(mine))))
        for i in mine:
            claim = i.claims.get(role)
            state = "взял %s в %s UTC" % (claim.session, claim.time.strftime("%H:%M")) if claim else "свободен"
            lines.append("  #%d %d мин, уровень «%s», %s: %s" % (
                i.number, (now - i.since).total_seconds() // 60, i.level, state, i.title[:70]))
    ours = [i for i in items if i.author and i.author != "черновик"]
    if ours:
        lines.append("Ход за автором:")
        lines += ["  #%d %s: %s" % (i.number, i.author, i.title[:70]) for i in ours]
    broken = [i for i in items if i.error]
    if broken:
        lines.append("Не прочитаны, проверить вручную:")
        lines += ["  #%d %s" % (i.number, i.error) for i in broken]
    return "\n".join(lines)


def allowed(item: Item, role: str, session: str) -> bool:
    """Сессия не автор этого PR и не смотрит в нем другую роль (роли полного уровня у разных сессий)."""
    who = session.lower()
    other = next(r for r in gate.ROLES if r != role)
    held = item.claims.get(other)
    return (role in item.free() and not item.author and not item.error and who not in item.seen
            and who not in item.by_role.get(other, set()) and not (held and held.session.lower() == who))


def order_for(item: Item, role: str, session: str) -> tuple:
    """Сначала PR, которые эта сессия уже смотрела в этой роли (дельта короче полного чтения), затем самые старые."""
    return (session.lower() not in item.by_role.get(role, set()), item.since, item.number)


def post_claim(api, number: int, body: str) -> int:
    raw = api.runner(["gh", "api", "-X", "POST", "repos/%s/issues/%d/comments" % (api.repo, number), "-f", "body=" + body])
    return int(json.loads(raw)["id"])


def take(api, items: list[Item], role: str, session: str, now) -> Item | None:
    """Заявка и сверка: из двух одновременных действует та, чей комментарий раньше, опоздавший берет следующий PR."""
    for item in items:  # повтор команды не занимает второй PR, пока первый не отвечен
        held = item.claims.get(role)
        if held and held.session.lower() == session.lower() and role in item.need and not item.author:
            return item
    for item in sorted((i for i in items if allowed(i, role, session)), key=lambda i: order_for(i, role, session)):
        cid = post_claim(api, item.number, "Беру приемку | head %s | роль: «%s»\nsession=%s\n\n---\n"
                         "_Generated by [Claude Code](https://claude.ai/code)_" % (item.head, role, session))
        fresh = read_item(api, item.number, now())
        if fresh.head == item.head and role in fresh.need and role in fresh.claims and fresh.claims[role].cid == cid:
            return fresh
    return None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--take", choices=gate.ROLES, help="взять самый старый свободный PR в этой роли")
    parser.add_argument("--session", help="номер сессии приемщика, session_…")
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY") or snapshot.DEFAULT_REPO)
    args = parser.parse_args(argv)
    if args.take and not SESSION.fullmatch(args.session or ""):
        parser.error("для --take нужен --session session_…")
    api = snapshot.ReadOnlyApi(args.repo)

    def now() -> dt.datetime:
        return dt.datetime.now(dt.timezone.utc)
    try:
        items = read_queue(api, now())
        if not args.take:
            print(render(items, now()))
            return 0
        got = take(api, items, args.take, args.session, now)
    except gate.ApiError as exc:
        print("Ошибка GitHub: %s" % exc, file=sys.stderr)
        return 2
    if not got:
        print("Свободных PR для роли «%s» нет." % args.take)
        return 0
    print("Взят #%d, роль «%s», уровень «%s», head %s\n%s" % (got.number, args.take, got.level, got.head, got.title))
    return 0


if __name__ == "__main__":
    sys.exit(main())
