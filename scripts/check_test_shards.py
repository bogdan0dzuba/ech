#!/usr/bin/env python3
"""Сверка частей серверных тестов CI (задание backend в .github/workflows/ci.yml).

Каждая часть (ECHO_TEST_SHARD=k/n, app/tests/conftest.py) пишет JSON: номер части, число частей, сколько тестов
собрано всего и какие файлы с каким числом тестов достались ей. Итоговая проверка «backend» зеленая, только если
отчеты есть от всех n частей ровно по одному, все части собрали один и тот же набор (одинаковое total), файлы не
пересекаются и вместе дают total. Так пропавшая часть, часть с другим набором или файл, не попавший ни в одну
часть, дают провал, а не «прошло».

Запуск: python3 -I scripts/check_test_shards.py <каталог с отчетами> <n>
"""
import json
import sys
from pathlib import Path


def check(reports, n):
    """Список ошибок (пустой = части покрыли весь набор)."""
    errors = []
    if not reports:
        return ["нет ни одного отчета частей"]
    seen = {}
    for name, r in reports:
        try:
            k, of, total, files = r["shard"], r["of"], r["total"], r["files"]
        except (KeyError, TypeError):
            errors.append("%s: отчет без полей shard, of, total, files" % name)
            continue
        if of != n:
            errors.append("%s: часть считает, что частей %s, а должно быть %d" % (name, of, n))
        if k in seen:
            errors.append("%s: часть %s уже была в %s" % (name, k, seen[k][0]))
            continue
        seen[k] = (name, total, files)
    missing = sorted(set(range(1, n + 1)) - set(seen))
    extra = sorted(set(seen) - set(range(1, n + 1)))
    if missing:
        errors.append("нет отчета частей: %s" % ", ".join(map(str, missing)))
    if extra:
        errors.append("лишние части: %s" % ", ".join(map(str, extra)))
    totals = {t for _, t, _ in seen.values()}
    if len(totals) > 1:
        errors.append("части собрали разный набор тестов: %s" % sorted(totals))
    owner = {}
    covered = 0
    for k, (name, _, files) in sorted(seen.items()):
        for f, c in files.items():
            if f in owner:
                errors.append("файл %s сразу в частях %s и %s" % (f, owner[f], k))
            owner[f] = k
            covered += c
    if len(totals) == 1 and not missing:
        total = totals.pop()
        if covered != total:
            errors.append("части вместе выполнили %d тестов из %d собранных" % (covered, total))
    return errors


def main(argv):
    if len(argv) != 3:
        print("запуск: check_test_shards.py <каталог> <n>", file=sys.stderr)
        return 2
    n = int(argv[2])
    reports = []
    for p in sorted(Path(argv[1]).rglob("*.json")):
        try:
            reports.append((str(p), json.loads(p.read_text(encoding="utf-8"))))
        except (OSError, ValueError) as e:
            print("::error::%s: не читается (%s)" % (p, e))
            return 1
    errors = check(reports, n)
    for e in errors:
        print("::error::%s" % e)
    if errors:
        return 1
    total = reports[0][1]["total"]
    print("Части серверных тестов покрыли весь набор: %d тестов в %d частях" % (total, n))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
