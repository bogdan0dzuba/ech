"""Бот уведомлений: тема группы (message_thread_id) у привязанного чата.

Только расширяющая: одна новая необязательная колонка. Старый код ее не читает; при откате релиза повторная привязка
старым кодом тему не сбрасывает (до выката нового кода темы старой привязки сохраняются).

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-09
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0013'
down_revision: Union[str, Sequence[str], None] = '0012'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('notify_chat', sa.Column('tg_thread_id', sa.BigInteger(), nullable=True))


def downgrade() -> None:
    op.drop_column('notify_chat', 'tg_thread_id')
