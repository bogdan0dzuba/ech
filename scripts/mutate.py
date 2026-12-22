#!/usr/bin/env python3
"""Падают ли тесты без защиты (REVIEW.md, п. 1): портит код по списку и смотрит, заметил ли тест. Рабочие файлы не трогает.

  python3 scripts/mutate.py mutations.json -- <команда теста от корня репозитория>
  python3 scripts/mutate.py mutations.json -- sh -c 'cd scripts && python3 -m unittest test_review_gate'
  python3 scripts/mutate.py mutations.json -- python3 scripts/dev_check.py --env -- pytest -q -x tests/test_x.py

mutations.json: [["файл", "было", "стало"], ...]; «было» встречается в файле ровно один раз. Мутации идут параллельно, каждая
в своей копии репозитория с незакоммиченной правкой. Сначала команда обязана пройти без мутаций во всех копиях разом. В скобках
последняя строка вывода: убедись, что тест упал по делу. Код 1: есть выжившие или негодные. Результат впиши в PR: повторять те же мутации помощнику и приемщику не нужно, они придумывают новые.
"""
import argparse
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


def check(mutations, command, jobs, limit, root=ROOT):
    """[(мутация, итог)]: «поймана», «выжила» или «негодная: причина»."""
    with tempfile.TemporaryDirectory(prefix="echo-mutate.") as tmp:
        free, lock = [Path(tmp).resolve() / str(n) for n in range(max(1, min(jobs, len(mutations))))], threading.Lock()

        def clean(place):
            copy_tree(place, root)
            return run(command, place, limit)

        # все копии разом: общий порт, файл или база уронили бы тест и без мутации, а это сошло бы за «поймана»
        with ThreadPoolExecutor(len(free)) as pool:
            for code, out in pool.map(clean, free):
                if code != 0:
                    raise SystemExit(f"Команда не проходит и без мутаций (код {code}), копий разом {len(free)}; если по одной "
                                     f"проходит, запусти с -j 1:\n{out}")

        def one(m):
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
                print(f"{verdict:8} {name}: {' '.join(old.split())[:60]} -> {' '.join(new.split())[:60]}" + (f"  [{tail}]" if verdict == "поймана" else ""), flush=True)
            return m, verdict

        with ThreadPoolExecutor(len(free)) as pool:
            return list(pool.map(one, mutations))


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if "--" not in argv:
        raise SystemExit(__doc__)
    a = argparse.ArgumentParser()
    a.add_argument("mutations", type=Path)
    a.add_argument("-j", "--jobs", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    a.add_argument("--limit", type=int, default=300, help="секунд на один запуск")
    o = a.parse_args(argv[:argv.index("--")])
    catch_signals()
    results = check(json.loads(o.mutations.read_text(encoding="utf-8")), argv[argv.index("--") + 1:], o.jobs, o.limit)
    caught = sum(v == "поймана" for _, v in results)
    print(f"Мутаций {len(results)}, поймано {caught}, выжило {sum(v == 'выжила' for _, v in results)}")
    return 0 if results and caught == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
