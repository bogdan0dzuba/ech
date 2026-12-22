"""Внутренние ссылки в тексте вышедших страниц: что и куда вставлено (Issue #1359, этап 2, docs/PAGE-EDIT.md).

Только добавляющая: одна пустая колонка. Прежний код ее не знает, но и строк с нею сам не создает. Откат удаляет
колонку: ссылки на сайтах остаются, убрать их кнопкой после этого нельзя.

Revision ID: 0114
Revises: 0113
Create Date: 2026-12-22
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0114'
down_revision: Union[str, Sequence[str], None] = '0113'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('page_edit', sa.Column(
        'links', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=True))


def downgrade() -> None:
    op.drop_column('page_edit', 'links')
