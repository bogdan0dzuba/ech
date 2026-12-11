"""Импорт статей из content/<клиент>/<ГГГГ-ММ>/NN-slug.md в базу (Issue #226, решения 33, 35, 42, 61).

Читает файлы main, разбирает front matter теми же правилами, что site/lib/blog.mjs и scripts/check_articles.py,
превращает их в `ImportedArticle` и отдает `content.import_article` (правила хеша, согласования и начатой публикации
живут там и не дублируются). Качество текста (карточка, цены, дубли) проверяет CI статей, здесь только структура,
нужная для импорта. Сеть и модели не используются.

- Хеш статьи и варианта: sha256 файла целиком (решение 61: правка описания или даты тоже новая версия для согласования).
- Дата публикации (`date` из front matter, уже обязательна в CI) становится `article.publish_after`: начало этого дня
  по Москве. Публикатор берет согласованную статью, когда дата наступила (`publish_after <= now`) и предел позволяет.
- `status: draft` не импортируется. Если такая статья уже в базе, строка не меняется: действует прежняя согласованная
  версия (отозвать ее можно «отказом» в кабинете или паузой клиента).
- Файлы только своего клиента: каталог `content/<имя>` должен совпадать с slug клиента в базе.
"""
import hashlib
import re
import subprocess
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import select

from echo_api.models import Client

from .base import CHANNEL_RE, MAX_SLUG, SLUG_RE
from .content import GIT_SHA_RE, ContentError, ImportedArticle, ImportedVariant, import_article
from .marker import ARTICLE_URL_MARK
from .mdrender import render_markdown

MAX_FILE = 1_000_000
MOSCOW = timezone(timedelta(hours=3))
MONTH_RE = re.compile(r"^\d{4}-\d{2}$")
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

    @property
    def publish_after(self) -> datetime:
        return datetime(self.date.year, self.date.month, self.date.day, tzinfo=MOSCOW).astimezone(UTC)


def parse_front_matter(text: str) -> tuple[dict, str]:
    """Строки «ключ: значение», значение может быть в кавычках (как в blog.mjs)."""
    m = _FRONT.match(text)
    if not m:
        raise ImportFileError("нет front matter")
    meta = {}
    for line in m.group(1).splitlines():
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


def _read(path: Path) -> tuple[bytes, str]:
    if path.is_symlink() or not path.is_file():
        raise ImportFileError("не обычный файл")
    raw = path.read_bytes()
    if len(raw) > MAX_FILE:
        raise ImportFileError("файл больше 1 МБ")
    try:
        return raw, raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ImportFileError("файл не в UTF-8") from None


def _valid_date(value: str) -> date:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value or ""):
        raise ImportFileError("date: нужна дата ГГГГ-ММ-ДД")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ImportFileError("date: несуществующая дата") from None


def parse_variant(path: Path, article_stem: str, channel: str) -> ImportedVariant:
    raw, text = _read(path)
    meta, body = parse_front_matter(text)
    if meta.get("article") != article_stem or meta.get("channel") != channel:
        raise ImportFileError("вариант %s: article и channel не совпадают с именем файла" % channel)
    body = body.strip()
    if body.count(ARTICLE_URL_MARK) != 1:
        raise ImportFileError("вариант %s: нужна ровно одна метка {{article_url}}" % channel)
    return ImportedVariant(channel=channel, body=body, content_sha256=hashlib.sha256(raw).hexdigest())


def parse_article(path: Path) -> ParsedArticle:
    raw, text = _read(path)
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
    day = _valid_date(meta.get("date", ""))
    status = meta.get("status", "")
    if status not in ("published", "draft"):
        raise ImportFileError("status: published или draft")
    if _H1.search(body):
        raise ImportFileError("в тексте не должно быть заголовка первого уровня")
    if not body.strip():
        raise ImportFileError("пустой текст")
    channels = tuple(c.strip().lower() for c in meta.get("channels", "site").split(",") if c.strip()) or ("site",)
    if channels[0] != "site" or len(set(channels)) != len(channels) or any(not CHANNEL_RE.match(c) for c in channels):
        raise ImportFileError("channels: коды без повторов, site первым")
    html = render_markdown(body)
    variants = []
    if status == "published":  # у черновика варианты не читаем
        extra = path.parent / "channels"
        wanted = set(channels) - {"site"}
        found = {p.name[len(stem) + 1:-3] for p in extra.glob(stem + ".*.md")} if extra.is_dir() else set()
        if found != wanted:
            raise ImportFileError("варианты каналов не совпадают с полем channels")
        variants = [parse_variant(extra / ("%s.%s.md" % (stem, ch)), stem, ch) for ch in sorted(wanted)]
    return ParsedArticle(path=path, slug=slug, stem=stem, title=title, description=description, date=day,
                         status=status, channels=channels, brief_sha=meta.get("brief_sha", "").strip()[:64],
                         content_sha256=hashlib.sha256(raw).hexdigest(), html=html, variants=tuple(variants))


