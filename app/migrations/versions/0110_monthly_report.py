"""Месячный отчет клиенту: части отчета по месяцам (Issue #1315, B5.9).

Только добавляющая: одна новая таблица. Прежний код таблицы не знает и не трогает. Откат удаляет таблицу: отчеты
соберутся заново за последние месяцы по данным, которые еще хранятся.

Revision ID: 0110
Revises: 0109
Create Date: 2026-12-22
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0110'
down_revision: Union[str, Sequence[str], None] = '0109'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'monthly_report_part',
        sa.Column('client_id', sa.Uuid(), nullable=False),
        sa.Column('month_start', sa.Date(), nullable=False),
        sa.Column('part', sa.String(length=31), nullable=False),
        sa.Column('google', sa.Boolean(), nullable=False),
        sa.Column('status', sa.String(length=8), nullable=False),
        sa.Column('body', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('rules_version', sa.SmallInteger(), nullable=False),
        sa.Column('built_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('data_as_of', sa.Date(), nullable=True),
        sa.Column('late', sa.Boolean(), server_default='false', nullable=False),
        sa.CheckConstraint('EXTRACT(DAY FROM month_start) = 1', name='ck_monthly_report_part_first_day'),
        sa.CheckConstraint("status IN ('ok', 'partial', 'no_data')", name='ck_monthly_report_part_status'),
        sa.CheckConstraint("part ~ '^[a-z][a-z_]{0,30}$'", name='ck_monthly_report_part_name'),
        sa.CheckConstraint("google = (part ~ '_google$')", name='ck_monthly_report_part_google'),
        sa.CheckConstraint('rules_version >= 1', name='ck_monthly_report_part_version'),
        sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('client_id', 'month_start', 'part'),
    )


def downgrade() -> None:
    op.drop_table('monthly_report_part')
