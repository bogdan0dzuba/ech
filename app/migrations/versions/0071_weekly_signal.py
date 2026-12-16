"""Сигналы недельного отчета: находки правил по неделям (Issue #720, B5.9, решение РЕШЕНИЕ_N).

Только расширяющая: одна новая таблица, существующие не меняются. weekly_signal: строка на клиента, неделю
(понедельник по Москве), правило, систему и место (1-10 по очкам). Находки системы google помечены флагом google (их
стирает отключение Google, решение 110) и всегда audience client; текст запросов не хранится (решение 153): у находок
по запросам subject это HMAC ключа запроса. Прежний код (откат релиза) таблицы не знает и не трогает. Откат
(downgrade) удаляет таблицу: сигналы пересоберутся командой rebuild только по данным, которые еще хранятся.

Номер 0071: 0068 на main (PR #744), 0069 заявлен PR #768, 0070 заявлен PR #784. Перед слиянием родитель = голова main на
момент слияния; голова должна быть ровно одна (docs/COORDINATION.md, раздел 6).

Revision ID: 0071
Revises: 0068
Create Date: 2026-12-16
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0071'
down_revision: Union[str, Sequence[str], None] = '0068'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'weekly_signal',
        sa.Column('client_id', sa.Uuid(), nullable=False),
        sa.Column('week_start', sa.Date(), nullable=False),
        sa.Column('rule', sa.String(length=32), nullable=False),
        sa.Column('system', sa.String(length=8), nullable=False),
        sa.Column('place', sa.SmallInteger(), nullable=False),
        sa.Column('google', sa.Boolean(), nullable=False),
        sa.Column('audience', sa.String(length=8), nullable=False),
        sa.Column('subject_kind', sa.String(length=8), nullable=False),
        sa.Column('subject', sa.String(length=64), nullable=False),
        sa.Column('numbers', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('refs', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('score', sa.Float(), nullable=False),
        sa.Column('is_new', sa.Boolean(), server_default='false', nullable=False),
        sa.Column('rules_version', sa.SmallInteger(), nullable=False),
        sa.Column('built_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint('EXTRACT(ISODOW FROM week_start) = 1', name='ck_weekly_signal_monday'),
        sa.CheckConstraint("rule ~ '^[a-z][a-z_]{0,31}$'", name='ck_weekly_signal_rule'),
        sa.CheckConstraint("system IN ('yandex', 'google', 'site')", name='ck_weekly_signal_system'),
        sa.CheckConstraint("audience IN ('client', 'team')", name='ck_weekly_signal_audience'),
        sa.CheckConstraint("subject_kind IN ('page', 'article', 'query', 'source', 'site')",
                           name='ck_weekly_signal_kind'),
        sa.CheckConstraint("google = (system = 'google')", name='ck_weekly_signal_google'),
        sa.CheckConstraint("NOT google OR audience = 'client'", name='ck_weekly_signal_google_audience'),
        sa.CheckConstraint('place BETWEEN 1 AND 10', name='ck_weekly_signal_place'),
        sa.CheckConstraint('rules_version >= 1', name='ck_weekly_signal_version'),
        sa.CheckConstraint("subject <> ''", name='ck_weekly_signal_subject'),
        sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('client_id', 'week_start', 'rule', 'system', 'place'),
    )
    op.create_index('ix_weekly_signal_query', 'weekly_signal', ['client_id'],
                    postgresql_where=sa.text("subject_kind = 'query'"))


def downgrade() -> None:
    op.drop_index('ix_weekly_signal_query', table_name='weekly_signal')
    op.drop_table('weekly_signal')
