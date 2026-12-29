"""Подключение Дзена по шагам: метатег сайта, подписчики и ответ Дзена о ленте (Issue #1928).

Только добавляющая: новая таблица, прежний код о ней не знает. Откат удаляет ее: клиент вставит метатег заново.

Revision ID: 0183
Revises: 0182
Create Date: 2026-12-29
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0183'
down_revision: Union[str, Sequence[str], None] = '0182'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'dzen_setup',
        sa.Column('client_id', sa.Uuid(), sa.ForeignKey('client.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('host', sa.String(255), nullable=False),
        sa.Column('tag_code', sa.String(200), nullable=True),
        sa.Column('tag_seen_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('site_confirmed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('subscribers', sa.Integer(), nullable=True),
        sa.Column('feed_status', sa.String(16), nullable=True),
        sa.Column('feed_status_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('updated_by', sa.Uuid(), sa.ForeignKey('app_user.id', ondelete='SET NULL'), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("feed_status IN ('sent', 'accepted', 'rejected')", name='ck_dzen_setup_feed_status'),
        sa.CheckConstraint('subscribers >= 0', name='ck_dzen_setup_subscribers'),
        sa.CheckConstraint('(feed_status IS NULL) = (feed_status_at IS NULL)', name='ck_dzen_setup_feed_status_at'),
    )


def downgrade() -> None:
    op.drop_table('dzen_setup')
