"""Чтение статей по неделям (Issue #858): таблицы article_reading_week и article_reading_page.

Только расширяющая: две новые таблицы, существующие не меняются; прежний код (откат релиза) их не читает и не пишет.
Откат (downgrade) удаляет обе таблицы: недели пересоберутся следующим сбором из контентной аналитики Метрики
(в пределах последних 12 закрытых недель).

Номер 0082: 0081 занят PR #872 (site_page_window). Родитель до его слияния 0080 (голова main на 18.12.2026); перед
слиянием родитель = голова main на момент слияния, голова одна (docs/COORDINATION.md, раздел 6).

Revision ID: 0082
Revises: 0080
Create Date: 2026-12-18
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0082'
down_revision: Union[str, Sequence[str], None] = '0080'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'article_reading_week',
        sa.Column('client_id', sa.Uuid(), nullable=False),
        sa.Column('week_start', sa.Date(), nullable=False),
        sa.Column('subject', sa.String(length=300), nullable=False),
        sa.Column('status', sa.String(length=8), nullable=False),
        sa.Column('error', sa.String(length=32), nullable=True),
        sa.Column('attempted_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('fetched_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('tz', sa.String(length=40), nullable=True),
        sa.Column('publisher', sa.Boolean(), nullable=True),
        sa.Column('rows_total', sa.Integer(), nullable=True),
        sa.Column('articles', sa.Integer(), nullable=True),
        sa.Column('pages_fp', sa.String(length=64), nullable=True),
        sa.Column('time_state', sa.String(length=32), nullable=True),
        sa.Column('recirc_state', sa.String(length=32), nullable=True),
        sa.CheckConstraint('EXTRACT(ISODOW FROM week_start) = 1', name='ck_article_reading_week_monday'),
        sa.CheckConstraint("status IN ('ok', 'error')", name='ck_article_reading_week_status'),
        sa.CheckConstraint("(status = 'ok') = (error IS NULL)", name='ck_article_reading_week_error'),
        sa.CheckConstraint('(fetched_at IS NULL) = (rows_total IS NULL) AND (rows_total IS NULL) = (articles IS NULL)'
                           ' AND (rows_total IS NULL) = (pages_fp IS NULL)', name='ck_article_reading_week_snapshot'),
        sa.CheckConstraint('rows_total IS NULL OR (rows_total >= 0 AND articles >= 0)',
                           name='ck_article_reading_week_counts'),
        sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('client_id', 'week_start'),
    )
    op.create_table(
        'article_reading_page',
        sa.Column('client_id', sa.Uuid(), nullable=False),
        sa.Column('week_start', sa.Date(), nullable=False),
        sa.Column('publication_id', sa.Uuid(), nullable=False),
        sa.Column('markup', sa.String(length=12), nullable=False),
        sa.Column('views', sa.BigInteger(), nullable=False),
        sa.Column('full_scroll', sa.BigInteger(), nullable=False),
        sa.Column('full_read', sa.BigInteger(), nullable=False),
        sa.Column('seconds', sa.BigInteger(), nullable=True),
        sa.Column('users', sa.BigInteger(), nullable=True),
        sa.Column('recirculated', sa.BigInteger(), nullable=True),
        sa.CheckConstraint('views >= 0 AND full_scroll >= 0 AND full_read >= 0 AND (seconds IS NULL OR seconds >= 0)'
                           ' AND (users IS NULL OR users >= 0) AND (recirculated IS NULL OR recirculated >= 0)'
                           ' AND (users IS NULL) = (recirculated IS NULL) AND (users IS NULL OR recirculated <= users)',
                           name='ck_article_reading_page_counts'),
        sa.CheckConstraint("markup IN ('echo_v1', 'echo_v2', 'mixed', 'external')",
                           name='ck_article_reading_page_markup'),
        sa.ForeignKeyConstraint(['client_id', 'week_start'],
                                ['article_reading_week.client_id', 'article_reading_week.week_start'],
                                ondelete='CASCADE', name='fk_article_reading_page_week'),
        sa.ForeignKeyConstraint(['publication_id'], ['publication.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('client_id', 'week_start', 'publication_id'),
    )
    op.create_index('ix_article_reading_page_publication', 'article_reading_page', ['publication_id'])


def downgrade() -> None:
    op.drop_index('ix_article_reading_page_publication', table_name='article_reading_page')
    op.drop_table('article_reading_page')
    op.drop_table('article_reading_week')
