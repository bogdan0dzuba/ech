"""Последний день закрытого счета в «Финансах» (Issue #1618).

Только добавляющая: прежний код колонку не знает, после отката закрытый счет снова делает отчет неполным, как раньше.

Revision ID: 0165
Revises: 0164
Create Date: 2026-12-28
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0165'
down_revision: Union[str, Sequence[str], None] = '0164'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('fin_account', sa.Column('closed_on', sa.Date(), nullable=True), schema='finance')


def downgrade() -> None:
    op.drop_column('fin_account', 'closed_on', schema='finance')
