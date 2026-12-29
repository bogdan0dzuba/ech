"""Файлы статей, в которых импорту нечего делать (Issue #634, A9-14, A12-08).

Доставка импортирует весь каталог клиента при каждом коммите. Полный путь файла это разбор markdown дважды и около
двадцати запросов; у статьи с тем же файлом он ничего не меняет. `settled` находит такие файлы несколькими
запросами на клиента, без разбора markdown, и дает им ту же строку отчета, что дал бы полный путь.

Правило одно: сомнение значит полный путь. Сюда попадает только неснятая статья с тем же файлом, картинками и постами,
с той же датой, с записью о версии в журнале и отпечатком цен там, где он нужен. Каждое условие повторяет ветку
`importer.import_tree`, `importer._stale_brief`, `content.import_article` или `content._sync_variants`, в которой полный
путь что-то пишет или отвечает иначе. Новая такая ветка требует условия и здесь; за равенство отчетов и базы отвечает
app/tests/test_import_unchanged.py.

Два исключения. Правила разбора файла, ставшие строже после приема, к той же версии статьи не применяются. Подпись и роль
картинки, испорченные в базе мимо импорта, без правки файла не восстанавливаются: их знает только разбор markdown.
"""
import hashlib
import os
import re
import stat
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from echo_api import service_hold, work_access
from echo_api.models import Article, ArticleMedia, ArticleVariant, Brief, BriefExport, Publication

from . import importer, prices
from . import media as article_media
from .content import _started, version_record


def settled(db: Session, client_id, client_root: Path, paths: list[Path], dups, *, on) -> dict:
    """Путь -> готовый FileReport. Только чтение."""
    articles = {row.slug: row for row in db.execute(
        select(Article.id, Article.slug, Article.content_sha256, Article.publish_after, Article.price_sha,
               func.md5(Article.body_md).label("body"), Publication.status.label("site"))
        .outerjoin(Publication, (Publication.article_id == Article.id) & (Publication.channel == "site"))
        .where(Article.client_id == client_id, Article.source == "import", Article.withdrawn_at.is_(None),
               Article.source_sha256.is_(None)))}
    if not articles or service_hold.service_hold(db, client_id) is not None \
            or not work_access.allows(db, client_id, "import", on=on):
        return {}
    known = _Known(db, client_id)
    out = {}
    for path in paths:
        try:
            report = _one(path, client_root, articles, dups, known)
        except (importer.ImportFileError, OSError, ValueError):  # причину назовет полный путь
            continue
        if report is not None:
            out[path] = report
    return out


class _Known:
    """То, что полный путь спрашивает у базы по каждому файлу, прочитанное один раз на клиента."""

    def __init__(self, db: Session, client_id):
        self.db, self.client_id = db, client_id
        self.exports = db.scalars(select(BriefExport.sha).where(BriefExport.client_ref == str(client_id)).distinct()).all()
        self.brief = db.scalar(select(Brief).where(Brief.client_id == client_id))
        self.price_sha = prices.price_sha(self.brief.data) if self.brief is not None else None
        self.price_lines = prices.price_lines(self.brief.data) if self.brief is not None else []
        self.recorded = set(db.scalars(select(Article.id).where(
            Article.client_id == client_id, version_exists())))
        self.variants, self.media = defaultdict(list), defaultdict(set)
        for var, pub in db.execute(
                select(ArticleVariant, Publication)
                .outerjoin(Publication, (Publication.article_id == ArticleVariant.article_id)
                           & (Publication.channel == ArticleVariant.channel))
                .where(ArticleVariant.client_id == client_id)):
            self.variants[var.article_id].append((var, pub))
        for article_id, name, sha in db.execute(select(ArticleMedia.article_id, ArticleMedia.name, ArticleMedia.sha256)
                                                .where(ArticleMedia.client_id == client_id)):
            self.media[article_id].add((name, sha))
        self._stale: dict[str, bool] = {}

    def names_prices(self, *texts) -> bool:
        return bool(self.price_lines) and any(prices.mentions(t, self.price_lines) for t in texts)

    def stale(self, brief_sha: str) -> bool:
        if brief_sha not in self._stale:
            self._stale[brief_sha] = self.brief is not None and not importer.brief_is_current(
                self.db, self.client_id, self.brief, brief_sha)
        return self._stale[brief_sha]


