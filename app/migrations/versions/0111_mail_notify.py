"""Письма клиенту без Telegram: выбор человека и отметка отправленного в membership (Issue #626).

Только добавляющая: четыре необязательные колонки. Прежний код их не знает. Откат удаляет колонки: выбор «присылать
письма» теряется, писем после отката нет.

Revision ID: 0111
Revises: 0110
Create Date: 2026-12-22
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0111'
down_revision: Union[str, Sequence[str], None] = '0110'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('membership', sa.Column('mail_notify', sa.Boolean(), nullable=True))
    op.add_column('membership', sa.Column('mail_notify_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('membership', sa.Column('mail_sent_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('membership', sa.Column('mail_sent_keys', postgresql.JSONB(astext_type=sa.Text()), nullable=True))


def downgrade() -> None:
    for name in ('mail_sent_keys', 'mail_sent_at', 'mail_notify_at', 'mail_notify'):
        op.drop_column('membership', name)
