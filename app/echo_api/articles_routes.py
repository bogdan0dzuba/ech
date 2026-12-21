"""Статьи в кабинете клиента: /api/articles (список, карточка, решение). Формы ответов совпадают с типами
ArticleSummary, ArticleDetail и ArticleDecision в web/src/api/types.ts.

Клиент берется из сессии, не из запроса: чужая статья отвечает так же, как несуществующая (404). Читают все участники
клиента, решение принимает только владелец. Данных, которых нет в базе, не выдумываем: пустая дата публикации = null."""
import re
import uuid
from html.parser import HTMLParser
from typing import Literal

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, StrictStr
from sqlalchemy import select
from sqlalchemy.orm import Session, defer

from echo_api import blog, repo_access, service_hold, work_access
from echo_api.api_routes import Current, current, owner
from echo_api.database import get_db
from echo_api.models import Article, ArticleMedia, ArticleVariant, AuditLog, Client, Publication, Site, now
from echo_api.publishing import content, restore_guard
from echo_api.publishing.live import site_target
from echo_api.publishing.marker import MarkerSecretMissing, marker_secret_from_env, render_variant
from echo_api.publishing.media import NAME_RE
from echo_api.publishing.media import SCHEME as MEDIA_SCHEME
from echo_api.publishing.repo_format import RepoFormat

router = APIRouter(prefix="/api/articles")

MAX_COMMENT = 2000
_SPACES = re.compile(r"[\x00-\x20\x7f]")
UNSAFE_SCHEMES = ("javascript:", "data:", "vbscript:")  # такие ссылки в карточке помечаются явно (#184: запрет в CI)
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")  # как в брифе (brief.py): без управляющих символов


def _error(code: str, status: int) -> JSONResponse:
    return JSONResponse({"error": code}, status_code=status)


def _int(value) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return 0
    return n if 0 < n <= 4000 else 0


