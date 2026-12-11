"""Комментарий клиента к статье при просьбе о правках или отклонении (Issue #94, кабинет: решение по статье).

Только расширяющая: одна новая необязательная колонка. Старый код ее не читает.

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-11
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0014'
down_revision: Union[str, Sequence[str], None] = '0013'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('article', sa.Column('client_comment', sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column('article', 'client_comment')
