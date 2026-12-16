"""Вклад статей за период (Issue #604, B14.8): таблицы article_window и article_window_page.

Только расширяющая: две новые таблицы, существующие не меняются; прежний код (откат релиза) их не читает и не пишет.
Откат (downgrade) удаляет обе таблицы: снимки пересоберутся следующим сбором из Search Console и Метрики.

Номер: координатор назначил «с 0062», 0062 на main занял PR #690 (article_search_day), поэтому 0063; родитель 0062
(голова main на 16.12.2026), при слиянии сверить голову main, голова одна (docs/COORDINATION.md, раздел 6).

Revision ID: 0063
Revises: 0062
Create Date: 2026-12-16
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0063'
down_revision: Union[str, Sequence[str], None] = '0062'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'article_window',
        sa.Column('client_id', sa.Uuid(), nullable=False),
        sa.Column('source', sa.String(length=16), nullable=False),
        sa.Column('period', sa.String(length=8), nullable=False),
        sa.Column('subject', sa.String(length=300), nullable=False),
        sa.Column('status', sa.String(length=8), nullable=False),
        sa.Column('error', sa.String(length=32), nullable=True),
        sa.Column('attempted_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('fetched_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('day_from', sa.Date(), nullable=True),
        sa.Column('day_to', sa.Date(), nullable=True),
        sa.Column('pages_fp', sa.String(length=64), nullable=True),
        sa.Column('articles', sa.Integer(), nullable=True),
        sa.Column('site_impressions', sa.BigInteger(), nullable=True),
        sa.Column('site_clicks', sa.BigInteger(), nullable=True),
        sa.Column('site_visits', sa.BigInteger(), nullable=True),
        sa.Column('site_leads', sa.BigInteger(), nullable=True),
        sa.Column('leads_set', sa.BigInteger(), nullable=True),
        sa.CheckConstraint("source IN ('google_search', 'metrika')", name='ck_article_window_source'),
        sa.CheckConstraint("period IN ('28', '90', 'start')", name='ck_article_window_period'),
        sa.CheckConstraint("status IN ('ok', 'error')", name='ck_article_window_status'),
        sa.CheckConstraint("(status = 'ok') = (error IS NULL)", name='ck_article_window_error'),
        sa.CheckConstraint("(fetched_at IS NULL) = (day_from IS NULL) AND (day_from IS NULL) = (day_to IS NULL)",
                           name='ck_article_window_snapshot'),
        sa.CheckConstraint('site_leads IS NULL OR leads_set IS NOT NULL', name='ck_article_window_leads_set'),
        sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('client_id', 'source', 'period'),
    )
    op.create_table(
        'article_window_page',
        sa.Column('client_id', sa.Uuid(), nullable=False),
        sa.Column('source', sa.String(length=16), nullable=False),
        sa.Column('period', sa.String(length=8), nullable=False),
        sa.Column('publication_id', sa.Uuid(), nullable=False),
        sa.Column('impressions', sa.BigInteger(), server_default='0', nullable=False),
        sa.Column('clicks', sa.BigInteger(), server_default='0', nullable=False),
        sa.Column('visits', sa.BigInteger(), server_default='0', nullable=False),
        sa.Column('leads', sa.BigInteger(), nullable=True),
        sa.CheckConstraint('impressions >= 0 AND clicks >= 0 AND visits >= 0 AND (leads IS NULL OR leads >= 0)',
                           name='ck_article_window_page_counts'),
        sa.ForeignKeyConstraint(['client_id', 'source', 'period'],
                                ['article_window.client_id', 'article_window.source', 'article_window.period'],
                                ondelete='CASCADE', name='fk_article_window_page_window'),
        sa.ForeignKeyConstraint(['publication_id'], ['publication.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('client_id', 'source', 'period', 'publication_id'),
    )
    op.create_index('ix_article_window_page_publication', 'article_window_page', ['publication_id'])


def downgrade() -> None:
    op.drop_index('ix_article_window_page_publication', table_name='article_window_page')
    op.drop_table('article_window_page')
    op.drop_table('article_window')