class _Blocks(HTMLParser):
    """HTML статьи в блоки h2, h3, p, ul без разметки. Прочие теги дают текст абзаца, скрипты и стили отбрасываются.

    Вложенные списки и абзацы внутри пунктов сводятся в один плоский список верхнего уровня в порядке чтения:
    текст не теряется (клиент согласует версию целиком)."""

    BLOCK_TAGS = ("h1", "h2", "h3", "h4", "p", "li", "blockquote")

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.blocks: list[dict] = []
        self._kind: str | None = None
        self._buf: list[str] = []
        self._list: list[str] | None = None
        self._depth = 0  # глубина вложенности ul и ol
        self._skip = 0
        self._table: list[list[str]] | None = None  # строки текущей таблицы (вложенные таблицы идут в ту же)
        self._header = False
        self._href: str | None = None
        self._href_at = 0  # позиция буфера в начале ссылки: адрес сверяем только с текстом самой ссылки

    def _flush(self):
        text = " ".join("".join(self._buf).split())
        self._buf = []
        kind, self._kind = self._kind, None
        if kind == "cell" and self._table:  # пустую ячейку сохраняем: иначе столбцы поедут
            self._table[-1].append(text)
            return
        if not text:
            return
        if self._depth > 0 and self._list is not None:
            self._list.append(text)  # любой текст внутри списка, в том числе после вложенного, остается пунктом
        else:
            self.blocks.append({"type": "p" if kind in (None, "li") else kind, "text": text})

    def handle_starttag(self, tag, attrs):
        if self._table is not None and self._kind == "cell" and tag in self.BLOCK_TAGS + ("ul", "ol", "br"):
            self._buf.append(" ")  # абзацы, списки и переносы внутри ячейки остаются текстом ячейки
            return
        if tag in ("script", "style"):
            self._skip += 1
        elif tag in self.BLOCK_TAGS:
            self._flush()
            self._kind = {"h1": "h2", "h2": "h2", "h3": "h3", "h4": "h3", "li": "li"}.get(tag, "p")
        elif tag in ("ul", "ol"):
            self._flush()
            if self._depth == 0:
                self._list = []
            self._depth += 1
        elif tag == "table":
            self._flush()
            if self._table is None:
                self._table, self._header = [], False
        elif tag == "tr" and self._table is not None:
            self._flush()
            self._table.append([])
        elif tag in ("td", "th") and self._table is not None:
            self._flush()
            if not self._table:
                self._table.append([])
            self._header = self._header or (tag == "th" and len(self._table) == 1)
            self._kind = "cell"
        elif tag == "a":
            href = " ".join((dict(attrs).get("href") or "").split())  # браузер обрезает пробелы и переводы строк
            self._href = href if href and not href.startswith("#") else None  # якорь внутри страницы не показываем
            self._href_at = len(self._buf)
        elif tag == "img":
            data = dict(attrs)
            alt = " ".join((data.get("alt") or "").split())
            src = data.get("src") or ""
            if src.startswith(MEDIA_SCHEME) and self._table is None and self._depth == 0 and not self._skip:
                # картинка статьи из нашей базы (Issue #806): отдельный блок; адрес файла в карточку добавляет _detail
                self._flush()
                self.blocks.append({"type": "image", "name": src[len(MEDIA_SCHEME):][:70], "alt": alt,
                                    "width": _int(data.get("width")), "height": _int(data.get("height"))})
            else:
                self._buf.append(f" [изображение: {alt}] " if alt else " [изображение без описания] ")
        elif tag == "br":
            self._buf.append(" ")

    def handle_endtag(self, tag):
        if self._table is not None and self._kind == "cell" and tag in self.BLOCK_TAGS + ("ul", "ol"):
            self._buf.append(" ")
            return
        if tag in ("script", "style"):
            self._skip = max(0, self._skip - 1)
        elif tag in self.BLOCK_TAGS:
            self._flush()
        elif tag in ("td", "th", "tr") and self._table is not None:
            self._flush()
        elif tag == "table" and self._table is not None:
            self._flush()
            rows = [r for r in self._table if any(r)]
            if rows:
                self.blocks.append({"type": "table", "header": self._header, "rows": rows})
            self._table = None
        elif tag == "a":
            href, self._href = self._href, None
            link_text = " ".join("".join(self._buf[self._href_at:]).split())
            # адрес рядом с текстом: клиент видит, куда ведет любая ссылка (в том числе mailto, tel, //сайт);
            # скрываем его только когда текст ссылки совпадает с адресом целиком (без учета регистра и хвостового «/»),
            # иначе «https://evil.ru.gosuslugi.ru» мог бы прикрыть ссылку на evil.ru
            if href and link_text.rstrip("/").lower() != href.rstrip("/").lower():
                # браузер выкидывает табуляции, переводы строк и пробелы внутри схемы: «java\tscript:» это javascript:
                squeezed = _SPACES.sub("", href)
                unsafe = squeezed.lower().startswith(UNSAFE_SCHEMES)
                self._buf.append(f" (небезопасная ссылка: {squeezed[:200]})" if unsafe else f" ({href[:500]})")
        elif tag in ("ul", "ol") and self._depth > 0:
            self._flush()
            self._depth -= 1
            if self._depth == 0:
                if self._list:
                    self.blocks.append({"type": "ul", "text": self._list})
                self._list = None

    def handle_data(self, data):
        if self._skip:
            return
        if self._kind is None:
            self._kind = "li" if self._depth > 0 else "p"
        self._buf.append(data)

    def close(self):
        super().close()
        self._flush()
        if self._table:  # таблица не закрыта в HTML: строки все равно показываем
            rows = [r for r in self._table if any(r)]
            if rows:
                self.blocks.append({"type": "table", "header": self._header, "rows": rows})
            self._table = None
        if self._depth > 0 and self._list:  # список не закрыт в HTML: текст все равно показываем
            self.blocks.append({"type": "ul", "text": self._list})
            self._list, self._depth = None, 0


def blocks_of(html: str) -> list[dict]:
    parser = _Blocks()
    parser.feed(html)
    parser.close()
    return parser.blocks


def _is_tilda(site: Publication) -> bool:
    return (site.target or "").startswith("tilda:")


def _status(art: Article, site: Publication | None) -> str:
    """Статус для клиента из статуса статьи и строки публикации на сайт.

    draft в базе не бывает (статья появляется уже на согласовании). unknown (результат публикации не подтвержден)
    показываем как failed: клиенту нужно внимание команды, а не обещание «вышло». Снятая статья (`withdrawn_at`:
    в main у нее `status: draft` или ее файла больше нет, Issue #619) показывается как withdrawn: решить по ней нельзя,
    пока ее не вернет новый импорт."""
    if art.withdrawn_at is not None:
        return "withdrawn"
    if art.status != "approved":
        return art.status
    if site is None:
        return "approved"
    if site.status == "published":
        return "published"
    if site.status in ("failed", "unknown"):
        return "failed"
    if site.status == "awaiting":  # PR в репозитории сайта открыт или слит, страницы еще нет (решение 131)
        if _is_tilda(site):  # запись в потоке Тильды есть, страница еще не подтверждена (Issue #807)
            return "awaiting_page"
        return "awaiting_merge"
    if site.status == "publishing" or art.publish_after is not None:
        return "scheduled"
    return "approved"


