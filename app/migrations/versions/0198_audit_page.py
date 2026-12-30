"""Проверка сайта с echo-ai.tech: страница, с которой ее запустили, и отметка пробной заявки (Refs #200).

Только добавляющая: две колонки, у прежних строк страница неизвестна (NULL), заявка не пробная.
Прежний код о них не знает.

Revision ID: 0198
Revises: 0197
Create Date: 2026-12-30
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0198'
down_revision: Union[str, Sequence[str], None] = '0197'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('audit_report', sa.Column('page', sa.String(80), nullable=True))
    op.add_column('audit_report', sa.Column('is_test', sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    op.drop_column('audit_report', 'is_test')
    op.drop_column('audit_report', 'page')
