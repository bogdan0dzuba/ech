"""Импорт статей, согласование, пауза клиента и решения человека по публикации (Issue #95, решения 33, 35, 42, 47).

Все записи, от которых зависит условие публикации (хеши, согласование, пауза, строки publication), идут в транзакции
под той же блокировкой клиента, что и захват строки публикатором (`lock_client`): проверка условий и переход
`pending -> publishing` не могут разойтись с параллельной правкой. Функции не делают commit: его делает вызывающий код
(маршрут, CLI, публикатор), блокировка держится до конца транзакции.
"""
import hashlib
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import urlsplit

from sqlalchemy import String, and_, case, cast, delete, func, select, text, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from echo_api import service_hold
from echo_api.models import Article, ArticleMedia, ArticleVariant, AuditLog, Client, DraftVersion, Publication, Site
from echo_api.models import now as utcnow

from . import page_call, post_calls, prices, restore_guard
from .base import CHANNEL_RE, MAX_SLUG, SLUG_RE
from .marker import ARTICLE_URL_MARK, article_link, channel_key, host_belongs, render_variant, sha256_text


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()

LOCK_CLASS = 95  # первое число pg_advisory_xact_lock(int, int): пространство блокировок публикатора
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
GIT_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
# пост мог выйти или вышел, или PR со статьей ждет слияния (awaiting, решение 131): новый текст не принимается
STARTED = ("publishing", "unknown", "published", "awaiting")


def _started(pub) -> bool:
    """Начатая строка: пост вышел или мог выйти (в том числе failed после unknown по решению человека)."""
    return pub is not None and (pub.status in STARTED or bool(pub.maybe_posted))


# после этих событий текст мог выложить человек: автоматике строку не возвращаем, иначе выйдет второй экземпляр
HANDED = ("manual_text_shown", "manual_published_undone")
DECIDED_PUBLISHED = "human:published"  # «Вышла» в «Ждет решения»: last_reason строки, которую решил человек


def _shown(db: Session, client_id, pub) -> bool:
    """Текст строки выдавали человеку кнопкой «Скопировать текст», или он уже отмечал ее «вышло» и отметку отменили."""
    return pub is not None and db.scalar(select(AuditLog.id).where(
        AuditLog.client_id == client_id, AuditLog.action.in_(HANDED),
        AuditLog.object_id == str(pub.id)).limit(1)) is not None


# каналы без адаптера, а ВКонтакте без разрешения на анонсы, публикует человек: кнопка «Скопировать текст» и отметка «вышло» (раздел 14.1)
MANUAL_CHANNELS = ("max", "vk", "ok", "dzen")
# автослияние PR статьи (Issue #755): отказов GitHub на раунд до решения человека. MERGE_STOPPED (больше любого счета)
# ставит остановка автослияния импортом (статью сняли или изменили в main, пока публикация начата): дальше PR сливает
# только владелец сайта. Счет отказов обнуляет новый захват, а остановку снимает только новый принятый импорт статьи
MERGE_TRIES = 3
MERGE_STOPPED = 100
ROLES = ("client", "admin", "system")


class ContentError(ValueError):
    pass


def lock_client(db: Session, client_id) -> None:
    """Блокировка клиента до конца транзакции. Совпадение hashtext у двух клиентов только лишний раз их упорядочит."""
    db.execute(text("SELECT pg_advisory_xact_lock(:cls, hashtext(:cid))"), {"cls": LOCK_CLASS, "cid": str(client_id)})


def lock_clients(db: Session, client_ids) -> None:
    """Несколько клиентов в одной транзакции: всегда по возрастанию id, иначе встречные транзакции ждут друг друга."""
    for client_id in sorted({str(c) for c in client_ids}):
        lock_client(db, client_id)


def audit(db: Session, client_id, action: str, *, role: str, user_id=None, object_id="", now: datetime,
          **detail) -> None:
    if role not in ROLES:
        raise ContentError("роль")
    db.add(AuditLog(client_id=client_id, actor_user_id=user_id, actor_role=role, action=action,
                    object_id=str(object_id), detail=detail, created_at=now))


# ---------- импорт ----------

@dataclass(frozen=True)
class ImportedVariant:
    channel: str
    body: str            # текст варианта с одной меткой {{article_url}}
    content_sha256: str  # sha256 файла варианта
    format: str | None = None  # формат поста из карточки варианта (docs/SOCIAL-POSTS.md)
    cover: str | None = None  # обложка поста «предмет: слова» (covers.py)


@dataclass(frozen=True)
class ImportedMedia:
    """Картинка версии статьи (Issue #806): файл из `<stem>.media/` с ролью и подписью. Проверена `media.inspect`."""
    name: str
    role: str            # inline или cover
    alt: str
    mime: str
    width: int
    height: int
    size: int
    sha256: str
    data: bytes = field(repr=False)


@dataclass(frozen=True)
class ImportedArticle:
    slug: str
    title: str
    html: str            # HTML статьи, одинаковый для людей и роботов
    content_sha256: str  # sha256 файла статьи в main
    merge_sha: str       # коммит main, из которого импортировали (ech или ech-content, решение 83)
    brief_sha: str = ""
    pr_number: int | None = None
    meta_description: str = ""  # description из front matter (до 300 символов); часть файла, значит часть content_sha256
    variants: tuple[ImportedVariant, ...] = field(default_factory=tuple)
    publish_after: datetime | None = None  # дата календаря (`date` статьи, начало дня по Москве); пусто: как позволит предел
    body_md: str = ""    # текст статьи после front matter, как в файле (каналы, где тело уходит в markdown)
    media: tuple[ImportedMedia, ...] = field(default_factory=tuple)  # картинки версии (Issue #806)
    ymyl: str = ""       # категория карточки; автоматически принимается только «нет», пусто решает клиент
    segment: str = ""    # отрасль покупателя, если это страница под отрасль (docs/STRATEGY.md, раздел 5а)

    def __post_init__(self):
        if not SLUG_RE.match(self.slug) or len(self.slug) > MAX_SLUG:
            raise ContentError("slug")
        if not self.title.strip() or not self.html.strip() or len(self.title) > 300:
            raise ContentError("заголовок и текст")
        if len(self.meta_description) > 300:
            raise ContentError("описание длиннее 300 символов")
        if not SHA_RE.match(self.content_sha256) or not GIT_SHA_RE.match(self.merge_sha):
            raise ContentError("хеш статьи или коммита")
        if self.publish_after is not None and self.publish_after.tzinfo is None:
            raise ContentError("дата публикации без часового пояса")
        channels = [v.channel for v in self.variants]
        if len(set(channels)) != len(channels):
            raise ContentError("канал повторяется")
        keys = [(m.name, m.role) for m in self.media]
        if len(set(keys)) != len(keys) or any(m.role not in ("inline", "cover") for m in self.media):
            raise ContentError("картинки: имя и роль повторяются или роль неверна")
        for v in self.variants:
            if v.channel == "site" or not CHANNEL_RE.match(v.channel) or not SHA_RE.match(v.content_sha256):
                raise ContentError("вариант: канал или хеш")
            if v.body.count(ARTICLE_URL_MARK) != 1:
                raise ContentError("вариант: нужна ровно одна метка {{article_url}}")


@dataclass(frozen=True)
class ImportResult:
    status: str          # created, unchanged, updated, readmitted, refused, withdrawn, skipped
    article_id: uuid.UUID | None = None
    reason: str = ""
    refused_channels: tuple[str, ...] = ()


def _pub(db, article_id, channel):
    return db.scalar(select(Publication).where(Publication.article_id == article_id, Publication.channel == channel))


def site_started(db, article_id) -> bool:
    """Выход статьи на сайт начат: снимать согласование поздно."""
    return _started(_pub(db, article_id, "site"))


# ссылка статьи на страницу своего сайта, которой нет (решение 1951): статья ждет, затем ее отдают человеку
DEAD_LINK, DEAD_LINK_STOP = "dead_link", "dead_link_stop"


