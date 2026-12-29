"""Промпт картинки публикации и стиль по умолчанию у площадки (Issue #1954, publishing/pictures.py).

Только добавляющая: новая пустая таблица и два признака у шаблона, у всех «нет». Прежний код их не знает и рисует
картинку по просьбе из поля, как раньше.

Revision ID: 0187
Revises: 0189
Create Date: 2026-12-29
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0187'
down_revision: Union[str, Sequence[str], None] = '0189'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('picture_template', sa.Column(
        'for_site', sa.Boolean(), server_default=sa.text('false'), nullable=False))
    op.add_column('picture_template', sa.Column(
        'for_tg', sa.Boolean(), server_default=sa.text('false'), nullable=False))
    op.create_table(
        'picture_prompt',
        sa.Column('article_id', sa.Uuid(), nullable=False),
        sa.Column('channel', sa.String(length=8), nullable=False),
        sa.Column('client_id', sa.Uuid(), nullable=False),
        sa.Column('style', sa.Text(), nullable=False),
        sa.Column('scene', sa.Text(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("channel IN ('site', 'tg')", name='ck_picture_prompt_channel'),
        sa.CheckConstraint("style <> '' AND char_length(style) <= 800 AND char_length(scene) <= 800",
                           name='ck_picture_prompt_text'),
        sa.ForeignKeyConstraint(['article_id', 'client_id'], ['article.id', 'article.client_id'], ondelete='CASCADE',
                                name='fk_picture_prompt_article'),
        sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('article_id', 'channel'),
    )
    op.create_index('ix_picture_prompt_client', 'picture_prompt', ['client_id'])


def downgrade() -> None:
    op.drop_table('picture_prompt')
    op.drop_column('picture_template', 'for_tg')
    op.drop_column('picture_template', 'for_site')
