"""Правка вышедших страниц через репозиторий сайта: разрешение и правки (Issue #1359, docs/PAGE-EDIT.md).

Только добавляющая: две новые таблицы. Прежний код их не знает. Откат удаляет таблицы: на сайте клиента ничего не
меняется, но вернуть прежний заголовок кнопкой после этого нельзя.

Revision ID: 0113
Revises: 0112
Create Date: 2026-12-22
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0113'
down_revision: Union[str, Sequence[str], None] = '0112'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

def _json():
    return sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql')


def upgrade() -> None:
    op.create_table(
        'page_edit_setting',
        sa.Column('site_id', sa.Uuid(), primary_key=True),
        sa.Column('client_id', sa.Uuid(), sa.ForeignKey('client.id', ondelete='CASCADE'), nullable=False),
        sa.Column('enabled', sa.Boolean(), nullable=False, server_default=sa.text('false')),
        sa.Column('version', sa.String(32), nullable=True),
        sa.Column('changed_by', sa.Uuid(), sa.ForeignKey('app_user.id', ondelete='SET NULL'), nullable=True),
        sa.Column('changed_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['site_id', 'client_id'], ['site.id', 'site.client_id'], ondelete='CASCADE',
                                name='fk_page_edit_setting_site'),
    )
    op.create_table(
        'page_edit',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('client_id', sa.Uuid(), sa.ForeignKey('client.id', ondelete='CASCADE'), nullable=False),
        sa.Column('site_id', sa.Uuid(), nullable=False),
        sa.Column('kind', sa.String(10), nullable=False),
        sa.Column('rollback_of', sa.Uuid(), sa.ForeignKey('page_edit.id', ondelete='CASCADE'), nullable=True),
        sa.Column('url', sa.String(500), nullable=False),
        sa.Column('slug', sa.String(150), nullable=False),
        sa.Column('repo', sa.String(141), nullable=False),
        sa.Column('path', sa.String(600), nullable=False),
        sa.Column('before_title', sa.Text(), nullable=False),
        sa.Column('after_title', sa.Text(), nullable=False),
        sa.Column('before_description', sa.Text(), nullable=True),
        sa.Column('after_description', sa.Text(), nullable=True),
        sa.Column('before_tokens', _json(), nullable=False),
        sa.Column('after_tokens', _json(), nullable=False),
        sa.Column('before_blob', sa.String(40), nullable=False),
        sa.Column('after_blob', sa.String(40), nullable=False),
        sa.Column('preview_sha', sa.String(64), nullable=False),
        sa.Column('mark', sa.String(32), nullable=False),
        sa.Column('pr_number', sa.Integer(), nullable=True),
        sa.Column('status', sa.String(16), nullable=False),
        sa.Column('error', sa.String(40), nullable=True),
        sa.Column('tries', sa.SmallInteger(), nullable=False, server_default='0'),
        sa.Column('proposed_by', sa.Uuid(), sa.ForeignKey('app_user.id', ondelete='SET NULL'), nullable=True),
        sa.Column('approved_by', sa.Uuid(), sa.ForeignKey('app_user.id', ondelete='SET NULL'), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('approved_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('merged_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('verified_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('checked_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('next_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('lease_until', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['site_id', 'client_id'], ['site.id', 'site.client_id'], ondelete='CASCADE',
                                name='fk_page_edit_site'),
        sa.CheckConstraint("status IN ('proposed', 'opening', 'open', 'merged', 'verified', 'diverged', 'closed', "
                           "'failed', 'stale', 'rejected', 'expired', 'rolled_back', 'replaced')",
                           name='ck_page_edit_status'),
        sa.CheckConstraint("kind IN ('edit', 'rollback')", name='ck_page_edit_kind'),
        sa.CheckConstraint("(kind = 'rollback') = (rollback_of IS NOT NULL)", name='ck_page_edit_rollback'),
    )
    op.create_index('ux_page_edit_active', 'page_edit', ['site_id', 'path'], unique=True,
                    postgresql_where=sa.text("status IN ('proposed', 'opening', 'open')"))
    op.create_index('ix_page_edit_site_created', 'page_edit', ['site_id', 'created_at'])
    op.create_index('ix_page_edit_next', 'page_edit', ['next_at'], postgresql_where=sa.text('next_at IS NOT NULL'))


def downgrade() -> None:
    op.drop_table('page_edit')
    op.drop_table('page_edit_setting')
