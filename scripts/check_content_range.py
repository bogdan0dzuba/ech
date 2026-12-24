#!/usr/bin/env python3
"""Граница клиента для диапазона коммитов main закрытого репозитория содержимого (Issue #618, аудит A9-04, A12-04).

`check_gen_branch.py` закрывает ветки генерации `gen/<клиент>/...`. Прямой пуш в main и ветка с другим именем идут мимо
него, а доставка (content-deliver.yml) берет вершину main. Этот скрипт проверяет то, что реально попадет на сервер:
изменения main от прошлого доставленного коммита (--base) до вершины (--head):
  1. каждый файл в content/ добавлен или изменен обычным файлом (режим 100644): ссылка, исполняемый файл и подмодуль нет;
  2. файл `.md` в каталоге месяца content/<клиент>/<ГГГГ-ММ>[/channels]/ имеет имя, которое примет сервер (как
     scripts/content_ext_pack.py), иначе он молча не доставляется;
  2а. файл внутри каталога картинок статьи `<основа>.media/` называется так, как примет сервер (MEDIA_RE в
     scripts/content_ext_pack.py: `<имя>.(webp|jpg|jpeg|png)`, строчные латиница, цифры, дефис), иначе он молча не
     доставляется и статья на сервере выходит без картинки (Issue 806, решение 888);
  3. имя каталога клиента: латиница в нижнем регистре, цифры, дефис; файл в `content/<клиент>/topics/` (наборы тем, З5,
     решение 828) называется `ГГГГ-ММ-ДД.json` (как scripts/content_ext_pack.py), иначе он молча не доставляется; так же файл в
     `content/<клиент>/improve/` (новые заголовки, docs/PAGE-IMPROVE.md): `ГГГГ-ММ-ДД.json` или `ГГГГ-ММ-ДД-<n>.json`;
  4. один коммит main (первый родитель, то есть слитый PR или прямой пуш целиком) добавляет или меняет статьи, наборы
     тем и заголовки не больше чем одного клиента (удаления не считаются): слитый PR генерации и ручная правка не смешивают клиентов. Это защита от
     ошибки, а не от умысла: два коммита подряд пункт обходят. Коммит-нарушитель остается в диапазоне, пока отметка
     сервера не сдвинется, а она не сдвинется, пока доставка красная: новый коммит в main не помогает, выход один:
     проверить коммит и запустить доставку вручную с reimport (проверка всего дерева, пункт 4 пропускается).
Без --base (прошлого коммита нет или он не предок: история переписана, например при удалении данных клиента) проверяются
пункты 1-3 для всего дерева --head, пункт 4 пропускается.

Какому клиенту принадлежит статья, сверяет импорт на сервере (brief_sha против журнала выгрузок брифа, importer.py).

Журнал публичный (content-deliver.yml): с --counts-only печатаются только счетчики, без путей и имен клиентов.
Код выхода: 0 нарушений нет, 1 есть, 2 не удалось сравнить (закрыто по умолчанию).
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from content_ext_pack import FILE_RE, IMPROVE_RE, MEDIA_RE, TOPICS_RE  # noqa: E402  то же правило имени, что у упаковки для сервера

CLIENT_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
MONTH_PART = re.compile(r"^[0-9]{4}-[0-9]{2}$")
MAX_SHOWN = 20
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"   # у корневого коммита сравнение с пустым деревом


def git(repo: Path, *args: str) -> bytes:
    p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True)
    if p.returncode != 0:
        raise RuntimeError("git %s не выполнен: %s" % (args[0], p.stderr.decode("utf-8", "replace").strip()[:200]))
    return p.stdout


def parse_raw(out: bytes) -> list[tuple[str, str, str]]:
    """(статус, режим после, путь) из `git diff --raw -z --no-renames`."""
    parts = out.decode("utf-8", "surrogateescape").split("\0")
    res, i = [], 0
    while i < len(parts) and parts[i]:
        meta = parts[i].split()
        if len(meta) != 5 or not meta[0].startswith(":") or i + 1 >= len(parts):
            raise RuntimeError("неожиданный вывод git diff")
        res.append((meta[4], meta[1], parts[i + 1]))
        i += 2
    return res


def tree_entries(repo: Path, head: str) -> list[tuple[str, str, str]]:
    out = git(repo, "ls-tree", "-r", "-z", "--full-tree", head, "--", "content").decode("utf-8", "surrogateescape")
    res = []
    for rec in out.split("\0"):
        if not rec:
            continue
        meta, _, path = rec.partition("\t")
        res.append(("A", meta.split()[0], path))
    return res


def is_article_path(path: str) -> bool:
    parts = path.split("/")
    return len(parts) >= 4 and parts[0] == "content" and bool(MONTH_PART.match(parts[2]))


def is_media_path(path: str) -> bool:
    """Путь внутри каталога картинок статьи: любой компонент между месяцем и именем файла оканчивается на `.media`."""
    return any(part.endswith(".media") for part in path.split("/")[3:-1])


def is_topics_path(path: str) -> bool:
    """Каталог наборов тем клиента (З5, решение 828): content/<клиент>/topics/..., любой файл внутри."""
    parts = path.split("/")
    return len(parts) >= 4 and parts[0] == "content" and parts[2] == "topics"


def is_improve_path(path: str) -> bool:
    parts = path.split("/")
    return len(parts) >= 4 and parts[0] == "content" and parts[2] == "improve"


def check_entry(status: str, mode: str, path: str) -> list[str]:
    """Нарушения одного изменения пути (удаление нарушением не бывает)."""
    if status == "D" or not path.startswith("content/"):
        return []
    bad = []
    parts = path.split("/")
    if mode != "100644":
        bad.append("%s: режим %s, нужен обычный файл 100644 (не ссылка, не исполняемый, не подмодуль)" % (path, mode))
    if len(parts) >= 3 and not CLIENT_RE.match(parts[1]):
        bad.append("%s: имя каталога клиента не по формату" % path)
    elif is_article_path(path) and ".md" in parts[-1] and not FILE_RE.fullmatch(path):
        bad.append("%s: имя файла статьи, которое сервер не примет" % path)
    elif is_article_path(path) and is_media_path(path) and not MEDIA_RE.fullmatch(path):
        bad.append("%s: имя файла картинки статьи, которое сервер не примет (нужно <основа>.media/<имя>.webp|jpg|jpeg|png)" % path)
    elif is_topics_path(path) and not TOPICS_RE.fullmatch(path):
        bad.append("%s: имя файла набора тем, которое сервер не примет (нужно topics/ГГГГ-ММ-ДД.json)" % path)
    elif is_improve_path(path) and not IMPROVE_RE.fullmatch(path):
        bad.append("%s: имя файла заголовков, которое сервер не примет (нужно improve/ГГГГ-ММ-ДД[-n].json)" % path)
    return bad


def article_client(path: str) -> str | None:
    """Клиент статьи, набора тем или заголовков (все они считаются в правиле «один коммит, один клиент»)."""
    ours = is_article_path(path) or is_topics_path(path) or is_improve_path(path)
    return path.split("/")[1] if ours and CLIENT_RE.match(path.split("/")[1]) else None


def check(repo: Path, base: str, head: str) -> tuple[list[str], int]:
    """(нарушения, число проверенных коммитов main)."""
    bad: list[str] = []
    if not base:
        for status, mode, path in tree_entries(repo, head):
            bad += check_entry(status, mode, path)
        return bad, 0
    for status, mode, path in parse_raw(git(repo, "diff", "--raw", "-z", "--no-renames", "--no-abbrev",
                                            "%s..%s" % (base, head), "--", "content")):
        bad += check_entry(status, mode, path)
    commits = git(repo, "rev-list", "--first-parent", "--reverse", "%s..%s" % (base, head)).decode().split()
    for c in commits:
        parent = git(repo, "rev-list", "--parents", "-n", "1", c).decode().split()[1:2]
        raw = git(repo, "diff", "--raw", "-z", "--no-renames", "--no-abbrev", parent[0] if parent else EMPTY_TREE, c,
                  "--", "content")
        entries = parse_raw(raw)
        # удаления не считаются: коммит, который только убирает статьи, не кладет ничего клиенту; иначе исправляющий
        # коммит сам засчитывался бы нарушением
        clients = {article_client(p) for st, _, p in entries if st != "D"} - {None}
        if len(clients) > 1:
            bad.append("коммит %s меняет статьи нескольких клиентов (%d)" % (c[:12], len(clients)))
    return bad, len(commits)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--repo", default=".", help="рабочая копия закрытого репозитория (полная история до --base)")
    ap.add_argument("--base", default="", help="прошлый доставленный коммит (предок --head); пусто: проверить все дерево")
    ap.add_argument("--head", default="HEAD")
    ap.add_argument("--counts-only", action="store_true", help="печатать только счетчики (публичный журнал)")
    args = ap.parse_args(argv)
    try:
        bad, commits = check(Path(args.repo), args.base, args.head)
    except (RuntimeError, OSError, ValueError, IndexError) as e:
        print("::error::граница клиента не проверена" + ("" if args.counts_only else ": " + json.dumps(str(e), ensure_ascii=False)[:300]))
        return 2
    print("Граница клиента: коммитов main проверено %d, нарушений %d" % (commits, len(bad)))
    if not args.counts_only:
        for line in bad[:MAX_SHOWN]:  # через json: перевод строки в имени файла не подделает команду workflow
            print("::error::" + json.dumps(line, ensure_ascii=False)[1:-1])
        if len(bad) > MAX_SHOWN:
            print("::error::и еще нарушений: %d" % (len(bad) - MAX_SHOWN))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
