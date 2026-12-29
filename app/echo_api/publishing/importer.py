"""Импорт статей из content/<клиент>/<ГГГГ-ММ>/NN-slug.md в базу (Issue #226, решения 33, 35, 42, 64, 65).

Читает файлы main, разбирает front matter теми же правилами, что site/lib/blog.mjs и scripts/check_articles.py,
превращает их в `ImportedArticle` и отдает `content.import_article` (правила хеша, согласования и начатой публикации
живут там и не дублируются). Качество текста (карточка, цены, дубли) проверяет CI статей, здесь только структура,
нужная для импорта. Сеть и модели не используются.

- Файл, который не менялся с прошлого импорта, не разбирается заново (Issue #634): `unchanged.settled` отвечает за весь
  каталог клиента сразу, а сомнительные файлы идут полным путем ниже.
- Тяжелое тело (Issue #1706, пределы в md_weight.py) отклоняется `error body_too_heavy` до разбора markdown; прежняя версия
  статьи в базе не меняется.

- Хеш статьи и варианта: sha256 файла целиком (решение 64: правка описания или даты тоже новая версия для согласования).
- Дата публикации (`date` из front matter, уже обязательна в CI) становится `article.publish_after`: начало этого дня
  по Москве. Публикатор берет согласованную статью, когда дата наступила (`publish_after <= now`) и предел позволяет.
- `status: draft` не импортируется. Если такая статья уже в базе и публикация не начата, согласование снимается
  (`content.withdraw_article`): в main этой версии больше нет. Начатая публикация не трогается (отказ, решает человек).
  Статья при этом получает признак `withdrawn_at`: согласовать и опубликовать ее нельзя, даже если хеш прежний; признак
  снимает только следующий импорт ее файла без `status: draft` (в том числе с теми же байтами, итог `readmitted`),
  согласование после него нужно новое (решение 84). Возврат тоже требует текущей версии брифа (`brief_stale`, ниже).
- Удаленный или переименованный файл (Issue #619, аудит A12-01). Импорт всего каталога клиента (`import_tree` с путем
  `content/<клиент>`, его же зовет `import_release`) сверяет статьи клиента в базе (`source = import`) с файлами
  снимка: статья, slug которой нет ни в одном файле статьи клиента, снимается так же, как `status: draft`
  (`withdraw_article`, итог `withdrawn file_removed`, событие `article_withdrawn` с причиной
  `file_removed_from_main`); с начатой и не завершенной публикацией отказ `refused file_removed_article_<статус>` (код
  выхода 3, решает человек); вышедшая остается вышедшей, но первый раз дает отказ `refused
  file_removed_article_published` (код 3, событие в журнале, согласование не начатых вариантов снято), дальше молча
  (`content._file_removed_published`), пока файл не вернут: после возврата удаление или переименование снова дает код 3
  (`content.files_returned`, Issue #707). Файл тех же байтов под новым slug при начатой или вышедшей статье с этими
  байтами новой статьей не становится (`refused same_text_started`). Переименование (новый slug) поэтому дает новую
  статью на согласование (отклоненный или возвращенный на правки текст система не примет и под новым именем,
  решение 1277), а прежняя, если еще не вышла, снимается: второй публикации нет (кроме принятого риска
  повторного переименования вышедшей, решение 84, Issue #707). Уже снятая статья без
  согласования отчет не засоряет. Сверка только при импорте всего каталога клиента: месяц или один файл не полный
  снимок. Если slug хотя бы одного файла клиента не прочитан (файл и так ошибка), сверка пропускается целиком
  (`skipped file_removed_check`): статью нечитаемого файла снимать нельзя. Клиент без каталога в снимке (удалили
  последний файл: пустых каталогов в снимке нет) сверяется с пустым набором, если `import_release` знает источник
  снимка (`source`, у CLI переменная ECHO_IMPORT_SOURCE от echo-ctl): `release` проверяет только публичных клиентов,
  `ext` только остальных (решение 83). Снятие идет ДО разбора файлов (отчет о нем после файлов): потолок месяца
  (решение 826) считает неснятые статьи, и новая статья на месте убранной (замена темы, переименование) видит
  освободившееся место в том же импорте; проба (`dry_run`) учитывает его поправкой. Тему снимать статусом draft, а не
  удалением файла (docs/CONTENT-QUALITY.md, раздел 6).
- Привязка к клиенту (аудит A12-04, Issue #618): `brief_sha` статьи (не черновика) обязан быть началом sha256 одной из
  выгрузок брифа этого клиента в журнале `brief_export`; пусто, не hex или чужой бриф: `error brief_sha_missing`,
  `brief_sha_format`, `brief_mismatch`, файл не импортируется (статья по брифу клиента А в каталоге клиента Б).
  Если бриф есть в базе, новая статья, правка и возврат снятой требуют текущей одобренной и выгруженной версии брифа,
  иначе `refused brief_stale` (код 3; каналы после причины уже начаты и не менялись). Версия, после которой в бриф только
  добавили каналы, тоже текущая (docs/CONTENT-REPO.md, раздел 2). Файл в main тот же, что в базе:
  `skipped brief_stale_unchanged`, согласование и очередь сохраняются; посты для каналов к ней принимаются. Файл другой:
  новый текст не принимается, а
  прежняя версия с не начатой публикацией снимается (как черновик), у начатой останавливается автослияние.
- Цены (Issue #388, prices.py): статья, в тексте которой названы цены, запоминает цены брифа при приеме. Сменились цены,
  а файл прежний и публикация не начата: `refused price_changed` (код 3), согласование снято, статья ждет новой версии.
  В этот же момент без импорта ее останавливает публикатор. Остальные правки брифа принятую статью не трогают.
- Потолок статей месяца (З4 docs/CLIENT-PIPELINE.md): новая статья (не черновик), которой нет в базе или которая снята,
  принимается, только если в ее месяце (`date`, по Москве) у клиента еще меньше статей, чем `service_package.month_cap`
  (единственный источник потолка: исключение с причиной, иначе тариф, решения 827 и 134). Сверх потолка файл не импортируется, отчет
  `capped month_cap_exceeded <ГГГГ-ММ> <число>/<потолок> <источник>` (`override`, `package` или `legacy`: перенесенное
  миграцией 0077 число; тариф берется действующий на дату статьи или уже начавшийся; свой статус: в итоге `capped 1` не путается с
  `refused 1`, статьей уже в публикации), код выхода 3; файл остается в main и принимается
  при следующем импорте, когда потолок вырос или место освободилось. Уже принятая статья своего месяца потолком не
  отклоняется (правка текста, согласование); перенос ее даты в заполненный месяц это новая статья месяца, а прежняя версия при этом снимается
  (как черновик). Месяц раньше текущего для новой или перенесенной статьи отклоняется `capped month_cap_past_month`. Потолка нет
  (`None`: ни исключения, ни начавшегося тарифа) значит нет и ограничения.
- После срока оплаченного пакета строгий режим допускает новые статьи только на свободный остаток за вычетом очереди.
  Превышение дает capped delivery_limit. Правка занятого места не занимает новое.
- Файлы только своего клиента: путь обязан лежать в `content/<имя>`, имя совпадает со slug клиента в базе; ссылки
  (файл, `channels`, месяц, каталог клиента) не допускаются. Одинаковый slug у двух файлов клиента: ошибка у обоих.
- Файл с управляющими символами и скрытыми разделителями строк (NEL, VT, FF, U+2028, U+2029) не принимается; строки
  front matter делятся только по `\\r?\\n`, как в blog.mjs.
- Происхождение: `check_provenance` (чистая рабочая копия, HEAD равен коммиту импорта, это вершина main).
"""
import hashlib
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import func, select

