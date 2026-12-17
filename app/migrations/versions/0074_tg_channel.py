"""Канал Telegram клиента: бот клиента и канал (Issue #109, docs/TELEGRAM.md, раздел «Канал клиента»).

Только расширяющая: новая таблица tg_channel (токен бота клиента только зашифрованным, числовой id канала). Прежний код
таблицу не читает и не пишет. Откат удаляет таблицу: клиентам придется подключить канал заново.

Номер 0074 предварительный: перед слиянием `down_revision` ставится на голову main, номер берется следующий свободный
(docs/COORDINATION.md, раздел 6); голова должна быть ровно одна.

Revision ID: 0074
Revises: 0072
Create Date: 2026-12-17
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0074'
down_revision: Union[str, Sequence[str], None] = '0072'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

REASONS = ("token_invalid", "channel_not_found", "not_channel", "bot_not_admin", "no_post_right", "network",
           "unexpected", "client", "bot_removed", "channel_released")


def upgrade() -> None:
    op.create_table(
        'tg_channel',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('client_id', sa.Uuid(), nullable=False),
        sa.Column('token_enc', sa.LargeBinary(), nullable=True),
        sa.Column('token_last4', sa.String(length=4), nullable=True),
        sa.Column('bot_username', sa.String(length=64), nullable=True),
        sa.Column('chat_id', sa.String(length=24), nullable=True),
        sa.Column('chat_username', sa.String(length=64), nullable=True),
        sa.Column('chat_title', sa.String(length=256), nullable=True),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('reason', sa.String(length=32), nullable=True),
        sa.Column('created_by', sa.Uuid(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('checked_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_check_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('revoked_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("status IN ('active', 'needs_action', 'revoked')", name='ck_tg_channel_status'),
        sa.CheckConstraint(
            "(status = 'revoked' AND token_enc IS NULL AND token_last4 IS NULL AND chat_id IS NULL) OR "
            "(status <> 'revoked' AND token_enc IS NOT NULL AND token_last4 IS NOT NULL AND chat_id IS NOT NULL)",
            name='ck_tg_channel_secret'),
        sa.CheckConstraint("reason IS NULL OR reason IN (%s)" % ", ".join("'%s'" % r for r in REASONS),
                           name='ck_tg_channel_reason'),
        sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['created_by'], ['app_user.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('client_id', name='uq_tg_channel_client'),
    )
    op.create_index('ux_tg_channel_chat', 'tg_channel', ['chat_id'], unique=True,
                    postgresql_where=sa.text('chat_id IS NOT NULL'))


def downgrade() -> None:
    op.drop_table('tg_channel')
