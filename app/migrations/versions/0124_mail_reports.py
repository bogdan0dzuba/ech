"""Отдельное согласие на письма о готовом отчете: две колонки в membership (Issue #1461).

Только добавляющая: обе колонки необязательные, прежний код их не знает. Прежняя отметка `mail_notify` в новое согласие
не переносится. Откат удаляет колонки: согласие на письма об отчете теряется, писем об отчете после отката быть не
должно, поэтому до отката ECHO_REPORT_MAIL выключают.

Revision ID: 0124
Revises: 0123
Create Date: 2026-12-24
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0124'
down_revision: Union[str, Sequence[str], None] = '0123'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('membership', sa.Column('mail_reports', sa.Boolean(), nullable=True))
    op.add_column('membership', sa.Column('mail_reports_at', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    for name in ('mail_reports_at', 'mail_reports'):
        op.drop_column('membership', name)
