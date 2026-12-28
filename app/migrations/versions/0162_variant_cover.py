"""Обложка поста для соцсети: предмет и слова, картинку рисует сервер (Issue #1771, docs/SOCIAL-POSTS.md).

Только добавляющая: колонка без значения, прежний код ее не читает. Откат теряет обложки: посты уйдут без картинки.

Revision ID: 0162
Revises: 0154
Create Date: 2026-12-28
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0162'
down_revision: Union[str, Sequence[str], None] = '0154'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('article_variant', sa.Column('cover', sa.String(length=100), nullable=True))


def downgrade() -> None:
    op.drop_column('article_variant', 'cover')
