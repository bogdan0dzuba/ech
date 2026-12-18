#!/usr/bin/env python3
"""Очередь работы тредов на подписке по состоянию ech-content (З8 docs/CLIENT-PIPELINE.md, решение 130).

Что делает. Читает клон ech-content и по каждому клиенту `content/<slug>/` говорит, какая работа для треда Claude
ждет первой: набор тем (вход есть, набора по текущему брифу нет), статьи (согласованный план с темами без статьи),
проверка (открытый PR статей), слияние набора тем (открытый PR набора). Запуск по расписанию (docs/CONTENT-GENERATION.md, раздел 2г) берет одно задание и
выполняет его по правилам разделов 2, 2а и 2б; без очереди эти треды запускал координатор руками.

    python3 -E -s <ech>/scripts/content_queue.py --repo <ech-content> [--open-branch <ветка PR> ...] [--json]

`--open-branch` (можно много раз) это головные ветки открытых PR в ech-content: `gen/<slug>/...` (статьи ждут
проверки), `topics/<slug>/...` и `plan/<slug>/...` (набор тем ждет слияния). Клиент с открытым PR своего вида
работы новое задание этого вида не получает: двух авторов на одного клиента нет; вместо него он получает проверку
(`review`) или слияние набора (`merge_topics`).

Вывод только служебный: slug, вид работы, счетчики, коды причин. Текста брифа, тем и статей нет, поэтому вывод
можно показывать в чате проекта (раздел 2: имя клиента и тексты не выходят за ech-content; slug это имя папки).
Сеть, база и модели не вызываются. Зависимость: snowballstemmer (scripts/requirements-articles.txt), через
generate_articles и check_articles.

Коды (поле `reason` клиента без работы):
- `no_input`: нет brief-public.md или site-pages.tsv (сервер еще не выдал вход, причина в админке «Стратегия»);
- `plan_stale`: plan.tsv положен раньше последней версии брифа (клиент согласует план заново, решение 829);
- `plan_error`: plan.tsv не читается правилами генерации (код выхода 0, причина в `detail`);
- `waiting_plan`: набор тем по текущему брифу есть, согласованного плана еще нет (клиент, «Статьи -> План месяца»);
- `plan_done`: у всех тем плана есть статьи.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

import generate_articles as ga

MARK_PREFIX = "# plan_sha="  # как app/echo_api/content_input.MARK_PREFIX (тест сверяет)
BRANCH_RE = re.compile(r"^(gen|topics|plan)/([a-z0-9][a-z0-9-]{0,62})/")
# Сначала то, что разблокирует слияние (проверка статей, слияние набора тем), затем набор тем (первый шаг нового
# клиента), затем статьи.
ORDER = {"review": 0, "merge_topics": 1, "topics": 2, "articles": 3}


def _file(cdir: Path, name: str) -> Path | None:
    p = cdir / name
    return p if p.is_file() and not p.is_symlink() else None


def topic_set_shas(cdir: Path) -> set:
    """brief_sha всех наборов тем клиента (content/<slug>/topics/*.json). Неразборный файл пропускается: его отвергнет
    доставка, а очередь по нему не должна думать, что набор есть."""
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


def last_commit_time(repo: Path, rel: str) -> int | None:
    """Время последнего коммита, менявшего файл (секунды), или None без git и истории (мелкий клон: тогда plan_stale
    не определить, см. plan_state)."""
    try:
        r = subprocess.run(["git", "-C", str(repo), "log", "-1", "--format=%ct", "--", rel],
                           capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    out = r.stdout.strip()
    return int(out) if r.returncode == 0 and out.isdigit() else None


def plan_state(repo: Path, cdir: Path) -> dict:
    """Согласованный план (plan.tsv с отметкой сервера): сколько тем ждут статьи. План без отметки положен человеком
    и тоже годится (решение 829: его работа входа не трогает). Устаревший план (бриф менялся позже плана) не годится:
    статьи по нему CI отвергнет по brief_sha, а клиент еще не согласовал новый."""
    plan = _file(cdir, "plan.tsv")
    if plan is None:
        return {"state": "none"}
    slug = cdir.name
    tb = last_commit_time(repo, f"content/{slug}/brief-public.md")
    tp = last_commit_time(repo, f"content/{slug}/plan.tsv")
    if tb is not None and tp is not None and tb > tp:
        return {"state": "stale"}
    try:
        topics, _notes = ga.load_plan(cdir)
        have, _per_day = ga.existing_articles(cdir)
    except ga.GenError as exc:
        return {"state": "error", "detail": str(exc).splitlines()[0][:200]}
    role = ga.ca.specialist_in_dir(cdir)
    todo = [t for t in topics if t.slug not in have and (t.ymyl == "нет" or role is not None)]
    lines = plan.read_text(encoding="utf-8").splitlines()
    marked = any(line.startswith(MARK_PREFIX) for line in lines[:2])  # отметка сервера второй строкой (plan_text)
    return {"state": "ok", "topics": len(topics), "pending": len(todo), "marked": marked}


def client_item(repo: Path, cdir: Path, busy: dict) -> dict:
    slug = cdir.name
    item = {"slug": slug, "action": None, "reason": None}
    brief, pages = _file(cdir, "brief-public.md"), _file(cdir, "site-pages.tsv")
    if brief is None or pages is None:
        item["reason"] = "no_input"
        return item
    kinds = busy.get(slug, set())
    if "gen" in kinds:
        item["action"] = "review"  # открытый PR статей: сначала проверяющий тред (раздел 2а), потом новые статьи
    full = hashlib.sha256(brief.read_bytes()).hexdigest()
    has_topics = full in topic_set_shas(cdir)
    plan = plan_state(repo, cdir)
    item["topic_set"] = has_topics
    item["plan"] = plan["state"]
    if plan["state"] == "ok":
        item["plan_topics"], item["pending"], item["marked"] = plan["topics"], plan["pending"], plan["marked"]
    if plan["state"] == "error":
        item["detail"] = plan["detail"]
    if item["action"] == "review":
        return item
    if plan["state"] == "ok" and plan["pending"]:
        item["action"] = "articles"
        return item
    if plan["state"] == "ok":
        item["reason"] = "plan_done"
        return item
    if not has_topics:
        # открытый PR набора тем: сверить и слить его (раздел 2б: второй проверки текста не нужно, сверка состава
        # и check_topic_set); автор PR задание не берет, его берет следующий запуск, другая сессия. Открытый PR
        # при наборе по текущему брифу уже в main лишний: очередь его не замечает, закрывает сессия слияния.
        item["action"] = "merge_topics" if kinds & {"topics", "plan"} else "topics"
        return item
    item["reason"] = {"stale": "plan_stale", "error": "plan_error"}.get(plan["state"], "waiting_plan")
    return item


def busy_from(branches: list) -> dict:
    out: dict = {}
    for b in branches:
        m = BRANCH_RE.match(b.strip())
        if m:
            out.setdefault(m.group(2), set()).add(m.group(1))
    return out


def build(repo: Path, branches: list) -> dict:
    content = repo / "content"
    if content.is_symlink() or not content.is_dir():
        return {"clients": [], "next": None}
    busy = busy_from(branches)
    items = []
    for cdir in sorted(content.iterdir()):
        if cdir.is_symlink() or not cdir.is_dir() or not ga.CLIENT_RE.fullmatch(cdir.name):
            continue
        items.append(client_item(repo, cdir, busy))
    work = sorted((i for i in items if i["action"]), key=lambda i: (ORDER[i["action"]], i["slug"]))
    return {"clients": items, "next": work[0] if work else None}


def text(res: dict) -> str:
    lines = []
    for i in res["clients"]:
        extra = " ".join(f"{k}={i[k]}" for k in ("topic_set", "plan", "plan_topics", "pending", "marked") if k in i)
        lines.append(f"{i['slug']}: {i['action'] or '-'} {('reason=' + i['reason']) if i['reason'] else ''} {extra}"
                     .rstrip())
    nxt = res["next"]
    lines.append("next: " + (f"{nxt['action']} {nxt['slug']}" if nxt else "-"))
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", required=True, type=Path, help="клон ech-content")
    ap.add_argument("--open-branch", action="append", default=[], help="головная ветка открытого PR в ech-content")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    res = build(a.repo, a.open_branch)
    print(json.dumps(res, ensure_ascii=False, indent=1) if a.json else text(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