from echo_api import service_hold, service_package, work_access
from echo_api.models import Article, BriefExport, Client

from . import covers, prices
from . import media as article_media
from .base import CHANNEL_RE, MAX_SLUG, SLUG_RE
from .content import (
    GIT_SHA_RE,
    ContentError,
    ImportedArticle,
    ImportedMedia,
    ImportedVariant,
    ImportResult,
    file_sha,
    files_returned,
    import_article,
    lock_client,
    note_prices,
    out_of_reach,
    withdraw_article,
)
from .marker import ARTICLE_URL_MARK
from .md_weight import too_heavy
from .mdrender import render_markdown

MAX_FILE = 1_000_000
MAX_SEGMENT = 60  # столбец article.segment; тот же предел в check_articles
HOLD_REASON = "service_hold"  # код отчета при остановке клиента (#627): без текста статьи; код выхода не меняет
# как scripts/check_articles.py: управляющие и скрытые разделители строк (Python splitlines режет по ним, GitHub и blog.mjs нет)
BAD_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u2028\u2029]|\r(?!\n)")  # одиночный CR blog.mjs не принимает
MOSCOW = timezone(timedelta(hours=3))
MONTH_RE = re.compile(r"^\d{4}-\d{2}$")
POST_FORMATS = ("oshibka", "chek", "vopros", "vybor", "primer")  # как check_articles.POST_FORMATS (тест сверяет)
_FRONT = re.compile(r"^﻿?---\r?\n(.*?)\r?\n---\r?\n?(.*)$", re.S)
_KEY = re.compile(r"^([a-z_]+):\s*(.*)$")
_H1 = re.compile(r"^#\s", re.M)


class ImportFileError(ValueError):
    """Файл нельзя импортировать: причина короткая, без текста статьи."""


@dataclass(frozen=True)
class ParsedArticle:
    path: Path
    slug: str
    stem: str
    title: str
    description: str
    date: date
    status: str
    channels: tuple[str, ...]
    brief_sha: str
    content_sha256: str
    html: str
    variants: tuple[ImportedVariant, ...] = field(default_factory=tuple)
    body_md: str = ""
    media: tuple[ImportedMedia, ...] = field(default_factory=tuple)
    ymyl: str = ""
    segment: str = ""

    @property
    def publish_after(self) -> datetime:
        return datetime(self.date.year, self.date.month, self.date.day, tzinfo=MOSCOW).astimezone(UTC)


def parse_front_matter(text: str) -> tuple[dict, str]:
    """Строки «ключ: значение», значение может быть в кавычках (как в blog.mjs)."""
    m = _FRONT.match(text)
    if not m:
        raise ImportFileError("нет front matter")
    meta = {}
    for line in re.split(r"\r?\n", m.group(1)):
        if not line.strip() or line.strip().startswith("#"):
            continue
        kv = _KEY.match(line)
        if not kv:
            raise ImportFileError("не разобрана строка front matter")
        v = kv.group(2).strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        meta[kv.group(1)] = v
    return meta, m.group(2)


def assert_inside(path: Path, client_root: Path) -> None:
    """Путь лежит внутри каталога клиента, и ни один компонент от каталога клиента до файла не ссылка."""
    try:
        rel = path.relative_to(client_root)
    except ValueError:
        raise ImportFileError("файл вне каталога клиента") from None
    cur = client_root
    for part in ("",) + rel.parts:
        cur = cur / part if part else cur
        if cur.is_symlink():
            raise ImportFileError("ссылка в пути файла")
    if ".." in rel.parts:
        raise ImportFileError("файл вне каталога клиента")


def _read(path: Path, client_root: Path) -> tuple[bytes, str]:
    assert_inside(path, client_root)
    if not path.is_file():
        raise ImportFileError("не обычный файл")
    raw = path.read_bytes()
    if len(raw) > MAX_FILE:
        raise ImportFileError("файл больше 1 МБ")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ImportFileError("файл не в UTF-8") from None
    if BAD_CHARS.search(text):
        raise ImportFileError("в файле управляющие символы или скрытые разделители строк")
    return raw, text


