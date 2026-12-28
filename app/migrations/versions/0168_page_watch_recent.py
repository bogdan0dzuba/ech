"""Запрет новых статей, когда Google не берет последние вышедшие (Issue #1827, docs/PAGE-WATCH.md, раздел 3).

Только добавляющая: два пустых столбца page_watch. recent_state: held, пока запрет стоит, released, если владелец его
снял; recent_alerted_at: когда о запрете сказали команде. Прежний код столбцов не знает. Откат удаляет их: запрет по
этому правилу снимается, остальные запреты остаются.

Revision ID: 0168
Revises: 0164
Create Date: 2026-12-28
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0168'
down_revision: Union[str, Sequence[str], None] = '0164'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('page_watch', sa.Column('recent_state', sa.String(8), nullable=True))
    op.add_column('page_watch', sa.Column('recent_alerted_at', sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint('ck_page_watch_recent', 'page_watch',
                               "recent_state IS NULL OR recent_state IN ('held', 'released')")


def downgrade() -> None:
    op.drop_constraint('ck_page_watch_recent', 'page_watch', type_='check')
    op.drop_column('page_watch', 'recent_alerted_at')
    op.drop_column('page_watch', 'recent_state')
