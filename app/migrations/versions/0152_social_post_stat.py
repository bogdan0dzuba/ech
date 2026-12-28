"""Отклик на посты в соцсетях: просмотры, реакции и переходы поста в возрасте семи дней (Issue #1131).

Только добавляющая: новая таблица, прежний код ее не читает. Откат теряет снятые числа, заново их не собрать.

Revision ID: 0152
Revises: 0151
Create Date: 2026-12-28
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0152'
down_revision: Union[str, Sequence[str], None] = '0151'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'social_post_stat',
        sa.Column('publication_id', sa.Uuid(), nullable=False),
        sa.Column('client_id', sa.Uuid(), nullable=False),
        sa.Column('external_id', sa.String(length=255), nullable=False),
        sa.Column('views', sa.BigInteger(), nullable=True),
        sa.Column('reactions', sa.BigInteger(), nullable=True),
        sa.Column('comments', sa.BigInteger(), nullable=True),
        sa.Column('reposts', sa.BigInteger(), nullable=True),
        sa.Column('views_state', sa.String(length=32), nullable=True),
        sa.Column('views_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('visits', sa.BigInteger(), nullable=True),
        sa.Column('visits_state', sa.String(length=32), nullable=True),
        sa.Column('visits_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint('(views IS NULL OR views >= 0) AND (reactions IS NULL OR reactions >= 0)'
                           ' AND (comments IS NULL OR comments >= 0) AND (reposts IS NULL OR reposts >= 0)'
                           ' AND (visits IS NULL OR visits >= 0)', name='ck_social_post_stat_counts'),
        sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['publication_id'], ['publication.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('publication_id'),
    )
    op.create_index('ix_social_post_stat_client', 'social_post_stat', ['client_id'])


def downgrade() -> None:
    op.drop_table('social_post_stat')
