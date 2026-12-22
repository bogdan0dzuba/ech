#!/usr/bin/env python3
"""CI main: проверено ли точно это дерево полным CI pull request перед слиянием (docs/CI-SPEED.md, 22.12.2026).

Слияние сжатием ветки, которая уже содержит вершину main, дает коммит с тем же деревом, что head PR: каждый файл
репозитория тот же, вместе с ci.yml и тестами. Полный CI этого head уже прогнал все проверки, повтор на main дает тот же
ответ через 5 минут. Тогда тяжелые задания CI main пропускаются (выход tested=true). Любое сомнение, сбой API или
неожиданный ответ: полная проверка.

Запуск: ci_same_tree.py <sha коммита main>; нужны gh, GH_TOKEN (actions, pull-requests, contents: read), GITHUB_REPOSITORY.
Печатает причину и строку tested=true|false в GITHUB_OUTPUT. Код всегда 0.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import subprocess
import sys

SHA_RE = re.compile(r"[0-9a-f]{40}")
CI_WORKFLOW = "ci.yml"
MAX_AGE = dt.timedelta(hours=24)  # старше: образ runner и даты в тестах могли измениться
# Задания, без которых запуск PR не полный (сверяет с ci.yml scripts/test_ci_same_tree.py)
FULL = ("Что изменено", "Проверка документов", "Нет содержимого внешних клиентов", "backend: проверка workflow",
        "backend: часть 1 из 4", "backend: часть 2 из 4", "backend: часть 3 из 4", "backend: часть 4 из 4", "backend",
        "frontend", "Доставка блога на поддомене", "Тильда в браузере (макет)",
        "Кабинет в браузере: desktop, часть 1", "Кабинет в браузере: desktop, часть 2",
        "Кабинет в браузере: iphone13, часть 1", "Кабинет в браузере: iphone13, часть 2",
        "Кабинет в браузере (демо-API)")
OPTIONAL = ("Текстовые страницы сайта",)  # идет, только если в PR есть site/pages


def gh_api(path):
    out = subprocess.run(["gh", "api", path], check=True, capture_output=True, text=True, timeout=30).stdout
    return json.loads(out)


def tested(api, repo, sha, now) -> tuple[bool, str]:
    """(проверено, причина). Исключения ловит main: они значат полную проверку."""
    if not SHA_RE.fullmatch(sha or ""):
        return False, "нет полного sha"
    commit = api("repos/%s/commits/%s" % (repo, sha))
    tree, parents = commit["commit"]["tree"]["sha"], [p["sha"] for p in commit["parents"]]
    if len(parents) != 1:
        return False, "не слияние сжатием"
    prs = [p for p in api("repos/%s/commits/%s/pulls?per_page=100" % (repo, sha))
           if p.get("merged_at") and p.get("merge_commit_sha") == sha and p["base"]["ref"] == "main"
           and p["base"]["repo"]["full_name"] == repo]
    if len(prs) != 1:
        return False, "нет одного влитого PR с этим коммитом"
    pr, head = prs[0], prs[0]["head"]["sha"]
    if ((pr["head"].get("repo") or {}).get("full_name")) != repo:
        return False, "PR не из этого репозитория"
    if api("repos/%s/commits/%s" % (repo, head))["commit"]["tree"]["sha"] != tree:
        return False, "дерево main не то, что у head PR %s (ветка отстала от main)" % pr["number"]
    # head содержит прежнюю вершину main: коммит слияния, на котором шел CI PR, имел то же дерево
    cmp = api("repos/%s/compare/%s...%s?per_page=1" % (repo, parents[0], head))
    if cmp.get("status") != "ahead" or cmp["merge_base_commit"]["sha"] != parents[0]:
        return False, "head PR %s не содержит прежнюю вершину main" % pr["number"]
    # PR открывали на другую ветку: его CI мог проверить слияние с ней, смена базы CI не перезапускает
    events = api("repos/%s/issues/%s/events?per_page=100" % (repo, pr["number"]))
    if len(events) >= 100 or any(e.get("event") == "base_ref_changed" for e in events):
        return False, "у PR %s меняли базу или событий слишком много" % pr["number"]
    runs = [r for r in api("repos/%s/actions/workflows/%s/runs?head_sha=%s&event=pull_request&per_page=100"
                           % (repo, CI_WORKFLOW, head))["workflow_runs"]
            if r["head_sha"] == head and r["event"] == "pull_request" and r["head_repository"]["full_name"] == repo]
    if not runs:
        return False, "у head PR %s нет запуска CI" % pr["number"]
    run = max(runs, key=lambda r: r["run_number"])
    if run["status"] != "completed" or run["conclusion"] != "success":
        return False, "последний CI head PR %s не зеленый" % pr["number"]
    if now - dt.datetime.fromisoformat(run["run_started_at"].replace("Z", "+00:00")) > MAX_AGE:
        return False, "CI PR %s старше суток" % pr["number"]
    page = api("repos/%s/actions/runs/%s/jobs?per_page=100" % (repo, run["id"]))
    jobs = page["jobs"]
    if page["total_count"] != len(jobs):
        return False, "список заданий CI PR неполный"
    names = sorted(j["name"] for j in jobs if j["name"] not in OPTIONAL)
    if names != sorted(FULL):
        return False, "состав заданий CI PR %s не полный" % pr["number"]
    bad = [j["name"] for j in jobs if j["conclusion"] != "success" and not (j["name"] in OPTIONAL and j["conclusion"] == "skipped")]
    if bad:
        return False, "в CI PR %s не прошли или пропущены: %s" % (pr["number"], ", ".join(sorted(bad)))
    return True, "то же дерево %s уже прошло полный CI PR %s: %s" % (tree[:12], pr["number"], run["html_url"])


def main(argv=None, api=gh_api) -> int:
    sha = (argv if argv is not None else sys.argv[1:] or [""])[0]
    try:
        ok, why = tested(api, os.environ["GITHUB_REPOSITORY"], sha, dt.datetime.now(dt.timezone.utc))
    except Exception as e:  # noqa: BLE001  сбой API или ответ не той формы: полная проверка
        ok, why = False, "узнать не удалось (%s)" % type(e).__name__
    print(("Повтор проверок не нужен: " if ok else "Полная проверка: ") + why)
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
        f.write("tested=%s\n" % ("true" if ok else "false"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
