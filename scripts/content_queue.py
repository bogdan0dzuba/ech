#!/usr/bin/env python3
"""Очередь работы запусков на подписке по состоянию ech-content (З8 docs/CLIENT-PIPELINE.md, решение 948).

Что делает. Читает полный клон ech-content (main и все ветки origin) и по каждому клиенту `content/<slug>/` говорит,
какая работа ждет первой. Запуск по расписанию (docs/CONTENT-QUEUE-RUN.md) берет `next` и выполняет одно задание по
правилам docs/CONTENT-GENERATION.md, разделы 2, 2а, 2б, 2г.

    python3 -E -s <ech>/scripts/content_queue.py --repo <клон ech-content> [--pr <ветка> ...] [--json]

`--pr` (много раз) это головные ветки открытых PR в ech-content (все страницы `pulls?state=open&per_page=100`).
Ветки читаются из клона (`refs/remotes/origin/*`), поэтому видна и работа без PR: ветка это захват задания.

Виды веток: `gen/<slug>/<имя>` (статьи), `topics/<slug>/<имя>` (набор тем), `plan/<slug>/<имя>` (перенос входа
человеком, очередь его не трогает; учитывается только при открытом PR), `rejected/<gen|topics>/<slug>/<ГГГГММДДTЧЧММССZ>-<имя>`
(отклоненная или брошенная работа: счетчик попыток по времени отказа в имени; старше REJECT_DAYS дней уходит в
`expired`, запуск ее удаляет). Слитая ветка (squash оставляет ее вне истории main) узнается по дереву: слияние ее с main
не меняет дерево main (`git merge-tree --write-tree`, как в решении 121), и в ней есть изменения, а не только пустой
захват. Такая ветка снимается кодом `merged` без записи в rejected/, от настройки автоудаления веток это не зависит.

Действия (`action`, по порядку важности): `cleanup` (поле `code`: `merged` слитая ветка, только удалить; `abandoned`
ветка без PR старше ABANDON_H часов и `duplicate` лишний захват: перенести в rejected/, закрыть PR, удалить;
`moved` перенос уже сделан: только закрыть PR и удалить), `review` (PR статей ждет проверки, раздел 2а), `merge_topics`
(PR набора тем ждет сверки и слияния), `topics` (вход есть, набора по sha256 текущего брифа нет, либо план написан, а
сервер не соберет следующий из старого набора: `need_next_set`), `articles`
(согласованный план не старше брифа, есть темы без статьи). Внутри одного вида первым идет клиент, у которого дольше
всего ничего не происходило (обход по кругу), чтобы один клиент не держал остальных. Набор тем, который за последние
REJECT_DAYS дней уже не удался, важнее статей не считается: повтор ждет в общем круге со статьями.

Коды без работы (`reason`): `no_input` (нет брифа или site-pages.tsv, бриф пуст или не UTF-8), `in_progress` (ветка автора без
PR, моложе ABANDON_H), `plan_pr_open` (открыт перенос входа человеком), `stuck` (PR без итога старше STUCK_H или
попыток вида за REJECT_DAYS дней не меньше MAX_REJECTS, у набора тем только по нынешнему брифу: нужен человек, клиент пропускается), `plan_stale` (бриф
менялся позже плана и текст его другой), `plan_error` (план или его история не читается: нужен человек),
`no_services` (запуск установил, что в этом брифе нет ни одной услуги или товара: ветка
`rejected/topics/<slug>/<время>-no_services-<имя>`; клиент ждет, пока текст брифа не сменится, ветка-отметка хранится
столько же), `index_hold` (Google не читает накопленные страницы сайта, сервер остановил новые статьи и темы:
docs/PAGE-WATCH.md, раздел 3; начатая работа доводится), `delete_failed` (ветку не удалось удалить, `--skip`: клиент ждет, остальные работают), `waiting_plan` (набор есть, план по нему не согласован), `needs_specialist` (для оставшихся тем нужна роль специалиста в
брифе), `plan_done` (все статьи уже есть, следующий план соберет сервер). Клиенты с `stuck`, `needs_specialist`, `plan_error` и `no_services`
названы отдельными списками; три последних считаются и при открытой ветке клиента. `tips`: SHA вершин веток, которые велено снять.

Вывод только служебный: slug, действие, ветка, счетчики, коды. Текста брифа, тем и статей нет: вывод можно
показывать только в сессии запуска: в нем имена папок клиентов (slug), а Issue «Очередь: нужен человек» лежит в публичном
`ech`, и туда идут только коды, счетчики и номера PR (docs/CONTENT-QUEUE-RUN.md, раздел 4). Сеть, база и модели не вызываются. Зависимость:
snowballstemmer (scripts/requirements-articles.txt), через generate_articles и check_articles.
"""
from __future__ import annotations