# Причины строки awaiting, по которым состояние PR известно точно. Остальные (pr_open_7d: после слияния публикатор
# при needs_human оставляет прежнюю причину; restore_awaiting, awaiting_no_access, follow_failing: …) состояния PR
# не говорят: merged null, «неизвестно».
_PR_MERGED = frozenset({"merged_waiting_live", "merged_held", "merged_held_48h", "merged_not_live_48h",
                        "pr_files_foreign", "auto_merged"})
# автослияние (Issue #755): ждем окна, GitHub отказал, владелец правил PR, у ветки правила, статью сняли или изменили
# в main: PR открыт. auto_merge_failed (needs_human)
# как pr_open_7d: после ручного слияния причина остается прежней, поэтому «неизвестно»
_PR_OPEN = frozenset({"awaiting_merge", "auto_merge_wait", "auto_merge_refused", "auto_merge_edited",
                      "auto_merge_protected", "auto_merge_stopped"})


def _pr_merged(reason: str | None) -> bool | None:
    if reason in _PR_MERGED:
        return True
    return False if reason in _PR_OPEN else None


def _site_state(site: Publication | None, repo: str | None) -> dict | None:
    """Что клиенту сказать о строке сайта канала «репозиторий сайта» (решение 131, SITE-REPO.md, раздел 5).

    awaiting: PR открыт (`merged` false) или слит и ждем выкладку сайта (`merged` true); `pr_url` только пока у нас
    есть доступ к тому же репозиторию, где открыт PR (после отключения или смены репозитория: null).
    published_note: статья вышла не согласованной версией (`owner_edited`: правка владельца сайта в PR,
    `version_unchecked`: версию нечем сравнить). Остальным строкам null."""
    if site is None:
        return None
    if site.status == "awaiting" and _is_tilda(site):
        # страница строки Тильды не подтверждена: wait (проверяем) или mismatch (страница есть, а заголовок или начало
        # текста не те); needs_human: ждем решения команды (6 часов без страницы)
        reason = site.last_reason or ""
        return {"kind": "awaiting_page", "mismatch": reason == "tilda_page_mismatch",
                "stuck": bool(site.needs_human)}
    if site.status == "awaiting":
        number = site.external_id if (site.external_id or "").isdigit() else None
        # номер PR относится к репозиторию из target строки, а не к нынешнему: после смены репозитория ссылки нет
        same = bool(repo) and (site.target or "").startswith("repo:github:%s/" % repo.lower())
        url = "https://github.com/%s/pull/%s" % (repo, number) if same and number else None
        return {"kind": "awaiting", "merged": _pr_merged(site.last_reason), "pr_url": url}
    if site.status == "published" and site.last_reason in ("owner_edited", "version_unchecked"):
        return {"kind": "published_note", "note": site.last_reason}
    return None


def _summary(art: Article, site: Publication | None, target: dict | None = None, repo: str | None = None) -> dict:
    published = site is not None and site.status == "published" and site.published_at is not None
    when = site.published_at if published else art.publish_after
    status = _status(art, site)
    manual = site is not None and site.mode == "manual"
    return {
        "id": str(art.id),
        "slug": art.slug,
        "title": art.title,
        "status": status,
        "publish_at": when.isoformat() if when else None,
        "updated_at": art.updated_at.isoformat(),
        # Есть ли куда выйти: только у утвержденной и запланированной статьи, у остальных площадка не важна (Issue #574)
        # Ручная строка сайта (mode manual): автоматика ее не берет, «выдайте доступ» было бы ложью, поэтому null
        "publish_target": None if manual or status not in ("approved", "scheduled") else target,
        "site_state": _site_state(site, repo),
    }


def _media_blocks(art: Article, cover: ArticleMedia | None) -> tuple[list[dict], dict | None]:
    """Блоки карточки с картинками статьи и обложка. Адреса файлов не отдаем: кабинет берет их запросом
    `GET /api/articles/{id}/media/{имя}` с выбранным проектом (заголовок вкладки)."""
    blocks = blocks_of(art.html)
    for b in blocks:
        if b["type"] == "image" and not NAME_RE.fullmatch(b["name"]):
            b["type"], b["text"] = "p", "[изображение без описания]"  # имя не нашего вида: файл не запрашивается
    cover_json = {"name": cover.name, "alt": cover.alt, "width": cover.width, "height": cover.height} if cover else None
    return blocks, cover_json