def _link_stands(pub: Publication | None) -> bool:
    return pub is not None and (pub.last_reason or "").split(": ", 1)[0] in (DEAD_LINK, DEAD_LINK_STOP)


def forget_dead_link(pub: Publication | None) -> None:
    """Файл статьи сменился: прежняя мертвая ссылка его не держит, повтор человеком не нужен. Начатую не трогаем."""
    if pub is None or _started(pub) or not _link_stands(pub):
        return
    pub.status, pub.last_reason, pub.not_before = "pending", "", None
    pub.page_checks, pub.needs_human, pub.alert_pending = 0, False, False


def file_sha(article=Article):
    """Хеш файла в репозитории. У статьи, которую переделал клиент, свой content_sha256 (rewrite_site.py)."""
    return func.coalesce(article.source_sha256, article.content_sha256)


def out_of_reach(db: Session, client_id, article_id) -> bool:
    """Статью уже не остановить: выход на сайт начат или ее текст выдан человеку для ручной публикации."""
    site = _pub(db, article_id, "site")
    return _started(site) or _shown(db, client_id, site)


def _price_sha(db: Session, client_id, item) -> str | None:
    """Отпечаток цен для принимаемого файла (prices.py). item: ImportedArticle или разобранный файл импорта. Посты
    каналов считаются отдельно (`_post_sha`): пост с прежней ценой статью без цен не держит."""
    description = getattr(item, "meta_description", None) or getattr(item, "description", "")
    return prices.sha_for(db, client_id, item.title, description, item.body_md or item.html)


def _post_sha(db: Session, client_id, post, art) -> str | None:
    """Пост берут из слов статьи, и приходит он в том числе после смены брифа (решение 1753): верны для него те же цены,
    что для статьи. Статья о ценах не говорит: цены этого дня."""
    sha = prices.sha_for(db, client_id, post.body, post.cover)
    return art.price_sha if sha and art.price_sha else sha


def note_prices(db: Session, client_id, art, item) -> None:
    """Статья и посты в очереди приняты до миграции 0170: берем цены этого дня, согласование не трогаем. Начатое не
    меняем. Вышедшей статье отпечаток тоже нужен: по нему ее находит следующая смена цен (old_prices.py)."""
    site = _pub(db, art.id, "site")
    if art.price_sha is None and (not _started(site) or site.status == "published"):
        art.price_sha = _price_sha(db, client_id, item)
    posts = {v.channel: v for v in item.variants}
    for var in db.scalars(select(ArticleVariant).where(ArticleVariant.article_id == art.id,
                                                       ArticleVariant.price_sha.is_(None))).all():
        new = posts.get(var.channel)
        if new is not None and new.content_sha256 == var.content_sha256 and not _started(_pub(db, art.id, var.channel)):
            var.price_sha = _post_sha(db, client_id, new, art)


def import_article(db: Session, client_id, item: ImportedArticle, *, now: datetime) -> ImportResult:
    """Правила раздела 6 CONTENT-QUALITY.md: тот же хеш ничего не делает; другой хеш до публикации возвращает статью
    в in_review и сбрасывает согласование статьи и всех вариантов; статья в publishing, unknown или published новый
    хеш не принимает. Вариант с новым хешем сбрасывает только себя и не принимается, если его канал уже начат."""
    lock_client(db, client_id)
    # блокировка строки запрета до правок строк: тот же порядок, что у включения запрета (запрет, затем строки)
    art = db.scalar(select(Article).where(Article.client_id == client_id, Article.slug == item.slug))
    need_check = restore_guard.new_rows_need_check(db, client_id, item.slug, item.publish_after,
                                                   art.created_at if art is not None else None)
    if art is None:
        # тот же файл байт в байт под другим slug (файл вышедшей или уходящей статьи переименовали): новая статья
        # вышла бы второй записью с тем же текстом; отказ, решает человек (Issue #619)
        twin = db.scalar(select(Article.id).join(Publication, (Publication.article_id == Article.id)
                                                 & (Publication.channel == "site"))
                         .where(Article.client_id == client_id, Article.slug != item.slug,
                                file_sha(Article) == item.content_sha256,
                                Publication.status.in_(STARTED) | Publication.maybe_posted.is_(True)).limit(1))
        if twin is not None:
            return ImportResult("refused", None, "same_text_started")
        art = Article(id=uuid.uuid4(), client_id=client_id, slug=item.slug, title=item.title, html=item.html,
                      body_md=item.body_md,
                      html_sha256=sha256_text(item.html), content_sha256=item.content_sha256, status="in_review", brief_sha=item.brief_sha,
                      meta_description=item.meta_description, segment=item.segment,
                      pr_number=item.pr_number, merge_sha=item.merge_sha, source="import",
                      publish_after=item.publish_after, price_sha=_price_sha(db, client_id, item), created_at=now,
                      updated_at=now)
        db.add(art)
        db.flush()
        _put_media(db, client_id, art.id, item.media, now)
        db.add(Publication(client_id=client_id, article_id=art.id, channel="site", mode="auto",
                           idempotency_key=channel_key(client_id, art.id, "site"), status="pending",
                           attempts=0, auto_retries_from_unknown=0, last_reason="", needs_human=False,
                           alert_pending=False, restore_check=need_check,
                           created_at=now, updated_at=now))
        audit(db, client_id, "article_imported", role="system", object_id=art.id, now=now, sha=item.content_sha256,
              merge_sha=item.merge_sha, ymyl=item.ymyl)
        if restore_guard.was_unaccepted(db, client_id, item.slug):  # решение клиента могло пропасть вместе с базой
            audit(db, client_id, restore_guard.CLIENT_DECIDES, role="system", object_id=art.id, now=now)
        refused = _sync_variants(db, client_id, art, item, now, article_changed=False, need_check=need_check)
        return ImportResult("created", art.id, refused_channels=refused)

    site = _pub(db, art.id, "site")
    if not _started(site) and _kept_by_client(db, art, item, now):  # статью переделал клиент (rewrite_site.py)
        return ImportResult("unchanged", art.id, refused_channels=_sync_variants(
            db, client_id, art, item, now, article_changed=False, need_check=need_check))
    # цены сменились, и статью клиента сняли: тот же файл приняли заново, его текст и берем, иначе она снималась бы снова
    article_changed = (art.source_sha256 or art.content_sha256) != item.content_sha256 or (
        art.source_sha256 is not None and art.withdrawn_at is not None and prices.changed(db, art))
    if article_changed:
        if _started(site):
            _stop_auto_merge(db, client_id, site, now, "article_changed")
            return ImportResult("refused", art.id, "article_%s" % site.status)
        audit(db, client_id, "article_content_changed", role="system", object_id=art.id, now=now,
              old_sha=art.content_sha256, new_sha=item.content_sha256, approval_reset=art.approved_sha256 is not None,
              merge_sha=item.merge_sha, ymyl=item.ymyl)
        art.title, art.html, art.content_sha256, art.source_sha256 = item.title, item.html, item.content_sha256, None
        art.body_md = item.body_md
        _put_media(db, client_id, art.id, item.media, now)
        art.meta_description, art.segment = item.meta_description, item.segment
        art.html_sha256 = sha256_text(item.html)
        art.brief_sha, art.pr_number, art.merge_sha = item.brief_sha, item.pr_number, item.merge_sha
        art.approved_sha256, art.approved_at, art.approved_by = None, None, None
        art.publish_after, art.price_sha = item.publish_after, _price_sha(db, client_id, item)
        art.status, art.updated_at = "in_review", now
        forget_dead_link(site)
    elif art.source_sha256 is None:
        if art.body_md != item.body_md:
            art.body_md = item.body_md  # статья импортирована до миграции 0073: тот же файл, тот же хеш, текст для каналов дописан
        if _media_differs(db, client_id, art.id, item.media):
            # тот же хеш, а набор картинок в базе другой (строки потеряны, например откатом миграции 0073): хеш версии
            # включает картинки, значит в main те же файлы; восстанавливаем строки, согласование не трогаем
            _put_media(db, client_id, art.id, item.media, now)
        if item.ymyl and not _version_recorded(db, art):
            # версию приняли, когда журнал не хранил категорию или коммит: файл в main тот же, дописываем
            audit(db, client_id, VERSION_RECORDED, role="system", object_id=art.id, now=now, sha=art.content_sha256,
                  merge_sha=art.merge_sha, ymyl=item.ymyl)
        if art.withdrawn_at is not None:  # статью приняли заново: сверяем с ценами этого дня
            art.price_sha = _price_sha(db, client_id, item)
        else:
            note_prices(db, client_id, art, item)
    readmitted = art.withdrawn_at is not None
    if site is not None and (site.merge_tries or 0) >= MERGE_STOPPED and (article_changed or readmitted):
        site.merge_tries = 0  # новый текст принят (публикация не начата): автослияние снова возможно
    if readmitted:  # новый подтвержденный импорт (в том числе тех же байтов) возвращает право на согласование
        art.withdrawn_at, art.updated_at = None, now
        audit(db, client_id, "article_readmitted", role="system", object_id=art.id, now=now, sha=item.content_sha256,
              merge_sha=item.merge_sha)
    refused = _sync_variants(db, client_id, art, item, now, article_changed=article_changed, need_check=need_check)
    if article_changed:
        return ImportResult("updated", art.id, refused_channels=refused)
    if refused:  # вариант в начатом канале не принят: нужен человек, код выхода 3, как и без снятия
        return ImportResult("refused", art.id, "variant_started", refused)
    if readmitted:
        return ImportResult("readmitted", art.id, "withdrawn")
    return ImportResult("unchanged", art.id)