import argparse
import calendar
import datetime as dt
import hashlib
import json
import re
import subprocess
import sys
import time
from pathlib import Path

import check_topic_set as cts
import generate_articles as ga

HOLD_MARK = "# new_articles=index_share_hold"  # как app/echo_api/generation_input.HOLD_MARK (тест сверяет)
MARK_PREFIX = "# plan_sha="  # как app/echo_api/content_input.MARK_PREFIX (тест сверяет)
SLUG = r"[a-z0-9][a-z0-9-]{0,62}"
NAME = r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}"  # как scripts/check_gen_branch.BRANCH_RE
WORK_RE = re.compile(rf"^(gen|topics|plan)/({SLUG})/({NAME})$")
STAMP = r"\d{8}T\d{6}Z"  # время отказа в имени: отказы одной ветки в один день не совпадают по имени
REJECTED_RE = re.compile(rf"^rejected/(gen|topics)/({SLUG})/(?:({STAMP})-)?({NAME})$")
NO_SERVICES = "no_services-"  # начало имени отклоненной ветки topics: по этому брифу набор тем невозможен
ABANDON_H = 6  # ветка автора без PR дольше: автор прервался, захват снимается (3 статьи на Opus укладываются)
STUCK_H = 24  # PR без итога дольше: проверка не удается, нужен человек
REJECT_DAYS, MAX_REJECTS = 7, 3  # столько отклоненных попыток вида за неделю: клиент ждет человека
NEXT_SET_DAYS = 28  # новый набор по тому же брифу не чаще: сервер успевает собрать план из предыдущего
ORDER = {"cleanup": 0, "review": 1, "merge_topics": 2, "topics": 3, "articles": 4}


def rank(item: dict) -> int:
    """Место действия в очереди. Повтор неудавшегося набора тем статьи других клиентов не обгоняет."""
    if item["action"] == "topics" and item.get("rejected", {}).get("topics"):
        return ORDER["articles"]
    return ORDER[item["action"]]


def _git(repo: Path, *args) -> str | None:
    try:
        r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=60, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 else None


def _file(cdir: Path, name: str) -> Path | None:
    p = cdir / name
    return p if p.is_file() and not p.is_symlink() else None


def branches(repo: Path) -> list:
    """[(ветка без origin/, время вершины, SHA вершины)] всех веток origin. Ошибка Git останавливает очередь."""
    out = _git(repo, "for-each-ref", "--format=%(objectname) %(refname:strip=3) %(committerdate:unix)",
               "refs/remotes/origin/")
    if out is None:
        raise RuntimeError("Не удалось прочитать ветки origin")
    res = []
    for line in out.splitlines():
        sha, _, rest = line.partition(" ")
        name, _, ts = rest.rpartition(" ")
        if name and ts.isdigit():
            res.append((name, int(ts), sha))
    return res


def _git_merge_probe(repo: Path, *args) -> tuple[int, str]:
    """Коды 1 у merge-base и merge-tree имеют штатный смысл. Остальные сбои блокируют очередь."""
    try:
        r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=60, check=False)
    except (OSError, subprocess.SubprocessError):
        raise RuntimeError("Не удалось проверить слияние ветки") from None
    if r.returncode not in (0, 1):
        raise RuntimeError("Не удалось проверить слияние ветки")
    return r.returncode, r.stdout


def is_merged(repo: Path, ref: str) -> bool:
    """Проверяет дерево слияния. Ошибка Git не дает снять ветку как брошенную."""
    code, base = _git_merge_probe(repo, "merge-base", "HEAD", ref)
    if code == 1:
        return False  # общей базы нет
    base = base.strip()
    if not base:
        raise RuntimeError("Не удалось проверить слияние ветки")
    diff = _git(repo, "diff", "--name-only", base, ref)
    if diff is None:
        raise RuntimeError("Не удалось проверить слияние ветки")
    if not diff.strip():
        return False
    code, merged = _git_merge_probe(repo, "merge-tree", "--write-tree", "HEAD", ref)
    if code == 1:
        return False  # конфликт с main
    head = _git(repo, "rev-parse", "HEAD^{tree}")
    if not merged.strip() or not head or not head.strip():
        raise RuntimeError("Не удалось проверить слияние ветки")
    return merged.splitlines()[0].strip() == head.strip()


