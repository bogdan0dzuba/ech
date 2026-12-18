"""Замеры скорости PageSpeed Insights по страницам сайта клиента (Issue #38).

НОМЕР-ЗАГЛУШКА: 0098 и родитель 0097 поставлены исполнителем на момент подготовки (голова main 0b4c36b). Номер
назначает координатор; перед слиянием номер и down_revision сверяются с main, голова alembic должна быть одна
(docs/COORDINATION.md, раздел 6).

Только расширяющая: одна новая таблица site_speed_run, существующие не меняются (site_metric уже допускает источник
speed). Строка на клиента, адрес, стратегию (mobile, desktop) и день замера: оценка performance, LCP, CLS, TBT, INP,
полевые данные из loadingExperience ответа PSI и провалившиеся аудиты Lighthouse с важностью. Ответ PSI целиком не
хранится. ON DELETE CASCADE от клиента (удаление данных клиента убирает и замеры).
Откат: таблица удаляется; числа главной в site_metric и ее история остаются, замеры по страницам и аудиты теряются.

Revision ID: 0098
Revises: 0097
Create Date: 2026-12-18
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0098'
down_revision: Union[str, Sequence[str], None] = '0097'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('site_speed_run',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('client_id', sa.Uuid(), nullable=False),
    sa.Column('url', sa.String(length=2048), nullable=False),
    sa.Column('strategy', sa.String(length=7), nullable=False),
    sa.Column('day', sa.Date(), nullable=False),
    sa.Column('fetched_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('status', sa.String(length=5), nullable=False),
    sa.Column('error', sa.String(length=32), nullable=True),
    sa.Column('score', sa.SmallInteger(), nullable=True),
    sa.Column('lcp_ms', sa.Integer(), nullable=True),
    sa.Column('cls', sa.Float(), nullable=True),
    sa.Column('tbt_ms', sa.Integer(), nullable=True),
    sa.Column('inp_ms', sa.Integer(), nullable=True),
    sa.Column('field', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=True),
    sa.Column('audits', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=True),
    sa.CheckConstraint("(status = 'error') = (error IS NOT NULL)", name='ck_site_speed_run_error'),
    sa.CheckConstraint('score IS NULL OR score BETWEEN 0 AND 100', name='ck_site_speed_run_score'),
    sa.CheckConstraint("status IN ('ok', 'error')", name='ck_site_speed_run_status'),
    sa.CheckConstraint("strategy IN ('mobile', 'desktop')", name='ck_site_speed_run_strategy'),
    sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('client_id', 'url', 'strategy', 'day', name='uq_site_speed_run_day')
    )
    op.create_index('ix_site_speed_run_client_day', 'site_speed_run', ['client_id', 'day'], unique=False)


def downgrade() -> None:
    op.drop_index('ix_site_speed_run_client_day', table_name='site_speed_run')
    op.drop_table('site_speed_run')
