#!/usr/bin/env python3
"""Обновление компонентов раз в неделю (docs/DEPS-UPDATE-RUN.md).

  python3 -I scripts/update_deps.py report                что устарело, что уязвимо, какие крупные версии вышли
  python3 -I scripts/update_deps.py web                   web/ и site/: свежие версии в пределах текущих крупных
  python3 -I scripts/update_deps.py python                requirements.lock, -test.lock и -types.lock в app/, scripts/requirements-articles.txt
  python3 -I scripts/update_deps.py python cryptography   только названные пакеты, остальное не менять (web тоже так умеет)
  python3 -I scripts/update_deps.py major web vite @vitejs/plugin-react    крупная версия npm, по одной теме за PR
  python3 -I scripts/update_deps.py check                 проверить правку файлов версий против origin/main

Версия моложе 14 дней не берется: подмененный выпуск обычно успевают отозвать. Исключение для исправления уязвимости
называется явно: --now ИМЯ: снимаются срок и отметка о новом скрипте установки, остальные проверки действуют. Скрипты установки пакетов не запускаются. Нужны npm и uv; ключей и платных сервисов нет.
"""
import argparse
import json
import re
import subprocess
import sys
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DAYS = 14
NPM_DIRS = ("web", "site")
LOCK = "app/requirements.lock"
TEST = "app/requirements-test.lock"
TYPES = "app/requirements-types.lock"
ARTICLES = "scripts/requirements-articles.txt"
PY_LOCKS = (LOCK, TEST, TYPES, "app/requirements-tilda.lock", ARTICLES)
PIN = re.compile(r"^([A-Za-z0-9_.-]+)(?:\[[^\]]*\])?==([^\s;\\]+)", re.M)
STABLE = re.compile(r"^\d+(\.\d+)*(\.post(\d+))?$")
# строки requirements*.lock: все остальное (адрес, --index-url, git) увело бы установку мимо PyPI; дефис в условии после «;»
# запрещен целиком: pip склеил бы -"-"hash в свой ключ
LOCK_LINE = re.compile(r"^(\s*(#.*)?|[A-Za-z0-9_.-]+(\[[^\]]*\])?==[^\s;\\]+( ;[^\\-]*)? \\|\s+--hash=sha256:[0-9a-f]{64}( \\)?)$")
HASH = re.compile(r"sha256:(\S+)")
HOST = "https://registry.npmjs.org/"
# образы CI, закрепленные по дайджесту (#749, scripts/check_workflow_secrets.py, п. 7)
IMAGE = re.compile(r"(mirror\.gcr\.io/(library/[\w.-]+):([\w.-]+))@sha256:[0-9a-f]{64}")
INDEX = "application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json"
PYTHON = re.compile(r"python-version: '(\d+\.\d+)'")


@lru_cache(maxsize=None)
def fetch(url):
    with urllib.request.urlopen(url, timeout=60) as r:
        return json.load(r)


def image_digest(name, tag):
    req = urllib.request.Request(f"https://mirror.gcr.io/v2/{name}/manifests/{tag}", method="HEAD", headers={"Accept": INDEX})
    with urllib.request.urlopen(req, timeout=60) as r:
        found = r.headers["Docker-Content-Digest"] or ""
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", found):
        sys.exit(f"зеркало не назвало дайджест {name}:{tag}")
    return found


def update_images(root=ROOT, digest=image_digest):
    """Переписать дайджесты образов в workflow на те, что метка дает на зеркале сейчас. Срока 14 дней нет: у метки нет
    истории выпусков, образы официальные, те же метки до #749 брались вовсе без закрепления."""
    seen, changed = {}, []
    for path in sorted((root / ".github" / "workflows").glob("*.yml")):
        def fresh(m):
            if m[1] not in seen:
                seen[m[1]] = digest(m[2], m[3])
            return f"{m[1]}@{seen[m[1]]}"
        old = path.read_text(encoding="utf-8")
        new = IMAGE.sub(fresh, old)
        if new != old:
            path.write_text(new, encoding="utf-8")
            changed.append(path.name)
    if not seen:
        sys.exit("в workflow нет образов с дайджестом: проверьте IMAGE")
    print("образы:", ", ".join(sorted(seen)))
    print("изменены:", ", ".join(changed) or "нет")
    return changed


