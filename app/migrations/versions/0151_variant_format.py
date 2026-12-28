"""Формат поста для соцсети: по нему сравнивается отклик (Issue #1131, docs/SOCIAL-POSTS.md).

Только добавляющая: колонка без значения, прежний код ее не читает. Откат теряет форматы вышедших постов.

Revision ID: 0151
Revises: 0150
Create Date: 2026-12-28
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0151'
down_revision: Union[str, Sequence[str], None] = '0150'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('article_variant', sa.Column('format', sa.String(length=16), nullable=True))


def downgrade() -> None:
    op.drop_column('article_variant', 'format')