def _kept_by_client(db: Session, art: Article, item, now: datetime) -> bool:
    """Файл из репозитория не заменяет текст, который переделал клиент. Статью сняли, клиент попросил правки у нас
    или сменились цены: новую версию берем, прежняя правка клиента устарела (в версиях она остается). То же, когда статья
    стоит из-за мертвой ссылки: сам клиент ссылку убрать не может (rewrite_site.problems)."""
    if art.source_sha256 is None or art.withdrawn_at is not None or art.status not in ("in_review", "approved"):
        return False
    if art.source_sha256 != item.content_sha256:
        if prices.changed(db, art) or _link_stands(_pub(db, art.id, "site")):
            return False
        art.source_sha256, art.publish_after = item.content_sha256, item.publish_after
        audit(db, art.client_id, "article_kept_by_client", role="system", object_id=art.id, now=now,
              new_sha=item.content_sha256, merge_sha=item.merge_sha)
    return True


# событие журнала: категория и коммит версии, принятой раньше, чем журнал стал их хранить (решение 1364)
VERSION_RECORDED = "article_version_recorded"
VERSION_EVENTS = ("article_imported", "article_content_changed", VERSION_RECORDED)


def version_record():
    """Условие на AuditLog: запись импорта о нынешней версии статьи с ее коммитом main (первый импорт, новый текст или
    дописанная позже)."""
    sha = case((AuditLog.action == "article_content_changed", AuditLog.detail["new_sha"].as_string()),
               else_=AuditLog.detail["sha"].as_string())
    return and_(
        AuditLog.client_id == Article.client_id, AuditLog.object_id == cast(Article.id, String),
        AuditLog.actor_role == "system",
        AuditLog.action.in_(VERSION_EVENTS),
        sha == Article.content_sha256, AuditLog.detail["merge_sha"].as_string() == Article.merge_sha)


def _version_recorded(db: Session, art) -> bool:
    return db.scalar(select(AuditLog.id).join(Article, version_record()).where(
        Article.id == art.id, AuditLog.detail["ymyl"].as_string() != "").limit(1)) is not None


def _put_media(db: Session, client_id, article_id, media: tuple[ImportedMedia, ...], now: datetime) -> None:
    """Картинки версии статьи заменяются целиком (новая версия или первая): старые строки удаляются, новые пишутся в той же
    транзакции, что статья. Хеш байтов считается заново: строка не принимается, если байты не совпали с sha256 импорта."""
    db.execute(delete(ArticleMedia).where(ArticleMedia.article_id == article_id, ArticleMedia.client_id == client_id))
    for m in media:
        if sha256_bytes(m.data) != m.sha256 or len(m.data) != m.size:
            raise ContentError("картинка %s: байты не совпали с хешем" % m.name)
        db.add(ArticleMedia(article_id=article_id, client_id=client_id, name=m.name, role=m.role, mime=m.mime,
                            width=m.width, height=m.height, size=m.size, sha256=m.sha256, alt=m.alt, data=m.data,
                            created_at=now))


def _media_differs(db: Session, client_id, article_id, media: tuple[ImportedMedia, ...]) -> bool:
    have = {(r[0], r[1], r[2], r[3]) for r in db.execute(
        select(ArticleMedia.name, ArticleMedia.role, ArticleMedia.sha256, ArticleMedia.alt)
        .where(ArticleMedia.article_id == article_id, ArticleMedia.client_id == client_id)).all()}
    return have != {(m.name, m.role, m.sha256, m.alt) for m in media}


def _stop_auto_merge(db: Session, client_id, site, now: datetime, reason: str) -> None:
    """Начатую публикацию импорт не трогает, но автослияние ее PR останавливается: в main статья снята или стала
    другой, а в PR прежний текст. Слить его теперь может только владелец сайта (как без согласия). Слитый или вышедший
    PR это не меняет. Остановку не снимают ни автоматический повторный захват (после unknown или NotSent PR откроется
    с прежним текстом), ни повтор человеком: только новый принятый импорт статьи (`import_article`)."""
    if site.status not in ("publishing", "awaiting", "unknown") or (site.merge_tries or 0) >= MERGE_STOPPED:
        return
    site.merge_tries = MERGE_STOPPED
    if site.status == "awaiting" and site.last_reason in ("awaiting_merge", "auto_merge_wait", "auto_merge_refused",
                                                              "index_share_hold"):
        site.last_reason = "auto_merge_stopped"
    site.updated_at = now
    audit(db, client_id, "auto_merge_stopped", role="system", object_id=site.id, now=now, reason=reason)


WITHDRAW_REASONS = {"draft": "draft_in_main", "file_removed": "file_removed_from_main", "month_cap": "month_cap",
                    "brief_stale": "brief_stale", "price_changed": "price_changed"}  # причина снятия -> запись в журнале


