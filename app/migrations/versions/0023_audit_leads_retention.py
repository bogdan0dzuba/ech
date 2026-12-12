"""Заявки бесплатного аудита: срок хранения 365 дней и статусы работы с заявкой (Issue #202).

Только расширяющая: индекс по audit_report.lead_at (выборка просроченных заявок для очистки) и проверка статуса
заявки. Колонок и таблиц не добавляется: поля заявки в audit_report с миграции 0014. Проверка допускает статусы
new, in_work, done или пусто: прежний код пишет lead_status = 'new', поэтому он проверку проходит. Сбор
контактов на сервере выключен (нет версии согласия), строк с заявками до этой миграции нет; если бы они были,
проверка добавляется NOT VALID и действует для новых записей.

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-11
"""
from typing import Sequence, Union

from alembic import op

revision: str = '0023'
# цепочка: 0019 (Issue #200), 0022 (Issue #114), затем эта; номер 0021 за финансами (Issue #93, PR 281)
down_revision = '0022'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_index('ix_audit_report_lead_at', 'audit_report', ['lead_at'], unique=False,
                    postgresql_where='lead_at IS NOT NULL')
    op.execute("ALTER TABLE audit_report ADD CONSTRAINT ck_audit_report_lead_status CHECK "
               "(lead_status IS NULL OR lead_status IN ('new', 'in_work', 'done')) NOT VALID")


def downgrade() -> None:
    op.execute('ALTER TABLE audit_report DROP CONSTRAINT IF EXISTS ck_audit_report_lead_status')
    op.drop_index('ix_audit_report_lead_at', table_name='audit_report', postgresql_where='lead_at IS NOT NULL')
