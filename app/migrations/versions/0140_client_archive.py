"""Архив списка «Клиенты» и вид метки «тестовый проект» (тренировка, не клиент).

Только добавляющая: две пустые колонки, прежний код их не читает. Откат теряет сами отметки.

Revision ID: 0140
Revises: 0139
Create Date: 2026-12-25
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0140'
down_revision: Union[str, Sequence[str], None] = '0139'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('client', sa.Column('test_tag', sa.String(16), nullable=True))
    op.add_column('client', sa.Column('archived_at', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column('client', 'archived_at')
    op.drop_column('client', 'test_tag')
