"""Сводка клиенту таблицами (слова Кати 29.12.2026: уведомления бота в формате таблицы).

Только добавляющая: пустой столбец notify_message.rich, та же сводка оформленной разметкой. Прежний код столбца не знает
и шлет текст; строки, созданные до выката, уходят текстом. Откат удаляет столбец.

Revision ID: 0177
Revises: 0170
Create Date: 2026-12-29
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0177'
down_revision: Union[str, Sequence[str], None] = '0170'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('notify_message', sa.Column('rich', sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column('notify_message', 'rich')
