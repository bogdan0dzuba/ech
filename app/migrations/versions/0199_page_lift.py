"""Ссылки на страницы с мест 11-30 (Issue #2054): место, показы и клики до ссылки и после нее, итог.

Только добавляющая: новая таблица, прежний код о ней не знает.

Revision ID: 0199
Revises: 0198
Create Date: 2026-12-30
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0199'
down_revision: Union[str, Sequence[str], None] = '0198'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'page_lift',
        sa.Column('edit_id', sa.Uuid(), nullable=False),
        sa.Column('engine', sa.String(length=8), nullable=False),
        sa.Column('client_id', sa.Uuid(), nullable=False),
        sa.Column('url', sa.String(length=500), nullable=False),
        sa.Column('placed_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('base', postgresql.JSONB(), nullable=False),
        sa.Column('after', postgresql.JSONB(), nullable=True),
        sa.Column('result', sa.String(length=8), nullable=True),
        sa.Column('reason', sa.String(length=16), nullable=True),
        sa.Column('ended_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("engine IN ('google', 'yandex')", name='ck_page_lift_engine'),
        sa.CheckConstraint("result IS NULL OR result IN ('better', 'worse', 'same', 'unknown')",
                           name='ck_page_lift_result'),
        sa.CheckConstraint('(result IS NULL) = (ended_at IS NULL)', name='ck_page_lift_ended'),
        sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['edit_id', 'client_id'], ['page_edit.id', 'page_edit.client_id'],
                                ondelete='CASCADE', name='fk_page_lift_edit'),
        sa.PrimaryKeyConstraint('edit_id', 'engine'),
    )
    op.create_index('ix_page_lift_client', 'page_lift', ['client_id'])


def downgrade() -> None:
    op.drop_table('page_lift')