def withdraw_article(db: Session, client_id, slug: str, *, now: datetime, reason: str = "draft") -> ImportResult:
    """В main у статьи `status: draft` (reason `draft`) или файла статьи в полном снимке каталога клиента больше нет
    (reason `file_removed`, Issue #619, аудит A12-01): прежняя согласованная версия больше не опубликована в main. То же, когда
    в main другая версия статьи, но принять ее нельзя: нет места в месяце (`month_cap`) или она написана не по текущему
    брифу (`brief_stale`), и когда в брифе сменились цены (`price_changed`, prices.py): прежний текст выйти не должен. Пока публикация сайта
    не начата, у статьи ставится признак снятия `withdrawn_at`, согласование статьи и ее вариантов снимается (статья в
    in_review, событие в журнале), так что публикатор ее не берет. Пока признак стоит, статью нельзя согласовать
    (`approve_article`, `approve_variant`) и взять в публикацию (захват), даже если хеш содержимого прежний: право
    возвращает только новый подтвержденный импорт (`import_article`), в том числе тех же байтов (решение 84).
    Начатую публикацию не трогаем: отказ с причиной, дальше решает человек. Нет строки: ничего."""
    if reason not in WITHDRAW_REASONS:
        raise ContentError("причина снятия")
    kind = "draft" if reason == "month_cap" else reason  # month_cap: итог как у черновика, импорт сам переименует причину
    lock_client(db, client_id)
    art = db.scalar(select(Article).where(Article.client_id == client_id, Article.slug == slug))
    if art is None:
        return ImportResult("skipped", None, kind)
    site = _pub(db, art.id, "site")
    if reason == "file_removed" and site is not None and site.status == "published":
        return _file_removed_published(db, client_id, art, now)
    if _started(site):
        _stop_auto_merge(db, client_id, site, now, WITHDRAW_REASONS[reason])
        return ImportResult("refused", art.id, "%s_article_%s" % (kind, site.status))
    variants = [v for v in db.scalars(select(ArticleVariant).where(ArticleVariant.article_id == art.id))
                if v.approved_sha256 is not None and not _started(_pub(db, art.id, v.channel))]
    if art.withdrawn_at is not None and art.approved_sha256 is None and art.status != "approved" and not variants:
        # снята из-за цен, а теперь и по другой причине: без этой записи система приняла бы ее снова, как только цены
        # вернут (service_publication.acceptable)
        if reason != "price_changed" and db.scalar(
                select(AuditLog.detail["reason"].as_string()).where(
                    AuditLog.client_id == client_id, AuditLog.object_id == str(art.id),
                    AuditLog.action == "article_withdrawn").order_by(AuditLog.id.desc()).limit(1)) == "price_changed":
            audit(db, client_id, "article_withdrawn", role="system", object_id=art.id, now=now,
                  reason=WITHDRAW_REASONS[reason], was_approved=False)
        return ImportResult("skipped", art.id, kind)
    was_approved = art.approved_sha256 is not None or art.status == "approved"
    art.withdrawn_at = art.withdrawn_at or now
    art.approved_sha256, art.approved_at, art.approved_by = None, None, None
    if art.status == "approved":
        art.status = "in_review"
    art.updated_at = now
    for v in variants:
        v.approved_sha256, v.approved_at, v.approved_by, v.updated_at = None, None, None, now
    audit(db, client_id, "article_withdrawn", role="system", object_id=art.id, now=now, reason=WITHDRAW_REASONS[reason],
          was_approved=was_approved)
    return ImportResult("withdrawn", art.id, kind)


PUBLISHED_FILE_REMOVED = "article_file_removed_published"  # событие: файла вышедшей статьи нет в main (Issue #619)
FILE_RETURNED = "article_file_returned"  # событие: файл вышедшей статьи снова в main (Issue #707)


def published_file_gone():
    """Условие на Article: файл вышедшей статьи убрали из main и не вернули (решает последнее из двух событий)."""
    return select(AuditLog.action).where(
        AuditLog.client_id == Article.client_id, AuditLog.object_id == cast(Article.id, String),
        AuditLog.action.in_((PUBLISHED_FILE_REMOVED, FILE_RETURNED))
    ).order_by(AuditLog.id.desc()).limit(1).correlate(Article).scalar_subquery() == PUBLISHED_FILE_REMOVED


def is_file_gone(db: Session, client_id, article_id) -> bool:
    return db.scalar(select(Article.id).where(Article.id == article_id, Article.client_id == client_id,
                                              published_file_gone())) is not None


def files_returned(db: Session, client_id, present: set[str], now: datetime) -> None:
    """Файлы вышедших статей снова в main (present: slug файлов снимка): о следующем удалении или переименовании скажем
    заново (Issue #707). Сам возврат отказа не дает: на сайте ничего не меняется."""
    lock_client(db, client_id)
    for article_id in db.scalars(select(Article.id).where(Article.client_id == client_id, Article.slug.in_(present),
                                                          published_file_gone()).order_by(Article.id)).all():
        audit(db, client_id, FILE_RETURNED, role="system", object_id=article_id, now=now)


def _file_removed_published(db: Session, client_id, art, now: datetime) -> ImportResult:
    """Файла вышедшей статьи нет в main (удалили или переименовали). С площадки ее никто не снимает, но человек должен
    узнать: переименование вышедшей это кандидат во вторую публикацию того же текста, а удаление значит «тему сняли».
    Первый такой импорт дает отказ (код 3) и событие в журнале, следующие молча пропускаются, чтобы не краснел каждый
    импорт. Файл вернули и убрали снова: это новое событие и новый отказ (`files_returned`). Согласование не начатых
    вариантов каналов снимается (анонс снятой темы не уходит), и пока файла нет, согласовать их нельзя
    (`approve_variant`). Признак `withdrawn_at` не ставится: вышедшая статья остается в счетчиках пакета, результатах и
    блоге."""
    variants = [v for v in db.scalars(select(ArticleVariant).where(ArticleVariant.article_id == art.id))
                if v.approved_sha256 is not None and not _started(_pub(db, art.id, v.channel))]
    for v in variants:
        v.approved_sha256, v.approved_at, v.approved_by, v.updated_at = None, None, None, now
    if is_file_gone(db, client_id, art.id) and not variants:
        return ImportResult("skipped", art.id, "file_removed_article_published")
    audit(db, client_id, PUBLISHED_FILE_REMOVED, role="system", object_id=art.id, now=now,
          variants_reset=[v.channel for v in variants])
    return ImportResult("refused", art.id, "file_removed_article_published")


def _sync_variants(db, client_id, art, item, now, *, article_changed, need_check) -> tuple[str, ...]:
    refused = []
    manual_check = need_check and restore_guard.asks_manual(db)
    current = {v.channel: v for v in db.scalars(select(ArticleVariant).where(ArticleVariant.article_id == art.id))}
    wanted = {v.channel: v for v in item.variants}
    for channel, var in current.items():
        pub = _pub(db, art.id, channel)
        started = _started(pub)
        if var.edited_at is not None:
            # текст переделал клиент (rewrite.py): файл из репозитория его не заменяет. Статья сменилась: пусть сверит снова
            if article_changed and not started and var.approved_sha256 is not None:
                var.approved_sha256, var.approved_at, var.approved_by, var.updated_at = None, None, None, now
            continue
        if var.origin == "auto":
            # анонс собрал сервер (crosspost.py), в репозитории статей его нет. Пока он ждет, готовый анонс из репозитория
            # его заменяет, а новый текст статьи снимает; отправленный не меняется, и это не отказ импорта
            if channel in wanted and not started:
                new = wanted[channel]
                var.origin, var.body, var.body_sha256 = "import", new.body, sha256_text(new.body)
                var.format, var.cover, var.price_sha = new.format, new.cover, _post_sha(db, client_id, new, art)
                var.content_sha256, var.updated_at = new.content_sha256, now
                var.approved_sha256, var.approved_at, var.approved_by = None, None, None
                audit(db, client_id, "variant_imported", role="system", object_id=var.id, now=now, channel=channel)
            elif article_changed and not started:
                db.execute(delete(Publication).where(Publication.variant_id == var.id))
                db.delete(var)
            continue
        if channel not in wanted:
            if started:
                refused.append(channel)
                continue
            if _shown(db, client_id, pub):
                continue  # человек получил текст и мог его выложить: без строки сервер собрал бы второй анонс
            db.execute(delete(Publication).where(Publication.variant_id == var.id))
            db.delete(var)
            audit(db, client_id, "variant_removed", role="system", object_id=var.id, now=now, channel=channel)
            continue
        new = wanted[channel]
        if new.content_sha256 != var.content_sha256:
            if started:
                refused.append(channel)
                continue
            var.body, var.body_sha256, var.content_sha256 = new.body, sha256_text(new.body), new.content_sha256
            var.format, var.cover, var.price_sha = new.format, new.cover, _post_sha(db, client_id, new, art)
            var.approved_sha256, var.approved_at, var.approved_by, var.updated_at = None, None, None, now
            audit(db, client_id, "variant_content_changed", role="system", object_id=var.id, now=now, channel=channel)
        elif article_changed and var.approved_sha256 is not None and not started:
            # факты варианта взяты из статьи: новый текст статьи снимает согласование вариантов (14.6)
            var.approved_sha256, var.approved_at, var.approved_by, var.updated_at = None, None, None, now
        if not started and new.content_sha256 == var.content_sha256 and var.price_sha is None:
            # пост принят до миграции 0170. Готовый отпечаток у прежнего файла не меняем и с новой статьей: цены в нем прежние
            var.price_sha = _post_sha(db, client_id, new, art)
        if not started and (var.format, var.cover) != (new.format, new.cover):
            # файл прежний, а прежний релиз сервера этих полей или предмета не знал: согласовали этот же файл
            var.format, var.cover, var.updated_at = new.format, new.cover, now
    for channel, new in wanted.items():
        if channel in current:
            continue
        var = ArticleVariant(id=uuid.uuid4(), client_id=client_id, article_id=art.id, channel=channel, body=new.body,
                             body_sha256=sha256_text(new.body), content_sha256=new.content_sha256, format=new.format, cover=new.cover,
                             price_sha=_post_sha(db, client_id, new, art), created_at=now, updated_at=now)
        db.add(var)
        db.flush()
        db.add(Publication(client_id=client_id, article_id=art.id, variant_id=var.id, channel=channel,
                           mode="manual" if channel in MANUAL_CHANNELS else "auto", idempotency_key=channel_key(client_id, art.id, channel), status="pending", attempts=0,
                           auto_retries_from_unknown=0, last_reason="", needs_human=False, alert_pending=False,
                           restore_check=manual_check if channel in MANUAL_CHANNELS else need_check,
                           created_at=now, updated_at=now))
        audit(db, client_id, "variant_imported", role="system", object_id=var.id, now=now, channel=channel)
    if manual_check and any(c in MANUAL_CHANNELS and c not in current for c in wanted):
        # сразу, а не проходом публикатора: иначе до него кабинет выдал бы текст поста, который мог выйти до аварии
        restore_guard.settle_manual(db, now, client_id)
    return tuple(sorted(refused))


