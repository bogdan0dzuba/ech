#!/usr/bin/env python3
"""Документ по фразе на строку: правка одного слова не задевает весь абзац, поиск возвращает фразу (Issue #1352).

  python3 scripts/doc_lines.py                      переложить документы из DOCS (или названные файлы) на месте
  python3 scripts/doc_lines.py --check              код 1, если документ не разложен; ничего не пишет
  git show origin/main:scripts/doc_lines.py | python3 - --merge origin/main
                                                    влить main в ветку, где документы еще по-старому (из корня)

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

_FILE = Path(globals().get("__file__", "")).resolve()
ROOT = _FILE.parents[1] if _FILE.is_file() else Path.cwd()  # запуск из git show идет без файла
DOCS = ("docs/CABINET.md", "docs/ADMIN.md", "docs/CONTENT-REPO.md")
LONG = 200  # строка абзаца длиннее делится на фразы
LONG_ROW = 400  # таблица со строкой длиннее становится списком

_FENCE = re.compile(r"^\s*(`{3,}|~{3,})(.*)$")
_OTHER_TABLE = re.compile(r"^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)+\|?\s*$")  # без черты в начале или с отступом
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
    if not m.group(2) and len(m.group(1)) >= 4:  # может быть блоком кода
        return [line]
    head, *rest = phrases(line[m.end():])
    return [m.group(0) + head, *(" " * len(m.group(0)) + p for p in rest)]


def cells(row: str) -> list[str]:
    """Ячейки строки таблицы. Черта `\\|` или внутри `кода` ячейку не делит."""
    row = row.strip()
    code = [m.span() for m in _CODE.finditer(row)]
    if not re.search(r"(?<!\\)\|$", row):
        row += "|"  # закрывающая черта необязательна
    cuts = [m.start() for m in re.finditer(r"(?<!\\)\|", row) if not any(a < m.start() < b for a, b in code)]
    return [row[a + 1:b].strip().replace("\\|", "|") for a, b in zip(cuts, cuts[1:], strict=False)]


def table_to_list(rows: list[str]) -> list[str]:
    names = cells(rows[0])
    out = ["*%s*" % " · ".join(names), ""]
    for row in rows[2:]:
        first, *rest = cells(row) or [""]
        bold = 0 < len(first) <= LONG and "**" not in first
        out += split_line("- " + ("**%s**" % first if bold else first))
        for name, cell in zip_longest(names[1:], rest, fillvalue=""):
            if cell:  # лишняя ячейка (таблица ее не показывала) идет без названия столбца
                text = "%s: %s" % (name, cell) if len(names) > 2 and name else cell
                out += ["  " + p for p in (phrases(text) if len("  " + text) > LONG else [text])]
    return out


def layout(text: str) -> str:
    lines, out, i, fence = text.split("\n"), [], 0, ""
    while i < len(lines):
        line = lines[i]
        mark = _FENCE.match(line)
        if fence:
            if mark and mark.group(1).startswith(fence) and not mark.group(2).strip():
                fence = ""
        elif mark:
            fence = mark.group(1)
        elif line.startswith("|") and i + 1 < len(lines) and _RULE.match(lines[i + 1]):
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
        elif i + 1 < len(lines) and "|" in line and _OTHER_TABLE.match(lines[i + 1]):
            while i < len(lines) and lines[i].strip():
                out.append(lines[i])
                i += 1
            continue
        elif not line.startswith("|"):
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


def _laid(sha: str, name: str) -> str | None:
    """Документ коммита после раскладки; None, если его там нет."""
    if not _git("ls-tree", sha, "--", name).stdout:
        return None
    return layout(_git("show", f"{sha}:{name}").stdout)


def _join(name: str, versions: list[str]) -> tuple[str, bool]:
    """Трехстороннее слияние: наше, база, main. Второе значение: остался конфликт."""
    with tempfile.TemporaryDirectory() as tmp:
        paths = [Path(tmp) / label for label in ("наше", "база", "main")]
        for path, text in zip(paths, versions, strict=True):
            path.write_text(text, encoding="utf-8")
        done = _git("merge-file", "-p", *map(str, paths), check=False)
    if not 0 <= done.returncode <= 127:
        raise SystemExit(f"{name}: git merge-file не сработал: {done.stderr.strip()}")
    return done.stdout, done.returncode > 0


def _mark_conflict(name: str, versions: list[str]) -> None:
    """Записать в индекс три версии, как при обычном конфликте: пока он не разрешен, git не даст сделать коммит."""
    rows = [f"0 {'0' * 40}\t{name}"]
    for stage, text in zip((2, 1, 3), versions, strict=True):
        blob = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=ROOT, check=True, capture_output=True,
                              text=True, input=text).stdout.strip()
        rows.append(f"100644 {blob} {stage}\t{name}")
    subprocess.run(["git", "update-index", "--index-info"], cwd=ROOT, check=True, text=True, input="\n".join(rows) + "\n")


def _merging() -> bool:
    return not _git("rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).returncode


def merge(ref: str) -> int:
    """Слить ref, а документы свести от разложенных копий базы, своей и чужой: раскладка не дает ложных конфликтов."""
    if _merging():  # иначе прежнее слияние сошло бы за начатое здесь
        raise SystemExit("Прежнее слияние не закончено: git commit или git merge --abort")
    if _git("status", "--porcelain", "--untracked-files=no").stdout.strip():
        raise SystemExit("Сначала закоммить свою правку")
    ours, theirs = _git("rev-parse", "HEAD").stdout.strip(), _git("rev-parse", ref).stdout.strip()
    bases = _git("merge-base", "--all", ours, theirs, check=False).stdout.split()
    if len(bases) != 1:  # от одного из нескольких предков отмененная правка вернулась бы без конфликта
        raise SystemExit(f"Общих предков {len(bases)}, нужен один: " + ("обычный git merge" if bases else "git fetch --unshallow"))
    base = bases[0]
    if base == theirs:
        print(f"{ref} уже влит")
        return 0
    joined = {}  # до начала слияния: сбой здесь ничего не оставляет в рабочем каталоге
    for name in DOCS:
        versions = [_laid(sha, name) for sha in (ours, base, theirs)]
        if None not in versions:  # удаленный или новый документ сводит сам git
            joined[name] = (versions, *_join(name, versions))
    started = _git("merge", "--no-ff", "--no-commit", theirs, check=False)
    if not _merging():
        raise SystemExit("git не начал слияние: " + (started.stderr or started.stdout).strip())
    for name, (versions, text, conflict) in joined.items():
        (ROOT / name).write_text(text, encoding="utf-8")
        if conflict:
            _mark_conflict(name, versions)
        else:
            _git("add", "--", name)
    left = _git("diff", "--name-only", "--diff-filter=U").stdout.split()
    if left:
        print("Разреши конфликты, затем git add и git commit:\n  " + "\n  ".join(left))
        return 1
    _git("commit", "--no-edit")
    print(f"{ref} влит, конфликтов нет")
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
