"""Автоматические анонсы в каналы клиента (Issue #1131): одно разрешение на канал и подготовка анонса вышедшей статьи.

Правило: без действующего разрешения клиента (`channel_autopost`: включено, площадка и сайт те же) в канал не уходит ничего,
кто бы ни согласовал анонс. Проверяется при выборе работы, при захвате и еще раз перед отправкой (publisher.py).
- Клиент дает разрешение один раз, подтверждая канал, и выключает его переключателем. Каждый анонс отдельно не согласуется.
- `prepare`: статья вышла на сайте после включения (`since`) и не раньше WINDOW назад, строки канала нет: сервер собирает
  анонс из текста статьи (announce.py) и ставит в очередь. Готовый анонс из репозитория статей (origin import) важнее
  собранного: он согласуется этим же разрешением и уходит сам, пока его текст не выдали человеку для ручной публикации.
- Срок WINDOW действует и при отправке: канал чинили месяц, старые анонсы не посыплются (`expire`). Анонс, который согласовал
  или вернул в очередь человек, сроком и датой включения не ограничен.
- Не готовим, если клиент отказался от канала у этой статьи, файла статьи больше нет в main или текст не собрался.
Функции не делают commit, работают под блокировкой клиента (`content.lock_client`), кроме `candidates` (только чтение).
"""
import uuid
from datetime import datetime, timedelta

from sqlalchemy import String, and_, cast, delete, func, or_, select, update
from sqlalchemy.orm import Session, aliased

from echo_api import publish_pace, service_hold, service_topics, telegram_publisher, work_access
from echo_api.models import (
    AppUser,
    Article,
    ArticleVariant,
    AuditLog,
    ChannelAutopost,
    Client,
    DraftPicture,
    DraftVersion,
    Publication,
    PublisherGuard,
    Site,
    TgChannel,
    ThreadsChannelAccess,
    VkChannelAccess,
)

from . import announce, covers, page_call, post_calls, prices, promo, restore_guard
from .base import fit_target
from .content import (
    HANDED,
    MANUAL_CHANNELS,
    _shown,
    approve_variant,
    audit,
    decline_channel,
    is_file_gone,
    lock_client,
    lock_clients,
    published_file_gone,
)
from .marker import TOKEN_LEN, VariantError, article_link, channel_key, host_belongs, sha256_text

CHANNELS = ("tg", "vk", "threads")  # каналы, где анонс уходит сам
REWRITE_BUSY = timedelta(minutes=5)  # переделка черновика дольше не идет: сервер перезапустили на полпути
WINDOW = timedelta(days=7)  # старше: новость устарела, анонс не готовим
BATCH = 200


# ---------- разрешение ----------


def lock_change(db: Session, client_ids, user_id) -> None:
    """Перед подключением и отключением канала или сайта, переключателем анонсов, правкой текста и картинки публикации.
    Порядок один для всех: человек, замки клиентов (grant и revoke возьмут их же), строка клиента, строка канала."""
    if user_id is not None:
        db.execute(select(AppUser.id).where(AppUser.id == user_id).with_for_update(key_share=True))
    lock_clients(db, client_ids)



def get(db: Session, client_id, channel: str) -> ChannelAutopost | None:
    return db.get(ChannelAutopost, (client_id, channel), populate_existing=True)


def _site(db: Session, client_id) -> str:
    return db.scalar(select(Site.url).where(Site.client_id == client_id)) or ""


def enabled(db: Session, client_id, channel: str) -> bool:
    """Разрешение действует для нынешнего сайта. Сайт сменили: переключатель выключен, пока владелец не включит снова."""
    row = get(db, client_id, channel)
    return row is not None and row.enabled and row.site_url == _site(db, client_id)


def grant(db: Session, client_id, channel: str, target: str, *, user_id, now: datetime) -> None:
    """Клиент разрешил анонсы в канале target. Действующее разрешение того же канала остается с прежней датой: статьи,
    вышедшие, пока канал чинили, уйдут. Новый канал или повторное включение: только статьи, вышедшие после."""
    target = fit_target(target)
    lock_client(db, client_id)
    row, site = get(db, client_id, channel), _site(db, client_id)
    if row is not None and row.enabled and row.target == target and row.site_url == site:
        return
    if row is None:
        row = ChannelAutopost(client_id=client_id, channel=channel)
        db.add(row)
    else:
        _drop_waiting(db, client_id, channel, now)
    row.enabled, row.target, row.site_url, row.since = True, target, site, now
    row.updated_by, row.updated_at = user_id, now
    db.flush()
    audit(db, client_id, "autopost_on", role="client", user_id=user_id, now=now, channel=channel)