def stamp_time(stamp: str | None) -> int | None:
    try:
        return calendar.timegm(time.strptime(stamp, "%Y%m%dT%H%M%SZ")) if stamp else None
    except ValueError:
        return None


def last_commit_time(repo: Path, rel: str) -> int | None:
    """Время последнего коммита текущей ветки, менявшего путь. В ech-content main меняют только squash-слияния и
    прямые коммиты канала входа (решение 948), поэтому время коммита это время попадания в main."""
    out = (_git(repo, "log", "-1", "--format=%ct", "--", rel) or "").strip()
    return int(out) if out.isdigit() else None


def topic_set_shas(cdir: Path) -> set:
    """brief_sha всех наборов тем клиента (content/<slug>/topics/*.json); неразборный файл не в счет."""
    tdir = cdir / "topics"
    out = set()
    if tdir.is_symlink() or not tdir.is_dir():
        return out
    for p in sorted(tdir.glob("*.json")):
        if p.is_symlink() or not p.is_file():
            continue
        try:
            sha = json.loads(p.read_text(encoding="utf-8")).get("brief_sha")
        except (ValueError, RecursionError, AttributeError):  # RecursionError: глубокая вложенность JSON
            continue
        if isinstance(sha, str):
            out.add(sha)
    return out


def last_set(cdir: Path, brief_sha: str, today: dt.date | None = None) -> tuple[list, dt.date | None]:
    """(запросы, дата) набора с самой поздней датой по нынешнему брифу: его же берет доставка. Нет набора: ([], None).
    Набор с датой позже today (опечатка в имени) сервер не примет, здесь он тоже не в счет."""
    tdir = cdir / "topics"
    found: tuple = ([], None)
    for p in sorted(tdir.glob("*.json")) if tdir.is_dir() and not tdir.is_symlink() else []:
        if p.is_symlink() or not p.is_file():
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            day = dt.date.fromisoformat(p.stem)
            if data["brief_sha"] == brief_sha and not (today and day > today + dt.timedelta(days=1)):  # +1: пояс автора
                found = [str(t["query"]) for t in data["topics"]], day
        except (ValueError, KeyError, TypeError, RecursionError):
            continue
    return found


def free_topics(queries: list, taken: list) -> int:
    """Сколько тем набора не занято ни планом, ни статьей: из них сервер соберет следующий план."""
    used = {cts.st.topic_key(q) for q in taken}
    return sum(1 for q in queries if cts.st.topic_key(q) not in used)


def need_next_set(repo: Path, cdir: Path, brief_sha: str, now: int) -> bool:
    """План написан: нужен ли новый набор. Да, если свободных тем не хватит на план того же размера, и да, если план не
    менялся NEXT_SET_DAYS: сервер не собрал следующий, значит, свободные темы ему не годятся (отклонены клиентом, отказ
    Echo AI, есть своя страница), а очередь этих решений не видит."""
    today = dt.datetime.fromtimestamp(now, dt.timezone.utc).date()
    queries, day = last_set(cdir, brief_sha, today)
    if day and today - day < dt.timedelta(days=NEXT_SET_DAYS):
        return False
    planned = last_commit_time(repo, f"content/{cdir.name}/plan.tsv")
    if day and planned and now - planned >= NEXT_SET_DAYS * 86400:
        return True
    plan = [t.query for t in ga.load_plan(cdir)[0]]
    written = [a.meta["primary_query"] for a in ga.ca.load_client(cdir, []).articles if a.meta.get("primary_query")]
    return free_topics(queries, plan + written) < len(plan)


