#!/usr/bin/env python3
"""Проверка полноты частей серверных тестов CI.

Каждая часть сообщает идентификаторы выбранных тестов и хеш полного списка
до распределения. Проверяются состав, отсутствие повторов и номера частей.
Запуск: python3 -I scripts/check_test_shards.py <каталог с отчетами> <n>
"""
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path


def collection_digest(ids):
    return hashlib.sha256(json.dumps(sorted(ids), separators=(",", ":")).encode()).hexdigest()


def check(reports, n):
    """Список ошибок (пусто, если части покрыли весь набор)."""
    if type(n) is not int or n < 1:
        return ["число частей должно быть положительным целым"]
    errors = []
    seen = set()
    totals = set()
    digests = set()
    all_ids = set()
    file_owner = {}
    for name, r in reports:
        if not isinstance(r, dict) or not all(
            key in r for key in ("shard", "of", "total", "files", "nodeids", "collection_sha256")
        ):
            errors.append("%s: неполный отчет" % name)
            continue
        k, of, total = r["shard"], r["of"], r["total"]
        files, ids, digest = r["files"], r["nodeids"], r["collection_sha256"]
        if (type(k) is not int or type(of) is not int or type(total) is not int or total < 1
                or not isinstance(files, dict) or not isinstance(ids, list)
                or not ids or not all(isinstance(i, str) and i for i in ids)
                or not isinstance(digest, str) or len(digest) != 64
                or any(c not in "0123456789abcdef" for c in digest)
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
        totals.add(total)
        digests.add(digest)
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
    if len(totals) > 1 or len(digests) > 1:
        errors.append("части собрали разный набор тестов")
    if len(totals) == 1 and len(all_ids) != next(iter(totals)):
        errors.append("части вместе покрыли %d тестов из %d собранных" % (len(all_ids), next(iter(totals))))
    if len(digests) == 1 and collection_digest(all_ids) != next(iter(digests)):
        errors.append("идентификаторы частей не совпадают с полным набором")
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
    print("Части серверных тестов покрыли весь набор: %d тестов в %d частях" % (reports[0][1]["total"], n))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
