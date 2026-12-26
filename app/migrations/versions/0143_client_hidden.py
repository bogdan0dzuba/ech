"""Проект, скрытый от остальных администраторов (Issue #1671).

Только добавляющая: колонка с false, прежний код ее не читает. Откат теряет отметки, скрытое снова видно команде.

Revision ID: 0143
Revises: 0142
Create Date: 2026-12-26
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0143'
down_revision: Union[str, Sequence[str], None] = '0142'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('client', sa.Column('hidden', sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    op.drop_column('client', 'hidden')
