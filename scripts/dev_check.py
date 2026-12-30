#!/usr/bin/env python3
"""Проверка своей правки за минуты до PR: только затронутые тесты, параллельно, в готовой среде (docs/CI-SPEED.md, 22.12.2026).

  python3 scripts/dev_check.py              проверить правку против origin/main (коммиты ветки и незакоммиченное)
  python3 scripts/dev_check.py --list       показать, что будет запущено, и выйти
  python3 scripts/dev_check.py --failed     повторить только то, что упало в прошлый раз
  python3 scripts/dev_check.py --env -- pytest -q tests/test_x.py    своя команда в той же среде (каталог app/, база)

Отбор это подсказка, а не доказательство: косвенные связи он видит не все. Полный набор по-прежнему гоняет CI. Слияние
держат только обязательные проверки, остальные красные смотри сам. Среда: venv по requirements.lock в ~/.cache/echo-dev, одноразовая база PostgreSQL в памяти на свободном
порту. DATABASE_URL окружения не используется: тесты очищают таблицы.
"""
import argparse
import ast
import contextlib
import fcntl
import hashlib
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import migration_gate

ROOT = Path(__file__).resolve().parents[1]
CACHE = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "echo-dev"
LOCKS = ("app/requirements.lock", "app/requirements-test.lock", "app/requirements-types.lock", "scripts/requirements-articles.txt")
WEB_CONFIG = re.compile(r"^web/([^/]+\.(json|ts|mjs|html)|src/test-setup\.ts|scripts/.+)$")
# тесты python, а в scripts/ еще bash и node
TEST = re.compile(r"^(app/tests/test_[^/]+\.py|scripts/(.+/)?(test_[^/]+\.py|test-[^/]+\.sh|[^/]+\.test\.mjs))$")
LIMIT = 900
CONTRACT = "кабинет и API"
SHM_MIN = 2 << 30
# от них зависят все тесты сервера: отбор заведомо неполный
SHARED = re.compile(r"^app/(tests/(conftest|helpers)\.py|[^/]+)$")


class Stop:
    """Флаг «прервали»: новые команды не запускать, идущие завершить. Не threading.Event: внутри него замок, сигнал может
    застать поток, который этот замок уже держит, и проверка с ее базой зависала навсегда."""
    raised = False

    def set(self):
        self.raised = True

    def is_set(self):
        return self.raised

    def wait(self, seconds):
        time.sleep(seconds)
        return self.raised


STOP = Stop()


def git(*args, root=ROOT):
    return subprocess.run(["git", "-c", "core.quotePath=false", *args], cwd=root, check=True, capture_output=True, text=True).stdout


def changed_files(base="origin/main", root=ROOT):
    """Файлы правки: ветка от общего предка с main, незакоммиченное и новые. Удаленные тоже: их тесты важны."""
    fork = git("merge-base", base, "HEAD", root=root).strip()
    out = git("diff", "--name-only", "--no-renames", "-z", fork, root=root)
    out += git("ls-files", "--others", "--exclude-standard", "-z", root=root)
    return sorted(set(filter(None, out.split("\0"))))


def module_name(path):
    """app/echo_api/a/b.py -> echo_api.a.b, scripts/x.py -> x, app/tests/helpers.py -> helpers."""
    for prefix in ("app/tests/", "app/", "scripts/"):
        if path.startswith(prefix):
            return re.sub(r"\.__init__$", "", path[len(prefix):-3].replace("/", "."))
    return None


def imports(source, name):
    """Полные имена, которые импортирует файл: import a.b, from a import b (a и a.b), from . import b."""
    found = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                base = ".".join(name.split(".")[:-node.level] + ([base] if base else []))
            found.add(base)
            found.update(base + "." + a.name for a in node.names)
    return found


def route_literals(source):
    """Самый длинный постоянный кусок адреса каждого маршрута: по нему ищутся тесты, которые ходят через HTTP."""
    routes = re.findall(r"""@\w+\.(?:get|post|put|patch|delete)\(\s*["']([^"']+)["']""", source)
    parts = {max(re.split(r"\{[^}]*\}", r), key=len) for r in routes}
    return {p for p in parts if len(p.strip("/")) >= 5}


