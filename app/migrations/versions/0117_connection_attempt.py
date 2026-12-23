"""Когда начата попытка, давшая подключение Яндекса или Google (решение __PR__).

Добавляющая: столбец connection.attempt_at, у прежних строк NULL. Прежний код столбца не знает. Откат удаляет столбец.

Revision ID: 0117
Revises: 0116
Create Date: 2026-12-23
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0117'
down_revision: Union[str, Sequence[str], None] = '0116'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('connection', sa.Column('attempt_at', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column('connection', 'attempt_at')
