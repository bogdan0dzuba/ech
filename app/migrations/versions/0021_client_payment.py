"""Статус аккаунта клиента и ручные оплаты за период (Issue #93, docs/ADMIN.md, раздел 4а).

Только расширяющая: две колонки client (status, status_changed_at, обе необязательные, существующие клиенты получают
«не задан») и новая таблица finance.client_payment. Деньги целым числом минимальных единиц. Откат удаляет таблицу
оплат и статусы: после появления данных откатывать только код, не миграцию. Выкат только после копии базы вне
сервера (Issue #18).

Revision ID: 0021
Revises: 0019
Create Date: 2026-12-11
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0021'
down_revision: Union[str, Sequence[str], None] = '0019'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

S = 'finance'


def upgrade() -> None:
    op.add_column('client', sa.Column('status', sa.String(16), nullable=True))
    op.add_column('client', sa.Column('status_changed_at', sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint(
        'ck_client_status', 'client', "status IS NULL OR status IN ('trial', 'active', 'suspended', 'closed')")
    op.create_table(
        'client_payment',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('client_id', sa.Uuid(), sa.ForeignKey('client.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('amount_minor', sa.BigInteger(), nullable=False),
        sa.Column('currency', sa.String(3), nullable=False, server_default='RUB'),
        sa.Column('paid_on', sa.Date(), nullable=False),
        sa.Column('period_from', sa.Date(), nullable=False),
        sa.Column('period_to', sa.Date(), nullable=False),
        sa.Column('product_label', sa.String(200), nullable=True),
        sa.Column('fin_transaction_id', sa.Uuid(), sa.ForeignKey('finance.fin_transaction.id', ondelete='RESTRICT'),
                  nullable=True),
        sa.Column('note', sa.Text(), nullable=False, server_default=''),
        sa.Column('entered_by', sa.Uuid(), sa.ForeignKey('app_user.id', ondelete='SET NULL'), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('voided_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('voided_by', sa.Uuid(), sa.ForeignKey('app_user.id', ondelete='SET NULL'), nullable=True),
        sa.Column('void_reason', sa.String(500), nullable=True),
        sa.CheckConstraint('amount_minor > 0', name='ck_client_payment_amount'),
        sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name='ck_client_payment_currency'),
        sa.CheckConstraint('period_to >= period_from', name='ck_client_payment_period'),
        sa.CheckConstraint('(voided_at IS NULL) = (void_reason IS NULL)', name='ck_client_payment_void'),
        schema=S,
    )
    op.create_index('ix_client_payment_client', 'client_payment', ['client_id', 'period_from'], schema=S)
    # одна операция выписки подтверждает не больше одной действующей оплаты (docs/ADMIN.md, раздел 4а, правило 4)
    op.create_index('ux_client_payment_transaction', 'client_payment', ['fin_transaction_id'], unique=True, schema=S,
                    postgresql_where=sa.text('voided_at IS NULL AND fin_transaction_id IS NOT NULL'))


def downgrade() -> None:
    op.drop_table('client_payment', schema=S)
    op.drop_constraint('ck_client_status', 'client', type_='check')
    op.drop_column('client', 'status_changed_at')
    op.drop_column('client', 'status')
