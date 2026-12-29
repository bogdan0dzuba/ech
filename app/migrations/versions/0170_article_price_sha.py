"""Отпечаток цен брифа, при которых принята статья (Issue #388, docs/ARCHITECTURE.md, «Публикатор»).

Только добавляющая: пустые столбцы article.price_sha и article_variant.price_sha (у поста канала свой отпечаток). Пусто:
цен в тексте нет, в брифе их нет или текст принят до этой миграции; такой текст от смены цен не останавливается,
поэтому вышедшие и ждущие статьи миграция не трогает. Прежний код столбцов не знает. Откат удаляет их: статьи снова не
зависят от цен, снятые остаются снятыми.

Revision ID: 0170
Revises: 0176
Create Date: 2026-12-29
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0170'
down_revision: Union[str, Sequence[str], None] = '0176'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('article', sa.Column('price_sha', sa.String(64), nullable=True))
    op.add_column('article_variant', sa.Column('price_sha', sa.String(64), nullable=True))


def downgrade() -> None:
    op.drop_column('article_variant', 'price_sha')
    op.drop_column('article', 'price_sha')
