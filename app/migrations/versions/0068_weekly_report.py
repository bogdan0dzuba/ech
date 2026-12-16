"""Недельный отчет клиенту: части отчета по неделям (Issue #719, B5.9, решение 166 предв.).

Только расширяющая: одна новая таблица, существующие не меняются. weekly_report_part: строка на клиента, неделю
(понедельник по Москве) и часть; части Google отдельными строками с флагом google (их стирает отключение Google,
решение 110). Прежний код (откат релиза) таблицы не знает и не трогает. Откат (downgrade) удаляет таблицу: отчеты
пересоберутся командой rebuild только по данным, которые еще хранятся.

Номер 0068 и родитель 0067: голова main на 16.12.2026 20:00 UTC 0067 (PR #684); 0065 и 0066 заявлены PR #717 и #718.
Перед слиянием родитель = голова main на момент слияния; голова должна быть ровно одна (docs/COORDINATION.md,
раздел 6).

Revision ID: 0068
Revises: 0067
Create Date: 2026-12-16
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0068'
down_revision: Union[str, Sequence[str], None] = '0067'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'weekly_report_part',
        sa.Column('client_id', sa.Uuid(), nullable=False),
        sa.Column('week_start', sa.Date(), nullable=False),
        sa.Column('part', sa.String(length=31), nullable=False),
        sa.Column('google', sa.Boolean(), nullable=False),
        sa.Column('status', sa.String(length=8), nullable=False),
        sa.Column('body', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('rules_version', sa.SmallInteger(), nullable=False),
        sa.Column('built_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('data_as_of', sa.Date(), nullable=True),
        sa.Column('late', sa.Boolean(), server_default='false', nullable=False),
        sa.CheckConstraint('EXTRACT(ISODOW FROM week_start) = 1', name='ck_weekly_report_part_monday'),
        sa.CheckConstraint("status IN ('ok', 'partial', 'no_data', 'skipped')", name='ck_weekly_report_part_status'),
        sa.CheckConstraint("part ~ '^[a-z][a-z_]{0,30}$'", name='ck_weekly_report_part_name'),
        sa.CheckConstraint("google = (part ~ '_google$')", name='ck_weekly_report_part_google'),
        sa.CheckConstraint('rules_version >= 1', name='ck_weekly_report_part_version'),
        sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('client_id', 'week_start', 'part'),
    )


def downgrade() -> None:
    op.drop_table('weekly_report_part')
