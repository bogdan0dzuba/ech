"""Потолок статей в месяц из тарифа, исключение с причиной (PR #825, задача З3 docs/CLIENT-PIPELINE.md).

Только расширяющая. client: strategy_month_override (1-60), strategy_month_override_reason (до 500 знаков),
strategy_month_override_at, strategy_month_override_by (пользователь, SET NULL); CHECK ck_client_month_override:
число, причина (не пустая) и время задаются вместе или все пусты.
Прежний столбец strategy_month_articles остается в таблице (код его не читает; set_month пишет в него зеркало
исключения для отката релиза; стирается при удалении данных клиента).

Перенос данных: ручное число переходит в исключение с причиной «задано вручную до тарифов» и признаком
strategy_month_override_legacy только у клиентов, у которых оно действовало на момент миграции: нет открытого и уже
начавшегося пакета тарифа (прежний month_cap брал пакет, а не ручное число). Перенесенное число ведет себя как прежнее
ручное (решение 145): действует, пока нет начавшегося пакета, и уступает тарифу, когда пакет начался; исключением,
которое сильнее тарифа, оно становится только решением админа с причиной (сохранение сбрасывает признак). Число клиента
с действующим пакетом не переносится: оно не действовало.

Откат релиза ниже этого: прежний код читает strategy_month_articles (set_month зеркалит в него исключение, снятое
зеркалится пустым), но берет его только пока нет начавшегося пакета: при начавшемся тарифе прежний код берет тариф,
исключение сильнее тарифа после отката не действует. downgrade копирует исключение в strategy_month_articles и
удаляет новые столбцы.

Номер 0077, родитель 0076 (голова main на 17.12.2026 12:30 UTC, PR #819). Перед слиянием родитель = голова main на
момент слияния, голова одна (docs/COORDINATION.md, раздел 6).

Revision ID: 0077
Revises: 0076
Create Date: 2026-12-17
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0077'
down_revision: Union[str, Sequence[str], None] = '0076'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

LEGACY_REASON = "задано вручную до тарифов"


def upgrade() -> None:
    op.add_column('client', sa.Column('strategy_month_override', sa.SmallInteger(), nullable=True))
    op.add_column('client', sa.Column('strategy_month_override_reason', sa.String(length=500), nullable=True))
    op.add_column('client', sa.Column('strategy_month_override_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('client', sa.Column('strategy_month_override_by', sa.Uuid(), nullable=True))
    op.add_column('client', sa.Column('strategy_month_override_legacy', sa.Boolean(), server_default='false',
                                      nullable=False))
    op.create_foreign_key('fk_client_month_override_by', 'client', 'app_user', ['strategy_month_override_by'], ['id'],
                          ondelete='SET NULL')
    op.create_check_constraint('ck_client_month_override_range', 'client',
                               'strategy_month_override IS NULL OR strategy_month_override BETWEEN 1 AND 60')
    # перенос: только там, где ручное число действовало (нет открытого и начавшегося пакета), по часам Москвы
    op.execute(sa.text(
        "UPDATE client SET strategy_month_override = strategy_month_articles, "
        "strategy_month_override_reason = :reason, strategy_month_override_at = now(), "
        "strategy_month_override_legacy = true "
        "WHERE strategy_month_articles IS NOT NULL AND NOT EXISTS (SELECT 1 FROM service_package p "
        "WHERE p.client_id = client.id AND p.closed_at IS NULL "
        "AND p.started_on <= (now() AT TIME ZONE 'Europe/Moscow')::date)").bindparams(reason=LEGACY_REASON))
    op.create_check_constraint(
        'ck_client_month_override', 'client',
        '(strategy_month_override IS NULL AND strategy_month_override_reason IS NULL '
        'AND strategy_month_override_at IS NULL) OR (strategy_month_override IS NOT NULL '
        'AND strategy_month_override_reason IS NOT NULL AND length(btrim(strategy_month_override_reason)) > 0 '
        'AND strategy_month_override_at IS NOT NULL)')


def downgrade() -> None:
    op.execute(sa.text("UPDATE client SET strategy_month_articles = strategy_month_override "
                       "WHERE strategy_month_override IS NOT NULL"))
    op.drop_constraint('ck_client_month_override', 'client', type_='check')
    op.drop_constraint('ck_client_month_override_range', 'client', type_='check')
    op.drop_constraint('fk_client_month_override_by', 'client', type_='foreignkey')
    op.drop_column('client', 'strategy_month_override_legacy')
    op.drop_column('client', 'strategy_month_override_by')
    op.drop_column('client', 'strategy_month_override_at')
    op.drop_column('client', 'strategy_month_override_reason')
    op.drop_column('client', 'strategy_month_override')