def revoke(db: Session, client_id, channel: str, *, user_id, now: datetime, role: str = "client") -> bool:
    """Выключить: новых анонсов нет, собранные и не отправленные удаляются. Вышедшее остается на площадке."""
    lock_client(db, client_id)
    row = get(db, client_id, channel)
    if row is None or not row.enabled:
        return False
    row.enabled, row.updated_by, row.updated_at = False, user_id, now
    _drop_waiting(db, client_id, channel, now)
    audit(db, client_id, "autopost_off", role=role, user_id=user_id, now=now, channel=channel)
    return True


def _drop_waiting(db: Session, client_id, channel: str, now: datetime) -> None:
    """Собранные сервером анонсы, которые не начали отправлять: строка и вариант удаляются. Готовые анонсы каналов, где
    возможна ручная публикация (content.MANUAL_CHANNELS), возвращаются человеку."""
    # «Утвердить» клиента относилось к этому каналу: включат другой или этот снова, согласие нужно новое
    db.execute(update(ArticleVariant).where(
        ArticleVariant.client_id == client_id, ArticleVariant.channel == channel, ArticleVariant.edited_at.is_not(None),
        select(Publication.id).where(Publication.variant_id == ArticleVariant.id, Publication.status == "pending",
                                     Publication.maybe_posted.is_(False)).exists())
        .values(approved_sha256=None, approved_at=None, approved_by=None, updated_at=now)
        .execution_options(synchronize_session=False))
    if channel in MANUAL_CHANNELS:
        _to_person(db, select(ArticleVariant.id).where(
            ArticleVariant.client_id == client_id, ArticleVariant.channel == channel,
            ArticleVariant.origin == "import"), now)
    drop_auto(db, client_id, db.scalars(select(ArticleVariant).where(
        ArticleVariant.client_id == client_id, ArticleVariant.channel == channel,
        ArticleVariant.origin == "auto")).all(), now)


def _to_person(db: Session, variant_ids, now: datetime) -> None:
    """Готовые анонсы, которые сервер взял себе и не начал отправлять, снова ждут человека («Скопировать текст»)."""
    db.execute(update(Publication).where(
        Publication.variant_id.in_(variant_ids), Publication.mode == "auto", Publication.status == "pending",
        Publication.maybe_posted.is_(False), Publication.restore_check.is_(False))
        .values(mode="manual", target="", not_before=None, updated_at=now))


def drop_auto(db: Session, client_id, variants, now: datetime) -> None:
    for var in variants:
        gone = db.scalar(delete(Publication).where(
            Publication.variant_id == var.id, Publication.status == "pending", Publication.maybe_posted.is_(False),
            Publication.restore_check.is_(False)).returning(Publication.id))
        if gone is not None:
            db.delete(var)
            audit(db, client_id, "announce_removed", role="system", object_id=var.article_id, now=now,
                  channel=var.channel)
    db.flush()


def expire(db: Session, now: datetime) -> int:
    """Собранные анонсы статей, вышедших раньше WINDOW, которые так и не начали отправлять (канал чинили, стояла пауза,
    держал суточный предел), удаляются, а готовые из репозитория в каналах с ручной публикацией возвращаются человеку.
    Анонс, возвращенный в очередь человеком, остается. Коммит делает вызывающий."""
    site_pub = aliased(Publication)
    old = (select(ArticleVariant).join(Publication, Publication.variant_id == ArticleVariant.id)
           .join(site_pub, and_(site_pub.article_id == ArticleVariant.article_id, site_pub.channel == "site"))
           .where(or_(ArticleVariant.origin == "auto", ArticleVariant.channel.in_(MANUAL_CHANNELS)),
                  ArticleVariant.approved_by.is_(None), ArticleVariant.edited_at.is_(None),
                  Publication.mode == "auto", Publication.status == "pending",
                  Publication.maybe_posted.is_(False), Publication.restore_check.is_(False),
                  site_pub.published_at < now - WINDOW).limit(BATCH))
    clients = {v.client_id for v in db.scalars(old)}
    lock_clients(db, clients)
    for client_id in clients:
        late = db.scalars(old.where(ArticleVariant.client_id == client_id)).all()
        _to_person(db, [v.id for v in late if v.origin == "import"], now)
        drop_auto(db, client_id, [v for v in late if v.origin == "auto"], now)
    return len(clients)


def rewriting(article_id, channel, now: datetime):
    """Пост или его картинку сейчас переделывают по просьбе клиента (rewrite.py, pictures.py): прежний не отправляем."""
    return or_(*(select(t.id).where(t.article_id == article_id, t.channel == channel, t.status == "working",
                                    t.created_at > now - REWRITE_BUSY).exists() for t in (DraftVersion, DraftPicture)))


