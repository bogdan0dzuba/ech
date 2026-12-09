"""Живость подключений Яндекса (Issue #111): причина «нужно действие», время обновления и проверки, оповещение.

Только добавление столбцов, все допускают NULL или имеют значение по умолчанию (расширяющая). Данные не меняются.
На проде не применять до копии вне сервера и проверки восстановления (#18).

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-09
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0006'
down_revision: Union[str, Sequence[str], None] = '0005'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

REASONS = "reason IS NULL OR reason IN ('scopes_missing', 'refresh_rejected', 'no_refresh_token', 'api_rejected')"


def upgrade() -> None:
    op.add_column('connection', sa.Column('reason', sa.String(length=32), nullable=True))
    op.add_column('connection', sa.Column('refreshed_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('connection', sa.Column('checked_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('connection', sa.Column('check_result', sa.String(length=32), nullable=True))
    op.add_column('connection', sa.Column('check_failures', sa.Integer(), server_default='0', nullable=False))
    op.add_column('connection', sa.Column('alert_kind', sa.String(length=32), nullable=True))
    op.create_check_constraint('ck_connection_reason', 'connection', REASONS)


def downgrade() -> None:
    op.drop_constraint('ck_connection_reason', 'connection', type_='check')
    for name in ('alert_kind', 'check_failures', 'check_result', 'checked_at', 'refreshed_at', 'reason'):
        op.drop_column('connection', name)