def _valid_date(value: str) -> date:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value or ""):
        raise ImportFileError("date: нужна дата ГГГГ-ММ-ДД")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ImportFileError("date: несуществующая дата") from None


def parse_variant(path: Path, client_root: Path, article_stem: str, channel: str) -> ImportedVariant:
    raw, text = _read(path, client_root)
    meta, body = parse_front_matter(text)
    if meta.get("article") != article_stem or meta.get("channel") != channel:
        raise ImportFileError("вариант %s: article и channel не совпадают с именем файла" % channel)
    body = body.strip()
    if body.count(ARTICLE_URL_MARK) != 1:
        raise ImportFileError("вариант %s: нужна ровно одна метка {{article_url}}" % channel)
    kind = meta.get("format", "").strip()
    try:
        cover = covers.read(meta)
    except covers.CoverError as e:  # предмета еще нет в этом релизе: пост дороже картинки, следующий релиз ее допишет
        print("импорт: %s: пост без обложки: %s" % (path.name, e), file=sys.stderr)
        cover = None
    return ImportedVariant(channel=channel, body=body, content_sha256=hashlib.sha256(raw).hexdigest(),
                           format=kind if kind in POST_FORMATS else None, cover=cover)


def parse_article(path: Path, client_root: Path) -> ParsedArticle:
    raw, text = _read(path, client_root)
    meta, body = parse_front_matter(text)
    stem = path.stem
    slug = meta.get("slug") or re.sub(r"^\d+-", "", stem)
    if not SLUG_RE.match(slug) or len(slug) > MAX_SLUG:
        raise ImportFileError("slug: латиница в нижнем регистре, цифры и дефисы")
    title = meta.get("title", "").strip()
    if not title or len(title) > 300:
        raise ImportFileError("title: пусто или длиннее 300 знаков")
    description = meta.get("description", "").strip()
    if not description or len(description) > 300:
        raise ImportFileError("description: пусто или длиннее 300 знаков")
    if re.search(r"[<>]", title + description):  # заголовок уходит площадке как есть: разметка в нем это XSS
        raise ImportFileError("title и description без знаков < и >")
    segment = meta.get("segment", "").strip()
    if len(segment) > MAX_SEGMENT or re.search(r"[<>]", segment):  # уходит площадке подписью страницы
        raise ImportFileError("segment: отрасль до %d знаков без < и >" % MAX_SEGMENT)
    day = _valid_date(meta.get("date", ""))
    status = meta.get("status", "")
    if status not in ("published", "draft"):
        raise ImportFileError("status: published или draft")
    if _H1.search(body):
        raise ImportFileError("в тексте не должно быть заголовка первого уровня")
    if not body.strip():
        raise ImportFileError("пустой текст")
    if too_heavy(body):  # до любого разбора markdown: и ссылок на картинки, и HTML (Issue #1706)
        raise ImportFileError("body_too_heavy: в тексте слишком много разметки, ссылок или строк, разбор занял бы сервер надолго")
    channels = tuple(c.strip().lower() for c in meta.get("channels", "site").split(",") if c.strip()) or ("site",)
    if channels[0] != "site" or len(set(channels)) != len(channels) or any(not CHANNEL_RE.match(c) for c in channels):
        raise ImportFileError("channels: коды без повторов, site первым")
    files, media_rows = _read_media(path, client_root, stem, meta, body)
    html = render_markdown(body, stem=stem, media={m.name: (m.width, m.height) for m in files.values()})
    variants = []
    if status == "published":  # у черновика варианты не читаем
        extra = path.parent / "channels"
        assert_inside(extra, client_root)
        wanted = set(channels) - {"site"}
        found = {p.name[len(stem) + 1:-3] for p in extra.glob(stem + ".*.md")} if extra.is_dir() else set()
        # лишний файл не ошибка: пост дописывают к принятой статье, а строка channels сменила бы ее хеш и сняла согласование
        if wanted - found:
            raise ImportFileError("варианты каналов не совпадают с полем channels")
        variants = [parse_variant(extra / ("%s.%s.md" % (stem, ch)), client_root, stem, ch) for ch in sorted(found)]
    return ParsedArticle(path=path, slug=slug, stem=stem, title=title, description=description, date=day,
                         status=status, channels=channels, brief_sha=meta.get("brief_sha", "").strip()[:64],
                         content_sha256=article_media.content_sha256(hashlib.sha256(raw).hexdigest(), files), html=html,
                         variants=tuple(variants), body_md=body, media=media_rows,
                         ymyl=meta.get("ymyl", "").strip()[:16], segment=segment)


def _read_media(path: Path, client_root: Path, stem: str, meta: dict, body: str):
    """Картинки статьи (Issue #806): (файлы каталога `<stem>.media` по имени, строки для базы). Нет каталога и нет ссылок на
    картинки в тексте и обложке: пусто. Любое нарушение контракта это ImportFileError с короткой причиной."""
    media_dir = path.parent / article_media.media_dir_name(stem)
    assert_inside(media_dir, client_root)
    try:
        files = article_media.load_dir(media_dir)
        used = article_media.uses(stem, meta, body, files)
    except article_media.MediaError as e:
        raise ImportFileError("%s: %s" % (e.code, e)) from None
    rows = tuple(ImportedMedia(name=u.name, role=u.role, alt=u.alt, mime=files[u.name].mime, width=files[u.name].width,
                               height=files[u.name].height, size=files[u.name].size, sha256=files[u.name].sha256,
                               data=files[u.name].data) for u in used)
    return files, rows


# ---------- поиск файлов и запуск ----------

