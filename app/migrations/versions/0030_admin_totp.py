"""TOTP для входа админов (Issue #64, docs/ADMIN.md, правило 5).

Только расширяющая: колонка user_session.mfa_at (необязательная: прежние сессии получают «код не вводился») и
новая таблица user_totp. Прежний код их не читает, поэтому откат релиза на эту схему безопасен: админка снова
откроется без кода (так было до Issue #64). Откат миграции удаляет подключенные приложения: админам придется
подключить их заново.

Revision ID: 0030
Revises: 0029 при слиянии (Issue 181: PR 325 сливается седьмым); до слияния предшественников 0024
Create Date: 2026-12-14
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0030'
# номер 0030 выдан координатором (Issue 181), родитель 0029. Пока предшественники не влиты, down_revision указывает
# на голову main, чтобы CI проверял миграцию; при разрешении конфликта перед слиянием здесь ставится '0029'
down_revision: Union[str, Sequence[str], None] = '0025'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('user_session', sa.Column('mfa_at', sa.DateTime(timezone=True), nullable=True))
    op.create_table(
        'user_totp',
        sa.Column('user_id', sa.Uuid(), sa.ForeignKey('app_user.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('secret_enc', sa.LargeBinary(), nullable=True),
        sa.Column('confirmed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_step', sa.BigInteger(), nullable=True),
        sa.Column('pending_enc', sa.LargeBinary(), nullable=True),
        sa.Column('pending_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('recovery', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"),
                  nullable=False),
        sa.Column('failed_count', sa.Integer(), server_default='0', nullable=False),
        sa.Column('locked_until', sa.DateTime(timezone=True), nullable=True),
        sa.Column('blocked_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint('(secret_enc IS NULL) = (confirmed_at IS NULL)', name='ck_user_totp_confirmed'),
        sa.CheckConstraint('(pending_enc IS NULL) = (pending_at IS NULL)', name='ck_user_totp_pending'),
        sa.CheckConstraint('failed_count >= 0', name='ck_user_totp_failed'),
    )


def downgrade() -> None:
    op.drop_table('user_totp')
    op.drop_column('user_session', 'mfa_at')
