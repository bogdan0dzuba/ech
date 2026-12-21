"""Канал Telegram клиента через общего бота Echo AI: код владения вместо токена бота клиента (решение владельца 21.12).

Расширяющая: новые колонки кода и найденного канала, CHECK только ослаблены (токен у действующего канала больше не
обязателен, добавлена причина bot_changed). Прежний код пишет и читает таблицу как раньше.
Прежние подключения с токеном бота клиента (экрана подключения не было, ожидается 0 строк) получают needs_action с
причиной bot_changed: клиент подключает канал заново через общего бота, тогда же стирается старый токен. Колонки
token_enc и token_last4 удаляет отдельная миграция после выката.
Откат: подключения через общего бота отключаются (прежнему коду нужен токен бота клиента), новые колонки удаляются.

Revision ID: 0105
Revises: 0104
Create Date: 2026-12-21
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0105'
down_revision: Union[str, Sequence[str], None] = '0104'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OLD_REASONS = ("token_invalid", "channel_not_found", "not_channel", "bot_not_admin", "no_post_right", "network",
               "unexpected", "client", "bot_removed", "channel_released")
REASONS = OLD_REASONS + ("bot_changed",)


def _reasons(values) -> str:
    return "reason IS NULL OR reason IN (%s)" % ", ".join("'%s'" % r for r in values)


def upgrade() -> None:
    # destructive-ok: замена двух CHECK только расширяет допустимое (как 0076, 0089): токен у действующего канала не
    # обязателен, в список причин добавлена одна; колонки и данные не удаляются
    op.add_column('tg_channel', sa.Column('code_sha256', sa.LargeBinary(), nullable=True))
    op.add_column('tg_channel', sa.Column('code_expires_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('tg_channel', sa.Column('found_chat_id', sa.String(length=24), nullable=True))
    op.add_column('tg_channel', sa.Column('found_username', sa.String(length=64), nullable=True))
    op.add_column('tg_channel', sa.Column('found_title', sa.String(length=256), nullable=True))
    op.add_column('tg_channel', sa.Column('found_at', sa.DateTime(timezone=True), nullable=True))
    op.drop_constraint('ck_tg_channel_secret', 'tg_channel', type_='check')
    op.drop_constraint('ck_tg_channel_reason', 'tg_channel', type_='check')
    op.create_check_constraint('ck_tg_channel_reason', 'tg_channel', _reasons(REASONS))
    op.create_check_constraint(
        'ck_tg_channel_chat', 'tg_channel',
        "(status = 'revoked') = (chat_id IS NULL) AND "
        "(status <> 'revoked' OR (token_enc IS NULL AND token_last4 IS NULL))")
    op.execute("UPDATE tg_channel SET status = 'needs_action', reason = 'bot_changed', updated_at = now() "
               "WHERE status <> 'revoked'")
    op.create_check_constraint(
        'ck_tg_channel_code', 'tg_channel',
        "(found_chat_id IS NULL) = (found_at IS NULL) AND (code_sha256 IS NULL OR found_chat_id IS NULL) AND "
        "(code_expires_at IS NULL) = (code_sha256 IS NULL AND found_chat_id IS NULL)")
    op.create_index('ux_tg_channel_code', 'tg_channel', ['code_sha256'], unique=True,
                    postgresql_where=sa.text('code_sha256 IS NOT NULL'))


def downgrade() -> None:
    op.drop_index('ux_tg_channel_code', table_name='tg_channel')
    op.drop_constraint('ck_tg_channel_code', 'tg_channel', type_='check')
    op.drop_constraint('ck_tg_channel_chat', 'tg_channel', type_='check')
    op.drop_constraint('ck_tg_channel_reason', 'tg_channel', type_='check')
    op.execute("UPDATE tg_channel SET status = 'revoked', reason = 'client', bot_username = NULL, chat_id = NULL, "
               "chat_username = NULL, chat_title = NULL, revoked_at = now(), updated_at = now() "
               "WHERE status <> 'revoked' AND token_enc IS NULL")
    op.execute("UPDATE tg_channel SET reason = 'client' WHERE reason = 'bot_changed'")
    op.create_check_constraint('ck_tg_channel_reason', 'tg_channel', _reasons(OLD_REASONS))
    op.create_check_constraint(
        'ck_tg_channel_secret', 'tg_channel',
        "(status = 'revoked' AND token_enc IS NULL AND token_last4 IS NULL AND chat_id IS NULL) OR "
        "(status <> 'revoked' AND token_enc IS NOT NULL AND token_last4 IS NOT NULL AND chat_id IS NOT NULL)")
    for name in ('found_at', 'found_title', 'found_username', 'found_chat_id', 'code_expires_at', 'code_sha256'):
        op.drop_column('tg_channel', name)
