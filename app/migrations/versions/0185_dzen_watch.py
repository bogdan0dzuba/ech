"""Наблюдение за подключением Дзена (Issue #1928): когда проверяли, когда все стало готово к заявке, когда лента
читалась, с какого времени не читается и когда о сбое сказали команде.

Только добавляющая: новые колонки пустые, прежний код о них не знает.

Revision ID: 0185
Revises: 0184
Create Date: 2026-12-29
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0185'
down_revision: Union[str, Sequence[str], None] = '0184'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('dzen_setup', sa.Column('checked_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('dzen_setup', sa.Column('ready_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('dzen_setup', sa.Column('feed_ok_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('dzen_setup', sa.Column('feed_down_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('dzen_setup', sa.Column('down_told_at', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column('dzen_setup', 'down_told_at')
    op.drop_column('dzen_setup', 'feed_down_at')
    op.drop_column('dzen_setup', 'feed_ok_at')
    op.drop_column('dzen_setup', 'ready_at')
    op.drop_column('dzen_setup', 'checked_at')