def newest_branch(name, have, tags):
    """Новейшая ветка образа той же точности, что наша: для 18 это 19, для 3.14 это 3.15. У Ubuntu только долгосрочные."""
    size, found = have.count(".") + 1, {}
    for tag in tags:
        parts = tag.split(".")[:size]
        if re.fullmatch(r"\d+(\.\d+)*", tag) and len(parts) == size:
            if name != "library/ubuntu" or (int(parts[0]) % 2 == 0 and parts[1] == "04"):
                found[tuple(map(int, parts))] = ".".join(parts)
    return found[max(found)]


def foundation(root=ROOT):
    """[(что, стоит, новейшая ветка)]: база, веб-сервер, система и Python по нашим workflow. Меняются отдельно, решает координатор."""
    flows = "".join(p.read_text(encoding="utf-8") for p in sorted((root / ".github" / "workflows").glob("*.yml")))
    ours = sorted({(name, tag) for _, name, tag in IMAGE.findall(flows)} | {("library/python", v) for v in PYTHON.findall(flows)})
    return [(name.removeprefix("library/"), have, newest_branch(name, have, fetch(f"https://mirror.gcr.io/v2/{name}/tags/list")["tags"]))
            for name, have in ours]


def key(version):
    """Порядок версий; предварительный выпуск (1.0.0-rc.1, 1.0rc1) раньше готового."""
    main = re.match(r"\d+(?:\.\d+)*", version)
    nums = [int(x) for x in main.group().split(".")] if main else []
    while nums and nums[-1] == 0:
        nums.pop()
    ready = STABLE.match(version)
    return nums, bool(ready), int(ready.group(3) or 0) if ready else 0, version


def when(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def released(eco, name):
    """{версия: время выхода} без отозванных выпусков."""
    if eco == "npm":
        doc = fetch(HOST + urllib.parse.quote(name, safe="@"))
        return {v: when(doc["time"][v]) for v, d in doc["versions"].items() if not d.get("deprecated")}
    doc = fetch(f"https://pypi.org/pypi/{name}/json")
    return {v: min(when(f["upload_time_iso_8601"]) for f in files)
            for v, files in doc["releases"].items() if files and not all(f["yanked"] for f in files)}


def newest(times, cutoff=None, major=None):
    """Старшая готовая версия, вышедшая до cutoff (и в пределах крупной major)."""
    fit = [v for v, t in times.items()
           if STABLE.match(v) and (cutoff is None or t <= cutoff) and (major is None or v.split(".")[0] == major)]
    return max(fit, key=key, default=None)


def npm_lock(text):
    """{путь в node_modules: (имя, версия, источник, хеш, есть ли скрипт установки)}."""
    out = {}
    for path, p in json.loads(text)["packages"].items():
        if path:
            name = path.rpartition("node_modules/")[2]
            if p.get("link") or p.get("name", name) != name:
                raise SystemExit(f"npm {path}: ссылка или чужое имя ({p.get('name') or p.get('resolved')}), такие записи не принимаются")
            out[path] = (name, p["version"], p.get("resolved", ""), p.get("integrity", ""), bool(p.get("hasInstallScript")))
    return out


def direct(path):
    """Пути прямых зависимостей из корневой записи lock-файла."""
    root = json.loads(path.read_text(encoding="utf-8"))["packages"].get("", {})
    return ["node_modules/" + n for n in sorted({**root.get("dependencies", {}), **root.get("devDependencies", {})})]


def npm_source(name, version, resolved, integrity):
    """Пакет ставится из реестра npm, и хеш в lock-файле тот же, что назвал реестр."""
    if resolved != f"{HOST}{name}/-/{name.rpartition('/')[2]}-{version}.tgz":
        return [f"npm {name} {version}: источник не registry.npmjs.org ({resolved or 'пусто'})"]
    dist = fetch(HOST + urllib.parse.quote(name, safe="@"))["versions"].get(version, {}).get("dist", {})
    return [] if integrity and integrity == dist.get("integrity") else [f"npm {name} {version}: хеш не тот, что в реестре"]


def py_source(path, old, new, cutoff, now=()):
    """В lock-файле только закрепленные версии с хешами; новые хеши известны PyPI, и сами файлы не моложе срока."""
    bad = [f"{path}: посторонняя строка «{line}»" for line in new.splitlines() if not LOCK_LINE.match(line)]
    if len(PIN.findall(new)) != len(blocks(new)):
        bad.append(f"{path}: есть версия без хеша")
    if len(PIN.findall(new)) != len(pins(new)):
        bad.append(f"{path}: пакет записан дважды")
    before = blocks(old)
    for name, block in blocks(new).items():
        version = PIN.match(block).group(2)
        was = before.get(name, "")
        # у сменившейся версии сверяются все хеши: старый от прежней версии ей не подходит
        same = was and PIN.match(was).group(2) == version
        fresh = set(HASH.findall(block)) - set(HASH.findall(was) if same else ())
        if not fresh:
            continue
        files = {f["digests"]["sha256"]: when(f["upload_time_iso_8601"])
                 for f in fetch(f"https://pypi.org/pypi/{name}/json")["releases"].get(version, [])}
        if fresh - set(files):
            bad.append(f"pypi {name} {version}: хеш не тот, что в реестре ({path})")
        # файл могли добавить в давно вышедший выпуск
        if name not in now and any(files[h] > cutoff for h in fresh & set(files)):
            bad.append(f"pypi {name} {version}: файл в выпуске моложе {DAYS} дней ({path})")
    return bad


def pins(text):
    return {n.lower().replace("_", "-"): v for n, v in PIN.findall(text)}


def problems(eco, before, after, times, cutoff, now=()):
    """Почему набор версий брать нельзя. before и after: наборы (имя, версия), times(имя) -> {версия: время}."""
    bad = []
    for name, version in sorted(after - before):
        at = times(name).get(version)
        if at is None:
            bad.append(f"{eco} {name} {version}: выпуск отозван, помечен устаревшим или не найден в реестре")
        elif at > cutoff and name not in now:
            bad.append(f"{eco} {name} {version}: вышла {at:%d.%m.%Y}, моложе {DAYS} дней")
    for name in sorted({n for n, _ in after - before} & {n for n, _ in before}):
        had, has = ({v for n, v in side if n == name} for side in (before, after))
        gone, came = had - has, has - had
        if gone and key(max(came, key=key)) < key(max(gone, key=key)):
            bad.append(f"{eco} {name}: версия понизилась, {max(gone, key=key)} -> {max(came, key=key)}")
    return bad


def base(path):
    """Файл в main. Нового lock-файла там еще нет: пусто, и все его версии и хеши проверяются как впервые взятые."""
    def git(*args):
        return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, text=True).stdout
    return git("show", f"origin/main:{path}") if git("ls-tree", "--name-only", "origin/main", "--", path) else ""


