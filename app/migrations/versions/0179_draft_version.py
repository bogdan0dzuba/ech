"""Версии черновика поста по просьбе клиента (Issue #1131, publishing/rewrite.py).

Только добавляющая: новая пустая таблица и пустой столбец article_variant.edited_at («клиент менял текст»); прежний код
о них не знает. После отката кода пост, который клиент менял и не утвердил, прежний код отправит без него: перед откатом
проверить, есть ли такие (docs/decisions, решение этого PR).

Revision ID: 0179
Revises: 0178
Create Date: 2026-12-29
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0179'
down_revision: Union[str, Sequence[str], None] = '0178'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'draft_version',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('client_id', sa.Uuid(), nullable=False),
        sa.Column('article_id', sa.Uuid(), nullable=False),
        sa.Column('channel', sa.String(length=8), nullable=False),
        sa.Column('status', sa.String(length=8), nullable=False),
        sa.Column('ask', sa.Text(), nullable=False),
        sa.Column('body', sa.Text(), nullable=True),
        sa.Column('error', sa.String(length=32), nullable=True),
        sa.Column('model', sa.String(length=100), nullable=True),
        sa.Column('cost_kop', sa.Integer(), nullable=False),
        sa.Column('day', sa.Date(), nullable=False),
        sa.Column('created_by', sa.Uuid(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('original', 'working', 'done', 'failed')", name='ck_draft_version_status'),
        sa.CheckConstraint("(body IS NOT NULL) = (status IN ('original', 'done'))", name='ck_draft_version_body'),
        sa.CheckConstraint('cost_kop >= 0', name='ck_draft_version_cost'),
        sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['article_id', 'client_id'], ['article.id', 'article.client_id'], ondelete='CASCADE',
                                name='fk_draft_version_article'),
        sa.ForeignKeyConstraint(['created_by'], ['app_user.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_draft_version_post', 'draft_version', ['article_id', 'channel', 'created_at'])
    op.create_index('ix_draft_version_month', 'draft_version', ['client_id', 'day'])
    op.create_index('ix_draft_version_working', 'draft_version', ['created_at'],
                    postgresql_where=sa.text("status = 'working'"))
    op.add_column('article_variant', sa.Column('edited_at', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column('article_variant', 'edited_at')
    op.drop_index('ix_draft_version_working', table_name='draft_version')
    op.drop_index('ix_draft_version_month', table_name='draft_version')
    op.drop_index('ix_draft_version_post', table_name='draft_version')
    op.drop_table('draft_version')