def import_graph(files):
    graph = {}
    for path, text in files.items():
        if path.endswith(".py"):
            with contextlib.suppress(SyntaxError):  # синтаксическую ошибку покажет сам тест или ruff
                graph[path] = imports(text, module_name(path))
    return graph


def select_tests(changed, files, graph=None):
    """Тесты app/tests и scripts для правки. files: {путь: текст} исходников и тестов этих каталогов."""
    graph = import_graph(files) if graph is None else graph
    # scripts/ невелик: связь через любое число файлов; в app/ все связаны через main.py, поэтому только прямая
    names, grew = {module_name(p) for p in changed if p.endswith(".py") and module_name(p)}, True
    while grew:
        more = {module_name(p) for p, used in graph.items() if p.startswith("scripts/") and used & names} - names
        grew, names = bool(more), names | more
    picked = {p for p in changed if TEST.match(p) and p in files}
    picked |= {p for p, used in graph.items() if TEST.match(p) and used & names}
    if any(SHARED.match(p) for p in changed):  # иначе по связям набрался бы весь набор
        picked = {p for p in picked if p in changed or p.startswith("scripts/")}
    # тесты, которые читают или запускают измененный файл по имени либо зовут его маршрут
    short = {"/".join(p.split("/")[-2:]) if p.endswith(("__init__.py", "SKILL.md")) else p.split("/")[-1] for p in changed}
    routes = set().union(*(route_literals(files[p]) for p in changed if p.startswith("app/echo_api/") and p in files))
    if words := [rf"(?<![\w-]){re.escape(w)}(?![\w-])" for w in short] + [re.escape(r) for r in routes]:
        named = re.compile("|".join(words))
        picked |= {p for p, text in files.items() if TEST.match(p) and named.search(text)}
    return sorted(picked)


def read_sources(root=ROOT):
    listed = git("ls-files", "-co", "--exclude-standard", "-z", "app/echo_api", "app/tests", "scripts", root=root).split("\0")
    return {p: (root / p).read_text(encoding="utf-8") for p in listed
            if (p.endswith(".py") or TEST.match(p)) and (root / p).is_file()}


def uncovered(changed, files, graph):
    """Файлы правки, для которых здесь не нашлось ни одной проверки: о них надо сказать, а не молчать."""
    areas = re.compile(r"^(web/|site/|api/|app/migrations/)|\.md$")
    return [p for p in changed if not areas.search(p) and not select_tests([p], files, graph)]


def manual_migrations(changed, base="origin/main", root=ROOT):
    """Файлы миграций, с которыми автовыкат остановится и будет ждать человека, и почему (как deploy_auto_gate.manual_changes)."""
    files = [p for p in changed if p.startswith("app/migrations/")]
    old = set(git("ls-tree", "-r", "--name-only", "-z", git("merge-base", base, "HEAD", root=root).strip(), "--", "app/migrations/",
                  root=root).split("\0")) if files else set()
    found = []
    for p in files:
        if p in old or not migration_gate.VERSION_RE.match(p) or not (root / p).is_file():
            found.append(f"{p}: без человека едет только новый файл миграции с обычным именем")
        elif why := migration_gate.reasons((root / p).read_bytes()):
            found.append(f"{p}: {'; '.join(why)}")
    return found


# «уточняет решения 911, 950 (кроме п. 2) и 1366»: что новое решение называет измененным
NUMBER = r"\d+(?:\s*\([^()]*\))?"  # уточнение в скобках перечень не обрывает
REFINES = re.compile(r"(?<!не )(?<![а-яё])(?:изменяет|меняет|уточняет|заменяет|отменяет)\s+(?:прежн\w+\s+)?"
                     r"(?:пункт\w*\s+\d+\s+|п\.\s*\d+\s+)?решени\w*\s+(" + NUMBER + r"(?:(?:\s*,\s*|\s+и\s+)" + NUMBER + r")*)", re.IGNORECASE)