# ---------- согласование ----------

def settle_offer(db: Session, article_id, channel: str) -> None:
    """Клиент решил о предложенном варианте (rewrite.offer): снимут согласие потом, прежний текст снова не предлагаем."""
    db.execute(update(DraftVersion).where(
        DraftVersion.article_id == article_id, DraftVersion.channel == channel, DraftVersion.base_state.is_not(None))
        .values(base_state=DraftVersion.base_state.op("||")(cast({"decided": True}, JSONB))))


def approve_article(db: Session, client_id, article_id, expected_sha256: str, *, user_id, role: str,
                    now: datetime) -> bool:
    """Согласует ровно ту версию, которую видел человек: expected_sha256 должен совпасть с текущим хешем. Снятую статью
    (`withdrawn_at`) не согласует, пока ее не вернет новый импорт (решение 84)."""
    lock_client(db, client_id)
    done = db.execute(
        update(Article)
        .where(Article.id == article_id, Article.client_id == client_id,
               Article.content_sha256 == expected_sha256, Article.status.in_(("in_review", "revision_requested")),
               Article.withdrawn_at.is_(None))
        .values(approved_sha256=Article.content_sha256, approved_at=now, approved_by=user_id, status="approved",
                updated_at=now)
    ).rowcount
    if done:
        settle_offer(db, article_id, "site")
        audit(db, client_id, "article_approved", role=role, user_id=user_id, object_id=article_id, now=now,
              sha=expected_sha256)
    return bool(done)


def _decline_article(db: Session, client_id, article_id, expected_sha256, status: str, action: str, comment: str, *,
                     user_id, role: str, now: datetime) -> bool:
    """Просьба о правках или отказ: только пока публикация сайта не начата. Согласование сбрасывается."""
    lock_client(db, client_id)
    site = _pub(db, article_id, "site")
    if _started(site):
        return False
    conds = [Article.id == article_id, Article.client_id == client_id,
             Article.status.in_(("in_review", "approved", "revision_requested"))]
    if expected_sha256 is not None:
        conds.append(Article.content_sha256 == expected_sha256)
    done = db.execute(
        update(Article).where(*conds)
        .values(approved_sha256=None, approved_at=None, approved_by=None, status=status,
                client_comment=comment.strip()[:2000], updated_at=now)
    ).rowcount
    if done:
        settle_offer(db, article_id, "site")
        # текст комментария в журнал не пишем (без текстов): только длина
        audit(db, client_id, action, role=role, user_id=user_id, object_id=article_id, now=now,
              comment_len=len(comment.strip()[:2000]))
    return bool(done)


def request_revision(db: Session, client_id, article_id, comment: str, *, user_id, role: str, now: datetime,
                     expected_sha256: str | None = None) -> bool:
    return _decline_article(db, client_id, article_id, expected_sha256, "revision_requested",
                            "article_revision_requested", comment, user_id=user_id, role=role, now=now)


def reject_article(db: Session, client_id, article_id, comment: str, *, user_id, role: str, now: datetime,
                   expected_sha256: str | None = None) -> bool:
    return _decline_article(db, client_id, article_id, expected_sha256, "rejected", "article_rejected", comment,
                            user_id=user_id, role=role, now=now)


def approve_variant(db: Session, client_id, article_id, channel: str, expected_sha256: str, *, user_id, role: str,
                    now: datetime) -> bool:
    lock_client(db, client_id)
    withdrawn = db.scalar(select(Article.withdrawn_at).where(Article.id == article_id, Article.client_id == client_id))
    if withdrawn is not None:  # снятая статья: варианты тоже не согласуются до нового импорта (решение 84)
        return False
    if is_file_gone(db, client_id, article_id):  # файла вышедшей статьи нет в main: анонс снятой темы не нужен (#707)
        return False
    done = db.execute(
        update(ArticleVariant)
        .where(ArticleVariant.article_id == article_id, ArticleVariant.client_id == client_id,
               ArticleVariant.channel == channel, ArticleVariant.content_sha256 == expected_sha256)
        .values(approved_sha256=ArticleVariant.content_sha256, approved_at=now, approved_by=user_id, updated_at=now)
    ).rowcount
    if done:
        audit(db, client_id, "variant_approved", role=role, user_id=user_id, object_id=article_id, now=now,
              channel=channel, sha=expected_sha256)
    return bool(done)


def decline_channel(db: Session, client_id, article_id, channel: str, *, user_id, role: str, now: datetime) -> bool:
    """«Не публиковать в этом канале»: строка канала удаляется, пока публикация не начата."""
    lock_client(db, client_id)
    done = db.execute(
        delete(Publication).where(Publication.client_id == client_id, Publication.article_id == article_id,
                                  Publication.channel == channel, Publication.channel != "site",
                                  Publication.status.in_(("pending", "failed")), Publication.maybe_posted.is_(False))
    ).rowcount
    if done:
        audit(db, client_id, "channel_declined", role=role, user_id=user_id, object_id=article_id, now=now,
              channel=channel)
    return bool(done)


# ---------- пауза клиента ----------

def set_pause(db: Session, client_id, *, user_id, role: str, reason: str, now: datetime) -> bool:
    if role not in ("client", "admin") or not reason.strip():
        raise ContentError("паузу ставит клиент или админ с причиной")
    lock_client(db, client_id)
    done = db.execute(
        update(Client).where(Client.id == client_id, Client.publishing_paused_at.is_(None))
        .values(publishing_paused_at=now, publishing_paused_reason=reason.strip()[:500], publishing_paused_by=user_id,
                publishing_paused_role=role)
    ).rowcount
    if done:
        audit(db, client_id, "publishing_paused", role=role, user_id=user_id, now=now, reason=reason.strip()[:500])
    return bool(done)


def clear_pause(db: Session, client_id, *, user_id, role: str, now: datetime) -> bool:
    """Снимает тот, кто ставил, или админ. Паузу админа клиент не снимает."""
    lock_client(db, client_id)
    client = db.get(Client, client_id, populate_existing=True)
    if client is None or client.publishing_paused_at is None:
        return False
    if role != "admin" and not (client.publishing_paused_role == "client" and client.publishing_paused_by == user_id):
        raise ContentError("паузу снимает тот, кто ставил, или админ")
    client.publishing_paused_at = None
    client.publishing_paused_reason = None
    client.publishing_paused_by = None
    client.publishing_paused_role = None
    audit(db, client_id, "publishing_resumed", role=role, user_id=user_id, now=now)
    return True


# ---------- решения человека ----------