def may_send(now: datetime):
    """Условие запроса публикатора для строки канала (Publication и ArticleVariant уже соединены): разрешение включено для
    нынешнего сайта, а анонс без согласования человеком относится к статье, вышедшей после включения и не раньше WINDOW."""
    site_pub, auto = aliased(Publication), aliased(ChannelAutopost)
    late = select(site_pub.id).where(
        site_pub.article_id == Publication.article_id, site_pub.channel == "site", site_pub.status == "published",
        site_pub.published_at >= auto.since, site_pub.published_at >= now - WINDOW).correlate(Publication, auto).exists()
    return select(auto.client_id).where(
        auto.client_id == Publication.client_id, auto.channel == Publication.channel, auto.enabled.is_(True),
        select(Site.id).where(Site.client_id == auto.client_id, Site.url == auto.site_url).correlate(auto).exists(),
        or_(ArticleVariant.approved_by.is_not(None), late),
        ~rewriting(Publication.article_id, Publication.channel, now)).correlate(Publication, ArticleVariant).exists()


def sendable(db: Session, publication_id, now: datetime) -> bool:
    """Уйдет ли анонс, если вернуть его в очередь (решение человека по unknown и failed, attention.py)."""
    return db.scalar(select(Publication.id).join(ArticleVariant, ArticleVariant.id == Publication.variant_id)
                     .where(Publication.id == publication_id, may_send(now))) is not None


def allows(db: Session, publication_id, target: str, now: datetime) -> bool:
    """То же правило для одной строки перед захватом и перед отправкой, с площадкой адаптера."""
    return db.scalar(
        select(Publication.id).join(ArticleVariant, ArticleVariant.id == Publication.variant_id)
        .join(ChannelAutopost, and_(ChannelAutopost.client_id == Publication.client_id,
                                    ChannelAutopost.channel == Publication.channel))
        .where(Publication.id == publication_id, ChannelAutopost.target == fit_target(target),
               may_send(now))) is not None


# ---------- подготовка анонсов ----------


def _candidates(now: datetime):
    """Статьи, у которых анонса в разрешенном канале еще нет или он из репозитория и никем не согласован."""
    site_pub, own = aliased(Publication), aliased(Publication)

    # клиент отказался от канала у этой статьи или анонс собрать не вышло
    closed = select(AuditLog.id).where(
        AuditLog.client_id == Article.client_id, AuditLog.object_id == cast(Article.id, String),
        AuditLog.action.in_(("channel_declined", "announce_skipped")),
        AuditLog.detail["channel"].as_string() == ChannelAutopost.channel).correlate(Article, ChannelAutopost).exists()

    # текст ручного канала уже выдан человеку: он мог его выложить, сам анонс не уходит
    shown = select(AuditLog.id).where(
        AuditLog.client_id == Article.client_id, AuditLog.object_id == cast(own.id, String),
        AuditLog.action.in_(HANDED)).correlate(Article, own).exists()
    return (
        select(Article.client_id, Article.id, ChannelAutopost.channel)
        .join(ChannelAutopost, ChannelAutopost.client_id == Article.client_id)
        .join(Client, Client.id == Article.client_id)
        .join(Site, and_(Site.client_id == Article.client_id, Site.url == ChannelAutopost.site_url))
        .join(site_pub, and_(site_pub.article_id == Article.id, site_pub.channel == "site"))
        .outerjoin(own, and_(own.article_id == Article.id, own.channel == ChannelAutopost.channel))
        .outerjoin(ArticleVariant, and_(ArticleVariant.article_id == Article.id,
                                        ArticleVariant.channel == ChannelAutopost.channel))
        .where(ChannelAutopost.enabled.is_(True), ChannelAutopost.channel.in_(CHANNELS),
               site_pub.status == "published", site_pub.url.is_not(None), site_pub.url != "",
               # утвержденному клиентом тексту срок не важен: клиент мог думать дольше
               or_(and_(site_pub.published_at >= ChannelAutopost.since, site_pub.published_at >= now - WINDOW),
                   and_(ArticleVariant.edited_at.is_not(None),
                        ArticleVariant.approved_sha256 == ArticleVariant.content_sha256)),
               Article.source == "import", Article.withdrawn_at.is_(None), Article.status == "approved",
               Article.approved_sha256 == Article.content_sha256,
               Client.publishing_paused_at.is_(None), service_hold.not_held(Client.id, service_hold.LIGHT, now),
               or_(and_(own.id.is_(None), ArticleVariant.id.is_(None)),
                   and_(own.status == "pending", own.maybe_posted.is_(False),
                        # текст, который менял клиент, ждет его «Утвердить» (rewrite.py)
                        or_(and_(own.mode == "auto", ArticleVariant.approved_sha256.is_(None),
                                 ArticleVariant.edited_at.is_(None)),
                            and_(own.mode == "manual", ~shown,
                                 or_(ArticleVariant.edited_at.is_(None),
                                     ArticleVariant.approved_sha256 == ArticleVariant.content_sha256))))),
               ~closed, func.coalesce(published_file_gone(), False).is_(False))
    )


