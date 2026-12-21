"""Разрешение автопубликации для конкретного проекта, пакета и адреса сайта."""
import uuid
from datetime import date, datetime, time

from sqlalchemy import Boolean, ForeignKey, String, func, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from echo_api import service_hold
from echo_api import service_package as sp
from echo_api.database import Base
from echo_api.finance.finance_db import covers_service
from echo_api.models import Article, Client, Publication, Site


class ServiceActivation(Base):
    __tablename__ = "service_activation"

    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"), primary_key=True)
    site_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("site.id", ondelete="CASCADE"))
    package_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("service_package.id", ondelete="CASCADE"))
    site_url: Mapped[str] = mapped_column(String(255))
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")


def eligibility(db: Session, client_id, site_id, package_id, on: date, *, lock=False) -> str | None:
    """Причина отказа. Предоплата допускает настройку до начала, но не публикацию."""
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
    if pkg is None or pkg.id != package_id or pkg.kind != "paid":
        return "paid_package_required"
    last = sp.last_day(pkg)
    if on > last:
        return "package_ended"
    if not covers_service(db, pkg, max(pkg.started_on, min(on, last)), on, lock=lock):
        return "payment_required"
    return None


def allowed(db: Session, client_id, site_id, on: date) -> bool:
    """Проверяется перед каждой публикацией. Замена пакета или адреса требует нового назначения."""
    activation = db.get(ServiceActivation, client_id, populate_existing=True)
    if activation is None or not activation.enabled or activation.site_id != site_id:
        return False
    url = db.scalar(select(Site.url).where(Site.id == site_id, Site.client_id == client_id))
    if url != activation.site_url:
        return False
    if eligibility(db, client_id, site_id, activation.package_id, on) is not None:
        return False
    pkg = sp.open_package(db, client_id)
    if pkg is None or not pkg.started_on <= on <= sp.last_day(pkg) or sp.remaining_of(db, pkg, at=on) <= 0:
        return False
    # Месяц считается от даты начала пакета, как в учете услуги.
    for n in range(1, pkg.term_months + 1):
        low, high = sp.month_window(pkg.started_on, n)
        if low <= on < high:
            start = datetime.combine(low, time.min, tzinfo=sp.MSK)
            end = datetime.combine(high, time.min, tzinfo=sp.MSK)
            count = db.scalar(select(func.count(func.distinct(Publication.article_id)))
                              .join(Article, Article.id == Publication.article_id)
                              .where(Publication.client_id == client_id, Article.client_id == client_id,
                                     Article.withdrawn_at.is_(None), Publication.channel == "site",
                                     Publication.status == "published", Publication.published_at >= start,
                                     Publication.published_at < end))
            return count < pkg.articles_per_month
    return False
