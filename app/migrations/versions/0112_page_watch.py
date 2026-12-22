"""Проверка страниц сайта в поиске и решения по слабым страницам (решение 1344).

Только добавляющая: четыре новые таблицы. Прежний код их не знает и не трогает. Откат удаляет таблицы: состояния
соберутся заново после повторного включения, решения людей по страницам и запрет новых статей пропадут.

Revision ID: 0112
Revises: 0111
Create Date: 2026-12-22
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0112'
down_revision: Union[str, Sequence[str], None] = '0111'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'page_watch',
        sa.Column('client_id', sa.Uuid(), nullable=False),
        sa.Column('enabled', sa.Boolean(), server_default='false', nullable=False),
        sa.Column('hold_new', sa.Boolean(), server_default='false', nullable=False),
        sa.Column('min_share', sa.SmallInteger(), server_default='60', nullable=False),
        sa.Column('subject', sa.String(length=300), nullable=True),
        sa.Column('run_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('run_status', sa.String(length=8), nullable=True),
        sa.Column('run_error', sa.String(length=32), nullable=True),
        sa.Column('total', sa.Integer(), nullable=True),
        sa.Column('checked', sa.Integer(), nullable=True),
        sa.Column('indexed', sa.Integer(), nullable=True),
        sa.Column('gate_state', sa.String(length=8), nullable=True),
        sa.Column('gate_reason', sa.String(length=16), nullable=True),
        sa.Column('gate_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('released_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('numbers_from', sa.Date(), nullable=True),
        sa.Column('numbers_to', sa.Date(), nullable=True),
        sa.Column('numbers_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('updated_by', sa.Uuid(), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint('min_share BETWEEN 1 AND 100', name='ck_page_watch_share'),
        sa.CheckConstraint("run_status IS NULL OR run_status IN ('ok', 'partial', 'error')", name='ck_page_watch_run'),
        sa.CheckConstraint("gate_state IS NULL OR gate_state IN ('open', 'closed')", name='ck_page_watch_gate'),
        sa.CheckConstraint('gate_state IS NULL OR gate_at IS NOT NULL', name='ck_page_watch_gate_at'),
        sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['updated_by'], ['app_user.id'], name='fk_page_watch_updated_by', ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('client_id'),
    )
    op.create_table(
        'page_watch_page',
        sa.Column('client_id', sa.Uuid(), nullable=False),
        sa.Column('url', sa.String(length=1000), nullable=False),
        sa.Column('bucket', sa.String(length=24), nullable=True),
        sa.Column('coverage', sa.String(length=160), nullable=True),
        sa.Column('canonical', sa.String(length=2048), nullable=True),
        sa.Column('last_crawl', sa.String(length=40), nullable=True),
        sa.Column('inspected_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('tried_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('impressions', sa.Integer(), nullable=True),
        sa.Column('clicks', sa.Integer(), nullable=True),
        sa.Column('position', sa.Float(), nullable=True),
        sa.Column('prev_impressions', sa.Integer(), nullable=True),
        sa.Column('prev_clicks', sa.Integer(), nullable=True),
        sa.Column('yandex_in_search', sa.Boolean(), nullable=True),
        sa.Column('yandex_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint('bucket IS NULL OR inspected_at IS NOT NULL', name='ck_page_watch_page_bucket'),
        sa.CheckConstraint('yandex_in_search IS NULL OR yandex_at IS NOT NULL', name='ck_page_watch_page_yandex'),
        sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('client_id', 'url'),
    )
    op.create_table(
        'page_watch_day',
        sa.Column('client_id', sa.Uuid(), nullable=False),
        sa.Column('day', sa.Date(), nullable=False),
        sa.Column('total', sa.Integer(), nullable=False),
        sa.Column('checked', sa.Integer(), nullable=False),
        sa.Column('indexed', sa.Integer(), nullable=False),
        sa.Column('yandex_in_search', sa.Integer(), nullable=True),
        sa.Column('buckets', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('client_id', 'day'),
    )
    op.create_table(
        'page_task',
        sa.Column('client_id', sa.Uuid(), nullable=False),
        sa.Column('url', sa.String(length=1000), nullable=False),
        sa.Column('kind', sa.String(length=8), nullable=False),
        sa.Column('status', sa.String(length=12), nullable=False),
        sa.Column('target_url', sa.String(length=1000), nullable=True),
        sa.Column('base_visits', sa.Integer(), nullable=True),
        sa.Column('base_to', sa.Date(), nullable=True),
        sa.Column('decided_by', sa.Uuid(), nullable=True),
        sa.Column('decided_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("kind IN ('fix', 'title', 'merge', 'rework', 'links')", name='ck_page_task_kind'),
        sa.CheckConstraint("status IN ('in_work', 'done', 'dismissed')", name='ck_page_task_status'),
        sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['decided_by'], ['app_user.id'], name='fk_page_task_decided_by', ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('client_id', 'url', 'kind'),
    )


def downgrade() -> None:
    for name in ('page_task', 'page_watch_day', 'page_watch_page', 'page_watch'):
        op.drop_table(name)
