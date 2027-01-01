#!/usr/bin/env python3
"""Почасовой исполнитель статей: автор, правила, независимый редактор, доработка, передача в main (Issue #625).

Работает в GitHub Actions закрытого ech-content (scripts/content-repo/author.yml), правила берет из ech по ech.sha.
Порядок, настройки и действия при остановке: docs/AUTHOR-CYCLE.md.

    author_cycle.py run     --repo <клон ech-content> --state <каталог журнала>   один проход, может тратить деньги
    author_cycle.py status  --repo ... --state ...                                 состояние и ответ допуска, без расходов
    author_cycle.py init    --repo ... --state ...                                 создать пустой журнал (один раз)
    author_cycle.py release --repo ... --state ... --work <id>                     разрешить повтор остановленной работы

Что гарантирует код:
- без `mode` trial или on в author.toml, ключа, журнала и ответа сервера `ok` модель не вызывается;
- до запроса резерв полной стоимости записан на GitHub, запись не подтверждена: запроса нет;
- ответ записан сразу после запроса: прерванный запуск продолжает со следующего шага и не платит за готовый;
- неизвестный исход запроса сам не повторяется, резерв остается расходом до сверки;
- статья попадает в main только после правил, сверки фактов с брифом и итога «пройдено» другой модели;
- в вывод идут slug, коды и счетчики. Тексты остаются в журнале закрытого репозитория.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
import tomllib
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from decimal import ROUND_CEILING, Decimal
from pathlib import Path
from uuid import UUID

import author_editor as ae
import author_topics as at
import check_content_range as ccr
import check_other_clients as oc
import content_queue as cq
import generate_articles as ga
from author_claim import work_digest
from author_ledger import LedgerError, periods
from author_state import SCHEMA, State, StateError, git, push, stamp
from check_public_content import PUBLIC_CLIENTS
from router_budget import LOW_REASONING, Budget, BudgetError, GuardedRouter, MODELS

ca, cts = ga.ca, at.cts

ADMISSION_URL = "https://api.echo-ai.tech/api/author/admission"
AUDIENCE = "echo-author-admission"
ATTEMPTS = ga.REQUESTS_PER_ARTICLE  # запрос и один повтор только при HTTP 429 (router_budget)
AUTHOR_MAX_TOKENS = 12288  # статья около 3000, остальное рассуждение: в испытании 8192 дважды оборвали ответ
MAX_REVISIONS = 4  # доработок на статью (дополнение решения 1264): правила и редактор тратят один запас
MAX_BAD = 2  # столько негодных ответов одной роли на один и тот же вход
MAX_REFUSED = 6  # отказов роутера 4xx на одну работу
MAX_HELD = 2  # ошибок 5xx на одну работу: повтор в следующем запуске, резерв каждой остается расходом
MAX_STEPS = 14  # предел запросов на работу, кроме отказов 4xx; полный путь статьи 2 * MAX_REVISIONS + 2
MAX_STOPPED = 3  # остановленных работ клиента за неделю: дальше нужен человек (как MAX_REJECTS очереди)
RECENT_H = 48  # статьи моложе могли еще не дойти до сервера: вычитаются из месячного остатка
MAX_INPUT = 200_000  # байт сообщений на запрос
DEADLINE = 1200  # секунд: после этого новые запросы не начинаются
TITLES_SHOWN = 300


class Refusal(RuntimeError):
    """Клиент сейчас не в работе. Запрос не отправлялся, очередь идет к следующему."""


class TopicGone(Refusal):
    """Сервер не знает эту тему плана. В сообщении slug темы."""


class Halt(RuntimeError):
    """Дальше в этом запуске платить нельзя: настройки, ключ, журнал, сервер."""


class LimitReached(Halt):
    """Согласованный лимит дня или месяца исчерпан. Это штатная остановка, а не сбой."""


# ---------- настройки ----------

@dataclass(frozen=True)
class Role:
    model: str
    max_in: Decimal  # потолок цены, рублей за миллион токенов
    max_out: Decimal


@dataclass(frozen=True)
class Config:
    mode: str
    clients: tuple
    day_rub: str
    month_rub: str
    author: Role
    editor: Role
    per_run: int = 1
    trial_articles: int = 1
    lead_days: int = 7
    ahead_days: int = 14
    per_day: int = 1
    topics_total: int = 75
    first: dict = field(default_factory=dict)


def load_config(path: Path) -> Config:
    """author.toml в корне ech-content. Неизвестное поле, модель вне списка и лимит не числом: отказ, а не умолчание."""
    if path.is_symlink() or not path.is_file():
        raise Halt("нет author.toml")
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise Halt("author.toml не разбирается") from None

    def role(name):
        r = raw.pop(name, None)
        if not isinstance(r, dict) or set(r) != {"model", "max_in", "max_out"}:
            raise Halt(f"author.toml: нужны {name}.model, max_in, max_out")
        if not isinstance(r["model"], str) or not MODELS.fullmatch(r["model"]):
            raise Halt(f"author.toml: модель {name} не из разрешенных")
        return Role(r["model"], money(r["max_in"], name), money(r["max_out"], name))

    def money(value, name):
        if type(value) not in (int, float) or not 0 < value < 1_000_000:
            raise Halt(f"author.toml: {name}: нужно положительное число")
        return Decimal(str(value))

    def whole(name, low, high, default):
        v = raw.pop(name, default)
        if type(v) is not int or not low <= v <= high:
            raise Halt(f"author.toml: {name} от {low} до {high}")
        return v

    mode = raw.pop("mode", None)
    if mode not in ("off", "trial", "on"):
        raise Halt("author.toml: mode это off, trial или on")
    clients = raw.pop("clients", None)
    if (not isinstance(clients, list) or len(set(map(str, clients))) != len(clients)
            or not all(isinstance(c, str) and ga.CLIENT_RE.fullmatch(c) and c not in PUBLIC_CLIENTS for c in clients)):
        raise Halt("author.toml: clients это список slug внешних клиентов")
    first = raw.pop("first", {})
    if not isinstance(first, dict) or not all(k in clients and isinstance(v, str) and ga.SLUG_RE.fullmatch(v)
                                              for k, v in first.items()):
        raise Halt("author.toml: first это таблица клиент = slug темы")
    author, editor = role("author"), role("editor")
    if author.model == editor.model:
        raise Halt("author.toml: редактор должен быть другой моделью")
    cfg = Config(mode, tuple(clients), str(money(raw.pop("day_rub", None), "day_rub")),
                 str(money(raw.pop("month_rub", None), "month_rub")), author, editor,
                 whole("articles_per_run", 1, 3, 1), whole("trial_articles", 1, 3, 1), whole("lead_days", 1, 30, 7),
                 whole("ahead_days", 1, 60, 14), whole("articles_per_day", 1, 2, 1), whole("topics_total", 10, 200, 75), first)
    if cfg.ahead_days < cfg.lead_days:
        raise Halt("author.toml: ahead_days не меньше lead_days")
    if raw:
        raise Halt("author.toml: неизвестные поля")
    return cfg


# ---------- допуск сервера ----------

def oidc_token(opener=ga.OPENER) -> str:
    """Свежий токен работы. Ни адрес, ни токен в сообщения не попадают."""
    url, key = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL"), os.environ.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN")
    if not url or not key:
        raise Halt("нет права id-token: допуск спросить нечем")
    req = urllib.request.Request(f"{url}&audience={AUDIENCE}", headers={"Authorization": "Bearer " + key})
    try:
        with opener.open(req, timeout=20) as r:
            token = json.loads(r.read(65536))["value"]
    except (OSError, ValueError, KeyError, TypeError, urllib.error.URLError):
        raise Halt("GitHub не выдал токен допуска") from None
    if not isinstance(token, str) or not token:
        raise Halt("GitHub не выдал токен допуска")
    return token


def ask_server(body: dict, opener=ga.OPENER) -> tuple[str, int | None]:
    """(код, остаток месяца). Любой ответ, кроме 200 с известной формой, останавливает запуск."""
    req = urllib.request.Request(ADMISSION_URL, method="POST", data=json.dumps(body).encode(),
                                 headers={"Authorization": "Bearer " + oidc_token(opener),
                                          "Content-Type": "application/json"})
    try:
        with opener.open(req, timeout=30) as r:
            data = json.loads(r.read(65536))
    except urllib.error.HTTPError as e:
        raise Halt(f"сервер допуска ответил {e.code}") from None
    except (OSError, ValueError, urllib.error.URLError):
        raise Halt("сервер допуска не ответил") from None
    code, left = (data.get("code"), data.get("month_left")) if isinstance(data, dict) else (None, None)
    if not isinstance(code, str) or not re.fullmatch(r"[a-z_]{1,40}", code) or not (left is None or type(left) is int):
        raise Halt("ответ сервера допуска не по формату")
    return code, left


# ---------- вход клиента ----------

@dataclass
class Input:
    """Что лежит в main у клиента сейчас."""
    client: str
    cdir: Path
    brief: str
    brief_sha: str  # полный sha256 файла
    pages: str
    queue: dict  # content_queue.client_item
    plan_sha: str
    topics: list
    have: set
    per_day: dict
    titles: list
    queries: list  # запросы статей и плана
    written: list  # что уже есть у клиента: статьи и страницы сайта
    set_queries: list  # запросы действующего набора тем


def read_input(repo: Path, client: str, now: dt.datetime) -> Input:
    """Вход одного клиента. Файл не в UTF-8 останавливает только его."""
    try:
        return _read_input(repo, client, now)
    except UnicodeDecodeError:
        raise Refusal("client_files_broken") from None


def _read_input(repo: Path, client: str, now: dt.datetime) -> Input:
    try:
        cdir = ga.client_dir(repo, client)
        queue = cq.client_item(repo, cdir, {}, int(now.timestamp()), improve=False)  # ветки gen/ этот исполнитель не использует
        brief, _ = ga.read_brief(cdir)
    except ga.GenError:
        raise Refusal("no_input") from None
    findings: list = []
    loaded = ca.load_client(cdir, findings)
    if any(f.level == "error" for f in findings):
        raise Refusal("client_files_broken")
    pages = cdir / "site-pages.tsv"
    plan = cdir / "plan.tsv"
    topics, plan_sha = [], ""
    if queue.get("plan") == "ok":
        topics = ga.load_plan(cdir)[0]
        marks = [x[len(cq.MARK_PREFIX):].strip() for x in plan.read_text(encoding="utf-8").splitlines()[:2]
                 if x.startswith(cq.MARK_PREFIX)]
        if len(marks) != 1 or not re.fullmatch(r"[0-9a-f]{64}", marks[0]):
            raise Refusal("plan_unmarked")  # план не от сервера: согласование не подтвердить
        plan_sha = marks[0]
    have, per_day = ga.existing_articles(cdir)
    titles = [a.meta["title"] for a in loaded.articles if a.meta.get("title")]
    done = [a.meta["primary_query"] for a in loaded.articles if a.meta.get("primary_query")]
    sha = hashlib.sha256((cdir / "brief-public.md").read_bytes()).hexdigest()
    pages_tsv = pages.read_text(encoding="utf-8") if pages.is_file() else ""
    written = list(dict.fromkeys(titles + done + [p[1] for p in at.pages_of(pages_tsv) if p[1]]))
    return Input(client, cdir, brief, sha, pages_tsv, queue, plan_sha, topics, have, per_day, titles,
                 done + [t.query for t in topics], written, cq.last_set(cdir, sha)[0])


def writable(inp: Input) -> list:
    """Темы плана, которые пишет исполнитель: новые и без отметки ymyl."""
    return [t.slug for t in inp.topics if t.ymyl == "нет" and t.decision == "новая"]


def free_topics(inp: Input) -> int:
    return cq.free_topics(inp.set_queries, inp.queries)


# ---------- работа ----------

def pages_sha(inp: Input) -> str:
    """Отпечаток списка страниц: модель называет страницы номерами строк, и после его смены номера уже о других."""
    return hashlib.sha256(inp.pages.encode()).hexdigest()


def new_work(inp: Input, kind: str, topic: str, now: dt.datetime, tries: int) -> dict:
    """tries: сколько раз эту же работу разрешили повторить вручную. Номер входит в id, поэтому резервы не путаются."""
    base = work_digest(client_id=inp.client, kind=kind, brief_sha=inp.brief_sha,
                       plan_sha=inp.plan_sha if kind == "articles" else "", topic_ids=[topic])
    ident = hashlib.sha256(f"{base}:{tries}".encode()).hexdigest()
    return {"schema": SCHEMA, "id": ident, "base": base, "kind": kind, "client": inp.client, "topic": topic,
            "brief_sha": inp.brief_sha, "plan_sha": inp.plan_sha if kind == "articles" else "", "phase": "open",
            "reason": None, "opened_at": stamp(now), "steps": [],
            **({"pages_sha": pages_sha(inp)} if kind == "topics" else {})}


def close(work: dict, phase: str, reason: str | None = None) -> None:
    work["phase"], work["reason"] = phase, reason


def plain(text) -> tuple[str, bool]:
    """(текст, цел ли он). Суррогаты из ответа модели не записать ни в файл, ни в журнал: такой ответ негодный."""
    if not isinstance(text, str):
        return "", True
    clean = text.encode("utf-8", "replace").decode()
    return clean, clean == text


def named_cost(usage: dict) -> Decimal | None:
    """Цена, которую назвал сам роутер (usage.cost). Не число или меньше нуля: ее нет."""
    value = usage.get("cost") if isinstance(usage, dict) else None
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        cost = Decimal(str(value))
    except ArithmeticError:
        return None
    return cost if cost.is_finite() and 0 <= cost < 1_000_000 else None


@dataclass
class Call:
    role: str  # author, revision, editor, topics
    messages: list
    max_tokens: int
    temperature: float
    reasoning: dict | None = None


@dataclass
class Done:
    """Модель больше не нужна. text: файл статьи без даты или JSON набора; reason: почему остановлено."""
    text: object = None
    reason: str | None = None


def answers(work: dict, *roles) -> list:
    return [s for s in work["steps"] if s["status"] == "ok" and s["role"] in roles]


def guard_steps(work: dict) -> Done | None:
    if any(s["status"] == "unknown" for s in work["steps"]):
        return Done(reason="unknown_outcome")
    if sum(s["status"] == "refused" for s in work["steps"]) >= MAX_REFUSED:
        return Done(reason="router_refused")
    if sum(s["status"] == "held" for s in work["steps"]) >= MAX_HELD:
        return Done(reason="router_5xx")
    return None


def within_steps(work: dict, call: Call) -> Call | Done:
    """Предел проверяется только перед новым запросом: готовый ответ последнего шага не пропадает. Отказы 4xx бесплатны
    и ограничены отдельно (MAX_REFUSED)."""
    paid = sum(s["status"] != "refused" for s in work["steps"])
    return Done(reason="too_many_steps") if paid >= MAX_STEPS else call


def next_article_move(work: dict, inp: Input, topic: ga.Topic, cfg: dict, evaluate) -> Call | Done:
    """Следующий шаг статьи целиком из записанных ответов: после обрыва новый запуск приходит к тому же шагу.

    evaluate(заголовок, описание, текст) возвращает файл статьи и замечания правил."""
    stop = guard_steps(work)
    if stop:
        return stop
    pages = ga.link_pages(inp.cdir, topic, inp.brief, cfg)
    first = ga.messages_for(inp.brief, topic, cfg, pages=pages)
    call = Call("author", first, AUTHOR_MAX_TOKENS, 0.5, LOW_REASONING)
    raw, article, findings, review, revisions, bad = None, None, [], None, 0, 0
    for step in answers(work, "author", "revision", "editor"):
        good = step["finish"] == "stop"
        if step["role"] == "editor":
            try:
                if not good:
                    raise ae.ReviewError("обрыв")
                review = ae.parse_review(step["text"], article, findings)
            except ae.ReviewError:
                bad += 1
                if bad >= MAX_BAD:
                    return Done(reason="editor_bad_answer")
                continue  # тот же вызов редактора еще раз
        else:
            try:
                if not good:
                    raise ga.GenError("обрыв")
                parsed = ga.parse_answer(step["text"])
            except ga.GenError:
                bad += 1
                if bad >= MAX_BAD:
                    return Done(reason=f"{step['role']}_bad_answer")
                continue  # тот же вызов автора еще раз
            revisions += step["role"] == "revision"
            raw, review = step["text"], None
            article, findings = evaluate(*parsed)
        bad = 0
        errors = sorted({f["code"] for f in findings if f["level"] == "error"})
        if ae.unfixable(findings):
            return Done(reason="rule:" + ",".join(ae.unfixable(findings)))
        if review is None and not errors:
            # Самую близкую страницу план уже сравнил с темой и решил «новая»: редактору этот вопрос не передается.
            near = {p[1] for p in at.pages_of(inp.pages) if p[0] == topic.closest}
            call = Call("editor", ae.editor_messages(inp.brief, ga.card_of(topic), article, findings,
                                                     [t for t in inp.written if t not in near][:TITLES_SHOWN]),
                        ae.EDITOR_MAX_TOKENS, 0)
            continue
        if review is not None and review.verdict == ae.PASS:
            return Done(text=article)
        codes = ",".join(sorted({n.code for n in review.notes})) if review else ",".join(errors)
        if review is not None and review.verdict == ae.BLOCK:
            return Done(reason="editor_blocked:" + codes)
        if revisions >= MAX_REVISIONS:
            return Done(reason=("editor:" if review else "rule:") + codes)
        call = Call("revision", ae.revision_messages(inp.brief, topic, cfg, raw, review, findings, pages=pages),
                    AUTHOR_MAX_TOKENS, 0.3, LOW_REASONING)
    return within_steps(work, call)


def next_topics_move(work: dict, inp: Input, total: int) -> Call | Done:
    """Набор тем порциями. Ошибка одной порции повторяется, готовые порции не оплачиваются снова."""
    stop = guard_steps(work)
    if stop:
        return stop
    generator, brief = "routerai", (inp.cdir / "brief-public.md").read_bytes()
    sets, asked, bad = [], list(inp.queries), 0
    plan = at.portions(total)
    linked = work.get("pages_sha") == pages_sha(inp)
    for step in answers(work, "topics"):
        try:
            if step["finish"] != "stop":
                raise at.TopicsError("обрыв")
            one = at.build_set(step["text"], brief, generator, pages_tsv=inp.pages, have_titles=inp.titles,
                               have_queries=asked, linked=linked)
        except at.TopicsError:
            bad += 1
            if bad >= MAX_BAD:
                if sets:
                    break  # новых тем модель больше не дает: набор из готовых порций
                return Done(reason="topics_bad_answer")
            continue
        bad = 0
        sets.append(one)
        asked += [t["query"] for t in one["topics"]]
        if len(sets) == len(plan):
            break
    if len(sets) < len(plan) and bad < MAX_BAD:
        messages = at.topic_messages(inp.brief, inp.pages, inp.titles, asked, plan[len(sets)])
        return within_steps(work, Call("topics", messages, at.MAX_TOKENS, 0.4, LOW_REASONING))
    try:
        body = at.merge_sets(sets, pages_tsv=inp.pages, have_titles=inp.titles, have_queries=inp.queries,
                             brief=brief.decode("utf-8", "replace"))
    except at.TopicsError:
        return Done(reason="topics_empty")
    data = json.dumps(body, ensure_ascii=False, indent=1).encode() + b"\n"
    errors, _notes, _clean = cts.check(data, brief, at.pages_of(inp.pages))
    return Done(reason="topics_rejected") if errors else Done(text=data.decode())


# ---------- запуск ----------

class Cycle:
    """Один запуск. transport подменяется в тестах, ask это вопрос серверу о допуске."""

    def __init__(self, repo: Path, state: State, cfg: Config, rules: dict, *, key: str, ask=ask_server, transport=None,
                 now=None, sleep=None):
        self.repo, self.state, self.cfg, self.rules = Path(repo), state, cfg, rules
        self.key, self.ask, self.transport, self.sleep = key, ask, transport, sleep
        self._now = now or (lambda: dt.datetime.now(dt.timezone.utc))
        self.deadline = time.monotonic() + DEADLINE
        self.catalog: list | None = None
        self.log: list[dict] = []  # только slug, коды и счетчики
        self.stopped = 0
        self.denied: set = set()  # (клиент, тема): сервер в этом запуске ответил, что темы в плане уже нет

    def note(self, client: str, event: str, **extra) -> None:
        self.log.append({"client": client, "event": event, **extra})

    def today(self) -> dt.date:
        return self._now().astimezone(ga.MOSCOW).date()

    def sync(self) -> None:
        """Рабочая копия main ровно как на GitHub."""
        git(self.repo, "fetch", "--no-tags", "origin", "+refs/heads/main:refs/remotes/origin/main")
        git(self.repo, "reset", "-q", "--hard", "refs/remotes/origin/main")
        git(self.repo, "clean", "-fdq", "--", "content")

    # --- восстановление ---

    def recover(self) -> None:
        """Прерванный запуск: резерв без ответа считается оплаченным, повтор этого шага сам не идет."""
        changed = 0
        for work in self.state.works():
            for step in work["steps"]:
                if step["status"] == "reserved":
                    step["status"], step["error"] = "unknown", "interrupted"
                    self.state.ledger.unknown(step["job"])
                    changed += 1
                    self.state.put(work, self._now())
        if changed:
            self.state.save(f"Прерванные запросы: {changed}, исход неизвестен")
            self.note("-", "interrupted", steps=changed)

    # --- выбор работы ---

    def pick(self, client: str) -> tuple[dict, Input]:
        """Незаконченная работа клиента или новая. Refusal: работы сейчас нет, код в сообщении."""
        if ga.wk.service_off(self.repo / "content" / client):
            raise Refusal("service_off")  # до разбора работ: оплаченная ждет возвращения, а не закрывается (#1856)
        now, inp = self._now(), read_input(self.repo, client, self._now())
        works = self.state.works(client)
        for w in [w for w in works if w["phase"] == "open"]:
            commit = self.pushed(w)
            if commit or (w["kind"] == "articles" and w["topic"] in inp.have):
                close(w, "delivered", "found_in_main")  # push в main прошел, запись о нем не успела
                w["commit"] = commit
            elif w["kind"] == "articles" and w["topic"] not in writable(inp):
                close(w, "stale", "topic_gone")  # план поправили, не сменив отметку
            elif w["brief_sha"] != inp.brief_sha or (w["kind"] == "articles" and w["plan_sha"] != inp.plan_sha):
                close(w, "stale", "input_changed")
            else:
                return w, inp
            self.state.put(w, now)
        if self.cfg.mode == "trial":
            done = sum(w["kind"] == "articles" and w["phase"] in ("delivered", "stopped") for w in works)
            if done >= self.cfg.trial_articles:
                raise Refusal("trial_done")
        week = stamp(now - dt.timedelta(days=7))
        if sum(w["phase"] == "stopped" and w["updated_at"] >= week for w in works) >= MAX_STOPPED:
            raise Refusal("stuck")
        kind, topic = self.choose(inp, works)
        work = new_work(inp, kind, topic, now, 0)
        tries = sum(w["base"] == work["base"] for w in works)
        return (new_work(inp, kind, topic, now, tries) if tries else work), inp

    def pushed(self, work: dict) -> str | None:
        """Коммит этой работы в main: id работы стоит в сообщении каждого коммита исполнителя."""
        out = git(self.repo, "log", "--format=%H", "--fixed-strings", f"--grep=Echo-Work: {work['id']}",
                  "refs/remotes/origin/main", "--", f"content/{work['client']}/")
        return out.splitlines()[0] if out else None

    def choose(self, inp: Input, works: list) -> tuple[str, str]:
        """(вид, тема) новой работы. Остановленная тема и статья, которую удалили из main руками, сами не повторяются,
        пока их не разрешит `release`."""
        stopped = {w["topic"] for w in works if w["phase"] == "stopped" and w["brief_sha"] == inp.brief_sha}
        written = {w["topic"] for w in works if w["phase"] == "delivered" and w["kind"] == "articles"}
        plan = inp.queue.get("plan")
        if plan == "ok":
            todo = [t for t in writable(inp) if t not in inp.have | stopped | written and (inp.client, t) not in self.denied]
            want = self.first_topic(inp.client, works)
            if want and want not in inp.have:  # названную владельцем первую тему другой не заменять
                if want in stopped:
                    raise Refusal("first_topic_stopped")
                if want not in todo:
                    raise Refusal("first_topic_missing")
                return "articles", want
            if todo:
                return "articles", todo[0]
        reason = inp.queue.get("reason")
        refill = plan == "ok" and free_topics(inp) < len(inp.topics)
        if self.cfg.mode == "on" and (inp.queue.get("action") == "topics" or refill):
            topic = "topics-" + self.today().strftime("%Y-%m")
            if topic in stopped or any(w["topic"] == topic and w["brief_sha"] == inp.brief_sha for w in works):
                raise Refusal("topics_this_month")
            return "topics", topic
        raise Refusal("plan_done" if plan == "ok" else reason or "topics_off")

    def first_topic(self, client: str, works: list) -> str | None:
        """Тема из [first], пока у клиента нет ни одной переданной статьи."""
        done = any(w["phase"] == "delivered" and w["kind"] == "articles" for w in works)
        return None if done else self.cfg.first.get(client)

    # --- допуск ---

    def date_for(self, inp: Input, topic: ga.Topic) -> dt.date:
        """Первый свободный день клиента. Дальше ahead_days статьи впрок не пишутся: бриф и план успеют смениться."""
        try:
            day = ga.assign_date(ga.Topic(**{**topic.__dict__}), self.today() + dt.timedelta(days=self.cfg.lead_days),
                                 dict(inp.per_day), self.cfg.per_day, ga.month_cap(inp.cdir))
        except ga.GenError:
            raise Refusal("date_taken") from None
        if day > self.today() + dt.timedelta(days=self.cfg.ahead_days):
            raise Refusal("enough_ahead")
        return day

    def recent(self, client: str, month: str) -> int:
        out = git(self.repo, "log", f"--since={RECENT_H}.hours", "--diff-filter=A", "--name-only", "--format=",
                  "refs/remotes/origin/main", "--", f"content/{client}/{month}/")
        return len({x for x in out.splitlines() if ga.FILE_RE.fullmatch(x)})

    def admit(self, work: dict, inp: Input, topic: ga.Topic | None) -> None:
        body = {"kind": work["kind"], "client": work["client"], "brief_sha": work["brief_sha"]}
        month = None
        if topic is not None:
            month = self.date_for(inp, topic).strftime("%Y-%m")
            body.update(plan_sha=work["plan_sha"], topics=[topic.slug], month=month)
        code, left = self.ask(body)
        if code == "ok" and left is not None and month and left - self.recent(inp.client, month) < 1:
            code = "capped"
        if code == "no_topic" and topic is not None:
            raise TopicGone(topic.slug)
        if code != "ok":
            raise Refusal("server:" + code)

    # --- платный запрос ---

    def budget(self, role: Role, messages: list, max_tokens: int) -> Budget:
        """Бюджет ровно на этот запрос по нынешней цене каталога, если она не выше согласованного потолка."""
        if self.catalog is None:
            r = GuardedRouter(key=self.key, max_requests=0, transport=self.transport)
            try:
                self.catalog = r.models()
            except Exception:  # noqa: BLE001 - каталог бесплатный, без него платить нельзя
                raise Halt("каталог моделей не прочитан") from None
        entry = [m for m in self.catalog if m.get("id") == role.model]
        price = ga.find_price(entry[0]) if len(entry) == 1 else {}
        if not price.get("in") or not price.get("out"):
            raise Halt("в каталоге нет согласованной модели или ее цены")
        unit = Decimal(1_000_000)
        cost_in, cost_out = Decimal(str(price["in"])), Decimal(str(price["out"]))
        if cost_in * unit > role.max_in or cost_out * unit > role.max_out:
            raise Halt("цена модели выше согласованного потолка")
        size = len(json.dumps(messages, ensure_ascii=False).encode()) + 256
        if size > MAX_INPUT:
            raise Refusal("input_too_large")
        try:
            one = Budget(model=role.model, approved_model=role.model, input_price=str(cost_in), output_price=str(cost_out),
                         unit="per_token", input_limit=size, output_limit=max_tokens, request_limit=ATTEMPTS,
                         approved_budget="1000000")
            one.limit = one.cost * ATTEMPTS
            one.verify_catalog(self.catalog, "per_token")
        except BudgetError:
            raise Halt("бюджет запроса не собран") from None
        return one

    def pay(self, work: dict, inp: Input, topic: ga.Topic | None, call: Call) -> None:
        """Один платный шаг. Порядок: бюджет, допуск, резерв на GitHub, запрос, ответ и расход на GitHub."""
        role = self.cfg.editor if call.role == "editor" else self.cfg.author
        budget = self.budget(role, call.messages, call.max_tokens)
        if self.deadline - time.monotonic() < ga.CALL_TIMEOUT:  # иначе обрыв: полный резерв и ручной release
            raise Refusal("time_over")  # продолжит следующий запуск
        self.admit(work, inp, topic)
        n = len(work["steps"]) + 1
        job = str(UUID(hex=hashlib.sha256(f"{work['id']}:{n}".encode()).hexdigest()[:32]))
        amount = (budget.cost * ATTEMPTS).quantize(Decimal("0.000001"), rounding=ROUND_CEILING)
        try:
            self.state.ledger.reserve(job, work["client"], amount, self.cfg.day_rub, self.cfg.month_rub, self._now())
        except LedgerError as e:
            raise (LimitReached if "лимит периода" in str(e) else Halt)(str(e)) from None
        step = {"n": n, "role": call.role, "model": role.model, "job": job, "status": "reserved", "reserve": str(amount),
                "at": stamp(self._now())}
        work["steps"].append(step)
        self.state.put(work, self._now())
        self.state.save(f"Резерв: {work['client']} шаг {n} {call.role}")  # не подтверждено: StateError, запроса нет
        router = GuardedRouter(key=self.key, max_requests=ATTEMPTS, transport=self.transport, budget=budget,
                               sleep=self.sleep, deadline=self.deadline)
        payload = {"model": role.model, "messages": call.messages, "max_tokens": call.max_tokens,
                   "temperature": call.temperature}
        if call.reasoning:
            payload["reasoning"] = call.reasoning
        error = None
        try:
            resp = router.chat(payload, f"{work['id'][:12]}-{n}")
            choice = resp["choices"][0]
            text, whole = plain(choice["message"].get("content"))
            billed = named_cost(resp["usage"])
            step.update(status="ok", text=text, finish=plain(str(choice.get("finish_reason")))[0][:40] if whole else "bad_text",
                        usage=ga.usage_of(resp), billed=None if billed is None else str(billed))
            # Роутер назвал больше, чем вышло по каталогу: расходом считается его сумма.
            cost = max(Decimal(router.attempts[-1]["cost_rub"]), billed or Decimal(0)).quantize(
                Decimal("0.000001"), rounding=ROUND_CEILING)
        except (ga.GenError, KeyError, IndexError, TypeError, AttributeError) as e:
            error, cost = e, self.failed(step, router)
        if step["status"] in ("unknown", "held"):
            self.state.ledger.unknown(job)
        else:
            step["cost"] = str(cost)
            self.state.ledger.settle(job, cost)
        step["attempts"] = [{k: a.get(k) for k in ("outcome", "seconds", "usage")} for a in router.attempts]
        self.state.put(work, self._now())
        self.state.save(f"Ответ: {work['client']} шаг {n} {call.role} {step['status']}")
        self.note(work["client"], "call", role=call.role, status=step["status"], cost=step.get("cost"),
                  usage=step.get("usage"))
        if error is not None and step["status"] in ("refused", "held"):
            raise Halt("роутер отказал: " + step["error"])
        if error is None and cost > amount:
            raise Halt("роутер насчитал больше резерва")

    @staticmethod
    def failed(step: dict, router: GuardedRouter) -> Decimal | None:
        """Что известно о неудачном запросе. Отказ 4xx приходит до работы модели и не оплачивается, кроме 408 и 499:
        это срок и обрыв, модель могла отработать. На 5xx роутер прямо сказал, что ответа нет: шаг можно повторить,
        но резерв остается расходом. Остальное неизвестно."""
        outcomes = [a["outcome"] for a in router.attempts]
        step["error"] = outcomes[-1] if outcomes else "not_sent"
        if all(re.fullmatch(r"http_4(?!08|99)\d\d", x) for x in outcomes):
            step["status"] = "refused"
            return Decimal(0)
        step["status"] = "held" if re.fullmatch(r"http_5\d\d", outcomes[-1]) else "unknown"
        return None

    # --- статья ---

    def place(self, inp: Input, topic: ga.Topic, title: str, description: str, body: str) -> tuple[str, str]:
        """(путь, файл статьи) с датой на сегодня. Файл еще не записан."""
        day = self.date_for(inp, topic)
        path = ga.next_path(inp.cdir, day, topic.slug)
        return (path.relative_to(self.repo).as_posix(),
                ga.render(topic, title, description, body, day, inp.brief_sha[:12]))

    def evaluate(self, inp: Input, topic: ga.Topic, title: str, description: str, body: str) -> tuple[str, list]:
        """Файл статьи и замечания: правила репозитория, сходство со статьями других клиентов и сверка величин и ссылок
        с брифом."""
        rel, text = self.place(inp, topic, title, description, body)
        # Правила видят копию каталога одного клиента: испорченный файл соседа чужую статью не останавливает.
        with tempfile.TemporaryDirectory() as tmp:
            shutil.copytree(inp.cdir, Path(tmp) / "content" / inp.client, symlinks=True)
            path = Path(tmp) / rel
            path.parent.mkdir(exist_ok=True)
            path.write_text(text, encoding="utf-8", newline="\n")
            found = ca.run(Path(tmp) / "content", {rel}, self.today(), self.rules, Path(tmp))
        findings = [{"level": f.level, "code": f.code, "message": f.message} for f in found]
        # Автору называются только его строки: чей текст совпал, в замечание не попадает (#98). Строки словами, а не
        # номерами: номера относятся к файлу с карточкой, а автор видит свой ответ.
        rows = text.splitlines()
        for code, lines in oc.like_others(self.repo, self.rules, "refs/remotes/origin/main", inp.client, text):
            quoted = "; ".join(f"«{rows[n - 1].strip()[:80]}»" for n in lines[:3])
            findings.append({"level": "error", "code": code, "message":
                             "Похоже на чужую статью. Нужны другой пример, порядок и свои подзаголовки по брифу, а не "
                             "замена слов. Совпавшие места: " + quoted})
        urls = [p[0] for p in at.pages_of(inp.pages)]
        return text, findings + [{k: f[k] for k in ("level", "code", "message")}
                                 for f in ae.facts_check(inp.brief, text, urls)]

    def deliver(self, work: dict, inp: Input, topic: ga.Topic | None, text: str) -> None:
        """Один файл одним коммитом в main. Перед записью вход, допуск и правила проверяются еще раз."""
        for _ in range(4):
            self.sync()
            fresh = read_input(self.repo, work["client"], self._now())
            if (fresh.brief_sha, fresh.plan_sha if topic else "") != (work["brief_sha"], work["plan_sha"]):
                raise Refusal("input_changed")
            if topic is not None and topic.slug in fresh.have:
                raise Refusal("already_written")
            self.admit(work, fresh, topic)
            if topic is not None:
                meta, body = ca.parse_front_matter(text)
                parts = meta["title"], meta["description"], body
                rel, data = self.place(fresh, topic, *parts)
                _, findings = self.evaluate(fresh, topic, *parts)
                errors = sorted({f["code"] for f in findings if f["level"] == "error"})
                if errors:
                    close(work, "stopped", "rule_at_delivery:" + ",".join(errors))
                    return
            else:
                rel, data = f"content/{work['client']}/topics/{self.today().isoformat()}.json", text
                if (self.repo / rel).exists():
                    raise Refusal("topics_today")
            path = self.repo / rel
            path.parent.mkdir(exist_ok=True)
            path.write_text(data, encoding="utf-8", newline="\n")
            git(self.repo, "add", "--", rel)
            what = "Статья" if topic is not None else "Набор тем"
            git(self.repo, "commit", "-q", "-m", f"{what}: {work['client']}\n\nEcho-Work: {work['id']}")
            base = git(self.repo, "rev-parse", "HEAD^")
            bad, _ = ccr.check(self.repo, base, "HEAD")
            changed = git(self.repo, "diff", "--name-only", "--no-renames", base, "HEAD").splitlines()
            if bad or changed != [rel]:
                raise Halt("коммит статьи меняет лишнее")
            if push(self.repo, "main"):
                close(work, "delivered")
                work.update(file=rel, commit=git(self.repo, "rev-parse", "HEAD"))
                return
        raise Halt("main не принял статью: ветка занята")

    def advance(self, client: str) -> bool:
        """Довести одну работу клиента до итога. True: передана в main. Тему, которую клиент отклонил после выдачи плана,
        сервер не допускает (`no_topic`): начатая работа закрывается, ее расход остается, берется следующая тема."""
        while True:
            try:
                return self._advance(client)
            except TopicGone as e:
                self.note(client, "skipped", reason="server:no_topic", topic=str(e))
                self.denied.add((client, str(e)))
                for w in self.state.works(client):
                    if w["phase"] == "open" and w["kind"] == "articles" and w["topic"] == str(e):
                        close(w, "stale", "topic_gone")
                        self.state.put(w, self._now())
                        self.state.save(f"Темы нет в плане: {client}")

    def _advance(self, client: str) -> bool:
        work, inp = self.pick(client)
        topic = next((t for t in inp.topics if t.slug == work["topic"]), None) if work["kind"] == "articles" else None
        while True:
            if work["kind"] == "articles":
                move = next_article_move(work, inp, topic, self.rules,
                                         lambda *parts: self.evaluate(inp, topic, *parts))
            else:
                move = next_topics_move(work, inp, self.cfg.topics_total)
            if isinstance(move, Done):
                break
            self.pay(work, inp, topic, move)
        if move.reason:
            close(work, "stopped", move.reason)
        else:
            self.deliver(work, inp, topic, move.text)
        self.state.put(work, self._now())
        self.state.save(f"Итог: {client} {work['phase']}")
        self.stopped += work["phase"] == "stopped"
        self.note(client, work["phase"], kind=work["kind"], topic=work["topic"], id=work["id"][:12], reason=work["reason"],
                  commit=work.get("commit"), steps=len(work["steps"]), cost=spent(work))
        return work["phase"] == "delivered"

    def probe(self, client: str) -> str:
        """Что ответит сервер на следующую работу клиента. Модель не вызывается, журнал не записывается."""
        try:
            work, inp = self.pick(client)
            topic = next((t for t in inp.topics if t.slug == work["topic"]), None) if work["kind"] == "articles" else None
            self.admit(work, inp, topic)
        except TopicGone:
            return "server:no_topic"
        except (Refusal, Halt) as e:
            return str(e)
        return "ok"

    def refused(self, client: str, reason: str) -> None:
        """Клиент пропущен. Пока ждет названная владельцем первая тема, пропуск виден красным запуском."""
        self.note(client, "skipped", reason=reason)
        if reason.startswith(("first_topic", "server:")) and self.first_topic(client, self.state.works(client)):
            self.stopped += 1

    def run(self) -> int:
        """Код 0: все по плану, 1: остановлена работа или запуск, нужен взгляд человека."""
        self.recover()
        left, halted = self.cfg.per_run, None
        last = {c: "" for c in self.cfg.clients}
        for w in self.state.works():
            if w["client"] in last:
                last[w["client"]] = max(last[w["client"]], w["updated_at"])
        try:
            for client in sorted(last, key=lambda c: last[c]):  # дольше всех ждавший клиент первый
                if not left:
                    break
                self.sync()
                try:
                    left -= self.advance(client)
                except Refusal as e:
                    self.refused(client, str(e))
                except (Halt, StateError):
                    raise
                except Exception as e:  # noqa: BLE001 - сбой на данных одного клиента не останавливает остальных
                    self.state.discard()
                    self.stopped += 1
                    self.note(client, "error", reason=type(e).__name__)  # текст ошибки может нести данные клиента
        except LimitReached as e:
            self.note("-", "limit", reason=str(e))
        except (Halt, StateError) as e:
            halted = str(e)
            self.note("-", "halt", reason=halted)
        if halted is None:
            self.state.save("Состояние работ")
        return 1 if halted or self.stopped or any(e["event"] == "interrupted" for e in self.log) else 0


def spent(work: dict) -> str:
    """Расход работы. Неизвестный исход считается полным резервом."""
    return str(sum((Decimal(s.get("cost") or s["reserve"]) for s in work["steps"]), Decimal(0)))


def status(state: State, repo: Path, cfg: Config, now: dt.datetime) -> dict:
    day, month = periods(now)
    used = {"day": Decimal(0), "month": Decimal(0)}
    with state.ledger.connection() as db:
        for r in db.execute("SELECT day, month, reserved, actual, status FROM jobs WHERE status!='released'"):
            v = Decimal(r["reserved"] if r["actual"] is None else r["actual"]) / 1_000_000
            used["day"] += v if r["day"] == day else 0
            used["month"] += v if r["month"] == month else 0
    clients = {}
    for c in cfg.clients:
        try:
            inp = read_input(repo, c, now)
            clients[c] = {"plan": inp.queue.get("plan"), "reason": inp.queue.get("reason"), "articles": sum(inp.per_day.values()),
                          "free_topics": free_topics(inp)}
        except Refusal as e:
            clients[c] = {"reason": str(e)}
    works = [{"client": w["client"], "kind": w["kind"], "topic": w["topic"], "id": w["id"][:12], "phase": w["phase"],
              "reason": w["reason"], "steps": len(w["steps"]), "cost": spent(w), "commit": w.get("commit")}
             for w in state.works()]
    return {"mode": cfg.mode, "day_rub": str(used["day"]), "day_limit": cfg.day_rub, "month_rub": str(used["month"]),
            "month_limit": cfg.month_rub, "clients": clients, "works": works}


def release(state: State, ident: str, now: dt.datetime) -> str:
    """Человек сверил остановленную работу или удалил статью и разрешает начать заново. Прежний расход остается."""
    found = [w for w in state.works() if re.fullmatch(r"[0-9a-f]{12,64}", ident) and w["id"].startswith(ident)]
    if len(found) != 1 or found[0]["phase"] not in ("stopped", "delivered"):
        raise Halt("нет одной закрытой работы с таким id")
    close(found[0], "stale", "released:" + str(found[0]["reason"]))
    state.put(found[0], now)
    state.save(f"Повтор разрешен: {found[0]['client']}")
    return found[0]["id"][:12]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("command", choices=("run", "status", "init", "release"))
    ap.add_argument("--repo", required=True, type=Path)
    ap.add_argument("--state", required=True, type=Path)
    ap.add_argument("--rules", type=Path, default=Path(__file__).resolve().parents[1] / "content" / "quality.toml")
    ap.add_argument("--work", default="")
    a = ap.parse_args(argv)
    now, code = dt.datetime.now(dt.timezone.utc), 0
    try:
        cfg = load_config(a.repo / "author.toml")
        if a.command == "init":
            State(a.repo, a.state, create=True)
            result = {"init": "ok"}
        elif a.command == "run" and cfg.mode == "off":
            result = {"mode": "off"}
        elif a.command == "run" and cfg.mode == "trial" and os.environ.get("GITHUB_EVENT_NAME") == "schedule":
            result = {"mode": "trial", "schedule": "skipped"}  # испытание запускает только человек
        else:
            state = State(a.repo, a.state)
            if a.command == "release":
                result = {"released": release(state, a.work, now)}
            elif a.command == "status":
                result = status(state, a.repo, cfg, now)
                if os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL"):  # только в Actions: иначе спросить нечем
                    cycle = Cycle(a.repo, state, cfg, {}, key="")
                    result["admission"] = {c: cycle.probe(c) for c in cfg.clients}
            else:
                key = os.environ.get("ROUTER_AI_RU", "").strip()
                if not key:
                    raise Halt("нет секрета router_ai_ru")
                cycle = Cycle(a.repo, state, cfg, ca.load_config(a.rules), key=key)
                code = cycle.run()
                result = {"log": cycle.log, "status": status(state, a.repo, cfg, now)}
    except (Halt, StateError, LedgerError) as e:
        result, code = {"halt": str(e)}, 1
    except Exception as e:  # noqa: BLE001 - текст чужой ошибки может нести данные клиента
        result, code = {"halt": "сбой " + type(e).__name__}, 1
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return code


if __name__ == "__main__":
    sys.exit(main())
