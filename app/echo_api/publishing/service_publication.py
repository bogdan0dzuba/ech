"""Автоматическое принятие проверенной импортированной версии для сайта по действующему пакету."""

import hashlib
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import String, and_, cast, or_, select
from sqlalchemy.orm import aliased

from echo_api import service_activation
from echo_api import service_package as sp
from echo_api.models import Article, AuditLog, Client, Publication, Site

from . import content, restore_guard
from .live import site_target

MSK = ZoneInfo("Europe/Moscow")
ACTION = "article_service_approved"
RETURNED = "article_service_returned"
# После этих событий статья ждет человека, даже если текст потом обновили: клиент просил правки или отказал, режим
# выключали или базу восстановили из копии, и решение клиента могло пропасть
# клиент менял черновик (publishing/rewrite.py и pictures.py); в поле channel записи: статья это site
BY_CLIENT = ("draft_rewritten", "draft_version_chosen", "draft_kept", "draft_picture_drawn", "draft_picture_chosen")
DECIDED = ("article_revision_requested", "article_rejected", RETURNED, restore_guard.CLIENT_DECIDES)


def candidate(now: datetime):
    """Предварительный отбор клиентов. Оплату, срок и адрес проверяет allowed под блокировкой."""
    return service_activation.candidate(Article.client_id, _day(now))


def _day(now: datetime):
    return now.astimezone(MSK).date()


def enabled(db, client_id, now: datetime) -> bool:
    return service_activation.enabled(db, client_id, _day(now))


def site_allowed(db, client_id, now: datetime) -> bool:
    site_id = db.scalar(select(Site.id).where(Site.client_id == client_id))
    return site_id is not None and service_activation.allowed(db, client_id, site_id, _day(now))


def acceptable():
    """Версия, которую можно принять без клиента: импорт записал ее происхождение, хеш и коммит на месте, клиент по
    статье ничего не решал. Текст или дату, которые до выхода обновил наш импорт, клиенту решать не нужно: новая версия
    прошла ту же проверку до слияния. Импорт пишет журнал версии, без него автоматического принятия нет.
    Медицина, право, финансы и безопасность (ymyl не «нет») и записи без категории ждут клиента: текст проверяет его
    специалист (решение 33)."""
    log = and_(AuditLog.client_id == Article.client_id, AuditLog.object_id == cast(Article.id, String))
    imported = select(AuditLog.id).where(content.version_record(), AuditLog.detail["ymyl"].as_string() == "нет")
    # чувствительную тему, отмеченную хоть раз, клиент смотрит и после правки: так ответил владелец 22.12.2026
    sensitive = select(AuditLog.id).where(
        log, AuditLog.actor_role == "system", AuditLog.action.in_(content.VERSION_EVENTS),
        AuditLog.detail["ymyl"].as_string().not_in(("", "нет")))
    # снятие из-за сменившихся цен (Issue #388) это не решение о статье: цены вернули, импорт принял ее снова, и система
    # принимает ее снова. Сняли и по другой причине: дальше решает клиент
    later = aliased(AuditLog)
    withdrawn = select(later.id).where(later.client_id == AuditLog.client_id, later.object_id == AuditLog.object_id,
                                       later.id > AuditLog.id, later.action == "article_withdrawn")
    by_price = later.detail["reason"].as_string() == "price_changed"
    only_price = and_(withdrawn.where(by_price).correlate(AuditLog).exists(),
                      ~withdrawn.where(~by_price).correlate(AuditLog).exists())
    # согласие человека: дальше решает он. Принятое системой повторно не принимаем, только новый текст
    decided = select(AuditLog.id).where(log, or_(
        AuditLog.action.in_(DECIDED),
        # клиент сам менял текст или картинку статьи: и следующий файл выпускает он
        and_(AuditLog.action.in_(BY_CLIENT),
             AuditLog.detail["channel"].as_string() == "site"),
        and_(AuditLog.action == "article_approved", AuditLog.actor_role != "system"),
        and_(AuditLog.action == ACTION, AuditLog.detail["sha"].as_string() == Article.content_sha256,
             ~only_price)))
    # тот же текст под прежним именем файла клиент уже отклонил, вернул на правки или после восстановления базы не решил
    twin = aliased(Article)
    waits = select(AuditLog.id).where(AuditLog.client_id == twin.client_id, AuditLog.object_id == cast(twin.id, String),
                                      AuditLog.action == restore_guard.CLIENT_DECIDES)
    declined = select(twin.id).where(
        twin.client_id == Article.client_id, twin.id != Article.id, content.file_sha(twin) == Article.content_sha256,
        twin.status.in_(("rejected", "revision_requested"))
        | and_(twin.approved_sha256.is_(None), waits.correlate(twin).exists()))
    return and_(
        Article.source == "import", Article.status == "in_review", Article.withdrawn_at.is_(None),
        Article.approved_sha256.is_(None), Article.content_sha256.regexp_match("^[0-9a-f]{64}$"),
        Article.merge_sha.regexp_match("^[0-9a-f]{40}$"),
        imported.correlate(Article).exists(), ~sensitive.correlate(Article).exists(), ~decided.correlate(Article).exists(),
        ~declined.correlate(Article).exists())


