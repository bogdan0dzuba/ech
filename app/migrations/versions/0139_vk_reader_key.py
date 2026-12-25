"""Сервисный ключ ВКонтакте для чтения открытых сообществ: таблица vk_reader_key, одна строка.

Только добавляющая: прежний код таблицы не знает. Откат удаляет ключ.

Revision ID: 0139
Revises: 0138
Create Date: 2026-12-25
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0139'
down_revision: Union[str, Sequence[str], None] = '0138'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'vk_reader_key',
        sa.Column('id', sa.SmallInteger(), autoincrement=False, nullable=False),
        sa.Column('key_enc', sa.LargeBinary(), nullable=False),
        sa.Column('key_hint', sa.String(length=8), nullable=False),
        sa.Column('updated_by', sa.Uuid(), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint('id = 1', name='ck_vk_reader_key_single'),
        sa.ForeignKeyConstraint(['updated_by'], ['app_user.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
    )


def downgrade() -> None:
    op.drop_table('vk_reader_key')