def waiting(now: datetime):
    """Подзапрос (client_id, article_id, channel): анонсы, которые `prepare` поставит в очередь сам."""
    return _candidates(now)


def candidates(db: Session, now: datetime) -> list[tuple[uuid.UUID, uuid.UUID, str]]:
    return [tuple(r) for r in db.execute(_candidates(now).order_by(Article.client_id, Article.id).limit(BATCH)).all()]


def prepare(db: Session, client_id, article_id, channel: str, now: datetime) -> str:
    """Поставить анонс статьи в очередь: '' (условия уже не те), approved (готовый анонс из репозитория), created, skipped."""
    lock_client(db, client_id)
    if restore_guard.is_held(db):
        return ""
    if db.execute(_candidates(now).where(Article.client_id == client_id, Article.id == article_id,
                                         ChannelAutopost.channel == channel)).first() is None:
        return ""
    art = db.get_one(Article, article_id, populate_existing=True)
    var = db.scalar(select(ArticleVariant).where(ArticleVariant.article_id == article_id,
                                                 ArticleVariant.channel == channel)
                    .execution_options(populate_existing=True))
    if var is not None:
        if var.edited_at is None:  # иначе согласие клиента уже стоит
            db.execute(update(ArticleVariant).where(ArticleVariant.id == var.id).values(
                approved_sha256=ArticleVariant.content_sha256, approved_at=now, approved_by=None, updated_at=now))
        if channel in MANUAL_CHANNELS:
            site = _site_row(db, article_id)
            db.execute(update(Publication).where(Publication.variant_id == var.id, Publication.mode == "manual").values(
                mode="auto", restore_check=_maybe_lost(db, art, site), updated_at=now))
        audit(db, client_id, "variant_auto_approved", role="system", object_id=article_id, now=now, channel=channel,
              sha=var.content_sha256)
        return "approved"
    site = _site_row(db, article_id)
    try:
        if service_topics.is_page(db, art):
            raise announce.NoText("service_page")
        body = compose(art, site.url, _site(db, client_id), channel,
                       post_calls.longest_for(db, client_id, article_id, channel))
    except (announce.NoText, VariantError, telegram_publisher.PostError) as e:
        reason = str(e) if isinstance(e, (announce.NoText, VariantError)) else "text_rejected"
        audit(db, client_id, "announce_skipped", role="system", object_id=article_id, now=now, channel=channel,
              reason=reason[:60])
        return "skipped"
    digest = _enqueue(db, art, channel, body, now, agreed=True)
    audit(db, client_id, "variant_auto_approved", role="system", object_id=article_id, now=now, channel=channel,
          sha=digest)
    return "created"


def _enqueue(db: Session, art: Article, channel: str, body: str, now: datetime, *, agreed: bool) -> str:
    """Собранный сервером анонс и его строка публикации. agreed ложь: текст ждет выхода статьи, согласие поставит prepare."""
    digest = sha256_text(body)
    var = ArticleVariant(id=uuid.uuid4(), client_id=art.client_id, article_id=art.id, channel=channel, body=body,
                         body_sha256=digest, content_sha256=digest, origin="auto",
                         approved_sha256=digest if agreed else None, approved_at=now if agreed else None,
                         approved_by=None, created_at=now, updated_at=now)
    db.add(var)
    db.flush()
    db.add(Publication(client_id=art.client_id, article_id=art.id, variant_id=var.id, channel=channel, mode="auto",
                       idempotency_key=channel_key(art.client_id, art.id, channel), status="pending", attempts=0,
                       auto_retries_from_unknown=0, last_reason="", needs_human=False, alert_pending=False,
                       restore_check=maybe_lost(db, art), created_at=now, updated_at=now))
    db.flush()
    return digest


def keep_texts(db: Session, art: Article, now: datetime) -> None:
    """Клиент меняет статью (rewrite_site.py), а посты не трогал: тексты, которые сервер собрал бы из статьи, закрепляем
    до правки. Дальше они как любой собранный анонс: выходят сами после статьи, без нового решения."""
    for item in for_article(db, art, now):
        if item["state"] == "planned" and _own_row(db, art, item["channel"]) is None:
            body = _draft(db, art, item["channel"])
            if body is not None:
                _enqueue(db, art, item["channel"], body, now, agreed=False)


def _site_row(db: Session, article_id) -> Publication:
    return db.scalar(select(Publication).where(Publication.article_id == article_id, Publication.channel == "site"))


