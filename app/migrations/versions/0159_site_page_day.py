"""Страницы сайта по данным Метрики по дням (Issue #760): период «7 дней» и свои даты вкладки «Страницы и статьи».

Только добавляющая: новая таблица, прежний код ее не читает. Откат удаляет таблицу, дни соберутся заново сбором Метрики
после повторного выката. Номер назначен координатором; родитель = голова main на момент слияния (docs/COORDINATION.md,
раздел 6).

Revision ID: 0159
Revises: 0154
Create Date: 2026-12-28
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0159'
down_revision: Union[str, Sequence[str], None] = '0154'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'site_page_day',
        sa.Column('client_id', sa.Uuid(), nullable=False),
        sa.Column('site_id', sa.Uuid(), nullable=False),
        sa.Column('subject', sa.String(length=300), nullable=False),
        sa.Column('day', sa.Date(), nullable=False),
        sa.Column('data', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'),
                  nullable=False),
        sa.Column('leads_set', sa.BigInteger(), nullable=True),
        sa.Column('basis', sa.String(length=16), nullable=False),
        sa.Column('fetched_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['site_id', 'client_id'], ['site.id', 'site.client_id'],
                                name='fk_site_page_day_site', ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('client_id', 'subject', 'day'),
    )


def downgrade() -> None:
    op.drop_table('site_page_day')
