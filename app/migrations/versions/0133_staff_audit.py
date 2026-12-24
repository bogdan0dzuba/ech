"""Проверка сайта потенциального клиента из админки: кто и когда ее запустил.

Только добавляющая: две необязательные колонки и индекс по одной из них, прежний код их не читает.
Откат теряет только отметки сотрудника, отчеты остаются и удаляются по общему сроку 30 дней.

Revision ID: 0133
Revises: 0132
Create Date: 2026-12-24
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0133'
down_revision: Union[str, Sequence[str], None] = '0132'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('audit_report', sa.Column('staff_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('audit_report', sa.Column(
        'staff_by', sa.Uuid(), sa.ForeignKey('app_user.id', ondelete='SET NULL'), nullable=True))
    op.create_index('ix_audit_report_staff', 'audit_report', ['staff_at'],
                    postgresql_where=sa.text('staff_at IS NOT NULL'))


def downgrade() -> None:
    op.drop_index('ix_audit_report_staff', table_name='audit_report')
    op.drop_column('audit_report', 'staff_by')
    op.drop_column('audit_report', 'staff_at')