def resolve_unknown(db: Session, client_id, publication_id, outcome: str, *, user_id, role: str, now: datetime,
                    url: str = "", confirmed: bool = False) -> bool:
    """Человек сверил площадку: published (нужен адрес поста), not_published (только с подтверждением: снова в очередь
    с новым запасом попыток) или failed. Чужие и уже решенные строки не трогаются."""
    if role not in ("client", "admin"):
        raise ContentError("решает человек")
    if outcome == "published" and not re.fullmatch(r"https://[^\s]{4,990}", url or ""):
        raise ContentError("нужен https-адрес поста")
    if outcome == "not_published" and not confirmed:
        raise ContentError("«не вышло» требует подтверждения: повтор создаст пост")
    values = {
        "published": dict(status="published", url=url, published_sha256=Publication.attempt_sha256, published_at=now),
        # перед повтором публикатор сверит площадку с автоматической сверкой: человек мог смотреть не туда
        "not_published": dict(status="pending", attempt_id=None, attempts=0, not_before=None,
                              auto_retries_from_unknown=0, page_checks=0, reconcile_first=True, reconcile_errors=0),
        "failed": dict(status="failed"),
    }.get(outcome)
    if values is None:
        raise ContentError("итог: published, not_published или failed")
    lock_client(db, client_id)
    done = db.execute(
        update(Publication).where(Publication.id == publication_id, Publication.client_id == client_id,
                                  Publication.status == "unknown")
        .values(needs_human=False, alert_pending=False, last_reason="human:" + outcome, updated_at=now, **values)
    ).rowcount
    if done:
        audit(db, client_id, "publication_resolved", role=role, user_id=user_id, object_id=publication_id, now=now,
              outcome=outcome)
    return bool(done)


def resolve_awaiting(db: Session, client_id, publication_id, outcome: str, *, user_id, role: str, now: datetime,
                     url: str = "") -> bool:
    """Человек решил строку awaiting (решение 131): published (страница вышла, нужен https-адрес, версия текста не
    подтверждена) или failed (не выйдет). Чужие и уже решенные строки не трогаются."""
    if role not in ("client", "admin"):
        raise ContentError("решает человек")
    if outcome == "published":
        if not re.fullmatch(r"https://[^\s]{4,990}", url or ""):
            raise ContentError("нужен https-адрес статьи")
        values = dict(status="published", url=url, published_sha256=None, published_at=now)
    elif outcome == "failed":
        values = dict(status="failed")
    else:
        raise ContentError("итог: published или failed")
    lock_client(db, client_id)
    done = db.execute(
        update(Publication).where(Publication.id == publication_id, Publication.client_id == client_id,
                                  Publication.status == "awaiting")
        .values(needs_human=False, alert_pending=False, reconcile_after=None, last_reason="human:" + outcome,
                updated_at=now, **values)
    ).rowcount
    if done:
        audit(db, client_id, "publication_resolved", role=role, user_id=user_id, object_id=publication_id, now=now,
              outcome=outcome, was="awaiting")
    return bool(done)


def retry_failed(db: Session, client_id, publication_id, *, user_id, role: str, now: datetime) -> bool:
    """Ручной повтор из failed после исправления причины. Сбрасывает площадку строки: подключение могли сменить."""
    if role not in ("client", "admin"):
        raise ContentError("повтор делает человек")
    lock_client(db, client_id)
    pub = db.scalar(select(Publication).where(Publication.id == publication_id, Publication.client_id == client_id)
                    .execution_options(populate_existing=True))
    if pub is not None and pub.status == "failed" and pub.last_reason == "price_changed":
        # человек узнал из причины, что цены сменились, и все же вернул текст: цены в нем он проверил (Issue #388)
        prices.confirm(db, db.get_one(Article, pub.article_id) if pub.channel == "site"
                       else db.get_one(ArticleVariant, pub.variant_id))
        db.flush()
    done = db.execute(
        update(Publication).where(Publication.id == publication_id, Publication.client_id == client_id,
                                  Publication.status == "failed")
        .values(status="pending", attempts=0, attempt_id=None, not_before=None, target=None,
                auto_retries_from_unknown=0, page_checks=0, needs_human=False, alert_pending=False,
                merge_tries=case((Publication.merge_tries >= MERGE_STOPPED, Publication.merge_tries), else_=0),
                last_reason="human:retry", reconcile_first=Publication.maybe_posted, reconcile_errors=0,
                # владелец сайта закрыл PR без слияния: повтор человеком идет новым раундом, новой веткой (решение 131)
                repo_round=case((Publication.last_reason.contains("pr_closed"), Publication.repo_round + 1),
                                else_=Publication.repo_round),
                updated_at=now)
    ).rowcount
    if done:
        audit(db, client_id, "publication_retry", role=role, user_id=user_id, object_id=publication_id, now=now)
    return bool(done)


class ManualError(ContentError):
    """Ручная публикация отказала: code идет в ответ кабинета, текст ошибки только для журнала и тестов."""

    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code


@dataclass(frozen=True)
class ManualMaterial:
    """Что человек копирует и от чего зависит отметка «вышло»: для сайта это согласованный html статьи, для канала
    вариант с подставленной ссылкой (раздел 14.6). sha256 пишется в published_sha256."""
    publication_id: uuid.UUID
    article_id: uuid.UUID
    channel: str
    title: str
    meta_description: str
    body: str
    sha256: str


MANUAL_ROW_CHANNELS = ("site",) + MANUAL_CHANNELS
# адрес вышедшего поста ручного канала должен быть на площадке этого канала (хост или его поддомен): ссылка из кабинета
# не должна вести на чужой сайт; полный список площадок расширяется решением, не вводом человека
CHANNEL_HOSTS = {"max": ("max.ru",), "vk": ("vk.com", "vk.ru"), "ok": ("ok.ru",),
                 "dzen": ("dzen.ru", "www.dzen.ru", "m.dzen.ru", "zen.yandex.ru")}
# статья, пост, короткое видео и видео Дзена
_DZEN_MATERIAL = re.compile(r"/(?:a|b|shorts|video/watch)/[A-Za-z0-9_-]+/?")
MAX_MANUAL_URL = 990


def channel_url_error(channel: str, url: str, hosts: dict = CHANNEL_HOSTS) -> str:
    """Почему адрес не годится для отметки «вышла» в канале, или пустая строка. Адрес уже прошел clean_manual_url.

    Дзен (решение 1266): нужен адрес самой публикации, а не канала или главной, на перечисленном хосте без поддоменов
    и порта. Наличие и содержание материала по сети не проверяются, их подтверждает человек."""
    if channel == "dzen":
        parts = urlsplit(url)
        if parts.netloc.lower() not in hosts["dzen"]:
            return "foreign_host"
        return "" if _DZEN_MATERIAL.fullmatch(parts.path) else "not_material"
    return "" if any(host_belongs(url, "https://" + h) for h in hosts.get(channel, ())) else "foreign_host"


def clean_manual_url(url) -> str:
    """Адрес вышедшего материала: только https, имя хоста, без логина и пароля, без пробелов и управляющих знаков.
    Ссылка потом показывается клиенту как гиперссылка, поэтому схема javascript: и подобное отсекаются здесь."""
    if not isinstance(url, str) or not (4 <= len(url) <= MAX_MANUAL_URL) or re.search(r"[\s\x00-\x1f\x7f\\]", url):
        raise ManualError("invalid_url", "нужен https-адрес поста без пробелов и обратной косой черты")
    try:
        parts = urlsplit(url)
        if not parts.netloc.isascii():  # хост только в виде punycode: иначе проверка домена и браузер читают его по-разному
            raise ManualError("invalid_url", "хост адреса должен быть в ASCII")
        host = parts.hostname or ""
        _ = parts.port  # неверный порт поднимает ValueError
    except ValueError:
        raise ManualError("invalid_url", "адрес не разобран") from None
    if parts.scheme != "https" or not host or "." not in host or parts.username is not None \
            or parts.password is not None:
        raise ManualError("invalid_url", "нужен https-адрес поста без логина и пароля")
    return url


