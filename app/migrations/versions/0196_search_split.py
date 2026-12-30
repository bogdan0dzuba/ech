"""Запросы по названию компании отдельно от запросов об услугах (Issue #2055).

Только расширяющая: новая таблица search_split (строка на клиента, систему и период), существующие не меняются. Пишут
сборщики Google и Вебмастера, текстов запросов в ней нет.
Номер 0196: меньшие заняты открытыми PR; перед слиянием down_revision ставится на голову main.
Откат релиза (код без таблицы): строки остаются, их никто не читает. Откат миграции: таблица удаляется, числа соберет
заново следующий сбор (месяцы только последние два).

Revision ID: 0196
Revises: 0192
Create Date: 2026-12-29
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0196'
down_revision: Union[str, Sequence[str], None] = '0192'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('search_split',
    sa.Column('client_id', sa.Uuid(), nullable=False),
    sa.Column('system', sa.String(length=8), nullable=False),
    sa.Column('span', sa.String(length=8), nullable=False),
    sa.Column('subject', sa.String(length=300), nullable=False),
    sa.Column('status', sa.String(length=8), nullable=False),
    sa.Column('reason', sa.String(length=16), nullable=True),
    sa.Column('brand_shows', sa.BigInteger(), nullable=True),
    sa.Column('brand_clicks', sa.BigInteger(), nullable=True),
    sa.Column('other_shows', sa.BigInteger(), nullable=True),
    sa.Column('other_clicks', sa.BigInteger(), nullable=True),
    sa.Column('rule', sa.String(length=16), nullable=True),
    sa.Column('period_from', sa.Date(), nullable=False),
    sa.Column('period_to', sa.Date(), nullable=False),
    sa.Column('fetched_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("system IN ('yandex', 'google')", name='ck_search_split_system'),
    sa.CheckConstraint("status IN ('ok', 'no_data')", name='ck_search_split_status'),
    sa.CheckConstraint("status = 'ok' OR reason IS NOT NULL", name='ck_search_split_reason'),
    sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('client_id', 'system', 'span')
    )


def downgrade() -> None:
    # destructive-ok: откат удаляет только новую таблицу; числа соберет заново сборщик
    op.drop_table('search_split')