def unmarked_decisions(changed, base="origin/main", root=ROOT):
    """[(N, M)]: новое решение N из правки меняет решение M, а в M пометки про N нет (REVIEW.md, п. 6)."""
    new = [p for p in changed if re.fullmatch(r"docs/decisions/(\d+|__PR__)\.md", p) and (root / p).is_file()]
    if new:  # в старое решение только дописали пометку: что оно само когда-то меняло, не наша правка
        since = git("merge-base", base, "HEAD", root=root).strip()
        new = sorted(set(new) - set(git("ls-tree", "-r", "--name-only", "-z", since, "--", "docs/decisions/", root=root).split("\0")))
    found = []
    for p in new:
        number = Path(p).stem
        hits = REFINES.findall((root / p).read_text(encoding="utf-8"))
        named = {m for hit in hits for m in re.findall(r"\d+", re.sub(r"\([^()]*\)", "", hit))}
        for old in sorted(named - {number}, key=int):
            path = root / "docs/decisions" / f"{old}.md"
            if path.is_file():
                text = path.read_text(encoding="utf-8")
            else:  # старые решения живут строкой в общем файле
                log = root / "docs/DECISIONS.md"
                lines = log.read_text(encoding="utf-8").splitlines() if log.is_file() else []
                text = next((s for s in lines if re.match(rf"{old}\.\s", s)), None)
            if text is not None and not re.search(rf"(?<!\d){number}(?!\d)", text):
                found.append((number, old))
    return found


def test_command(path):
    name = path[len("scripts/"):]
    if path.endswith(".py"):
        return ["python", "-m", "unittest", name[:-3]]
    return ["node", "--test", name] if path.endswith(".mjs") else ["bash", name]


def plan(changed, files, graph=None):
    """Список (имя, каталог, команда, вес). Вес: сколько ядер займет; python в команде заменяется средой."""
    tests = select_tests(changed, files, graph)
    app = [p[len("app/"):] for p in tests if p.startswith("app/")]
    under = lambda *pre: [p for p in changed if p.startswith(pre)]  # noqa: E731
    # ECHO_DRAFT_DECISION: docs/decisions/__PR__.md до открытия PR (scripts/open_pr.py)
    docs = ["env", "ECHO_DRAFT_DECISION=1", "node", "scripts/check-docs.mjs"]
    jobs = [("документы", ".", docs, 1)] if any(p.endswith(".md") for p in changed) else []
    jobs += [("scripts: " + p[8:], "scripts", test_command(p), 1) for p in tests if p.startswith("scripts/")]
    if under("api/"):  # набор мал: весь; от root три его теста падают и без правки, поэтому без прав root
        user = ["runuser", "-u", "nobody", "--"] if os.geteuid() == 0 else []
        jobs.append(("api", "api", [*user, sys.executable, "-I", "-B", "-m", "unittest", "discover", "-s", "tests"], 1))
    if any(p.endswith((".py", "requirements-test.lock")) for p in under("app/")):  # новый ruff находит новое в старом коде
        jobs.append(("ruff", "app", ["ruff", "check", "."], 1))
    # задание CI «backend: типы»: без него PR возвращали за красную проверку
    if any(re.match(r"app/(echo_api/.+\.py|pyproject\.toml|requirements[^/]*\.lock)$|scripts/mypy_baseline\.py$", p) for p in changed):
        jobs.append(("типы", ".", ["python", "-I", "scripts/mypy_baseline.py"], 1))
    # запросы кабинета против описания API (docs/CABINET-CONTRACT.md), в CI это шаг задания «backend: проверка workflow»
    if under("app/echo_api/", "web/src/api/", "web/scripts/api-calls.mjs", "scripts/cabinet_contract.py"):
        jobs.append((CONTRACT, ".", ["python", "scripts/cabinet_contract.py"], 1))
    if under("app/migrations/"):
        # своя база: общую копируют себе воркеры pytest
        both_ways = "alembic upgrade head && alembic check && alembic downgrade base && alembic upgrade head && alembic check"
        jobs.append(("миграции вверх и вниз", "app", ["sh", "-c", f'DATABASE_URL="${{DATABASE_URL}}_migrations"; {both_ways}'], 1))
    if app:
        jobs.append(("сервер", "app", ["pytest", "-q", "-n", "3", "--dist", "loadfile", *app], 3))
    if under("web/"):
        src = [p[4:] for p in under("web/src/") if p.endswith((".ts", ".tsx")) and (ROOT / p).is_file()]
        jobs.append(("кабинет: типы", "web", ["npx", "tsc", "--noEmit"], 1))
        # инструкции (guides/*.md) тесты читают через import.meta.glob: такую связь vitest related не видит
        if any(WEB_CONFIG.match(p) or p.endswith(".md") for p in under("web/")):
            jobs.append(("кабинет: все тесты", "web", ["npx", "vitest", "run"], 3))
        elif src:
            jobs.append(("кабинет: связанные тесты", "web", ["npx", "vitest", "related", "--run", "--passWithNoTests", *src], 3))
    if under("site/"):
        jobs.append(("сайт", "site", ["npm", "test"], 2))
    shell = [p for p in under("ops/", "scripts/") if p.endswith(".sh") and (ROOT / p).is_file()]
    if shell and shutil.which("shellcheck"):
        # SC2337 есть только в версии новее, чем в CI: на прежнем коде оно шумит
        jobs.append(("shellcheck", ".", ["shellcheck", "-S", "warning", "-e", "SC2337", *shell], 1))
    return jobs


