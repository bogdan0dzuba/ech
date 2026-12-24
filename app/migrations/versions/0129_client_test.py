"""Метка «тестовый проект» у клиента: списки команды отделяют тестовые сайты от клиентских.

Только добавляющая: колонка со значением по умолчанию, прежний код ее не читает. Откат теряет сами метки.

Revision ID: 0129
Revises: 0128
Create Date: 2026-12-24
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0129'
down_revision: Union[str, Sequence[str], None] = '0128'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('client', sa.Column('test', sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    op.drop_column('client', 'test')
