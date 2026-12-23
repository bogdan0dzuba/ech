#!/usr/bin/env python3
"""Документ по фразе на строку: правка одного слова не задевает весь абзац, поиск возвращает фразу (Issue #1352).

  python3 scripts/doc_lines.py                      переложить документы из DOCS (или названные файлы) на месте
  python3 scripts/doc_lines.py --check              код 1, если документ не разложен; ничего не пишет
  python3 scripts/doc_lines.py --merge origin/main  влить main в ветку, где эти документы еще по-старому

Слова не меняются. Длинная строка абзаца или пункта списка делится по концу фразы: для Markdown это тот же абзац.
Таблица, где есть длинная строка, становится списком: первая ячейка жирным (если она короткая), остальные под ней.
Если столбцов больше двух, перед ячейкой стоит название столбца. Блоки кода, заголовки и короткие таблицы не
трогаются. Повторный запуск ничего не меняет.
"""
import argparse
import re
import subprocess
import sys
import tempfile
from itertools import zip_longest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCS = ("docs/CABINET.md", "docs/ADMIN.md", "docs/CONTENT-REPO.md")
LONG = 200  # строка абзаца длиннее делится на фразы
LONG_ROW = 400  # таблица со строкой длиннее становится списком

_FENCE = re.compile(r"^\s*(```|~~~)")
_RULE = re.compile(r"^\|(\s*:?-+:?\s*\|)+\s*$")
_CODE = re.compile(r"(`+)(?!`).*?(?<!`)\1(?!`)")
_MARKER = re.compile(r"^(\s*)((?:[-*+]|\d+[.)])\s+)?")
# Конец фразы: точка, но не сокращение («п. 3», «см. ниже»), или точка с запятой.
_END = re.compile(r"(?<=[.!?;])\s+(?=\S)")
_ABBR = re.compile(r"(?:^|[\s(«])(?:\w{1,2}|см|стр|рис|разд|руб|напр|мин|сек|тыс|млн)\.$", re.IGNORECASE)
# С такого начала новая строка стала бы списком, заголовком, цитатой, таблицей или сноской.
_BLOCK = re.compile(r"[-+*]\s|\d+[.)]\s|[#>|<=~]|```|\[[^\]]+\]:|-{2,}|[-*_](\s*[-*_]){2,}")


def phrases(text: str) -> list[str]:
    """Фразы строки; внутри `кода` не делим."""
    code = [m.span() for m in _CODE.finditer(text)]
    out, start = [], 0
    for m in _END.finditer(text):
        before, after = text[start:m.start()], text[m.end():]
        if any(a < m.end() and m.start() < b for a, b in code) or _BLOCK.match(after):
            continue
        if before[-1:] != ";" and (_ABBR.search(before) or after[0].islower()):
            continue
        out.append(before)
        start = m.end()
    return [*out, text[start:]]


def split_line(line: str) -> list[str]:
    if len(line) <= LONG or line.lstrip().startswith("#"):
        return [line]
    m = _MARKER.match(line)
    head, *rest = phrases(line[m.end():])
    return [m.group(0) + head, *(" " * len(m.group(0)) + p for p in rest)]


def cells(row: str) -> list[str]:
    """Ячейки строки таблицы. Черта `\\|` или внутри `кода` ячейку не делит."""
    row = row.strip()
    code = [m.span() for m in _CODE.finditer(row)]
    cuts = [m.start() for m in re.finditer(r"(?<!\\)\|", row) if not any(a < m.start() < b for a, b in code)]
    return [row[a + 1:b].strip().replace("\\|", "|") for a, b in zip(cuts, cuts[1:], strict=False)]


def table_to_list(rows: list[str]) -> list[str]:
    names = cells(rows[0])
    out = ["*%s*" % " · ".join(names), ""]
    for row in rows[2:]:
        first, *rest = cells(row)
        bold = 0 < len(first) <= LONG and "**" not in first
        out += split_line("- " + ("**%s**" % first if bold else first))
        for name, cell in zip_longest(names[1:], rest, fillvalue=""):
            if cell:  # лишняя ячейка (таблица ее не показывала) идет без названия столбца
                text = "%s: %s" % (name, cell) if len(names) > 2 and name else cell
                out += ["  " + p for p in (phrases(text) if len(text) > LONG else [text])]
    return out


def layout(text: str) -> str:
    lines, out, i, fence = text.split("\n"), [], 0, False
    while i < len(lines):
        line = lines[i]
        if _FENCE.match(line):
            fence = not fence
        elif not fence and line.startswith("|") and i + 1 < len(lines) and _RULE.match(lines[i + 1]):
            end = i
            while end < len(lines) and lines[end].startswith("|"):
                end += 1
            rows = lines[i:end]
            if max(map(len, rows)) > LONG_ROW:
                rows = table_to_list(rows)
                if out and out[-1]:
                    rows = ["", *rows]
            out += rows
            i = end
            continue
        elif not fence and not line.startswith("|"):
            out += split_line(line)
            i += 1
            continue
        out.append(line)
        i += 1
    return "\n".join(out)


def lay_file(path: Path, write: bool = True) -> bool:
    """Разложить файл на месте; True, если он был не разложен."""
    old = path.read_text(encoding="utf-8")
    new = layout(old)
    if write and new != old:
        path.write_text(new, encoding="utf-8")
    return new != old


def _git(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=ROOT, check=check, capture_output=True, text=True)


def merge(ref: str) -> int:
    """Слить ref, а документы свести от разложенных копий базы, своей и чужой: раскладка не дает ложных конфликтов."""
    if _git("status", "--porcelain", "--untracked-files=no").stdout.strip():
        raise SystemExit("Сначала закоммить свою правку")
    ours, theirs = _git("rev-parse", "HEAD").stdout.strip(), _git("rev-parse", ref).stdout.strip()
    base = _git("merge-base", ours, theirs).stdout.strip()
    if base == theirs:
        print("main уже влит")
        return 0
    started = _git("merge", "--no-ff", "--no-commit", theirs, check=False)
    if _git("rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).returncode:
        raise SystemExit("git не начал слияние: " + (started.stderr or started.stdout).strip())
    for name in DOCS:
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for label, sha in (("наше", ours), ("база", base), ("main", theirs)):
                paths.append(Path(tmp) / label)
                paths[-1].write_text(layout(_git("show", f"{sha}:{name}").stdout), encoding="utf-8")
            done = _git("merge-file", "-p", *map(str, paths), check=False)
        if done.returncode < 0 or done.returncode > 127:
            raise SystemExit(f"{name}: git merge-file не сработал: {done.stderr.strip()}")
        (ROOT / name).write_text(done.stdout, encoding="utf-8")
        if done.returncode == 0:
            _git("add", name)
    left = _git("diff", "--name-only", "--diff-filter=U").stdout.split()
    if left:
        print("Разреши конфликты и сделай git commit:\n  " + "\n  ".join(left))
        return 1
    _git("commit", "--no-edit")
    print("main влит, конфликтов нет")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("files", nargs="*")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--merge", metavar="REF")
    args = ap.parse_args(argv)
    if args.merge:
        return merge(args.merge)
    paths = [Path(f) for f in args.files] or [ROOT / d for d in DOCS]
    changed = [str(p) for p in paths if lay_file(p, write=not args.check)]
    if changed:
        print(("Не по фразе на строку: " if args.check else "Переложено: ") + ", ".join(changed))
    return int(bool(changed) and args.check)


if __name__ == "__main__":
    sys.exit(main())