def topic(db, art) -> str | None:
    """Категория этой версии по карточке темы: «нет», медицина, право, финансы или безопасность. None: не записана.
    Обновления текста, принятые до решения 1329, категории не несут. Тогда смотрим последнюю известную у статьи:
    чувствительная сохраняется, а прежнее «нет» новую версию не описывает и ответом не служит."""
    known = db.execute(select(AuditLog.action, AuditLog.detail).where(
        AuditLog.client_id == art.client_id, AuditLog.object_id == str(art.id), AuditLog.actor_role == "system",
        AuditLog.action.in_(content.VERSION_EVENTS))
        .order_by(AuditLog.id.desc())).all()
    rows = [(d.get("new_sha" if a == "article_content_changed" else "sha"), d.get("ymyl")) for a, d in known if d]
    exact = next((y for sha, y in rows if sha == (art.source_sha256 or art.content_sha256) and y), None)
    if exact:
        return exact
    last = next((y for _, y in rows if y), None)
    return last if last != "нет" else None


def releases(db, client_id, now: datetime) -> bool:
    """Выходят ли статьи сами, для кабинета. Если на сайт их ставит сам клиент, решение по статье остается за ним."""
    return enabled(db, client_id, now) and site_target(db, client_id)["reason"] != "manual_section"


def client_can_enable(db, client_id, now: datetime) -> bool:
    """Владелец проекта может включить режим сам. Статьи на сайт ставит он сам: включать нечего."""
    return (service_activation.client_can_enable(db, client_id, _day(now))
            and site_target(db, client_id)["reason"] != "manual_section")


def acceptable_by_client(db, client_ids) -> dict:
    """{клиент: статьи на рассмотрении, которые режим вправе принять, включен он или нет} одним запросом. Уже вышедшие
    и начатые (найдены сверкой после восстановления базы) сюда не входят, клиентов без таких статей в ответе нет."""
    begun = select(Publication.id).where(
        Publication.article_id == Article.id, Publication.channel == "site",
        Publication.status.in_(content.STARTED) | Publication.maybe_posted.is_(True))
    out: dict = {}
    for cid, aid in db.execute(select(Article.client_id, Article.id).where(
            Article.client_id.in_(list(client_ids)), acceptable(), ~begun.correlate(Article).exists())):
        out.setdefault(cid, set()).add(aid)
    return out


def acceptable_ids(db, client_id) -> set:
    return acceptable_by_client(db, [client_id]).get(client_id, set())


def automatic_ids(db, client_id, now: datetime) -> set:
    """Статьи на рассмотрении, которые выйдут без решения клиента: для кабинета, сводки и учета пакета."""
    ids = acceptable_ids(db, client_id)
    return ids if ids and releases(db, client_id, now) else set()


