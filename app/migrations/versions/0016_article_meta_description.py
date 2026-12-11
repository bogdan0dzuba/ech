"""Описание статьи для поиска (meta description) из front matter, Issue #198.

Только расширяющая: одна колонка с пустым значением по умолчанию. Пусто = «нет данных» в карточке кабинета.
Описание входит в файл статьи, а content_sha256 считается по файлу целиком, поэтому правка описания уже сбрасывает
согласование (раздел 6 CONTENT-QUALITY.md).

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-11
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0016'
down_revision: Union[str, Sequence[str], None] = '0015'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('article', sa.Column('meta_description', sa.String(length=300), server_default='', nullable=False))


def downgrade() -> None:
    op.drop_column('article', 'meta_description')
