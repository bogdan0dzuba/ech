"""Ведет ли главная страница сайта на блог клиента на поддомене (Issue #2076).

Только добавляющая: две пустые колонки, прежний код о них не знает, заполнит ближайшая суточная проверка страниц.
Номер 0200: 0199 занят открытым PR; перед слиянием down_revision ставится на голову main.
Откат миграции: колонки удаляются, проверка соберет их заново.

Revision ID: 0200
Revises: 0198
Create Date: 2026-12-30
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0200'
down_revision: Union[str, Sequence[str], None] = '0198'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('page_check', sa.Column('blog_host', sa.String(253), nullable=True))
    op.add_column('page_check', sa.Column('blog_linked', sa.Boolean(), nullable=True))


def downgrade() -> None:
    op.drop_column('page_check', 'blog_linked')
    op.drop_column('page_check', 'blog_host')
