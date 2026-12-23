"""Добавление сайта клиента в Search Console за него (Issues #343, #357).

Только добавляющая: одна новая таблица. Прежний код ее не знает. Откат удаляет ход незаконченных добавлений: сайты,
уже добавленные в Search Console, и код на сайтах остаются.

Revision ID: 0119
Revises: 0118
Create Date: 2026-12-23
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0119'
down_revision: Union[str, Sequence[str], None] = '0118'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'google_site',
        sa.Column('site_id', sa.Uuid(), primary_key=True),
        sa.Column('client_id', sa.Uuid(), sa.ForeignKey('client.id', ondelete='CASCADE'), nullable=False),
        sa.Column('host', sa.String(253), nullable=False),
        sa.Column('conn_version', sa.String(64), nullable=False),
        sa.Column('status', sa.String(8), nullable=False),
        sa.Column('started_by', sa.Uuid(), sa.ForeignKey('app_user.id', ondelete='SET NULL'), nullable=True),
        sa.Column('account_checked', sa.Boolean(), nullable=False, server_default=sa.text('false')),
        sa.Column('property_url', sa.String(300), nullable=True),
        sa.Column('url_seen', sa.Boolean(), nullable=False, server_default=sa.text('false')),
        sa.Column('tag', sa.String(100), nullable=True),
        sa.Column('need', sa.String(24), nullable=True),
        sa.Column('checks', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('next_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('deadline_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('lease_token', sa.Uuid(), nullable=True),
        sa.Column('lease_until', sa.DateTime(timezone=True), nullable=True),
        sa.Column('checked_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['site_id', 'client_id'], ['site.id', 'site.client_id'], ondelete='CASCADE',
                                name='fk_google_site_site'),
        sa.CheckConstraint("status IN ('active', 'done', 'expired')", name='ck_google_site_status'),
        sa.CheckConstraint("status <> 'active' OR (next_at IS NOT NULL AND deadline_at IS NOT NULL)",
                           name='ck_google_site_active'),
    )
    op.create_index('ix_google_site_due', 'google_site', ['next_at'], postgresql_where=sa.text("status = 'active'"))


def downgrade() -> None:
    op.drop_index('ix_google_site_due', table_name='google_site')
    op.drop_table('google_site')
