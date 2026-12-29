"""Лента для Дзена файлом в репозитории сайта клиента (Issue #1938): разрешение владельца и состояние файла.

Только добавляющая: новая таблица, прежний код о ней не знает. Откат удаляет ее: файлы в репозиториях остаются,
разрешение владелец дает заново.

Revision ID: 0195
Revises: 0191
Create Date: 2026-12-29
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0195'
down_revision: Union[str, Sequence[str], None] = '0191'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'dzen_repo_feed',
        sa.Column('client_id', sa.Uuid(), sa.ForeignKey('client.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('host', sa.String(255), nullable=False),
        sa.Column('repo', sa.String(255), nullable=False),
        sa.Column('path', sa.String(400), nullable=False),
        sa.Column('consent_version', sa.String(32), nullable=True),
        sa.Column('consent_by', sa.Uuid(), sa.ForeignKey('app_user.id', ondelete='SET NULL'), nullable=True),
        sa.Column('consent_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('status', sa.String(16), nullable=False),
        sa.Column('reason', sa.String(32), nullable=True),
        sa.Column('mark', sa.String(64), nullable=True),
        sa.Column('pr_number', sa.Integer(), nullable=True),
        sa.Column('next_blob', sa.String(40), nullable=True),
        sa.Column('base_blob', sa.String(40), nullable=True),
        sa.Column('merged_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('seen_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('live_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('told_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('next_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('on', 'open', 'stopped', 'off')", name='ck_dzen_repo_feed_status'),
        sa.CheckConstraint("status = 'off' OR (consent_version IS NOT NULL AND consent_at IS NOT NULL)",
                           name='ck_dzen_repo_feed_consent'),
        sa.CheckConstraint("status <> 'open' OR (mark IS NOT NULL AND next_blob IS NOT NULL)",
                           name='ck_dzen_repo_feed_open'),
    )


def downgrade() -> None:
    op.drop_table('dzen_repo_feed')
