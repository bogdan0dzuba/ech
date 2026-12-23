"""Шаг GitHub на странице клиента по ссылке: чем кончилась последняя попытка (Issue #1469).

Только добавляющая: четыре пустых столбца в access_invite. Прежний код их не знает и не пишет. Подключен ли репозиторий,
здесь не хранится: это знает repo_access. Откат удаляет столбцы, доступы остаются.

Revision ID: 0122
Revises: 0121
Create Date: 2026-12-23
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0122'
down_revision: Union[str, Sequence[str], None] = '0121'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('access_invite', sa.Column('repo_status', sa.String(16), nullable=True))
    op.add_column('access_invite', sa.Column('repo_reason', sa.String(32), nullable=True))
    op.add_column('access_invite', sa.Column('repo_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('access_invite', sa.Column('repo_attempt', sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column('access_invite', 'repo_attempt')
    op.drop_column('access_invite', 'repo_at')
    op.drop_column('access_invite', 'repo_reason')
    op.drop_column('access_invite', 'repo_status')