def warm(eco, names):
    """Скачать описания пакетов заранее и разом: по одному двести запросов идут минуты."""
    with ThreadPoolExecutor(12) as pool:
        list(pool.map(lambda n: released(eco, n), sorted(names)))


def run(*cmd, cwd):
    print("$", " ".join(cmd) if len(cmd) < 12 else " ".join(cmd[:10]) + f" ... ({len(cmd)} слов)", flush=True)
    done = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if done.returncode:
        raise SystemExit(done.stdout[-2000:] + done.stderr[-3000:])
    return done.stdout


NPM = ("--package-lock-only", "--ignore-scripts", "--no-audit", "--no-fund")


def update_web(cutoff, now, only=()):
    for d in NPM_DIRS:
        lock = npm_lock((ROOT / d / "package-lock.json").read_text(encoding="utf-8"))
        names = {n for n, *_ in lock.values()}
        if only:
            names &= set(only)
        warm("npm", names)
        # уже стоящие версии моложе срока не трогаем: npm заменил бы их старыми
        young = {n for n, v, *_ in lock.values() if released("npm", n).get(v, cutoff) > cutoff}
        old = sorted(names - young - set(now))
        if old:
            run("npm", "update", *old, *NPM, f"--before={cutoff.isoformat()}", cwd=ROOT / d)
        if names & set(now):
            run("npm", "update", *sorted(names & set(now)), *NPM, cwd=ROOT / d)


def update_major(where, packages, cutoff, now):
    want = []
    for name in packages:
        version = newest(released("npm", name), None if name in now else cutoff)
        if version is None:
            raise SystemExit(f"{name}: нет готовой версии старше {DAYS} дней")
        want.append(f"{name}@^{version}")
    run("npm", "install", *want, *NPM, *(() if now else (f"--before={cutoff.isoformat()}",)), cwd=ROOT / where)


