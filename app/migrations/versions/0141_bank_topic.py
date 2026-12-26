"""Приходы на счет компании в тему группы: номер темы у привязки (Issue #1595).

Только добавляющая: прежний код колонки не знает и после отката пишет в общий чат той же группы.

Revision ID: 0141
Revises: 0140
Create Date: 2026-12-26
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0141'
down_revision: Union[str, Sequence[str], None] = '0140'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('bank_feed', sa.Column('tg_thread_id', sa.BigInteger(), nullable=True))


def downgrade() -> None:
    op.drop_column('bank_feed', 'tg_thread_id')
