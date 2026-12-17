#!/usr/bin/env python3
"""Сторона раннера канала входа в ech-content (Issue #826, З6, решение 826, docs/CONTENT-REPO.md, раздел 6а).

Работа `content-input.yml` вызывает два действия над рабочей копией закрытого репозитория содержимого:
  manifest --repo R --out F   что УЖЕ лежит в `content/<slug>/` (brief-public.md, site-pages.tsv, plan.tsv): строки
                              `slug<TAB>файл<TAB>признак` для `echo-ctl content-input` (sha256 файла; у plan.tsv значение
                              отметки `# plan_sha=` или `manual`, если отметки нет: файл положил человек)
  apply --repo R --json F     разложить ответ сервера по файлам и закоммитить КАЖДОГО клиента отдельным коммитом (граница
                              клиента, scripts/check_content_range.py): только три имени файла в `content/<slug>/`, пути и
                              размеры проверяются здесь, а не только на сервере (ответ пришел по каналу, это не доверенный ввод)
Пуш и проверки правил статей делает workflow. Журнал Actions публичный (решение 83): печатаются только счетчики и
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
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_public_content import PUBLIC_CLIENTS  # noqa: E402  публичные клиенты в ech-content не лежат

FILES = ("brief-public.md", "site-pages.tsv", "plan.tsv")  # те же имена и порядок, что app/echo_api/content_input.py
SLUG_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
MARK_PREFIX = "# plan_sha="
MARK_RE = re.compile(r"# plan_sha=([0-9a-f]{64})")
MANUAL = "manual"
MAX_MANIFEST_LINES = 5000
MAX_FILE_BYTES = 1048576
MAX_JSON_BYTES = 8388608
MAX_ITEMS = 5000
COUNT_KEY = re.compile(r"[a-z_]{1,40}")
AUTHOR = ("Echo AI content-input", "content-input@users.noreply.github.com")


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


def check_response(data) -> list:
    """Ответ сервера: схема 1, счетчики и элементы строгого вида. Возвращает список (slug, {имя: текст})."""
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
        for name, text in files.items():
            if not isinstance(text, str) or not text or "\x00" in text or len(text.encode("utf-8")) > MAX_FILE_BYTES:
                raise Refuse("содержимое файла в ответе неверного вида")
            if name == "plan.tsv" and len([ln for ln in text.split("\n") if MARK_RE.fullmatch(ln)]) != 1:
                raise Refuse("в plan.tsv ответа нет ровно одной отметки плана")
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


def apply(repo: Path, data) -> dict:
    """Разложить ответ и закоммитить клиентов по одному. Возвращает счетчики для журнала."""
    items = check_response(data)
    if git(repo, "status", "--porcelain").stdout.strip():
        raise Refuse("рабочая копия не чистая")
    res = {"clients_committed": 0, "files_written": 0, "files_same": 0}
    for slug, files in items:
        paths = []
        for name in FILES:  # порядок фиксирован: одинаковый ответ дает одинаковые коммиты
            if name in files:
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
        git(repo, "-c", "user.name=" + AUTHOR[0], "-c", "user.email=" + AUTHOR[1], "-c", "commit.gpgsign=false",
            "commit", "-q", "-m", "Вход для тредов: %s (%s)" % (slug, ", ".join(sorted(files))))
        res["clients_committed"] += 1
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("manifest")
    m.add_argument("--repo", required=True)
    m.add_argument("--out", required=True)
    a = sub.add_parser("apply")
    a.add_argument("--repo", required=True)
    a.add_argument("--json", required=True)
    args = ap.parse_args(argv)
    try:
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
        res = apply(Path(args.repo), data)
        print("клиентов в ответе: %d; файлов записано: %d; без изменений: %d; коммитов: %d" % (
            len(data["items"]), res["files_written"], res["files_same"], res["clients_committed"]))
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
