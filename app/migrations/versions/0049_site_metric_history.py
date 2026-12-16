"""История чисел источника по дням: таблица site_metric_history (Issue #602, решение 135 предв.).

Только расширяющая: новая таблица, site_metric и прежний код не меняются (прежний код при откате релиза историю
просто не пишет: в ряду будет пропуск, а не неверное число). Начальное заполнение: по строке на клиента и источник
из нынешних чисел site_metric (у строки есть data), день считается как в site_health.history_day: конец периода
чисел, у источников без периода дата получения, по Москве. Номер 0049 предварительный: перед слиянием `down_revision`
ставится на голову main (docs/COORDINATION.md, раздел 6).
Откат: таблица удаляется (теряется только история; нынешние числа в site_metric не затрагиваются).

Revision ID: 0049
Revises: 0048
Create Date: 2026-12-16
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0049'
down_revision: Union[str, Sequence[str], None] = '0048'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# источники с периодом (site_health.SOURCES, "period": True): их точка это сумма за окно сборщика
WINDOWED = "('search', 'goals', 'google_search', 'google_traffic')"
SOURCES = "source IN ('speed', 'indexing', 'search', 'goals', 'google_search', 'google_traffic', 'diagnostics')"


def upgrade() -> None:
    op.create_table('site_metric_history',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('client_id', sa.Uuid(), nullable=False),
    sa.Column('source', sa.String(length=16), nullable=False),
    sa.Column('subject', sa.String(length=300), nullable=False),
    sa.Column('day', sa.Date(), nullable=False),
    sa.Column('grain', sa.String(length=8), nullable=False),
    sa.Column('origin', sa.String(length=10), server_default='observed', nullable=False),
    sa.Column('data', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.Column('period_from', sa.DateTime(timezone=True), nullable=True),
    sa.Column('period_to', sa.DateTime(timezone=True), nullable=True),
    sa.Column('fetched_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint(SOURCES, name='ck_site_metric_history_source'),
    sa.CheckConstraint("grain IN ('window', 'day', 'snapshot')", name='ck_site_metric_history_grain'),
    sa.CheckConstraint("origin IN ('observed', 'backfilled')", name='ck_site_metric_history_origin'),
    sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('client_id', 'source', 'subject', 'grain', 'day', name='uq_site_metric_history_day')
    )
    # первая точка ряда из нынешних чисел: строка со сбоем, но с прежними числами того же объекта, тоже годится
    # (data и fetched_at у нее от последнего удачного сбора). Москва: фиксированные +03:00, как MSK в коде; именно
    # INTERVAL: строка '+03:00' в AT TIME ZONE читается по POSIX с обратным знаком (UTC-3) и сдвинула бы день.
    op.execute(
        "INSERT INTO site_metric_history (client_id, source, subject, day, grain, origin, data, period_from, "
        "period_to, fetched_at) "
        "SELECT client_id, source, subject, (COALESCE(period_to, fetched_at) AT TIME ZONE INTERVAL '+03:00')::date, "
        "CASE WHEN source IN %s THEN 'window' ELSE 'snapshot' END, 'observed', "
        "data, period_from, period_to, fetched_at FROM site_metric WHERE data IS NOT NULL" % WINDOWED
    )


def downgrade() -> None:
    op.drop_table('site_metric_history')