def compose(art: Article, article_url: str, site_url: str, channel: str, call: str = "") -> str:
    """Анонс статьи с меткой ссылки, проверенный правилами площадки на тексте с настоящей ссылкой. call: призыв клиента,
    в текст не входит, но место для него остается; без места статье не хватило слов: текст важнее призыва."""
    if not host_belongs(article_url, site_url):
        raise VariantError("article_url_foreign_host")
    link = article_link(article_url, channel, "0" * TOKEN_LEN)

    def build(reserve: int) -> str:
        return announce.build(art.title, art.meta_description or "", art.body_md or "", channel,
                              link_len=announce.utf16(link), brand=promo.brand_of(site_url), reserve=reserve)

    try:
        body = build(announce.text_size(call) + 2 if call else 0)
    except announce.NoText:
        if not call:
            raise
        body = build(0)
    if channel == "tg":
        telegram_publisher.prepare_text(body.replace(announce.ARTICLE_URL_MARK, link), link)
    return body


def _maybe_lost(db: Session, art: Article, site: Publication) -> bool:
    """Базу восстанавливали из копии: анонс статьи мог уйти до аварии, а строка о нем пропала. Такая строка помечается на
    сверку (restore_check), дубль без человека не уходит. Правило то же, что у импорта, и еще одно: сверка сайта отнесла
    отправку статьи ко времени до снятия запрета (решение 1259). Отправка после снятия пометку не отменяет: блог после
    сверки отправляет статью заново, а у ручной публикации это нажатие «Вышло»."""
    released = db.scalar(select(PublisherGuard.released_at).where(PublisherGuard.id == 1))
    before = released is not None and site.attempt_started_at is not None and site.attempt_started_at <= released
    return before or restore_guard.new_rows_need_check(db, art.client_id, art.slug, art.publish_after, art.created_at)


# ---------- анонсы в карточке статьи ----------


def _logged(db: Session, art: Article, action: str, channel: str) -> bool:
    return db.scalar(select(AuditLog.id).where(
        AuditLog.client_id == art.client_id, AuditLog.object_id == str(art.id), AuditLog.action == action,
        AuditLog.detail["channel"].as_string() == channel).limit(1)) is not None


def _own_row(db: Session, art: Article, channel: str) -> Publication | None:
    return db.scalar(select(Publication).where(Publication.article_id == art.id, Publication.channel == channel)
                     .execution_options(populate_existing=True))


def _will_go(db: Session, art: Article, pub: Publication | None, var: ArticleVariant | None, channel: str,
             now: datetime) -> bool:
    """Уйдет ли анонс статьи по нынешнему разрешению. Паузу клиента и остановку
    обслуживания не смотрим: после них анонс уйдет. Предел канала 0 смотрим."""
    if not enabled(db, art.client_id, channel) or not _site(db, art.client_id) or art.withdrawn_at is not None or art.source != "import" \
            or art.status not in ("in_review", "approved") or is_file_gone(db, art.client_id, art.id):
        return False
    if pub is not None:
        if pub.mode == "manual" and _shown(db, art.client_id, pub):  # текст уже выдан человеку, он мог его выложить
            return False
    elif service_topics.is_page(db, art):  # рассказ об услуге сам не собирается, пост автора выходит как обычно
        return False
    if db.scalar(select(Client.channel_daily_limit).where(Client.id == art.client_id)) == 0:
        return False  # предел 0 останавливает канал (publish_pace.channel_limit)
    site = db.scalar(select(Publication).where(Publication.article_id == art.id, Publication.channel == "site"))
    if site is None or site.status != "published":
        return True
    if not host_belongs(site.url or "", _site(db, art.client_id)):
        return False  # статья вышла не на сайте клиента: ссылку на чужой адрес публикатор не отправит
    if pub is not None and var is not None and (
            var.edited_at is not None or pub.mode == "auto" and var.approved_by is not None):
        return True
    row = get(db, art.client_id, channel)
    return site.published_at is not None and site.published_at >= max(row.since, now - WINDOW)


def _page(art: Article, site_url: str) -> str:
    """Похожий адрес страницы: настоящего до выхода статьи нет, а длина поста от него зависит."""
    return site_url.rstrip("/") + "/" + art.slug + "/"


def _draft(db: Session, art: Article, channel: str) -> str | None:
    """Анонс, который сервер соберет из нынешнего текста статьи. Адреса страницы до выхода нет, берем похожий."""
    site_url = _site(db, art.client_id)
    try:
        return compose(art, _page(art, site_url), site_url, channel,
                       post_calls.longest_for(db, art.client_id, art.id, channel))
    except (announce.NoText, VariantError, telegram_publisher.PostError, ValueError):
        return None


def draft_body(db: Session, art: Article, channel: str) -> str | None:
    """Текст поста без призыва: готовый или тот, который сервер соберет."""
    var = db.scalar(select(ArticleVariant).where(ArticleVariant.article_id == art.id, ArticleVariant.channel == channel)
                    .execution_options(populate_existing=True))
    return var.body if var is not None else _draft(db, art, channel)


def sample_link(db: Session, art: Article, channel: str) -> str:
    """Ссылка статьи с метками или похожая на нее: нужна для длины поста."""
    site = _site_row(db, art.id)
    return article_link((site.url if site is not None else None) or _page(art, _site(db, art.client_id)), channel,
                        "0" * TOKEN_LEN)