def tariff_hold(db, client, now: datetime) -> str | None:
    """Статьи готовы к автоматическому выходу, а держит их только тариф: "package_ended" или "payment_required".
    None: мешает не он (режим выключен, адрес сменили, статьи ставит клиент, тарифа с автопубликацией нет или он еще не
    начался). Называет причину только сотруднику с правом на тарифы (`client_overview`), остальным без уточнения."""
    site, pkg, on = db.scalar(select(Site).where(Site.client_id == client.id)), sp.open_package(db, client.id), _day(now)
    if (site is None or pkg is None or pkg.started_on > on or service_activation.client_approves(db, client)
            or service_activation.site_changed(db, client.id, site)
            or site_target(db, client.id)["reason"] == "manual_section"):
        return None
    reason = service_activation.contract_gap(db, client, site, pkg, on)
    return reason if reason in ("package_ended", "payment_required") else None


def _event(db, art, action, field):
    return (
        db.scalar(
            select(AuditLog.id)
            .where(
                AuditLog.client_id == art.client_id,
                AuditLog.object_id == str(art.id),
                AuditLog.actor_role == "system",
                AuditLog.action == action,
                AuditLog.detail[field].as_string() == art.content_sha256,
            )
            .limit(1)
        )
        is not None
    )


def service_approved(db, art) -> bool:
    return art.approved_by is None and _event(db, art, ACTION, "sha")


def _url_hash(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()


def authorized(db, art, now: datetime) -> bool:
    """Принятая версия выходит только на тот сайт, для которого принята. Замена пакета ее не отменяет: новый пакет
    проверяет site_allowed."""
    activation = db.get(service_activation.ServiceActivation, art.client_id, populate_existing=True)
    if activation is None or not site_allowed(db, art.client_id, now):
        return False
    return db.scalar(select(AuditLog.id).where(
        AuditLog.client_id == art.client_id, AuditLog.object_id == str(art.id),
        AuditLog.actor_role == "system", AuditLog.action == ACTION,
        AuditLog.detail["sha"].as_string() == art.content_sha256,
        AuditLog.detail["site_id"].as_string() == str(activation.site_id),
        AuditLog.detail["site_url_sha256"].as_string() == _url_hash(activation.site_url)).limit(1)) is not None


def return_unsent(db, client_id, now: datetime) -> int:
    """Режим выключили: принятые системой, но еще не начатые версии снова ждут клиента, иначе он видел бы «Утверждена»
    у статьи, которая не выйдет. Согласованное человеком и начатую отправку не трогаем. Держать content.lock_client."""
    done = 0
    for art in db.scalars(select(Article).where(Article.client_id == client_id, Article.status == "approved",
                                                Article.approved_by.is_(None))
                          .execution_options(populate_existing=True)):
        if not service_approved(db, art) or content.site_started(db, art.id):
            continue
        art.status, art.updated_at = "in_review", now
        art.approved_sha256, art.approved_at, art.approved_by = None, None, None
        content.audit(db, client_id, RETURNED, role="system", object_id=art.id, now=now,
                      sha=art.content_sha256)
        done += 1
    return done


def approvable(db, art) -> bool:
    """Можно ли принять эту версию автоматически: все проверки approve, кроме пакета, оплаты и адреса сайта
    (site_allowed). Только чтение: этим же пользуется «Ход работы» клиента."""
    return db.scalar(select(Article.id).where(Article.id == art.id, acceptable())) is not None


def approve(db, art, now: datetime) -> bool:
    """Вызывается под блокировкой клиента. Решения клиента и варианты каналов не меняются."""
    # смена адреса сайта держит строку клиента: ждем ее до проверки, иначе новый адрес запомнился бы без сверки
    db.scalar(select(Client.id).where(Client.id == art.client_id).with_for_update(read=True))
    if not site_allowed(db, art.client_id, now) or not approvable(db, art):
        return False
    if not content.approve_article(db, art.client_id, art.id, art.content_sha256, user_id=None, role="system", now=now):
        return False
    activation = service_activation.remember(db, art.client_id)
    content.audit(
        db,
        art.client_id,
        ACTION,
        role="system",
        object_id=art.id,
        now=now,
        sha=art.content_sha256,
        merge_sha=art.merge_sha,
        package_id=str(activation.package_id),
        site_id=str(activation.site_id),
        site_url_sha256=_url_hash(activation.site_url),
    )
    return True
