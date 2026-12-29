"""Очередь «Ждет решения» (Issue #621; находки A7-01, A9-07, A7-02 аудита 16.12.2026; решение 150).

Публикатор по замыслу отдает человеку неясные и неудачные исходы, клиент отдает нам статьи на правки и отказы. До этого
модуля решить их было нечем: `resolve_unknown`, `resolve_awaiting` и `retry_failed` не вызывались ни маршрутом, ни
командой, а у роли WordPress «Автор» (единственной, которую принимает кабинет на обычном WordPress) автосверки нет,
поэтому любой обрыв вызова становился тупиком.

Что в очереди:
- публикации `unknown` (все: и те, что еще сверяются автоматически, и `needs_human`), `failed` и `awaiting` с
  `needs_human` (канал «репозиторий сайта», решение 131);
- статьи `revision_requested` и `rejected` с комментарием клиента.

Действия (поверх существующих функций content, под блокировкой клиента, с записью в журнал клиента: publication_resolved, publication_retry):
- `unknown`: «вышло» с адресом, «не вышло» с подтверждением (повтор создаст пост), «не выйдет» (failed);
- `awaiting`: «вышло» с адресом, «не выйдет»;
- после восстановления базы сюда же приходят строки сайта клиента без площадки и ручные строки (restore_guard, п. 2 и 9):
  после «не вышло» статью снова можно взять на ручную публикацию;
- `failed`: «повторить». Если прошлая попытка могла дойти до площадки (`maybe_posted`), повтор только с подтверждением:
  на площадке без автосверки публикатор отправит пост сразу, без поиска прежнего (publisher._publish_claimed).

Адрес «вышло» проверяется как у ручной публикации: только https без логина и управляющих знаков, на сайте клиента для
канала `site` и по правилам ссылки анонсов (article_link: до 400 знаков, без # и utm_), на площадке канала для остальных (DECISION_HOSTS: площадки ручной публикации и t.me; у Дзена только адрес самой публикации, content.channel_url_error); канал без списка
площадок адрес не принимает.

Выгрузка правок для автора (`revisions_text`): комментарии клиента к правкам и отказам одним файлом Markdown. Автор это
тред модели вне России, поэтому имена людей и контакты в комментарии заменяются метками (labels.py); спрятать не вышло:
вместо комментария пометка, что пересказать нужно своими словами. Под остановкой обслуживания (service_hold) выгрузки нет.
"""
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.orm import Session, defer

from echo_api import brief, labels, service_hold, service_package, work_access
from echo_api.models import Article, ArticleVariant, Client, Publication, ServicePackage, Site

from . import content, crosspost, live, restore_guard
from .marker import article_link, host_belongs

PUB_FILTER = or_(Publication.status.in_(("unknown", "failed")),
                 and_(Publication.status == "awaiting", Publication.needs_human.is_(True)))
ARTICLE_STATUSES = ("revision_requested", "rejected")
OUTCOMES = {"unknown": ("published", "not_published", "failed"), "awaiting": ("published", "failed")}
# площадки каналов для адреса «вышло»: правила ручной публикации (content.CHANNEL_HOSTS) и Telegram; канал без списка
# площадок адрес не принимает (список расширяется решением, не вводом человека)
DECISION_HOSTS = {**content.CHANNEL_HOSTS, "tg": ("t.me", "telegram.me"),
                  "threads": ("threads.com", "threads.net")}
MAX_ROWS = 200


class DecisionError(content.ContentError):
    """Решение отклонено: code идет в ответ админки и в вывод команды, текст только для журнала и тестов."""

    def __init__(self, code: str, status: int = 409, message: str = ""):
        super().__init__(message or code)
        self.code, self.status = code, status


def _iso(v: datetime | None) -> str | None:
    return v.isoformat() if v is not None else None


def actions(status: str, maybe_posted: bool) -> list[str]:
    if status == "failed":
        return ["retry_confirmed" if maybe_posted else "retry"]
    return list(OUTCOMES.get(status, ()))


