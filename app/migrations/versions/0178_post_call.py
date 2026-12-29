"""Призыв клиента в конце поста соцсети (Issue #1131, publishing/post_calls.py).

Только добавляющая: новая пустая таблица и пустой столбец publication.call_text (с каким призывом пост ушел); прежний
код о них не знает. Строка без article_id это призыв для всех постов сети. Откат удаляет их: посты снова без призывов.

Revision ID: 0178
Revises: 0173
Create Date: 2026-12-29
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0178'
down_revision: Union[str, Sequence[str], None] = '0173'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'post_call',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('client_id', sa.Uuid(), nullable=False),
        sa.Column('article_id', sa.Uuid(), nullable=True),
        sa.Column('channel', sa.String(length=8), nullable=False),
        sa.Column('text', sa.Text(), nullable=False),
        sa.Column('updated_by', sa.Uuid(), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("channel IN ('tg', 'vk', 'threads')", name='ck_post_call_channel'),
        sa.CheckConstraint("char_length(text) <= 200 AND (article_id IS NOT NULL OR text <> '')",
                           name='ck_post_call_text'),
        sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['article_id', 'client_id'], ['article.id', 'article.client_id'], ondelete='CASCADE',
                                name='fk_post_call_article'),
        sa.ForeignKeyConstraint(['updated_by'], ['app_user.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('client_id', 'channel', 'article_id', name='uq_post_call_post'),
    )
    op.create_index('uq_post_call_common', 'post_call', ['client_id', 'channel'], unique=True,
                    postgresql_where=sa.text('article_id IS NULL'))
    op.add_column('publication', sa.Column('call_text', sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column('publication', 'call_text')
    op.drop_index('uq_post_call_common', table_name='post_call')
    op.drop_table('post_call')
