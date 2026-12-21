"""Сообщество ВКонтакте клиента для анонсов (Issue #1131): зашифрованный ключ сообщества.

Расширяющая: новая таблица, прежний код ее не читает. Откат: таблица удаляется, владелец подключает сообщество заново.

Revision ID: 0107
Revises: 0106
Create Date: 2026-12-22
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0107'
down_revision: Union[str, Sequence[str], None] = '0106'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'vk_channel',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('client_id', sa.Uuid(), nullable=False),
        sa.Column('token_enc', sa.LargeBinary(), nullable=True),
        sa.Column('group_id', sa.BigInteger(), nullable=True),
        sa.Column('group_name', sa.String(length=256), nullable=True),
        sa.Column('screen_name', sa.String(length=64), nullable=True),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('reason', sa.String(length=32), nullable=True),
        sa.Column('created_by', sa.Uuid(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('checked_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_check_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('revoked_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("status IN ('active', 'needs_action', 'revoked')", name='ck_vk_channel_status'),
        sa.CheckConstraint("(status = 'revoked') = (group_id IS NULL) AND (status = 'revoked') = (token_enc IS NULL)",
                           name='ck_vk_channel_access'),
        sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['created_by'], ['app_user.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('client_id', name='uq_vk_channel_client'),
    )
    op.create_index('ux_vk_channel_group', 'vk_channel', ['group_id'], unique=True,
                    postgresql_where=sa.text('group_id IS NOT NULL'))


def downgrade() -> None:
    op.drop_table('vk_channel')
