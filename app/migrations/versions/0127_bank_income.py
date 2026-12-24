"""Приходы на счет компании в личный Telegram: состояние и отметки показанных операций (Issue #1595).

Только добавляющая: две новые таблицы, прежний код их не знает. Сумм, плательщиков и номеров счетов в них нет.
Откат удаляет таблицы: токен банка и привязку чата придется ввести заново.

Revision ID: 0127
Revises: 0125
Create Date: 2026-12-24
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0127'
down_revision: Union[str, Sequence[str], None] = '0125'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'bank_feed',
        sa.Column('name', sa.String(16), primary_key=True),
        sa.Column('token_enc', sa.LargeBinary(), nullable=False),
        sa.Column('token_hint', sa.String(8), nullable=False),
        sa.Column('show_payer', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('code_sha256', sa.LargeBinary(), nullable=True),
        sa.Column('code_expires_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('tg_chat_id', sa.BigInteger(), nullable=True),
        sa.Column('linked_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('linked_by', sa.Uuid(), sa.ForeignKey('app_user.id', ondelete='SET NULL'), nullable=True),
        sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('ok_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('error', sa.String(32), nullable=True),
        sa.Column('told', sa.String(16), nullable=True),
        sa.Column('accounts', postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column('updated_by', sa.Uuid(), sa.ForeignKey('app_user.id', ondelete='SET NULL'), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("name = 'bank'", name='ck_bank_feed_name'),
        sa.CheckConstraint('(tg_chat_id IS NULL) = (linked_at IS NULL)', name='ck_bank_feed_linked'),
        sa.CheckConstraint('(code_sha256 IS NULL) = (code_expires_at IS NULL)', name='ck_bank_feed_code'),
    )
    op.create_table(
        'bank_income_seen',
        sa.Column('op_sha256', sa.LargeBinary(), primary_key=True),
        sa.Column('seen_at', sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table('bank_income_seen')
    op.drop_table('bank_feed')
