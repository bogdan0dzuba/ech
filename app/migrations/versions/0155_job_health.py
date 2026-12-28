"""Получаются ли фоновые работы: последний удачный проход и ошибки подряд (Issue #1635).

Только добавляющая: новая таблица, прежний код ее не читает. Откат теряет отметки, они соберутся за один проход.

Revision ID: 0155
Revises: 0154
Create Date: 2026-12-28
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0155'
down_revision: Union[str, Sequence[str], None] = '0154'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'job_health',
        sa.Column('job', sa.String(length=32), nullable=False),
        sa.Column('last_run_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('last_ok_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('errors', sa.Integer(), nullable=False),
        sa.Column('failing_since', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_error_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('error', sa.String(length=64), nullable=True),
        sa.Column('alert_tried_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('alerted_at', sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint('job'),
    )


def downgrade() -> None:
    op.drop_table('job_health')
