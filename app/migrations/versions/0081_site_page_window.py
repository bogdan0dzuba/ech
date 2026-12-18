"""Страницы сайта по данным Метрики за период (решение 872, вкладка «Страницы и статьи» раздела «Аналитика»).

Только расширяющая. site_page_window: одна строка на клиента и период (28, 90, start) со снимком нынешнего и прежнего
окна: страницы входа визитов без роботов, визиты из поиска и заявки по каждой странице (до 500 страниц, остальные
одним числом). Адрес страницы без параметров запроса (кроме номера записи WordPress) и без схемы, сегмент пути с почтой,
номером или ключом заменен на «*»: ни меток, ни данных посетителей. Пишет сборщик Метрики (echo_api.site_pages.refresh).

Номер 0081, родитель 0080 (голова main на 18.12.2026 09:14 UTC, PR #864). Перед слиянием
родитель = голова main на момент слияния, голова одна (docs/COORDINATION.md, раздел 6).
Откат: таблица удаляется; снимки соберутся заново ближайшим сбором Метрики после повторного выката.

Revision ID: 0081
Revises: 0080
Create Date: 2026-12-18
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0081'
down_revision: Union[str, Sequence[str], None] = '0080'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('site_page_window',
    sa.Column('client_id', sa.Uuid(), nullable=False),
    sa.Column('period', sa.String(length=8), nullable=False),
    sa.Column('site_id', sa.Uuid(), nullable=False),
    sa.Column('subject', sa.String(length=300), nullable=False),
    sa.Column('status', sa.String(length=8), nullable=False),
    sa.Column('error', sa.String(length=48), nullable=True),
    sa.Column('first_day', sa.Date(), nullable=True),
    sa.Column('last_day', sa.Date(), nullable=True),
    sa.Column('prev_first', sa.Date(), nullable=True),
    sa.Column('prev_last', sa.Date(), nullable=True),
    sa.Column('data', sa.JSON(none_as_null=True).with_variant(postgresql.JSONB(none_as_null=True,
                                                                               astext_type=sa.Text()), 'postgresql'),
              nullable=True),
    sa.Column('leads_set', sa.BigInteger(), nullable=True),
    sa.Column('fetched_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('tried_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("period IN ('28', '90', 'start')", name='ck_site_page_window_period'),
    sa.CheckConstraint("status IN ('ok', 'error', 'skipped')", name='ck_site_page_window_status'),
    sa.CheckConstraint("(status = 'ok') = (error IS NULL)", name='ck_site_page_window_error'),
    sa.CheckConstraint("status <> 'ok' OR (data IS NOT NULL AND first_day IS NOT NULL AND last_day IS NOT NULL)",
                       name='ck_site_page_window_data'),
    sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['site_id', 'client_id'], ['site.id', 'site.client_id'],
                            name='fk_site_page_window_site', ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('client_id', 'period')
    )


def downgrade() -> None:
    op.drop_table('site_page_window')
