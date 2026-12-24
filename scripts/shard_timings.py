#!/usr/bin/env python3
"""Сводка времени частей CI и подготовка весов по сохраненным запускам."""
import argparse
import json
import math
import os
from pathlib import Path
from statistics import median


def summarize(directory):
    reports = [json.loads(p.read_text(encoding="utf-8"))
               for p in sorted(Path(directory).rglob("shard.json"))]
    files = {}
    for report in reports:
        phases = report["file_phases_seconds"]
        if set(phases) != set(report["files"]):
            raise ValueError("Состав замеров не совпадает с файлами части")
        for f, values in phases.items():
            if f in files or set(values) != {"setup", "call", "teardown"}:
                raise ValueError("Повтор файла или неверные фазы")
            if any(type(v) not in (int, float) or not math.isfinite(v) or v < 0
                   for v in values.values()):
                raise ValueError("Некорректная длительность")
            files[f] = values
    if not files:
        raise ValueError("Нет замеров")
    return {"run_id": os.getenv("GITHUB_RUN_ID", "local"),
            "sha": os.getenv("GITHUB_SHA", ""), "file_phases_seconds": files}


def weights(runs):
    samples = {}
    seen = set()
    for run in runs:
        identity = run["run_id"]
        if identity in seen:
            raise ValueError("Повтор запуска: %s" % identity)
        seen.add(identity)
        for f, phases in run["file_phases_seconds"].items():
            if set(phases) != {"setup", "call", "teardown"} or any(
                type(v) not in (int, float) or not math.isfinite(v) or v < 0
                for v in phases.values()
            ):
                raise ValueError("Некорректные фазы: %s" % f)
            samples.setdefault(f, []).append(sum(phases.values()))
    if not samples:
        raise ValueError("Нет замеров")
    return {"source": "Медиана суммы setup, call и teardown по запускам из runs. Обновить: python3 scripts/ci_times.py --weights",
            "runs": sorted(seen),
            "seconds": {f: round(median(v), 4) for f, v in sorted(samples.items())}}


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    collect = sub.add_parser("collect")
    collect.add_argument("directory")
    collect.add_argument("output")
    update = sub.add_parser("weights")
    update.add_argument("output")
    update.add_argument("runs", nargs="+")
    args = parser.parse_args()
    if args.command == "collect":
        result = summarize(args.directory)
    else:
        result = weights([json.loads(Path(p).read_text(encoding="utf-8")) for p in args.runs])
    Path(args.output).write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