def publications(db: Session, client_id=None, limit: int = MAX_ROWS) -> list[dict]:
    """Строки публикаций, которые ждут человека, старые сверху. client_id: только этот клиент."""
    q = (select(Publication, Article.slug, Article.title, Client.name, Client.slug, Site.url)
         .join(Article, and_(Article.id == Publication.article_id, Article.client_id == Publication.client_id))
         .join(Client, Client.id == Publication.client_id)
         .outerjoin(Site, Site.client_id == Publication.client_id)
         .where(PUB_FILTER)
         .order_by(Publication.updated_at, Publication.id).limit(limit))
    if client_id is not None:
        q = q.where(Publication.client_id == client_id)
    out = []
    for pub, art_slug, title, client_name, client_slug, site_url in db.execute(q).all():
        out.append({
            "id": str(pub.id), "client_id": str(pub.client_id), "client_name": client_name, "client_slug": client_slug,
            "site_url": site_url, "article_id": str(pub.article_id), "article_slug": art_slug, "title": title,
            "channel": pub.channel, "status": pub.status, "reason": pub.last_reason or "",
            "needs_human": bool(pub.needs_human), "maybe_posted": bool(pub.maybe_posted), "attempts": pub.attempts,
            "attempt_started_at": _iso(pub.attempt_started_at), "updated_at": _iso(pub.updated_at),
            # адрес, известный публикатору (PR канала «репозиторий сайта» или найденный пост): человеку для сверки
            "url": pub.url, "actions": actions(pub.status, bool(pub.maybe_posted)),
        })
    return out


def exhausted(db: Session, limit: int = MAX_ROWS) -> list[dict]:
    """После довыпуска остатка (B14.3). Только пометка для сотрудника, без действий над очередью."""
    if not work_access.enforcing():
        return []
    today = service_package.today()
    query = (select(Article.client_id, Client.name, Article.title, Article.slug, ServicePackage)
             .select_from(Article)
             .join(Publication, and_(Publication.article_id == Article.id, Publication.client_id == Article.client_id))
             .join(Client, Client.id == Article.client_id)
             .join(ServicePackage, ServicePackage.client_id == Article.client_id)
             .where(Publication.channel == "site", Publication.mode == "auto", Publication.status == "pending",
                    Publication.restore_check.is_(False), Article.status == "approved", Article.withdrawn_at.is_(None),
                    Article.approved_sha256 == Article.content_sha256, Client.internal.is_(False),
                    ServicePackage.closed_at.is_(None), ServicePackage.kind == "paid", ServicePackage.started_on < today)
             .order_by(Article.approved_at, Article.id))
    completed = {}
    out = []
    for cid, name, title, slug, pkg in db.execute(query):
        if cid not in completed:
            completed[cid] = (service_package.last_day(pkg) < today and
                              work_access.project_state(db, cid) == "completed")
        if completed[cid]:
            out.append({"client_id": str(cid), "client_name": name, "title": title, "slug": slug})
            if len(out) >= limit:
                break
    return out


def _stays(comment: str, keep: frozenset[str]) -> list[str]:
    """Почему комментарий не уйдет автору: что в нем не удалось заменить метками."""
    try:
        labels.Labels().hide(comment, ask=True, keep=keep)
    except labels.Leak as e:
        return e.kinds
    return []


def articles(db: Session, client_id=None, limit: int = MAX_ROWS) -> list[dict]:
    """Статьи, которые клиент вернул на правки или отклонил. Комментарий клиента адресован нам: показывается целиком."""
    q = (select(Article, Client.name, Client.slug).options(defer(Article.html), defer(Article.body_md))
         .join(Client, Client.id == Article.client_id)
         .where(Article.status.in_(ARTICLE_STATUSES), Article.withdrawn_at.is_(None))
         .order_by(Article.updated_at, Article.id).limit(limit))
    if client_id is not None:
        q = q.where(Article.client_id == client_id)
    out = []
    for art, client_name, client_slug in db.execute(q).all():
        comment = art.client_comment or ""
        out.append({
            "id": str(art.id), "client_id": str(art.client_id), "client_name": client_name, "client_slug": client_slug,
            "slug": art.slug, "title": art.title, "status": art.status, "comment": comment,
            "comment_pii": _stays(comment, brief.client_words(db, art.client_id)), "content_sha256": art.content_sha256,
            "updated_at": _iso(art.updated_at),
        })
    return out