def maybe_lost(db: Session, art: Article) -> bool:
    site = _site_row(db, art.id)
    return site is not None and _maybe_lost(db, art, site)


def approve_edited(db: Session, art: Article, channel: str, sha: str, on: bool, *, user_id, now: datetime) -> bool:
    """Согласие клиента с текстом, который он менял. False: текст уже другой или клиент его не менял."""
    var = db.scalar(select(ArticleVariant).where(ArticleVariant.article_id == art.id, ArticleVariant.channel == channel)
                    .execution_options(populate_existing=True))
    if var is None or var.edited_at is None or var.content_sha256 != sha:
        return False
    if (var.approved_sha256 == sha) == on:
        return True
    if not on:
        var.approved_sha256, var.approved_at, var.approved_by, var.updated_at = None, None, None, now
        audit(db, art.client_id, "variant_unapproved", role="client", user_id=user_id, object_id=art.id, now=now,
              channel=channel)
        return True
    return approve_variant(db, art.client_id, art.id, channel, sha, user_id=user_id, role="client", now=now)


def _broken(db: Session, client_id, channel: str) -> bool:
    """Подключение канала требует починки: разрешение есть, анонс ждет."""
    model = {"tg": TgChannel, "vk": VkChannelAccess, "threads": ThreadsChannelAccess}[channel]
    return db.scalar(select(model.client_id).where(model.client_id == client_id,
                                                   model.status == "needs_action")) is not None


def dzen_copies(db: Session, client_id) -> bool:
    """Дзен повторяет посты Telegram: канал есть, а ленту статей он еще не принял."""
    from echo_api import dzen_setup  # по месту: он сам читает подключение публикации

    client = db.get(Client, client_id)
    return client is not None and client.dzen_url is not None and not dzen_setup.accepted(db, client)


def for_article(db: Session, art: Article, now: datetime) -> list[dict]:
    """Анонсы статьи для карточки: только каналы, где анонс уже есть, уйдет сам или снят клиентом.
    state: planned (уйдет после выхода статьи), declined, no_text (собрать не из чего), publishing, published, failed,
    unknown (нужна сверка команды). body: текст с меткой {{article_url}}. size: длина вместе с призывом и предел.
    cover: слова на картинке поста. waits_channel: анонс ждет починки подключения. call: призыв клиента, он уже стоит в body (post_calls.py);
    null: отказов и постов без текста он не касается. to_dzen: Синхробот Дзена повторит этот пост."""
    out = []
    copied = dzen_copies(db, art.client_id)
    for channel in CHANNELS:
        pub = _own_row(db, art, channel)
        var = db.get(ArticleVariant, pub.variant_id) if pub is not None else None
        body, url = var.body if var is not None else None, None
        if pub is not None and (pub.status != "pending" or pub.maybe_posted or pub.restore_check):
            state = pub.status if pub.status in ("publishing", "published", "failed") else "unknown"
            if state == "published" and (pub.url or "").startswith("https://"):
                url = pub.url
        elif _logged(db, art, "channel_declined", channel):
            state, body = "declined", None
        elif not _will_go(db, art, pub, var, channel, now):
            continue
        elif pub is not None:
            state = "planned"
        else:
            body = None if _logged(db, art, "announce_skipped", channel) else _draft(db, art, channel)
            state = "planned" if body else "no_text"
        call = size = None
        if body is not None:
            body, call = _with_call(db, art, body, channel, pub if state in ("publishing", "published", "unknown") else None)
            size = _size(db, art, body, channel, copied)
        out.append({"channel": channel, "state": state, "body": body, "url": url, "call": call, "size": size,
                    "to_dzen": channel == "tg" and copied and body is not None,
                    "cover": covers.shown(var.cover) if var is not None and body and var.picture_id is None else None,
                    "can_repost": pub is not None and state == "published" and _repostable(db, art, pub, channel, now),
                    "waits_channel": state == "planned" and _broken(db, art.client_id, channel)})
    return out


def long_post(body: str, channel: str, to_dzen: bool) -> bool:
    """Развернутый пост Telegram: его повторит Дзен или таким его написал автор. Предел у него свой."""
    return channel == "tg" and (to_dzen or announce.utf16(body) > announce.LIMITS["tg"])


def _size(db: Session, art: Article, body: str, channel: str, copied: bool) -> dict | None:
    """Длина поста вместе с призывом и ссылкой и предел: {now, max}. None: адрес статьи не подходит, поста не будет."""
    try:
        link = sample_link(db, art, channel)
    except VariantError:
        return None
    now = post_calls.size(body.replace(announce.ARTICLE_URL_MARK, link), channel, link)
    return {"now": now, "max": telegram_publisher.MAX_TEXT if long_post(body, channel, copied) else announce.LIMITS[channel]}


