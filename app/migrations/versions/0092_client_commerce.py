"""Тариф клиента без новой финансовой системы (решение 945, поручение владельца 18.12.2026 по разделу «Клиенты»).

Только расширяющая: новые колонки со значениями по умолчанию и новая таблица; прежние строки остаются допустимыми и
значат то же, что раньше (пакет `paid` без цены и без явной даты окончания, клиент не внутренний).
- service_plan.price_minor: цена тарифа в месяц в копейках (null: не задана);
- service_package.kind (paid, trial, free), price_minor (только у paid), ends_on (последний день, если задан датой),
  note (индивидуальные условия словами);
- client.internal: внутренний проект компании, не входит в выручку;
- membership.last_active_at: последняя активность человека в кабинете этого клиента (только его собственные запросы);
- service_package_event: история изменений тарифа клиента для раздела «finance».
Откат удаляет таблицу истории и колонки: история изменений, цены и отметки внутренних проектов теряются (прежний код
их не читает).

Номер 0092, родитель 0088 (голова main 18.12.2026 15:00 UTC). 0089 (автопубликация) и 0091 («О компании») заняты
открытыми PR: перед слиянием номер и down_revision сверяются с main, голова должна быть ровно одна
(docs/COORDINATION.md, раздел 6). Следом идет 0093 (контакты клиента).

Revision ID: 0092
Revises: 0088
Create Date: 2026-12-18
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0092'
down_revision: Union[str, Sequence[str], None] = '0088'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

EVENT_ACTIONS = ("assign", "replace", "extend", "end", "suspend", "resume", "close", "internal_on", "internal_off")


def upgrade() -> None:
    op.add_column('service_plan', sa.Column('price_minor', sa.BigInteger(), nullable=True))
    op.create_check_constraint('ck_service_plan_price', 'service_plan',
                               'price_minor IS NULL OR price_minor BETWEEN 1 AND 100000000000')

    op.add_column('service_package', sa.Column('kind', sa.String(8), nullable=False, server_default='paid'))
    op.add_column('service_package', sa.Column('price_minor', sa.BigInteger(), nullable=True))
    op.add_column('service_package', sa.Column('ends_on', sa.Date(), nullable=True))
    op.add_column('service_package', sa.Column('note', sa.String(500), nullable=True))
    op.create_check_constraint('ck_service_package_kind', 'service_package', "kind IN ('paid', 'trial', 'free')")
    op.create_check_constraint('ck_service_package_price', 'service_package',
                               "price_minor IS NULL OR (kind = 'paid' AND price_minor BETWEEN 1 AND 100000000000)")
    op.create_check_constraint('ck_service_package_ends', 'service_package', 'ends_on IS NULL OR ends_on >= started_on')
    op.create_check_constraint('ck_service_package_trial_ends', 'service_package',
                               "kind <> 'trial' OR ends_on IS NOT NULL")

    op.add_column('client', sa.Column('internal', sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column('membership', sa.Column('last_active_at', sa.DateTime(timezone=True), nullable=True))

    op.create_table(
        'service_package_event',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('client_id', sa.Uuid(), sa.ForeignKey('client.id', ondelete='CASCADE'), nullable=False),
        sa.Column('package_id', sa.Uuid(), sa.ForeignKey('service_package.id', ondelete='SET NULL'), nullable=True),
        sa.Column('action', sa.String(16), nullable=False),
        sa.Column('detail', postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column('reason', sa.String(500), nullable=True),
        sa.Column('actor_id', sa.Uuid(), sa.ForeignKey('app_user.id', ondelete='SET NULL'), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("action IN (%s)" % ", ".join(f"'{a}'" for a in EVENT_ACTIONS),
                           name='ck_service_package_event_action'),
    )
    op.create_index('ix_service_package_event_client', 'service_package_event', ['client_id', 'created_at'])


def downgrade() -> None:
    op.drop_index('ix_service_package_event_client', table_name='service_package_event')
    op.drop_table('service_package_event')
    op.drop_column('membership', 'last_active_at')
    op.drop_column('client', 'internal')
    for name in ('ck_service_package_trial_ends', 'ck_service_package_ends', 'ck_service_package_price',
                 'ck_service_package_kind'):
        op.drop_constraint(name, 'service_package', type_='check')
    for column in ('note', 'ends_on', 'price_minor', 'kind'):
        op.drop_column('service_package', column)
    op.drop_constraint('ck_service_plan_price', 'service_plan', type_='check')
    op.drop_column('service_plan', 'price_minor')