def client_paused(db: Session, client_id) -> bool:
    client = db.get(Client, client_id, populate_existing=True)
    return client is None or client.publishing_paused_at is not None


def require_serving(db: Session, client_id, now: datetime | None = None) -> None:
    """Остановка клиента по заявке на удаление или статусу (service_hold, #627): ручная публикация закрыта так же, как
    ручной паузой: ни взять строку, ни выдать текст, ни отметить «Вышло»."""
    if service_hold.service_hold(db, client_id, now) is not None:
        raise ManualError("service_hold", "работа с клиентом остановлена")


def _manual_row(db: Session, client_id, publication_id):
    pub = db.scalar(select(Publication).where(Publication.id == publication_id, Publication.client_id == client_id,
                                              Publication.channel.in_(MANUAL_ROW_CHANNELS))
                    .execution_options(populate_existing=True))
    if pub is None:
        raise ManualError("not_found", "нет строки ручной публикации")
    art = db.scalar(select(Article).where(Article.id == pub.article_id, Article.client_id == client_id)
                    .execution_options(populate_existing=True))
    if art is None:
        raise ManualError("not_found", "нет статьи")
    return pub, art


def article_ready(art: Article) -> None:
    """Те же условия статьи, что у публикатора (`_work_filter`): согласована именно эта версия, статью не сняли."""
    if art.withdrawn_at is not None:
        raise ManualError("withdrawn", "статья снята")
    if art.status != "approved" or art.approved_sha256 is None or art.approved_sha256 != art.content_sha256:
        raise ManualError("not_approved", "статья не согласована")
    if art.publish_after is not None and art.publish_after > utcnow():
        raise ManualError("not_due", "дата выхода статьи по календарю еще не наступила")


def prices_ready(db: Session, row: Article | ArticleVariant) -> None:
    """Статью или пост с прежней ценой человеку не выдаем, как и не отправляем сами (Issue #388)."""
    if prices.changed(db, row):
        raise ManualError("price_changed", "цены в брифе сменились после приема текста")


def site_ready(db: Session, client_id, art: Article, *, sealing: bool = False) -> None:
    """Условия строки сайта, общие для `take` и выдачи текста: тот же стоп исходного среза, что у публикатора
    (решение 85, `site_baseline.publish_gate`), и запрет отправки после восстановления базы (решение 86): пока он
    действует, публикатор ничего не шлет, и человек тоже не должен. Хеш текста сверяется с импортом.
    sealing: среза нет, но система снимет его сама при нажатии (`site_baseline.manual_state`)."""
    from echo_api import site_baseline  # внутри функции: site_baseline сам импортирует этот модуль

    if restore_guard.is_held(db):
        raise ManualError("restore_hold", "после восстановления базы действует запрет публикации")
    gate = site_baseline.publish_gate(db, client_id)
    if gate is not None and not sealing:
        raise ManualError(gate, "нет запечатанного исходного среза показателей сайта")
    if sha256_text(art.html) != art.html_sha256:
        raise ManualError("text_changed", "текст статьи изменен мимо импорта")
    if " src=\"echo-media:" in art.html or db.scalar(select(ArticleMedia.name).where(
            ArticleMedia.article_id == art.id, ArticleMedia.client_id == client_id).limit(1)) is not None:
        # у статьи есть картинки: «Скопировать текст» отдал бы ссылки echo-media:, на сайте клиента их нет (решение 812)
        raise ManualError("media_manual_unsupported", "у статьи есть картинки: вручную их не выложить, нужна площадка с картинками")


def _take_baseline(db: Session, client_id, art: Article, now: datetime) -> None:
    """Срез «до» перед ручным выходом на сайт, если его еще нет. Печать навсегда, поэтому зовется последним."""
    from echo_api import site_baseline  # внутри функции: site_baseline сам импортирует этот модуль

    if site_baseline.auto_seal(db, client_id, now) == "wait":
        raise ManualError("baseline_wait", "ждем числа сайта для исходного среза")
    site_ready(db, client_id, art)


def manual_material(db: Session, client_id, publication_id, *, secret: bytes | None,
                    sealing: bool = False) -> ManualMaterial:
    """Текст для кнопки «Скопировать текст»: ровно тот, что ушел бы автоматически (раздел 14.6). Отказ при паузе клиента
    проверяется здесь, в коде, а не только скрытием кнопки. Строка сайта показывает текст, только если ее взяли на ручную
    публикацию (`take_manual`): иначе ее заберет публикатор и выйдет дубль. sealing: как у `site_ready`, нужен строке,
    взятой до переезда клиента на другой домен (Issue #401)."""
    pub, art = _manual_row(db, client_id, publication_id)
    if pub.mode != "manual":
        raise ManualError("not_manual", "строка публикуется автоматически")
    if client_paused(db, client_id):
        raise ManualError("paused", "публикации клиента на паузе")
    require_serving(db, client_id)
    if pub.status != "pending":
        raise ManualError("not_pending", "строка уже не ждет публикации")
    article_ready(art)
    shown = _shown(db, client_id, pub)  # текст уже у человека и мог выйти: отметить «вышло» можно и после смены цен
    if pub.channel == "site":
        if not shown:
            prices_ready(db, art)
        site_ready(db, client_id, art, sealing=sealing)  # срез, запрет после восстановления, хеш текста: те же условия, что у take
        # подпись после согласованного текста; sha256 это версия статьи, поэтому без подписи
        call = pub.call_text if shown else page_call.stamp(db, art, pub)["call_text"]
        body = art.html + ("\n" + page_call.as_html(call) if call else "")
        return ManualMaterial(pub.id, art.id, "site", art.title, art.meta_description, body, art.html_sha256)
    var = db.get(ArticleVariant, pub.variant_id)
    site = db.scalar(select(Publication).where(Publication.article_id == pub.article_id, Publication.channel == "site"))
    site_url = db.scalar(select(Site.url).where(Site.client_id == client_id)) or ""
    if var is None or var.approved_sha256 is None or var.approved_sha256 != var.content_sha256:
        raise ManualError("variant_not_approved", "вариант не согласован")
    if not shown:
        prices_ready(db, var)
    if sha256_text(var.body) != var.body_sha256:
        raise ManualError("text_changed", "текст варианта изменен мимо импорта")
    if site is None or site.status != "published" or not site.url:
        raise ManualError("site_not_published", "статья на сайте еще не вышла")
    if restore_guard.is_held(db):
        raise ManualError("restore_hold", "после восстановления базы действует запрет публикации")
    if secret is None:
        raise ManualError("secret_missing", "у кабинета нет ECHO_MARKER_SECRET")
    try:
        # выданный текст мог уже выйти: второй раз и при «Вышло» он тот же, даже если призыв с тех пор сменили
        call = pub.call_text or "" if shown else post_calls.text_for(db, client_id, art.id, pub.channel, sending=True)
        template, _fits = post_calls.attach(var.body, call, pub.channel, article_link(site.url, pub.channel, "0" * 24))
        body = render_variant(template, article_url=site.url, site_url=site_url, key=pub.idempotency_key,
                              channel=pub.channel, secret=secret)
    except ValueError as e:  # VariantError: нет метки или адрес статьи не на сайте клиента
        raise ManualError("variant_invalid", str(e)) from None
    return ManualMaterial(pub.id, art.id, pub.channel, art.title, art.meta_description, body, sha256_text(body))


def manual_text(db: Session, client_id, publication_id, *, secret: bytes | None = None) -> str:
    return manual_material(db, client_id, publication_id, secret=secret).body


def _remember_call(db: Session, pub: Publication) -> None:
    """Записать призыв, с которым текст уходит к человеку. После первой выдачи не меняется."""
    if _shown(db, pub.client_id, pub):
        return
    values = page_call.stamp(db, db.get_one(Article, pub.article_id), pub) if pub.channel == "site" else {
        "call_text": post_calls.text_for(db, pub.client_id, pub.article_id, pub.channel, sending=True) or None,
        "post_number": post_calls.number(db, pub.client_id, pub.article_id, pub.channel, sending=True)}
    db.execute(update(Publication).where(Publication.id == pub.id).values(**values))