def _with_call(db: Session, art: Article, body: str, channel: str, sent: Publication | None) -> tuple[str, dict]:
    """Текст поста с призывом клиента и сам призыв для карточки. sent: строка поста, который ушел или мог уйти: призыв в
    нем тот, что был при отправке. fits: False, если площадка с ним пост не примет, тогда
    пост уйдет без него. common и every: правило сети. own: у поста своя подпись или «без подписи». number: который это
    пост в сети, у вышедшего null. last: что подставить, когда клиент пишет новый."""
    text = sent.call_text or "" if sent is not None else post_calls.text_for(db, art.client_id, art.id, channel)
    try:
        link = sample_link(db, art, channel)
        body, fits = post_calls.attach(body, text, channel, link)
    except VariantError:  # с таким адресом статьи анонс не уйдет и без призыва
        fits = not text
    rule = post_calls.rule(db, art.client_id, channel)
    return body, {"text": text, "fits": fits, "common": rule.text if rule is not None else "",
                  "every": rule.every if rule is not None else 0,
                  "own": post_calls.own(db, art.client_id, art.id, channel) is not None,
                  "number": None if sent is not None else post_calls.number(db, art.client_id, art.id, channel),
                  "last": post_calls.last(db, art.client_id, channel)}


def set_call(db: Session, art: Article, channel: str, text: str, every: bool, *, user_id, now: datetime,
             by_rule: bool = False) -> bool:
    """Клиент записал призыв поста, который еще не отправлен. every: для всех постов этой сети. Пустой text убирает: у
    этого поста или общий. by_rule: своего у поста больше нет, снова действует правило сети. False: пост уже отправляется,
    вышел или снят. CallError: текст не подходит."""
    lock_client(db, art.client_id)
    if channel in page_call.PAGES:  # подпись статьи; правило для сайта и Дзена меняют в окне подписей
        if every or not page_call.set_call(db, art, channel, text, user_id=user_id, now=now, by_rule=by_rule):
            return False
        audit(db, art.client_id, "post_call_set" if text.strip() else "post_call_removed", role="client",
              user_id=user_id, object_id=art.id, now=now, channel=channel, every=False)
        return True
    item = next((a for a in for_article(db, art, now) if a["channel"] == channel), None)
    stop_all = every and not text.strip()  # перестать ставить общий призыв можно и когда этот пост уже вышел
    if item is None or (item["state"] != "planned" and not stop_all):
        return False
    call = post_calls.clean(text, channel, _site(db, art.client_id)) if text.strip() else ""
    if by_rule:
        post_calls.drop(db, art.client_id, art.id, channel)
    elif every and call:
        post_calls.put(db, art.client_id, None, channel, call, user_id=user_id, now=now)
        post_calls.drop(db, art.client_id, art.id, channel)
    elif every:
        post_calls.drop(db, art.client_id, None, channel)
    else:
        post_calls.put(db, art.client_id, art.id, channel, call, user_id=user_id, now=now)
    # текст не пишем: в журнале только факт
    audit(db, art.client_id, "post_call_set" if call else "post_call_removed", role="client", user_id=user_id,
          object_id=art.id, now=now, channel=channel, every=every)
    if call and not every and not next(a for a in for_article(db, art, now) if a["channel"] == channel)["call"]["fits"]:
        raise post_calls.CallError("call_no_room")
    return True


# ---------- вышедший анонс заново ----------


REPOSTED = "announce_reposted"
REPOST_STARTED, REPOST_REFUSED = "announce_repost_started", "announce_repost_refused"
REPOST_WITHIN = timedelta(hours=47)  # Telegram удаляет сообщение бота не позже 48 часов после отправки


REPOST_SPARE = timedelta(minutes=20)  # запас до конца дневных часов: публикатор проходит раз в 5 минут


class RepostError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def repost_unsure(db: Session, pub: Publication) -> bool:
    """Удаление этого поста начинали и ответа не получили: поста может не быть, поэтому повтор не ограничен сроком."""
    return db.scalar(select(AuditLog.action).where(
        AuditLog.client_id == pub.client_id, AuditLog.object_id == str(pub.id),
        AuditLog.action.in_((REPOST_STARTED, REPOST_REFUSED)),
        AuditLog.detail["message_id"].as_string() == pub.external_id)
        .order_by(AuditLog.id.desc()).limit(1)) == REPOST_STARTED


