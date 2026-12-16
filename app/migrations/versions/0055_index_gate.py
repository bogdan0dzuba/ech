"""Калитка выпуска по индексации: таблица index_gate (Issue #609, B7.16, решение 147).

Только расширяющая: новая таблица, строка на клиента; существующие таблицы не меняются. Прежний код (откат релиза)
таблицу не читает. Публикатор ее не читает и в новой версии: калитка только сигналит команде, паузу ставит человек
(решение 35). Откат (downgrade) удаляет таблицу: в ней только пороги, итог последнего расчета и флаг оповещения,
итог пересчитается следующим суточным прогоном, пороги клиента придется задать заново.

Номер 0055 и родитель 0054 закреплены координатором 16.12.2026 (голова main 0054 из PR 667; следующие PR берут 0056
и дальше). Голова должна быть ровно одна (docs/COORDINATION.md, раздел 6).

Revision ID: 0055
Revises: 0054
Create Date: 2026-12-16
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0055'
down_revision: Union[str, Sequence[str], None] = '0054'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'index_gate',
        sa.Column('client_id', sa.Uuid(), nullable=False),
        sa.Column('enabled', sa.Boolean(), server_default='false', nullable=False),
        sa.Column('min_share', sa.SmallInteger(), nullable=True),
        sa.Column('min_pages', sa.SmallInteger(), nullable=True),
        sa.Column('state', sa.String(length=12), nullable=True),
        sa.Column('reason', sa.String(length=16), nullable=True),
        sa.Column('sample', sa.SmallInteger(), nullable=True),
        sa.Column('in_search', sa.SmallInteger(), nullable=True),
        sa.Column('no_data', sa.SmallInteger(), nullable=True),
        sa.Column('evaluated_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('closed_since', sa.DateTime(timezone=True), nullable=True),
        sa.Column('alert_pending', sa.Boolean(), server_default='false', nullable=False),
        sa.Column('alert_kind', sa.String(length=12), nullable=True),
        sa.Column('alert_tries', sa.SmallInteger(), server_default='0', nullable=False),
        sa.Column('alert_sent_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('alert_sample', sa.SmallInteger(), nullable=True),
        sa.Column('alert_in_search', sa.SmallInteger(), nullable=True),
        sa.Column('alert_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('updated_by', sa.Uuid(), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint('min_share IS NULL OR min_share BETWEEN 1 AND 100', name='ck_index_gate_share'),
        sa.CheckConstraint('min_pages IS NULL OR min_pages BETWEEN 5 AND 100', name='ck_index_gate_pages'),
        sa.CheckConstraint("state IS NULL OR state IN ('open', 'closed', 'insufficient')", name='ck_index_gate_state'),
        sa.CheckConstraint("alert_kind IS NULL OR alert_kind IN ('closed', 'reopened')",
                           name='ck_index_gate_alert_kind'),
        sa.CheckConstraint('alert_pending IS FALSE OR alert_kind IS NOT NULL', name='ck_index_gate_alert'),
        sa.CheckConstraint("state IS NULL OR state <> 'closed' OR closed_since IS NOT NULL",
                           name='ck_index_gate_closed'),
        sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['updated_by'], ['app_user.id'], ondelete='SET NULL', name='fk_index_gate_updated_by'),
        sa.PrimaryKeyConstraint('client_id'),
    )


def downgrade() -> None:
    op.drop_table('index_gate')
