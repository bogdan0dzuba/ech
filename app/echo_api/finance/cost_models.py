"""Журнал подтвержденных затрат. Итоги и распределение по статьям не хранятся."""
import uuid
from datetime import date, datetime

from sqlalchemy import BigInteger, CheckConstraint, Date, ForeignKey, Index, Integer, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column, validates

from echo_api.database import Base
from echo_api.models import _id, _ts, now

MODEL_KINDS = ("generation", "revision", "planning")
COST_KINDS = (*MODEL_KINDS, "acquisition", "work", "claude")


class SiteCost(Base):
    __tablename__ = "site_cost"
    __table_args__ = (
        UniqueConstraint("operation_hash", name="uq_site_cost_operation"),
        CheckConstraint("amount_minor BETWEEN 1 AND 1000000000000 AND currency = 'RUB'", name="ck_site_cost_amount"),
        CheckConstraint("kind IN ('generation','revision','planning','acquisition','work','claude')",
                        name="ck_site_cost_kind"),
        CheckConstraint("(kind = 'claude') = (client_id IS NULL)", name="ck_site_cost_scope"),
        CheckConstraint("(kind IN ('generation','revision','planning') AND model_name IS NOT NULL) OR "
                        "(kind IN ('acquisition','work','claude') AND model_name IS NULL AND tokens_in IS NULL "
                        "AND tokens_out IS NULL)", name="ck_site_cost_usage"),
        CheckConstraint("tokens_in >= 0 AND tokens_out >= 0", name="ck_site_cost_tokens"),
        Index("ux_site_cost_transaction", "fin_transaction_id", unique=True,
              postgresql_where=text("voided_at IS NULL AND fin_transaction_id IS NOT NULL")),
        Index("ix_site_cost_date", "occurred_on"),
        Index("ix_site_cost_client", "client_id"),
        {"schema": "finance"},
    )
    id: Mapped[uuid.UUID] = _id()
    client_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    fin_transaction_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("finance.fin_transaction.id", ondelete="RESTRICT"))
    operation_hash: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(20))
    occurred_on: Mapped[date] = mapped_column(Date)
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3), default="RUB", server_default="RUB")
    model_name: Mapped[str | None] = mapped_column(String(80))
    tokens_in: Mapped[int | None] = mapped_column(Integer)
    tokens_out: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = _ts(default=now)
    voided_at: Mapped[datetime | None] = _ts(nullable=True)

    @validates("amount_minor")
    def _money(self, key, value):
        if type(value) is not int:
            raise ValueError("сумма в копейках должна быть целым числом")
        return value
