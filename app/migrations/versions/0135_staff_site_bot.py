"""Диагностика сайта через бота: личный чат сотрудника и просьбы прислать отчет.

Только добавляющая: две новые таблицы, прежний код их не знает. Адресов сайтов в них нет, только номер отчета.
Откат удаляет таблицы: сотрудники подключат чат заново, неотправленные отчеты останутся на экране «Аудит для продаж».

Revision ID: 0135
Revises: 0134
Create Date: 2026-12-24
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0135'
down_revision: Union[str, Sequence[str], None] = '0134'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'staff_chat',
        sa.Column('user_id', sa.Uuid(), sa.ForeignKey('app_user.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('code_sha256', sa.LargeBinary(), nullable=True),
        sa.Column('code_expires_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('tg_chat_id', sa.BigInteger(), nullable=True),
        sa.Column('linked_at', sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint('code_sha256', name='uq_staff_chat_code'),
        sa.UniqueConstraint('tg_chat_id', name='uq_staff_chat_tg'),
        sa.CheckConstraint('(code_sha256 IS NULL) = (code_expires_at IS NULL)', name='ck_staff_chat_code'),
        sa.CheckConstraint('(tg_chat_id IS NULL) = (linked_at IS NULL)', name='ck_staff_chat_linked'),
    )
    op.create_table(
        'staff_audit_send',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('report_id', sa.Uuid(), sa.ForeignKey('audit_report.id', ondelete='CASCADE'), nullable=False),
        sa.Column('user_id', sa.Uuid(), sa.ForeignKey('app_user.id', ondelete='CASCADE'), nullable=False),
        sa.Column('status', sa.String(10), nullable=False, server_default='pending'),
        sa.Column('attempts', sa.SmallInteger(), nullable=False, server_default='0'),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column('claimed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('not_before', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("status IN ('pending', 'sending', 'sent', 'failed', 'cancelled')",
                           name='ck_staff_audit_send_status'),
    )
    op.create_index('uq_staff_audit_send_open', 'staff_audit_send', ['report_id', 'user_id'], unique=True,
                    postgresql_where=sa.text("status IN ('pending', 'sending')"))
    op.create_index('ix_staff_audit_send_user', 'staff_audit_send', ['user_id'])


def downgrade() -> None:
    op.drop_table('staff_audit_send')
    op.drop_table('staff_chat')
