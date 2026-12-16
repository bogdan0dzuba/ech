"""Визиты и заявки по источнику визита по дням (Issue #613, B14.17): таблицы site_traffic_day и site_traffic_state.

Только расширяющая: две новые таблицы, существующие не меняются; прежний код (откат релиза) их не читает и не пишет.
Откат (downgrade) удаляет обе таблицы: числа пересоберутся сборщиком Метрики из ее истории.

Номер 0056 назначен координатором 16.12.2026 (0055 у PR #678, влить раньше). Родитель пока 0054 (голова main), после
слияния #678 он станет 0055; голова должна быть ровно одна (docs/COORDINATION.md, раздел 6).

Revision ID: 0056
Revises: 0054
Create Date: 2026-12-16
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0056'
down_revision: Union[str, Sequence[str], None] = '0054'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

BUCKETS = ("bucket IN ('total', 'search_yandex', 'search_google', 'search_other', 'ai', 'ads', 'direct', 'links', "
           "'other')")


def upgrade() -> None:
    op.create_table(
        'site_traffic_day',
        sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('client_id', sa.Uuid(), nullable=False),
        sa.Column('subject', sa.String(length=300), nullable=False),
        sa.Column('day', sa.Date(), nullable=False),
        sa.Column('bucket', sa.String(length=16), nullable=False),
        sa.Column('system', sa.String(length=16), server_default='', nullable=False),
        sa.Column('visits', sa.BigInteger(), nullable=False),
        sa.Column('leads', sa.BigInteger(), nullable=True),
        sa.Column('leads_set', sa.BigInteger(), nullable=True),
        sa.Column('fetched_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(BUCKETS, name='ck_site_traffic_day_bucket'),
        sa.CheckConstraint("(bucket = 'ai') = (system <> '')", name='ck_site_traffic_day_system'),
        sa.CheckConstraint('visits >= 0 AND (leads IS NULL OR leads >= 0)', name='ck_site_traffic_day_counts'),
        sa.CheckConstraint('leads IS NULL OR leads_set IS NOT NULL', name='ck_site_traffic_day_leads_set'),
        sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('client_id', 'subject', 'day', 'bucket', 'system', name='uq_site_traffic_day'),
    )
    op.create_table(
        'site_traffic_state',
        sa.Column('client_id', sa.Uuid(), nullable=False),
        sa.Column('subject', sa.String(length=300), nullable=False),
        sa.Column('status', sa.String(length=8), nullable=False),
        sa.Column('error', sa.String(length=32), nullable=True),
        sa.Column('attempted_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('fetched_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('day_from', sa.Date(), nullable=True),
        sa.Column('day_to', sa.Date(), nullable=True),
        sa.Column('unknown_sources', sa.Integer(), server_default='0', nullable=False),
        sa.Column('unknown_engines', sa.Integer(), server_default='0', nullable=False),
        sa.Column('ai_ads', sa.Integer(), server_default='0', nullable=False),
        sa.Column('domains_version', sa.String(length=16), nullable=True),
        sa.CheckConstraint("status IN ('ok', 'error')", name='ck_site_traffic_state_status'),
        sa.CheckConstraint("(status = 'ok') = (error IS NULL)", name='ck_site_traffic_state_error'),
        sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('client_id'),
    )


def downgrade() -> None:
    op.drop_table('site_traffic_state')
    op.drop_table('site_traffic_day')
