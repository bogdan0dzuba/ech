#!/usr/bin/env python3
"""Не замедлилась ли проверка PR: полные прогоны CI за неделю против недели до нее (решение 1551, docs/CI-SPEED.md).

  python3 scripts/ci_times.py                 сравнить, назвать самую долгую часть и самые долгие файлы тестов
  python3 scripts/ci_times.py --weights       и записать свежие веса раскладки в app/tests/shard_weights.json

Только чтение GitHub через gh api. Берутся прогоны PR, поровну с каждых суток: вечер с одной тяжелой веткой неделю не
заменит. Очередь к машинам от нашего кода не зависит, поэтому сравниваются машинное время и самая долгая часть тестов, а
время с очередью печатается для справки. Код 0: не медленнее, 1: медленнее больше чем на 20%, 2: измерить не удалось.
"""
import argparse
import json
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median

from shard_timings import weights

ROOT = Path(__file__).resolve().parents[1]
REPO = "repos/bogdan0dzuba/ech"
WEIGHTS = ROOT / "app/tests/shard_weights.json"
PART = re.compile(r"^backend: часть \d+ из \d+$")
SLOWER = 1.2   # порог: колебания машин GitHub между неделями меньше
ENOUGH = 15    # меньше прогонов за неделю: случайность перевесит, вывода нет
PER_DAY = 5    # полных прогонов на сутки
# нет ответа GitHub или ответ не разобрать
BROKEN = (subprocess.SubprocessError, OSError, ValueError, KeyError, TypeError, AttributeError)
LOGS = 3       # прогонов main на веса файлов


def gh(path):
    return subprocess.run(["gh", "api", path], check=True, capture_output=True, text=True, timeout=60).stdout


def seconds(start, end):
    return (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds()


def measure(run, jobs):
    """Числа одного прогона или None: тесты сервера не запускались (правка только документов), был сбой или повтор."""
    done = [j for j in jobs if j["conclusion"] == "success"]
    parts = [j for j in done if PART.match(j["name"])]
    if not parts or run["run_attempt"] != 1 or any(j["conclusion"] not in ("success", "skipped") for j in jobs):
        return None
    spent = {j["name"]: seconds(j["started_at"], j["completed_at"]) for j in done}
    return {"id": run["id"], "wall": seconds(run["created_at"], max(j["completed_at"] for j in done)),
            "machine": sum(spent.values()), "part": max(spent[j["name"]] for j in parts),
            "backend": next((j["id"] for j in done if j["name"] == "backend"), None)}


def full_runs(query):
    """Полные прогоны из одного ответа GitHub, свежие первыми."""
    runs = json.loads(gh(f"{REPO}/actions/workflows/ci.yml/runs?status=success&{query}"))["workflow_runs"]
    with ThreadPoolExecutor(4) as pool:
        jobs = list(pool.map(lambda r: json.loads(gh(f"{REPO}/actions/runs/{r['id']}/jobs?per_page=100"))["jobs"], runs))
    return [m for m in map(measure, runs, jobs) if m]


def day(end):
    span = f"{end - timedelta(days=1):%Y-%m-%dT%H:%M:%SZ}..{end:%Y-%m-%dT%H:%M:%SZ}"
    return full_runs(f"event=pull_request&created={span}&per_page={PER_DAY * 3}")[:PER_DAY]


def week(end):
    with ThreadPoolExecutor(7) as pool:
        return [m for found in pool.map(day, (end - timedelta(days=n) for n in range(7))) for m in found]


def verdict(now, before):
    """Строки отчета и признак замедления; None: сравнивать не с чем."""
    lines, slower = [], False
    names = {"machine": "машинное время", "part": "самая долгая часть тестов сервера", "wall": "весь прогон с очередью"}
    if len(now) < ENOUGH or len(before) < ENOUGH:
        return [f"Сравнивать рано: полных прогонов {len(now)} за неделю и {len(before)} за неделю до нее, нужно по {ENOUGH}"], None
    for key, name in names.items():
        a, b = median(m[key] for m in before), median(m[key] for m in now)
        worse = key != "wall" and b > a * SLOWER
        slower |= worse
        lines.append(f"{'МЕДЛЕННЕЕ: ' if worse else ''}{name}: {b:.0f} с, было {a:.0f} с ({(b / a - 1) * 100:+.0f}%)")
    return lines + [f"Медианы: {len(now)} прогонов за неделю, {len(before)} за неделю до нее"], slower


def timings(job):
    """Времена файлов из журнала задания backend: шаг «Сводка времени файлов» печатает их одной строкой JSON."""
    try:
        log = gh(f"{REPO}/actions/jobs/{job}/logs")
    except subprocess.CalledProcessError:
        return None  # журнал удален по сроку
    line = re.search(r'^\S+ (\{"run_id":.*"file_phases_seconds":.*\})\s*$', log, re.M)
    return json.loads(line[1]) if line else None


def fresh_weights():
    """Веса только по main: у чужой ветки другой набор файлов. None: журналов не хватило."""
    found = [t for m in full_runs("branch=main&event=push&per_page=40") if m["backend"] and (t := timings(m["backend"]))]
    return weights(found[:LOGS]) if len(found) >= LOGS else None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--weights", action="store_true", help="записать свежие веса раскладки частей")
    args = parser.parse_args(argv)
    today = datetime.now(timezone.utc)
    try:
        lines, slower = verdict(now=week(today), before=week(today - timedelta(days=7)))
    except BROKEN as e:
        print(f"GitHub не ответил, скорость не измерена: {getattr(e, 'stderr', None) or e}")
        return 2
    print("\n".join(lines))
    try:
        result = fresh_weights()
    except BROKEN as e:  # вывод о скорости уже есть, терять его нельзя
        print(f"Журналы main не прочитаны: {getattr(e, 'stderr', None) or e}")
        result = None
    code = 2 if slower is None else int(slower)
    if result is None:
        print(f"Замеров файлов по main меньше {LOGS}: веса не пересчитаны")
        return code or (2 if args.weights else 0)
    longest = sorted(result["seconds"].items(), key=lambda x: -x[1])[:5]
    print("Самые долгие файлы тестов: " + ", ".join(f"{Path(f).name} {s:.0f} с" for f, s in longest))
    if args.weights:
        WEIGHTS.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"Записано: {WEIGHTS}, проверить python3 scripts/dev_check.py")
    return code


if __name__ == "__main__":
    sys.exit(main())
