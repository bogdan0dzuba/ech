"""Месячный отчет и пример отчета в Telegram: вид чата monthly_report, период строки очереди и оформленный текст.

Добавляющая: у прежних строк период week, прежний код новых строк не пишет. Откат убирает строки месяца и примеров и
выбор месячного отчета у чатов.

Revision ID: 0131
Revises: 0130
Create Date: 2026-12-24
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0131'
down_revision: Union[str, Sequence[str], None] = '0130'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OLD = "kinds <@ ARRAY['published', 'awaiting', 'connections', 'weekly_report']::varchar[]"
NEW = "kinds <@ ARRAY['published', 'awaiting', 'connections', 'weekly_report', 'monthly_report']::varchar[]"
MONDAY = 'EXTRACT(ISODOW FROM week_start) = 1'


def upgrade() -> None:
    # destructive-ok: только расширение списка видов и ключа очереди: прежние строки новым проверкам удовлетворяют
    op.drop_constraint('ck_notify_chat_kinds', 'notify_chat', type_='check')
    op.create_check_constraint('ck_notify_chat_kinds', 'notify_chat', NEW)
    op.add_column('notify_report_message',
                  sa.Column('period', sa.String(length=16), server_default='week', nullable=False))
    op.add_column('notify_report_message', sa.Column('rich', sa.Text(), nullable=True))
    op.create_check_constraint('ck_notify_report_period', 'notify_report_message',
                               "period IN ('week', 'month', 'week_sample', 'month_sample')")
    op.drop_constraint('ck_notify_report_monday', 'notify_report_message', type_='check')
    op.create_check_constraint('ck_notify_report_monday', 'notify_report_message', "period <> 'week' OR " + MONDAY)
    op.drop_constraint('uq_notify_report_week', 'notify_report_message', type_='unique')
    op.create_unique_constraint('uq_notify_report_week', 'notify_report_message', ['chat_id', 'period', 'week_start'])


def downgrade() -> None:
    op.execute("DELETE FROM notify_report_message WHERE period <> 'week'")
    op.drop_constraint('uq_notify_report_week', 'notify_report_message', type_='unique')
    op.create_unique_constraint('uq_notify_report_week', 'notify_report_message', ['chat_id', 'week_start'])
    op.drop_constraint('ck_notify_report_monday', 'notify_report_message', type_='check')
    op.create_check_constraint('ck_notify_report_monday', 'notify_report_message', MONDAY)
    op.drop_constraint('ck_notify_report_period', 'notify_report_message', type_='check')
    op.drop_column('notify_report_message', 'rich')
    op.drop_column('notify_report_message', 'period')
    op.drop_constraint('ck_notify_chat_kinds', 'notify_chat', type_='check')
    op.execute("UPDATE notify_chat SET kinds = array_remove(kinds, 'monthly_report') "
               "WHERE 'monthly_report' = ANY(kinds)")
    op.create_check_constraint('ck_notify_chat_kinds', 'notify_chat', OLD)
