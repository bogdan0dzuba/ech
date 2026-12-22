#!/usr/bin/env python3
"""Падают ли тесты без защиты (REVIEW.md, п. 1): портит код по списку и смотрит, заметил ли тест. Рабочие файлы не трогает.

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
"""
import argparse
import ast
import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from dev_check import ROOT, STOP, catch_signals, git, run_group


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
                                     f"проходит, запусти с -j 1:\n{out}")

        def say(verdict, m, tail):
            print(f"{verdict:8} {m[0]}: {' '.join(m[1].split())[:60]} -> {' '.join(m[2].split())[:60]}" + (f"  [{tail}]" if verdict == "поймана" else ""), flush=True)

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
    if "--" not in argv:
        raise SystemExit(__doc__)
    a = argparse.ArgumentParser()
    a.add_argument("mutations", type=Path)
    a.add_argument("-j", "--jobs", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    a.add_argument("--limit", type=int, default=300, help="секунд на один запуск")
    a.add_argument("--slow", action="store_true", help="без быстрого пути: каждая мутация отдельным запуском команды")
    o = a.parse_args(argv[:argv.index("--")])
    catch_signals()
    results = check(json.loads(o.mutations.read_text(encoding="utf-8")), argv[argv.index("--") + 1:], o.jobs, o.limit, slow=o.slow)
    caught = sum(v == "поймана" for _, v in results)
    print(f"Мутаций {len(results)}, поймано {caught}, выжило {sum(v == 'выжила' for _, v in results)}")
    return 0 if results and caught == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
