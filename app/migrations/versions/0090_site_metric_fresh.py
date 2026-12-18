"""Оперативные числа (сегодня, вчера, 7 дней) в site_metric_history: grain fresh (решение 937, просьба владельца
18.12.2026: клиент видит визиты в Метрике, а в кабинете пустой экран).

Только расширяющая. Меняется один список допустимых значений: ck_site_metric_history_grain получает fresh. Колонок и
таблиц не добавляется, существующие строки остаются допустимыми, прежний код (откат релиза) строк fresh не пишет.
Строки fresh это предварительные числа последних 7 дней (echo_api.fresh_numbers): они заменяются целиком при каждом
обновлении и в периоды для анализа (grain day) не попадают.
Откат (downgrade) сначала удаляет строки fresh (прежней проверке они не подходят), потом возвращает прежний список:
оперативные числа пересоберутся при следующем открытии кабинета.

Номер 0090 и родитель предварительные (координатор: миграции после 0089). Перед слиянием номер и down_revision
сверяются с main, голова должна быть ровно одна (docs/COORDINATION.md, раздел 6).

Revision ID: 0090
Revises: 0086
Create Date: 2026-12-18
"""
from typing import Sequence, Union

from alembic import op

revision: str = '0090'
down_revision: Union[str, Sequence[str], None] = '0086'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OLD = "grain IN ('window', 'day', 'snapshot')"
NEW = "grain IN ('window', 'day', 'snapshot', 'fresh')"


def upgrade() -> None:
    # destructive-ok: только расширение списка допустимых grain (fresh) в ck_site_metric_history_grain; существующие
    # строки остаются допустимыми, старый код продолжает работать.
    op.drop_constraint('ck_site_metric_history_grain', 'site_metric_history', type_='check')
    op.create_check_constraint('ck_site_metric_history_grain', 'site_metric_history', NEW)


def downgrade() -> None:
    op.execute("DELETE FROM site_metric_history WHERE grain = 'fresh'")
    op.drop_constraint('ck_site_metric_history_grain', 'site_metric_history', type_='check')
    op.create_check_constraint('ck_site_metric_history_grain', 'site_metric_history', OLD)
