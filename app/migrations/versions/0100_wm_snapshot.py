"""Подробности Яндекс Вебмастера клиента: снимки диагностики, событий страниц и внешних ссылок (Issue #973, этап 2).

Только расширяющая: одна новая таблица wm_snapshot, существующие не меняются. Строка на (client_id, kind), kind из
diagnostics, events, links_history, links_samples: последний снимок, host_id сайта Вебмастера, последняя попытка
(attempted_at), последний успех (fetched_at), status ok или error с кодом из закрытого списка сбоев, api_count (поле
count ответа Яндекса), truncated (прочитали не все по нашему пределу страниц), items JSONB (разобранные поля, не сырой
ответ). При ошибке прежний успех не обнуляется (items, fetched_at и api_count остаются). ON DELETE CASCADE от клиента.

Номер 0100 дал координатор, родитель 0099 (предложение формата статьи, голова main). Перед слиянием родитель = голова
main на момент слияния, голова одна (docs/COORDINATION.md, раздел 6).
Откат: таблица удаляется; снимки теряются, сборщик соберет их заново (числа источников site_metric не затронуты).

Revision ID: 0100
Revises: 0099
Create Date: 2026-12-19
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0100'
down_revision: Union[str, Sequence[str], None] = '0099'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('wm_snapshot',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('client_id', sa.Uuid(), nullable=False),
    sa.Column('host_id', sa.String(length=300), nullable=False),
    sa.Column('kind', sa.String(length=16), nullable=False),
    sa.Column('attempted_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('fetched_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('status', sa.String(length=5), nullable=False),
    sa.Column('error', sa.String(length=32), nullable=True),
    sa.Column('api_count', sa.BigInteger(), nullable=True),
    sa.Column('truncated', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('items', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=True),
    sa.CheckConstraint("(status = 'error') = (error IS NOT NULL)", name='ck_wm_snapshot_error'),
    sa.CheckConstraint("kind IN ('diagnostics', 'events', 'links_history', 'links_samples')",
                       name='ck_wm_snapshot_kind'),
    sa.CheckConstraint("status <> 'ok' OR fetched_at IS NOT NULL", name='ck_wm_snapshot_fetched'),
    sa.CheckConstraint("status IN ('ok', 'error')", name='ck_wm_snapshot_status'),
    sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('client_id', 'kind', name='uq_wm_snapshot_kind')
    )


def downgrade() -> None:
    op.drop_table('wm_snapshot')