def update_python(cutoff, now, only=()):
    same = ("-c", "requirements.lock")  # общие пакеты той же версии, что на сервере
    for source, target, extra in (("requirements.in", LOCK, ()), ("requirements-test.in", TEST, same), ("requirements-types.in", TYPES, same)):
        locked = pins((ROOT / target).read_text(encoding="utf-8"))
        warm("pypi", locked)
        limits = []
        for name, version in locked.items():
            at = released("pypi", name).get(version)
            if name in now:
                limits += ["--exclude-newer-package", f"{name}={datetime.now(timezone.utc).isoformat()}"]
            elif at and at > cutoff:  # уже стоит: не понижать и не брать новее
                limits += ["--exclude-newer-package", f"{name}={(at + timedelta(hours=1)).isoformat()}"]
        out = Path(target).name
        upgrade = [w for n in only for w in ("--upgrade-package", n)] or ["--upgrade"]
        run("uv", "pip", "compile", "--python-version", "3.14", "--generate-hashes", *extra, source, "-o", out, *upgrade,
            "--exclude-newer", cutoff.isoformat(), *limits,
            "--custom-compile-command", " ".join(("uv pip compile --python-version 3.14 --generate-hashes", *extra, source, "-o", out)),
            cwd=ROOT / "app")
    path = ROOT / ARTICLES
    path.write_text(sync_articles(path.read_text(encoding="utf-8"), (ROOT / LOCK).read_text(encoding="utf-8")), encoding="utf-8")


def blocks(text):
    """{имя: запись целиком вместе с хешами}."""
    return {m.group(1).lower().replace("_", "-"): m.group() for m in re.finditer(r"^([A-Za-z0-9_.-]+)(?:\[[^\]]*\])?==\S+(?: ;[^\\\n]*)?(?: \\\n +--hash=\S+)+", text, re.M)}


def sync_articles(articles, lock):
    """Проверка статей обязана идти на тех же версиях и хешах, что сервер: общие пакеты берем из requirements.lock."""
    source = blocks(lock)
    for name, block in blocks(articles).items():
        if name in source:
            articles = articles.replace(block, source[name])
    return articles


def vulnerable():
    """Известные уязвимости стоящих версий: [(где, пакет, версия, код, в чем исправлено)]."""
    found = {}
    for path in PY_LOCKS:
        for name, version in pins((ROOT / path).read_text(encoding="utf-8")).items():
            for v in fetch(f"https://pypi.org/pypi/{name}/{version}/json").get("vulnerabilities") or []:
                if not v.get("withdrawn"):
                    found[path, name, version, v["id"]] = (path, name, version, v["id"], ", ".join(v["fixed_in"]) or "исправления нет")
    out = list(found.values())
    for d in NPM_DIRS:
        done = subprocess.run(["npm", "audit", "--json", "--package-lock-only"], cwd=ROOT / d, capture_output=True, text=True)
        data = json.loads(done.stdout or "{}")
        if "vulnerabilities" not in data:  # сбой запроса не выдавать за чистый итог
            raise SystemExit(f"npm audit в {d}/ не ответил: {done.stdout[-500:]}{done.stderr[-500:]}")
        out += [(d, n, v["range"], v["severity"], "есть" if v["fixAvailable"] else "исправления нет")
                for n, v in data["vulnerabilities"].items()]
    return out


def report(cutoff):
    rows = []
    for d in NPM_DIRS:
        pkg = json.loads((ROOT / d / "package.json").read_text(encoding="utf-8"))
        lock = npm_lock((ROOT / d / "package-lock.json").read_text(encoding="utf-8"))
        rows += [(d, "npm", n, lock["node_modules/" + n][1]) for n in {**pkg.get("dependencies", {}), **pkg.get("devDependencies", {})}]
    for path in PY_LOCKS[:4]:
        rows += [(path, "pypi", n, v) for n, v in pins((ROOT / path).read_text(encoding="utf-8")).items()]
    print("Где | пакет | стоит | можно сейчас (старше 14 дней) | последняя | вид")
    for where, eco, name, have in rows:
        times = released(eco, name)
        ready, last = newest(times, cutoff), newest(times)
        if last and key(last) > key(have):
            ready = ready if ready and key(ready) > key(have) else "ждет срока"
            kind = "КРУПНАЯ" if last.split(".")[0] != have.split(".")[0] else "обычная"
            print(f"{where} | {name} | {have} | {ready} | {last} | {kind}")
    print("\nИзвестные уязвимости:")
    print("\n".join(" | ".join(v) for v in vulnerable()) or "нет")
    print("\nPlaywright закреплен еще и в .github/workflows/ci.yml: менять вместе с app/requirements-tilda.in.")
    # в конце: сбой зеркала образов не прячет строки выше
    print("\nОснова, крупные ветки (docs/DEPS-UPDATE-RUN.md, раздел 3):")
    node = next(x["version"] for x in fetch("https://nodejs.org/dist/index.json") if x["lts"])
    print(f"node | {(ROOT / '.nvmrc').read_text().strip()} | новейшая долгосрочная {node}")
    print("\n".join(f"{name} | {have} | новейшая {last}" for name, have, last in foundation()))