def counts(db: Session) -> dict:
    """Счетчики очереди без имен и адресов (для `status` публикатора и echo-ctl)."""
    pubs = dict(db.execute(select(Publication.status, func.count()).where(PUB_FILTER)
                           .group_by(Publication.status)).all())
    human = db.scalar(select(func.count()).select_from(Publication).where(
        Publication.status == "unknown", Publication.needs_human.is_(True))) or 0
    arts = dict(db.execute(select(Article.status, func.count()).where(
        Article.status.in_(ARTICLE_STATUSES), Article.withdrawn_at.is_(None)).group_by(Article.status)).all())
    return {"unknown": pubs.get("unknown", 0), "unknown_needs_human": human, "failed": pubs.get("failed", 0),
            "awaiting_needs_human": pubs.get("awaiting", 0),
            "revision_requested": arts.get("revision_requested", 0), "rejected": arts.get("rejected", 0)}


def _row(db: Session, client_id, publication_id) -> Publication:
    """Строка под блокировкой клиента (та же, что у публикатора и импорта): проверки ниже и изменение в content видят
    одно состояние."""
    content.lock_client(db, client_id)
    pub = db.scalar(select(Publication).where(Publication.id == publication_id, Publication.client_id == client_id)
                    .execution_options(populate_existing=True))
    if pub is None:
        raise DecisionError("not_found", 404)
    return pub


def check_url(db: Session, client_id, channel: str, url) -> str:
    """Адрес вышедшего материала: правила ручной публикации (clean_manual_url) и площадка канала."""
    try:
        url = content.clean_manual_url(url)
    except content.ManualError as e:
        raise DecisionError(e.code, 400) from None
    if channel == "site":
        site_url = db.scalar(select(Site.url).where(Site.client_id == client_id)) or ""
        if not site_url or not host_belongs(url, site_url):
            raise DecisionError("foreign_host", 400, "адрес статьи не на сайте клиента")
        try:  # адрес станет ссылкой в анонсах каналов: правила article_link, как у ручной публикации (до 400, без # и utm_)
            article_link(url, "site", "0" * 24)
        except ValueError:
            raise DecisionError("invalid_url", 400, "адрес для анонсов: до 400 знаков, без # и utm_") from None
    elif refused := content.channel_url_error(channel, url, DECISION_HOSTS):
        raise DecisionError(refused, 400, "нужен адрес самой публикации" if refused == "not_material"
                            else "адрес поста не на площадке этого канала")
    return url


def decide(db: Session, client_id, publication_id, outcome: str, *, user_id, role: str, now: datetime,
           url: str = "", confirmed: bool = False) -> str:
    """Решение человека по `unknown` или `awaiting`. Возвращает новый статус строки. Коммит делает вызывающий."""
    pub = _row(db, client_id, publication_id)
    allowed = OUTCOMES.get(pub.status)
    # `awaiting` без needs_human публикатор ведет сам (PR открыт, слежение идет): решать его рано, в списке его нет
    if allowed is None or (pub.status == "awaiting" and not pub.needs_human):
        raise DecisionError("not_waiting")
    if outcome not in allowed:
        raise DecisionError("bad_outcome", 400)
    if outcome == "published":
        url = check_url(db, client_id, pub.channel, url)
    if outcome == "not_published" and not confirmed:
        raise DecisionError("confirm_required", 400, "«не вышло» требует подтверждения: повтор создаст пост")
    lost = _only_lost(db, pub)
    if pub.status == "unknown":
        done = content.resolve_unknown(db, client_id, publication_id, outcome, user_id=user_id, role=role, now=now,
                                       url=url, confirmed=confirmed)
    else:
        done = content.resolve_awaiting(db, client_id, publication_id, outcome, user_id=user_id, role=role, now=now,
                                        url=url)
    if not done:  # строку успел решить другой человек или публикатор между чтением и блокировкой
        raise DecisionError("not_waiting")
    if outcome == "not_published":
        if lost:
            _reopen(db, pub)
        _resend(db, pub, user_id, now)
    if pub.channel == "site":  # посты ручных каналов этой статьи после восстановления ждали итога по сайту
        restore_guard.settle_manual(db, now, client_id)
    return {"published": "published", "not_published": "pending", "failed": "failed"}[outcome]


def retry(db: Session, client_id, publication_id, *, user_id, role: str, now: datetime,
          confirmed: bool = False) -> str:
    """Повтор `failed` человеком. Коммит делает вызывающий."""
    pub = _row(db, client_id, publication_id)
    if pub.status != "failed":
        raise DecisionError("not_waiting")
    if pub.maybe_posted and not confirmed:
        raise DecisionError("confirm_required", 400, "прошлая попытка могла выйти: проверьте площадку")
    lost = _only_lost(db, pub)
    if not content.retry_failed(db, client_id, publication_id, user_id=user_id, role=role, now=now):
        raise DecisionError("not_waiting")
    if lost:
        _reopen(db, pub)
    _resend(db, pub, user_id, now)
    return "pending"


