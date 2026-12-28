"""Какие соцсети есть у клиента, с его слов на странице подключения (Issue #1131).

Только добавляющая: колонка без значения, прежний код ее не читает. Откат теряет ответы, подключения остаются.

Revision ID: 0150
Revises: 0149
Create Date: 2026-12-28
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0150'
down_revision: Union[str, Sequence[str], None] = '0149'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('client', sa.Column('social_chosen', sa.String(length=32), nullable=True))


def downgrade() -> None:
    op.drop_column('client', 'social_chosen')
