"""Недельный отчет в Telegram: вид weekly_report и очередь notify_report_message (Issue #722, B5.9).

Расширяющая: новая таблица и ослабленная проверка ck_notify_chat_kinds (в наборе видов добавлен weekly_report).
Сводки и их таблица notify_message не меняются. Прежний код (откат релиза) нового вида не знает: он не создает строк
отчета и не отправляет их, а чат с видом weekly_report ведет себя у него как чат с пустым выбором сводок. Откат
(downgrade) убирает вид из чатов, удаляет очередь и возвращает прежнюю проверку.

Номер 0072 предварительный: 0069 влит (PR #768), 0070 влит (PR #784), 0071 влит (PR #786, сигналы). Перед слиянием
родитель равен голове main на момент слияния; голова должна быть ровно одна (docs/COORDINATION.md, раздел 6).

Revision ID: 0072
Revises: 0071
Create Date: 2026-12-16
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0072'
down_revision: Union[str, Sequence[str], None] = '0071'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OLD = "kinds <@ ARRAY['published', 'awaiting', 'connections']::varchar[]"
NEW = "kinds <@ ARRAY['published', 'awaiting', 'connections', 'weekly_report']::varchar[]"


def upgrade() -> None:
    # destructive-ok: только расширение списка допустимых видов (weekly_report) в ck_notify_chat_kinds; существующие
    # строки новой проверке удовлетворяют (старый набор входит в новый), прежний код видов отчета не пишет
    op.drop_constraint('ck_notify_chat_kinds', 'notify_chat', type_='check')
    op.create_check_constraint('ck_notify_chat_kinds', 'notify_chat', NEW)
    op.create_table(
        'notify_report_message',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('client_id', sa.Uuid(), nullable=False),
        sa.Column('chat_id', sa.Uuid(), nullable=False),
        sa.Column('week_start', sa.Date(), nullable=False),
        sa.Column('text', sa.Text(), nullable=False),
        sa.Column('text_sha256', sa.String(length=64), nullable=False),
        sa.Column('status', sa.String(length=16), server_default='pending', nullable=False),
        sa.Column('attempts', sa.SmallInteger(), server_default='0', nullable=False),
        sa.Column('not_before', sa.DateTime(timezone=True), nullable=True),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('send_started_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('tg_message_id', sa.BigInteger(), nullable=True),
        sa.Column('error', sa.String(length=64), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('pending', 'sending', 'sent', 'skipped', 'cancelled', 'failed', 'unknown')",
                           name='ck_notify_report_status'),
        sa.CheckConstraint('EXTRACT(ISODOW FROM week_start) = 1', name='ck_notify_report_monday'),
        sa.ForeignKeyConstraint(['chat_id'], ['notify_chat.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('chat_id', 'week_start', name='uq_notify_report_week'),
    )
    op.create_index('ix_notify_report_status', 'notify_report_message', ['status'], unique=False)
    op.create_index('ix_notify_report_client_week', 'notify_report_message', ['client_id', 'week_start'], unique=False)


def downgrade() -> None:
    op.drop_index('ix_notify_report_client_week', table_name='notify_report_message')
    op.drop_index('ix_notify_report_status', table_name='notify_report_message')
    op.drop_table('notify_report_message')
    op.drop_constraint('ck_notify_chat_kinds', 'notify_chat', type_='check')
    op.execute("UPDATE notify_chat SET kinds = array_remove(kinds, 'weekly_report') WHERE 'weekly_report' = ANY(kinds)")
    op.create_check_constraint('ck_notify_chat_kinds', 'notify_chat', OLD)
