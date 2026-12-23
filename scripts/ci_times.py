#!/usr/bin/env python3
"""Не замедлилась ли проверка PR: полные прогоны CI за неделю против недели до нее (решение __PR__, docs/CI-SPEED.md).

  python3 scripts/ci_times.py                 сравнить, назвать самую долгую часть и самые долгие файлы тестов
  python3 scripts/ci_times.py --weights       и записать свежие веса раскладки в app/tests/shard_weights.json

Только чтение GitHub через gh api. Очередь к машинам от нашего кода не зависит, поэтому сравниваются машинное время и
самая долгая часть тестов, а время с очередью печатается для справки. Код 1: стало медленнее больше чем на 20%.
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
ENOUGH = 5     # меньше прогонов за неделю: сравнивать не с чем
SAMPLE = 30    # полных прогонов на неделю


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


def week(end):
    """Последние полные прогоны за 7 суток до end, свежие первыми."""
    span = f"{end - timedelta(days=7):%Y-%m-%dT%H:%M:%SZ}..{end:%Y-%m-%dT%H:%M:%SZ}"
    found = []
    for page in range(1, 11):  # больше 1000 запусков по одному запросу GitHub не отдает
        runs = json.loads(gh(f"{REPO}/actions/workflows/ci.yml/runs?status=success&created={span}&per_page=100&page={page}"))
        batch = runs["workflow_runs"]
        with ThreadPoolExecutor(8) as pool:
            jobs = pool.map(lambda r: json.loads(gh(f"{REPO}/actions/runs/{r['id']}/jobs?per_page=100"))["jobs"], batch)
            found += [m for m in map(measure, batch, jobs) if m]
        if len(found) >= SAMPLE or len(batch) < 100:
            break
    return found[:SAMPLE]


def verdict(now, before):
    """Строки отчета и признак замедления."""
    lines, slower = [], False
    names = {"machine": "машинное время", "part": "самая долгая часть тестов сервера", "wall": "весь прогон с очередью"}
    if len(now) < ENOUGH or len(before) < ENOUGH:
        return [f"Сравнивать рано: полных прогонов {len(now)} за неделю и {len(before)} за неделю до нее, нужно по {ENOUGH}"], False
    for key, name in names.items():
        a, b = median(m[key] for m in before), median(m[key] for m in now)
        worse = key != "wall" and b > a * SLOWER
        slower |= worse
        lines.append(f"{'МЕДЛЕННЕЕ: ' if worse else ''}{name}: {b:.0f} с, было {a:.0f} с ({(b / a - 1) * 100:+.0f}%)")
    return lines + [f"Медианы: {len(now)} прогонов за неделю, {len(before)} за неделю до нее"], slower


def timings(job):
    """Времена файлов из журнала задания backend: шаг «Сводка времени файлов» печатает их одной строкой JSON."""
    line = re.search(r'^\S+ (\{"run_id":.*"file_phases_seconds":.*\})\s*$', gh(f"{REPO}/actions/jobs/{job}/logs"), re.M)
    return json.loads(line[1]) if line else None


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--weights", action="store_true", help="записать свежие веса раскладки частей")
    args = parser.parse_args()
    today = datetime.now(timezone.utc)
    now, before = week(today), week(today - timedelta(days=7))
    lines, slower = verdict(now, before)
    print("\n".join(lines))
    fresh = [t for m in now[:5] if m["backend"] and (t := timings(m["backend"]))][:3]
    if len(fresh) < 3:
        print(f"Времен файлов в журналах {len(fresh)} из 3: веса не пересчитаны")
        return 1 if slower or args.weights else 0
    result = weights(fresh)
    longest = sorted(result["seconds"].items(), key=lambda x: -x[1])[:5]
    print("Самые долгие файлы тестов: " + ", ".join(f"{Path(f).name} {s:.0f} с" for f, s in longest))
    if args.weights:
        WEIGHTS.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"Записано: {WEIGHTS.relative_to(ROOT)}, проверить python3 scripts/dev_check.py")
    return int(slower)


if __name__ == "__main__":
    sys.exit(main())
