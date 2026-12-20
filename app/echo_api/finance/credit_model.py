"""Журнал ручного выбора источника первого платежа. Платеж и заявка остаются в своих таблицах."""
import uuid
from datetime import datetime

from sqlalchemy import BigInteger, Boolean, CheckConstraint, DateTime, ForeignKey, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column

from echo_api.database import Base
from echo_api.models import now


class LeadCredit(Base):
    __tablename__ = "lead_credit"
    __table_args__ = (
        Index("ux_lead_credit_active", "payment_id", unique=True, postgresql_where=text("active")),
        Index("ix_lead_credit_report", "report_id"),
        CheckConstraint("reason IN ('confirmed','correction','same_day','withdrawn')", name="ck_lead_credit_reason"),
        {"schema": "finance"},
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    payment_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("finance.client_payment.id", ondelete="CASCADE"))
    report_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("audit_report.id", ondelete="CASCADE"))
    linked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    actor_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"))
    reason: Mapped[str] = mapped_column(String(16))
    active: Mapped[bool] = mapped_column(Boolean)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
