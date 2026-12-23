#!/usr/bin/env python3
"""Падают ли тесты без защиты (REVIEW.md, п. 1): портит код по списку и смотрит, заметил ли тест. Рабочие файлы не трогает.

  python3 scripts/mutate.py --changed                 мутации сам из измененных строк, тесты отобрал dev_check.py
  python3 scripts/mutate.py mutations.json -- <команда теста от корня репозитория>
  python3 scripts/mutate.py mutations.json -- sh -c 'cd scripts && python3 -m unittest test_review_gate'
  python3 scripts/mutate.py mutations.json -- python3 scripts/dev_check.py --env -- pytest -q -x tests/test_x.py

mutations.json: [["файл", "было", "стало"], ...]; «было» встречается в файле ровно один раз. Мутации идут параллельно, каждая
в своей копии репозитория с незакоммиченной правкой. Сначала команда обязана пройти без мутаций во всех копиях разом. В скобках
упавший тест или последняя строка вывода: убедись, что тест упал по делу. Код 1: есть выжившие или негодные. Результат впиши в PR: повторять те же мутации помощнику и приемщику не нужно, они придумывают новые.

Для pytest без -n мутации функций идут быстрым путем (scripts/mutate_fork.py): среда и импорт один раз на копию, на мутацию только
тесты, исполняющие испорченный оператор. «Выжила» ставит лишь полная команда: сначала на всех непойманных разом, при отказе
на каждой отдельно. Разом они изредка гасят друг друга: выжившую, которой не ждал, перепроверь с --slow. --slow: без быстрого пути.
С --slow проверяй сразу, если тест сверяет код с его же копией (вложенная функция или декоратор, созданные при импорте, подпроцесс,
reload, исходник с диска) или убирает за собой общий файл: быстрый путь портит код только в памяти и может зря сказать «поймана».

--changed берет измененные строки app/echo_api и scripts/ (scripts/ только со своей командой теста) против origin/main: условия .where() (заменяет на True), условия
if и while (True и False), части and и or (убирает по одной). Это подсказка, а не замена своих мутаций: суммы, сроки,
порядок действий и пропущенную проверку он не придумает. Команду теста после -- можно не давать: возьмет тесты сервера,
отобранные dev_check.py.
"""
import argparse
import ast
import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import dev_check
from dev_check import ROOT, STOP, catch_signals, git, run_group

AUTO_LIMIT = 80
AUTO_TESTS = 10
MUTATED = ("app/echo_api/", "scripts/")


def copy_tree(target, root=ROOT):
    """Клон без истории на диске плюс незакоммиченное; node_modules общие (ссылкой)."""
    subprocess.run(["git", "clone", "-q", "--shared", "--no-checkout", str(root), str(target)], check=True, capture_output=True)
    git("checkout", "-q", "--detach", git("rev-parse", "HEAD", root=root).strip(), root=target)
    with contextlib.suppress(subprocess.CalledProcessError):
        git("update-ref", "refs/remotes/origin/main", git("rev-parse", "origin/main", root=root).strip(), root=target)
    dirty = git("diff", "--name-only", "--no-renames", "-z", "HEAD", root=root)
    dirty += git("ls-files", "--others", "--exclude-standard", "-z", root=root)
    for name in filter(None, dirty.split("\0")):
        src, dst = Path(root) / name, target / name
        dst.unlink(missing_ok=True)
        if src.is_file() or src.is_symlink():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst, follow_symlinks=False)
    for d in ("web", "site"):
        if (Path(root) / d / "node_modules").is_dir():
            (target / d / "node_modules").symlink_to(Path(root) / d / "node_modules")


def run(command, cwd, limit):
    """Код выхода (None, если время вышло) и хвост вывода."""
    with tempfile.TemporaryFile() as out:
        code = run_group(command, limit, cwd=cwd, stdout=out)
        out.seek(max(0, out.tell() - 2000))
        return code, out.read().decode("utf-8", "replace")


def problem(text, name, old, new):
    """Почему мутация негодная: такой результат ничего не говорит о тесте."""
    if text.count(old) != 1:
        return f"«было» встречается {text.count(old)} раз"
    if old == new:
        return "«стало» не отличается"
    if name.endswith(".py"):
        try:
            compile(text.replace(old, new), name, "exec")
        except SyntaxError as e:
            return f"синтаксическая ошибка: {e.msg}"
    return ""


def shown(old, new):
    """Различающиеся строки «было» и «стало», коротко: у мутаций --changed вокруг них есть соседние строки."""
    a, b = old.split("\n"), new.split("\n")
    while len(a) > 1 and len(b) > 1 and a[0] == b[0]:
        a, b = a[1:], b[1:]
    while len(a) > 1 and len(b) > 1 and a[-1] == b[-1]:
        a, b = a[:-1], b[:-1]
    return " ".join(" ".join(a).split())[:90], " ".join(" ".join(b).split())[:90]


