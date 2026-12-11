"""Режим «поддержка»: вход админа в кабинет клиента только на просмотр (Issue #90, docs/ADMIN.md, раздел 3а).

Только расширяющая: новая таблица. В базе только sha256 токена из cookie `echo_support`.

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-11
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0017'
down_revision: Union[str, Sequence[str], None] = '0016'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'support_session',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('admin_user_id', sa.Uuid(), sa.ForeignKey('app_user.id', ondelete='CASCADE'), nullable=False),
        sa.Column('client_id', sa.Uuid(), sa.ForeignKey('client.id', ondelete='CASCADE'), nullable=False),
        sa.Column('token_hash', sa.LargeBinary(32), nullable=False, unique=True),
        sa.Column('reason', sa.String(500), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('ended_at', sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index('ix_support_session_admin', 'support_session', ['admin_user_id'])
    op.create_index('ux_support_session_active', 'support_session', ['admin_user_id'], unique=True,
                    postgresql_where=sa.text('ended_at IS NULL'))


def downgrade() -> None:
    op.drop_index('ux_support_session_active', table_name='support_session')
    op.drop_index('ix_support_session_admin', table_name='support_session')
    op.drop_table('support_session')
