"""Популярные запросы Яндекс Вебмастера по сайту клиента (Issue #679, решение 153 предв.).

Только расширяющая: новая таблица wm_query (строка на клиента: последний снимок до 500 популярных запросов за 28
дней, только агрегаты), существующие таблицы не меняются. Пишет сборщик Вебмастера под флагом ECHO_WM_QUERIES
(по умолчанию выключен): до включения таблица пуста.
Номер 0061 по очереди координатора (0055-0060 у PR 678, 683, 680, 684, 690, 697); родитель 0055 (голова main
16.12) временный, пока соседи не влиты: перед слиянием down_revision ставится на голову main, голова должна
быть ровно одна (docs/COORDINATION.md, раздел 6).
Откат релиза (код без таблицы): строки остаются, их никто не читает. Откат миграции (downgrade): таблица удаляется,
снимки запросов теряются и собираются заново следующим прогоном после возврата.

Revision ID: 0061
Revises: 0055
Create Date: 2026-12-16
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0061'
down_revision: Union[str, Sequence[str], None] = '0055'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('wm_query',
    sa.Column('client_id', sa.Uuid(), nullable=False),
    sa.Column('host_id', sa.String(length=300), nullable=False),
    sa.Column('status', sa.String(length=8), nullable=False),
    sa.Column('error', sa.String(length=32), nullable=True),
    sa.Column('rows', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=True),
    sa.Column('total', sa.Integer(), nullable=True),
    sa.Column('dropped_pii', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('period_from', sa.Date(), nullable=True),
    sa.Column('period_to', sa.Date(), nullable=True),
    sa.Column('fetched_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('attempted_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("status IN ('ok', 'empty', 'error')", name='ck_wm_query_status'),
    sa.CheckConstraint("status <> 'error' OR error IS NOT NULL", name='ck_wm_query_error'),
    sa.CheckConstraint("status <> 'ok' OR rows IS NOT NULL", name='ck_wm_query_rows'),
    sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('client_id')
    )


def downgrade() -> None:
    # destructive-ok: откат удаляет только новую таблицу снимков запросов; их пересоберет сборщик
    op.drop_table('wm_query')
