"""Бесплатный аудит: индекс по client_id и одноразовый токен привязки к кабинету (Issue #284, решение 82).

Только расширяющая: два необязательных столбца (sha256 токена и срок его жизни) и два частичных индекса. Строки и код,
которые столбцов не знают, работают как раньше (старый код столбцы не читает и не пишет). Индекс по client_id:
список отчетов клиента, счетчик предела 20 и ON DELETE SET NULL не обходят всю таблицу. Индекс токена уникален только
среди строк с токеном. Откат удаляет индексы и столбцы: токены живут 10 минут, потеря безвредна. Выкат обычным путем
после копии базы вне сервера (Issue #18).

Revision ID: 0029
Revises: 0024
Create Date: 2026-12-14
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0029'
# 0025-0028 заняты открытыми PR 306, 307, 311, 308: при слиянии родитель переставить на текущую голову main
down_revision: Union[str, Sequence[str], None] = '0024'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('audit_report', sa.Column('claim_token_sha256', sa.String(length=64), nullable=True))
    op.add_column('audit_report', sa.Column('claim_token_expires_at', sa.DateTime(timezone=True), nullable=True))
    op.create_index('ix_audit_report_client', 'audit_report', ['client_id'], unique=False,
                    postgresql_where=sa.text('client_id IS NOT NULL'))
    op.create_index('uq_audit_report_claim_token', 'audit_report', ['claim_token_sha256'], unique=True,
                    postgresql_where=sa.text('claim_token_sha256 IS NOT NULL'))


def downgrade() -> None:
    op.drop_index('uq_audit_report_claim_token', table_name='audit_report',
                  postgresql_where=sa.text('claim_token_sha256 IS NOT NULL'))
    op.drop_index('ix_audit_report_client', table_name='audit_report',
                  postgresql_where=sa.text('client_id IS NOT NULL'))
    op.drop_column('audit_report', 'claim_token_expires_at')
    op.drop_column('audit_report', 'claim_token_sha256')
