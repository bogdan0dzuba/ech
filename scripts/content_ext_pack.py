#!/usr/bin/env python3
"""Архив статей внешних клиентов из рабочей копии ech-content для доставки на сервер (решение 83, Issue 348).

Запускает workflow content-deliver.yml в публичном репозитории ech, поэтому в stdout и stderr только счетчики: имена
клиентов, файлов и текст статей в журнал Actions не попадают (docs/CONTENT-REPO.md, раздел 3).

Отбор тот же, что у deploy.yml и check_content_tree (ops/echo-ctl): обычные файлы
content/<клиент>/<ГГГГ-ММ>[/channels]/<имя>.md, content/<клиент>/topics/<ГГГГ-ММ-ДД>.json (набор тем), content/<клиент>/improve/<ГГГГ-ММ-ДД>[-n].json (новые заголовки
вышедших страниц, docs/PAGE-IMPROVE.md; только с флагом --improve: прежний echo-ctl отверг бы весь снимок) и картинки статей
content/<клиент>/<ГГГГ-ММ>/<основа>.media/<имя>.(webp|jpg|jpeg|png) (Issue 806, docs/ARTICLE-MEDIA.md), без ссылок (ни сам файл, ни каталог на пути), и только клиенты не из
PUBLIC_CLIENTS (scripts/check_public_content.py): публичного клиента импортирует релиз кода. Пределы те же, что проверяет
сервер для ech-content (EXT_MAX_ENTRIES и EXT_MAX_BYTES в ops/echo-ctl): записей (файлы и каталоги, как считает find) не
больше 50000, 1 МБ на файл, сумма размеров файлов не больше 2 ГБ, иначе сервер откажет целиком всем клиентам.
Снимок всегда полный, а едет только новое (Issue 893): файл, который на сервере уже лежит по тому же пути с тем же sha256 (список
СПИСОК от ext-remote.sh have), в архив не кладется, его путь идет в reuse.list, и сервер берет его из прошлого каталога. Рядом
manifest.sha256: хэш каждого файла снимка, по нему сервер сверяет собранный каталог целиком. Путь входит в сравнение, поэтому файл
одного клиента никогда не подставляется другому.
Имя сверяется целиком (fullmatch): в Python `$` совпадает и перед последним переводом строки, а сервер такой файл отвергает.
Архив детерминированный: порядок имен, время, владелец и права фиксированы, gzip без времени.

Спрос в наборах тем (#769, W2): число ставит упаковка из снимка Вордстата того же коммита, автор набора его не пишет.
Чужой `demand` стирается всегда, свой ставится с флагом --demand (сервер уже умеет его принять) и только клиентам из
wordstat-clients.txt.

Запуск: python3 -I scripts/content_ext_pack.py КОРЕНЬ_ECH_CONTENT АРХИВ.tgz ВРЕМЯ_КОММИТА [СПИСОК] [--demand] [--improve]
Код 0: архив записан (и без файлов: тогда в нем только пустой каталог content/, а импорт снимает статьи внешних клиентов,
у которых файлов не осталось, Issue #619; печатается «файлов: 0»; занятость предела выше 70% дополнительно печатает
`::warning::` с числами); 1: превышен предел; 2: неверный вызов;
3: неожиданная ошибка (печатается только ее тип, без пути и трассировки).
"""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import re
import stat
import sys
import tarfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_public_content import PUBLIC_CLIENTS  # noqa: E402  один список публичных клиентов на весь репозиторий

FILE_RE = re.compile(r"^content/([a-z0-9][a-z0-9-]{0,63})/[0-9]{4}-[0-9]{2}(/channels)?/[A-Za-z0-9._-]{1,150}\.md$")
# наборы тем (З5, docs/CONTENT-REPO.md, раздел 4, пункт 7): content/<клиент>/topics/<ГГГГ-ММ-ДД>.json, их загружает echo-ctl content-import-ext
TOPICS_RE = re.compile(r"^content/([a-z0-9][a-z0-9-]{0,63})/topics/[0-9]{4}-[0-9]{2}-[0-9]{2}\.json$")
# ответы на задания improve-tasks.json (docs/PAGE-IMPROVE.md, раздел 3): их принимает page_improve.accept
IMPROVE_RE = re.compile(r"^content/([a-z0-9][a-z0-9-]{0,63})/improve/[0-9]{4}-[0-9]{2}-[0-9]{2}(-[1-9][0-9]?)?\.json$")
# картинки статьи (Issue 806, этап 3, решение 888): каталог <основа>.media рядом со статьей, имя как NAME_RE в app/echo_api/publishing/media.py;
# сервер принимает их только в снимке ech-content (CT_MEDIA=1 в ops/echo-ctl), релиз кода картинок не несет
MEDIA_RE = re.compile(r"^content/([a-z0-9][a-z0-9-]{0,63})/[0-9]{4}-[0-9]{2}/[A-Za-z0-9._-]{1,150}\.media/[a-z0-9][a-z0-9-]{0,59}\.(?:webp|jpg|jpeg|png)$")
MAX_ENTRIES = 50000          # EXT_MAX_ENTRIES в ops/echo-ctl
MAX_FILE = 1024 * 1024       # check_content_tree: -size +1024k
MAX_TOPICS_FILE = 512 * 1024  # больше сервер не разбирает (topic_sets.MAX_FILE): уходит как есть, откажет он одному клиенту
MAX_TOTAL = 2147483648       # EXT_MAX_BYTES в ops/echo-ctl
WARN_PERCENT = 70            # занятость предела, с которой упаковка предупреждает (Issue 893)


