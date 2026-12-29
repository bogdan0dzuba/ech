"""Отпечаток цен брифа, при которых принята статья (Issue #388, docs/ARCHITECTURE.md, «Публикатор»).

Только добавляющая: один пустой столбец article.price_sha. Пусто: цен в тексте статьи нет, в брифе их нет или статья
принята до этой миграции; такая статья от смены цен не останавливается, поэтому вышедшие и ждущие статьи миграция не
трогает. Прежний код столбца не знает. Откат удаляет столбец: статьи снова не зависят от цен, снятые остаются снятыми.

Revision ID: 0170
Revises: 0168
Create Date: 2026-12-29
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0170'
down_revision: Union[str, Sequence[str], None] = '0168'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('article', sa.Column('price_sha', sa.String(64), nullable=True))


def downgrade() -> None:
    op.drop_column('article', 'price_sha')
