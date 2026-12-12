"""Бесплатный аудит: прогресс обхода страниц (колонка audit_report.progress, Issue #200).

Только расширяющая: одна необязательная колонка JSONB, существующие строки и код не затрагиваются (старый код колонку не
читает и не пишет). Откат (downgrade) удаляет колонку: данные только о ходе текущей проверки, потеря безвредна.
Выкат обычным путем после копии базы (Issue #18).

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-11
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0019'
down_revision: Union[str, Sequence[str], None] = '0018'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('audit_report', sa.Column('progress', postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column('audit_report', 'progress')