def version_exists():
    from echo_api.models import AuditLog

    return select(AuditLog.id).where(version_record(), AuditLog.detail["ymyl"].as_string() != "").exists()


def _one(path: Path, client_root: Path, articles: dict, dups, known: _Known):
    raw, text = importer._read(path, client_root)
    meta, body = importer.parse_front_matter(text)
    slug = meta.get("slug") or re.sub(r"^\d+-", "", path.stem)
    art = articles.get(slug)
    if art is None or slug in dups or meta.get("status") != "published":
        return None
    folder = article_media.media_dir_name(path.stem)
    files = _media_hashes(path.parent / folder, client_root)
    if files and folder + "/" not in text:  # файл переименован вместе с картинками, а ссылки в тексте прежние
        return None
    day = importer._valid_date(meta.get("date", ""))
    brief_sha = meta.get("brief_sha", "").strip()[:64]
    if article_media.content_sha256(hashlib.sha256(raw).hexdigest(), files) != art.content_sha256 \
            or hashlib.md5(body.encode(), usedforsecurity=False).hexdigest() != art.body \
            or {(name, f.sha256) for name, f in files.items()} != known.media[art.id] \
            or art.publish_after != datetime(day.year, day.month, day.day, tzinfo=importer.MOSCOW).astimezone(UTC) \
            or not importer.BRIEF_SHA_RE.fullmatch(brief_sha) or not any(s.startswith(brief_sha) for s in known.exports) \
            or meta.get("ymyl", "").strip() and art.id not in known.recorded \
            or art.price_sha is None and known.names_prices(meta.get("title"), meta.get("description"), body) \
            or not _posts_settled(path, client_root, meta, known.variants[art.id], known):
        return None
    rel = path.relative_to(client_root).as_posix()
    if known.stale(brief_sha):
        if art.price_sha is not None and art.price_sha != known.price_sha and art.site != "published":
            return None  # невышедшую статью с прежними ценами полный путь снимет
        return importer.FileReport(rel, "skipped", "brief_stale_unchanged", slug)
    return importer.FileReport(rel, "unchanged", "", slug)


def _posts_settled(path: Path, client_root: Path, meta: dict, rows: list, known: _Known) -> bool:
    """Посты в каталоге те же, что приняты; собранный сервером анонс, которого в каталоге нет, полный путь не трогает."""
    extra = path.parent / "channels"
    importer.assert_inside(extra, client_root)
    found = {p.name[len(path.stem) + 1:-3]: p for p in extra.glob(path.stem + ".*.md")} if extra.is_dir() else {}
    named = {c.strip().lower() for c in meta.get("channels", "site").split(",") if c.strip()} - {"site"}
    accepted = {var.channel: (var, pub) for var, pub in rows if var.origin == "import"}
    if named - set(found) or set(found) != set(accepted) or any(var.origin == "auto" and var.channel in found for var, _ in rows):
        return False
    for channel, file in found.items():
        var, pub = accepted[channel]
        raw, _ = importer._read(file, client_root)
        if var.edited_at is not None or hashlib.sha256(raw).hexdigest() != var.content_sha256:
            return False
        if _started(pub):
            continue
        new = importer.parse_variant(file, client_root, path.stem, channel)
        if (new.format, new.cover) != (var.format, var.cover) \
                or var.price_sha is None and known.names_prices(new.body, new.cover):
            return False
    return True


def _media_hashes(folder: Path, client_root: Path) -> dict:
    """Имя -> sha256 файлов каталога картинок. Картинки не открываются: их проверил прием этой же версии."""
    importer.assert_inside(folder, client_root)
    out: dict[str, SimpleNamespace] = {}
    if not os.path.lexists(folder):
        return out
    for name in os.listdir(folder):
        full = folder / name
        info = os.lstat(full)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > article_media.MAX_FILE:
            raise importer.ImportFileError("media_dir")
        out[name] = SimpleNamespace(sha256=hashlib.sha256(full.read_bytes()).hexdigest())
    return out
