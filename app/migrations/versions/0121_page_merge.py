"""Объединение слабых страниц сайта: пачки, страницы и отдельное разрешение (Issue #1359, docs/PAGE-MERGE.md).

Только добавляющая: две новые таблицы и четыре пустых столбца в page_edit_setting. Прежний код их не знает. Откат
удаляет таблицы: на сайте клиента ничего не меняется, но вернуть убранную страницу кнопкой после этого нельзя.

Revision ID: 0121
Revises: 0120
Create Date: 2026-12-23
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0121'
down_revision: Union[str, Sequence[str], None] = '0120'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _json():
    return sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql')


def upgrade() -> None:
    op.add_column('page_edit_setting', sa.Column('merge_version', sa.String(32), nullable=True))
    op.add_column('page_edit_setting', sa.Column('merge_by', sa.Uuid(), nullable=True))
    op.create_foreign_key('page_edit_setting_merge_by_fkey', 'page_edit_setting', 'app_user', ['merge_by'], ['id'],
                          ondelete='SET NULL')
    op.add_column('page_edit_setting', sa.Column('merge_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('page_edit_setting', sa.Column('merge_resumed_at', sa.DateTime(timezone=True), nullable=True))
    op.create_table(
        'page_merge_batch',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('client_id', sa.Uuid(), sa.ForeignKey('client.id', ondelete='CASCADE'), nullable=False),
        sa.Column('site_id', sa.Uuid(), nullable=False),
        sa.Column('kind', sa.String(10), nullable=False),
        sa.Column('repo', sa.String(141), nullable=False),
        sa.Column('mark', sa.String(32), nullable=False),
        sa.Column('redirects', _json(), nullable=True),
        sa.Column('changes', _json(), nullable=True),
        sa.Column('pr_number', sa.Integer(), nullable=True),
        sa.Column('status', sa.String(16), nullable=False),
        sa.Column('error', sa.String(40), nullable=True),
        sa.Column('tries', sa.SmallInteger(), nullable=False, server_default='0'),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('merged_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('checked_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('next_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('lease_until', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['site_id', 'client_id'], ['site.id', 'site.client_id'], ondelete='CASCADE',
                                name='fk_page_merge_batch_site'),
        sa.CheckConstraint("status IN ('opening', 'open', 'merged', 'verified', 'stale', 'failed', 'closed', "
                           "'diverged')", name='ck_page_merge_batch_status'),
        sa.CheckConstraint("kind IN ('merge', 'rollback')", name='ck_page_merge_batch_kind'),
    )
    op.create_index('ux_page_merge_batch_active', 'page_merge_batch', ['site_id'], unique=True,
                    postgresql_where=sa.text("status IN ('opening', 'open')"))
    op.create_index('ix_page_merge_batch_next', 'page_merge_batch', ['next_at'],
                    postgresql_where=sa.text('next_at IS NOT NULL'))
    op.create_table(
        'page_merge_item',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('client_id', sa.Uuid(), sa.ForeignKey('client.id', ondelete='CASCADE'), nullable=False),
        sa.Column('site_id', sa.Uuid(), nullable=False),
        sa.Column('batch_id', sa.Uuid(), sa.ForeignKey('page_merge_batch.id', ondelete='SET NULL'), nullable=True),
        sa.Column('rollback_id', sa.Uuid(), sa.ForeignKey('page_merge_batch.id', ondelete='SET NULL'), nullable=True),
        sa.Column('url', sa.String(500), nullable=False),
        sa.Column('slug', sa.String(150), nullable=False),
        sa.Column('repo', sa.String(141), nullable=False),
        sa.Column('path', sa.String(600), nullable=False),
        sa.Column('blob', sa.String(40), nullable=False),
        sa.Column('title', sa.Text(), nullable=False),
        sa.Column('target_url', sa.String(500), nullable=True),
        sa.Column('target_title', sa.Text(), nullable=True),
        sa.Column('section', sa.Text(), nullable=True),
        sa.Column('placed', _json(), nullable=True),
        sa.Column('info', _json(), nullable=False),
        sa.Column('preview_sha', sa.String(64), nullable=False),
        sa.Column('status', sa.String(16), nullable=False),
        sa.Column('error', sa.String(40), nullable=True),
        sa.Column('tries', sa.SmallInteger(), nullable=False, server_default='0'),
        sa.Column('proposed_by', sa.Uuid(), sa.ForeignKey('app_user.id', ondelete='SET NULL'), nullable=True),
        sa.Column('approved_by', sa.Uuid(), sa.ForeignKey('app_user.id', ondelete='SET NULL'), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('approved_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('verified_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['site_id', 'client_id'], ['site.id', 'site.client_id'], ondelete='CASCADE',
                                name='fk_page_merge_item_site'),
        sa.CheckConstraint("status IN ('proposed', 'queued', 'moving', 'verified', 'returning', 'rolled_back', "
                           "'rejected', 'expired', 'stale', 'failed', 'closed')", name='ck_page_merge_item_status'),
    )
    op.create_index('ux_page_merge_item_active', 'page_merge_item', ['site_id', 'path'], unique=True,
                    postgresql_where=sa.text("status IN ('proposed', 'queued', 'moving', 'returning')"))
    op.create_index('ix_page_merge_item_site_status', 'page_merge_item', ['site_id', 'status'])


def downgrade() -> None:
    op.drop_table('page_merge_item')
    op.drop_table('page_merge_batch')
    op.drop_column('page_edit_setting', 'merge_resumed_at')
    op.drop_column('page_edit_setting', 'merge_at')
    op.drop_column('page_edit_setting', 'merge_by')
    op.drop_column('page_edit_setting', 'merge_version')
