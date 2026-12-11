"""Числа здоровья сайта: таблица site_metric (Issue #114).

Только создание таблицы (расширяющая). На проде не применять до копии вне сервера и проверки восстановления (#18).
Другие открытые ветки тоже ссылаются на 0018 (0019 в PR 273, 0021 в ветке финансов): перед слиянием пересобрать
ветку на main и выставить down_revision на текущую голову.

Revision ID: 0022
Revises: 0018
Create Date: 2026-12-11
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0022'
down_revision: Union[str, Sequence[str], None] = '0018'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('site_metric',
    sa.Column('client_id', sa.Uuid(), nullable=False),
    sa.Column('source', sa.String(length=16), nullable=False),
    sa.Column('subject', sa.String(length=300), nullable=False),
    sa.Column('status', sa.String(length=8), nullable=False),
    sa.Column('data', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=True),
    sa.Column('period_from', sa.DateTime(timezone=True), nullable=True),
    sa.Column('period_to', sa.DateTime(timezone=True), nullable=True),
    sa.Column('fetched_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('error', sa.String(length=32), nullable=True),
    sa.CheckConstraint("source IN ('speed', 'indexing', 'search', 'goals')", name='ck_site_metric_source'),
    sa.CheckConstraint("status IN ('ok', 'error')", name='ck_site_metric_status'),
    sa.CheckConstraint("status = 'ok' OR error IS NOT NULL", name='ck_site_metric_error_code'),
    sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('client_id', 'source')
    )


def downgrade() -> None:
    op.drop_table('site_metric')
