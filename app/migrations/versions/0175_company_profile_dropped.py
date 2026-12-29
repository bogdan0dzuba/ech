"""«О компании»: сколько блоков отбросило извлечение с сайта (Issue #1011, п. 3; решение 967, п. 13).

Только добавляющая: пустой столбец company_profile_run.dropped (причина и число, без текста сайта). Прежний код его не
знает. Откат удаляет столбец. Номер назначен координатором; родитель = голова main на момент слияния
(docs/COORDINATION.md, раздел 6).

Revision ID: 0175
Revises: 0168
Create Date: 2026-12-29
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0175'
down_revision: Union[str, Sequence[str], None] = '0168'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('company_profile_run',
                  sa.Column('dropped', sa.JSON().with_variant(postgresql.JSONB(), 'postgresql'), nullable=True))


def downgrade() -> None:
    op.drop_column('company_profile_run', 'dropped')
