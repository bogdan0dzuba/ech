"""Финансы компании: схема PostgreSQL `finance`, таблицы fin_* (docs/ADMIN.md, раздел 4; Issue #67).

Это данные компании, а не клиента: client_id в fin_transaction только метка «чей платеж», не граница изоляции.
Деньги целым числом в минимальных единицах (копейки), валюта кодом. Доступ только через finance_db.py из маршрутов
с разделом «finance». Выписки содержат ПДн плательщиков: в журналы и логи их содержимое не пишем."""
import uuid
from datetime import date, datetime

import sqlalchemy as sa
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    ColumnElement,
    Date,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    select,
)
from sqlalchemy.orm import Mapped, mapped_column, validates

from echo_api.database import Base
from echo_api.models import _id, _ts, now

SCHEMA = "finance"
_T = {"schema": SCHEMA}
CURRENCY_CHECK = "currency ~ '^[A-Z]{3}$'"  # код валюты ISO 4217: три заглавные буквы


def _whole_minor(value):
    """Деньги только целым числом минимальных единиц: 10.5 не округляется молча, bool и строки не принимаются."""
    if value is not None and (type(value) is not int):
        raise ValueError("сумма в минимальных единицах должна быть целым числом")
    return value


class FinAccount(Base):
    __tablename__ = "fin_account"
    __table_args__ = (
        CheckConstraint("kind IN ('bank', 'cash', 'payment_system')", name="ck_fin_account_kind"),
        CheckConstraint(CURRENCY_CHECK, name="ck_fin_account_currency"),
        UniqueConstraint("bank_key", name="uq_fin_account_bank_key"),
        _T,
    )
    id: Mapped[uuid.UUID] = _id()
    name: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(16))
    currency: Mapped[str] = mapped_column(String(3), default="RUB", server_default="RUB")
    opening_balance_minor: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    opening_date: Mapped[date | None] = mapped_column(Date, nullable=True)  # нет даты = «нет данных»
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    # счет ведет банк (finance.bank_sync, миграция 0132): bank_key это хеш номера счета, самого номера нет
    bank_key: Mapped[str | None] = mapped_column(String(16), nullable=True)
    bank_last4: Mapped[str | None] = mapped_column(String(4), nullable=True)
    bank_read_at: Mapped[datetime | None] = _ts(nullable=True)  # когда выписка последний раз прочитана целиком
    bank_read_from: Mapped[date | None] = mapped_column(Date, nullable=True)  # с какого дня читать в следующий раз
    bank_error: Mapped[str | None] = mapped_column(String(32), nullable=True)
    bank_balance_minor: Mapped[int | None] = mapped_column(BigInteger, nullable=True)  # остаток, который назвал банк
    # владелец убрал счет из отчетов (bank_income.set_accounts): сами операции не меняются, отчеты их не берут (visible)
    hidden_at: Mapped[datetime | None] = _ts(nullable=True)
    # последний день закрытого счета (миграция 0165): выписок после него отчеты не ждут
    closed_on: Mapped[date | None] = mapped_column(Date, nullable=True)

    @validates("opening_balance_minor", "bank_balance_minor")
    def _money(self, key, value):
        return _whole_minor(value)


class FinCategory(Base):
    __tablename__ = "fin_category"
    __table_args__ = (
        CheckConstraint("direction IN ('in', 'out', 'transfer')", name="ck_fin_category_direction"),
        CheckConstraint("dds_section IN ('operating', 'investing', 'financing')", name="ck_fin_category_section"),
        _T,
    )
    id: Mapped[uuid.UUID] = _id()
    name: Mapped[str] = mapped_column(String(200))
    direction: Mapped[str] = mapped_column(String(16))  # transfer: перевод между своими счетами, в итоги не идет
    dds_section: Mapped[str] = mapped_column(String(16))
    sort: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")


