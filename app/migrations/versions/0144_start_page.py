"""Стартовая страница сотрудника (Issue #1671).

Только добавляющая: колонка без значения, прежний код ее не читает. Откат теряет выбор, страница снова открывается по правам.

Revision ID: 0144
Revises: 0143
Create Date: 2026-12-26
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0144'
down_revision: Union[str, Sequence[str], None] = '0143'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('app_user', sa.Column('start_page', sa.String(32), nullable=True))


def downgrade() -> None:
    op.drop_column('app_user', 'start_page')
