"""Диагностика через бота в группе: куда прислать отчет.

Только добавляющая: два пустых столбца, прежний код их не знает и шлет в личный чат. Откат удаляет столбцы:
неотправленные отчеты придут в личный чат сотрудника.

Revision ID: 0138
Revises: 0137
Create Date: 2026-12-25
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0138'
down_revision: Union[str, Sequence[str], None] = '0137'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('staff_audit_send', sa.Column('tg_chat_id', sa.BigInteger(), nullable=True))
    op.add_column('staff_audit_send', sa.Column('tg_thread_id', sa.BigInteger(), nullable=True))


def downgrade() -> None:
    op.drop_column('staff_audit_send', 'tg_thread_id')
    op.drop_column('staff_audit_send', 'tg_chat_id')
