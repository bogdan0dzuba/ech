"""Клиент переделывает текст статьи (Issue #1131, publishing/rewrite_site.py).

Только добавляющая: пустой столбец article.source_sha256, хеш файла из репозитория, из которого клиент переделал текст.
Прежний код о нем не знает: после отката следующий импорт вернет такой статье текст из репозитория и снимет согласие.

Revision ID: 0181
Revises: 0180
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0181'
down_revision: Union[str, Sequence[str], None] = '0180'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('article', sa.Column('source_sha256', sa.String(length=64), nullable=True))


def downgrade() -> None:
    op.drop_column('article', 'source_sha256')
