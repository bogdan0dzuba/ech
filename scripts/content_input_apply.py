#!/usr/bin/env python3
"""Сторона раннера канала входа в ech-content (PR 829, З6, решение 829, docs/CONTENT-REPO.md, раздел 6а).

Работа `content-input.yml` вызывает два действия над рабочей копией закрытого репозитория содержимого:
  manifest --repo R --out F   что УЖЕ лежит в `content/<slug>/` (имена в FILES): строки
                              `slug<TAB>файл<TAB>признак` для `echo-ctl content-input` (sha256 файла; у plan.tsv значение
                              отметки `# plan_sha=` или `manual`, если отметки нет: файл положил человек)
  apply --repo R --json F     разложить ответ сервера по файлам и закоммитить КАЖДОГО клиента отдельным коммитом (граница
                              клиента, scripts/check_content_range.py): только имена из FILES в `content/<slug>/`, пути и
                              размеры проверяются здесь, а не только на сервере (ответ пришел по каналу, это не доверенный ввод)
  publish --repo R --ech E --base B
                              проверить КАЖДОГО клиента отдельно правилами статей и границей клиента (скрипты текущего main
                              `ech` в E) и запушить в main только прошедших: клиент с блокирующим нарушением (например статья с
                              ценой, которой нет в новом брифе) в пуш не попадает, остальные уходят; после сдвига main (слияние
                              PR треда) проверка идет заново на новой вершине, до трех попыток
Журнал Actions публичный (решение 83): печатаются только счетчики и
фиксированные слова, без имен клиентов, файлов, текстов и сообщений git; любая ошибка это фиксированный текст и код 1.
Только стандартная библиотека; запуск `python3 -I` (каталог скрипта добавляется в путь явно).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_public_content import PUBLIC_CLIENTS  # noqa: E402  публичные клиенты в ech-content не лежат

FILES = ("brief-public.md", "site-pages.tsv", "plan.tsv", "queries-yandex.tsv", "improve-tasks.json", "topic-phrases.txt")  # те же имена и порядок, что app/echo_api/content_input.py
# Запросы Вебмастера коммитятся отдельно и первыми: их отзыв не должен ждать, пока исправят бриф, отклоненный правилами.
# Задания на заголовки тоже отдельно: они не зависят от брифа, а снятое разрешение должно убрать их сразу.
ALONE = ("queries-yandex.tsv", "topic-phrases.txt", "improve-tasks.json")
GROUPS = (*((name,) for name in ALONE), tuple(name for name in FILES if name not in ALONE))
SLUG_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
MARK_PREFIX = "# plan_sha="
MARK_RE = re.compile(r"# plan_sha=([0-9a-f]{64})")
MANUAL = "manual"
MAX_MANIFEST_LINES = 5000
MAX_FILE_BYTES = 1048576
MAX_JSON_BYTES = 8388608
MAX_ITEMS = 5000
COUNT_KEY = re.compile(r"[a-z_]{1,40}")
RULES_TIMEOUT = 840  # одна проверка статей, секунд (как при доставке)
RULES_BUDGET = 1080  # на все проверки запуска; клиенты сверх бюджета ждут следующего запуска
PUSH_ATTEMPTS = 3
AUTHOR = ("Echo AI content-input", "content-input@users.noreply.github.com")


PHRASES = "topic-phrases.txt"
PHRASES_HEAD = "# topic_phrases=1\n"
PHRASES_EMPTY = PHRASES_HEAD + "# withdrawn=1\n"
_PHRASE_WORD = "(?:[а-я]+|api|cms|crm|erp|it|seo|smm)"
PHRASE_RE = re.compile("%s(?:[ -]%s){0,5}" % (_PHRASE_WORD, _PHRASE_WORD))


def phrases_clean(text: str) -> bool:
    """Последний слой перед записью в репозиторий (решение 1853), от кода сервера не зависит: в файле фраз только русские
    слова и короткий список сокращений. Ссылка, домен, почта, телефон, число, ник и табличные данные не проходят."""
    if text == PHRASES_EMPTY:
        return True
    lines = text.removeprefix(PHRASES_HEAD).split("\n")
    return (text.startswith(PHRASES_HEAD) and lines.pop() == "" and 0 < len(lines) <= 100
            and all(PHRASE_RE.fullmatch(x) and len(x) <= 100 for x in lines))


class Refuse(Exception):
    """Отказ с фиксированным текстом: он попадает в публичный журнал, поэтому без имен, путей и значений."""


def _regular(path: Path) -> bool:
    """Обычный файл без ссылок в пути до content/ (ссылка вывела бы запись за пределы клиента)."""
    return path.is_file() and not path.is_symlink()


def build_manifest(repo: Path) -> str:
    content = repo / "content"
    lines = []
    if content.is_dir() and not content.is_symlink():
        for cdir in sorted(content.iterdir()):
            if not SLUG_RE.fullmatch(cdir.name) or not cdir.is_dir():
                continue
            if cdir.is_symlink():
                raise Refuse("каталог клиента это ссылка")
            for name in FILES:
                p = cdir / name
                if p.is_symlink() or (p.exists() and not p.is_file()):
                    raise Refuse("входной файл не обычный (ссылка или каталог)")
                if not p.exists():
                    continue
                data = p.read_bytes()
                token = hashlib.sha256(data).hexdigest()
                if name == "plan.tsv":
                    try:
                        found = [m.group(1) for ln in data.decode("utf-8").split("\n") if (m := MARK_RE.fullmatch(ln))]
                    except UnicodeDecodeError:
                        found = []
                    token = found[0] if len(found) == 1 else MANUAL
                lines.append("%s\t%s\t%s" % (cdir.name, name, token))
    if len(lines) > MAX_MANIFEST_LINES:
        raise Refuse("входных файлов больше предела манифеста")
    return "".join(x + "\n" for x in lines)


def check_response(data, skipped: list | None = None) -> list:
    """Ответ сервера: схема 1, счетчики и элементы строгого вида. Возвращает список (slug, {имя: текст}). Клиент с файлом
    больше предела пропускается (его слаг добавляется в `skipped`, если список передан), а не отвергает весь ответ: один
    большой сайт не должен останавливать канал для всех. Остальные нарушения вида отвергают ответ целиком."""
    if not isinstance(data, dict) or set(data) != {"schema", "items", "counts"} or data["schema"] != 1:
        raise Refuse("ответ сервера не той схемы")
    counts = data["counts"]
    if not isinstance(counts, dict) or not all(
            COUNT_KEY.fullmatch(k) and type(v) is int and 0 <= v < 10**9 for k, v in counts.items()):
        raise Refuse("счетчики ответа неверного вида")
    items = data["items"]
    if not isinstance(items, list) or len(items) > MAX_ITEMS:
        raise Refuse("список клиентов ответа неверного вида")
    out, seen = [], set()
    for item in items:
        if not isinstance(item, dict) or set(item) != {"slug", "files"}:
            raise Refuse("элемент ответа неверного вида")
        slug, files = item["slug"], item["files"]
        if not isinstance(slug, str) or not SLUG_RE.fullmatch(slug) or slug in seen:
            raise Refuse("имя клиента в ответе неверного вида")
        if slug in PUBLIC_CLIENTS:
            raise Refuse("публичный клиент в ответе: его файлы не лежат в закрытом репозитории")
        seen.add(slug)
        if not isinstance(files, dict) or not files or not set(files) <= set(FILES):
            raise Refuse("набор файлов клиента в ответе неверного вида")
        too_big = False
        for name, text in files.items():
            if not isinstance(text, str) or not text or "\x00" in text:
                raise Refuse("содержимое файла в ответе неверного вида")
            if len(text.encode("utf-8")) > MAX_FILE_BYTES:
                too_big = True
            elif name == "plan.tsv" and len([ln for ln in text.split("\n") if MARK_RE.fullmatch(ln)]) != 1:
                raise Refuse("в plan.tsv ответа нет ровно одной отметки плана")
        if too_big:
            if skipped is not None:
                skipped.append(slug)
            continue
        out.append((slug, files))
    return out


def git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True)
    if check and p.returncode != 0:
        raise Refuse("команда git не выполнена")
    return p


def _write(repo: Path, slug: str, name: str, text: str) -> bool:
    """Положить файл атомарно. Возвращает True, если содержимое изменилось."""
    cdir = repo / "content" / slug
    for parent in (repo / "content", cdir):
        if parent.is_symlink():
            raise Refuse("в пути записи ссылка")
    cdir.mkdir(parents=True, exist_ok=True)
    target = cdir / name
    if target.is_symlink() or (target.exists() and not target.is_file()):
        raise Refuse("цель записи не обычный файл")
    data = text.encode("utf-8")
    if target.exists() and target.read_bytes() == data:
        return False
    fd, tmp = tempfile.mkstemp(dir=cdir, prefix=".ci-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(tmp, 0o644)
        os.replace(tmp, target)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return True


def apply(repo: Path, data, without: frozenset = frozenset()) -> dict:
    """Разложить ответ и закоммитить: один клиент на коммит, запросы Вебмастера и задания на заголовки отдельными коммитами (GROUPS). Возвращает счетчики для журнала.
    without: файлы, которых сервер не сможет потом отозвать (прежний echo-ctl не знает имени), их не кладем."""
    skipped: list = []
    items = check_response(data, skipped)
    if git(repo, "status", "--porcelain").stdout.strip():
        raise Refuse("рабочая копия не чистая")
    res = {"commits": 0, "files_written": 0, "files_same": 0, "skipped_size": len(skipped), "phrases_refused": 0}
    for slug, files in items:
        if not phrases_clean(files.get(PHRASES, PHRASES_EMPTY)):
            files = {**files, PHRASES: PHRASES_EMPTY}  # лишнее не уходит, а прежний список тоже забираем
            res["phrases_refused"] += 1
        for group in GROUPS:  # порядок фиксирован: одинаковый ответ дает одинаковые коммиты
            paths = []
            for name in group:
                if name in files and name not in without:
                    if _write(repo, slug, name, files[name]):
                        res["files_written"] += 1
                        paths.append("content/%s/%s" % (slug, name))
                    else:
                        res["files_same"] += 1
            if not paths:
                continue
            git(repo, "add", "--", *paths)
            if git(repo, "diff", "--cached", "--quiet", check=False).returncode == 0:
                continue
            names = ", ".join(sorted(set(files) & set(group)))
            git(repo, *_ident(), "commit", "-q", "-m", "Вход для тредов: %s (%s)" % (slug, names))
            res["commits"] += 1
    return res


def _check_env() -> dict:
    env = dict(os.environ)
    env.pop("GITHUB_STEP_SUMMARY", None)  # скрипты проверок сами пишут туда подробности (имена файлов): журнал публичный
    env.pop("GITHUB_ACTIONS", None)
    return env


def run_rules(ech: Path, repo: Path, before: str) -> bool:
    """Правила статей и граница клиента на новых коммитах после `before` (те же скрипты и пороги, что при доставке,
    content-deliver.yml, Issue 618). True: нарушений нет. False: блокирующее нарушение. Refuse: проверка не завершилась
    (сбой окружения: не пушить ничего и показать красный запуск, а не молча отбросить клиента)."""
    env = _check_env()
    try:
        p = subprocess.run(
            [sys.executable, "-I", str(ech / "scripts" / "check_articles.py"), "--repo", str(repo), "--config",
             str(ech / "content" / "quality.toml"), "--no-date-past", "--base", before],
            capture_output=True, text=True, cwd=ech, env=env, timeout=RULES_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise Refuse("проверка статей не уложилась во время") from None
    m = None
    for line in p.stdout.splitlines():
        m = re.fullmatch(r"Итог: блокирующих (\d+), проверяющему (\d+)", line) or m
    if m is None:
        raise Refuse("проверка статей не завершилась")
    blocking = int(m.group(1))
    if p.returncode != 0 and blocking == 0:
        raise Refuse("проверка статей вернула код без нарушений")
    b = subprocess.run(
        [sys.executable, "-I", str(ech / "scripts" / "check_content_range.py"), "--repo", str(repo), "--base", before,
         "--counts-only"], capture_output=True, text=True, cwd=ech, env=env, timeout=RULES_TIMEOUT)
    if not any(re.fullmatch(r"Граница клиента: коммитов main проверено \d+, нарушений \d+", ln)
               for ln in b.stdout.splitlines()):
        raise Refuse("проверка границы клиента не завершилась")
    return blocking == 0 and b.returncode == 0


def _ident() -> list:
    return ["-c", "user.name=" + AUTHOR[0], "-c", "user.email=" + AUTHOR[1], "-c", "commit.gpgsign=false"]


def _input_paths(repo: Path, commit: str) -> list[str]:
    """Коммит apply это один клиент и одна группа файлов. Сверяем и те входные файлы, которых не было в ответе."""
    raw = git(repo, "diff", "--name-only", "--no-renames", "-z", commit + "^", commit, "--").stdout
    paths = raw.decode("utf-8", "surrogateescape").removesuffix("\0").split("\0")
    parts = paths[0].split("/")
    if len(parts) != 3 or not SLUG_RE.fullmatch(parts[1]):
        raise Refuse("неверный путь в коммите входа")
    for group in GROUPS:
        inputs = [f"content/{parts[1]}/{name}" for name in group]
        if set(paths).issubset(inputs):
            return inputs
    raise Refuse("коммит входа вышел за границу клиента")


def _snapshot(repo: Path, revision: str, paths: list[str]) -> bytes:
    """Имена, режимы и идентификаторы объектов. Отсутствие файла тоже часть снимка."""
    return git(repo, "ls-tree", "-z", revision, "--", *paths).stdout


def publish(repo: Path, ech: Path, base: str, rules=run_rules, clock=time.monotonic) -> dict:
    """Проверить клиентов по одному и запушить прошедших в main. Коммиты запуска (`base..HEAD`, один клиент на коммит)
    переносятся на свежую вершину origin/main по очереди; после каждого проверка правил только на нем: блокирующее
    нарушение (в статье клиента, которую задевает новый бриф, в границе клиента) отбрасывает ЭТОГО клиента, остальные
    уходят. Когда пуш отвергнут (main сдвинулся: слияние PR треда), все повторяется на новой вершине: сочетание нашего
    коммита с чужим тоже проверяется, а не пушится вслепую."""
    commits = git(repo, "rev-list", "--reverse", base + "..HEAD").stdout.decode().split()
    res = {"accepted": 0, "rules_blocked": 0, "conflict": 0, "skipped_time": 0, "attempts": 0, "pushed": 0}
    if not commits:
        return res
    started = clock()
    pending = []
    for commit in commits:
        paths = _input_paths(repo, commit)
        pending.append((commit, paths, _snapshot(repo, base, paths), _snapshot(repo, commit, paths)))
    for attempt in range(1, PUSH_ATTEMPTS + 1):
        res.update(attempts=attempt, accepted=0, rules_blocked=0, conflict=0, skipped_time=0)
        git(repo, "fetch", "-q", "origin", "main")
        git(repo, "checkout", "-q", "--detach", "origin/main")
        for c, paths, original, desired in pending:
            before = git(repo, "rev-parse", "HEAD").stdout.decode().strip()
            # Git может чисто совместить старый план с новым брифом или правки разных строк плана.
            current = _snapshot(repo, before, paths)
            if current == desired:
                continue
            if current != original:
                res["conflict"] += 1
                continue
            if git(repo, *_ident(), "cherry-pick", c, check=False).returncode != 0:
                # пустой результат (те же файлы уже лежат в main) не конфликт: изменений в дереве и индексе нет
                same = (git(repo, "diff", "--quiet", check=False).returncode == 0
                        and git(repo, "diff", "--cached", "--quiet", check=False).returncode == 0)
                git(repo, "cherry-pick", "--abort", check=False)
                git(repo, "reset", "-q", "--hard", before)
                if not same:
                    res["conflict"] += 1
                continue
            if _snapshot(repo, "HEAD", paths) != desired:
                git(repo, "reset", "-q", "--hard", before)
                res["conflict"] += 1
                continue
            if clock() - started > RULES_BUDGET:
                git(repo, "reset", "-q", "--hard", before)
                res["skipped_time"] += 1
                continue
            if rules(ech, repo, before):
                res["accepted"] += 1
            else:
                git(repo, "reset", "-q", "--hard", before)
                res["rules_blocked"] += 1
        if res["accepted"] == 0:
            return res
        if git(repo, "push", "-q", "origin", "HEAD:main", check=False).returncode == 0:
            res["pushed"] = res["accepted"]
            return res
    raise Refuse("не удалось запушить вход за %d попытки: main ech-content часто меняется или у ключа нет права записи"
                 % PUSH_ATTEMPTS)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("manifest")
    m.add_argument("--repo", required=True)
    m.add_argument("--out", required=True)
    a = sub.add_parser("apply")
    a.add_argument("--repo", required=True)
    a.add_argument("--json", required=True)
    a.add_argument("--without", action="append", default=[], choices=FILES, help="файл, который не класть")
    p = sub.add_parser("publish")
    p.add_argument("--repo", required=True)
    p.add_argument("--ech", required=True, help="рабочая копия ech (скрипты правил и content/quality.toml)")
    p.add_argument("--base", required=True, help="вершина main ech-content до apply")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "publish":
            if not re.fullmatch(r"[0-9a-f]{40}", args.base):
                raise Refuse("вершина main задана неверно")
            res = publish(Path(args.repo), Path(args.ech), args.base)
            print("правила на клиентах: принято %d, отклонено правилами (rules_blocked) %d, не наложилось %d, "
                  "отложено по времени %d; пуш: коммитов %d, попыток %d" % (
                      res["accepted"], res["rules_blocked"], res["conflict"], res["skipped_time"], res["pushed"],
                      res["attempts"]))
            return 1 if res["rules_blocked"] else 0
        if args.cmd == "manifest":
            text = build_manifest(Path(args.repo))
            Path(args.out).write_text(text, encoding="utf-8")
            print("манифест: строк %d" % text.count("\n"))
            return 0
        raw = Path(args.json).read_bytes()
        if len(raw) > MAX_JSON_BYTES:
            raise Refuse("ответ сервера больше предела")
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise Refuse("ответ сервера не разбирается как JSON") from None
        res = apply(Path(args.repo), data, frozenset(args.without))
        print("клиентов в ответе: %d; файлов записано: %d; без изменений: %d; коммитов: %d; пропущено по размеру: %d" % (
            len(data["items"]), res["files_written"], res["files_same"], res["commits"], res["skipped_size"]))
        if res["phrases_refused"]:
            print("::warning::файл фраз отклонен последней проверкой, клиентов: %d" % res["phrases_refused"])
        print("счетчики сервера: " + ", ".join("%s=%d" % kv for kv in sorted(data["counts"].items())))
        return 0
    except Refuse as exc:
        print("::error::%s" % exc)
        return 1
    except OSError:
        print("::error::ошибка чтения или записи (подробности не печатаются: журнал публичный)")
        return 1


if __name__ == "__main__":
    sys.exit(main())
