"""Сайт клиента: отметка, что цели-заявки Метрики взял сервер, а не человек (Issue #2005).

Только добавляющая: одна колонка, NULL у всех прежних строк (их выбор делал человек), прежний код о ней не знает.
Значение: отпечаток взятого набора целей или причина, почему брать нечего (echo_api.lead_goals.state).

Revision ID: 0191
Revises: 0190
Create Date: 2026-12-29
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0191'
down_revision: Union[str, Sequence[str], None] = '0190'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('site', sa.Column('lead_goals_auto', sa.String(16), nullable=True))


def downgrade() -> None:
    op.drop_column('site', 'lead_goals_auto')
