"""Публикатор: выбор клиентов с готовой работой и курсор обхода (Issue #380, A-SCALE-01, решение 89).

Расширяющая: столбец publisher_guard.client_cursor (пусто = обход с начала) и частичный индекс publication
(client_id, channel) только по открытым строкам (pending, unknown; режим auto). Опубликованных строк со временем
большинство, открытых единицы: выборка клиентов с работой идет по маленькому индексу, а не по всей таблице. Старый код
столбец и индекс не знает и работает как раньше. Откат удаляет оба без потери данных (курсор только подсказка порядка).

Revision ID: 0036
Revises: 0035
Create Date: 2026-12-15
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0036'
# номер следующий свободный по main (решение 89); перед слиянием сверить с main (COORDINATION.md, раздел 6)
down_revision: Union[str, Sequence[str], None] = '0035'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('publisher_guard', sa.Column('client_cursor', sa.Uuid(), nullable=True))
    op.create_index('ix_publication_open', 'publication', ['client_id', 'channel'], unique=False,
                    postgresql_where=sa.text("status IN ('pending', 'unknown') AND mode = 'auto'"))


def downgrade() -> None:
    op.drop_index('ix_publication_open', table_name='publication',
                  postgresql_where=sa.text("status IN ('pending', 'unknown') AND mode = 'auto'"))
    op.drop_column('publisher_guard', 'client_cursor')
