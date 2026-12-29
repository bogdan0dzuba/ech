"""Счета банка: показ в отчетах и сообщения отдельно от получения операций (Issue #1613, bank_income.set_accounts).

Только добавляющая: пустые столбцы bank_feed.shown и bank_feed.notify. NULL значит «те же счета, что в only», поэтому
прежний выбор действует как раньше. Операции и счета не трогаем. Прежний код о столбцах не знает: после отката он
ведет и показывает счета из only.

Revision ID: 0184
Revises: 0182
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0184'
down_revision: Union[str, Sequence[str], None] = '0182'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('bank_feed', sa.Column('shown', postgresql.JSONB(), nullable=True))
    op.add_column('bank_feed', sa.Column('notify', postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column('bank_feed', 'notify')
    op.drop_column('bank_feed', 'shown')
