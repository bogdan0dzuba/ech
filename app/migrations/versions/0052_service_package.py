"""Тарифы и пакет услуги клиента: оплаченный объем статей (Issue #601, B14.5, решение 143 предв.).

Только расширяющая: две новые таблицы, существующие не меняются.
- service_plan: справочник тарифов (статей в месяц, срок в месяцах), данные компании без client_id;
- service_package: пакет клиента с копией условий тарифа на момент назначения, датой начала работы и остатком,
  перенесенным из прежнего пакета; не больше одного открытого пакета на клиента (частичный уникальный индекс).
Счетчики по месяцам в базе не хранятся: их считает приложение по статьям и публикациям.
Номер 0052 предварительный (после 0051 PR 645); перед слиянием `down_revision` сверяется с головой main
(docs/COORDINATION.md, раздел 6).
Откат релиза (код без таблиц): строки остаются в базе. Откат миграции (downgrade): таблицы удаляются, потолок плана
месяца возвращается к ручному `client.strategy_month_articles`, назначенные тарифы и пакеты теряются.

Revision ID: 0052
Revises: 0051
Create Date: 2026-12-16
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0052'
down_revision: Union[str, Sequence[str], None] = '0051'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('service_plan',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('title', sa.String(length=80), nullable=False),
    sa.Column('articles_per_month', sa.SmallInteger(), nullable=False),
    sa.Column('term_months', sa.SmallInteger(), nullable=False),
    sa.Column('active', sa.Boolean(), server_default='true', nullable=False),
    sa.Column('created_by', sa.Uuid(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint('articles_per_month BETWEEN 1 AND 60', name='ck_service_plan_articles'),
    sa.CheckConstraint('term_months BETWEEN 1 AND 36', name='ck_service_plan_term'),
    sa.ForeignKeyConstraint(['created_by'], ['app_user.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('title', name='uq_service_plan_title')
    )
    op.create_table('service_package',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('client_id', sa.Uuid(), nullable=False),
    sa.Column('plan_id', sa.Uuid(), nullable=True),
    sa.Column('plan_title', sa.String(length=80), nullable=False),
    sa.Column('articles_per_month', sa.SmallInteger(), nullable=False),
    sa.Column('term_months', sa.SmallInteger(), nullable=False),
    sa.Column('started_on', sa.Date(), nullable=False),
    sa.Column('opening_balance', sa.SmallInteger(), server_default='0', nullable=False),
    sa.Column('created_by', sa.Uuid(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('closed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('closed_reason', sa.String(length=16), nullable=True),
    sa.CheckConstraint(
        "closed_reason IS NULL OR closed_reason IN ('replaced', 'ended')", name='ck_service_package_reason'),
    sa.CheckConstraint('(closed_at IS NULL) = (closed_reason IS NULL)', name='ck_service_package_closed'),
    sa.CheckConstraint('articles_per_month BETWEEN 1 AND 60', name='ck_service_package_articles'),
    sa.CheckConstraint('opening_balance BETWEEN 0 AND 2160', name='ck_service_package_opening'),
    sa.CheckConstraint('term_months BETWEEN 1 AND 36', name='ck_service_package_term'),
    sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['created_by'], ['app_user.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['plan_id'], ['service_plan.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_service_package_client', 'service_package', ['client_id', 'started_on'], unique=False)
    op.create_index('ux_service_package_open', 'service_package', ['client_id'], unique=True,
                    postgresql_where=sa.text('closed_at IS NULL'))


def downgrade() -> None:
    op.drop_index('ux_service_package_open', table_name='service_package',
                  postgresql_where=sa.text('closed_at IS NULL'))
    op.drop_index('ix_service_package_client', table_name='service_package')
    op.drop_table('service_package')
    op.drop_table('service_plan')
