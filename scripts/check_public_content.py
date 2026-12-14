#!/usr/bin/env python3
"""В публичном репозитории ech нет содержимого внешних клиентов (решение 85, docs/CONTENT-REPO.md).

Репозиторий ech публичный (docs/COORDINATION.md, раздел 4а): бриф, планы, файлы цен и статьи внешнего клиента живут
только в закрытом репозитории содержимого. Здесь допускается только содержимое клиентов из PUBLIC_CLIENTS (наш
собственный клиент «Echo AI», его бриф публичный и согласован), и внутри него только известная раскладка.

Что проверяется:
  - индекс git (git ls-files -s): имена файлов и режимы (ссылка или подмодуль в content/ это нарушение);
  - с --commits BASE еще и каждый коммит BASE..HEAD (git log --raw): файл, добавленный в одном коммите PR и удаленный
    в следующем, остается в истории main при слиянии merge или rebase, поэтому проверяется каждый добавленный или
    измененный путь, а не только итоговое дерево.
Это защита от ошибки (файл положили не туда), а не доказательство отсутствия утечки: текст клиента под другим именем
или в разрешенном файле шаблоны не найдут (docs/COORDINATION.md, раздел 4а). CI ловит нарушение после пуша, а ветка
публичная сразу: главное правило в том, что содержимое внешних клиентов в рабочую копию ech вообще не попадает.

Запуск: python3 -I scripts/check_public_content.py [--commits BASE] [корень репозитория]. Код 1 при нарушении, 2 при сбое
git. Новый публичный клиент добавляется в PUBLIC_CLIENTS только отдельным PR с решением владельца (его бриф станет
публичным); тот же список должен стоять в шаблоне файлов релиза deploy.yml (это проверяет тест).
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

PUBLIC_CLIENTS = frozenset({"echo-ai"})
CONTENT_FILES = frozenset({"content/quality.toml"})  # общие файлы правил в корне content/
# Раскладка внутри каталога публичного клиента (путь от content/<клиент>/): все прочее нарушение
PUBLIC_CLIENT_LAYOUT = re.compile(
    r"(brief-public\.md|prices\.(md|txt|tsv)|plan\.tsv|site-pages\.tsv"
    r"|[0-9]{4}-[0-9]{2}/(channels/)?[A-Za-z0-9._-]{1,150}\.md"
    r"|updates/([a-z0-9-]+/){0,2}[A-Za-z0-9][A-Za-z0-9._-]*\.(json|md)"
    r"|drafts/[A-Za-z0-9._-]+\.(md|json))"
)
# Внутри разрешенных подкаталогов публичного клиента имена брифа и цен все равно запрещены (updates/brief-acme.md)
PUBLIC_SUBDIR_RE = re.compile(r"(updates|drafts|[0-9]{4}-[0-9]{2})/")
# Имена, похожие на бриф, цены, план или список страниц клиента (в любом месте имени файла). Вне каталога публичного
# клиента такие файлы запрещены, внутри него разрешены только точные имена из PUBLIC_CLIENT_LAYOUT.
DATA_EXT = r"(\.(md|markdown|txt|tsv|csv|json|ya?ml|toml|html?|pdf|docx?|xlsx?|odt|ods|rtf))?"
CLIENT_NAME_RE = re.compile(
    r"(^|/)[^/]*(brief|prices|бриф|цен[аыи]|прайс)[^/.]*" + DATA_EXT + r"$"
    r"|(^|/)[^/]*(plan|site-pages|план)[^/]*\.(tsv|csv|json|xlsx?|ods|txt)$",
    re.IGNORECASE,
)
# Статья или вариант в раскладке <ГГГГ-ММ>/ (любое расширение), вывод генерации пилота
ARTICLE_RE = re.compile(r"(^|/)[0-9]{4}-[0-9]{2}/(channels/)?[^/]+$")
GENERATED_DIR_RE = re.compile(r"(^|/)(pilot-out|pilot/out)/", re.IGNORECASE)
# Выдуманные тестовые данные: одно исключение для всех правил имен
FIXTURE_RE = re.compile(r"(^|/)(tests?/fixtures|__fixtures__)/")
LINK_MODES = {"120000": "символическая ссылка", "160000": "подмодуль"}

HINT = "содержимое внешних клиентов только в закрытом репозитории (решение 85, docs/CONTENT-REPO.md)"


def check_path(p: str, mode: str = "100644") -> list[str]:
    parts = p.split("/")
    out = []
    in_content = parts[0].lower() == "content"  # Content/ и CONTENT/ тоже: в публичном репозитории видно все
    if mode in LINK_MODES and in_content:
        out.append(f"{p}: {LINK_MODES[mode]} в content/ запрещена ({HINT})")
    if in_content:
        if p in CONTENT_FILES:
            return out
        rest = "/".join(parts[2:])
        if parts[0] != "content" or len(parts) < 3 or parts[1] not in PUBLIC_CLIENTS:
            out.append(f"{p}: в content/ публичного репозитория только клиенты {sorted(PUBLIC_CLIENTS)} и "
                       f"{sorted(CONTENT_FILES)}; {HINT}")
        elif not PUBLIC_CLIENT_LAYOUT.fullmatch(rest) or (
                PUBLIC_SUBDIR_RE.match(rest) and CLIENT_NAME_RE.search(parts[-1])):
            out.append(f"{p}: такого файла нет в раскладке публичного клиента (docs/CONTENT-REPO.md, раздел 1); {HINT}")
        return out
    if mode in LINK_MODES:  # ссылки и подмодули вне content/ имен не проверяем: это код (node_modules и т.п. не в индексе)
        return out
    if FIXTURE_RE.search(p):
        return out
    if CLIENT_NAME_RE.search(p):
        out.append(f"{p}: имя похоже на бриф, цены, план или страницы клиента, а файл вне content/<публичный клиент>/; "
                   f"{HINT}. Документ о формате назвать без этих слов, тестовые данные в tests/fixtures/")
    elif ARTICLE_RE.search(p):
        out.append(f"{p}: файл в раскладке статей <ГГГГ-ММ>/ вне content/<публичный клиент>/; {HINT}. "
                   "Выдуманные тестовые статьи кладутся в test/fixtures/ или tests/fixtures/")
    elif GENERATED_DIR_RE.search(p):
        out.append(f"{p}: вывод генерации статей не хранится в репозитории; {HINT}")
    return out


def violations(paths) -> list[str]:
    """paths: строки путей или пары (путь, режим)."""
    out = []
    for item in paths:
        p, mode = (item, "100644") if isinstance(item, str) else item
        out += check_path(p, mode)
    return out


def git(root: Path, *args: str) -> bytes:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, check=True).stdout


def decode(b: bytes) -> str:
    return b.decode("utf-8", "surrogateescape")


def tracked(root: Path) -> list[tuple[str, str]]:
    """Индекс: (путь, режим) из git ls-files -s -z."""
    out = []
    for rec in decode(git(root, "ls-files", "-s", "-z")).split("\0"):
        if rec:
            meta, path = rec.split("\t", 1)
            out.append((path, meta.split(" ")[0]))
    return out


def history(root: Path, base: str) -> list[tuple[str, str]]:
    """Каждый добавленный, измененный или смененный по типу путь в коммитах base..HEAD с его новым режимом.
    --no-renames: переименование видно как добавление нового имени. Коммиты слияния без -m строк не дают, но каждый
    коммит ветки PR в base..HEAD входит отдельно."""
    raw = decode(git(root, "log", "--format=", "--raw", "-z", "--no-renames", "--no-abbrev", f"{base}..HEAD"))
    toks = raw.split("\0")
    out, i = [], 0
    while i < len(toks):
        t = toks[i].lstrip("\n")
        if not t.startswith(":"):
            i += 1
            continue
        fields = t[1:].split(" ")
        if len(fields) < 5:
            raise ValueError(f"неожиданная строка git log --raw: {t!r}")
        new_mode, status = fields[1], fields[4]
        path = toks[i + 1] if i + 1 < len(toks) else ""
        i += 2
        if status[:1] in "AMT" and path:
            out.append((path, new_mode))
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("root", nargs="?", default=str(Path(__file__).resolve().parent.parent))
    ap.add_argument("--commits", metavar="BASE", help="еще проверить каждый коммит BASE..HEAD (для PR: origin/<база>)")
    args = ap.parse_args(argv)
    root = Path(args.root)
    try:
        items = tracked(root)
        hist = history(root, args.commits) if args.commits else []
    except (OSError, ValueError, subprocess.CalledProcessError) as e:
        err = decode(e.stderr).strip() if isinstance(e, subprocess.CalledProcessError) and e.stderr else e
        print(f"не удалось прочитать git: {err}", file=sys.stderr)
        return 2
    now = violations(items)
    seen = set(now)
    past = [f"{v} (в истории коммитов PR)" for v in dict.fromkeys(violations(hist)) if v not in seen]
    bad = now + past
    for line in bad:
        print(f"::error::{line}" if os.environ.get("GITHUB_ACTIONS") else line)
    tail = f"; путей в коммитах {args.commits}..HEAD: {len(hist)}" if args.commits else ""
    print(f"Файлов в индексе: {len(items)}{tail}; нарушений: {len(bad)}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