def _repostable(db: Session, art: Article, pub: Publication, channel: str, now: datetime) -> bool:
    """Старый пост можно удалить, а новый публикатор возьмет: проверяется до удаления, иначе канал остался бы без поста."""
    row, client = get(db, art.client_id, channel), db.get_one(Client, art.client_id, populate_existing=True)
    site = _site_row(db, art.id)
    return (channel == "tg" and pub.mode == "auto" and (pub.external_id or "").isdigit()
            and pub.published_at is not None
            and (now - pub.published_at < REPOST_WITHIN or repost_unsure(db, pub))
            and work_access.allows(db, art.client_id, "publish")
            and enabled(db, art.client_id, channel) and row is not None and row.target == pub.target
            and not _broken(db, art.client_id, channel)
            and client.publishing_paused_at is None and client.channel_daily_limit > 0
            and service_hold.service_hold(db, art.client_id, now) is None and not restore_guard.is_held(db)
            and art.withdrawn_at is None and art.status == "approved" and art.approved_sha256 == art.content_sha256
            and not is_file_gone(db, art.client_id, art.id)
            and not prices.changed(db, db.get_one(ArticleVariant, pub.variant_id, populate_existing=True))
            and site is not None and site.status == "published" and host_belongs(site.url or "", _site(db, art.client_id)))


def repost_body(db: Session, art: Article, channel: str, now: datetime) -> tuple[Publication, str]:
    """Проверить, что вышедший анонс можно заменить, и собрать новый текст. Готовый анонс автора остается своим."""
    lock_client(db, art.client_id)
    pub = _own_row(db, art, channel)
    if pub is None or pub.status != "published" or not _repostable(db, art, pub, channel, now):
        raise RepostError("not_repostable")
    if not (publish_pace.send_time(now) and publish_pace.send_time(now + REPOST_SPARE)):
        raise RepostError("night")
    var = db.get_one(ArticleVariant, pub.variant_id, populate_existing=True)
    if var.origin == "import":
        return pub, var.body
    try:
        return pub, compose(art, _site_row(db, art.id).url or "", _site(db, art.client_id), channel,
                            post_calls.longest_for(db, art.client_id, art.id, channel))
    except (announce.NoText, VariantError, telegram_publisher.PostError):
        raise RepostError("not_repostable") from None


def repost_mark(db: Session, pub: Publication, action: str, *, user_id, now: datetime) -> None:
    """Намерение удалить пост пишется и фиксируется до запроса к Telegram, отказ после него."""
    audit(db, pub.client_id, action, role="client", user_id=user_id, object_id=pub.id, now=now, channel=pub.channel,
          message_id=pub.external_id)


def requeue(db: Session, art: Article, channel: str, message_id: str, body: str, *, user_id, now: datetime) -> bool:
    """Старый пост message_id уже удален: анонс с текстом body снова ждет публикатора. Условий выхода здесь больше не
    проверяем: пост удален, и строка «вышел» была бы неправдой; наступила ночь или пауза, анонс их переждет. Отправляет
    только публикатор, поэтому второй пост не выйдет и после двойного нажатия. Анонс согласовал человек: срок после
    выхода статьи не мешает."""
    lock_client(db, art.client_id)
    pub = _own_row(db, art, channel)
    if pub is None or pub.status != "published" or pub.external_id != message_id:
        return False
    var = db.get_one(ArticleVariant, pub.variant_id, populate_existing=True)
    if var.origin == "auto":  # у готового анонса автора текст и хеш файла прежние, иначе импорт счел бы его новым
        var.body, var.body_sha256, var.content_sha256 = body, sha256_text(body), sha256_text(body)
    var.approved_sha256, var.approved_at, var.approved_by, var.updated_at = var.content_sha256, now, user_id, now
    db.flush()
    db.execute(update(Publication).where(Publication.id == pub.id).values(
        status="pending", external_id=None, url=None, published_at=None, attempts=0, auto_retries_from_unknown=0,
        page_checks=0, maybe_posted=False, not_before=None, last_reason="", updated_at=now))
    audit(db, art.client_id, REPOSTED, role="client", user_id=user_id, object_id=pub.id, now=now, channel=channel)
    return True


def reposted(db: Session, pub: Publication) -> bool:
    """Анонс выходит взамен удаленного: суточный предел канала его не держит, постов в канале больше не становится."""
    return db.scalar(select(AuditLog.id).where(
        AuditLog.client_id == pub.client_id, AuditLog.action == REPOSTED,
        AuditLog.object_id == str(pub.id)).limit(1)) is not None


def decline(db: Session, art: Article, channel: str, *, user_id, now: datetime) -> bool:
    """Клиент снял анонс этой статьи до выхода: в канал он не уйдет, даже если строки публикации еще нет."""
    lock_client(db, art.client_id)
    state = next((a["state"] for a in for_article(db, art, now) if a["channel"] == channel), None)
    if state == "declined":
        return True
    if state != "planned":
        return False
    if _own_row(db, art, channel) is not None:
        return decline_channel(db, art.client_id, art.id, channel, user_id=user_id, role="client", now=now)
    audit(db, art.client_id, "channel_declined", role="client", user_id=user_id, object_id=art.id, now=now,
          channel=channel)
    return True
