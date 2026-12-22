#!/usr/bin/env python3
"""Карта кода для агентов (Issue #1352, задача Т9): docs/CODE-MAP.md из файлов областей docs/code-map/.

    python3 -I scripts/code_map.py             собрать карту заново
    python3 -I scripts/code_map.py --check     карта свежая и шаблоны областей верны, иначе код 1
    python3 -I scripts/code_map.py --unlisted  модули, экраны и тесты без области

Шаблоны в строках «Сервер», «Кабинет», «Тесты»: точное имя, префикс со звездочкой или каталог с косой чертой.
Точное имя сильнее префикса, поэтому исключение из чужого префикса записывается полным именем.
"""
import fnmatch
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AREAS = Path("docs") / "code-map"
MAP = Path("docs") / "CODE-MAP.md"
ORDER = ("core", "access", "clients", "connections", "numbers", "site", "company", "strategy", "articles",
         "publishing", "ai", "audit", "reports", "finance")
KEYS = ("Назначение", "Сервер", "Кабинет", "Документы", "Тесты")
LIMIT = 200

HEAD = """# Карта кода

Собрана скриптом `scripts/code_map.py` из файлов `docs/code-map/`: правь их, потом запусти скрипт.
Найди область задачи, открой ее файл (там входы и что нельзя ломать), читай только названные пути.
Пути сервера от `app/echo_api/`, кабинета от `web/src/`, документов от `docs/`. Звездочка: любое окончание имени.
Общие для всех областей и названы только в «Ядре»: `web/src/api/`, `models.py`; миграции в `app/migrations/`.
Тесты сервера требуют базу: `app/README.md`, раздел «Проверки».
"""


def parse(path):
    """Заголовок и строки «Ключ: значение» одной области."""
    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines or not lines[0].startswith("# "):
        raise ValueError("%s: первая строка должна быть «# Название»" % path.name)
    area = {"slug": path.stem, "title": lines[0][2:].strip()}
    for key in KEYS:
        found = [x[len(key) + 1:].strip() for x in lines if x.startswith(key + ":")]
        if len(found) != 1 or not found[0]:
            raise ValueError("%s: нужна ровно одна непустая строка «%s:»" % (path.name, key))
        area[key] = found[0]
    return area


def load(root=ROOT):
    files = {p.stem: p for p in (root / AREAS).glob("*.md")}
    order = [s for s in ORDER if s in files] + sorted(set(files) - set(ORDER))
    return [parse(files[s]) for s in order]


def patterns(value):
    return re.findall(r"`([^`]+)`", value)


def bare(value):
    """Текст вне обратных кавычек в строке с путями: такой шаблон молча не читался бы."""
    return "" if value == "-" else re.sub(r"`[^`]+`", "", value).strip()


def server_files(root=ROOT):
    base = root / "app" / "echo_api"
    out = [p.stem for p in base.glob("*.py")]
    out += [p.name + "/" for p in base.iterdir() if p.is_dir() and p.name != "__pycache__"]
    return sorted(out)


def web_files(root=ROOT):
    """Файлы кабинета: в корне, в каталогах и по одному в screens/ и admin/; вложенный каталог одним именем."""
    base = root / "web" / "src"
    out = []
    for p in base.iterdir():
        if p.is_file():
            out.append(p.name)
        elif p.name in ("screens", "admin"):
            out += [p.name + "/" + c.name + ("/" if c.is_dir() else "") for c in p.iterdir()]
        else:
            out.append(p.name + "/")
    return sorted(out)


def test_files(root=ROOT):
    return sorted(p.stem for p in (root / "app" / "tests").glob("test_*.py"))


def matches(name, pattern):
    """Каталог сравнивается целиком. Точка в имени файла кабинета: `brief*` не берет каталог и чужой каталог."""
    if name.endswith("/") or pattern.endswith("/"):
        return name == pattern
    if pattern.endswith("*"):
        return fnmatch.fnmatchcase(name, pattern) and name.count("/") == pattern.count("/")
    return name == pattern


