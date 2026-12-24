"""Улучшение вышедших страниц без человека (Issue #1605): таблица page_improve и признак auto у правок страниц.

Только добавляющая: прежний код таблицу не знает, а колонка заполняется значением по умолчанию.
Откат удаляет историю улучшений; сами правки, их запросы и возврат остаются в page_edit.

Revision ID: 0130
Revises: 0129
Create Date: 2026-12-24
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0130'
down_revision: Union[str, Sequence[str], None] = '0129'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('page_edit', sa.Column('auto', sa.Boolean(), server_default='false', nullable=False))
    op.create_table(
        'page_improve',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('client_id', sa.Uuid(), sa.ForeignKey('client.id', ondelete='CASCADE'), nullable=False),
        sa.Column('site_id', sa.Uuid(), nullable=False),
        sa.Column('url', sa.String(500), nullable=False),
        sa.Column('status', sa.String(16), nullable=False),
        sa.Column('reason', sa.String(40), nullable=True),
        sa.Column('file_sha', sa.String(40), nullable=False),
        sa.Column('before_title', sa.Text(), nullable=False),
        sa.Column('before_description', sa.Text(), nullable=True),
        sa.Column('with_description', sa.Boolean(), nullable=False),
        sa.Column('page_text', sa.Text(), nullable=True),
        sa.Column('title', sa.Text(), nullable=True),
        sa.Column('description', sa.Text(), nullable=True),
        sa.Column('base', postgresql.JSONB(), nullable=True),
        sa.Column('after', postgresql.JSONB(), nullable=True),
        sa.Column('result', sa.String(8), nullable=True),
        sa.Column('edit_id', sa.Uuid(), sa.ForeignKey('page_edit.id', ondelete='SET NULL'), nullable=True),
        sa.Column('back_id', sa.Uuid(), sa.ForeignKey('page_edit.id', ondelete='SET NULL'), nullable=True),
        sa.Column('asked_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('ready_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('applied_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('ended_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('next_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['site_id', 'client_id'], ['site.id', 'site.client_id'], ondelete='CASCADE',
                                name='fk_page_improve_site'),
        sa.CheckConstraint("status IN ('asked', 'ready', 'applying', 'watching', 'returning', 'done', 'stopped')",
                           name='ck_page_improve_status'),
        sa.CheckConstraint("result IS NULL OR result IN ('better', 'worse', 'same', 'unknown')",
                           name='ck_page_improve_result'),
        sa.CheckConstraint("status NOT IN ('ready', 'applying', 'watching', 'returning', 'done') OR title IS NOT NULL",
                           name='ck_page_improve_title'),
    )
    op.create_index('ux_page_improve_active', 'page_improve', ['site_id', 'url'], unique=True,
                    postgresql_where=sa.text("status NOT IN ('done', 'stopped')"))
    op.create_index('ix_page_improve_site', 'page_improve', ['site_id', 'asked_at'])


def downgrade() -> None:
    op.drop_table('page_improve')
    op.drop_column('page_edit', 'auto')