def plan_state(repo: Path, cdir: Path) -> dict:
    """Смена брифа после плана требует нового согласования до выдачи статей."""
    plan = _file(cdir, "plan.tsv")
    if plan is None:
        return {"state": "none"}
    # Порядок появления файлов в main задают коммиты, не часы автора или раннера.
    # Если последним меняли только бриф, план устарел. Совместный коммит допустим.
    paths = (f"content/{cdir.name}/brief-public.md", f"content/{cdir.name}/plan.tsv")
    log = ("log", "--first-parent", "-1", "--format=%H", "HEAD", "--")
    latest = _git(repo, *log, *paths)
    latest_plan = _git(repo, *log, paths[1])
    if (not latest or not latest_plan or _git(repo, "rev-parse", "--is-shallow-repository") != "false\n"
            or _git(repo, "--no-optional-locks", "status", "--porcelain", "--ignored", "--", *paths) != ""):
        return {"state": "error", "detail": "не подтверждена история плана и брифа"}
    if latest != latest_plan:
        # Бриф сменили и вернули прежний текст: план снова действует, а сервер его повторно не выдаст (отметка та же).
        same = _git(repo, "rev-parse", f"HEAD:{paths[0]}")
        if not same or same != _git(repo, "rev-parse", f"{latest_plan.strip()}:{paths[0]}"):
            return {"state": "stale"}
    try:
        topics, _notes = ga.load_plan(cdir)
        have, _per_day = ga.existing_articles(cdir)
    except ga.GenError as exc:
        return {"state": "error", "detail": str(exc).splitlines()[0][:200]}
    if not topics:
        return {"state": "error", "detail": "в плане нет ни одной полной карточки"}
    role = ga.ca.specialist_in_dir(cdir)
    unwritten = [t for t in topics if t.slug not in have]
    waiting = sum(t.ymyl != "нет" and role is None for t in unwritten)
    lines = plan.read_text(encoding="utf-8").splitlines()
    marked = any(line.startswith(MARK_PREFIX) for line in lines[:2])  # отметка сервера второй строкой (plan_text)
    return {"state": "ok", "topics": len(topics), "pending": len(unwritten) - waiting,
            "needs_specialist": waiting, "marked": marked}


def same_brief(repo: Path, slug: str, sha: str) -> bool:
    """Бриф клиента в main побайтно тот же, что был, когда ветка отошла от main. Правка брифа в самой ветке не в счет:
    иначе такие отказы обходили бы предел. Не прочитан: считается другим."""
    path = f"content/{slug}/brief-public.md"
    base = (_git(repo, "merge-base", "HEAD", sha) or "").strip() or sha
    now, then = _git(repo, "rev-parse", f"HEAD:{path}"), _git(repo, "rev-parse", f"{base}:{path}")
    return bool(now) and now == then


def is_empty_claim(repo: Path, sha: str) -> bool:
    """Ни один коммит ветки не менял файлов (и откаченная правка в счет): текстов клиента вне main она не несет."""
    base = (_git(repo, "merge-base", "HEAD", sha) or "").strip()
    return bool(base) and _git(repo, "log", "-m", "--format=", "--name-only", f"{base}..{sha}") == ""


def index_branches(repo: Path, heads: list, prs: set, now: int) -> tuple:
    """По slug: активные ветки работы по виду, число недавних отклонений по виду, время последней активности.
    Второе значение: ветки rejected/ старше REJECT_DAYS (срок хранения вышел, запуск их удаляет). Отметка no_services
    без своих файлов хранится, пока бриф тот же: без нее очередь снова дала бы заведомо невыполнимое задание."""
    by: dict = {}
    expired = []
    moved = {(m.group(1), m.group(2), sha) for name, _ts, sha in heads if (m := REJECTED_RE.match(name))}
    for name, ts, sha in heads:
        m = WORK_RE.match(name) or REJECTED_RE.match(name)
        if not m:
            continue
        kind, slug = m.group(1), m.group(2)
        rec = by.setdefault(slug, {"work": {}, "rejected": {}, "last": 0, "no_services": False})
        if name.startswith("rejected/"):
            at = stamp_time(m.group(3)) or ts
            rec["last"] = max(rec["last"], at)
            current = kind != "topics" or same_brief(repo, slug, sha)  # наборы по прежнему брифу попытками не считаются
            mark = kind == "topics" and current and m.group(4).startswith(NO_SERVICES)
            rec["no_services"] |= mark
            if now - at <= REJECT_DAYS * 86400:
                if current:
                    rec["rejected"][kind] = rec["rejected"].get(kind, 0) + 1
            elif not (mark and is_empty_claim(repo, sha)):
                expired.append(name)
            continue
        rec["last"] = max(rec["last"], ts)
        pr = name in prs
        if kind == "plan" and not pr:
            continue  # перенос входа человеком без открытого PR (слит или брошен): очередь его не касается
        merged = not pr and kind != "plan" and is_merged(repo, f"refs/remotes/origin/{name}")
        rec["work"].setdefault(kind, []).append({"branch": name, "age_h": (now - ts) / 3600, "pr": pr,
                                                 "merged": merged, "moved": (kind, slug, sha) in moved})
    for rec in by.values():
        for lst in rec["work"].values():
            lst.sort(key=lambda w: w["branch"])
    return by, sorted(expired)


