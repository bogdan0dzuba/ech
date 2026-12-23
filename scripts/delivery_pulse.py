#!/usr/bin/env python3
"""Пульс доставки: запускает доставки, которым пора, не дожидаясь расписания GitHub (docs/decisions/__PR__.md).

Вызывает .github/workflows/delivery-pulse.yml. Состояния своего нет: решение принимается по последнему запуску каждой
доставки на main. Запуск всегда без входов: reimport, purge и force_reconcile остаются только ручными.
Нужны gh, GH_TOKEN с actions: write и GITHUB_REPOSITORY. Код 1: хотя бы одну доставку не удалось проверить или запустить.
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
    if last["conclusion"] not in ("success", "cancelled"):
        interval = max(interval, AFTER_FAILURE)
    return age >= timedelta(minutes=interval), f"прошлый запуск {minutes} мин назад ({last['conclusion']}), интервал {interval}"


def gh(*args: str) -> str:
    done = subprocess.run([os.environ.get("GH_BIN", "gh"), "api", *args], capture_output=True, text=True, timeout=60)
    if done.returncode:
        raise RuntimeError((done.stderr or done.stdout).strip()[:300])
    return done.stdout


def last_run(base: str, workflow: str, query: str = "") -> dict | None:
    runs = json.loads(gh(f"{base}/{workflow}/runs?branch=main&per_page=1{query}"))["workflow_runs"]
    return runs[0] if runs else None


def main() -> int:
    base = f"repos/{os.environ['GITHUB_REPOSITORY']}/actions/workflows"
    failed = 0
    for workflow, interval in INTERVALS.items():
        try:
            if json.loads(gh(f"{base}/{workflow}"))["state"] != "active":
                print(f"{workflow}: выключен в GitHub, не запускаю")
                continue
            cause = last_run(base, CAUSES[workflow], "&status=completed") if workflow in CAUSES else None
            go, why = due(datetime.now(timezone.utc), last_run(base, workflow), interval, cause)
            if go:
                gh("-X", "POST", f"{base}/{workflow}/dispatches", "-f", "ref=main")
            print(f"{workflow}: {'запущен' if go else 'рано'}, {why}")
        except (RuntimeError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError, AttributeError) as e:
            failed = 1
            print(f"::error::{workflow}: {type(e).__name__}: {e}")
    return failed


if __name__ == "__main__":
    sys.exit(main())
