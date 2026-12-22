"""Автоматическое принятие статей для конкретного проекта и адреса сайта (решение 1124, по умолчанию включено
решением 1277).

Строки service_activation нет: у нового проекта режим включен по умолчанию и действует, пока есть подключенный сайт
и действующий пакет (оплаченный, у внутреннего проекта бесплатный). Первое автоматическое принятие запоминает адрес
сайта (`remember`). Строка с enabled = false это явное выключение сотрудником или клиентом: само оно не снимается.
Замена пакета режим не меняет, смена адреса сайта останавливает его до сверки сотрудником.

По умолчанию режим включен только у новых проектов, созданных не раньше NEW_SINCE. Прежние согласуют каждую статью,
пока режим не включит владелец проекта или сотрудник (выбор владельца Echo AI 22.12.2026)."""
import uuid
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import Boolean, ForeignKey, String, and_, func, or_, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from echo_api import access, service_hold
from echo_api import service_package as sp
from echo_api.database import Base
from echo_api.domain_moves import ACTIVATE, PREPARE
from echo_api.models import Article, AuditLog, Client, PlatformAuditLog, Publication, ServicePackage, Site
from echo_api.work_access import paid_projects, payment_covers_day

ADDRESS_CHANGED = "site_address_changed"
SAVED = "service.activation"  # событие журнала платформы: режим включили или выключили
NEW_SINCE = datetime(2026, 12, 23, tzinfo=ZoneInfo("Europe/Moscow"))  # с этой даты создания проекта режим по умолчанию


class ServiceActivation(Base):
    __tablename__ = "service_activation"

    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"), primary_key=True)
    site_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("site.id", ondelete="CASCADE"))
    package_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("service_package.id", ondelete="CASCADE"))
    site_url: Mapped[str] = mapped_column(String(255))
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")


def _published(db: Session, client_id, start: date, end: date) -> int:
    """Вышедшие статьи сайта за отрезок [start, end) по Москве."""
    low = datetime.combine(start, time.min, tzinfo=sp.MSK)
    high = datetime.combine(end, time.min, tzinfo=sp.MSK)
    return db.scalar(select(func.count(func.distinct(Publication.article_id)))
                     .join(Article, Article.id == Publication.article_id)
                     .where(Publication.client_id == client_id, Article.client_id == client_id,
                            Article.withdrawn_at.is_(None), Publication.channel == "site",
                            Publication.status == "published", Publication.published_at >= low,
                            Publication.published_at < high)) or 0


def _accepted_kind(client: Client, pkg) -> bool:
    """Оплаченный пакет. Внутреннему проекту назначается только бесплатный (решение 945), оплаты у него нет."""
    return pkg is not None and (pkg.kind == "paid" or (client.internal and pkg.kind == "free"))


def _site(db: Session, client_id) -> Site | None:
    """Свежая строка: адрес могли сменить, пока ждали блокировку клиента."""
    return db.scalar(select(Site).where(Site.client_id == client_id).execution_options(populate_existing=True))


def _bound(activation: ServiceActivation, site: Site) -> bool:
    return activation.site_id == site.id and activation.site_url == site.url


def _address_changed(db: Session, client_id) -> bool:
    """Адрес сменили, когда статьи уже были (on_site_changed). Нужно, пока строки режима нет."""
    return db.scalar(select(AuditLog.id).where(AuditLog.client_id == client_id,
                                               AuditLog.action == ADDRESS_CHANGED).limit(1)) is not None


def by_default(db: Session, client: Client) -> bool:
    """Новый проект: режим включен, пока его не выключили. Прежний клиент подключался при согласовании каждой статьи,
    и переезд на другой домен (новая карточка) этого не меняет: выдача карточки отмечает, кто согласовал статьи
    прежнего проекта. Удаление прежнего проекта отметку стирает, тогда согласует клиент."""
    if client.created_at < NEW_SINCE:
        return False
    moved = dict(db.execute(select(PlatformAuditLog.action, PlatformAuditLog.detail["client_approves"].as_string())
                            .where(PlatformAuditLog.action.in_((PREPARE, ACTIVATE)),
                                   PlatformAuditLog.object_id == str(client.id))).all())
    return PREPARE not in moved or moved.get(ACTIVATE) == "false"