def branch_action(kind: str, lst: list) -> tuple:
    """(действие, ветка, код снятия или причина) по активным веткам одного вида; без веток (None, None, None)."""
    done = [w for w in lst if w["merged"]]
    if done:  # слитая ветка осталась (удаление после слияния не прошло): убрать, это не отказ
        return "cleanup", done[0]["branch"], "merged"
    moved = [w for w in lst if w["moved"]]
    if moved:  # вершина уже в rejected/, не прошло только удаление: второй раз не переносить, попыткой не считать
        return "cleanup", moved[0]["branch"], "moved"
    if not lst:
        return None, None, None
    if len(lst) > 1:  # два захвата одного вида (запуски пересеклись): второй по имени снимается
        return "cleanup", lst[1]["branch"], "duplicate"
    w = lst[0]
    if not w["pr"]:
        if w["age_h"] > ABANDON_H:
            return "cleanup", w["branch"], "abandoned"
        return None, w["branch"], "in_progress"
    if w["age_h"] > STUCK_H:
        return None, w["branch"], "stuck"
    return ("review" if kind == "gen" else "merge_topics"), w["branch"], None


def valid_brief(brief: Path) -> bytes | None:
    try:
        raw = brief.read_bytes()
        return raw if raw.decode("utf-8").strip() else None
    except (OSError, UnicodeDecodeError):
        return None


def safe_plan_state(repo: Path, cdir: Path) -> dict:
    try:
        return plan_state(repo, cdir)
    except (OSError, UnicodeDecodeError):
        return {"state": "error", "detail": "не удалось прочитать файлы для проверки плана"}


def human_marks(repo: Path, cdir: Path) -> dict:
    """Чего ждет от человека план клиента, у которого открыта ветка работы. На выбор работы не влияет: без этого отметка
    в Issue «Очередь: нужен человек» снималась бы на время каждой проверки PR."""
    brief, pages = _file(cdir, "brief-public.md"), _file(cdir, "site-pages.tsv")
    if brief is None or pages is None or valid_brief(brief) is None:
        return {}
    plan = safe_plan_state(repo, cdir)
    if plan["state"] == "error":
        return {"plan": "error"}
    return {"needs_specialist": plan["needs_specialist"]} if plan.get("needs_specialist") else {}


def client_item(repo: Path, cdir: Path, info: dict, now: int, skip: frozenset = frozenset()) -> dict:
    slug = cdir.name
    item = {"slug": slug, "action": None, "branch": None, "reason": None}
    work, rejected = info.get("work", {}), info.get("rejected", {})
    # 1. Ветки работы: сначала то, что разблокирует (снять брошенное, проверить, слить)
    for kind in ("gen", "topics"):
        act, br, why = branch_action(kind, work.get(kind, []))
        if act == "cleanup" and br in skip:
            item.update(branch=br, reason="delete_failed")
            return item
        if act:
            item.update(action=act, branch=br)
            if why:
                item["code"] = why
            return item
        if why and item["reason"] is None:
            item.update(branch=br, reason=why)
    if item["reason"]:
        return item
    brief, pages = _file(cdir, "brief-public.md"), _file(cdir, "site-pages.tsv")
    if brief is None or pages is None:
        item["reason"] = "no_input"
        return item
    raw = valid_brief(brief)
    if raw is None:
        item["reason"] = "no_input"
        return item
    full = hashlib.sha256(raw).hexdigest()
    has_topics = full in topic_set_shas(cdir)
    plan = safe_plan_state(repo, cdir)
    item.update(topic_set=has_topics, plan=plan["state"], rejected=dict(rejected))
    if plan["state"] == "ok":
        item.update(plan_topics=plan["topics"], pending=plan["pending"],
                    needs_specialist=plan["needs_specialist"], marked=plan["marked"])
    if plan["state"] == "error":
        item.update(reason="plan_error", detail=plan["detail"])
        return item
    if HOLD_MARK in pages.read_text(encoding="utf-8", errors="replace").splitlines()[:1]:
        item["reason"] = "index_hold"  # новое не пишем, начатое выше доводится до конца
        return item
    # 2. Новая работа: предел попыток держит вне очереди клиента, у которого вид работы не получается
    if plan["state"] == "ok" and plan["pending"]:
        if rejected.get("gen", 0) >= MAX_REJECTS:
            item["reason"] = "stuck"
        else:
            item["action"] = "articles"
        return item
    if plan["state"] == "ok" and plan["needs_specialist"]:
        item["reason"] = "needs_specialist"
        return item
    next_set = plan["state"] == "ok" and need_next_set(repo, cdir, full, now)
    if plan["state"] == "ok" and not next_set:
        item["reason"] = "plan_done"
        return item
    if next_set or not has_topics:
        if work.get("plan"):
            item["reason"] = "plan_pr_open"  # перенос входа человеком (2б): ждать его слияния, PR не трогать
        elif info.get("no_services"):
            item["reason"] = "no_services"
        elif rejected.get("topics", 0) >= MAX_REJECTS:
            item["reason"] = "stuck"
        else:
            item["action"] = "topics"
        return item
    item["reason"] = "plan_stale" if plan["state"] == "stale" else "waiting_plan"
    return item