class FinImport(Base):
    __tablename__ = "fin_import"
    __table_args__ = (
        UniqueConstraint("sha256", name="uq_fin_import_sha256"),
        CheckConstraint("status IN ('parsed', 'confirmed', 'rejected')", name="ck_fin_import_status"),
        CheckConstraint("source IN ('file', 'api')", name="ck_fin_import_source"),
        _T,
    )
    id: Mapped[uuid.UUID] = _id()
    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("finance.fin_account.id"))
    uploaded_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    uploaded_at: Mapped[datetime] = _ts(default=now)
    filename: Mapped[str] = mapped_column(String(300))
    sha256: Mapped[str] = mapped_column(String(64))
    format_profile: Mapped[str] = mapped_column(String(64), default="")
    period_from: Mapped[date | None] = mapped_column(Date, nullable=True)
    period_to: Mapped[date | None] = mapped_column(Date, nullable=True)
    rows_total: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    rows_new: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    rows_duplicate: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    rows_error: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    status: Mapped[str] = mapped_column(String(16), default="parsed", server_default="parsed")
    stored_path: Mapped[str] = mapped_column(String(500), default="")  # /var/lib/echo/admin/finance/, режим 0600
    source: Mapped[str] = mapped_column(String(8), default="file", server_default="file")


class FinTransaction(Base):
    """Операция по счету. Сумма, дата и направление загруженной операции не редактируются (раздел 4)."""

    __tablename__ = "fin_transaction"
    __table_args__ = (
        UniqueConstraint("account_id", "dedup_key", name="uq_fin_transaction_dedup"),
        CheckConstraint("direction IN ('in', 'out')", name="ck_fin_transaction_direction"),
        CheckConstraint("amount_minor > 0", name="ck_fin_transaction_amount"),
        CheckConstraint(CURRENCY_CHECK, name="ck_fin_transaction_currency"),
        CheckConstraint("status IN ('new', 'categorized', 'confirmed')", name="ck_fin_transaction_status"),
        Index("ix_fin_transaction_account_date", "account_id", "occurred_on"),
        Index("ix_fin_transaction_client", "client_id"),
        _T,
    )
    id: Mapped[uuid.UUID] = _id()
    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("finance.fin_account.id"))
    import_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("finance.fin_import.id"), nullable=True)
    occurred_on: Mapped[date] = mapped_column(Date)
    direction: Mapped[str] = mapped_column(String(3))
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3), default="RUB", server_default="RUB")
    counterparty_name: Mapped[str] = mapped_column(String(300), default="")
    counterparty_inn: Mapped[str] = mapped_column(String(12), default="")
    purpose: Mapped[str] = mapped_column(Text, default="")
    bank_ref: Mapped[str] = mapped_column(String(120), default="")
    category_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("finance.fin_category.id"), nullable=True)
    # метка «чей платеж», не граница изоляции; клиента могут удалить, платеж остается
    client_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("client.id", ondelete="SET NULL"), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="new", server_default="new")
    note: Mapped[str] = mapped_column(Text, default="")
    is_manual: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    dedup_key: Mapped[str] = mapped_column(String(64))
    deleted_at: Mapped[datetime | None] = _ts(nullable=True)
    created_at: Mapped[datetime] = _ts(default=now)
    # для сверки с банком (finance.bank_sync, миграция 0145): точное время, если банк его назвал, и HMAC счета второй
    # стороны. category_auto: статью (или ее отсутствие) поставили мы, а не человек; NULL: строка прежней версии
    bank_at: Mapped[datetime | None] = _ts(nullable=True)
    party_key: Mapped[str] = mapped_column(String(24), default="", server_default="")
    category_auto: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    # банк исправил реквизиты, и статья человека им противоречит: снимает новая разметка
    needs_check: Mapped[bool] = mapped_column(Boolean, default=False, server_default=sa.false())
    # валюта операции может отличаться от валюты счета: показывается отдельной строкой, пересчета нет (раздел 4)

    @validates("amount_minor")
    def _money(self, key, value):
        return _whole_minor(value)


def on_shown_account() -> ColumnElement[bool]:
    """Операция счета, который владелец не скрыл."""
    return FinTransaction.account_id.not_in(select(FinAccount.id).where(FinAccount.hidden_at.is_not(None)))


