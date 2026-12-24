"""Код привязки группы от кнопки «Подключить группу» у недельного отчета: одна необязательная колонка.

Только добавляющая: прежний код колонку не знает и погасит такой код как обычный (чат привяжется без отчета).
Откат удаляет колонку; уже подключенные группы и их согласие остаются.

Revision ID: 0127
Revises: 0126
Create Date: 2026-12-24
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0127'
down_revision: Union[str, Sequence[str], None] = '0126'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('notify_link_code', sa.Column('report', sa.Boolean(), nullable=True))


def downgrade() -> None:
    op.drop_column('notify_link_code', 'report')
