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
ветка без PR старше ABANDON_H часов и `duplicate` лишний захват: перенести в rejected/, закрыть PR, удалить), `review` (PR статей ждет проверки, раздел 2а), `merge_topics`
(PR набора тем ждет сверки и слияния), `topics` (вход есть, набора по sha256 текущего брифа нет), `articles`
(согласованный план не старше брифа, есть темы без статьи). Внутри одного вида первым идет клиент, у которого дольше
всего ничего не происходило (обход по кругу), чтобы один клиент не держал остальных.

Коды без работы (`reason`): `no_input` (нет брифа или site-pages.tsv, бриф пуст или не UTF-8), `in_progress` (ветка автора без
PR, моложе ABANDON_H), `plan_pr_open` (открыт перенос входа человеком), `stuck` (PR без итога старше STUCK_H или
попыток вида за REJECT_DAYS дней не меньше MAX_REJECTS: нужен человек, клиент пропускается), `plan_stale` (бриф
менялся позже плана), `plan_error`, `waiting_plan` (набор есть, клиент не согласовал план), `plan_done`.

Вывод только служебный: slug, действие, ветка, счетчики, коды. Текста брифа, тем и статей нет: вывод можно
показывать в Issue и чате (имя папки клиента это slug). Сеть, база и модели не вызываются. Зависимость:
snowballstemmer (scripts/requirements-articles.txt), через generate_articles и check_articles.
"""
from __future__ import annotations

import argparse
import calendar
import hashlib
import json
import re
import subprocess
import sys
import time
from pathlib import Path

import generate_articles as ga

MARK_PREFIX = "# plan_sha="  # как app/echo_api/content_input.MARK_PREFIX (тест сверяет)
SLUG = r"[a-z0-9][a-z0-9-]{0,62}"
NAME = r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}"  # как scripts/check_gen_branch.BRANCH_RE
WORK_RE = re.compile(rf"^(gen|topics|plan)/({SLUG})/({NAME})$")
STAMP = r"\d{8}T\d{6}Z"  # время отказа в имени: отказы одной ветки в один день не совпадают по имени
REJECTED_RE = re.compile(rf"^rejected/(gen|topics)/({SLUG})/(?:({STAMP})-)?({NAME})$")
ABANDON_H = 6  # ветка автора без PR дольше: автор прервался, захват снимается (3 статьи на Opus укладываются)
STUCK_H = 24  # PR без итога дольше: проверка не удается, нужен человек
REJECT_DAYS, MAX_REJECTS = 7, 3  # столько отклоненных попыток вида за неделю: клиент ждет человека
ORDER = {"cleanup": 0, "review": 1, "merge_topics": 2, "topics": 3, "articles": 4}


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
    """[(ветка без origin/, время вершины)] всех веток origin. Без git или истории: пусто."""
    out = _git(repo, "for-each-ref", "--format=%(refname:strip=3) %(committerdate:unix)", "refs/remotes/origin/")
    res = []
    for line in (out or "").splitlines():
        name, _, ts = line.rpartition(" ")
        if name and ts.isdigit():
            res.append((name, int(ts)))
    return res


def is_merged(repo: Path, ref: str) -> bool:
    """Ветка уже в main (HEAD клона): в ней есть изменения от общей базы, а слияние с main не меняет дерево main.
    Пустой захват (только пустые коммиты) не слит. Конфликт или сбой git: не слита."""
    base = (_git(repo, "merge-base", "HEAD", ref) or "").strip()
    if not base:
        return False
    if not (_git(repo, "diff", "--name-only", base, ref) or "").strip():
        return False
    merged = (_git(repo, "merge-tree", "--write-tree", "HEAD", ref) or "").strip()
    head = (_git(repo, "rev-parse", "HEAD^{tree}") or "").strip()
    return bool(merged) and merged.splitlines()[0] == head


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
        except (ValueError, UnicodeDecodeError, AttributeError):
            continue
        if isinstance(sha, str):
            out.add(sha)
    return out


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
        return {"state": "stale"}
    try:
        topics, _notes = ga.load_plan(cdir)
        have, _per_day = ga.existing_articles(cdir)
    except ga.GenError as exc:
        return {"state": "error", "detail": str(exc).splitlines()[0][:200]}
    if not topics:
        return {"state": "error", "detail": "в плане нет ни одной полной карточки"}
    role = ga.ca.specialist_in_dir(cdir)
    todo = [t for t in topics if t.slug not in have and (t.ymyl == "нет" or role is not None)]
    lines = plan.read_text(encoding="utf-8").splitlines()
    marked = any(line.startswith(MARK_PREFIX) for line in lines[:2])  # отметка сервера второй строкой (plan_text)
    return {"state": "ok", "topics": len(topics), "pending": len(todo), "marked": marked}


def index_branches(repo: Path, heads: list, prs: set, now: int) -> tuple:
    """По slug: активные ветки работы по виду, число недавних отклонений по виду, время последней активности.
    Второе значение: ветки rejected/ старше REJECT_DAYS (срок хранения вышел, запуск их удаляет)."""
    by: dict = {}
    expired = []
    for name, ts in heads:
        m = WORK_RE.match(name) or REJECTED_RE.match(name)
        if not m:
            continue
        kind, slug = m.group(1), m.group(2)
        rec = by.setdefault(slug, {"work": {}, "rejected": {}, "last": 0})
        if name.startswith("rejected/"):
            at = stamp_time(m.group(3)) or ts
            rec["last"] = max(rec["last"], at)
            if now - at <= REJECT_DAYS * 86400:
                rec["rejected"][kind] = rec["rejected"].get(kind, 0) + 1
            else:
                expired.append(name)
            continue
        rec["last"] = max(rec["last"], ts)
        pr = name in prs
        if kind == "plan" and not pr:
            continue  # перенос входа человеком без открытого PR (слит или брошен): очередь его не касается
        merged = not pr and kind != "plan" and is_merged(repo, f"refs/remotes/origin/{name}")
        rec["work"].setdefault(kind, []).append({"branch": name, "age_h": (now - ts) / 3600, "pr": pr,
                                                 "merged": merged})
    for rec in by.values():
        for lst in rec["work"].values():
            lst.sort(key=lambda w: w["branch"])
    return by, sorted(expired)


def branch_action(kind: str, lst: list) -> tuple:
    """(действие, ветка, код снятия или причина) по активным веткам одного вида; без веток (None, None, None)."""
    done = [w for w in lst if w["merged"]]
    if done:  # слитая ветка осталась (удаление после слияния не прошло): убрать, это не отказ
        return "cleanup", done[0]["branch"], "merged"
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


def client_item(repo: Path, cdir: Path, info: dict) -> dict:
    slug = cdir.name
    item = {"slug": slug, "action": None, "branch": None, "reason": None}
    work, rejected = info.get("work", {}), info.get("rejected", {})
    # 1. Ветки работы: сначала то, что разблокирует (снять брошенное, проверить, слить)
    for kind in ("gen", "topics"):
        act, br, why = branch_action(kind, work.get(kind, []))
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
    try:
        raw = brief.read_bytes()
        valid = bool(raw.decode("utf-8").strip())
    except (OSError, UnicodeDecodeError):
        valid = False
    if not valid:
        item["reason"] = "no_input"
        return item
    full = hashlib.sha256(raw).hexdigest()
    has_topics = full in topic_set_shas(cdir)
    try:
        plan = plan_state(repo, cdir)
    except (OSError, UnicodeDecodeError):
        plan = {"state": "error", "detail": "не удалось прочитать файлы для проверки плана"}
    item.update(topic_set=has_topics, plan=plan["state"], rejected=dict(rejected))
    if plan["state"] == "ok":
        item.update(plan_topics=plan["topics"], pending=plan["pending"], marked=plan["marked"])
    if plan["state"] == "error":
        item.update(reason="plan_error", detail=plan["detail"])
        return item
    # 2. Новая работа: предел попыток держит вне очереди клиента, у которого вид работы не получается
    if plan["state"] == "ok" and plan["pending"]:
        if rejected.get("gen", 0) >= MAX_REJECTS:
            item["reason"] = "stuck"
        else:
            item["action"] = "articles"
        return item
    if plan["state"] == "ok":
        item["reason"] = "plan_done"
        return item
    if not has_topics:
        if work.get("plan"):
            item["reason"] = "plan_pr_open"  # перенос входа человеком (2б): ждать его слияния, PR не трогать
        elif rejected.get("topics", 0) >= MAX_REJECTS:
            item["reason"] = "stuck"
        else:
            item["action"] = "topics"
        return item
    item["reason"] = "plan_stale" if plan["state"] == "stale" else "waiting_plan"
    return item


def build(repo: Path, prs: list, now: int | None = None) -> dict:
    content = repo / "content"
    if content.is_symlink() or not content.is_dir():
        return {"clients": [], "next": None, "stuck": [], "expired": []}
    now = int(time.time()) if now is None else now
    idx, expired = index_branches(repo, branches(repo), set(prs), now)
    items, last = [], {}
    for cdir in sorted(content.iterdir()):
        if cdir.is_symlink() or not cdir.is_dir() or not ga.CLIENT_RE.fullmatch(cdir.name):
            continue
        info = idx.get(cdir.name, {})
        items.append(client_item(repo, cdir, info))
        last[cdir.name] = max(info.get("last", 0), last_commit_time(repo, f"content/{cdir.name}") or 0)
    work = sorted((i for i in items if i["action"]), key=lambda i: (ORDER[i["action"]], last[i["slug"]], i["slug"]))
    return {"clients": items, "next": work[0] if work else None,
            "stuck": [i["slug"] for i in items if i["reason"] == "stuck"], "expired": expired}


def text(res: dict) -> str:
    lines = []
    for i in res["clients"]:
        extra = " ".join(f"{k}={i[k]}" for k in ("code", "branch", "topic_set", "plan", "plan_topics", "pending", "marked")
                         if i.get(k) is not None)
        head = f"{i['slug']}: {i['action'] or '-'}" + (f" reason={i['reason']}" if i["reason"] else "")
        lines.append(f"{head} {extra}".rstrip())
    nxt = res["next"]
    lines.append("next: " + (f"{nxt['action']} {nxt['slug']}" + (f" {nxt['branch']}" if nxt["branch"] else "")
                             + (f" {nxt['code']}" if nxt.get("code") else "") if nxt else "-"))
    if res.get("stuck"):
        lines.append("stuck: " + " ".join(res["stuck"]))
    if res.get("expired"):
        lines.append("expired: " + " ".join(res["expired"]))
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", required=True, type=Path, help="полный клон ech-content (все ветки origin)")
    ap.add_argument("--pr", action="append", default=[], help="головная ветка открытого PR в ech-content")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    res = build(a.repo, a.pr)
    print(json.dumps(res, ensure_ascii=False, indent=1) if a.json else text(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
