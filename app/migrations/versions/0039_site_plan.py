"""План оптимизации сайта клиента: последний запуск и его результат (Issue #364, решение 96).

Только расширяющая: одна новая таблица site_plan (одна строка на клиента), существующие таблицы и код не затрагиваются.
Откат удаляет таблицу вместе с последними планами: план строится заново кнопкой в кабинете, ничего невосстановимого
в таблице нет. Номер миграции и родитель назначаются при слиянии по очереди Issue 181.

Revision ID: 0039
Revises: 0038
Create Date: 2026-12-15
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0039'
down_revision: Union[str, Sequence[str], None] = '0038'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'site_plan',
        sa.Column('client_id', sa.Uuid(), sa.ForeignKey('client.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('host', sa.String(255), nullable=False),
        sa.Column('site_url', sa.String(255), nullable=False),
        sa.Column('started_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('running', sa.Boolean(), nullable=False, server_default=sa.text('false')),
        sa.Column('result', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'),
                  nullable=True),
    )
    op.create_index('ix_site_plan_host', 'site_plan', ['host'])


def downgrade() -> None:
    op.drop_index('ix_site_plan_host', table_name='site_plan')
    op.drop_table('site_plan')