def article_files(root: Path) -> list[Path]:
    """Файл статьи, каталог месяца (`ГГГГ-ММ`) или каталог клиента (все месяцы). Варианты и бриф не берутся."""
    if root.is_symlink() or not root.exists():
        raise ImportFileError("путь не найден")
    if root.is_file():
        return [root]
    months = [root] if MONTH_RE.match(root.name) else sorted(d for d in root.iterdir() if d.is_dir()
                                                              and not d.is_symlink() and MONTH_RE.match(d.name))
    return [p for m in months for p in sorted(m.glob("*.md")) if p.is_file() or p.is_symlink()]  # ссылка попадет в отчет ошибкой


def client_root_of(path: Path) -> Path:
    """`content/<имя>` для пути вида .../content/<имя>/...; без него импорт отказывает (привязки к клиенту нет)."""
    parts = Path(os.path.abspath(path)).parts
    for i in range(len(parts) - 2, -1, -1):
        if parts[i] == "content":
            return Path(*parts[: i + 2])
    raise ContentError("путь должен лежать в content/<клиент>")


def head_sha(path: Path) -> str:
    base = path if path.is_dir() else path.parent
    out = subprocess.run(["git", "-C", str(base), "rev-parse", "HEAD"], capture_output=True, text=True, check=False)
    return out.stdout.strip() if out.returncode == 0 else ""


def check_provenance(path: Path, merge_sha: str, main_ref: str = "origin/main") -> None:
    """Файлы на диске совпадают с коммитом из main: рабочая копия чистая (без правок, неотслеживаемых и игнорируемых
    файлов в каталоге пути), HEAD равен merge_sha, и это вершина main_ref (старый коммит main вернул бы прежний текст). Иначе ContentError."""
    base = path if path.is_dir() else path.parent

    def git(*args):
        return subprocess.run(["git", "-C", str(base), *args], capture_output=True, text=True, check=False)

    head = git("rev-parse", "HEAD")
    if head.returncode != 0:
        raise ContentError("путь не в git-репозитории: проверить происхождение файлов нельзя")
    if head.stdout.strip() != merge_sha:
        raise ContentError("HEAD рабочей копии не равен коммиту импорта")
    dirty = git("status", "--porcelain", "--untracked-files=all", "--ignored", "--", ".")
    if dirty.returncode != 0 or dirty.stdout.strip():
        raise ContentError("рабочая копия не чистая: есть правки, неотслеживаемые или игнорируемые файлы")
    tip = git("rev-parse", main_ref)
    if tip.returncode != 0:
        raise ContentError("нет ветки %s: проверить, что коммит последний в main, нельзя" % main_ref)
    if tip.stdout.strip() != merge_sha:  # старый коммит main вернул бы прежний текст поверх нового
        raise ContentError("коммит не равен вершине %s (импорт только последнего коммита main)" % main_ref)


@dataclass(frozen=True)
class FileReport:
    path: str
    status: str   # created, updated, readmitted, unchanged, refused, capped, withdrawn, skipped, error
    reason: str = ""
    slug: str = ""


def _slug_of(path: Path, client_root: Path) -> str | None:
    """Slug файла для проверки дублей; нечитаемый, большой или ссылочный файл дублем не считается (он и так ошибка
    при своем импорте), вне каталога клиента ничего не читается."""
    try:
        assert_inside(path, client_root)
        if not path.is_file() or path.stat().st_size > MAX_FILE:
            return None
        meta, _ = parse_front_matter(path.read_bytes().decode("utf-8"))
    except (OSError, UnicodeDecodeError, ImportFileError):
        return None
    return meta.get("slug") or re.sub(r"^\d+-", "", path.stem)


def _client_slugs(client_root: Path) -> tuple[dict[str, list[str]], bool]:
    """(slug -> относительные пути файлов клиента во всех месяцах, все ли slug прочитаны)."""
    seen: dict[str, list[str]] = {}
    complete = True
    for path in article_files(client_root):
        slug = _slug_of(path, client_root)
        if slug:
            seen.setdefault(slug, []).append(path.relative_to(client_root).as_posix())
        else:
            complete = False
    return seen, complete


def _duplicate_slugs(seen: dict[str, list[str]]) -> dict[str, list[str]]:
    """slug, которые есть больше чем в одном файле клиента."""
    return {k: v for k, v in seen.items() if len(v) > 1}


REMOVED = "file_removed"  # причина снятия статьи без файла (Issue #619); счетчик в «итого:» CLI
NO_FILE = "-"             # путь строки отчета о статье, файла которой в снимке нет


def _withdraw_removed(sessions, client_id, client_slug: str, present: set[str], *, dry_run: bool,
                      now: datetime, freed: list | None = None) -> list[FileReport]:
    """Статьи клиента из импорта (`source = import`), slug которых нет ни в одном файле полного снимка каталога клиента:
    снятие как у `status: draft` (Issue #619, аудит A12-01). Каждая статья в своей транзакции, как файлы импорта.
    Для пробы (откат) сохраняем месяц снятой статьи и занимала ли она место в очереди до снятия."""
    with sessions() as db:
        gone = sorted(set(db.scalars(select(Article.slug).where(Article.client_id == client_id,
                                                                Article.source == "import"))) - present)
    reports = []
    for slug in gone:
        try:
            with sessions() as db:
                lock_client(db, client_id)  # раньше строки клиента, как у кнопок кабинета (Issue #1514)
                _lock_client_slug(db, client_id, client_slug)
                if service_hold.service_hold(db, client_id) is not None:  # остановка наступила во время импорта
                    db.rollback()
                    reports.append(FileReport(NO_FILE, "skipped", HOLD_REASON, slug))
                    continue
                month, occupied, _ = _active_state(db, client_id, slug)
                result = withdraw_article(db, client_id, slug, now=now, reason=REMOVED)
                if result.status == "withdrawn" and freed is not None:
                    freed.append((month, occupied))
                if dry_run:
                    db.rollback()
                else:
                    db.commit()
            if result.status == "skipped":  # уже снята или о вышедшей уже сказано: каждый импорт строку не повторяет
                continue
            reports.append(FileReport(NO_FILE, result.status, result.reason, slug))
        except Exception as e:  # как у файлов: один сбой не останавливает остальные, в отчет только тип
            reports.append(FileReport(NO_FILE, "error", type(e).__name__, slug))
    return reports


