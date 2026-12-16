"""Показы и клики Яндекса по вышедшей статье: дни мониторинга запросов Вебмастера (Issue #608, решение 154).

Расширяющая:
- yandex_qa_day: день мониторинга запросов клиента, прочитанный целиком, возраст дня в этом чтении и суммы сайта;
- article_search_day: показы, клики и позиция адреса нашей статьи за день из того же чтения;
- article_result: список источников расширен значением yandex_search (отрезки after7 и after28) и две проверки
  для него; прежние строки и прежний код не затронуты.
Номер 0059 и решение 154 назначил координатор (очередь: PR 678 = 0055 влит, 683 = 0056, 680 = 0057,
684 = 0058); родитель сейчас голова main 0055, в момент слияния `down_revision` ставится на голову main
(docs/COORDINATION.md, раздел 6).
Откат релиза (код без таблиц): строки остаются в базе, прежний код их не читает. Откат миграции (downgrade): таблицы
дней удаляются, строки article_result источника yandex_search стираются.

Revision ID: 0059
Revises: 0055
Create Date: 2026-12-16
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0059'
down_revision: Union[str, Sequence[str], None] = '0055'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OLD = "source IN ('google_search', 'yandex_index')"
NEW = "source IN ('google_search', 'yandex_index', 'yandex_search')"


def upgrade() -> None:
    op.create_table(
        'yandex_qa_day',
        sa.Column('client_id', sa.Uuid(), sa.ForeignKey('client.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('day', sa.Date(), primary_key=True),
        sa.Column('subject', sa.String(300), nullable=False),
        sa.Column('read_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('read_age', sa.SmallInteger(), nullable=False),
        sa.Column('impressions', sa.BigInteger(), nullable=True),  # NULL: суммы неполные (неверная чужая строка)
        sa.Column('clicks', sa.BigInteger(), nullable=True),
        sa.CheckConstraint('read_age >= 0 AND read_age < 60', name='ck_yandex_qa_day_age'),
        sa.CheckConstraint('impressions >= 0 AND clicks >= 0', name='ck_yandex_qa_day_counts'),
        sa.CheckConstraint('(impressions IS NULL) = (clicks IS NULL)', name='ck_yandex_qa_day_sums'),
    )
    op.create_table(
        'article_search_day',
        sa.Column('publication_id', sa.Uuid(), sa.ForeignKey('publication.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('day', sa.Date(), primary_key=True),
        sa.Column('client_id', sa.Uuid(), sa.ForeignKey('client.id', ondelete='CASCADE'), nullable=False),
        sa.Column('subject', sa.String(300), nullable=False),
        sa.Column('impressions', sa.BigInteger(), nullable=False),
        sa.Column('clicks', sa.BigInteger(), nullable=False),
        sa.Column('position', sa.Float(), nullable=True),
        sa.Column('read_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint('impressions >= 0 AND clicks >= 0', name='ck_article_search_day_counts'),
        sa.CheckConstraint('position IS NULL OR position >= 1', name='ck_article_search_day_position'),
    )
    op.create_index('ix_article_search_day_client_day', 'article_search_day', ['client_id', 'day'])
    # destructive-ok: только расширение списка допустимых источников article_result (yandex_search) и две новые
    # проверки, которым прежние строки удовлетворяют (источника yandex_search в них нет); прежний код не меняется.
    op.drop_constraint('ck_article_result_source', 'article_result', type_='check')
    op.create_check_constraint('ck_article_result_source', 'article_result', NEW)
    op.create_check_constraint('ck_article_result_yandex_ok', 'article_result',
                               "status <> 'ok' OR source <> 'yandex_search' OR (impressions IS NOT NULL"
                               " AND clicks IS NOT NULL)")
    op.create_check_constraint('ck_article_result_yandex_span', 'article_result',
                               "source <> 'yandex_search' OR span IN ('after7', 'after28')")


def downgrade() -> None:
    op.execute("DELETE FROM article_result WHERE source = 'yandex_search'")
    op.drop_constraint('ck_article_result_yandex_span', 'article_result', type_='check')
    op.drop_constraint('ck_article_result_yandex_ok', 'article_result', type_='check')
    op.drop_constraint('ck_article_result_source', 'article_result', type_='check')
    op.create_check_constraint('ck_article_result_source', 'article_result', OLD)
    op.drop_index('ix_article_search_day_client_day', table_name='article_search_day')
    op.drop_table('article_search_day')
    op.drop_table('yandex_qa_day')