def _detail(art: Article, site: Publication | None, target: dict | None = None, repo: str | None = None,
            cover: ArticleMedia | None = None) -> dict:
    status = _status(art, site)
    blocks, cover_json = _media_blocks(art, cover)
    return {
        **_summary(art, site, target, repo),
        "meta_description": art.meta_description,  # пусто = нет данных (фронтенд показывает «нет данных»)
        "blocks": blocks,
        "cover": cover_json,
        "client_comment": art.client_comment if status in ("revision_requested", "rejected") else None,
        "content_sha256": art.content_sha256,  # версия, которую видит клиент; в решении можно вернуть для сверки
    }


def _site_pub(db: Session, article_id) -> Publication | None:
    return db.scalar(select(Publication).where(Publication.article_id == article_id, Publication.channel == "site"))


def _cover(db: Session, art: Article) -> ArticleMedia | None:
    return db.scalar(select(ArticleMedia).options(defer(ArticleMedia.data)).where(
        ArticleMedia.article_id == art.id, ArticleMedia.client_id == art.client_id, ArticleMedia.role == "cover"))


def _repo_name(db: Session, client_id) -> str | None:
    """Репозиторий сайта клиента для ссылки на PR: только пока доступ не отключен."""
    row = repo_access.get(db, client_id)
    return row.repo if row is not None and row.status != "revoked" else None


def _article(db: Session, client_id, raw_id: str) -> Article | None:
    try:
        aid = uuid.UUID(raw_id)
    except ValueError:
        return None
    return db.scalar(select(Article).where(Article.id == aid, Article.client_id == client_id))


@router.get("")
def list_articles(cur: Current = Depends(current), db: Session = Depends(get_db)):
    rows = db.execute(
        select(Article, Publication)
        .outerjoin(Publication, (Publication.article_id == Article.id) & (Publication.channel == "site"))
        .where(Article.client_id == cur.client.id)
        .order_by(Article.updated_at.desc(), Article.id)
    ).all()
    # один раз на клиента, и только если есть утвержденная статья
    target = site_target(db, cur.client.id) if any(a.status == "approved" for a, _ in rows) else None
    repo = _repo_name(db, cur.client.id) if any(p is not None and p.status == "awaiting" for _, p in rows) else None
    return [_summary(a, p, target, repo) for a, p in rows]


@router.get("/{article_id}")
def get_article(article_id: str, cur: Current = Depends(current), db: Session = Depends(get_db)):
    art = _article(db, cur.client.id, article_id)
    if art is None:
        return _error("not_found", 404)
    return _card(db, cur, art)


@router.get("/{article_id}/media/{name}")
def get_media(article_id: str, name: str, cur: Current = Depends(current), db: Session = Depends(get_db)):
    """Файл картинки версии статьи для карточки (Issue #806). Только участники клиента статьи: чужая статья и чужое
    имя это 404, как у карточки. Файл отдается как картинка, без угадывания типа и без исполнения (имя и тип
    проверены при импорте)."""
    art = _article(db, cur.client.id, article_id)
    if art is None or not NAME_RE.fullmatch(name):
        return _error("not_found", 404)
    row = db.scalar(select(ArticleMedia).where(
        ArticleMedia.article_id == art.id, ArticleMedia.client_id == cur.client.id, ArticleMedia.name == name)
        .order_by(ArticleMedia.role).limit(1))
    if row is None:
        return _error("not_found", 404)
    return Response(bytes(row.data), media_type=row.mime, headers={
        "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'; sandbox",
        "Content-Disposition": "inline"})


class Decision(BaseModel):
    decision: Literal["approve", "request_revision", "reject"]
    comment: StrictStr | None = None
    content_sha256: StrictStr | None = None  # версия, которую видел клиент (карточка отдает ее же); обязательна