def _without_dir(sessions, present_dirs: set[str], source: str, *, dry_run: bool,
                 now: datetime) -> dict[str, list[FileReport]]:
    """Клиенты источника `source` со статьями из импорта, каталога которых нет в полном снимке: все их статьи без
    файла (Issue #619). Остановленный клиент (`service_hold`) не сверяется, как и в `import_tree`."""
    with sessions() as db:
        rows = db.execute(select(Client.id, Client.slug).where(
            select(Article.id).where(Article.client_id == Client.id, Article.source == "import").exists())).all()
    out: dict[str, list[FileReport]] = {}
    for client_id, slug in sorted(rows, key=lambda r: r[1]):
        if slug in present_dirs or source_of(slug) != source:
            continue
        with sessions() as db:
            held = service_hold.service_hold(db, client_id) is not None
        if held:
            out[slug] = [FileReport(NO_FILE, "skipped", HOLD_REASON)]
            continue
        reports = _withdraw_removed(sessions, client_id, slug, set(), dry_run=dry_run, now=now)
        if reports:
            out[slug] = reports
    return out


BRIEF_SHA_RE = re.compile(r"[0-9a-f]{12,64}")


def brief_sha_reason(db, client_id, brief_sha: str) -> str:
    """Привязка статьи к клиенту, кроме имени каталога (аудит A12-04, Issue #618): `brief_sha` карточки это начало
    sha256 одной из выгрузок брифа ЭТОГО клиента (журнал brief_export, любой получатель). Пусто, не hex или хеш другого
    клиента: причина отказа, иначе пустая строка. Статья по брифу клиента А в каталоге клиента Б так не импортируется.
    Короткий хеш (12 знаков) подбирается намеренно, но случайную ошибку выбора каталога ловит; допуском по умолчанию
    не служит, это сверка клиента, а не подпись."""
    if not brief_sha:
        return "brief_sha_missing"
    if not BRIEF_SHA_RE.fullmatch(brief_sha):
        return "brief_sha_format"
    found = db.scalar(select(BriefExport.id).where(BriefExport.client_ref == str(client_id),
                                                   BriefExport.sha.startswith(brief_sha)).limit(1))
    return "" if found is not None else "brief_mismatch"


def brief_is_current(db, client_id, row, brief_sha: str) -> bool:
    """Статья с этим brief_sha написана по версии брифа `row`, которая одобрена и выгружена."""
    from echo_api import brief

    domain = brief.site_domain(db, client_id)
    current = brief.public_full_sha(brief.public_text(row.data, domain))
    if row.approved_sha != current:
        return False
    # Клиент только добавил площадку: слова брифа те же, статья по прежней версии остается годной
    same = {s for s in {current} | brief.shas_before_channels(row.data, domain) if s.startswith(brief_sha)}
    exported = set(db.scalars(select(BriefExport.sha).where(BriefExport.client_ref == str(client_id),
                                                            BriefExport.sha.in_(same | {current}))))
    return current in exported and bool(same & exported)


def _stale_brief(db, client_id, parsed: ParsedArticle, *, now: datetime) -> ImportResult | None:
    """Под блокировкой импорта. История подтверждает клиента, но не актуальность задания автору. None: версия брифа
    текущая, импорт идет дальше. Иначе новая версия не принимается, а прежняя зависит от main: файл тот же, значит
    статья и согласование остаются; файл другой, значит прежний текст выйти не должен (снятие, остановка автослияния)."""
    from echo_api.models import ArticleVariant, Brief, Site

    # Если есть только журнал выгрузок, сохраняем проверку принадлежности из brief_sha_reason.
    row = db.scalar(select(Brief).where(Brief.client_id == client_id).with_for_update(read=True))
    if row is None:
        return None
    # Домен тоже входит в публичный текст. Блокировки действуют до завершения транзакции файла.
    db.scalar(select(Site.id).where(Site.client_id == client_id).with_for_update(read=True))
    if brief_is_current(db, client_id, row, parsed.brief_sha):
        return None

    # Снятую статью не восстанавливаем: ее вернет только версия по текущему брифу.
    previous = db.scalar(select(Article).where(
        Article.client_id == client_id, Article.slug == parsed.slug, Article.source == "import",
        Article.withdrawn_at.is_(None)))
    if previous is None:
        return ImportResult("refused", None, "brief_stale")
    if (previous.source_sha256 or previous.content_sha256) != parsed.content_sha256:
        withdraw_article(db, client_id, parsed.slug, now=now, reason="brief_stale")
        return ImportResult("refused", previous.id, "brief_stale")
    if previous.status != "rejected" and prices.changed(db, previous) and not out_of_reach(db, client_id, previous.id):
        # файл прежний, но в нем цены, которых в брифе больше нет (Issue #388): ждет новой версии
        withdraw_article(db, client_id, parsed.slug, now=now, reason="price_changed")
        return ImportResult("refused", previous.id, "price_changed")
    note_prices(db, client_id, previous, parsed)
    wanted = {v.channel: v.content_sha256 for v in parsed.variants}
    have = dict(db.execute(select(ArticleVariant.channel, ArticleVariant.content_sha256).where(
        ArticleVariant.client_id == client_id, ArticleVariant.article_id == previous.id,
        ArticleVariant.origin == "import")).all())  # собранного сервером анонса в main нет (решение 1272)
    if have == wanted:
        return ImportResult("skipped", previous.id, "brief_stale_unchanged")
    # Сменились только посты. Каждый взят из слов этой же принятой статьи, и без него сервер отправил бы анонс, собранный
    # из нее же: новый бриф здесь ничего не меняет
    return None


