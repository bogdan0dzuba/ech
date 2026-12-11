"""Заявки бесплатного аудита: срок хранения 365 дней и статусы работы с заявкой (Issue #202).

Только расширяющая: индекс по audit_report.lead_at (выборка просроченных заявок для очистки) и проверка статуса
заявки. Колонок и таблиц не добавляется: поля заявки в audit_report с миграции 0014. Проверка допускает статусы
new, in_work, done и требует статус ровно тогда, когда есть заявка (lead_at): прежний код пишет lead_status = 'new'
вместе с lead_at, поэтому он проверку проходит. Сбор контактов на сервере выключен (нет версии согласия), строк с
заявками до этой миграции нет; если бы они были, проверка добавляется NOT VALID и действует для новых записей.

Revision ID: 0020
Revises: 0018
Create Date: 2026-12-11
"""
from typing import Sequence, Union

from alembic import op

revision: str = '0020'
# 0019 занимает Issue #200 (контракт аудита v2); перед слиянием цепочка сверяется с main (down_revision = '0019')
down_revision: Union[str, Sequence[str], None] = '0018'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_index('ix_audit_report_lead_at', 'audit_report', ['lead_at'], unique=False,
                    postgresql_where='lead_at IS NOT NULL')
    op.execute("ALTER TABLE audit_report ADD CONSTRAINT ck_audit_report_lead_status CHECK "
               "((lead_status IS NULL) = (lead_at IS NULL) AND (lead_status IS NULL OR lead_status IN "
               "('new', 'in_work', 'done'))) NOT VALID")


def downgrade() -> None:
    op.execute('ALTER TABLE audit_report DROP CONSTRAINT IF EXISTS ck_audit_report_lead_status')
    op.drop_index('ix_audit_report_lead_at', table_name='audit_report', postgresql_where='lead_at IS NOT NULL')
