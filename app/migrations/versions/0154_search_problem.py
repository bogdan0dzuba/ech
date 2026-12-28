"""Причины, по которым страницы не попадают в поиск Google и Яндекса.

Только добавляющая: новая таблица, прежний код ее не читает. Откат теряет даты первых находок и отметки об отправленных
сообщениях, сами причины соберутся за следующий проход.

Revision ID: 0154
Revises: 0153
Create Date: 2026-12-28
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0154'
down_revision: Union[str, Sequence[str], None] = '0153'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'search_problem',
        sa.Column('client_id', sa.Uuid(), nullable=False),
        sa.Column('engine', sa.String(length=8), nullable=False),
        sa.Column('code', sa.String(length=80), nullable=False),
        sa.Column('subject', sa.String(length=300), nullable=False),
        sa.Column('pages', sa.Integer(), nullable=True),
        sa.Column('first_seen', sa.DateTime(timezone=True), nullable=False),
        sa.Column('last_seen', sa.DateTime(timezone=True), nullable=False),
        sa.Column('resolved_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('alerted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('alerted_pages', sa.Integer(), nullable=True),
        sa.CheckConstraint("engine IN ('google', 'yandex')", name='ck_search_problem_engine'),
        sa.CheckConstraint('pages IS NULL OR pages > 0', name='ck_search_problem_pages'),
        sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('client_id', 'engine', 'code'),
    )


def downgrade() -> None:
    op.drop_table('search_problem')
