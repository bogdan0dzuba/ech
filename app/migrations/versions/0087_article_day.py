"""Вклад статей по дням (остаток Issue 865, «свои даты»): таблицы article_day и article_day_page.

Только расширяющая: две новые таблицы, существующие не меняются; прежний код (откат релиза) их не читает и не пишет.
Откат (downgrade) удаляет обе таблицы: дни пересоберутся сборщиком echo_api.article_days из Search Console и Метрики.

Номер 0087 (решение 934; в main 0083 PR 894, 0084 PR 886, 0085 PR 900, 0086 PR 917). Родитель здесь 0086
(client_site_off, PR 917, голова main на 18.12.2026 13:58 UTC); перед слиянием родитель = голова main на момент
слияния, голова одна (docs/COORDINATION.md, раздел 6).

Revision ID: 0087
Revises: 0086
Create Date: 2026-12-18
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0087'
down_revision: Union[str, Sequence[str], None] = '0086'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'article_day',
        sa.Column('client_id', sa.Uuid(), nullable=False),
        sa.Column('source', sa.String(length=16), nullable=False),
        sa.Column('day', sa.Date(), nullable=False),
        sa.Column('subject', sa.String(length=300), nullable=False),
        sa.Column('status', sa.String(length=8), nullable=False),
        sa.Column('error', sa.String(length=32), nullable=True),
        sa.Column('attempted_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('fetched_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('pages_fp', sa.String(length=64), nullable=True),
        sa.Column('articles', sa.Integer(), nullable=True),
        sa.Column('site_impressions', sa.BigInteger(), nullable=True),
        sa.Column('site_clicks', sa.BigInteger(), nullable=True),
        sa.Column('site_visits', sa.BigInteger(), nullable=True),
        sa.Column('site_leads', sa.BigInteger(), nullable=True),
        sa.Column('leads_set', sa.BigInteger(), nullable=True),
        sa.CheckConstraint("source IN ('google_search', 'metrika')", name='ck_article_day_source'),
        sa.CheckConstraint("status IN ('ok', 'error')", name='ck_article_day_status'),
        sa.CheckConstraint("(status = 'ok') = (error IS NULL)", name='ck_article_day_error'),
        sa.CheckConstraint('(fetched_at IS NULL) = (pages_fp IS NULL)', name='ck_article_day_snapshot'),
        sa.CheckConstraint('site_leads IS NULL OR leads_set IS NOT NULL', name='ck_article_day_leads_set'),
        sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('client_id', 'source', 'day'),
    )
    op.create_table(
        'article_day_page',
        sa.Column('client_id', sa.Uuid(), nullable=False),
        sa.Column('source', sa.String(length=16), nullable=False),
        sa.Column('day', sa.Date(), nullable=False),
        sa.Column('publication_id', sa.Uuid(), nullable=False),
        sa.Column('impressions', sa.BigInteger(), server_default='0', nullable=False),
        sa.Column('clicks', sa.BigInteger(), server_default='0', nullable=False),
        sa.Column('visits', sa.BigInteger(), server_default='0', nullable=False),
        sa.Column('leads', sa.BigInteger(), nullable=True),
        sa.CheckConstraint('impressions >= 0 AND clicks >= 0 AND visits >= 0 AND (leads IS NULL OR leads >= 0)',
                           name='ck_article_day_page_counts'),
        sa.ForeignKeyConstraint(['client_id', 'source', 'day'],
                                ['article_day.client_id', 'article_day.source', 'article_day.day'],
                                ondelete='CASCADE', name='fk_article_day_page_day'),
        sa.ForeignKeyConstraint(['publication_id'], ['publication.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('client_id', 'source', 'day', 'publication_id'),
    )
    op.create_index('ix_article_day_page_publication', 'article_day_page', ['publication_id'])


def downgrade() -> None:
    op.drop_index('ix_article_day_page_publication', table_name='article_day_page')
    op.drop_table('article_day_page')
    op.drop_table('article_day')