@router.post("/{article_id}/decision")
def decide(article_id: str, body: Decision, cur: Current = Depends(owner), db: Session = Depends(get_db)):
    """Согласовать, попросить правки или отклонить. Ответ: карточка статьи. Решение владельца клиента."""
    if not body.content_sha256:
        return _error("version_required", 400)  # решение только по версии, которую клиент видел
    comment = (body.comment or "").strip()
    try:
        comment.encode("utf-8")  # одиночный суррогат (\ud800): psycopg дал бы 500, как в brief.py
    except UnicodeEncodeError:
        return _error("invalid_comment", 400)
    if _CONTROL.search(comment):
        return _error("invalid_comment", 400)  # NUL PostgreSQL не хранит (был бы 500); прочие управляющие как в брифе
    if body.decision != "approve" and not comment:
        return _error("comment_required", 400)
    if len(comment) > MAX_COMMENT:
        return _error("comment_too_long", 400)
    if body.decision == "approve" and work_access.enforcing():
        # После ожидания импорта или публикации заново читаем версию статьи и остаток пакета.
        content.lock_client(db, cur.client.id)
        # Пауза, удаление и смена пакета блокируют строку клиента. SHARE удерживает допуск до commit.
        if db.scalar(select(Client.id).where(Client.id == cur.client.id).with_for_update(read=True)) is None:
            return _error("not_found", 404)
    art = _article(db, cur.client.id, article_id)
    if art is None:
        return _error("not_found", 404)
    if body.content_sha256 != art.content_sha256:
        return _error("stale_version", 409)  # текст изменился, пока клиент читал: сначала открыть новую версию
    if art.withdrawn_at is not None:
        return _error("withdrawn", 409)  # статью сняли: решение возможно только после нового импорта (решение 84)
    moment = now()
    common = dict(user_id=cur.user.id, role="client", now=moment)
    if body.decision == "approve":
        if art.status == "approved" and art.approved_sha256 == art.content_sha256:
            done = True  # повтор нажатия: согласовано, ничего не меняем
        else:
            if not work_access.allows(db, cur.client.id, "approve"):
                return _error("work_unavailable", 409)
            done = content.approve_article(db, cur.client.id, art.id, body.content_sha256, **common)
    elif body.decision == "request_revision":
        done = content.request_revision(db, cur.client.id, art.id, comment, expected_sha256=body.content_sha256,
                                        **common)
    else:
        done = content.reject_article(db, cur.client.id, art.id, comment, expected_sha256=body.content_sha256,
                                      **common)
    if not done:
        db.rollback()
        db.refresh(art)
        if art.content_sha256 != body.content_sha256:  # импорт подменил текст между проверкой и записью
            return _error("stale_version", 409)
        if art.withdrawn_at is not None:  # статью сняли между проверкой и записью
            return _error("withdrawn", 409)
        return _error("not_decidable", 409)  # статья отклонена, публикуется или уже вышла
    db.commit()
    db.refresh(art)
    return _card(db, cur, art)


def _variants(art: Article):
    """Отказ убирает строку публикации. Оставшийся шаблон не должен дать новое согласование."""
    return (select(ArticleVariant, Publication)
            .join(Publication, Publication.variant_id == ArticleVariant.id)
            .where(ArticleVariant.client_id == art.client_id, ArticleVariant.article_id == art.id,
                   Publication.client_id == art.client_id, Publication.article_id == art.id,
                   Publication.channel == ArticleVariant.channel)
            .order_by(ArticleVariant.channel))


def _available(db: Session, art: Article, *, write: bool) -> bool:
    """Проверки из карточки повторяем под блокировкой при записи. Пауза действует и в режиме наблюдения."""
    if art.withdrawn_at or art.status not in ("in_review", "approved"):
        return False
    cid = art.client_id
    if content.client_paused(db, cid) or service_hold.service_hold(db, cid) or restore_guard.is_held(db):
        return False
    return not work_access.enforcing() or work_access.allows(db, cid, "approve" if write else "publish")


def _editable(db: Session, pub: Publication) -> bool:
    """Нельзя скрыть возможную отправку, в том числе после выдачи текста для ручного размещения."""
    if pub.status != "pending" or pub.maybe_posted or pub.restore_check or pub.attempts or pub.needs_human:
        return False
    if pub.mode == "manual":
        shown = select(AuditLog.id).where(AuditLog.client_id == pub.client_id,
                                          AuditLog.object_id == str(pub.id), AuditLog.action == "manual_text_shown")
        return not db.scalar(shown.limit(1))
    return True


