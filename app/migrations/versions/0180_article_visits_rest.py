"""Визиты из поиска, страницу которых Метрика не назвала (Issue #1926).

Только добавляющая: пустые столбцы в снимках вклада статей; прежний код о них не знает. Откат удаляет их: прежний код
такие отчеты не принимал, и числа Метрики по статьям снова не обновляются.

Revision ID: 0180
Revises: 0178
Create Date: 2026-12-29
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0180'
down_revision: Union[str, Sequence[str], None] = '0178'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

COLUMNS = ('site_visits_rest', 'site_leads_rest')


def upgrade() -> None:
    for name in COLUMNS:
        op.add_column('article_window', sa.Column(name, sa.BigInteger(), nullable=True))
        op.add_column('article_day', sa.Column(name, sa.BigInteger(), nullable=True))


def downgrade() -> None:
    for name in COLUMNS:
        op.drop_column('article_day', name)
        op.drop_column('article_window', name)
