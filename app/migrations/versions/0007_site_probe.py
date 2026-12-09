"""Проба сайта клиента: таблица site_probe (Issue #110).

Только создание таблицы (расширяющая). На проде не применять до копии вне сервера и проверки восстановления (#18).

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-09
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0007'
down_revision: Union[str, Sequence[str], None] = '0006'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('site_probe',
    sa.Column('client_id', sa.Uuid(), nullable=False),
    sa.Column('host', sa.String(length=255), nullable=False),
    sa.Column('probed_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('result', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=True),
    sa.Column('result_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('running', sa.Boolean(), server_default='false', nullable=False),
    sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('client_id')
    )
    op.create_index('ix_site_probe_host', 'site_probe', ['host'], unique=False)


def downgrade() -> None:
    op.drop_index('ix_site_probe_host', table_name='site_probe')
    op.drop_table('site_probe')
