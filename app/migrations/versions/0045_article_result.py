"""Результаты по вышедшей статье: таблица article_result (Issue #453, решение 123).

Расширяющая: одна новая таблица, существующие таблицы и данные не трогаются. Прежний код ее не знает и не пишет в
нее, поэтому откат релиза без отката миграции безопасен (решение 6). Откат миграции удаляет таблицу вместе с
собранными числами: их можно собрать заново (отрезки по датам выхода статей), поэтому после появления данных откатывать
только код. Выкат после копии базы вне сервера (Issue #18). Номер 0045 следующий свободный в main (0044 занят); при
слиянии с другим номером сверить цепочку (COORDINATION.md, раздел 6): голова должна быть одна.

Revision ID: 0045
Revises: 0044
Create Date: 2026-12-15
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0045'
down_revision: Union[str, Sequence[str], None] = '0044'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'article_result',
        sa.Column('publication_id', sa.Uuid(), sa.ForeignKey('publication.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('source', sa.String(16), primary_key=True),
        sa.Column('span', sa.String(8), primary_key=True),
        sa.Column('client_id', sa.Uuid(), sa.ForeignKey('client.id', ondelete='CASCADE'), nullable=False),
        sa.Column('subject', sa.String(300), nullable=False),
        sa.Column('status', sa.String(8), nullable=False),
        sa.Column('impressions', sa.BigInteger(), nullable=True),
        sa.Column('clicks', sa.BigInteger(), nullable=True),
        sa.Column('ctr', sa.Float(), nullable=True),
        sa.Column('position', sa.Float(), nullable=True),
        sa.Column('state', sa.String(16), nullable=True),
        sa.Column('period_from', sa.Date(), nullable=True),
        sa.Column('period_to', sa.Date(), nullable=True),
        sa.Column('fetched_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('attempted_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('error', sa.String(32), nullable=True),
        sa.CheckConstraint("source IN ('google_search', 'yandex_index')", name='ck_article_result_source'),
        sa.CheckConstraint("span IN ('after7', 'after28', 'before7', 'before28', 'index')",
                           name='ck_article_result_span'),
        sa.CheckConstraint("status IN ('ok', 'no_rows', 'error')", name='ck_article_result_status'),
        sa.CheckConstraint("(status = 'error') = (error IS NOT NULL)", name='ck_article_result_error'),
        sa.CheckConstraint("(source = 'yandex_index') = (span = 'index')", name='ck_article_result_span_source'),
        sa.CheckConstraint("status <> 'ok' OR source <> 'google_search' OR (impressions IS NOT NULL"
                           " AND clicks IS NOT NULL)", name='ck_article_result_google_ok'),
        sa.CheckConstraint("status <> 'ok' OR source <> 'yandex_index' OR state IN ('in_search', 'not_in_search')",
                           name='ck_article_result_index_ok'),
        sa.CheckConstraint("status = 'ok' OR (impressions IS NULL AND clicks IS NULL AND ctr IS NULL"
                           " AND position IS NULL AND state IS NULL)", name='ck_article_result_empty'),
    )
    op.create_index('ix_article_result_client', 'article_result', ['client_id'])


def downgrade() -> None:
    op.drop_index('ix_article_result_client', table_name='article_result')
    op.drop_table('article_result')
