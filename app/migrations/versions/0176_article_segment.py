"""Отрасль покупателя у статьи (Issue #1391, docs/STRATEGY.md, раздел 5а).

Только добавляющая: пустой по умолчанию столбец article.segment. По нему страница отрасли попадает в рубрику «Отрасли»
WordPress, в раздел /otrasli/ блога на поддомене и в поле шапки файла у сайта на GitHub. Прежний код столбца не знает.
Откат удаляет столбец: вышедшие страницы остаются на месте, новые выходят обычными статьями.

Revision ID: 0176
Revises: 0175
Create Date: 2026-12-29
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0176'
down_revision: Union[str, Sequence[str], None] = '0175'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('article', sa.Column('segment', sa.String(60), nullable=False, server_default=''))


def downgrade() -> None:
    op.drop_column('article', 'segment')
