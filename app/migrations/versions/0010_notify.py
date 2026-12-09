"""Бот уведомлений в Telegram: коды привязки, чаты, очередь сводок, принятые update_id (решение 51).

Только расширяющая: четыре новые таблицы и расширение списка допустимых видов ключей platform_secret
(`telegram_notify`). Старый код пишет только `ai_gateway`, поэтому более широкая проверка ему не мешает.
На проде не применять до копии вне сервера и проверки восстановления (#18).

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-09
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0010'
down_revision: Union[str, Sequence[str], None] = '0009'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # destructive-ok: только расширение списка допустимых видов в ck_platform_secret_kind (telegram_notify);
    # существующие строки остаются допустимыми, старый код продолжает работать (docs/TELEGRAM-NOTIFY.md).
    op.drop_constraint('ck_platform_secret_kind', 'platform_secret', type_='check')
    op.create_check_constraint('ck_platform_secret_kind', 'platform_secret',
                               "kind IN ('ai_gateway', 'telegram_notify')")
    op.create_table('notify_chat',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('client_id', sa.Uuid(), nullable=False),
    sa.Column('tg_chat_id', sa.BigInteger(), nullable=False),
    sa.Column('chat_type', sa.String(length=16), nullable=False),
    sa.Column('title', sa.String(length=128), nullable=True),
    sa.Column('status', sa.String(length=16), server_default='active', nullable=False),
    sa.Column('status_reason', sa.String(length=32), nullable=True),
    sa.Column('frequency', sa.String(length=16), server_default='daily1', nullable=False),
    sa.Column('kinds', postgresql.ARRAY(sa.String(length=16)), server_default='{}', nullable=False),
    sa.Column('consent_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('consent_by', sa.Uuid(), nullable=True),
    sa.Column('paused_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('linked_by', sa.Uuid(), nullable=True),
    sa.Column('linked_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('last_sent_at', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint("chat_type IN ('private', 'group', 'supergroup', 'channel')", name='ck_notify_chat_type'),
    sa.CheckConstraint("status IN ('active', 'stopped', 'blocked', 'unlinked')", name='ck_notify_chat_status'),
    sa.CheckConstraint("status_reason IS NULL OR status_reason IN ('user_blocked', 'bot_removed', 'chat_not_found', "
                       "'no_rights', 'stop_command', 'unlinked')", name='ck_notify_chat_reason'),
    sa.CheckConstraint("frequency IN ('daily1', 'daily2', 'daily3', 'weekly')", name='ck_notify_chat_frequency'),
    sa.CheckConstraint("kinds <@ ARRAY['published', 'awaiting', 'connections']::varchar[]",
                       name='ck_notify_chat_kinds'),
    sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['consent_by'], ['app_user.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['linked_by'], ['app_user.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('client_id', 'tg_chat_id', name='uq_notify_chat_client_tg')
    )
    op.create_index('ix_notify_chat_tg', 'notify_chat', ['tg_chat_id'], unique=False)
    op.create_table('notify_link_code',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('client_id', sa.Uuid(), nullable=False),
    sa.Column('created_by', sa.Uuid(), nullable=True),
    sa.Column('purpose', sa.String(length=8), nullable=False),
    sa.Column('code_sha256', sa.LargeBinary(length=32), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('used_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('used_chat', sa.Uuid(), nullable=True),
    sa.CheckConstraint("purpose IN ('private', 'group', 'channel')", name='ck_notify_code_purpose'),
    sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['created_by'], ['app_user.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['used_chat'], ['notify_chat.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('code_sha256')
    )
    op.create_index('ix_notify_link_code_client_at', 'notify_link_code', ['client_id', 'created_at'], unique=False)
    op.create_table('notify_message',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('client_id', sa.Uuid(), nullable=False),
    sa.Column('chat_id', sa.Uuid(), nullable=False),
    sa.Column('slot_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('window_from', sa.DateTime(timezone=True), nullable=False),
    sa.Column('window_to', sa.DateTime(timezone=True), nullable=False),
    sa.Column('text', sa.Text(), nullable=False),
    sa.Column('text_sha256', sa.String(length=64), nullable=False),
    sa.Column('status', sa.String(length=16), server_default='pending', nullable=False),
    sa.Column('attempts', sa.SmallInteger(), server_default='0', nullable=False),
    sa.Column('not_before', sa.DateTime(timezone=True), nullable=True),
    sa.Column('send_started_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('tg_message_id', sa.BigInteger(), nullable=True),
    sa.Column('error', sa.String(length=64), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("status IN ('pending', 'sending', 'sent', 'skipped', 'cancelled', 'failed', 'unknown')",
                       name='ck_notify_message_status'),
    sa.ForeignKeyConstraint(['chat_id'], ['notify_chat.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('chat_id', 'slot_at', name='uq_notify_message_slot')
    )
    op.create_index('ix_notify_message_status', 'notify_message', ['status'], unique=False)
    op.create_table('notify_tg_update',
    sa.Column('update_id', sa.BigInteger(), autoincrement=False, nullable=False),
    sa.Column('received_at', sa.DateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint('update_id')
    )


def downgrade() -> None:
    op.drop_table('notify_tg_update')
    op.drop_index('ix_notify_message_status', table_name='notify_message')
    op.drop_table('notify_message')
    op.drop_index('ix_notify_link_code_client_at', table_name='notify_link_code')
    op.drop_table('notify_link_code')
    op.drop_index('ix_notify_chat_tg', table_name='notify_chat')
    op.drop_table('notify_chat')
    # токен бота уведомлений без этой версии хранить негде: строка удаляется, иначе старое ограничение не создать
    op.execute("DELETE FROM platform_secret WHERE kind = 'telegram_notify'")
    op.drop_constraint('ck_platform_secret_kind', 'platform_secret', type_='check')
    op.create_check_constraint('ck_platform_secret_kind', 'platform_secret', "kind IN ('ai_gateway')")
