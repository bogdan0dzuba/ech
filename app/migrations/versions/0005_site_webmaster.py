"""Сайт клиента: состояние подтверждения прав в Яндекс Вебмастере (Issue #113).

Только новые необязательные столбцы (расширяющая). На проде не применять до копии вне сервера и проверки
восстановления (#18).

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-09
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0005'
down_revision: Union[str, Sequence[str], None] = '0004'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('site', sa.Column('wm_state', sa.String(length=24), nullable=True))
    op.add_column('site', sa.Column('wm_method', sa.String(length=12), nullable=True))
    op.add_column('site', sa.Column('wm_uin', sa.String(length=128), nullable=True))
    op.add_column('site', sa.Column('wm_fail_reason', sa.String(length=60), nullable=True))
    op.add_column('site', sa.Column('wm_checked_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('site', sa.Column('wm_last_call_at', sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint(
        'ck_site_wm_state',
        'site',
        "wm_state IS NULL OR wm_state IN ('NONE', 'IN_PROGRESS', 'VERIFIED', 'VERIFICATION_FAILED', 'INTERNAL_ERROR')",
    )


def downgrade() -> None:
    op.drop_constraint('ck_site_wm_state', 'site', type_='check')
    op.drop_column('site', 'wm_last_call_at')
    op.drop_column('site', 'wm_checked_at')
    op.drop_column('site', 'wm_fail_reason')
    op.drop_column('site', 'wm_uin')
    op.drop_column('site', 'wm_method')
    op.drop_column('site', 'wm_state')