def show_manual_text(db: Session, client_id, publication_id, *, user_id, role: str, now: datetime,
                     secret: bytes | None) -> ManualMaterial:
    """Выдача текста человеку с записью в журнал: после выдачи строку сайта нельзя вернуть автоматике (`release_manual`),
    потому что текст мог уйти на сайт."""
    if role not in ("client", "admin"):
        raise ManualError("forbidden", "копирует человек")
    lock_client(db, client_id)
    material = manual_material(db, client_id, publication_id, secret=secret, sealing=True)
    pub, art = _manual_row(db, client_id, publication_id)
    prices_ready(db, art if pub.channel == "site" else db.get_one(ArticleVariant, pub.variant_id))  # и повторно не выдаем
    if pub.channel == "site":
        _take_baseline(db, client_id, art, now)
    _remember_call(db, pub)
    audit(db, client_id, "manual_text_shown", role=role, user_id=user_id, object_id=publication_id, now=now,
          channel=material.channel)
    return material


def take_manual(db: Session, client_id, publication_id, *, user_id, role: str, now: datetime) -> bool:
    """Строка сайта переходит на ручную публикацию: публикатор берет только `mode = 'auto'`, поэтому дубль невозможен.
    Только пока пост не мог выйти: pending без признаков попытки в неизвестность и без проверки после восстановления."""
    if role not in ("client", "admin"):
        raise ManualError("forbidden", "решает человек")
    lock_client(db, client_id)
    pub, art = _manual_row(db, client_id, publication_id)
    if pub.channel != "site":
        raise ManualError("not_site", "так переключается только строка сайта")
    if client_paused(db, client_id):
        raise ManualError("paused", "публикации клиента на паузе")
    require_serving(db, client_id)
    if pub.mode == "manual":
        return False
    article_ready(art)
    prices_ready(db, art)
    site_ready(db, client_id, art, sealing=True)
    _take_baseline(db, client_id, art, now)
    done = db.execute(
        update(Publication).where(Publication.id == publication_id, Publication.client_id == client_id,
                                  Publication.channel == "site", Publication.mode == "auto",
                                  Publication.status == "pending", Publication.maybe_posted.is_(False),
                                  Publication.restore_check.is_(False), Publication.reconcile_first.is_(False))
        .values(mode="manual", last_reason="human:manual_taken", updated_at=now)
    ).rowcount
    if not done:
        raise ManualError("not_takeable", "пост по этой строке мог выйти или идет попытка")
    audit(db, client_id, "manual_taken", role=role, user_id=user_id, object_id=publication_id, now=now)
    return True


def release_manual(db: Session, client_id, publication_id, *, user_id, role: str, now: datetime) -> bool:
    """Вернуть строку сайта публикатору. Только пока текст не выдавался (нет записи manual_text_shown): иначе человек
    мог уже вставить его на сайт, и автоматика выпустила бы второй экземпляр."""
    if role not in ("client", "admin"):
        raise ManualError("forbidden", "решает человек")
    lock_client(db, client_id)
    pub, _ = _manual_row(db, client_id, publication_id)
    if pub.channel != "site":
        raise ManualError("not_site", "так переключается только строка сайта")
    if _shown(db, client_id, pub):
        raise ManualError("text_shown", "текст уже выдавался: вернуть автоматике нельзя")
    done = db.execute(
        update(Publication).where(Publication.id == publication_id, Publication.client_id == client_id,
                                  Publication.channel == "site", Publication.mode == "manual",
                                  Publication.status == "pending")
        .values(mode="auto", last_reason="human:manual_released", updated_at=now)
    ).rowcount
    if done:
        audit(db, client_id, "manual_released", role=role, user_id=user_id, object_id=publication_id, now=now)
    return bool(done)


def mark_manual_published(db: Session, client_id, publication_id, *, url: str, user_id, role: str, now: datetime,
                          secret: bytes | None = None) -> bool:
    """«Вышло»: человек сам опубликовал скопированный текст и вставил адрес. Для сайта адрес на сайте клиента или его
    поддомене, для канала на площадке. Пауза клиента и согласование проверяются здесь же, под блокировкой клиента."""
    if role not in ("client", "admin"):
        raise ManualError("forbidden", "отмечает человек")
    url = clean_manual_url(url)
    lock_client(db, client_id)
    material = manual_material(db, client_id, publication_id, secret=secret, sealing=True)
    if material.channel == "site":
        site_url = db.scalar(select(Site.url).where(Site.client_id == client_id)) or ""
        if not host_belongs(url, site_url):
            raise ManualError("foreign_host", "адрес статьи не на сайте клиента")
        try:  # адрес станет ссылкой в анонсах каналов: те же правила, что у article_link (до 400 знаков, без # и utm_)
            article_link(url, "site", "0" * 24)
        except ValueError:
            raise ManualError("invalid_url", "адрес для анонсов: до 400 знаков, без # и utm_") from None
        _take_baseline(db, client_id, db.get_one(Article, material.article_id), now)
    elif refused := channel_url_error(material.channel, url):
        raise ManualError(refused, "нужен адрес самой публикации" if refused == "not_material"
                          else "адрес поста не на площадке этого канала")
    _remember_call(db, _manual_row(db, client_id, publication_id)[0])
    done = db.execute(
        update(Publication).where(Publication.id == publication_id, Publication.client_id == client_id,
                                  Publication.mode == "manual", Publication.status == "pending")
        .values(status="published", url=url, published_sha256=material.sha256, published_at=now,
                attempt_started_at=now, last_reason="human:manual", updated_at=now)
    ).rowcount
    if done:
        audit(db, client_id, "manual_published", role=role, user_id=user_id, object_id=publication_id, now=now,
              channel=material.channel)
    return bool(done)


def undo_manual_published(db: Session, client_id, publication_id, *, reason: str, user_id, now: datetime) -> list[str]:
    """Отменить ошибочную отметку «вышло» (Issue #426, п. 2): строка снова ждет человека. Только отметка человека и
    только сотрудником с причиной; прежний адрес остается в журнале клиента. Публикатору строка не возвращается:
    отметка ручной публикации снова ждет ее, а «Вышла» из «Ждет решения» снова там же, исход неизвестен (`unknown`, и
    если строка ждала слияния: где вышла статья, мы теперь не знаем). Ответ: каналы, куда уже ушли посты этой статьи
    со ссылкой на отмененный адрес."""
    # байт NUL и половину суррогатной пары база не примет
    reason = " ".join(re.sub(r"[\x00-\x1f\x7f\ud800-\udfff]", " ", str(reason or "")).split())
    if not reason:
        raise ManualError("reason_required", "нужна причина отмены")
    lock_client(db, client_id)
    pub = db.scalar(select(Publication).where(Publication.id == publication_id, Publication.client_id == client_id)
                    .execution_options(populate_existing=True))
    if pub is None:
        raise ManualError("not_found", "нет публикации")
    decided = pub.mode != "manual" and pub.last_reason == DECIDED_PUBLISHED
    if pub.status != "published" or not (pub.mode == "manual" or decided):
        raise ManualError("not_marked", "отметки «вышло» у этой публикации нет")
    audit(db, client_id, "decision_published_undone" if decided else "manual_published_undone", role="admin",
          user_id=user_id, object_id=pub.id, now=now, channel=pub.channel, reason=reason[:500], url=pub.url or "",
          published_at=pub.published_at.isoformat() if pub.published_at else None)
    pub.url, pub.published_at, pub.published_sha256, pub.updated_at = None, None, None, now
    if decided:
        pub.status, pub.last_reason = "unknown", "human:published_undone"
        pub.needs_human, pub.maybe_posted, pub.reconcile_after = True, True, None
    else:
        pub.status, pub.attempt_started_at, pub.last_reason = "pending", None, "human:manual_undone"
    db.flush()
    if pub.channel != "site":
        return []
    return sorted(db.scalars(select(Publication.channel).where(
        Publication.article_id == pub.article_id, Publication.client_id == client_id, Publication.channel != "site",
        Publication.status == "published")))