def check(cutoff, now):
    bad, changes = [], []
    for d in NPM_DIRS:
        if (ROOT / d / "npm-shrinkwrap.json").exists():
            bad.append(f"{d}/npm-shrinkwrap.json: npm ci взял бы версии из него, а не из package-lock.json")
        path = f"{d}/package-lock.json"
        old, new = npm_lock(base(path)), npm_lock((ROOT / path).read_text(encoding="utf-8"))
        a, b = {(n, v) for n, v, *_ in old.values()}, {(n, v) for n, v, *_ in new.values()}
        warm("npm", {n for n, _ in b - a})
        bad += problems("npm", a, b, lambda n: released("npm", n), cutoff, now)
        for entry in sorted({e[:4] for e in new.values()} - {e[:4] for e in old.values()}):
            bad += npm_source(*entry)
        # прямой пакет могли подменить старой копией, которая уже была в глубине дерева; остальным копиям npm вправе
        # сменить место, поэтому у них отказ только на версию, которой в дереве не было
        top = direct(ROOT / path)
        bad += [f"npm {p[13:]}: {'прямая зависимость' if p in top else 'копия'} понизилась, {old[p][1]} -> {new[p][1]} ({path})"
                for p in sorted(old.keys() & new.keys())
                if key(new[p][1]) < key(old[p][1]) and (p in top or new[p][:2] not in a)]
        scripts = {n for n, *_, s in old.values() if s}
        bad += [f"npm {n} {v}: появился скрипт установки, прочитать и назвать в PR (--now {n})" for n, v, *_, s in new.values()
                if s and n not in scripts and n not in now]
        changes += [(path, a, b)]
    for path in PY_LOCKS:
        old, new = base(path), (ROOT / path).read_text(encoding="utf-8")
        a, b = set(pins(old).items()), set(pins(new).items())
        warm("pypi", {n for n, _ in b - a})
        bad += py_source(path, old, new, cutoff, now)
        bad += problems("pypi", a, b, lambda n: released("pypi", n), cutoff, now)
        changes += [(path, a, b)]
    for path, a, b in changes:
        for name in sorted({n for n, _ in a ^ b}):
            print(f"{path} | {name} | {', '.join(sorted(v for n, v in a if n == name)) or 'не было'} -> "
                  f"{', '.join(sorted(v for n, v in b if n == name)) or 'убран'}")
    lock = pins((ROOT / LOCK).read_text(encoding="utf-8"))
    bad += [f"{ARTICLES}: {n} {v} расходится с {LOCK} ({lock[n]})" for n, v in
            pins((ROOT / ARTICLES).read_text(encoding="utf-8")).items() if n in lock and lock[n] != v]
    if bad:
        raise SystemExit("\nНельзя:\n" + "\n".join(bad))
    print("\nПроверка версий пройдена" if any(a != b for _, a, b in changes) else "Версии не менялись")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("action", choices=("report", "web", "python", "major", "check", "images"))
    p.add_argument("names", nargs="*", help="major: web или site, затем пакеты; web и python: только эти пакеты")
    p.add_argument("--now", action="append", default=[], metavar="ИМЯ", help="взять без ожидания 14 дней (исправление уязвимости)")
    o = p.parse_args(argv)
    if o.action == "major" and (len(o.names) < 2 or o.names[0] not in NPM_DIRS):
        p.error("нужно: major web ПАКЕТ...")
    if o.action in ("report", "check", "images") and o.names:
        p.error(f"{o.action} пакетов не принимает")
    cutoff = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(days=DAYS)
    if o.action == "report":
        report(cutoff)
    elif o.action == "images":
        update_images()
    elif o.action == "web":
        update_web(cutoff, o.now, o.names)
    elif o.action == "python":
        update_python(cutoff, o.now, o.names)
    elif o.action == "major":
        update_major(o.names[0], o.names[1:], cutoff, o.now)
    else:
        check(cutoff, o.now)
    return 0


if __name__ == "__main__":
    sys.exit(main())
