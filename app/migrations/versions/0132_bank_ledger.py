"""Операции счетов из банка в «Финансы»: чем узнаем счет, до какого дня прочитана выписка, остаток банка (Issue #1613).

Только добавляющая: прежний код новых колонок не знает. Откат теряет связь счетов с банком: после повторного наката
операции прочитались бы вторыми счетами, поэтому откатывать только код.

Revision ID: 0132
Revises: 0131
Create Date: 2026-12-24
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0132'
down_revision: Union[str, Sequence[str], None] = '0131'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('fin_account', sa.Column('bank_key', sa.String(16), nullable=True), schema='finance')
    op.add_column('fin_account', sa.Column('bank_last4', sa.String(4), nullable=True), schema='finance')
    op.add_column('fin_account', sa.Column('bank_read_at', sa.DateTime(timezone=True), nullable=True),
                  schema='finance')
    op.add_column('fin_account', sa.Column('bank_read_from', sa.Date(), nullable=True), schema='finance')
    op.add_column('fin_account', sa.Column('bank_error', sa.String(32), nullable=True), schema='finance')
    op.add_column('fin_account', sa.Column('bank_balance_minor', sa.BigInteger(), nullable=True), schema='finance')
    op.create_unique_constraint('uq_fin_account_bank_key', 'fin_account', ['bank_key'], schema='finance')
    op.add_column('bank_feed', sa.Column('ledger_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('bank_feed', sa.Column('ledger_error', sa.String(32), nullable=True))


def downgrade() -> None:
    op.drop_column('bank_feed', 'ledger_error')
    op.drop_column('bank_feed', 'ledger_at')
    op.drop_constraint('uq_fin_account_bank_key', 'fin_account', schema='finance')
    for name in ('bank_balance_minor', 'bank_error', 'bank_read_from', 'bank_read_at', 'bank_last4', 'bank_key'):
        op.drop_column('fin_account', name, schema='finance')