def _month_of(moment: datetime | None) -> tuple[int, int] | None:
    if moment is None:
        return None
    local = moment.astimezone(MOSCOW)
    return local.year, local.month


def _active_state(db, client_id, slug: str) -> tuple[tuple[int, int] | None, bool, str | None]:
    """Месяц статьи, занятое место и хеш отклоненного текста. Вышедшую статью импорт не меняет.
    Отклоненная статья учитывается в потолке месяца, но вернется в очередь только при смене текста."""
    row = db.execute(select(Article.publish_after, Article.status, Article.withdrawn_at,
                            file_sha().label("content_sha256"))
                     .where(Article.client_id == client_id, Article.slug == slug)).first()
    if row is None:
        return None, False, None
    active = row.withdrawn_at is None
    rejected = row.status == "rejected"
    return (_month_of(row.publish_after) if active else None, active and not rejected,
            row.content_sha256 if rejected else None)


def _in_month(client_id, year: int, month: int) -> tuple:
    """Условия «неснятая статья клиента занимает место этого месяца» (`publish_after` по Москве)."""
    start = datetime(year, month, 1, tzinfo=MOSCOW)
    end = datetime(year + (month == 12), month % 12 + 1, 1, tzinfo=MOSCOW)
    return (Article.client_id == client_id, Article.withdrawn_at.is_(None),
            Article.publish_after >= start, Article.publish_after < end)


def _cap_for(db, client_id, article_date: date) -> tuple[int | None, str]:
    """Потолок для статьи с этой датой (`service_package.month_cap`): тариф, который начнется к дате статьи,
    ограничивает ее, даже если доставка идет раньше начала (Issue #834). Уже начавшийся сегодня тариф, как и прежде,
    ограничивает статьи с любой датой. Источник `legacy`: в силе перенесенное миграцией 0077 прежнее ручное число, а не
    исключение с причиной админа."""
    cap, source = service_package.month_cap(db, client_id, on=max(service_package.today(), article_date))
    if source == "override" and db.scalar(select(Client.strategy_month_override_legacy)
                                          .where(Client.id == client_id)):
        source = "legacy"
    return cap, source


def month_left(db, client_id, year: int, month: int, *, now: datetime) -> int | None:
    """Сколько новых статей с датой в этом месяце сейчас принял бы импорт: те же потолок месяца, прошедший месяц и
    остаток после срока тарифа, что у `month_cap_reason` и `delivery_limit`. None: ограничения нет. Только чтение:
    место не занимает, поэтому импорт все равно решает сам. Даты статьи здесь еще нет: берется меньший из потолков на
    первый и последний день месяца, поэтому в месяце начала тарифа число не больше того, что примет импорт."""
    left = None
    days = (date(year, month, 1), date(year + (month == 12), month % 12 + 1, 1) - timedelta(days=1))
    cap = min((c for c, _ in (_cap_for(db, client_id, d) for d in days) if c is not None), default=None)
    if cap is not None:
        taken = db.scalar(select(func.count()).select_from(Article).where(*_in_month(client_id, year, month)))
        left = 0 if (year, month) < _month_of(now) else max(0, cap - taken)
    if work_access.enforcing():
        slots = service_package.after_term_slots(db, client_id, now.astimezone(MOSCOW).date())
        if slots is not None:
            left = slots if left is None else min(left, slots)
    return left


def month_cap_reason(db, client_id, parsed: ParsedArticle, extra_new: int = 0, *, now: datetime) -> str:
    """Потолок статей месяца при импорте (З4). Пусто: принять. Иначе причина отказа: `month_cap_exceeded ГГГГ-ММ N/потолок
    источник` или `month_cap_past_month ГГГГ-ММ` (новая или перенесенная статья с месяцем раньше текущего по Москве, пока
    потолок задан: CI проверяет прошлую дату только у добавленных файлов, а публикатор выпустил бы такую статью сразу,
    в обход потолка текущего месяца). Считаются статьи клиента того же месяца (`publish_after` по Москве), кроме снятых и
    этой самой; `extra_new` это поправка пробы (в базе принятых в этом запуске нет, откат). Вызывать после `lock_client`
    в той же транзакции, что и импорт: две параллельные загрузки не пройдут обе на последнее место."""
    cap, source = _cap_for(db, client_id, parsed.date)
    if cap is None:
        return ""
    in_month = _in_month(client_id, parsed.date.year, parsed.date.month)
    if db.scalar(select(Article.id).where(*in_month, Article.slug == parsed.slug)) is not None:
        return ""  # статья уже занимает место этого месяца
    if _month_of(parsed.publish_after) < _month_of(now):
        return "month_cap_past_month %04d-%02d" % (parsed.date.year, parsed.date.month)
    taken = db.scalar(select(func.count()).select_from(Article).where(*in_month)) + extra_new
    if taken >= cap:
        return "month_cap_exceeded %04d-%02d %d/%d %s" % (parsed.date.year, parsed.date.month, taken, cap, source)
    return ""


def _lock_client_slug(db, client_id, client_slug: str) -> None:
    """Начало транзакции файла, сразу после замка публикации: строка клиента под FOR KEY SHARE с проверкой, что slug все еще прежний
    (Issue #457). Переименование slug берет FOR UPDATE той же строки, поэтому либо оно ждет эту транзакцию и после ее
    коммита видит статью и отказывает, либо импорт ждет переименование и после него не находит клиента по старому
    slug: статья не ляжет клиенту с другим именем папки."""
    found = db.scalar(select(Client.id).where(Client.id == client_id, Client.slug == client_slug)
                      .with_for_update(read=True, key_share=True))
    if found is None:
        raise ContentError("slug клиента изменился во время импорта")


