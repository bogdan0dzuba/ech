"""Оповещения команды: название группы и темы для экрана (решение 1228).

Только добавляющая: прежний код колонок не знает.

Revision ID: 0148
Revises: 0147
Create Date: 2026-12-27
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0148'
down_revision: Union[str, Sequence[str], None] = '0147'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('team_alert_chat', sa.Column('chat_title', sa.String(128), nullable=True))
    op.add_column('team_alert_chat', sa.Column('topic_name', sa.String(128), nullable=True))


def downgrade() -> None:
    op.drop_column('team_alert_chat', 'topic_name')
    op.drop_column('team_alert_chat', 'chat_title')