def _preview_address(db: Session, art: Article, site_pub: Publication | None, target: dict) -> tuple[str, str, bool]:
    site = db.scalar(select(Site).where(Site.client_id == art.client_id))
    if site is None:
        return "", "", False
    if site_pub is not None and site_pub.status == "published":
        return site.url, site_pub.url or "", False
    if target["kind"] == "repo":
        access = repo_access.get(db, art.client_id)
        if access and access.status != "revoked" and access.format:
            try:
                return site.url, RepoFormat.parse(access.format, site.url).page_url(art.slug), True
            except ValueError:
                return site.url, "", False
    base = site.blog_url or site.url
    if site.blog_place == "subdomain":
        sub = blog.get(db, art.client_id)
        if not sub or not sub.verified_at:
            return site.url, "", False
        base = "https://" + sub.host
    return site.url, base.rstrip("/") + "/" + art.slug + "/", True


def _card(db: Session, cur: Current, art: Article) -> dict:
    cid = art.client_id
    site_pub, target = _site_pub(db, art.id), site_target(db, cid)
    card = _detail(art, site_pub, target, _repo_name(db, cid), _cover(db, art))
    rows = db.execute(_variants(art)).all()
    if rows:
        available = cur.role == "owner" and _available(db, art, write=False)
        site_url, address, estimated = _preview_address(db, art, site_pub, target)
        variants = []
        for variant, pub in rows:
            approved = variant.approved_sha256 == variant.content_sha256
            editable = available and _editable(db, pub)
            revision = pub.last_reason == content.VARIANT_REVISION
            try:
                preview = render_variant(variant.body, article_url=address, site_url=site_url,
                                         key=pub.idempotency_key, channel=variant.channel,
                                         secret=marker_secret_from_env())
            except (MarkerSecretMissing, ValueError):
                preview = None
            variants.append({"preview_body": preview, "preview_estimated": bool(preview and estimated),
                             "revision_requested": revision, "can_request_revision": editable and not revision,
                             "channel": variant.channel, "body": variant.body, "content_sha256": variant.content_sha256,
                             "approved": approved, "mode": pub.mode, "status": pub.status,
                             "can_approve": editable and not approved and not revision, "can_decline": editable})
        card["variants"] = variants
    return card


class VariantDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["approve", "decline", "request_revision"]
    content_sha256: StrictStr = Field(pattern=r"^[a-f0-9]{64}$")
    article_sha256: StrictStr = Field(pattern=r"^[a-f0-9]{64}$")


@router.post("/{article_id}/variants/{channel}/decision")
def decide_variant(article_id: str, channel: str, body: VariantDecision, cur: Current = Depends(owner),
                   db: Session = Depends(get_db)):
    """Одно решение по варианту, без согласования самой статьи и без отправки на площадку (R138)."""
    cid = cur.client.id
    content.lock_client(db, cid)
    # Как у решения по статье, пауза и изменение пакета ждут commit. Читаем обе версии после блокировки.
    if db.scalar(select(Client.id).where(Client.id == cid).with_for_update(read=True)) is None:
        return _error("not_found", 404)
    art = _article(db, cid, article_id)
    if art is None or not channel.isascii() or not channel.isalpha() or len(channel) > 8:
        return _error("not_found", 404)
    row = db.execute(_variants(art).where(ArticleVariant.channel == channel).with_for_update()).one_or_none()
    if row is None:
        return _error("not_decidable", 409)
    variant, pub = row
    if body.article_sha256 != art.content_sha256 or body.content_sha256 != variant.content_sha256:
        return _error("stale_version", 409)
    if not _available(db, art, write=True):
        return _error("work_unavailable", 409)
    if not _editable(db, pub):
        return _error("not_decidable", 409)
    common = dict(user_id=cur.user.id, role="client", now=now())
    if body.decision == "decline":
        done = content.decline_channel(db, cid, art.id, channel, **common)
    elif pub.last_reason == content.VARIANT_REVISION:
        return _error("not_decidable", 409)
    elif body.decision == "request_revision":
        variant.approved_sha256 = variant.approved_at = variant.approved_by = None
        pub.last_reason = content.VARIANT_REVISION
        pub.updated_at = variant.updated_at = common["now"]
        content.audit(db, cid, content.VARIANT_REVISION, object_id=variant.id, channel=channel,
                      sha=variant.content_sha256, **common)
        db.flush()
        done = True
    else:
        done = (variant.approved_sha256 == variant.content_sha256 or
                content.approve_variant(db, cid, art.id, channel, body.content_sha256, **common))
    if not done:
        db.rollback()
        return _error("not_decidable", 409)
    card = _card(db, cur, art)
    db.commit()
    return card
