"""Сайт клиента: цели Метрики, которые клиент считает заявками (Issue #603, решение 138 предв.).

Только расширяющая: две колонки, допускающие NULL. lead_goal_ids это список номеров целей счетчика (JSONB),
lead_goals_counter это счетчик, для которого выбор сделан; выбор действует, только пока он равен site.metrika_counter_id
(смена счетчика его сбрасывает в той же транзакции, а чтение дополнительно сверяет номера). NULL = «цели заявок не
выбраны». Прежний код колонок не знает и с ними работает; новые ключи чисел источника goals он не читает
(docs/DECISIONS.md, решение 138, раздел «Откат релиза»).

Номер 0051 и родитель предварительные: 0049 занята историей чисел (Issue #602, PR #644, влит),
0050 занята индексом по карте сайта (PR #649, влит);
перед слиянием `down_revision` ставится на голову main (docs/COORDINATION.md, раздел 6).
Откат: колонки удаляются (выбор целей придется сделать заново).

Revision ID: 0051
Revises: 0050
Create Date: 2026-12-16
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0051'
down_revision: Union[str, Sequence[str], None] = '0050'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('site', sa.Column('lead_goal_ids',
                                    sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'),
                                    nullable=True))
    op.add_column('site', sa.Column('lead_goals_counter', sa.BigInteger(), nullable=True))


def downgrade() -> None:
    # destructive-ok: колонки выбора целей-заявок; выбор клиент делает заново (данные Метрики не затрагиваются)
    op.drop_column('site', 'lead_goals_counter')
    op.drop_column('site', 'lead_goal_ids')
