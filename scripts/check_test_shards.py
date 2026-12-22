#!/usr/bin/env python3
"""Проверка полноты частей серверных тестов CI.

Каждая часть собирает только свои файлы и сообщает идентификаторы своих тестов.
Полный список собирает отдельное задание, не знающее о частях ({"full": [...]}).
Проверяется, что части вместе дают ровно его, без повторов и с верными номерами.
Запуск: python3 -I scripts/check_test_shards.py <каталог с отчетами> <n>
"""
import json
import sys
from collections import Counter
from pathlib import Path


def check(reports, n):
    """Список ошибок (пусто, если части покрыли весь набор)."""
    if type(n) is not int or n < 1:
        return ["число частей должно быть положительным целым"]
    errors = []
    seen = set()
    full = None
    all_ids = set()
    file_owner = {}
    for name, r in reports:
        if isinstance(r, dict) and "full" in r:
            ids = r["full"]
            if full is not None or set(r) != {"full"} or not isinstance(ids, list) or not ids \
                    or not all(isinstance(i, str) and i for i in ids) or len(set(ids)) != len(ids):
                errors.append("%s: полный список повторяется или неверен" % name)
                continue
            full = set(ids)
            continue
        if not isinstance(r, dict) or not all(key in r for key in ("shard", "of", "files", "nodeids")):
            errors.append("%s: неполный отчет" % name)
            continue
        k, of, files, ids = r["shard"], r["of"], r["files"], r["nodeids"]
        if (type(k) is not int or type(of) is not int
                or not isinstance(files, dict) or not isinstance(ids, list)
                or not ids or not all(isinstance(i, str) and i for i in ids)
                or not all(isinstance(f, str) and type(c) is int and c > 0 for f, c in files.items())):
            errors.append("%s: неверный формат отчета" % name)
            continue
        if of != n or not 1 <= k <= n:
            errors.append("%s: неверный номер части или число частей" % name)
            continue
        if k in seen:
            errors.append("%s: часть %s уже была" % (name, k))
            continue
        seen.add(k)
        actual_files = Counter(i.split("::", 1)[0] for i in ids)
        for f in actual_files:
            if f in file_owner and file_owner[f] != k:
                errors.append("%s: файл %s сразу в частях %s и %s" % (name, f, file_owner[f], k))
            file_owner[f] = k
        if actual_files != files:
            errors.append("%s: список тестов не совпадает с числами по файлам" % name)
        if len(set(ids)) != len(ids) or all_ids.intersection(ids):
            errors.append("%s: повторяющиеся тесты" % name)
        all_ids.update(ids)
    missing = sorted(set(range(1, n + 1)) - seen)
    if missing:
        errors.append("нет отчета частей: %s" % ", ".join(map(str, missing)))
    if full is None:
        errors.append("нет полного списка тестов")
        return errors
    for title, ids in (("не достались ни одной части", full - all_ids), ("есть у частей, но не в полном списке", all_ids - full)):
        if ids:
            errors.append("%d тестов %s, например %s" % (len(ids), title, min(ids)))
    return errors


def main(argv):
    if len(argv) != 3:
        print("запуск: check_test_shards.py <каталог> <n>", file=sys.stderr)
        return 2
    try:
        n = int(argv[2])
    except ValueError:
        print("число частей должно быть целым", file=sys.stderr)
        return 2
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
    print("Части серверных тестов покрыли весь набор: %d тестов в %d частях" % (sum(len(r.get("nodeids", ())) for _, r in reports), n))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