def assign(areas, key, names):
    """({имя: [области]}, [шаблоны без единого файла])."""
    owners, dead = {n: {} for n in names}, []
    for area in areas:
        for pattern in patterns(area[key]):
            hit = [n for n in names if matches(n, pattern)]
            if not hit:
                dead.append("%s: %s `%s`" % (area["slug"], key, pattern))
            for n in hit:
                exact = not pattern.endswith("*")
                owners[n][area["slug"]] = owners[n].get(area["slug"], False) or exact
    result = {}
    for n, found in owners.items():
        exact = [s for s, is_exact in found.items() if is_exact]
        result[n] = exact or list(found)
    return result, dead


KINDS = (("Сервер", server_files), ("Кабинет", web_files), ("Тесты", test_files))


def problems(areas, root=ROOT):
    """(ошибки шаблонов, файлы без области). Новый файл без области не ошибка: чужой PR не должен падать из-за карты."""
    errors, unlisted = [], []
    for key, listing in KINDS:
        owners, dead = assign(areas, key, listing(root))
        errors += ["шаблон без файлов: " + d for d in dead]
        errors += ["две области у %s %s: %s" % (key, n, ", ".join(o)) for n, o in owners.items() if len(o) > 1]
        unlisted += ["%s: %s" % (key, n) for n, o in owners.items() if not o]
    for area in areas:
        for key in ("Сервер", "Кабинет", "Документы", "Тесты"):
            if bare(area[key]):
                errors.append("%s: %s: вне обратных кавычек: %s" % (area["slug"], key, bare(area[key])))
        for doc in patterns(area["Документы"]):
            if not (root / "docs" / doc).is_file():
                errors.append("%s: нет документа docs/%s" % (area["slug"], doc))
    return errors, unlisted


def web_tests(area, root=ROOT):
    """Аргументы vitest: только те шаблоны области, под которыми есть тесты."""
    base = root / "web" / "src"
    out = []
    for pattern in patterns(area["Кабинет"]):
        if pattern.endswith("/"):
            if any((base / pattern).rglob("*.test.ts*")):
                out.append("src/" + pattern)
        elif pattern.endswith("*"):
            stem = pattern[:-1]
            mask = stem + ("test.ts*" if stem.endswith(".") else "*.test.ts*")
            if any(base.glob(mask)):
                out.append("src/" + mask)
    return out


def render(areas, root=ROOT):
    text = [HEAD]
    for a in areas:
        tests = " ".join("tests/%s.py" % p for p in patterns(a["Тесты"]))
        text.append("## [%s](code-map/%s.md)\n" % (a["title"], a["slug"]))
        text.append(a["Назначение"] + "\n")
        text.append("- Сервер: " + a["Сервер"])
        text.append("- Кабинет: " + a["Кабинет"])
        text.append("- Документы: " + a["Документы"])
        text.append("- Тесты сервера: `cd app && pytest -q %s`" % tests)
        web = web_tests(a, root)
        if web:
            text.append("- Тесты кабинета: `cd web && npx vitest run %s`" % " ".join(web))
        text.append("")
    return "\n".join(text).rstrip() + "\n"


def check(root=ROOT):
    areas = load(root)
    errors = problems(areas, root)[0]
    want = render(areas, root)
    path = root / MAP
    if not path.is_file() or path.read_text(encoding="utf-8") != want:
        errors.append("docs/CODE-MAP.md устарела: запусти python3 -I scripts/code_map.py")
    if want.count("\n") > LIMIT:
        errors.append("карта длиннее %d строк" % LIMIT)
    return errors


def main(argv):
    if argv == ["--check"]:
        errors = check()
        print("\n".join(errors) or "карта кода свежая")
        return 1 if errors else 0
    if argv == ["--unlisted"]:
        print("\n".join(problems(load())[1]) or "все файлы отнесены к областям")
        return 0
    if argv:
        print(__doc__)
        return 2
    (ROOT / MAP).write_text(render(load()), encoding="utf-8")
    print("записано: docs/CODE-MAP.md")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
