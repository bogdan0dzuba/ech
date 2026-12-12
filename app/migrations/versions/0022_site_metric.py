"""Числа здоровья сайта: таблица site_metric (Issue #114).

Только создание таблицы (расширяющая). На проде не применять до копии вне сервера и проверки восстановления (#18).
0019 (PR 273) уже в main, поэтому цепочка 0018, 0019, 0022. Открытые PR 277 (0020) и 281 (0021) тоже ссылаются на
0018: влитый вторым и далее пересобирается на main, down_revision выставляется на текущую голову, CI повторяется.
Номера могут не совпадать с порядком в цепочке: важна одна голова.

Revision ID: 0022
Revises: 0019
Create Date: 2026-12-11
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0022'
down_revision: Union[str, Sequence[str], None] = '0019'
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
    sa.CheckConstraint("status = 'error' OR data IS NOT NULL", name='ck_site_metric_ok_data'),
    sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('client_id', 'source')
    )


def downgrade() -> None:
    op.drop_table('site_metric')