def select(root: Path, improve: bool = False) -> tuple[list[str], int]:
    """Пути файлов для архива (относительно корня, через /), по порядку имен, и число пропущенных .md внешних клиентов
    (имя не по шаблону). Ссылки не идут: os.walk не заходит в каталоги-ссылки, а файл проверяется lstat."""
    out, skipped = [], 0
    base = root / "content"
    if not base.is_dir() or base.is_symlink():
        return out, skipped
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = [d for d in dirnames if not os.path.islink(os.path.join(dirpath, d))]
        for name in filenames:
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            m = FILE_RE.fullmatch(rel) or TOPICS_RE.fullmatch(rel) or MEDIA_RE.fullmatch(rel) \
                or (improve and IMPROVE_RE.fullmatch(rel))
            if m and m.group(1) in PUBLIC_CLIENTS:
                continue
            if not m:
                parts = rel.split("/")
                if ".md" in parts[-1] and len(parts) >= 4 and parts[1] not in PUBLIC_CLIENTS:
                    skipped += 1  # файл в каталоге месяца, но имя сервер не примет: видно в журнале числом (бриф и цены не в счет)
                continue
            if not stat.S_ISREG(os.lstat(full).st_mode):
                continue
            out.append(rel)
    return sorted(out), skipped


def entries(files: list[str]) -> list[str]:
    """Каталоги внутри content/, которые увидит сервер (find -mindepth 1 под content)."""
    return sorted({"/".join(f.split("/")[:i]) for f in files for i in range(2, f.count("/") + 1)})


def measured_slugs(root: Path) -> set[str]:
    import wordstat_keys as wk
    try:
        return set(wk.allowed(root, served_only=False))
    except (wk.Refuse, OSError, ValueError):
        return set()  # список с ошибкой: чисел нет ни у кого, доставка статей идет


def topic_set_bytes(root: Path, rel: str, slugs: set[str]) -> tuple[bytes, int, int]:
    """(содержимое набора тем для архива, тем с числом, всего тем). Неразборный набор уходит как есть: откажет сервер."""
    raw = (root / rel).read_bytes()
    try:
        body = json.loads(raw.decode("utf-8"))
        topics = body["topics"]
        queries = [t["query"] for t in topics]
        if not all(isinstance(q, str) for q in queries):
            raise TypeError
    except (ValueError, KeyError, TypeError, RecursionError):
        return raw, 0, 0
    written = any("demand" in t for t in topics)
    plain = {**body, "topics": [{k: v for k, v in t.items() if k != "demand"} for t in topics]}
    slug = rel.split("/")[1]
    found: list = [None] * len(topics)
    if slug in slugs:
        found = _demands(root / "content" / slug, queries, plain)
    if not written and not any(found):
        return raw, 0, len(topics)
    body = {**plain, "topics": [{**t, "demand": d} if d else t for t, d in zip(plain["topics"], found)]}
    # ignore: непарный служебный знак сервер и так вычищает, а упаковка всех клиентов из-за него не падает
    data = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "ignore")
    return data, sum(d is not None for d in found), len(topics)


