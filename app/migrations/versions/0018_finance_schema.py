"""Схема finance: таблицы финансов компании fin_* (docs/ADMIN.md, раздел 4; Issue #67).

Только расширяющая: новая схема и новые таблицы, существующие не меняются. Данные компании, не клиента.
Выкат только после копии базы вне сервера (Issue #18). Откат (downgrade) удаляет схему и все финансовые данные: после
появления данных откатывать только код, не миграцию.

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-11
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0018'
down_revision: Union[str, Sequence[str], None] = '0017'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

S = 'finance'


def _id():
    return sa.Column('id', sa.Uuid(), primary_key=True)


def upgrade() -> None:
    op.execute('CREATE SCHEMA IF NOT EXISTS finance')
    op.create_table(
        'fin_account', _id(),
        sa.Column('name', sa.String(200), nullable=False),
        sa.Column('kind', sa.String(16), nullable=False),
        sa.Column('currency', sa.String(3), nullable=False, server_default='RUB'),
        sa.Column('opening_balance_minor', sa.BigInteger(), nullable=False, server_default='0'),
        sa.Column('opening_date', sa.Date(), nullable=True),
        sa.Column('is_active', sa.Boolean(), nullable=False, server_default='true'),
        sa.CheckConstraint("kind IN ('bank', 'cash', 'payment_system')", name='ck_fin_account_kind'),
        sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name='ck_fin_account_currency'),
        schema=S,
    )
    op.create_table(
        'fin_category', _id(),
        sa.Column('name', sa.String(200), nullable=False),
        sa.Column('direction', sa.String(16), nullable=False),
        sa.Column('dds_section', sa.String(16), nullable=False),
        sa.Column('sort', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('is_active', sa.Boolean(), nullable=False, server_default='true'),
        sa.CheckConstraint("direction IN ('in', 'out', 'transfer')", name='ck_fin_category_direction'),
        sa.CheckConstraint("dds_section IN ('operating', 'investing', 'financing')", name='ck_fin_category_section'),
        schema=S,
    )
    op.create_table(
        'fin_import', _id(),
        sa.Column('account_id', sa.Uuid(), sa.ForeignKey('finance.fin_account.id'), nullable=False),
        sa.Column('uploaded_by', sa.Uuid(), sa.ForeignKey('app_user.id', ondelete='SET NULL'), nullable=True),
        sa.Column('uploaded_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('filename', sa.String(300), nullable=False),
        sa.Column('sha256', sa.String(64), nullable=False),
        sa.Column('format_profile', sa.String(64), nullable=False),
        sa.Column('period_from', sa.Date(), nullable=True),
        sa.Column('period_to', sa.Date(), nullable=True),
        sa.Column('rows_total', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('rows_new', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('rows_duplicate', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('rows_error', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('status', sa.String(16), nullable=False, server_default='parsed'),
        sa.Column('stored_path', sa.String(500), nullable=False),
        sa.Column('source', sa.String(8), nullable=False, server_default='file'),
        sa.CheckConstraint("status IN ('parsed', 'confirmed', 'rejected')", name='ck_fin_import_status'),
        sa.CheckConstraint("source IN ('file', 'api')", name='ck_fin_import_source'),
        schema=S,
    )
    op.create_index('ux_fin_import_sha256', 'fin_import', ['sha256'], unique=True, schema=S,
                    postgresql_where=sa.text("status <> 'rejected'"))
    op.create_table(
        'fin_transaction', _id(),
        sa.Column('account_id', sa.Uuid(), sa.ForeignKey('finance.fin_account.id'), nullable=False),
        sa.Column('import_id', sa.Uuid(), sa.ForeignKey('finance.fin_import.id'), nullable=True),
        sa.Column('occurred_on', sa.Date(), nullable=False),
        sa.Column('direction', sa.String(3), nullable=False),
        sa.Column('amount_minor', sa.BigInteger(), nullable=False),
        sa.Column('currency', sa.String(3), nullable=False, server_default='RUB'),
        sa.Column('counterparty_name', sa.String(300), nullable=False),
        sa.Column('counterparty_inn', sa.String(12), nullable=False),
        sa.Column('purpose', sa.Text(), nullable=False),
        sa.Column('bank_ref', sa.String(120), nullable=False),
        sa.Column('category_id', sa.Uuid(), sa.ForeignKey('finance.fin_category.id'), nullable=True),
        sa.Column('client_id', sa.Uuid(), sa.ForeignKey('client.id', ondelete='SET NULL'), nullable=True),
        sa.Column('status', sa.String(16), nullable=False, server_default='new'),
        sa.Column('note', sa.Text(), nullable=False),
        sa.Column('is_manual', sa.Boolean(), nullable=False, server_default='false'),
        sa.Column('dedup_key', sa.String(64), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("direction IN ('in', 'out')", name='ck_fin_transaction_direction'),
        sa.CheckConstraint('amount_minor > 0', name='ck_fin_transaction_amount'),
        sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name='ck_fin_transaction_currency'),
        sa.CheckConstraint("status IN ('new', 'categorized', 'confirmed')", name='ck_fin_transaction_status'),
        schema=S,
    )
    # уникальность только среди действующих строк: отмена импорта освобождает ключи (docs/ADMIN.md, раздел 4)
    op.create_index('ux_fin_transaction_dedup', 'fin_transaction', ['account_id', 'dedup_key'], unique=True,
                    schema=S, postgresql_where=sa.text('deleted_at IS NULL'))
    op.create_index('ix_fin_transaction_account_date', 'fin_transaction', ['account_id', 'occurred_on'], schema=S)
    op.create_index('ix_fin_transaction_client', 'fin_transaction', ['client_id'], schema=S)
    op.create_table(
        'fin_counterparty_rule', _id(),
        sa.Column('match_inn', sa.String(12), nullable=False),
        sa.Column('match_name', sa.String(300), nullable=False),
        sa.Column('category_id', sa.Uuid(), sa.ForeignKey('finance.fin_category.id'), nullable=True),
        sa.Column('client_id', sa.Uuid(), sa.ForeignKey('client.id', ondelete='SET NULL'), nullable=True),
        sa.Column('created_by', sa.Uuid(), sa.ForeignKey('app_user.id', ondelete='SET NULL'), nullable=True),
        schema=S,
    )
    op.create_table(
        'fin_balance_check', _id(),
        sa.Column('account_id', sa.Uuid(), sa.ForeignKey('finance.fin_account.id'), nullable=False),
        sa.Column('as_of', sa.Date(), nullable=False),
        sa.Column('statement_balance_minor', sa.BigInteger(), nullable=False),
        sa.Column('computed_minor', sa.BigInteger(), nullable=False),
        sa.Column('diff_minor', sa.BigInteger(), nullable=False),
        sa.CheckConstraint('diff_minor = statement_balance_minor - computed_minor', name='ck_fin_balance_check_diff'),
        schema=S,
    )


def downgrade() -> None:
    for name in ('fin_balance_check', 'fin_counterparty_rule', 'fin_transaction', 'fin_import', 'fin_category',
                 'fin_account'):
        op.drop_table(name, schema=S)
    op.execute('DROP SCHEMA IF EXISTS finance')