def visible() -> ColumnElement[bool]:
    """Операция видна в отчетах, списках и очередях: не удалена, и ее счет не скрыт. Запрос по всем счетам сразу берет
    это условие, а не один deleted_at: скрытый счет своих операций удаленными не помечает."""
    return FinTransaction.deleted_at.is_(None) & on_shown_account()


class FinCounterpartyRule(Base):
    """Подсказка «этот плательщик это клиент X»: применяется как предложение, подтверждает человек."""

    __tablename__ = "fin_counterparty_rule"
    __table_args__ = _T
    id: Mapped[uuid.UUID] = _id()
    match_inn: Mapped[str] = mapped_column(String(12), default="")
    match_name: Mapped[str] = mapped_column(String(300), default="")
    category_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("finance.fin_category.id"), nullable=True)
    client_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("client.id", ondelete="SET NULL"), nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)


class FinBalanceCheck(Base):
    """Сверка остатка выписки с расчетом. Расхождение показывается красным и не скрывается."""

    __tablename__ = "fin_balance_check"
    __table_args__ = (
        CheckConstraint("diff_minor = statement_balance_minor - computed_minor", name="ck_fin_balance_check_diff"),
        _T,
    )
    id: Mapped[uuid.UUID] = _id()
    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("finance.fin_account.id"))
    as_of: Mapped[date] = mapped_column(Date)
    statement_balance_minor: Mapped[int] = mapped_column(BigInteger)
    computed_minor: Mapped[int] = mapped_column(BigInteger)
    diff_minor: Mapped[int] = mapped_column(BigInteger)

    @validates("statement_balance_minor", "computed_minor", "diff_minor")
    def _money(self, key, value):
        return _whole_minor(value)


class ClientPayment(Base):
    """Оплата клиента за период, ручной ввод (docs/ADMIN.md, раздел 4а; Issue #93).

    Описывает, за какой период клиент заплатил; в ДДС и «Приходы по клиентам» не входит (они считаются только по
    fin_transaction). Удаления нет: ошибочная запись аннулируется (voided_at, причина) и вносится новая. Связь с
    операцией выписки один к одному среди действующих записей; аннулированная сохраняет ссылку для истории."""

    __tablename__ = "client_payment"
    __table_args__ = (
        CheckConstraint("amount_minor > 0", name="ck_client_payment_amount"),
        CheckConstraint(CURRENCY_CHECK, name="ck_client_payment_currency"),
        CheckConstraint("period_to >= period_from", name="ck_client_payment_period"),
        CheckConstraint("(voided_at IS NULL) = (void_reason IS NULL)", name="ck_client_payment_void"),
        Index("ix_client_payment_client", "client_id", "period_from"),
        Index("ux_client_payment_transaction", "fin_transaction_id", unique=True,
              postgresql_where="voided_at IS NULL AND fin_transaction_id IS NOT NULL"),
        _T,
    )
    id: Mapped[uuid.UUID] = _id()
    # без каскада: история оплат это учет компании, удаление клиента с оплатами требует отдельного решения
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="RESTRICT"))
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3), default="RUB", server_default="RUB")
    paid_on: Mapped[date] = mapped_column(Date)
    period_from: Mapped[date] = mapped_column(Date)
    period_to: Mapped[date] = mapped_column(Date)
    product_label: Mapped[str | None] = mapped_column(String(200), nullable=True)  # тарифов пока нет
    fin_transaction_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("finance.fin_transaction.id", ondelete="RESTRICT"), nullable=True)
    note: Mapped[str] = mapped_column(Text, default="", server_default="")
    entered_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = _ts(default=now)
    voided_at: Mapped[datetime | None] = _ts(nullable=True)
    voided_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    void_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)

    @validates("amount_minor")
    def _money(self, key, value):
        return _whole_minor(value)


FINANCE_TABLES = ("client_payment", "fin_account", "fin_balance_check", "fin_category", "fin_counterparty_rule",
                  "fin_import", "fin_transaction", "organization", "organization_link", "site_cost", "lead_credit")

from echo_api.finance import cost_models, credit_model, org_models  # noqa: E402,F401
