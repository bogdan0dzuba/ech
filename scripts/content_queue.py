#!/usr/bin/env python3
"""Очередь работы запусков на подписке по состоянию ech-content (З8 docs/CLIENT-PIPELINE.md, решение 948).

Что делает. Читает полный клон ech-content (main и все ветки origin) и по каждому клиенту `content/<slug>/` говорит,
какая работа ждет первой. Запуск по расписанию (docs/CONTENT-QUEUE-RUN.md) берет `tasks`, по одному заданию на клиента,
и выполняет их по правилам docs/CONTENT-GENERATION.md, разделы 2, 2а, 2б, 2г.

    python3 -E -s <ech>/scripts/content_queue.py --repo <клон ech-content> [--pr <ветка> ...] [--json]

`--pr` (много раз) это головные ветки открытых PR в ech-content (все страницы `pulls?state=open&per_page=100`).
Ветки читаются из клона (`refs/remotes/origin/*`), поэтому видна и работа без PR: ветка это захват задания.

Виды веток: `gen/<slug>/<имя>` (статьи), `topics/<slug>/<имя>` (набор тем), `improve/<slug>/<имя>` (новые заголовки
вышедших страниц), `plan/<slug>/<имя>` (перенос входа
человеком, очередь его не трогает; учитывается только при открытом PR), `rejected/<gen|topics|improve>/<slug>/<ГГГГММДДTЧЧММССZ>-<имя>`
(отклоненная или брошенная работа: счетчик попыток по времени отказа в имени; старше REJECT_DAYS дней уходит в
`expired`, запуск ее удаляет). Слитая ветка (squash оставляет ее вне истории main) узнается по дереву: слияние ее с main
не меняет дерево main (`git merge-tree --write-tree`, как в решении 121), и в ней есть изменения, а не только пустой
захват. Такая ветка снимается кодом `merged` без записи в rejected/, от настройки автоудаления веток это не зависит.

Действия (`action`, по порядку важности): `cleanup` (поле `code`: `merged` слитая ветка, только удалить; `abandoned`
ветка без PR старше ABANDON_H часов и `duplicate` лишний захват: перенести в rejected/, закрыть PR, удалить;
`moved` вершина ветки, а у PR с убранными статьями ее родитель, уже в rejected/: только закрыть PR и удалить), `review` (PR статей ждет проверки, раздел 2а), `merge_topics`
(PR набора тем ждет сверки и слияния), `merge_improve` (то же с PR заголовков), `topics` (вход есть, набора по sha256 текущего брифа нет, либо план написан, а
сервер не соберет следующий из старого набора: `need_next_set`), `articles`
(согласованный план не старше брифа, есть темы без статьи), `improve` (в `improve-tasks.json` есть страницы без ответа;
раз в IMPROVE_EVERY_H часов у клиента, считая и неудачные попытки, идет раньше статей, а среди клиентов в общем круге с ними), `posts`
(у статей ближайших дней нет постов для соцсетей, `social_posts.due`; тот же порядок и та же частота; ветка `gen/<slug>/posts-...`, поэтому
проверяет и сливает ее `review`, но в отказы статей она не идет и зависший PR снимается сам), `research` (раз в RESEARCH_DAYS дней
разбор свежих чужих материалов, docs/TOPIC-RESEARCH.md; у клиента идет раньше набора тем и статей, ветка `topics/<slug>/research-...`: ни
идущая, ни неудавшаяся попытка набор и статьи не держит, повтор после неудачи через REJECT_DAYS дней). Внутри одного вида первым идет клиент, у которого дольше
всего ничего не происходило (обход по кругу), чтобы один клиент не держал остальных. Набор тем, который за последние
REJECT_DAYS дней уже не удался, важнее статей не считается: повтор ждет в общем круге со статьями.

`tasks` это задания одного запуска: пока есть `cleanup`, только они (после них очередь считают заново с `--no-cleanup`),
иначе первые
TASKS заданий, из них наборов тем не больше TOPIC_TASKS. Клиенты в `tasks` не повторяются. `skip_topics` у `articles`:
slug тем, которые за REJECT_DAYS дней отклонены MAX_REJECTS раз. Автор их пропускает, остальные темы плана пишутся. Остались
только такие темы, а статьи по другим есть: план считается написанным (`plan_done` или `topics`, если свободных тем в наборе не хватает).
Ветка `rejected/gen/<slug>/<время>-partial-<N>-<имя>`: из PR N приняты не все статьи, отказом клиента это не считается. Список `hard_topics`: клиенты с такими темами
(кроме `stuck`). `model` у `articles`: кто пишет ближайшие RUN_TOPICS тем, `opus` или `sonnet`. Opus берет тему, отклоненную
OPUS_AFTER раза за REJECT_DAYS дней, тему с `ymyl` не «нет», обновление страницы и актив с расчетом. Захват статей, прерванный без единого файла, считается
отдельно, предел MAX_BREAKS: обрыв запуска задевает сразу всех клиентов и о статьях не говорит.

Коды без работы (`reason`): `no_input` (нет брифа или site-pages.tsv, бриф пуст или не UTF-8), `in_progress` (ветка автора без
PR, моложе ABANDON_H), `plan_pr_open` (открыт перенос входа человеком), `stuck` (PR без итога старше STUCK_H,
попыток вида за REJECT_DAYS дней не меньше MAX_REJECTS, у набора тем только по нынешнему брифу, у статей только по
нынешнему плану, или из плана не прошла ни одна тема: нужен человек, клиент пропускается), `plan_stale` (бриф
менялся позже плана и текст его другой), `plan_error` (план или его история не читается: нужен человек),
`no_services` (запуск установил, что в этом брифе нет ни одной услуги или товара: ветка
`rejected/topics/<slug>/<время>-no_services-<имя>`; клиент ждет, пока текст брифа не сменится, ветка-отметка хранится
столько же), `index_hold` (Google не читает накопленные страницы сайта, сервер остановил новые статьи и темы:
docs/PAGE-WATCH.md, раздел 3; начатая работа доводится), `service_off` (сервер сообщил, что клиента не обслуживаем:
остановка, заявка на удаление или нет права на работу; заданий нет, убирается только слитая ветка; #1856), `delete_failed` (ветку не удалось удалить, `--skip`: клиент ждет, остальные работают), `waiting_plan` (набор есть, план по нему не согласован), `needs_specialist` (для оставшихся тем нужна роль специалиста в
брифе), `plan_done` (писать по плану больше нечего, следующий план соберет сервер). Клиенты с `stuck`, `needs_specialist`, `plan_error` и `no_services`
названы отдельными списками; три последних и `hard_topics` считаются и при открытой ветке клиента. `tips`: SHA вершин веток, которые велено снять.

Вывод только служебный: slug клиентов и пропущенных тем, действие, ветка, счетчики, коды. Текста брифа, тем и статей нет: вывод можно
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
from collections import Counter
from pathlib import Path

import check_improve
import check_research
import check_topic_set as cts
import generate_articles as ga
import social_posts
import wordstat_keys as wk

HOLD_MARK = "# new_articles=index_share_hold"  # как app/echo_api/generation_input.HOLD_MARK (тест сверяет)
MARK_PREFIX = "# plan_sha="  # как app/echo_api/content_input.MARK_PREFIX (тест сверяет)
SLUG = r"[a-z0-9][a-z0-9-]{0,62}"
NAME = r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}"  # как scripts/check_gen_branch.BRANCH_RE
WORK_RE = re.compile(rf"^(gen|topics|improve|plan)/({SLUG})/({NAME})$")
STAMP = r"\d{8}T\d{6}Z"  # время отказа в имени: отказы одной ветки в один день не совпадают по имени
REJECTED_RE = re.compile(rf"^rejected/(gen|topics|improve)/({SLUG})/(?:({STAMP})-)?({NAME})$")
NO_SERVICES = "no_services-"  # начало имени отклоненной ветки topics: по этому брифу набор тем невозможен
PARTIAL = "partial-"  # начало имени отклоненной ветки gen: часть статей PR принята, остальные вернулись в план
MAX_BREAKS = 6  # прерванных захватов статей без единого файла: сбой запуска задевает сразу всех, предел отдельный
TASKS, TOPIC_TASKS = 8, 1  # заданий за запуск; набор тем один: он ждет платный замер Вордстата
ABANDON_H = 6  # ветка автора без PR дольше: автор прервался, захват снимается (3 статьи на Opus укладываются)
STUCK_H = 24  # PR без итога дольше: проверка не удается, нужен человек
RUN_TOPICS = 3  # столько тем берет prepare за задание (docs/CONTENT-QUEUE-RUN.md, articles)
OPUS_AFTER = 2  # отказов темы: третью, последнюю попытку пишет Opus, а не та же модель
CALC = re.compile(r"расч[её]т|рассч|калькулятор|формул", re.IGNORECASE)  # актив с расчетом
REJECT_DAYS, MAX_REJECTS = 7, 3  # столько отклоненных попыток вида за неделю: клиент ждет человека
NEXT_SET_DAYS = 28  # новый набор по тому же брифу не чаще: сервер успевает собрать план из предыдущего
# ветка gen с постами для соцсетей: ее неудачи статьям клиента не мешают
POSTS_RE = re.compile(r"(?:partial-\d+-)?posts-")
# ветка topics с разбором чужих материалов: ее неудачи набору тем и статьям клиента не мешают
RESEARCH_RE = re.compile(r"research-")
RESEARCH_DAYS = 28  # разбор чужих материалов: не чаще на клиента
IMPROVE_EVERY_H = 20  # заголовки вышедших страниц: не чаще раза в день на клиента, остальное время идет статьям
ORDER = {"cleanup": 0, "review": 1, "merge_topics": 2, "merge_improve": 2, "topics": 3, "articles": 4, "improve": 4, "posts": 4,
         "research": 4}


def rank(item: dict) -> int:
    """Место действия в очереди. Повтор неудавшегося набора тем статьи других клиентов не обгоняет. Разбор клиента, у
    которого еще нет набора тем, идет наравне с набором: иначе он задержал бы первый план."""
    if item["action"] == "research" and not item["topic_set"]:
        return ORDER["topics"]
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


def last_commit_time(repo: Path, rel: str, *exclude: str) -> int | None:
    """Время последнего коммита текущей ветки, менявшего путь. В ech-content main меняют только squash-слияния и
    прямые коммиты канала входа (решение 948), поэтому время коммита это время попадания в main."""
    out = (_git(repo, "log", "-1", "--format=%ct", "--", rel, *(f":(exclude,literal){x}" for x in exclude)) or "").strip()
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


def need_next_set(repo: Path, cdir: Path, brief_sha: str, now: int, only_hard: bool = False) -> bool:
    """План написан: нужен ли новый набор. Да, если свободных тем не хватит на план того же размера, и да, если план не
    менялся NEXT_SET_DAYS: сервер не собрал следующий, значит, свободные темы ему не годятся (отклонены клиентом, отказ
    Echo AI, есть своя страница), а очередь этих решений не видит.
    И да, если после набора вышел новый разбор чужих материалов: иначе его вопросы до тем не дойдут.
    only_hard: в плане остались одни трижды отклоненные темы. Если и в наборе свободных тем нет, срок короче: ждать, что
    сервер соберет план из него, незачем."""
    today = dt.datetime.fromtimestamp(now, dt.timezone.utc).date()
    queries, day = last_set(cdir, brief_sha, today)
    plan = [t.query for t in ga.load_plan(cdir)[0]]
    written = [a.meta["primary_query"] for a in ga.ca.load_client(cdir, []).articles if a.meta.get("primary_query")]
    free = free_topics(queries, plan + written)
    if day and today - day < dt.timedelta(days=REJECT_DAYS if only_hard and not free else NEXT_SET_DAYS):
        return False
    research = check_research.latest(cdir, today)
    if research:
        rel = f"content/{cdir.name}"
        found = last_commit_time(repo, f"{rel}/{check_research.FOLDER}/{research[0]}.json")
        if (found or 0) > (last_commit_time(repo, f"{rel}/topics/{day}.json") or 0):
            return True
    planned = last_commit_time(repo, f"content/{cdir.name}/plan.tsv")
    if day and planned and now - planned >= NEXT_SET_DAYS * 86400:
        return True
    return free < len(plan)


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
    ready = [t.slug for t in unwritten if t.ymyl == "нет" or role is not None]
    lines = plan.read_text(encoding="utf-8").splitlines()
    marked = any(line.startswith(MARK_PREFIX) for line in lines[:2])  # отметка сервера второй строкой (plan_text)
    strong = {t.slug for t in unwritten if t.ymyl != "нет" or t.decision != "новая" or CALC.search(t.asset)}
    return {"state": "ok", "topics": len(topics), "pending": len(ready), "ready": ready, "strong": strong,
            "needs_specialist": len(unwritten) - len(ready), "marked": marked}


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


def only_removes(repo: Path, old: str, new: str) -> bool:
    changes = (_git(repo, "diff", "--no-renames", "--name-status", old, new) or "").splitlines()
    return bool(changes) and all(line.startswith("D\t") for line in changes)


def branch_topics(repo: Path, slug: str, sha: str) -> set:
    """Темы (slug статей клиента), которые писала ветка."""
    base = (_git(repo, "merge-base", "HEAD", sha) or "").strip()
    names = _git(repo, "diff", "--name-only", base, sha) if base else None
    return {m.group(4) for n in (names or "").splitlines() if (m := ga.FILE_RE.match(n)) and m.group(1) == slug}


def index_branches(repo: Path, heads: list, prs: set, now: int) -> tuple:
    """По slug: активные ветки работы по виду, число недавних отклонений по виду, время последней активности.
    Второе значение: ветки rejected/ старше REJECT_DAYS (срок хранения вышел, запуск их удаляет). Отметка no_services
    без своих файлов хранится, пока бриф тот же: без нее очередь снова дала бы заведомо невыполнимое задание."""
    by: dict = {}
    expired = []
    moved = {(m.group(1), m.group(2), sha) for name, _ts, sha in heads
             if (m := REJECTED_RE.match(name)) and not m.group(4).startswith(PARTIAL)}
    trimmed = {(m.group(1), m.group(2), sha) for name, _ts, sha in heads
               if (m := REJECTED_RE.match(name)) and m.group(4).startswith(PARTIAL)}
    for name, ts, sha in heads:
        m = WORK_RE.match(name) or REJECTED_RE.match(name)
        if not m:
            continue
        prefix, slug = m.group(1), m.group(2)
        tail = m.group(4) if name.startswith("rejected/") else m.group(3)
        kind = "research" if prefix == "topics" and RESEARCH_RE.match(tail) else prefix
        rec = by.setdefault(slug, {"work": {}, "rejected": {}, "last": 0, "no_services": False,
                                    "topic_rejects": Counter(), "gen_rejects": [], "breaks": 0, "improve_rejected": 0, "posts_rejected": 0})
        if name.startswith("rejected/"):
            at = stamp_time(m.group(3)) or ts
            rec["last"] = max(rec["last"], at)
            if kind == "improve":
                rec["improve_rejected"] = max(rec["improve_rejected"], at)
            if kind == "gen" and POSTS_RE.match(m.group(4)):
                rec["posts_rejected"] = max(rec["posts_rejected"], at)
                if now - at > REJECT_DAYS * 86400:
                    expired.append(name)
                elif not m.group(4).startswith(PARTIAL):
                    rec["rejected"]["posts"] = rec["rejected"].get("posts", 0) + 1
                continue
            current = kind != "topics" or same_brief(repo, slug, sha)  # наборы по прежнему брифу попытками не считаются
            mark = kind == "topics" and current and m.group(4).startswith(NO_SERVICES)
            rec["no_services"] |= mark
            if now - at <= REJECT_DAYS * 86400:
                if kind == "gen":
                    rec["topic_rejects"].update(branch_topics(repo, slug, sha))
                if kind == "gen" and is_empty_claim(repo, sha):
                    rec["breaks"] += 1
                elif current and not (kind == "gen" and m.group(4).startswith(PARTIAL)):
                    rec["rejected"][kind] = rec["rejected"].get(kind, 0) + 1
                    if kind == "gen":
                        rec["gen_rejects"].append(at)
            elif not (mark and is_empty_claim(repo, sha)):
                expired.append(name)
            continue
        rec["last"] = max(rec["last"], ts)
        pr = name in prs
        if kind == "plan" and not pr:
            continue  # перенос входа человеком без открытого PR (слит или брошен): очередь его не касается
        # PR закрыт после приема части статей, а ветка осталась: ее проверенная вершина уже в partial
        parent = "" if pr else (_git(repo, "rev-parse", "--verify", "-q", f"{sha}^") or "").strip()
        cut = (prefix, slug, parent) in trimmed and only_removes(repo, parent, sha)
        merged = not pr and kind != "plan" and is_merged(repo, f"refs/remotes/origin/{name}")
        rec["work"].setdefault(kind, []).append({"branch": name, "age_h": (now - ts) / 3600, "pr": pr,
                                                 "merged": merged, "moved": cut or (prefix, slug, sha) in moved})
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
    if w["age_h"] > STUCK_H and (kind in ("improve", "research") or POSTS_RE.match(w["branch"].split("/")[2])):
        # заголовки, посты и разбор не держат статьи клиента: попросим заново
        return "cleanup", w["branch"], "abandoned"
    if w["age_h"] > STUCK_H:
        return None, w["branch"], "stuck"
    if kind == "research":  # PR разбора сливает запуск, который его открыл
        return None, w["branch"], "in_progress"
    return {"gen": "review", "topics": "merge_topics", "improve": "merge_improve"}[kind], w["branch"], None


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


def hard_topics(ready: list, info: dict) -> list:
    return [t for t in ready if info.get("topic_rejects", {}).get(t, 0) >= MAX_REJECTS]


def author_model(plan: dict, hard: list, info: dict) -> str:
    """Кто пишет темы этого задания: те же первые RUN_TOPICS тем плана без пропускаемых, что возьмет prepare."""
    now = [t for t in plan["ready"] if t not in hard][:RUN_TOPICS]
    rejects = info.get("topic_rejects", {})
    return "opus" if any(t in plan["strong"] or rejects.get(t, 0) >= OPUS_AFTER for t in now) else "sonnet"


def failed_articles(repo: Path, cdir: Path, info: dict) -> int:
    """Отказов статей подряд по нынешнему плану. Прежние отказы не держат новый план: он дает другие темы."""
    planned = last_commit_time(repo, f"content/{cdir.name}/plan.tsv") or 0
    return sum(1 for at in info.get("gen_rejects", []) if at >= planned)


def human_marks(repo: Path, cdir: Path, info: dict) -> dict:
    """Чего ждет от человека план клиента, у которого открыта ветка работы. На выбор работы не влияет: без этого отметка
    в Issue «Очередь: нужен человек» снималась бы на время каждой проверки PR."""
    if wk.service_off(cdir):
        return {}
    brief, pages = _file(cdir, "brief-public.md"), _file(cdir, "site-pages.tsv")
    if brief is None or pages is None or valid_brief(brief) is None:
        return {}
    plan = safe_plan_state(repo, cdir)
    if plan["state"] == "error":
        return {"plan": "error"}
    if plan["state"] != "ok":
        return {}
    marks = {"needs_specialist": plan["needs_specialist"], "hard": hard_topics(plan["ready"], info)}
    return {k: v for k, v in marks.items() if v}


def want_improve(repo: Path, cdir: Path, info: dict, now: int) -> bool:
    """Есть вышедшие страницы, которым сервер просит новый заголовок (docs/PAGE-IMPROVE.md). Человек здесь не нужен: после
    MAX_REJECTS отказов ждем, пока они устареют. Неудачная попытка тоже занимает место в IMPROVE_EVERY_H: иначе она
    повторялась бы каждый запуск раньше статей."""
    if info.get("rejected", {}).get("improve", 0) >= MAX_REJECTS or not check_improve.open_tasks(cdir):
        return False
    last = max(last_commit_time(repo, f"content/{cdir.name}/improve") or 0, info.get("improve_rejected", 0))
    return now - last >= IMPROVE_EVERY_H * 3600


def want_posts(repo: Path, cdir: Path, info: dict, now: int) -> bool:
    """Статьям ближайших дней не хватает постов для соцсетей (docs/SOCIAL-POSTS.md). Не вышло: сервер соберет анонс сам,
    поэтому человека не зовем, а повторяем не чаще, чем заголовки."""
    # пачка могла выйти неполной (статья без материала для поста): без отсчета от нее очередь не дошла бы до статей
    last = max(last_commit_time(repo, f":(glob)content/{cdir.name}/*/channels/**") or 0, info.get("posts_rejected", 0))
    if info.get("rejected", {}).get("posts", 0) >= MAX_REJECTS or now - last < IMPROVE_EVERY_H * 3600:
        return False
    try:
        return social_posts.due(cdir, dt.datetime.fromtimestamp(now + 3 * 3600, dt.UTC).date())
    except (OSError, UnicodeDecodeError):
        return False


def want_research(repo: Path, cdir: Path, info: dict, now: int) -> bool:
    """Пора посмотреть свежие чужие материалы (docs/TOPIC-RESEARCH.md). Идет другая попытка, прежняя за REJECT_DAYS не
    удалась или в брифе нет услуг: набор тем и статьи идут без разбора."""
    if info.get("work", {}).get("research") or info.get("rejected", {}).get("research") or info.get("no_services"):
        return False
    month = dt.datetime.fromtimestamp(now, dt.timezone.utc).strftime("%Y-%m")
    if (cdir / check_research.FOLDER / f"{month}.json").exists():  # файл один на месяц
        return False
    return now - (last_commit_time(repo, f"content/{cdir.name}/{check_research.FOLDER}") or 0) >= RESEARCH_DAYS * 86400


def base_item(repo: Path, cdir: Path, info: dict, now: int, skip: frozenset, improve: bool, cleanup: bool) -> dict:
    """Действие клиента без учета разбора чужих материалов."""
    posts = improve
    slug = cdir.name
    item = {"slug": slug, "action": None, "branch": None, "reason": None}
    work, rejected = info.get("work", {}), info.get("rejected", {})
    if wk.service_off(cdir):  # сервер не примет ни тем, ни статей: только убрать уже ненужную ветку
        item["reason"] = "service_off"
        for kind in ("gen", "topics", "improve", "research"):
            act, br, why = branch_action(kind, work.get(kind, []))
            if why in ("merged", "moved") and br not in skip:
                item.update(action=act, branch=br, code=why)
                break
        return item
    # 1. Ветки работы: сначала то, что разблокирует (снять брошенное, проверить, слить)
    for kind in ("gen", "topics", "improve", "research"):
        act, br, why = branch_action(kind, work.get(kind, []))
        if kind == "research" and (not act or br in skip or not cleanup):
            continue  # чужой разбор идет или не снялся: набор тем и статьи его не ждут
        if act == "cleanup" and br in skip and kind == "improve":
            improve = False  # неснятая ветка заголовков ждет следующего запуска, статьи клиента идут дальше
            continue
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
    if improve and want_improve(repo, cdir, info, now):  # план, бриф и запрет новых статей здесь ни при чем: страница уже вышла
        item["action"] = "improve"
        return item
    if posts and want_posts(repo, cdir, info, now):  # статья уже принята: запрет новых статей и ожидание плана ни при чем
        item["action"] = "posts"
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
    hard = hard_topics(plan["ready"], info) if plan["state"] == "ok" else []
    if plan["state"] == "ok" and plan["pending"]:
        item["skip_topics"] = hard
        written = plan["topics"] - plan["pending"] - plan["needs_specialist"]
        if len(hard) == plan["pending"] and not written:
            item["reason"] = "stuck"  # не прошла ни одна тема: дело не в темах, и другой план сервер не соберет
            return item
        if len(hard) < plan["pending"]:
            if failed_articles(repo, cdir, info) >= MAX_REJECTS or info.get("breaks", 0) >= MAX_BREAKS:
                item["reason"] = "stuck"
            else:
                item.update(action="articles", model=author_model(plan, hard, info))
            return item
        # остались только темы, которые три раза не прошли проверку: план считаем написанным, нужны другие темы
    if plan["state"] == "ok" and plan["needs_specialist"]:
        item["reason"] = "needs_specialist"
        return item
    next_set = plan["state"] == "ok" and need_next_set(repo, cdir, full, now, only_hard=bool(hard))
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


def client_item(repo: Path, cdir: Path, info: dict, now: int, skip: frozenset = frozenset(), improve: bool = True,
                cleanup: bool = True) -> dict:
    """improve=False: только статьи и темы (исполнитель scripts/author_cycle.py заголовков, постов и разбора не пишет).
    cleanup=False: второй счет за запуск, снимать ветки уже пробовали."""
    item = base_item(repo, cdir, info, now, skip, improve, cleanup)
    # Разбор идет раньше набора тем и статей: они берут из него вопросы. Начатую работу он не прерывает, а там, где ждут
    # человека или сервер запретил новое, не нужен. Поле plan есть, только если очередь дошла до выбора новой работы.
    free = "plan" in item and item["reason"] not in ("stuck", "plan_error", "index_hold")
    if improve and free and want_research(repo, cdir, info, now):
        item.update(action="research", reason=None)
        item.pop("model", None)  # модель была для статей
    return item


def has_current_set(cdir: Path) -> bool:
    raw = valid_brief(cdir / "brief-public.md")
    return raw is not None and hashlib.sha256(raw).hexdigest() in topic_set_shas(cdir)


def pick_tasks(work: list, cleanup: bool = True) -> list:
    """Задания одного запуска из упорядоченной очереди. Снятие веток меняет очередь, поэтому идет отдельно. Второй раз за
    запуск (cleanup=False) клиенты, у которых снимать еще есть что, ждут следующего запуска и остальных не держат."""
    dirty = [i for i in work if i["action"] == "cleanup"]
    if dirty and cleanup:
        return dirty
    work = [i for i in work if i["action"] != "cleanup"]
    topics = [i["slug"] for i in work if i["action"] == "topics"][:TOPIC_TASKS]
    return [i for i in work if i["action"] != "topics" or i["slug"] in topics][:TASKS]


def build(repo: Path, prs: list, now: int | None = None, skip: tuple = (), cleanup: bool = True) -> dict:
    content = repo / "content"
    if content.is_symlink() or not content.is_dir():
        return {"clients": [], "next": None, "tasks": [], "hard_topics": [], "needs_specialist": [], "plan_error": [], "no_services": [],
                "stuck": [], "expired": [], "tips": {}}
    now = int(time.time()) if now is None else now
    heads = branches(repo)
    idx, expired = index_branches(repo, heads, set(prs), now)
    items, last = [], {}
    for cdir in sorted(content.iterdir()):
        if cdir.is_symlink() or not cdir.is_dir() or not ga.CLIENT_RE.fullmatch(cdir.name):
            continue
        info = idx.get(cdir.name, {})
        item = client_item(repo, cdir, info, now, frozenset(skip), cleanup=cleanup)
        if item["branch"]:
            item.update(human_marks(repo, cdir, info))
        items.append(item)
        last[cdir.name] = max(info.get("last", 0), last_commit_time(
            repo, f"content/{cdir.name}", f"content/{cdir.name}/{check_improve.TASKS}") or 0)  # задания кладет сервер сам: это не работа с клиентом
    work = sorted((i for i in items if i["action"]), key=lambda i: (rank(i), last[i["slug"]], i["slug"]))
    drop = {*expired, *(w["branch"] for w in work if w["action"] == "cleanup")}
    return {"clients": items, "next": work[0] if work else None, "tasks": pick_tasks(work, cleanup),
            "needs_specialist": [i["slug"] for i in items if i.get("needs_specialist")],
            "hard_topics": [i["slug"] for i in items
                            if i["reason"] != "stuck" and (i.get("skip_topics") or i.get("hard"))],
            "plan_error": [i["slug"] for i in items if i.get("plan") == "error"],
            "no_services": [i["slug"] for i in items if idx.get(i["slug"], {}).get("no_services")
                            and i["reason"] != "service_off" and (i["reason"] == "no_services" or not has_current_set(content / i["slug"]))],
            "stuck": [i["slug"] for i in items if i["reason"] == "stuck"], "expired": expired,
            "tips": {name: sha for name, _ts, sha in heads if name in drop}}


def text(res: dict) -> str:
    lines = []
    fields = ("code", "branch", "topic_set", "plan", "plan_topics", "pending", "needs_specialist", "marked", "model")
    for i in res["clients"]:
        extra = " ".join(f"{k}={i[k]}" for k in fields if i.get(k) is not None)
        head = f"{i['slug']}: {i['action'] or '-'}" + (f" reason={i['reason']}" if i["reason"] else "")
        lines.append(f"{head} {extra}".rstrip())
    nxt = res["next"]
    lines.append("next: " + (f"{nxt['action']} {nxt['slug']}" + (f" {nxt['branch']}" if nxt["branch"] else "")
                             + (f" {nxt['code']}" if nxt.get("code") else "") if nxt else "-"))
    lines.append(f"tasks: {len(res['tasks'])}")
    for key in ("stuck", "hard_topics", "needs_specialist", "plan_error", "no_services", "expired"):
        if res.get(key):
            lines.append(f"{key}: " + " ".join(res[key]))
    lines += [f"tip: {name} {sha}" for name, sha in res.get("tips", {}).items()]
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", required=True, type=Path, help="полный клон ech-content (все ветки origin)")
    ap.add_argument("--pr", action="append", default=[], help="головная ветка открытого PR в ech-content")
    ap.add_argument("--skip", action="append", default=[], help="ветка cleanup, которую этот запуск снять не смог")
    ap.add_argument("--no-cleanup", action="store_true", help="второй счет за запуск: клиенты с cleanup ждут следующего")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    res = build(a.repo, a.pr, skip=tuple(a.skip), cleanup=not a.no_cleanup)
    print(json.dumps(res, ensure_ascii=False, indent=1) if a.json else text(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
