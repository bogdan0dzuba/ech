#!/usr/bin/env python3
"""В публичном репозитории ech нет содержимого внешних клиентов (решение 85, docs/CONTENT-REPO.md).

Репозиторий ech публичный (docs/COORDINATION.md, раздел 4а): бриф, планы, файлы цен и статьи внешнего клиента живут
только в закрытом репозитории содержимого. Здесь допускается только содержимое клиентов из PUBLIC_CLIENTS (наш
собственный клиент «Echo AI», его бриф публичный и согласован). Проверка смотрит файлы, отслеживаемые git
(git ls-files), а не рабочий каталог: в PR попадает именно индекс. Это защита от ошибки (файл положили не туда), а не
доказательство отсутствия утечки: текст клиента под другим именем шаблоны не найдут (docs/COORDINATION.md, раздел 4а).

Запуск: python3 -I scripts/check_public_content.py [корень репозитория]. Код 1 при нарушении, 2 при сбое git.
Новый публичный клиент добавляется в PUBLIC_CLIENTS только отдельным PR с решением владельца (его бриф станет публичным).
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

PUBLIC_CLIENTS = frozenset({"echo-ai"})
CONTENT_FILES = frozenset({"content/quality.toml"})  # общие файлы правил в корне content/
# Файлы, по имени похожие на бриф, цены, план или список страниц клиента: вне каталога публичного клиента не допускаются
CLIENT_FILE_RE = re.compile(r"(^|/)(brief[^/]*\.md|prices[^/]*\.(md|txt|tsv)|plan\.tsv|site-pages\.tsv)$", re.IGNORECASE)
# Статья или вариант в раскладке <ГГГГ-ММ>/[channels/]*.md вне content/: допускаются только выдуманные тестовые фикстуры
ARTICLE_RE = re.compile(r"(^|/)[0-9]{4}-[0-9]{2}/(channels/)?[^/]+\.md$", re.IGNORECASE)
FIXTURE_RE = re.compile(r"(^|/)tests?/fixtures/")


def tracked_files(root: Path) -> list[str]:
    res = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], capture_output=True, check=True)
    return [p for p in res.stdout.decode("utf-8", "surrogateescape").split("\0") if p]


def violations(paths: list[str]) -> list[str]:
    out = []
    for p in paths:
        parts = p.split("/")
        if parts[0].lower() == "content":  # Content/ и CONTENT/ тоже: на сервере регистр другой, а в публичном репозитории видно все
            if p in CONTENT_FILES:
                continue
            if parts[0] != "content" or len(parts) < 3 or parts[1] not in PUBLIC_CLIENTS:
                out.append(f"{p}: в content/ публичного репозитория только клиенты {sorted(PUBLIC_CLIENTS)} и "
                           f"{sorted(CONTENT_FILES)}; содержимое внешних клиентов только в закрытом репозитории (решение 85)")
            continue
        if CLIENT_FILE_RE.search(p):
            out.append(f"{p}: файл брифа, цен, плана или страниц клиента вне content/<публичный клиент>/ (решение 85)")
        elif ARTICLE_RE.search(p) and not FIXTURE_RE.search(p):
            out.append(f"{p}: статья в раскладке <ГГГГ-ММ>/ вне content/<публичный клиент>/ (решение 85); выдуманные "
                       "тестовые статьи кладутся в test/fixtures/ или tests/fixtures/")
    return out


def main(argv: list[str]) -> int:
    root = Path(argv[1]) if len(argv) > 1 else Path(__file__).resolve().parent.parent
    try:
        paths = tracked_files(root)
    except (OSError, subprocess.CalledProcessError) as e:
        print(f"не удалось получить список файлов git: {e}", file=sys.stderr)
        return 2
    bad = violations(paths)
    for line in bad:
        print(f"::error::{line}" if os.environ.get("GITHUB_ACTIONS") else line)
    print(f"Файлов в индексе: {len(paths)}; нарушений: {len(bad)}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
