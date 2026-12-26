"""Сверка операций банка: время, метка счета второй стороны и кто поставил статью (Issue #137, вторая проверка).

Только добавляющая: прежний код колонок не знает, после отката работает как раньше.

Revision ID: 0145
Revises: 0144
Create Date: 2026-12-27
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0145'
down_revision: Union[str, Sequence[str], None] = '0144'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('fin_transaction', sa.Column('bank_at', sa.DateTime(timezone=True), nullable=True), schema='finance')
    op.add_column('fin_transaction', sa.Column('party_key', sa.String(24), nullable=False, server_default=''),
                  schema='finance')
    op.add_column('fin_transaction', sa.Column('category_auto', sa.Boolean(), nullable=True), schema='finance')
    op.add_column('fin_transaction', sa.Column('needs_check', sa.Boolean(), nullable=False,
                                               server_default=sa.false()), schema='finance')


def downgrade() -> None:
    for name in ('needs_check', 'category_auto', 'party_key', 'bank_at'):
        op.drop_column('fin_transaction', name, schema='finance')
