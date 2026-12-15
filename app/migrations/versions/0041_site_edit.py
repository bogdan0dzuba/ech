"""Безопасная правка сайта клиента: разрешение, правки и журнал (Issue #365, решение 109).

Только расширяющая: три новые таблицы (site_edit_setting, site_edit, site_edit_event) и составной уникальный ключ
site(id, client_id), на который они ссылаются (данные привязаны к сайту и клиенту вместе, как в 0035). Существующий
код и данные не затрагиваются. Откат удаляет три таблицы вместе с историей правок: на сайте клиента при этом ничего не
меняется, но откат правки кнопкой после этого невозможен, поэтому откатывать схему можно только после ручной проверки.
Номер миграции и родитель назначаются при слиянии по очереди Issue 181.

Revision ID: 0041
Revises: 0040
Create Date: 2026-12-15
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0041'
down_revision: Union[str, Sequence[str], None] = '0040'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

STATUSES = ("proposed", "applying", "verified", "failed", "unknown", "stale", "rolling_back", "rolled_back",
            "rejected", "expired")


def _json():
    return sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql')


def upgrade() -> None:
    op.create_unique_constraint('uq_site_id_client', 'site', ['id', 'client_id'])
    op.create_table(
        'site_edit_setting',
        sa.Column('site_id', sa.Uuid(), primary_key=True),
        sa.Column('client_id', sa.Uuid(), sa.ForeignKey('client.id', ondelete='CASCADE'), nullable=False),
        sa.Column('enabled', sa.Boolean(), nullable=False, server_default=sa.text('false')),
        sa.Column('changed_by', sa.Uuid(), sa.ForeignKey('app_user.id', ondelete='SET NULL'), nullable=True),
        sa.Column('changed_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['site_id', 'client_id'], ['site.id', 'site.client_id'], ondelete='CASCADE',
                                name='fk_site_edit_setting_site'),
    )
    op.create_table(
        'site_edit',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('client_id', sa.Uuid(), sa.ForeignKey('client.id', ondelete='CASCADE'), nullable=False),
        sa.Column('site_id', sa.Uuid(), nullable=False),
        sa.Column('publication_id', sa.Uuid(), sa.ForeignKey('publication.id'), nullable=False),
        sa.Column('post_id', sa.BigInteger(), nullable=False),
        sa.Column('post_url', sa.String(1000), nullable=False),
        sa.Column('field', sa.String(12), nullable=False),
        sa.Column('before_value', sa.Text(), nullable=False),
        sa.Column('after_value', sa.Text(), nullable=False),
        sa.Column('before_modified', sa.String(40), nullable=False),
        sa.Column('before_sha', sa.String(64), nullable=False),
        sa.Column('snapshot', _json(), nullable=True),
        sa.Column('basis', sa.String(40), nullable=False, server_default='manual'),
        sa.Column('status', sa.String(16), nullable=False, server_default='proposed'),
        sa.Column('phase', sa.String(10), nullable=True),
        sa.Column('error', sa.String(40), nullable=True),
        sa.Column('proposed_by', sa.Uuid(), sa.ForeignKey('app_user.id', ondelete='SET NULL'), nullable=True),
        sa.Column('approved_by', sa.Uuid(), sa.ForeignKey('app_user.id', ondelete='SET NULL'), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('approved_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('applying_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('verified_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('rolled_back_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['site_id', 'client_id'], ['site.id', 'site.client_id'], ondelete='CASCADE',
                                name='fk_site_edit_site'),
        sa.CheckConstraint("status IN %s" % (STATUSES,), name='ck_site_edit_status'),
        sa.CheckConstraint("field IN ('title', 'excerpt')", name='ck_site_edit_field'),
        sa.CheckConstraint("phase IS NULL OR phase IN ('apply', 'rollback')", name='ck_site_edit_phase'),
    )
    op.create_index('ux_site_edit_active', 'site_edit', ['site_id'], unique=True,
                    postgresql_where=sa.text("status IN ('applying', 'rolling_back')"))
    op.create_index('ux_site_edit_open', 'site_edit', ['site_id', 'publication_id', 'field'], unique=True,
                    postgresql_where=sa.text("status = 'proposed'"))
    op.create_index('ix_site_edit_site_created', 'site_edit', ['site_id', 'created_at'])
    op.create_table(
        'site_edit_event',
        sa.Column('id', sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column('client_id', sa.Uuid(), sa.ForeignKey('client.id', ondelete='CASCADE'), nullable=False),
        sa.Column('site_id', sa.Uuid(), nullable=False),
        sa.Column('edit_id', sa.Uuid(), sa.ForeignKey('site_edit.id', ondelete='CASCADE'), nullable=True),
        sa.Column('at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('actor_role', sa.String(8), nullable=False),
        sa.Column('actor_user_id', sa.Uuid(), sa.ForeignKey('app_user.id', ondelete='SET NULL'), nullable=True),
        sa.Column('action', sa.String(32), nullable=False),
        sa.Column('outcome', sa.String(16), nullable=False),
        sa.Column('detail', _json(), nullable=False),
        sa.ForeignKeyConstraint(['site_id', 'client_id'], ['site.id', 'site.client_id'], ondelete='CASCADE',
                                name='fk_site_edit_event_site'),
    )
    op.create_index('ix_site_edit_event_site', 'site_edit_event', ['site_id', 'id'])


def downgrade() -> None:
    op.drop_index('ix_site_edit_event_site', table_name='site_edit_event')
    op.drop_table('site_edit_event')
    op.drop_index('ix_site_edit_site_created', table_name='site_edit')
    op.drop_index('ux_site_edit_open', table_name='site_edit')
    op.drop_index('ux_site_edit_active', table_name='site_edit')
    op.drop_table('site_edit')
    op.drop_table('site_edit_setting')
    op.drop_constraint('uq_site_id_client', 'site', type_='unique')