def has_current_set(cdir: Path) -> bool:
    raw = valid_brief(cdir / "brief-public.md")
    return raw is not None and hashlib.sha256(raw).hexdigest() in topic_set_shas(cdir)


def build(repo: Path, prs: list, now: int | None = None, skip: tuple = ()) -> dict:
    content = repo / "content"
    if content.is_symlink() or not content.is_dir():
        return {"clients": [], "next": None, "needs_specialist": [], "plan_error": [], "no_services": [],
                "stuck": [], "expired": [], "tips": {}}
    now = int(time.time()) if now is None else now
    heads = branches(repo)
    idx, expired = index_branches(repo, heads, set(prs), now)
    items, last = [], {}
    for cdir in sorted(content.iterdir()):
        if cdir.is_symlink() or not cdir.is_dir() or not ga.CLIENT_RE.fullmatch(cdir.name):
            continue
        info = idx.get(cdir.name, {})
        item = client_item(repo, cdir, info, now, frozenset(skip))
        if item["branch"]:
            item.update(human_marks(repo, cdir))
        items.append(item)
        last[cdir.name] = max(info.get("last", 0), last_commit_time(repo, f"content/{cdir.name}") or 0)
    work = sorted((i for i in items if i["action"]), key=lambda i: (rank(i), last[i["slug"]], i["slug"]))
    drop = {*expired, *(w["branch"] for w in work if w["action"] == "cleanup")}
    return {"clients": items, "next": work[0] if work else None,
            "needs_specialist": [i["slug"] for i in items if i.get("needs_specialist")],
            "plan_error": [i["slug"] for i in items if i.get("plan") == "error"],
            "no_services": [i["slug"] for i in items if idx.get(i["slug"], {}).get("no_services")
                            and (i["reason"] == "no_services" or not has_current_set(content / i["slug"]))],
            "stuck": [i["slug"] for i in items if i["reason"] == "stuck"], "expired": expired,
            "tips": {name: sha for name, _ts, sha in heads if name in drop}}


def text(res: dict) -> str:
    lines = []
    fields = ("code", "branch", "topic_set", "plan", "plan_topics", "pending", "needs_specialist", "marked")
    for i in res["clients"]:
        extra = " ".join(f"{k}={i[k]}" for k in fields if i.get(k) is not None)
        head = f"{i['slug']}: {i['action'] or '-'}" + (f" reason={i['reason']}" if i["reason"] else "")
        lines.append(f"{head} {extra}".rstrip())
    nxt = res["next"]
    lines.append("next: " + (f"{nxt['action']} {nxt['slug']}" + (f" {nxt['branch']}" if nxt["branch"] else "")
                             + (f" {nxt['code']}" if nxt.get("code") else "") if nxt else "-"))
    for key in ("stuck", "needs_specialist", "plan_error", "no_services", "expired"):
        if res.get(key):
            lines.append(f"{key}: " + " ".join(res[key]))
    lines += [f"tip: {name} {sha}" for name, sha in res.get("tips", {}).items()]
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", required=True, type=Path, help="полный клон ech-content (все ветки origin)")
    ap.add_argument("--pr", action="append", default=[], help="головная ветка открытого PR в ech-content")
    ap.add_argument("--skip", action="append", default=[], help="ветка cleanup, которую этот запуск снять не смог")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    res = build(a.repo, a.pr, skip=tuple(a.skip))
    print(json.dumps(res, ensure_ascii=False, indent=1) if a.json else text(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
