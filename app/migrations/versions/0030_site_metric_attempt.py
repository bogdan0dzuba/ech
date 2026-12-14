"""Здоровье сайта: время попытки сбора и строгая проверка кода сбоя (Issue #289, замечания приемок PR 276).

Только расширяющая. Колонка attempted_at (когда начался прогон сборщика) нужна, чтобы сбой и успех сравнивались по
времени попытки, а не по дате данных: иначе более старый успех мог перекрыть более новый сбой того же объекта.
Колонка NOT NULL со значением по умолчанию now(): прежний код (откат релиза) пишет без нее и остается рабочим.
Существующие строки получают attempted_at = fetched_at. Проверка «status = ok означает error IS NULL» добавляется после
очистки такой строки (сборщиков еще нет, строк в базе нет). Выкат только после копии базы вне сервера (#18).
Номер 0030 назначен координатором (0025-0029 заняты другими PR); down_revision на слиянии выставляется на текущую
голову main, головы должно быть ровно одна (docs/COORDINATION.md, раздел 6).

Revision ID: 0030
Revises: 0024
Create Date: 2026-12-14
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0030'
down_revision: Union[str, Sequence[str], None] = '0024'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('site_metric', sa.Column('attempted_at', sa.DateTime(timezone=True), nullable=False,
                                           server_default=sa.text('now()')))
    op.execute("UPDATE site_metric SET attempted_at = fetched_at")
    op.execute("UPDATE site_metric SET error = NULL WHERE status = 'ok' AND error IS NOT NULL")
    op.create_check_constraint('ck_site_metric_ok_no_error', 'site_metric', "status = 'error' OR error IS NULL")


def downgrade() -> None:
    op.drop_constraint('ck_site_metric_ok_no_error', 'site_metric', type_='check')
    op.drop_column('site_metric', 'attempted_at')