def import_tree(sessions, client_slug: str, root: Path, *, merge_sha: str, pr_number: int | None = None,
                dry_run: bool = False, now: datetime | None = None) -> list[FileReport]:
    """Импортирует все статьи под `root` клиента `client_slug`; каждая в своей транзакции."""
    if not GIT_SHA_RE.match(merge_sha or ""):
        raise ContentError("нужен коммит main из 40 знаков hex (--merge-sha)")
    now = now or datetime.now(UTC)
    root = Path(os.path.abspath(root))
    client_root = client_root_of(root)
    if client_root.name != client_slug:
        raise ContentError("каталог content/%s не принадлежит клиенту %s" % (client_root.name, client_slug))
    assert_inside(root if root.is_dir() else root.parent, client_root)
    if pr_number is not None and not root.is_file():
        raise ContentError("--pr только для одного файла статьи: номер записался бы всем статьям каталога")
    with sessions() as db:
        client_id = db.scalar(select(Client.id).where(Client.slug == client_slug))
        held = client_id is not None and service_hold.service_hold(db, client_id) is not None
    if client_id is None:
        raise ContentError("клиента нет в базе")
    reports = []
    if held:  # остановка по заявке на удаление и статусу клиента (#627): файлы не разбираются, текста в отчете нет
        return [FileReport(path.relative_to(client_root).as_posix() if client_root in path.parents else path.name,
                           "skipped", HOLD_REASON) for path in article_files(root)]
    seen, complete = _client_slugs(client_root)
    dups = _duplicate_slugs(seen)
    probe_new: dict[tuple[int, int], int] = {}  # при пробе (откат) поправка к числу статей месяца: принятые и ушедшие
    probe_queue = 0  # принятые и снятые при пробе по всем месяцам вместе
    on = now.astimezone(MOSCOW).date()
    # Статьи без файла снимаются ДО файлов: потолок месяца (решение 826) считает неснятые, и новая статья на месте убранной
    # (замена темы, переименование) должна видеть освободившееся место в том же импорте; отчет о снятых идет после файлов.
    removed: list[FileReport] = []
    if root == client_root and root.is_dir():  # полный снимок каталога клиента: статьи без файла снимаются (#619)
        if not dry_run:
            with sessions() as db, db.begin():
                files_returned(db, client_id, set(seen), now)
        if complete:
            freed = []
            removed = _withdraw_removed(sessions, client_id, client_slug, set(seen), dry_run=dry_run, now=now, freed=freed)
            if dry_run:  # в базе откат: снятая статья в ней еще занимает месяц, пробе это место засчитывается вручную
                for m, occupied in freed:
                    if m is not None:
                        probe_new[m] = probe_new.get(m, 0) - 1
                    probe_queue -= int(occupied)
        else:  # slug нечитаемого файла неизвестен: его статью снять было бы ошибкой, сверки нет до исправления файла
            removed = [FileReport(NO_FILE, "skipped", REMOVED + "_check")]
    from .unchanged import settled

    paths = article_files(root)
    try:
        with sessions() as db:
            ready = settled(db, client_id, client_root, paths, dups, on=on)
    except Exception:  # сбой у одного клиента не останавливает остальных: полный путь назовет его причину у каждого файла
        ready = {}
    for path in paths:
        if path in ready:
            reports.append(ready[path])
            continue
        rel = path.relative_to(client_root).as_posix() if client_root in path.parents else path.name
        try:
            parsed = parse_article(path, client_root)
        except (ImportFileError, ValueError) as e:  # ValueError: ImportedVariant и др. проверки формы
            reports.append(FileReport(rel, "error", str(e)))
            continue
        if parsed.slug in dups:
            others = [x for x in dups[parsed.slug] if x != rel]
            reports.append(FileReport(rel, "error", "slug %s есть и в файле %s" % (parsed.slug, ", ".join(others)),
                                      parsed.slug))
            continue
        try:
            with sessions() as db:
                # Та же блокировка, что у импорта и публикатора, действует до фиксации этого файла. Раньше строки
                # клиента: кнопка автопринятия держит этот замок и ждет клиента (Issue #1514).
                lock_client(db, client_id)
                _lock_client_slug(db, client_id, client_slug)
                if service_hold.service_hold(db, client_id) is not None:  # остановка наступила во время импорта
                    db.rollback()
                    reports.append(FileReport(rel, "skipped", HOLD_REASON, parsed.slug))
                    continue
                prior, occupied, rejected_sha = _active_state(db, client_id, parsed.slug)
                month = (parsed.date.year, parsed.date.month)
                if parsed.status == "draft":
                    result = withdraw_article(db, client_id, parsed.slug, now=now)
                else:
                    bad = brief_sha_reason(db, client_id, parsed.brief_sha)
                    if bad:  # чужой или неизвестный бриф: файл не импортируется, остальные файлы идут своим порядком
                        reports.append(FileReport(rel, "error", bad, parsed.slug))
                        continue
                    if not work_access.allows(db, client_id, "import", on=on):
                        db.rollback()
                        reports.append(FileReport(rel, "skipped", "work_unavailable", parsed.slug))
                        continue
                    over = month_cap_reason(db, client_id, parsed, probe_new.get(month, 0) if dry_run else 0, now=now)
                    stale = _stale_brief(db, client_id, parsed, now=now)
                    # сверх потолка месяца: статья ждет в main до роста потолка или места
                    if stale is None and over and prior is None:
                        db.rollback()
                        reports.append(FileReport(rel, "capped", over, parsed.slug))
                        continue
                    if stale is not None:
                        result = stale
                    elif over:  # принятая статья перенесена в месяц без места: прежняя версия снимается (как черновик)
                        w = withdraw_article(db, client_id, parsed.slug, now=now, reason="month_cap")
                        result = (ImportResult("capped", w.article_id, over) if w.status == "withdrawn" else
                                  ImportResult(w.status, w.article_id, w.reason.replace("draft_article_", "month_cap_article_")))
                    else:
                        # Правка уже занятого места не расходует еще одно. Снятая статья и новый текст
                        # взамен отклоненного займут место заново, даже при переносе в другой месяц.
                        if not occupied and parsed.content_sha256 != rejected_sha and work_access.enforcing():
                            if service_package.after_term_slots(db, client_id, on, extra_queued=probe_queue) == 0:
                                db.rollback()
                                reports.append(FileReport(rel, "capped", "delivery_limit", parsed.slug))
                                continue
                        item = ImportedArticle(slug=parsed.slug, title=parsed.title, html=parsed.html,
                                               content_sha256=parsed.content_sha256, merge_sha=merge_sha,
                                               brief_sha=parsed.brief_sha, pr_number=pr_number, variants=parsed.variants,
                                               meta_description=parsed.description, publish_after=parsed.publish_after,
                                               body_md=parsed.body_md, media=parsed.media, ymyl=parsed.ymyl,
                                               segment=parsed.segment)
                        result = import_article(db, client_id, item, now=now)
                if dry_run:
                    # поправка пробы: статья заняла месяц или освободила прежний (в базе откат, следующие файлы этого не
                    # видят). Состояние берется из базы, а не из статуса: отказ brief_stale тоже снимает прежнюю версию
                    now_active, queued, _ = _active_state(db, client_id, parsed.slug)
                    probe_queue += int(queued) - int(occupied)
                    if prior != now_active:
                        if prior is not None:
                            probe_new[prior] = probe_new.get(prior, 0) - 1
                        if now_active is not None:
                            probe_new[now_active] = probe_new.get(now_active, 0) + 1
                    db.rollback()
                else:
                    db.commit()
            reason = result.reason + (" " + ",".join(result.refused_channels) if result.refused_channels else "")
            reports.append(FileReport(rel, result.status, reason.strip(), parsed.slug))
        except Exception as e:  # один сбой не останавливает остальные файлы; текст ошибки может нести данные: только тип
            reports.append(FileReport(rel, "error", type(e).__name__, parsed.slug))
    return reports + removed