def _only_lost(db: Session, pub: Publication) -> bool:
    """Строку сайта отдали человеку только из-за восстановления базы: окно записано, а версии попытки нет. Номер записи
    на площадке известен: это может быть открытый PR, и строку сначала сверяет публикатор. Без подключенной площадки
    сверять некому, остается ручная публикация (Issue #1328)."""
    if (pub.channel != "site" or not pub.maybe_posted or pub.attempt_started_at is None
            or pub.attempt_sha256 is not None):
        return False
    return not pub.external_id or live.current_target(db, pub.client_id) is None


def _reopen(db: Session, pub: Publication) -> None:
    """Человек проверил: статья не выходила. С прежними признаками ее нельзя взять на ручную публикацию, а у клиента без
    площадки другого пути нет (Issue #1328). Публикатор перед отправкой площадку все равно сверит (publisher._recheck)."""
    db.execute(update(Publication).where(Publication.id == pub.id, Publication.client_id == pub.client_id,
                                         Publication.status == "pending")
               .values(maybe_posted=False, reconcile_first=False))


def _resend(db: Session, pub: Publication, user_id, now: datetime) -> None:
    """Человек вернул анонс канала в очередь: он и согласовал его, срок и дата включения анонсов больше не мешают. Если анонсы
    в канале выключены, отказ: иначе строка молча ждала бы вечно. Для строк сайта ничего не меняется."""
    if pub.channel == "site" or pub.mode != "auto":
        return
    if user_id is not None:
        db.execute(update(ArticleVariant).where(ArticleVariant.id == pub.variant_id).values(approved_by=user_id))
    db.flush()
    if not crosspost.sendable(db, pub.id, now):
        raise DecisionError("autopost_off", 409, "анонсы в этом канале выключены или решение без пользователя")


@dataclass(frozen=True)
class RevisionExport:
    text: str
    articles: int
    withheld: int  # комментариев не выгружено: личные данные не удалось заменить метками


def revisions_text(db: Session, client: Client, now: datetime) -> RevisionExport:
    """Файл правок клиента для автора статей. Только статусы, slug, версия и комментарий, где вместо имен
    людей и контактов метки. Спрятать не вышло: вместо комментария пометка."""
    if service_hold.service_hold(db, client.id, now) is not None:
        raise DecisionError("service_hold", 409, "обслуживание клиента остановлено")
    rows = articles(db, client.id, limit=MAX_ROWS)
    lines = ["# Правки клиента %s" % client.slug, "",
             "Выгружено из кабинета Echo AI %s UTC. Статус «revision_requested»: клиент просит правки, новая версия "
             "файла снова уходит на согласование. «rejected»: клиент отказался от статьи." % now.strftime("%Y-%m-%d %H:%M"),
             ""]
    withheld, found, keep = 0, labels.Labels(), brief.client_words(db, client.id)
    for r in rows:
        lines += ["## %s" % r["slug"], "", "- Статус: %s" % r["status"], "- Версия текста (sha256): %s" % r["content_sha256"],
                  "- Когда: %s" % (r["updated_at"] or "нет данных"), ""]
        if not r["comment"].strip():
            lines += ["Комментария нет.", ""]
            continue
        try:
            comment = found.hide(r["comment"].strip(), ask=True, keep=keep)
        except labels.Leak as e:
            withheld += 1
            lines += ["Комментарий не выгружен: проверка нашла персональные данные (%s). Перескажите автору своими "
                      "словами без них." % ", ".join(e.kinds), ""]
            continue
        lines += ["Комментарий клиента:", ""] + ["> " + s if s else ">" for s in comment.splitlines()] + [""]
        if labels.LABEL.search(comment):
            lines += ["Метки %s1 и %s1 стоят вместо имен людей и контактов. В статью их не переносите: если правка о них, "
                      "ее вносит сотрудник." % (labels.NAME, labels.OTHER), ""]
    if not rows:
        lines += ["Статей на правках и отказов нет.", ""]
    return RevisionExport("\n".join(lines), len(rows), withheld)
