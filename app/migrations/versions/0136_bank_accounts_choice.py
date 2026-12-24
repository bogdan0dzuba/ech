"""Какие счета банка вести: выбор владельца и скрытые счета в «Финансах» (Issue #1595).

Только добавляющая, прежний код новых колонок не знает. Откат кода: снова читаются все счета, скрытые в отчетах видны,
их месяцы помечены неполными. Новый код после повторного выката скроет их на ближайшем чтении.

Revision ID: 0136
Revises: 0135
Create Date: 2026-12-24
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0136'
down_revision: Union[str, Sequence[str], None] = '0135'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('bank_feed', sa.Column('only', postgresql.JSONB(), nullable=True))
    op.add_column('fin_account', sa.Column('hidden_at', sa.DateTime(timezone=True), nullable=True), schema='finance')


def downgrade() -> None:
    op.drop_column('fin_account', 'hidden_at', schema='finance')
    op.drop_column('bank_feed', 'only')
