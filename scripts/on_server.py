#!/usr/bin/env python3
"""На сервере ли PR и когда проверить снова (docs/CI-SPEED.md, «сколько ждет человек»).

  python3 scripts/on_server.py 1367

Первая строка ответа это состояние. Коды: 0 готово (на сервере и живые проверки прошли, либо выкат не нужен);
3 рано, в ответе «проверить через N мин» (столько и ставить таймеру); 2 само не доедет, нужен разбор. Только чтение.
"""
import argparse
import datetime as dt
import json
import subprocess
import sys

import deploy_auto_gate as gate

REPO = "bogdan0dzuba/ech"
READY, STUCK, WAIT = 0, 2, 3
# Минуты по замеру 22.12.2026: CI main без повтора 1, с повтором 5; выкат с живыми проверками 4,5
CI_SHORT, CI_FULL, DEPLOY = 1, 5, 5
LIMIT = 30  # дольше не ждать: запуск встал
LIVE_JOB = "Живые проверки после выката"


def gh_api(path):
    return json.loads(subprocess.run(["gh", "api", path], check=True, capture_output=True, text=True, timeout=60).stdout)


def minutes(stamp, now):
    return (now - dt.datetime.fromisoformat(stamp.replace("Z", "+00:00"))).total_seconds() / 60


def pr_files(api, number):
    files, page = [], 1
    while True:
        got = api(f"repos/{REPO}/pulls/{number}/files?per_page=100&page={page}")
        files += [n for f in got for n in (f["filename"], f.get("previous_filename")) if n]
        if len(got) < 100:
            return files
        page += 1


def wait(why, left):
    left = max(1, round(left))
    return WAIT, f"{why}. Проверить через {left} мин"


def live_checks(api):
    """Итог живых проверок последнего выката: (код, текст)."""
    kind, run = gate.last_server_action(api, REPO, "")
    if kind != "deploy":
        return STUCK, "последним на сервере был не выкат, а откат или неизвестное действие"
    url = f"https://github.com/{REPO}/actions/runs/{run}"
    # last_server_action пропускает более новый выкат, если его задание упало или переключение еще идет
    for newer in api(f"repos/{REPO}/actions/workflows/deploy.yml/runs?per_page=100")["workflow_runs"]:
        if newer["id"] == run:
            break
        if newer["conclusion"] == "skipped":
            continue
        for job in api(f"repos/{REPO}/actions/runs/{newer['id']}/jobs?per_page=50")["jobs"]:
            step = next((s for s in job.get("steps") or [] if s["name"] == gate.SWITCH_STEP), None)
            if job["name"] != gate.DEPLOY_JOB or not step or step["conclusion"] == "skipped":
                continue
            if job["conclusion"] is None and step["status"] == "in_progress":
                return wait("релиз переключается", 1)
            if job["conclusion"] not in (None, "success"):
                return STUCK, f"последний выкат начал переключать релиз и не закончил: {newer['html_url']}"
    everything = api(f"repos/{REPO}/actions/runs/{run}/jobs?per_page=50")["jobs"]
    if any(j["conclusion"] is None for j in everything):
        return wait("код уже на сервере, выкат завершает проверки", 1)
    jobs = [j for j in everything if j["name"].startswith(LIVE_JOB)]
    if not jobs or any(j["conclusion"] != "success" for j in jobs):
        return STUCK, f"код на сервере, но живые проверки не прошли: {url}"
    return READY, f"живые проверки прошли: {url}"


def status(number, api, version, now):
    pr = api(f"repos/{REPO}/pulls/{number}")
    if not pr.get("merged_at"):
        return (STUCK, "PR закрыт без слияния") if pr["state"] == "closed" else (
            WAIT, "PR еще не влит: жди события PR или сообщения приемщика, таймер не нужен")
    sha = pr["merge_commit_sha"]
    files = pr_files(api, number)
    extra = "".join(f". {text}, проверь этот запуск отдельно" for start, text in (
        ("ops/", "ops/ применяет sysupdate.yml"), ("site/pages/", "Тексты выкладывает site-blog-sync.yml"))
        if any(f.startswith(start) for f in files))
    if not any(gate.is_release_path(f) for f in files):
        return READY, "влит, выкат продукта не нужен" + extra
    if not version:
        return STUCK, "не удалось прочитать версию на сервере"
    if version == sha or api(f"repos/{REPO}/compare/{sha}...{version}")["status"] == "ahead":
        code, text = live_checks(api)
        return code, f"на сервере, версия {version[:8]}: {text}{extra}" if code == READY else text
    merged = minutes(pr["merged_at"], now)
    deploys = [r for r in api(f"repos/{REPO}/actions/workflows/deploy.yml/runs?per_page=30")["workflow_runs"]
               if r["conclusion"] not in ("skipped", "cancelled") and minutes(r["created_at"], now) <= merged]
    going = [r for r in deploys if r["status"] != "completed"]
    if going and max(minutes(r["created_at"], now) for r in going) > LIMIT:
        return STUCK, f"выкат идет дольше {LIMIT} минут: {going[-1]['html_url']}"
    if going:
        return wait("выкат идет", DEPLOY - min(minutes(r["created_at"], now) for r in going))
    runs = [r for r in api(f"repos/{REPO}/actions/workflows/ci.yml/runs?event=push&branch=main&per_page=30")["workflow_runs"]
            if minutes(r["created_at"], now) <= merged + 1]
    checking = [r for r in runs if r["status"] != "completed"]
    if checking and max(minutes(r["created_at"], now) for r in checking) > LIMIT:
        return STUCK, f"проверка main идет дольше {LIMIT} минут: {checking[-1]['html_url']}"
    if checking:
        age = min(minutes(r["created_at"], now) for r in checking)
        return wait("проверка main идет, потом выкат", (CI_SHORT if age < CI_SHORT else max(1, CI_FULL - age)) + DEPLOY)
    done = [r for r in deploys if r["status"] == "completed"]
    if done and done[0]["conclusion"] != "success":
        return STUCK, f"автовыкат остановился, причина в запуске {done[0]['html_url']} (docs/COORDINATION.md §5)"
    if runs and runs[0]["conclusion"] not in ("success", "cancelled"):
        return STUCK, f"проверка main не прошла: {runs[0]['html_url']}"
    if merged < CI_FULL + DEPLOY:
        return wait("запуск выката еще не появился", 2)
    return STUCK, "влит, но ни проверки main, ни выката не видно: посмотри запуски «Выкат»"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("pr", type=int)
    number = ap.parse_args(argv).pr
    try:
        code, text = status(number, gh_api, gate.read_version("https://echo-ai.tech", tries=2), dt.datetime.now(dt.timezone.utc))
    except Exception as e:  # noqa: BLE001  любой сбой это «неизвестно», а не «готово»
        code, text = STUCK, f"узнать не удалось: {(getattr(e, 'stderr', None) or repr(e)).strip()[:300]}"
    print(f"PR {number}: {text}")
    return code


if __name__ == "__main__":
    sys.exit(main())
