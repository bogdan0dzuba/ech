"""Номер попытки подключения WordPress и GitHub (Issue #1206).

Только добавляющая: три столбца с нулем по умолчанию в wp_credential и repo_access. Прежний код их не знает и не пишет.
Откат удаляет столбцы, доступы остаются.

Revision ID: 0117
Revises: 0116
Create Date: 2026-12-23
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0117'
down_revision: Union[str, Sequence[str], None] = '0116'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLES = ('wp_credential', 'repo_access')
COLUMNS = ('attempt_seq', 'changed_seq', 'checked_seq')


def upgrade() -> None:
    for table in TABLES:
        for name in COLUMNS:
            op.add_column(table, sa.Column(name, sa.Integer(), nullable=False, server_default=sa.text('0')))


def downgrade() -> None:
    for table in TABLES:
        for name in COLUMNS:
            op.drop_column(table, name)
