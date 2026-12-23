#!/usr/bin/env python3
"""Пульс доставки: запускает доставки, которым пора, не дожидаясь расписания GitHub (docs/decisions/1455.md).

Вызывает .github/workflows/delivery-pulse.yml. Состояния своего нет: решение принимается по последнему запуску каждой
доставки на main. Запуск всегда без входов: reimport, purge и force_reconcile остаются только ручными.
Нужны gh, GH_TOKEN с actions: write и GITHUB_REPOSITORY. Код 1: доставку не удалось проверить или запустить либо
после прошлого пульса закончилась сбоем одна из доставок (ее запускал бот, и письма GitHub о сбое никому не приходят).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone

# доставка: через сколько минут после начала прошлого запуска пора снова
INTERVALS = {
    "site-blog-sync.yml": 15,
    "content-deliver.yml": 20,
    "blog-deliver.yml": 30,
    "content-input.yml": 60,
}
# доставка: работа, после завершения которой ждать интервал не нужно (публикатор сливает статьи внутри «Запуска API»)
CAUSES = {"site-blog-sync.yml": "launch-api.yml"}
AFTER_FAILURE = 60  # прошлый запуск красный: повтор не чаще раза в час
PULSE = "delivery-pulse.yml"
QUIET = ("success", "cancelled", "skipped", "neutral")  # остальные исходы красные
ERRORS = (RuntimeError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError, AttributeError)
STUCK = 60          # незаконченный запуск старше этого доставку не держит


def when(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def due(now: datetime, last: dict | None, interval: int, cause: dict | None = None) -> tuple[bool, str]:
    """Пора ли запускать доставку: last ее последний запуск, cause последний законченный запуск работы-причины."""
    if last is None:
        return True, "запусков еще не было"
    started = when(last["created_at"])
    age = now - started
    minutes = int(age.total_seconds() // 60)
    done = last["status"] == "completed"
    # работа, которая еще не началась, сама увидит свежее состояние; начатая могла прочитать его до причины
    if not done and last["status"] != "in_progress" and age < timedelta(minutes=STUCK):
        return False, "запуск уже в очереди"
    if cause and when(cause["updated_at"]) >= started:
        return True, "после прошлого запуска закончился «Запуск API»"
    if not done:
        return (True, f"прошлый запуск не закончен {minutes} мин") if age >= timedelta(minutes=STUCK) else (False, "идет")
    if last["conclusion"] not in QUIET:
        interval = max(interval, AFTER_FAILURE)
    return age >= timedelta(minutes=interval), f"прошлый запуск {minutes} мин назад ({last['conclusion']}), интервал {interval}"


def gh(*args: str) -> str:
    done = subprocess.run([os.environ.get("GH_BIN", "gh"), "api", *args], capture_output=True, text=True, timeout=60)
    if done.returncode:
        raise RuntimeError((done.stderr or done.stdout).strip()[:300])
    return done.stdout


def runs(base: str, workflow: str, query: str) -> list[dict]:
    return json.loads(gh(f"{base}/{workflow}/runs?branch=main&{query}"))["workflow_runs"]


def last_cause(base: str, workflow: str) -> dict | None:
    """Последний законченный запуск работы-причины. Вытесненный из очереди (cancelled) ничего не делал."""
    done = [r for r in runs(base, workflow, "status=completed&per_page=10") if r["conclusion"] != "cancelled"]
    return max(done, key=lambda r: when(r["updated_at"]), default=None)


def window(base: str, now: datetime) -> tuple[datetime | None, datetime]:
    """От создания прошлого отработавшего пульса до создания этого: каждый красный запуск попадает ровно в одно окно."""
    pulses = runs(base, PULSE, "per_page=50")
    me = next((when(r["created_at"]) for r in pulses if str(r["id"]) == os.environ.get("GITHUB_RUN_ID")), now)
    before = [when(r["created_at"]) for r in pulses if r["conclusion"] in ("success", "failure") and when(r["created_at"]) < me]
    return max(before, default=None), me


def fresh_red(recent: list[dict], since: datetime | None, until: datetime) -> list[dict]:
    """Красные запуски доставки, законченные в этом окне."""
    return [r for r in recent if r["status"] == "completed" and r["conclusion"] not in QUIET
            and since is not None and since < when(r["updated_at"]) <= until]


def main() -> int:
    base = f"repos/{os.environ['GITHUB_REPOSITORY']}/actions/workflows"
    now = datetime.now(timezone.utc)
    failed = 0
    try:
        since, until = window(base, now)
    except ERRORS as e:
        failed, since, until = 1, None, now
        print(f"::error::{PULSE}: {type(e).__name__}: {e}")
    for workflow, interval in INTERVALS.items():
        try:
            recent = runs(base, workflow, "per_page=20")
            # доставку запустил бот, письма о ее сбое никто не получит: о нем сообщает красный пульс, один раз на запуск
            for red in fresh_red(recent, since, until):
                failed = 1
                print(f"::error::{workflow}: доставка закончилась сбоем ({red['conclusion']}), смотреть {red['html_url']}")
            cause = last_cause(base, CAUSES[workflow]) if workflow in CAUSES else None
            go, why = due(datetime.now(timezone.utc), recent[0] if recent else None, interval, cause)
            if go and json.loads(gh(f"{base}/{workflow}"))["state"] != "active":
                print(f"{workflow}: выключен в GitHub, не запускаю")
                continue
            if go:
                gh("-X", "POST", f"{base}/{workflow}/dispatches", "-f", "ref=main")
            print(f"{workflow}: {'запущен' if go else 'рано'}, {why}")
        except ERRORS as e:
            failed = 1
            print(f"::error::{workflow}: {type(e).__name__}: {e}")
    return failed


if __name__ == "__main__":
    sys.exit(main())
