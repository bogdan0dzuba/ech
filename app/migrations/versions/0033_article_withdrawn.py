"""Снятие статьи: признак withdrawn_at (Issue #374, A-PUB-01 аудита Astra, решение 87).

Только расширяющая: один необязательный столбец без значения по умолчанию (NULL: статью не снимали). Прежний код его не
знает: не читает и не пишет, строки с NULL работают как раньше (откат релиза безопасен, но снятие тогда снова не
защищает от повторного согласования). Откат миграции удаляет столбец: признак восстанавливается следующим импортом
(статья со `status: draft` в main снимается заново). Выкат обычным путем после копии базы вне сервера (Issue #18).

Revision ID: 0033
Revises: 0029
Create Date: 2026-12-14
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0033'
# 0030-0032 назначены открытым PR 325, 339, 352 (Issue 181): при слиянии после них down_revision ставится на голову main
down_revision: Union[str, Sequence[str], None] = '0029'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('article', sa.Column('withdrawn_at', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column('article', 'withdrawn_at')
