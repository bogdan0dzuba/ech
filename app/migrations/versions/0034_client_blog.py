"""Блог клиента на поддомене: настройки и подтверждение владения доменом (Issue #323, решение 87).

Только расширяющая: одна новая таблица client_blog, существующие таблицы и код не затрагиваются. Подтвержденное имя
уникально (частичный индекс), неподтвержденные заявки на одно имя разрешены. Номер миграции и родитель назначаются
при слиянии по очереди Issue 181. Откат удаляет таблицу вместе с настройками блогов: после появления данных
откатывать только код. Выкат после копии базы вне сервера (Issue #18).

Revision ID: 0034
Revises: 0033
Create Date: 2026-12-14
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0034'
down_revision: Union[str, Sequence[str], None] = '0033'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'client_blog',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('client_id', sa.Uuid(), sa.ForeignKey('client.id', ondelete='CASCADE'), nullable=False),
        sa.Column('host', sa.String(253), nullable=False),
        sa.Column('enabled', sa.Boolean(), nullable=False, server_default=sa.text('true')),
        sa.Column('description', sa.String(160), nullable=False, server_default=''),
        sa.Column('metrika_id', sa.BigInteger(), nullable=True),
        sa.Column('indexable', sa.Boolean(), nullable=False, server_default=sa.text('true')),
        sa.Column('verify_token', sa.String(32), nullable=False),
        sa.Column('verified_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('dns_status', sa.String(8), nullable=True),
        sa.Column('dns_problems', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'),
                  nullable=True),
        sa.Column('dns_checked_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint('client_id', name='uq_client_blog_client'),
        sa.CheckConstraint('host = lower(host)', name='ck_client_blog_host_lower'),
        sa.CheckConstraint("dns_status IS NULL OR dns_status IN ('ok', 'problem')", name='ck_client_blog_dns_status'),
    )
    op.create_index('ux_client_blog_verified_host', 'client_blog', ['host'], unique=True,
                    postgresql_where=sa.text('verified_at IS NOT NULL'))
    op.create_index('ix_client_blog_host', 'client_blog', ['host'])


def downgrade() -> None:
    op.drop_index('ix_client_blog_host', table_name='client_blog')
    op.drop_index('ux_client_blog_verified_host', table_name='client_blog')
    op.drop_table('client_blog')
