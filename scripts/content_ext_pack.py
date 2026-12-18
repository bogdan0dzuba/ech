#!/usr/bin/env python3
"""Архив статей внешних клиентов из рабочей копии ech-content для доставки на сервер (решение 83, Issue 348).

Запускает workflow content-deliver.yml в публичном репозитории ech, поэтому в stdout и stderr только счетчики: имена
клиентов, файлов и текст статей в журнал Actions не попадают (docs/CONTENT-REPO.md, раздел 3).

Отбор тот же, что у deploy.yml и check_content_tree (ops/echo-ctl): обычные файлы
content/<клиент>/<ГГГГ-ММ>[/channels]/<имя>.md, content/<клиент>/topics/<ГГГГ-ММ-ДД>.json (набор тем) и картинки статей
content/<клиент>/<ГГГГ-ММ>/<основа>.media/<имя>.(webp|jpg|jpeg|png) (Issue 806, docs/ARTICLE-MEDIA.md), без ссылок (ни сам файл, ни каталог на пути), и только клиенты не из
PUBLIC_CLIENTS (scripts/check_public_content.py): публичного клиента импортирует релиз кода. Пределы те же, что проверяет
сервер для ech-content (EXT_MAX_ENTRIES и EXT_MAX_BYTES в ops/echo-ctl): записей (файлы и каталоги, как считает find) не
больше 50000, 1 МБ на файл, сумма размеров файлов не больше 250 МБ, иначе сервер откажет целиком всем клиентам.
Имя сверяется целиком (fullmatch): в Python `$` совпадает и перед последним переводом строки, а сервер такой файл отвергает.
Архив детерминированный: порядок имен, время, владелец и права фиксированы, gzip без времени.

Запуск: python3 -I scripts/content_ext_pack.py КОРЕНЬ_ECH_CONTENT АРХИВ.tgz ВРЕМЯ_КОММИТА
Код 0: архив записан (и без файлов: тогда в нем только пустой каталог content/, а импорт снимает статьи внешних клиентов,
у которых файлов не осталось, Issue #619; печатается «файлов: 0»; занятость предела выше 70% дополнительно печатает
`::warning::` с числами); 1: превышен предел; 2: неверный вызов;
3: неожиданная ошибка (печатается только ее тип, без пути и трассировки).
"""
from __future__ import annotations

import gzip
import io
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
# картинки статьи (Issue 806, этап 3, решение 888): каталог <основа>.media рядом со статьей, имя как NAME_RE в app/echo_api/publishing/media.py;
# сервер принимает их только в снимке ech-content (CT_MEDIA=1 в ops/echo-ctl), релиз кода картинок не несет
MEDIA_RE = re.compile(r"^content/([a-z0-9][a-z0-9-]{0,63})/[0-9]{4}-[0-9]{2}/[A-Za-z0-9._-]{1,150}\.media/[a-z0-9][a-z0-9-]{0,59}\.(?:webp|jpg|jpeg|png)$")
MAX_ENTRIES = 50000          # EXT_MAX_ENTRIES в ops/echo-ctl
MAX_FILE = 1024 * 1024       # check_content_tree: -size +1024k
MAX_TOTAL = 262144000        # EXT_MAX_BYTES в ops/echo-ctl
WARN_PERCENT = 70            # занятость предела, с которой упаковка предупреждает (Issue 893)


def select(root: Path) -> tuple[list[str], int]:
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
            m = FILE_RE.fullmatch(rel) or TOPICS_RE.fullmatch(rel) or MEDIA_RE.fullmatch(rel)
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


def build(root: Path, files: list[str], mtime: int) -> bytes:
    dirs = sorted({"content"} | {"/".join(f.split("/")[:i]) for f in files for i in range(1, f.count("/") + 1)})
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.GNU_FORMAT) as tar:
        for name in sorted(dirs + files):
            ti = tarfile.TarInfo(name)
            ti.mtime, ti.uid, ti.gid, ti.uname, ti.gname = mtime, 0, 0, "", ""
            if name in dirs:
                ti.type, ti.mode = tarfile.DIRTYPE, 0o755
                tar.addfile(ti)
            else:
                data = (root / name).read_bytes()
                ti.size, ti.mode = len(data), 0o644
                tar.addfile(ti, io.BytesIO(data))
    gz = io.BytesIO()
    with gzip.GzipFile(fileobj=gz, mode="wb", mtime=0, filename="") as g:
        g.write(raw.getvalue())
    return gz.getvalue()


def main(argv: list[str]) -> int:
    if len(argv) != 4 or not re.fullmatch(r"[1-9][0-9]{8,10}", argv[3]):
        print("вызов: content_ext_pack.py КОРЕНЬ АРХИВ.tgz ВРЕМЯ_КОММИТА", file=sys.stderr)
        return 2
    root, out, mtime = Path(argv[1]), Path(argv[2]), int(argv[3])
    files, skipped = select(root)
    sizes = [os.lstat(root / f).st_size for f in files]
    dirs = entries(files)
    n, total = len(files) + len(dirs), sum(sizes)   # сервер считает сумму размеров файлов (find -printf %s)
    if n > MAX_ENTRIES or any(s > MAX_FILE for s in sizes) or total > MAX_TOTAL:
        print(f"предел превышен: записей {n} (не больше {MAX_ENTRIES}), больших файлов {sum(s > MAX_FILE for s in sizes)} "
              f"(не больше 1 МБ каждый), байт {total} (не больше {MAX_TOTAL})", file=sys.stderr)
        return 1
    print(f"файлов: {len(files)}, байт: {sum(sizes)}, пропущено .md не по шаблону: {skipped}")
    # Запас предела (Issue 893): с картинками архив растет быстро, а превышение останавливает доставку всем клиентам сразу.
    # Только числа, без имен: журнал публичный. GitHub Actions показывает строку как предупреждение запуска.
    for what, used, limit in (("байт", total, MAX_TOTAL), ("записей", n, MAX_ENTRIES)):
        if used * 100 > limit * WARN_PERCENT:
            print(f"::warning::архив доставки занят больше {WARN_PERCENT}% предела: {what} {used} из {limit} (Issue 893)")
    # и без файлов: пустой снимок тоже полный, по нему импорт снимает статьи клиентов, у которых файлов не осталось (#619)
    out.write_bytes(build(root, files, mtime))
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