def catch_signals():
    """Ctrl+C, SIGTERM и SIGHUP: выход с уборкой баз, копий и дочерних процессов. Повторный сигнал уборку не обрывает."""
    def leave(number, _):
        if STOP.is_set():
            return
        STOP.set()
        sys.exit(128 + number)

    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, leave)


def run_group(command, limit, grace=10, **options):
    """Код выхода; None, если время вышло. Завершает всю группу процессов: сначала просит (чтобы убрались базы), потом убивает."""
    p = subprocess.Popen(command, stdin=subprocess.DEVNULL, stderr=subprocess.STDOUT, start_new_session=True, **options)
    end = time.monotonic() + limit
    try:
        while p.poll() is None and time.monotonic() < end and not STOP.wait(0.05):
            pass
        return p.poll()
    finally:
        for sig, wait in ((signal.SIGTERM, grace), (signal.SIGKILL, None)):
            if p.poll() is None or sig == signal.SIGKILL:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(p.pid, sig)
                with contextlib.suppress(subprocess.TimeoutExpired):
                    p.wait(wait)


def python_env():
    """venv по замкам зависимостей: собирается один раз на набор версий, дальше готов сразу."""
    digest = hashlib.sha256(b"".join((ROOT / f).read_bytes() for f in LOCKS)).hexdigest()[:16]
    venv = CACHE / f"venv-{digest}"
    if (venv / ".ready").exists():
        return venv
    if not shutil.which("uv"):
        raise SystemExit("Нет uv: запускай команды из ci.yml сам")
    CACHE.mkdir(parents=True, exist_ok=True)
    with open(CACHE / "venv.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # соседний запуск мог уже собирать ту же среду
        if not (venv / ".ready").exists():
            print("Готовлю среду Python (один раз)", flush=True)
            shutil.rmtree(venv, ignore_errors=True)
            subprocess.run(["uv", "venv", "-q", "--python", "3.14", str(venv)], check=True)
            for f in LOCKS:
                subprocess.run(["uv", "pip", "install", "-q", "--python", str(venv / "bin/python"), "--require-hashes", "-r",
                                str(ROOT / f)], check=True)
            (venv / ".ready").touch()
    return venv


def abandoned(place):
    """Каталоги баз, чей запуск уже не существует (его убили без уборки)."""
    return [d for d in place.glob("echo-dev-db.*") if d.name.split(".")[1].isdigit() and not Path("/proc", d.name.split(".")[1]).exists()]


def database_place(shm, tmp):
    """В контейнерах /dev/shm бывает 64 МБ (Codex, docker): база туда не помещается, тогда она идет на диск."""
    return shm if os.access(shm, os.W_OK) and shutil.disk_usage(shm).free > SHM_MIN else tmp


@contextlib.contextmanager
def database(env):
    """Одноразовая база: свой каталог в памяти (мало места: на диске), свой порт, только 127.0.0.1; после работы исчезает."""
    found = sorted(Path("/usr/lib/postgresql").glob("*/bin/initdb"), key=lambda p: int(p.parts[-3]))
    if not found:
        raise SystemExit("Нет PostgreSQL в /usr/lib/postgresql: тесты сервера проверит CI")
    root_user = os.geteuid() == 0
    run = lambda *c: subprocess.run([*(["runuser", "-u", "postgres", "--"] if root_user else []), *map(str, c)],  # noqa: E731
                                    check=True, capture_output=True, cwd="/")
    pg_ctl = found[-1].with_name("pg_ctl")

    def remove(home):
        with contextlib.suppress(subprocess.CalledProcessError):
            run(pg_ctl, "-D", home / "d", "-m", "immediate", "-w", "stop")
        shutil.rmtree(home, ignore_errors=True)

    shm, tmp = Path("/dev/shm"), Path(tempfile.gettempdir())
    for old in [*abandoned(shm), *abandoned(tmp)]:
        remove(old)
    place = database_place(shm, tmp)
    home = Path(tempfile.mkdtemp(prefix=f"echo-dev-db.{os.getpid()}.", dir=place))
    if root_user:
        shutil.chown(home, "postgres")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    try:
        run(found[-1], "-D", home / "d", "-U", "echo", "-A", "trust", "-E", "UTF8", "--locale=C.UTF-8", "--no-sync")
        options = f"-p {port} -h 127.0.0.1 -k {home} -c fsync=off -c synchronous_commit=off -c full_page_writes=off -c max_connections=200"
        run(pg_ctl, "-D", home / "d", "-o", options, "-l", home / "log", "-w", "start")
        for name in ("echo", "echo_migrations"):
            run(found[-1].with_name("createdb"), "-h", "127.0.0.1", "-p", port, "-U", "echo", name)
        env = dict(env, DATABASE_URL=f"postgresql+psycopg://echo@127.0.0.1:{port}/echo", ECHO_TESTS_ALLOW_TRUNCATE="1")
        done = subprocess.run(["alembic", "upgrade", "head"], cwd=ROOT / "app", env=env, capture_output=True, text=True)
        if done.returncode:
            raise SystemExit("Миграции не применились:\n" + (done.stdout + done.stderr)[-3000:])
        yield env
    finally:
        remove(home)


def execute(jobs, env, cores, logs):
    """Запускает задания по весу; возвращает имена упавших."""
    free, gate, failed = cores, threading.Condition(), []

    def work(item):
        nonlocal free
        n, (name, cwd, cmd, weight) = item
        weight = min(weight, cores)
        with gate:
            gate.wait_for(lambda: free >= weight or STOP.is_set())
            if STOP.is_set():
                return
            free -= weight
        log, start = logs / f"{n:02d}.log", time.time()
        try:
            with open(log, "w", encoding="utf-8") as out:
                code = run_group(cmd, LIMIT, cwd=ROOT / cwd, env=env, stdout=out)
        except OSError as e:
            code = e
        with gate:
            free += weight
            gate.notify_all()
            print(f"{'ok  ' if code == 0 else 'СБОЙ'} {time.time() - start:5.0f} с  {name}", flush=True)
            if code != 0:
                failed.append(name)
                print(f"      {'время вышло' if code is None else f'код: {code}'}, журнал: {log}\n" + "\n".join(log.read_text(encoding="utf-8").splitlines()[-25:]), flush=True)

    with ThreadPoolExecutor(max(1, len(jobs))) as pool:
        # тяжелые первыми: общее время ближе к самому длинному заданию
        try:
            list(pool.map(work, enumerate(sorted(jobs, key=lambda j: -j[3]))))
        except BaseException:  # разбудить ждущих в очереди
            STOP.set()
            with gate:
                gate.notify_all()
            raise
    return failed


def node_modules(jobs):
    # проверка доставки сайта собирает его, хотя запускается из scripts/
    # сверка кабинета с API берет TypeScript из web/
    for d in {"site" if "site-live" in j[0] else "web" if j[0] == CONTRACT else j[1] for j in jobs} & {"web", "site"}:
        if not (ROOT / d / "node_modules").exists():
            print(f"Ставлю зависимости {d}/ (один раз)", flush=True)
            subprocess.run(["npm", "ci", "--no-audit", "--no-fund", "--silent"], cwd=ROOT / d, check=True)


def main(argv=None):
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--base", default="origin/main")
    a.add_argument("--list", action="store_true")
    a.add_argument("--failed", action="store_true")
    a.add_argument("--env", action="store_true", help="выполнить команду после -- в каталоге app/ с venv и одноразовой базой")
    a.add_argument("command", nargs="*")
    o = a.parse_args(argv)
    if o.command and not o.env:
        a.error("команда после -- нужна только с --env")
    catch_signals()
    state = CACHE / ("failed-" + hashlib.sha256(str(ROOT).encode()).hexdigest()[:12] + ".json")
    jobs, note = [], ""
    if not o.env:
        changed, files = changed_files(o.base), read_sources()
        graph = import_graph(files)
        jobs = plan(changed, files, graph)
        blind = uncovered(changed, files, graph)
        if o.failed:
            last = json.loads(state.read_text(encoding="utf-8")) if state.exists() else []
            if last and set(last) <= {j[0] for j in jobs}:
                # сервер: внутри отобранных файлов тоже только упавшие тесты
                jobs = [(n, d, c + ["--lf"] if n == "сервер" else c, w) for n, d, c, w in jobs if n in last]
            else:
                print("Прошлого упавшего в этой правке нет: проверяю все")
        if o.failed:
            note += " Повтор только упавшего: порядок блокировок по всей правке покажет запуск без --failed."
        if any(SHARED.match(p) for p in changed):
            note += " Изменена общая обвязка сервера, отбор неполный: смотри CI."
        print(f"Файлов в правке {len(changed)}, проверок {len(jobs)}")
        if blind:
            note += f" Без проверки здесь: {len(blind)}, список выше."
            print("Для этих файлов тестов не нашел (ops/ проверяет только CI, bootstrap: его тесты меняют систему):\n  " + "\n  ".join(blind))
        if held := manual_migrations(changed, o.base):
            note += " Миграция сама на сервер не уедет."
            print("Автовыкат остановится и вместе со всеми следующими PR будет ждать человека. Если правка только добавляет, "
                  "перепиши: прямые op.add_column и op.create_table без циклов и своих функций:\n  " + "\n  ".join(held))
        if marks := unmarked_decisions(changed, o.base):
            note += " В прежних решениях нет пометок, выше."
            print("Решение называет прежнее измененным, а в прежнем пометки нет (за это возвращают, REVIEW.md п. 6). "
                  "Допиши «Уточнено решением N» или «ЗАМЕНЕНО решением N»:\n  "
                  + "\n  ".join(f"в решении {old} нет пометки о {new}" for new, old in marks))
        if any(p.startswith("app/echo_api/") and p.endswith(".py") for p in changed):
            note += " Держат ли тесты новые условия: python3 scripts/mutate.py --changed."
        if o.list or not jobs:
            for name, cwd, cmd, _ in jobs:
                print(f"  {name}: (cd {cwd} && {' '.join(cmd)})")
            return 0
        node_modules(jobs)
    elif not o.command:
        a.error("после --env -- нужна команда")
    env = {k: v for k, v in os.environ.items() if k not in ("DATABASE_URL", "PYTHONPATH")}
    needs_db = o.env or any(j[1] == "app" and j[0] != "ruff" for j in jobs)
    if needs_db or any(j[2][0] in ("python", "ruff") for j in jobs):
        env["PATH"] = f"{python_env() / 'bin'}{os.pathsep}{env['PATH']}"
    with database(env) if needs_db else contextlib.nullcontext(env) as ready:
        if o.env:
            return subprocess.run(o.command, cwd=ROOT / "app", env=ready).returncode
        logs, start = Path(tempfile.mkdtemp(prefix="echo-dev-check.")), time.time()
        # app/tests/lock_order.py: в каком порядке транзакции берут блокировки
        locks = logs / "lock-order"
        failed = execute(jobs, dict(ready, ECHO_TEST_LOCK_ORDER=str(locks)), max(2, os.cpu_count() or 2), logs)
    if not locks.exists() and any(j[0] == "сервер" for j in jobs):
        note += " Порядок блокировок НЕ проверен: отчета нет."
    if crossed := locks.read_text(encoding="utf-8").strip() if locks.exists() else "":
        note += " Есть встречный порядок блокировок, выше."
        print("Две транзакции берут блокировки в разном порядке: одновременно они могут упереться друг в друга, ответ 500. "
              "Возьми одну и ту же строку первой в обеих; если это уже так, см. app/tests/lock_order.py:\n" + crossed)
    CACHE.mkdir(parents=True, exist_ok=True)
    state.write_text(json.dumps(failed, ensure_ascii=False), encoding="utf-8")
    print(f"Итог за {time.time() - start:.0f} с: " + (f"упало {len(failed)}: {', '.join(failed)}" if failed else "все прошло")
          + ". Полный набор проверит CI." + note)
    if not failed:
        shutil.rmtree(logs, ignore_errors=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