def fast_command(command, place, answers):
    """Команда с плагином mutate_fork или None, если быстрый путь ей не подходит. PYTHONPATH внутри: dev_check.py --env его убирает."""
    if command.count("pytest") != 1:
        return None
    at = command.index("pytest")
    if command[at - 1:at] == ["-c"] or any(c.startswith(("-n", "--dist", "--collect-only")) for c in command[at:]):
        return None
    plugin = answers / "plugin"
    plugin.mkdir(exist_ok=True)
    shutil.copy2(Path(__file__).with_name("mutate_fork.py"), plugin)
    settings = [f"PYTHONPATH={plugin}", f"ECHO_MUTATE_DIR={answers}", f"ECHO_MUTATE_ROOT={place}"]
    start = at - 2 if at > 1 and command[at - 1] == "-m" else at  # python -m pytest
    return [*command[:start], "env", *settings, *command[start:at + 1], "-p", "mutate_fork", *command[at + 1:]]


def changed_lines(base, root=ROOT):
    """{файл python: номера новых и измененных строк} от общего предка с base до рабочей копии. Тесты не берутся."""
    since = git("merge-base", base, "HEAD", root=root).strip()
    out, name = {}, None
    # приставки заданы явно: diff.mnemonicprefix у человека сменил бы b/ на w/
    for line in git("diff", "-U0", "--no-renames", "--src-prefix=a/", "--dst-prefix=b/", since, "--", *MUTATED, root=root).split("\n"):
        if line.startswith("+++ "):
            name = line[6:] if line.startswith("+++ b/") else None
        elif name and (hunk := re.match(r"@@ [^+]*\+(\d+)(?:,(\d+))? @@", line)):
            start, count = int(hunk[1]), int(hunk[2] or 1)
            out.setdefault(name, set()).update(range(start, start + count))
    for new in filter(None, git("ls-files", "--others", "--exclude-standard", "-z", "--", *MUTATED, root=root).split("\0")):
        if new.endswith(".py"):
            out[new] = set(range(1, len((Path(root) / new).read_text(encoding="utf-8").splitlines()) + 1))
    return {n: v for n, v in out.items() if n.endswith(".py") and not Path(n).name.startswith(("test_", "conftest"))}