SOURCES = ("release", "ext")  # откуда снимок: релиз кода (публичные клиенты) или ech-content (остальные), решение 83


def source_of(client_slug: str) -> str:
    """Источник статей клиента: публичный клиент приходит релизом кода, остальные из ech-content (решение 83)."""
    from echo_api.brief import PUBLIC_REPO_CLIENTS

    return "release" if client_slug in PUBLIC_REPO_CLIENTS else "ext"


UNACCEPTED = ("skipped", "capped", "refused", "withdrawn")  # итоги, при которых файл статьи в базу не принят


def unaccepted_articles(content_dir: Path, result: dict[str, list[FileReport]]) -> set[tuple[str, str]]:
    """Статьи снимка (каталог клиента, slug), которых этот импорт не принял (restore_guard, п. 5): по отчету, а у клиента
    без записи в базе и остановленного по самим файлам. Файл, slug которого не прочитан, берется по имени файла. Наборы тем не статьи."""
    found = set()
    for client_slug, reports in result.items():
        root = Path(os.path.abspath(content_dir)) / client_slug
        for r in reports:
            if r.status not in UNACCEPTED or r.reason == "brief_stale_unchanged":  # тот же файл уже в базе: принят
                continue
            if r.slug:
                found.add((client_slug, r.slug))
            elif r.reason in ("client_missing", HOLD_REASON) and root.is_dir():
                found |= {(client_slug, _slug_of(p, root) or re.sub(r"^\d+-", "", p.stem))
                          for p in article_files(root)}
    return found


def import_release(sessions, content_dir: Path, *, merge_sha: str, dry_run: bool = False, source: str | None = None,
                   now: datetime | None = None, topic_sets: bool = False) -> dict[str, list[FileReport]]:
    """Импорт всех клиентов из каталога `content/` релиза (сервер без git: происхождение гарантирует релиз, собранный
    из коммита main, и вызов только для текущего релиза сервера, см. echo-ctl content-import). Каталог клиента, которого
    нет в базе, пропускается с отчетом `skipped client_missing`, остальные клиенты импортируются независимо.
    topic_sets: после статей клиента загрузить его набор тем из `topics/` (только ech-content, topic_sets.py)
    и новые заголовки из `improve/` (improve_answers.py).

    `source` (`release` или `ext`, его знает echo-ctl): снимок полный для всех клиентов этого источника, поэтому клиент
    источника со статьями из импорта, каталога которого в снимке нет (удалили последний файл: пустых каталогов в снимке
    не бывает), сверяется с пустым набором файлов: его статьи снимаются, как при удалении файла (Issue #619). Без
    `source` (прежний вызов) такие клиенты не сверяются."""
    if source is not None and source not in SOURCES:
        raise ContentError("источник снимка: release или ext")
    content_dir = Path(os.path.abspath(content_dir))
    if content_dir.name != "content" or content_dir.is_symlink() or not content_dir.is_dir():
        raise ContentError("нужен каталог content/ релиза")
    with sessions() as db:
        known = set(db.scalars(select(Client.slug)))
    result: dict[str, list[FileReport]] = {}
    dirs = sorted(p for p in content_dir.iterdir() if p.is_dir() and not p.is_symlink())
    if source is not None:
        result.update(_without_dir(sessions, {d.name for d in dirs}, source, dry_run=dry_run, now=now or datetime.now(UTC)))
    for d in dirs:
        if d.name not in known:
            result[d.name] = [FileReport(d.name, "skipped", "client_missing")]
            continue
        try:
            result[d.name] = import_tree(sessions, d.name, d, merge_sha=merge_sha, dry_run=dry_run, now=now)
        except (ContentError, ImportFileError) as e:
            result[d.name] = [FileReport(d.name, "error", str(e))]
        if topic_sets:
            from .topic_sets import import_client_topics

            result[d.name] += import_client_topics(sessions, d.name, d, merge_sha=merge_sha, dry_run=dry_run)
            if not dry_run:
                from .improve_answers import import_client_answers

                result[d.name] += import_client_answers(sessions, d.name, d)
    return result