def _demands(cdir: Path, queries: list, plain: dict) -> list:
    """Числа из снимка, если набор с ними примет та же проверка, что на сервере: из-за спроса набор не отвергается."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
    import wordstat_keys as wk
    from echo_api import strategy as st
    found = [None] * len(queries)
    try:
        found = wk.demands(cdir, queries)
        st.validate_topic_set({**plain, "topics": [{**t, "demand": d} for t, d in zip(plain["topics"], found)]}, measured=True)
    except (ValueError, OSError):  # TopicSetError это ValueError: битая шапка снимка, набор больше предела и прочее
        return [None] * len(queries)
    return found


def server_files(path: Path) -> dict[str, str]:
    """Что уже лежит на сервере: путь -> sha256 (вывод ext-remote.sh have). Строка другого вида или путь не по шаблону не
    учитываются: такой файл просто поедет заново."""
    out = {}
    for line in path.read_text(encoding="utf-8", errors="replace").split("\n"):
        m = re.fullmatch(r"([0-9a-f]{64})  (content/.+)", line)
        if m and any(p.fullmatch(m.group(2)) for p in (FILE_RE, TOPICS_RE, MEDIA_RE, IMPROVE_RE)):
            out[m.group(2)] = m.group(1)
    return out


def build(root: Path, files: list[str], mtime: int, out: Path, have: dict[str, str],
          replaced: dict[str, bytes] | None = None) -> tuple[int, int]:
    """Пишет архив на диск потоком (снимок может быть больше памяти раннера). Возвращает число и размер вложенных файлов.
    replaced: содержимое, которое едет вместо файла (наборы тем с числом спроса); хэши считаются по нему."""
    replaced = replaced or {}
    dirs = sorted({"content"} | {"/".join(f.split("/")[:i]) for f in files for i in range(1, f.count("/") + 1)})
    def content(f: str) -> bytes:
        return replaced[f] if f in replaced else (root / f).read_bytes()
    hashes = {f: hashlib.sha256(content(f)).hexdigest() for f in files}
    reuse = {f for f in files if have.get(f) == hashes[f]}
    lists = {"manifest.sha256": "".join(f"{hashes[f]}  {f}\n" for f in files),
             "reuse.list": "".join(f"{f}\n" for f in files if f in reuse)}
    sent = size = 0
    with (open(out, "wb") as fh, gzip.GzipFile(fileobj=fh, mode="wb", mtime=0, filename="", compresslevel=6) as gz,
          tarfile.open(fileobj=gz, mode="w|", format=tarfile.GNU_FORMAT) as tar):
        for name in dirs + [f for f in files if f not in reuse] + sorted(lists):
            ti = tarfile.TarInfo(name)
            ti.mtime, ti.uid, ti.gid, ti.uname, ti.gname = mtime, 0, 0, "", ""
            if name in lists:
                data = lists[name].encode()
            elif name in hashes:
                data = content(name)
                sent, size = sent + 1, size + len(data)
            else:
                ti.type, ti.mode = tarfile.DIRTYPE, 0o755
                tar.addfile(ti)
                continue
            ti.size, ti.mode = len(data), 0o644
            tar.addfile(ti, io.BytesIO(data))
    return sent, size


def main(argv: list[str]) -> int:
    flags = {a for a in argv if a in ("--demand", "--improve")}
    demand = "--demand" in flags
    argv = [a for a in argv if a not in flags]
    if len(argv) not in (4, 5) or not re.fullmatch(r"[1-9][0-9]{8,10}", argv[3]):
        print("вызов: content_ext_pack.py КОРЕНЬ АРХИВ.tgz ВРЕМЯ_КОММИТА [СПИСОК] [--demand] [--improve]", file=sys.stderr)
        return 2
    root, out, mtime = Path(argv[1]), Path(argv[2]), int(argv[3])
    files, skipped = select(root, "--improve" in flags)
    slugs = measured_slugs(root) if demand else set()
    replaced, with_number, topics = {}, 0, 0
    for f in files:
        if TOPICS_RE.fullmatch(f) and os.lstat(root / f).st_size <= MAX_TOPICS_FILE:
            replaced[f], n, total = topic_set_bytes(root, f, slugs)
            with_number, topics = with_number + n, topics + total
    sizes = [len(replaced[f]) if f in replaced else os.lstat(root / f).st_size for f in files]
    dirs = entries(files)
    n, total = len(files) + len(dirs), sum(sizes)   # сервер считает сумму размеров файлов (find -printf %s)
    if n > MAX_ENTRIES or any(s > MAX_FILE for s in sizes) or total > MAX_TOTAL:
        print(f"предел превышен: записей {n} (не больше {MAX_ENTRIES}), больших файлов {sum(s > MAX_FILE for s in sizes)} "
              f"(не больше 1 МБ каждый), байт {total} (не больше {MAX_TOTAL})", file=sys.stderr)
        return 1
    print(f"файлов: {len(files)}, байт: {sum(sizes)}, пропущено .md не по шаблону: {skipped}")
    if demand:
        print(f"наборы тем: тем с числом спроса {with_number} из {topics}")
    # Запас предела (Issue 893): с картинками снимок растет быстро, а превышение останавливает доставку всем клиентам сразу.
    # Только числа, без имен: журнал публичный. GitHub Actions показывает строку как предупреждение запуска.
    for what, used, limit in (("байт", total, MAX_TOTAL), ("записей", n, MAX_ENTRIES)):
        if used * 100 > limit * WARN_PERCENT:
            print(f"::warning::снимок доставки занял больше {WARN_PERCENT}% предела: {what} {used} из {limit} (Issue 893)")
    # и без файлов: пустой снимок тоже полный, по нему импорт снимает статьи клиентов, у которых файлов не осталось (#619)
    sent, size = build(root, files, mtime, out, server_files(Path(argv[4])) if len(argv) == 5 else {}, replaced)
    print(f"в архиве файлов: {sent}, байт: {size}; уже на сервере: {len(files) - sent}")
    return 0


def safe_main(argv: list[str]) -> int:
    """Любая неожиданная ошибка (чтение, кодировка имени) печатается без пути и трассировки: в них имя клиента."""
    try:
        return main(argv)
    except Exception as e:  # noqa: BLE001
        print(f"упаковка не удалась: {type(e).__name__}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(safe_main(sys.argv))
