"""Итог проверки «дойдет ли правка до сайта» и время ее последней попытки: две колонки в repo_access (Issue #1584).

Только добавляющая: обе колонки необязательные, прежний код их не знает. Откат удаляет колонки: итог составит заново
суточная проверка.

Revision ID: 0125
Revises: 0124
Create Date: 2026-12-24
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0125'
down_revision: Union[str, Sequence[str], None] = '0124'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('repo_access', sa.Column('reach', postgresql.JSONB(none_as_null=True), nullable=True))
    op.add_column('repo_access', sa.Column('reach_at', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    for name in ('reach_at', 'reach'):
        op.drop_column('repo_access', name)
