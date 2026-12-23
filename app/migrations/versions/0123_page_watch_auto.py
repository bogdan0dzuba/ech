"""Запрет новых статей, который проверка страниц ставит и снимает сама (решение 1545).

Только добавляющая: пустой столбец page_watch.auto_state. NULL: запрета нет, прежний код столбца не знает и продолжает
читать hold_new. Откат удаляет столбец: запрет владельца остается, запрет системы снимается.

Revision ID: 0123
Revises: 0122
Create Date: 2026-12-23
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0123'
down_revision: Union[str, Sequence[str], None] = '0122'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('page_watch', sa.Column('auto_state', sa.String(8), nullable=True))
    op.create_check_constraint('ck_page_watch_auto', 'page_watch',
                               "auto_state IS NULL OR auto_state IN ('held', 'released')")


def downgrade() -> None:
    op.drop_constraint('ck_page_watch_auto', 'page_watch', type_='check')
    op.drop_column('page_watch', 'auto_state')
