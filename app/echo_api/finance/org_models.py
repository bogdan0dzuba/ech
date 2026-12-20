"""Компании в финансовой отчетности. Договор, права, платежи и история услуги остаются на проекте."""
import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, ForeignKey, Index, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from echo_api.database import Base
from echo_api.models import _id, _ts, now


class Organization(Base):
    __tablename__ = "organization"
    __table_args__ = (
        UniqueConstraint("label_key", name="uq_organization_label_key"),
        CheckConstraint("length(btrim(label)) BETWEEN 2 AND 48", name="ck_organization_label"),
        {"schema": "finance"},
    )
    id: Mapped[uuid.UUID] = _id()
    label: Mapped[str] = mapped_column(String(48))
    label_key: Mapped[str] = mapped_column(String(48))  # без учета регистра, в том числе при локали C в базе
    created_at: Mapped[datetime] = _ts(default=now)


class OrganizationLink(Base):
    """Интервал [started_at, ended_at). Открытая связь у проекта только одна."""
    __tablename__ = "organization_link"
    __table_args__ = (
        CheckConstraint("ended_at IS NULL OR ended_at > started_at", name="ck_organization_link_interval"),
        Index("ux_organization_link_current", "client_id", unique=True, postgresql_where=text("ended_at IS NULL")),
        Index("ix_organization_link_history", "client_id", "started_at"),
        Index("ix_organization_link_group", "organization_id"),
        {"schema": "finance"},
    )
    id: Mapped[uuid.UUID] = _id()
    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("finance.organization.id", ondelete="RESTRICT"))
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    started_at: Mapped[datetime] = _ts(default=now)
    ended_at: Mapped[datetime | None] = _ts(nullable=True)
