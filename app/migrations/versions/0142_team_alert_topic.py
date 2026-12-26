"""Оповещения команды в тему группы: номер темы у привязки (решение 1228).

Только добавляющая: прежний код колонки не знает и после отката пишет в общий чат той же группы.

Revision ID: 0142
Revises: 0141
Create Date: 2026-12-26
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0142'
down_revision: Union[str, Sequence[str], None] = '0141'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('team_alert_chat', sa.Column('tg_thread_id', sa.BigInteger(), nullable=True))


def downgrade() -> None:
    op.drop_column('team_alert_chat', 'tg_thread_id')
