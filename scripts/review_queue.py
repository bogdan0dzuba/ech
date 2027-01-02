#!/usr/bin/env python3
"""Живая очередь приемки: какому открытому PR не хватает роли на текущем head, сколько он ждет и кто его взял.

  python3 scripts/review_queue.py                                    очередь и сколько приемщиков нужно сейчас (только чтение)
  python3 scripts/review_queue.py --take сломай --session session_…  взять самый старый свободный PR (комментарий-заявка в PR)
  … --take сломай --session session_… --wait 9                       если свободных нет, ждать появления до 9 минут
  python3 scripts/review_queue.py --checks 1234 --wait 9             дождаться конца обязательных проверок взятого PR (только чтение)

Порядок работы: docs/COORDINATION.md, раздел 3. Роли и уровень считает review_gate.py, те же ворота, что ставят «Приемка»;
сама очередь ничего не принимает и не сливает. Предлагается только готовый PR (REVIEW-TIERS, У1): без конфликта и отказа. Сначала
PR с зелеными обязательными проверками, а когда таких нет, PR, где они еще идут и ни одна не упала. Легкий и средний уровень принимает одна сессия, поэтому такой PR стоит в «документы».
Заявка живет CLAIM_MINUTES минут, пока не сменился head и роль не ответила.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import datetime as dt
import functools
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import pr_review_snapshot as snapshot
import review_gate as gate

CLAIM_MINUTES = 30
WAIT_MAX = 9  # минут: команда в облачной сессии живет не дольше 10
WAIT_STEP = 120  # секунд между чтениями: одно чтение это 6-7 запросов к GitHub на открытый PR
CACHE = Path.home() / ".cache" / "echo-review-queue.json"
PER_REVIEWER = 3  # PR на одного приемщика: около 5 минут на вердикт (замер 29.12.2026), значит последний ждет до 15 минут
CLAIM = re.compile(r"^Беру приемку \| head (" + gate.SHA + r") \| роль: «(сломай|документы)»[ \t]*$")
SESSION = re.compile(r"session_[0-9A-Za-z]{8,}")
PASSED = frozenset(("success", "skipped", "neutral"))
RED = frozenset(("failure", "timed_out", "action_required", "startup_failure", "stale"))
# Обязательные проверки main без самой «Приемки», если правила GitHub не прочитались (docs/REVIEW-TIERS.md, раздел 8)
REQUIRED = ("backend", "frontend", "bootstrap", "check", "Кабинет в браузере (демо-API)", "Нет содержимого внешних клиентов")
CONTENT_REPO = "bogdan0dzuba/ech-content"  # закрытый репозиторий статей: правил ветки там нет, проверка одна (content-ci.yml)
CONTENT_REQUIRED = ("Карточки и допуск статей",)
# Ветки очереди статей: такие PR проверяет и сливает ее следующий запуск по своим правилам (docs/CONTENT-QUEUE-RUN.md)
CONTENT_BRANCH = re.compile(r"(?:gen|topics|improve|seeds|rejected)/")


def whole(body: str) -> bool:
    """Оборванный ответ не запоминаем: GitHub отвечал бы на его ETag «не изменилось», и он не починился бы сам."""
    try:
        json.loads(body)
    except ValueError:
        return False
    return True


class Remembered:
    """Чтение GitHub с памятью ответов: известный ответ запрашивается с его ETag, и если он не изменился, GitHub отвечает 304.
    Такой ответ не тратит лимит 15 000 запросов в час, общий на все треды (29.12.2026 очередь помогла его исчерпать).
    Свежесть проверяет GitHub на каждом запросе, поэтому устаревших данных из памяти не бывает. Файл хранит ответы между
    запусками команды; не прочитался или не записался: просто полное чтение."""

    def __init__(self):
        self.used: dict[str, list[str]] = {}
        try:
            known = json.loads(CACHE.read_text(encoding="utf-8"))
            self.known = {k: [tag, body] for k, (tag, body) in known.items()}
        except (OSError, ValueError, TypeError, AttributeError):
            self.known = {}

    def __call__(self, args: list[str]) -> str:
        if "GET" not in args:  # заявка в PR: отправляется как есть
            return snapshot.ReadOnlyApi._gh(args)
        key = json.dumps(args)
        old = self.used.get(key) or self.known.get(key)
        ask = [*args, "-i", *(["-H", "If-None-Match: " + old[0]] if old else [])]
        done = subprocess.run(ask, capture_output=True, text=True, timeout=120)
        head, _, body = done.stdout.replace("\r\n", "\n").partition("\n\n")
        status = re.match(r"HTTP/\S+ (\d{3})", head)
        if old and status and status.group(1) == "304":
            self.used[key] = old
            return old[1]
        if done.returncode != 0 or not status:
            raise gate.ApiError("gh api: код %d: %s" % (done.returncode, (done.stderr or "").strip()[:200]))
        tag = re.search(r"(?im)^etag: *(\S.*)$", head)
        if tag and whole(body):
            self.used[key] = [tag.group(1).strip(), body]
        return body

    def save(self, complete: bool) -> None:
        """После полного круга остаются только его ответы: закрытые PR из файла уходят сами. Круг прерван: прежнее не теряем."""
        try:
            CACHE.parent.mkdir(parents=True, exist_ok=True)
            part = CACHE.with_name("%s.%d" % (CACHE.name, os.getpid()))  # две команды разом не портят файл друг другу
            part.write_text(json.dumps(self.used if complete else {**self.known, **self.used}), encoding="utf-8")
            part.replace(CACHE)
        except OSError:
            pass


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
    unfinished: dict[str, set[str]] = field(default_factory=dict)  # кто ответил INCOMPLETE на этом head: дальше другая сессия
    by_role: dict[str, set[str]] = field(default_factory=dict)  # кто какую роль уже смотрел в этом PR
    author: str = ""  # почему ход за автором
    stopped: list[str] = field(default_factory=list)  # что упало или отменено на head: незаконченные проверки сами не позеленеют
    running: bool = False  # приемщик нужен, а проверки еще идут: такой PR предлагается после зеленых
    waits: str = ""  # что ждет PR кроме приемщика: проверки или ворота при набранных ролях
    comments: set[int] = field(default_factory=set)
    error: str = ""

    def free(self) -> list[str]:
        return [r for r in self.need if r not in self.claims]


def claims_of(comments: list[dict], head: str, now: dt.datetime, unfinished: dict[str, set[str]]) -> dict[str, Claim]:
    """Действующие заявки по ролям. Одну роль держит самая ранняя заявка: вторая опоздала.
    Сессия, ответившая INCOMPLETE, роль больше не держит, даже если срок заявки не вышел."""
    out: dict[str, Claim] = {}
    for c in sorted(comments, key=lambda c: int(c["id"])):
        if not gate.is_trusted(c):
            continue
        lines = (c.get("body") or "").replace("\r", "").split("\n")
        m, s = CLAIM.match(lines[0]), gate.SESSION_LINE.match(lines[1]) if len(lines) > 1 else None
        if not m or not s or m.group(1).lower() != head:
            continue
        made = moment(c["created_at"])
        if s.group(1).lower() not in unfinished.get(m.group(2), set()) and now - made < dt.timedelta(minutes=CLAIM_MINUTES):
            out.setdefault(m.group(2), Claim(int(c["id"]), m.group(2), s.group(1), made))
    return out


def missing_roles(level: str, roles: dict) -> list[str]:
    """Роли, которым нужен приемщик. Легкий и средний принимает одна сессия: пока вердиктов нет, это одна строка очереди."""
    if level == "легкий":
        return [] if roles else ["документы"]
    if level == "средний" and not roles:
        return ["документы"]
    return [r for r in gate.ROLES if r not in roles]


@functools.lru_cache(maxsize=None)
def required(api) -> tuple[str, ...]:
    """Обязательные проверки по действующим правилам main, один запрос на запуск команды."""
    return tuple(n for n in snapshot.required_checks(api, "main") or () if n != gate.CHECK_NAME) or (
        CONTENT_REQUIRED if api.repo == CONTENT_REPO else REQUIRED)


def checks_left(api, sha: str) -> tuple[list[str], list[str], list[str], bool]:
    """Обязательные проверки head: (красные, еще не пройденные), затем по всем заданиям: (упавшие и отмененные, идет ли что-то).
    Незаконченных нет: упавшее не важно, слияние держат только обязательные. Смотрим все: `backend` появляется в GitHub только
    после своих частей, а часть падает раньше него."""
    last: dict[str, dict] = {}
    for c in snapshot.head_checks(api, sha):  # повтор на том же head отменяет прежний итог, как и в правилах GitHub
        if c["source"] == "check_run" and (c["name"] not in last or c["id"] > last[c["name"]]["id"]):
            last[c["name"]] = c
    states = {n: last[n]["state"] if n in last else None for n in required(api)}
    red = [n for n, s in states.items() if s in RED]
    left = [n for n, s in states.items() if s not in PASSED | RED]
    stopped = [n for n, c in last.items() if c["state"] in RED | {"cancelled"}] if left else []
    return red, left, stopped, any(c["state"] not in PASSED | RED | {"cancelled"} for c in last.values())


def read_item(api, number: int, now: dt.datetime) -> Item:
    base = "/repos/%s" % api.repo
    pr = api.get("%s/pulls/%d" % (base, number))
    item = Item(number, " ".join(pr["title"].split()), pr["head"]["sha"].lower())
    if pr.get("draft"):
        item.author = "черновик"
        return item
    if api.repo == CONTENT_REPO and CONTENT_BRANCH.match(pr["head"]["ref"]):
        item.waits = "ветка очереди статей, ее ведет сама очередь (CONTENT-QUEUE-RUN)"
        return item
    files, commits, comments = (api.pages(base + path % number) for path in
                                ("/pulls/%d/files", "/pulls/%d/commits", "/issues/%d/comments"))
    calc = gate.Gate(api, pr, files, commits, comments)
    roles = calc.roles_at(item.head)
    item.level = calc.level()[0]
    item.need = missing_roles(item.level, roles)
    item.comments = {int(c["id"]) for c in comments}
    pushed = [c["commit"]["committer"]["date"] for c in commits if c["sha"].lower() == item.head]
    item.since = max(moment(t) for t in [pr["created_at"], *pushed])
    item.seen = {s.lower() for s in calc.author}
    for v in calc.verdicts:
        for r in gate.ROLES if v.role == gate.BOTH else (v.role,):
            item.by_role.setdefault(r, set()).add(v.session.lower())
            if v.head == item.head and v.verdict == gate.INCOMPLETE:
                item.unfinished.setdefault(r, set()).add(v.session.lower())
    item.claims = claims_of(comments, item.head, now, item.unfinished)
    if any(r.verdict == gate.CHANGES for r in roles.values()):
        item.author = "отказ на этом head"
    elif pr.get("mergeable") is False:
        item.author = "конфликт с main"
    else:
        red, left, item.stopped, running = checks_left(api, item.head)
        if red:
            item.author = "красные проверки: " + ", ".join(red)
        elif left and running and not item.stopped and item.need:
            item.running = True
        elif left:
            item.waits = "проверки: " + ", ".join(left)
        elif not item.need and (res := calc.evaluate()).state != "success":
            item.waits = "роли есть, ворота не зеленые: " + res.title
        elif not item.need and not pr.get("auto_merge"):  # снял GitHub или PR держат намеренно: отсюда не видно
            if api.repo == CONTENT_REPO:  # автослияния в нем нет
                item.waits = "принят и готов: сливает автор, автослияния в ech-content нет"
                return item
            who = ("PR с миграцией, автослияние включает координатор" if any(p.startswith("app/migrations/") for p in calc.paths)
                   else "узнать у автора, держит ли он PR")
            item.waits = "принят и готов, но автослияние выключено: %s; самим не сливать" % who
    return item


def read_queue(api, now: dt.datetime) -> list[Item]:
    def one(number: int) -> Item:
        try:
            return read_item(api, number, now)
        except (gate.ApiError, KeyError, TypeError, ValueError, AttributeError, subprocess.SubprocessError, OSError) as exc:
            if "rate limit" in str(exc):  # исчерпан общий лимит: остальные PR тоже не прочитать, «свободных нет» было бы неправдой
                raise
            return Item(number, "", error="не прочитан: %s" % str(exc)[:160])
    numbers = snapshot.open_numbers(api)
    with cf.ThreadPoolExecutor(8) as pool:
        items = list(pool.map(one, numbers))
    return sorted(items, key=lambda i: (i.since or now, i.number))


def reviewers_needed(waiting: int) -> int:
    return -(-waiting // PER_REVIEWER)


def render(items: list[Item], now: dt.datetime) -> str:
    lines = []
    work = [i for i in items if i.need and not i.author and not i.waits and not i.error]
    for role in gate.ROLES:
        mine = [i for i in work if role in i.need]
        free = [i for i in mine if role not in i.claims]
        lines.append("«%s»: ждут %d, из них свободны %d; приемщиков нужно %d" % (
            role, len(mine), len(free), reviewers_needed(len(mine))))
        for i in mine:
            claim = i.claims.get(role)
            state = "взял %s в %s UTC" % (claim.session, claim.time.strftime("%H:%M")) if claim else "свободен"
            state += ", проверки идут" if i.running else ""
            lines.append("  #%d %d мин, уровень «%s», %s: %s" % (
                i.number, (now - i.since).total_seconds() // 60, i.level, state, i.title[:70]))
    ours = [i for i in items if i.author and i.author != "черновик"]
    if ours:
        lines.append("Ход за автором:")
        lines += ["  #%d %s: %s" % (i.number, i.author, i.title[:70]) for i in ours]
    waits = [i for i in items if i.waits]
    if waits:
        lines.append("Приемщик пока не нужен, PR ждет:")
        lines += ["  #%d %s" % (i.number, i.waits) for i in waits]
    broken = [i for i in items if i.error]
    if broken:
        lines.append("Не прочитаны, проверить вручную:")
        lines += ["  #%d %s" % (i.number, i.error) for i in broken]
    return "\n".join(lines)


def allowed(item: Item, role: str, session: str) -> bool:
    """Сессия не автор этого PR; на полном уровне она еще и не смотрит в нем другую роль."""
    who = session.lower()
    other = next(r for r in gate.ROLES if r != role)
    held = item.claims.get(other)
    if role not in item.free() or item.author or item.waits or item.error or who in item.seen | item.unfinished.get(role, set()):
        return False
    return item.level != "полный" or (
        who not in item.by_role.get(other, set()) and not (held and held.session.lower() == who))


def order_for(item: Item, role: str, session: str) -> tuple:
    """Сначала PR с зелеными проверками. Среди равных: те, что эта сессия уже смотрела в этой роли (дельта короче полного
    чтения), затем самые старые."""
    return (item.running, session.lower() not in item.by_role.get(role, set()), item.since, item.number)


def post_claim(api, number: int, body: str) -> int:
    raw = api.runner(["gh", "api", "-X", "POST", "repos/%s/issues/%d/comments" % (api.repo, number), "-f", "body=" + body])
    return int(json.loads(raw)["id"])


def take(api, items: list[Item], role: str, session: str, now) -> Item | None:
    """Заявка и сверка: из двух одновременных действует та, чей комментарий раньше, опоздавший берет следующий PR."""
    for item in items:  # повтор команды не занимает второй PR, пока первый не отвечен и ход не за автором
        held = item.claims.get(role)
        if held and held.session.lower() == session.lower() and role in item.need and not item.author and not item.stopped:
            return item
    for item in sorted((i for i in items if allowed(i, role, session)), key=lambda i: order_for(i, role, session)):
        cid = post_claim(api, item.number, "Беру приемку | head %s | роль: «%s»\nsession=%s\n\n---\n"
                         "_Generated by [Claude Code](https://claude.ai/code)_" % (item.head, role, session))
        fresh = read_item(api, item.number, now())
        for _ in range(3):  # список комментариев GitHub может отстать от записи
            if cid in fresh.comments:
                break
            time.sleep(2)
            fresh = read_item(api, item.number, now())
        else:
            if cid not in fresh.comments:
                raise gate.ApiError("заявка в #%d записана, но не видна: повторите команду" % item.number)
        if role in fresh.need and role in fresh.claims and fresh.claims[role].cid == cid and not fresh.author and not fresh.stopped:
            return fresh
    return None


def checks_line(api, number: int) -> tuple[str, bool]:
    """Итог обязательных проверок head словами и ждать ли дальше."""
    head = api.get("/repos/%s/pulls/%d" % (api.repo, number))["head"]["sha"].lower()
    red, left, stopped, _ = checks_left(api, head)
    text = "красные: " + ", ".join(red) if red else "не закончены: " + ", ".join(left) if left else "зеленые"
    if stopped:
        text += "; уже упало или отменено: " + ", ".join(stopped)
    return "#%d head %s, обязательные проверки %s" % (number, head, text), bool(left) and not stopped


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    what = parser.add_mutually_exclusive_group()
    what.add_argument("--take", choices=gate.ROLES, help="взять самый старый свободный PR в этой роли")
    what.add_argument("--checks", type=int, metavar="PR", help="чем закончились обязательные проверки взятого PR")
    parser.add_argument("--session", help="номер сессии приемщика, session_…")
    parser.add_argument("--wait", type=int, default=0, metavar="МИНУТ", choices=range(WAIT_MAX + 1),
                        help="с --take ждать свободный PR, с --checks конца проверок, не больше %d минут" % WAIT_MAX)
    parser.add_argument("--not-full", action="store_true", help="не брать полный уровень: его принимает только Opus high")
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY") or snapshot.DEFAULT_REPO)
    args = parser.parse_args(argv)
    if args.take and not SESSION.fullmatch(args.session or ""):
        parser.error("для --take нужен --session session_…")
    memory = Remembered()
    api = snapshot.ReadOnlyApi(args.repo, memory)

    def now() -> dt.datetime:
        return dt.datetime.now(dt.timezone.utc)
    until = time.monotonic() + args.wait * 60
    seen = ""  # head, с которого начали ждать проверки
    while True:
        got, failed = None, ""
        try:
            if args.checks:
                line, more = checks_line(api, args.checks)
                head = line.split()[2].rstrip(",")
                seen = seen or head
                if more and head == seen and time.monotonic() + WAIT_STEP <= until:
                    time.sleep(WAIT_STEP)
                    continue
                print(line)
                if head != seen:
                    print("Во время ожидания head сменился (был %s): прочитай новые коммиты, на старый head APPROVED не публикуй." % seen)
                return 0
            items = read_queue(api, now())
            memory.save(complete=True)
            if not args.take:
                print(render(items, now()))
                return 0
            if args.not_full:
                items = [i for i in items if i.level in ("легкий", "средний") or i.error]
            got = take(api, items, args.take, args.session, now)
        except (gate.ApiError, subprocess.SubprocessError) as exc:  # разовый сбой ожидание не прерывает
            failed = str(exc)[:200]
            memory.save(complete=False)
        if got or time.monotonic() + WAIT_STEP > until:
            break
        time.sleep(WAIT_STEP)
    if failed:
        print("Ошибка GitHub: %s" % failed, file=sys.stderr)
        return 2
    if not got:
        print("Свободных PR для роли «%s» нет." % args.take)
        for i in items:
            if i.error:
                print("#%d %s: проверьте вручную" % (i.number, i.error))
        return 0
    if got.level == "средний" and got.need == ["документы"] and not got.by_role:
        print("Средний уровень: одна приемка на обе роли, вердикт с ролью «документы»+«сломай» (REVIEW-TIERS §1а)")
    print("Взят #%d, роль «%s», уровень «%s», head %s\n%s" % (got.number, args.take, got.level, got.head, got.title))
    if got.running or got.waits:
        print("Проверки еще идут. Читай и испытывай сейчас, а APPROVED публикуй только после зеленых, кроме текстовых страниц раздела 1в (REVIEW-TIERS, У1):\n"
              "python3 scripts/review_queue.py --checks %d --wait %d" % (got.number, WAIT_MAX))
    return 0


if __name__ == "__main__":
    sys.exit(main())