def current(db: Session, client_id) -> ServiceActivation | None:
    """Строка режима, если она в силе. До решения 1277 включение кончалось вместе с пакетом: строка, чей пакет закрыли
    до NEW_SINCE, осталась включенной, но режим уже не действовал, и сам он не оживает."""
    activation = db.get(ServiceActivation, client_id, populate_existing=True)
    if activation is not None and activation.enabled:
        closed = db.scalar(select(ServicePackage.closed_at).where(ServicePackage.id == activation.package_id))
        if closed is not None and closed < NEW_SINCE:
            return None
    return activation


def client_approves(db: Session, client: Client) -> bool:
    """Каждую статью проекта согласует клиент: он прежний или режим выключили."""
    activation = current(db, client.id)
    return not (activation.enabled if activation is not None else by_default(db, client))


def site_changed(db: Session, client_id, site: Site) -> bool:
    """Адрес не тот, для которого режим действовал или писались статьи: нужна сверка сотрудником."""
    activation = db.get(ServiceActivation, client_id, populate_existing=True)
    return not _bound(activation, site) if activation is not None else _address_changed(db, client_id)


def _contract(db: Session, client: Client, site: Site, pkg, on: date, *, lock=False) -> str | None:
    """Пакет, срок и оплата без временных остановок и лимитов."""
    if not _accepted_kind(client, pkg):
        return "paid_package_required"
    if on > sp.last_day(pkg):
        activation = current(db, client.id)
        if not (activation and activation.enabled and _bound(activation, site)):
            return "package_ended"
    if not client.internal and not payment_covers_day(db, pkg, on, lock=lock):
        return "payment_required"
    return None


def eligibility(db: Session, client_id, site_id, package_id, on: date, *, lock=False) -> str | None:
    """Причина отказа. После срока разрешена сдача остатка только там, где режим уже действовал."""
    client = db.scalar(select(Client).where(Client.id == client_id))
    if client is None:
        return "not_found"
    if service_hold.service_hold(db, client_id) is not None:
        return "service_hold"
    if client.publishing_paused_at is not None:
        return "publishing_paused"
    site = db.scalar(select(Site).where(Site.id == site_id, Site.client_id == client_id))
    if site is None:
        return "site_not_found"
    pkg = sp.open_package(db, client_id, lock=lock)
    if pkg is None or pkg.id != package_id:
        return "paid_package_required"
    reason = _contract(db, client, site, pkg, on, lock=lock)
    if reason is not None:
        return reason
    if on < pkg.started_on:
        return None  # настройка до старта по предоплате
    published = _published(db, client_id, pkg.started_on, on + timedelta(days=1))
    if published >= pkg.opening_balance + pkg.term_months * pkg.articles_per_month:
        return "package_exhausted"
    # Невыпущенное за прошлые месяцы переносится. Компенсационные дни объем не увеличивают.
    month = pkg.term_months
    for n in range(1, pkg.term_months + 1):
        _, high = sp.month_window(pkg.started_on, n)
        if on < high:
            month = n
            break
    due = pkg.opening_balance + month * pkg.articles_per_month
    if published >= due:
        return "monthly_limit"
    return None


def enabled(db: Session, client_id, on: date) -> bool:
    """Режим включен для текущего сайта и пакета. Пауза и лимиты его не выключают, выпуск останавливает allowed."""
    client, site = db.get(Client, client_id), _site(db, client_id)
    pkg = sp.open_package(db, client_id)
    if client is None or site is None or not _accepted_kind(client, pkg):
        return False
    if site_changed(db, client_id, site):
        return False
    activation = current(db, client_id)
    if activation is not None:
        return activation.enabled
    return by_default(db, client) and pkg.started_on <= on and _contract(db, client, site, pkg, on) is None