# ---------- поиск файлов и запуск ----------

def article_files(root: Path) -> list[Path]:
    """Файл статьи, каталог месяца (`ГГГГ-ММ`) или каталог клиента (все месяцы). Варианты и бриф не берутся."""
    if root.is_symlink() or not root.exists():
        raise ImportFileError("путь не найден")
    if root.is_file():
        return [root]
    months = [root] if MONTH_RE.match(root.name) else sorted(d for d in root.iterdir() if d.is_dir()
                                                              and not d.is_symlink() and MONTH_RE.match(d.name))
    return [p for m in months for p in sorted(m.glob("*.md")) if p.is_file()]


def client_dir_name(path: Path) -> str | None:
    """Имя каталога клиента, если путь лежит в `content/<имя>/...`."""
    parts = path.resolve().parts
    for i in range(len(parts) - 2, -1, -1):
        if parts[i] == "content":
            return parts[i + 1]
    return None


def head_sha(path: Path) -> str:
    base = path if path.is_dir() else path.parent
    out = subprocess.run(["git", "-C", str(base), "rev-parse", "HEAD"], capture_output=True, text=True, check=False)
    return out.stdout.strip() if out.returncode == 0 else ""


@dataclass(frozen=True)
class FileReport:
    path: str
    status: str   # created, updated, unchanged, refused, skipped, error
    reason: str = ""
    slug: str = ""


def import_tree(sessions, client_slug: str, root: Path, *, merge_sha: str, pr_number: int | None = None,
                dry_run: bool = False, now: datetime | None = None) -> list[FileReport]:
    """Импортирует все статьи под `root` клиента `client_slug`; каждая в своей транзакции."""
    if not GIT_SHA_RE.match(merge_sha or ""):
        raise ContentError("нужен коммит main из 40 знаков hex (--merge-sha)")
    now = now or datetime.now(UTC)
    dirname = client_dir_name(root)
    if dirname is not None and dirname != client_slug:
        raise ContentError("каталог content/%s не принадлежит клиенту %s" % (dirname, client_slug))
    with sessions() as db:
        client_id = db.scalar(select(Client.id).where(Client.slug == client_slug))
    if client_id is None:
        raise ContentError("клиента нет в базе")
    reports = []
    for path in article_files(root):
        name = path.name
        try:
            parsed = parse_article(path)
        except (ImportFileError, ValueError) as e:  # ValueError: ImportedVariant и др. проверки формы
            reports.append(FileReport(name, "error", str(e)))
            continue
        if parsed.status == "draft":
            reports.append(FileReport(name, "skipped", "draft", parsed.slug))
            continue
        try:
            item = ImportedArticle(slug=parsed.slug, title=parsed.title, html=parsed.html,
                                   content_sha256=parsed.content_sha256, merge_sha=merge_sha,
                                   brief_sha=parsed.brief_sha, pr_number=pr_number, variants=parsed.variants,
                                   meta_description=parsed.description,
                                   publish_after=parsed.publish_after)
            with sessions() as db:
                result = import_article(db, client_id, item, now=now)
                if dry_run:
                    db.rollback()
                else:
                    db.commit()
            reason = result.reason + (" " + ",".join(result.refused_channels) if result.refused_channels else "")
            reports.append(FileReport(name, result.status, reason.strip(), parsed.slug))
        except Exception as e:  # один сбой не останавливает остальные файлы; текст ошибки может нести данные: только тип
            reports.append(FileReport(name, "error", type(e).__name__, parsed.slug))
    return reports