def spots(tree):
    """(порядок, узел, замена): сначала условия запросов, они держат изоляцию клиентов и статусы."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "where":
            yield from ((0, arg, "True") for arg in node.args if not isinstance(arg, ast.Starred))
        tests = []
        # запуск скрипта и импорты для типов: мутация ничего не говорит о тесте
        if isinstance(node, ast.If) and any(w in ast.dump(node.test) for w in ("'__name__'", "'TYPE_CHECKING'")):
            continue
        if isinstance(node, (ast.If, ast.IfExp, ast.While)):
            tests = [node.test]
        elif isinstance(node, ast.comprehension):
            tests = node.ifs
        for test in tests:
            for value in ("False",) if isinstance(node, ast.While) else ("False", "True"):  # while True повиснет
                yield 1, test, value
        if isinstance(node, ast.BoolOp):
            # без части с := имя не появится: тест упадет на NameError, а не по делу
            yield from ((2, node, n) for n, v in enumerate(node.values) if not any(isinstance(x, ast.NamedExpr) for x in ast.walk(v)))


def auto_mutations(text, name, lines):
    """[(порядок, номер строки, (файл, было, стало))] по узлам, задевающим измененные строки."""
    rows = io.StringIO(text).readlines()  # только по \n, как считает ast: splitlines режет и по U+2028
    found = []
    for rank, node, value in spots(ast.parse(text)):
        first, last = node.lineno - 1, node.end_lineno
        if not lines & set(range(first + 1, last + 1)):
            continue
        if isinstance(value, int):  # убрать одну часть and или or
            # скобки у каждой части: ast отдает ее без них, и (a or b) and c стало бы a or b and c
            rest = ["(%s)" % ast.get_source_segment(text, v) for i, v in enumerate(node.values) if i != value]
            value = "(" + (" and " if isinstance(node.op, ast.And) else " or ").join(rest) + ")"
        # смещения ast считаются в байтах
        head = rows[first].encode()[:node.col_offset].decode()
        tail = rows[last - 1].encode()[node.end_col_offset:].decode()
        low, high = first, last
        while text.count("".join(rows[low:high])) != 1:  # «было» обязано встречаться один раз
            low, high = max(0, low - 1), min(len(rows), high + 1)
        old = "".join(rows[low:high])
        new = "".join(rows[low:first]) + head + value + tail + "".join(rows[last:high])
        if old != new:
            found.append((rank, node.lineno, (name, old, new)))
    return found


def auto_plan(base, root=ROOT, limit=AUTO_LIMIT, only=MUTATED):
    """(мутации, сколько не вошло в предел)."""
    found = []
    for name, lines in sorted(changed_lines(base, root).items()):
        path = Path(root) / name
        if path.is_file() and name.startswith(only):
            found += auto_mutations(path.read_text(encoding="utf-8"), name, lines)
    found.sort(key=lambda f: (f[0], f[2][0], f[1]))
    return [f[2] for f in found[:limit]], max(0, len(found) - limit)


def selected_command(base, root=ROOT):
    """pytest по тестам сервера из самой правки: они и должны держать новые условия. Нет их: отобранные dev_check.py."""
    changed = dev_check.changed_files(base, root)
    own = [p for p in changed if re.fullmatch(r"app/tests/test_[^/]+\.py", p) and (Path(root) / p).is_file()]
    tests = own or [t for t in dev_check.select_tests(changed, dev_check.read_sources(root)) if t.startswith("app/")]
    app = [t[len("app/"):] for t in tests]
    if not app:
        raise SystemExit("Тестов сервера для правки не нашел: дай команду теста после --")
    # все идут подряд одним процессом: десятки файлов не укладываются в --limit
    if len(app) > AUTO_TESTS:
        raise SystemExit(f"Отобрано файлов тестов {len(app)}, это слишком долго: дай после -- команду с тестами измененного кода")
    print("Тесты: " + " ".join(app) + ". Выжившую проверь: ее может держать другой тест")
    return [sys.executable, "scripts/dev_check.py", "--env", "--", "pytest", "-q", "-x", *app]


def together(mutations, root):
    """Мутации в одной копии: ({файл: испорченный текст}, вошедшие). На функцию не больше одной: в одной функции они чаще всего
    гасят друг друга. Пересекающиеся и негодные не входят."""
    texts, taken = {}, []
    for name in dict.fromkeys(m[0] for m in mutations):
        text = (Path(root) / name).read_text(encoding="utf-8")
        spots = sorted((text.index(m[1]), m) for m in mutations if m[0] == name)
        spans = [(n.lineno, n.end_lineno) for n in ast.walk(ast.parse(text)) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        out, done, used = "", 0, set()
        for at, m in spots:
            line = text.count("\n", 0, at + len(m[1]) - len(m[1].lstrip())) + 1
            place = min((s for s in spans if s[0] <= line <= s[1]), default=None)
            if at >= done and place not in used and not problem(text, *m):
                used.add(place)
                out, done = out + text[done:at] + m[2], at + len(m[1])
                taken.append(m)
        texts[name] = out + text[done:]
        if name.endswith(".py"):
            try:
                compile(texts[name], name, "exec")
            except SyntaxError:
                return {}, []
    return texts, taken


def check(mutations, command, jobs, limit, root=ROOT, slow=False):
    """[(мутация, итог)]: «поймана», «выжила» или «негодная: причина»."""
    mutations = [tuple(m) for m in mutations]
    with tempfile.TemporaryDirectory(prefix="echo-mutate.") as tmp:
        answers = Path(tmp).resolve() / "answers"
        answers.mkdir()
        plan = []
        for name, old, new in mutations:
            path = (Path(root) / name).resolve()
            inside = name.endswith(".py") and path.is_relative_to(Path(root).resolve()) and path.is_file()
            plan.append((name, old, new) if inside and not problem(path.read_text(encoding="utf-8"), name, old, new) else None)
        (answers / "plan.json").write_text(json.dumps({"limit": limit, "mutations": plan}), encoding="utf-8")
        quick = any(plan) and not slow and fast_command(command, "", answers) is not None
        free, lock = [Path(tmp).resolve() / str(n) for n in range(max(1, min(jobs, len(mutations))))], threading.Lock()

        def clean(place):
            copy_tree(place, root)
            if quick:  # тот же прогон без мутаций, а за ним в том же процессе мутации
                return run(fast_command(command, place, answers), place, limit * (len(mutations) + 2))
            return run(command, place, limit)

        # все копии разом: общий порт, файл или база уронили бы тест и без мутации, а это сошло бы за «поймана»
        with ThreadPoolExecutor(len(free)) as pool:
            for code, out in pool.map(clean, free):
                if code != 0:
                    raise SystemExit(f"Команда не проходит и без мутаций (код {code}), копий разом {len(free)}; если по одной "
                                     f"проходит, запусти с -j 1, если не уложилась во время, подними --limit (сейчас {limit} с) "
                                     f"или дай команду покороче:\n{out}")

        def say(verdict, m, tail):
            was, now = shown(m[1], m[2])
            print(f"{verdict:8} {m[0]}: {was} -> {now}" + (f"  [{tail}]" if verdict == "поймана" else ""), flush=True)

        ready, quiet = {}, []  # итоги и мутации, которых отобранные тесты не заметили
        for n, m in enumerate(mutations):
            with contextlib.suppress(OSError):
                test = json.loads((answers / f"out-{n}.json").read_text(encoding="utf-8"))
                if test is None:
                    quiet.append(m)
                else:
                    ready[m] = "поймана"
                    say("поймана", m, test)

        def group_run(group):
            """Мутации, которых отбор не поймал, разом через полную команду: прошла, значит выжила каждая."""
            with lock:
                place = free.pop()
            texts, taken = group
            for name, text in texts.items():
                shutil.rmtree((place / name).parent / "__pycache__", ignore_errors=True)
                (place / name).write_text(text, encoding="utf-8")
            if taken and run(command, place, limit)[0] == 0 and not STOP.is_set():
                for m in taken:
                    ready[m] = "выжила"
                    say("выжила", m, "")
            for name in texts:
                shutil.copy2(Path(root) / name, place / name)
                shutil.rmtree((place / name).parent / "__pycache__", ignore_errors=True)
            with lock:
                free.append(place)

        def one(m):
            if m in ready:
                return m, ready[m]
            name, old, new = m
            if STOP.is_set():
                return m, "негодная: прервано"
            with lock:
                place = free.pop()
            path = (place / name).resolve()
            tail = ""
            if not path.is_relative_to(place):
                name, path = "вне репозитория", place / "net"
            text = path.read_text(encoding="utf-8") if path.is_file() else ""
            bad = problem(text, name, old, new)
            if bad:
                verdict = "негодная: " + bad
            else:
                # правка того же размера в ту же секунду: старый .pyc сошел бы за свежий
                shutil.rmtree(path.parent / "__pycache__", ignore_errors=True)
                path.write_text(text.replace(old, new), encoding="utf-8")
                code, out = run(command, place, limit)
                verdict = "негодная: прервано" if STOP.is_set() else "выжила" if code == 0 else "поймана"
                tail = "время вышло" if code is None else (out.strip().splitlines() or [""])[-1][:80]
                path.write_text(text, encoding="utf-8")
                shutil.rmtree(path.parent / "__pycache__", ignore_errors=True)
            with lock:
                free.append(place)
                say(verdict, m, tail)
            return m, verdict

        with ThreadPoolExecutor(len(free)) as pool:
            groups, left = [], quiet
            while left:
                groups.append(together(left, root))
                left = [m for m in left if m not in groups[-1][1]] if groups[-1][1] else []
            joined = [pool.submit(group_run, g) for g in groups if g[1]]
            rest = pool.map(one, [m for m in mutations if m not in ready and m not in quiet])
            for j in joined:
                j.result()
            ready.update(rest)
            return list(pool.map(one, mutations))


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    at = argv.index("--") if "--" in argv else len(argv)
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("mutations", type=Path, nargs="?")
    a.add_argument("--changed", action="store_true", help="мутации из измененных строк вместо файла")
    a.add_argument("--base", default="origin/main")
    a.add_argument("-j", "--jobs", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    a.add_argument("--limit", type=int, default=300, help="секунд на один запуск")
    a.add_argument("--slow", action="store_true", help="без быстрого пути: каждая мутация отдельным запуском команды")
    o = a.parse_args(argv[:at])
    command = argv[at + 1:]
    if bool(o.mutations) == o.changed or not (command or o.changed):
        raise SystemExit(__doc__)
    catch_signals()
    left = 0
    if o.changed:
        # отобранные тесты только сервера: мутации scripts/ без своей команды выжили бы все
        mutations, left = auto_plan(o.base, only=MUTATED if command else MUTATED[:1])
        skipped = not command and any(n.startswith("scripts/") for n in changed_lines(o.base))
        if skipped:
            print("scripts/ не мутирую: для них дай команду теста после --")
        if not mutations:
            if skipped:
                return 2  # не проверено это не «все держится»
            print("В измененных строках app/echo_api и scripts/ нет условий: мутировать нечего")
            return 0
        if left:
            print(f"Беру первые {len(mutations)} мутаций, еще {left} не вошли: проверь их своим списком")
        command = command or selected_command(o.base)
    else:
        mutations = json.loads(o.mutations.read_text(encoding="utf-8"))
    results = check(mutations, command, o.jobs, o.limit, slow=o.slow)
    caught = sum(v == "поймана" for _, v in results)
    print(f"Мутаций {len(results)}, поймано {caught}, выжило {sum(v == 'выжила' for _, v in results)}" + (f", не проверено из-за предела {left}" if left else ""))
    return 0 if results and caught == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