def client_can_enable(db: Session, client_id, on: date) -> bool:
    """Может ли владелец проекта сам включить режим: это прежний клиент или он сам режим и выключил. Выключенное
    сотрудником и остановленное сменой адреса включает только сотрудник."""
    client, site = db.get(Client, client_id), _site(db, client_id)
    pkg = sp.open_package(db, client_id)
    if client is None or site is None or site_changed(db, client_id, site):
        return False
    activation = current(db, client_id)
    if activation is None:
        off = not by_default(db, client)
    else:
        last = db.scalar(select(PlatformAuditLog.detail).where(
            PlatformAuditLog.action == SAVED, PlatformAuditLog.object_id == str(client_id))
            .order_by(PlatformAuditLog.id.desc()).limit(1))
        off = not activation.enabled and bool(last and last.get("by_client"))
    return off and _contract(db, client, site, pkg, on) is None


def allowed(db: Session, client_id, site_id, on: date) -> bool:
    """Проверяется перед каждой публикацией: режим, пакет, оплата, срок, паузы и лимиты."""
    site = _site(db, client_id)
    if site is None or site.id != site_id or not enabled(db, client_id, on):
        return False
    pkg = sp.open_package(db, client_id)
    return pkg.started_on <= on and eligibility(db, client_id, site_id, pkg.id, on) is None


def candidate(column, on: date):
    """Условие предварительного отбора по столбцу client_id: где режим может быть включен. Решает allowed."""
    known = select(ServiceActivation.client_id)
    default = (select(ServicePackage.client_id).join(Client, Client.id == ServicePackage.client_id)
               .where(ServicePackage.closed_at.is_(None), ServicePackage.started_on <= on,
                      Client.created_at >= NEW_SINCE,
                      or_(and_(ServicePackage.kind == "paid", ServicePackage.client_id.in_(paid_projects(on))),
                          and_(ServicePackage.kind == "free", Client.internal.is_(True)))))
    return or_(column.in_(known.where(ServiceActivation.enabled.is_(True))),
               and_(column.not_in(known), column.in_(default)))


def save(db: Session, actor, client_id, site: Site, pkg, on: bool, **detail) -> None:
    """Записать режим с адресом сайта и журналом платформы. Вызывающий держит content.lock_client.
    Клиент новый адрес не подтверждает: после смены адреса в строке остается прежний (не записан: пустой), и включить
    режим снова сможет только сотрудник."""
    activation = db.get(ServiceActivation, client_id)
    url = site.url
    if detail.get("by_client") and site_changed(db, client_id, site):
        url = activation.site_url if activation is not None else ""
    if activation is None:
        activation = ServiceActivation(client_id=client_id)
        db.add(activation)
    activation.site_id, activation.package_id = site.id, pkg.id
    activation.site_url, activation.enabled = url, on
    access.audit(db, actor, SAVED, object_id=client_id, site=str(site.id), package=str(pkg.id),
                 enabled=on, **detail)


def remember(db: Session, client_id) -> ServiceActivation:
    """После автоматического принятия: запомнить адрес сайта (смена потребует сверки) и действующий пакет."""
    activation = db.get(ServiceActivation, client_id, populate_existing=True)
    pkg = sp.open_package(db, client_id)
    if activation is None:
        save(db, None, client_id, _site(db, client_id), pkg, True, by_default=True)
        activation = db.get(ServiceActivation, client_id)
    elif activation.package_id != pkg.id:
        activation.package_id = pkg.id
    return activation


def on_site_changed(db: Session, client_id, user_id, role: str) -> None:
    """Адрес сайта сменили, а статьи уже есть: они написаны для прежнего сайта. Адресов в журнале нет."""
    if db.scalar(select(Article.id).where(Article.client_id == client_id).limit(1)) is not None:
        db.add(AuditLog(client_id=client_id, actor_user_id=user_id, actor_role=role, action=ADDRESS_CHANGED,
                        object_id=str(client_id), detail={}))
