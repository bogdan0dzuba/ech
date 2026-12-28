"""Адрес канала в Дзене, который назвал владелец проекта (Issue #1131).

Только добавляющая: колонка без значения, прежний код ее не читает. Откат теряет адреса.

Revision ID: 0149
Revises: 0148
Create Date: 2026-12-28
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0149'
down_revision: Union[str, Sequence[str], None] = '0148'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('client', sa.Column('dzen_url', sa.String(length=128), nullable=True))


def downgrade() -> None:
    op.drop_column('client', 'dzen_url')
