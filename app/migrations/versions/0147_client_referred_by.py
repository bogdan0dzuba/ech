"""Кто из сотрудников привел клиента (Issue #1671).

Только добавляющая: колонка без значения, прежний код ее не читает. Откат теряет отметки.

Revision ID: 0147
Revises: 0146
Create Date: 2026-12-27
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0147'
down_revision: Union[str, Sequence[str], None] = '0146'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('client', sa.Column('referred_by', sa.Uuid(), nullable=True))
    op.create_foreign_key('fk_client_referred_by', 'client', 'app_user', ['referred_by'], ['id'], ondelete='SET NULL')


def downgrade() -> None:
    op.drop_column('client', 'referred_by')
