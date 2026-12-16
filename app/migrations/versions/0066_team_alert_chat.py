"""Чат оповещений команды Echo AI: привязка кодом из админки вместо ручного TELEGRAM_ALERT_CHAT_ID (решение 162).

Расширяющая: одна новая таблица `team_alert_chat` (одна строка `team`). Старый код ее не читает и продолжает брать
чат из `TELEGRAM_ALERT_CHAT_ID`; новый код сначала смотрит в таблицу, потом в окружение. Строки нет или чат не
привязан: поведение прежнее. Отключено по умолчанию: строка появляется только после нажатия «Подключить оповещения»
суперадмином.
Номер 0066 предварительный (0065 у PR 717, 0063-0064 у открытых PR); родитель 0065 после слияния PR 717, перед
слиянием сверяется с головой main (docs/COORDINATION.md, раздел 6). Откат миграции (downgrade): таблица удаляется,
оповещения возвращаются к окружению.

Revision ID: 0066
Revises: 0065
Create Date: 2026-12-16
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0066'
down_revision: Union[str, Sequence[str], None] = '0065'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'team_alert_chat',
        sa.Column('name', sa.String(16), primary_key=True),
        sa.Column('code_sha256', sa.LargeBinary(), nullable=True),
        sa.Column('code_expires_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('tg_chat_id', sa.BigInteger(), nullable=True),
        sa.Column('chat_type', sa.String(16), nullable=True),
        sa.Column('linked_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('updated_by', sa.Uuid(), sa.ForeignKey('app_user.id', ondelete='SET NULL'), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("name = 'team'", name='ck_team_alert_chat_name'),
        sa.CheckConstraint("chat_type IS NULL OR chat_type IN ('private', 'group', 'supergroup')",
                           name='ck_team_alert_chat_type'),
        sa.CheckConstraint('(tg_chat_id IS NULL) = (chat_type IS NULL) AND (tg_chat_id IS NULL) = (linked_at IS NULL)',
                           name='ck_team_alert_chat_linked'),
        sa.CheckConstraint('(code_sha256 IS NULL) = (code_expires_at IS NULL)', name='ck_team_alert_chat_code'),
    )


def downgrade() -> None:
    op.drop_table('team_alert_chat')
