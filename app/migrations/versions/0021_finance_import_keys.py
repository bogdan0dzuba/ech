"""Финансы: уникальность ключей импорта только среди действующих строк (Issue #68).

Отмена импорта помечает операции deleted_at и должна освобождать dedup_key и sha256 файла, иначе исправленный файл
нельзя загрузить заново (docs/ADMIN.md, раздел 4). Ограничения заменяются частичными индексами, данные не меняются.

Номер 0021 занят под финансы (0019 и 0020 заняты другими задачами). Если они влиты раньше, down_revision этой миграции
переносится на 0020: в базе должна оставаться одна голова.

Revision ID: 0021
Revises: 0018
Create Date: 2026-12-11
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0021'
down_revision: Union[str, Sequence[str], None] = '0018'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

S = 'finance'


def upgrade() -> None:
    op.drop_constraint('uq_fin_transaction_dedup', 'fin_transaction', schema=S, type_='unique')
    op.create_index('ux_fin_transaction_dedup', 'fin_transaction', ['account_id', 'dedup_key'], unique=True,
                    schema=S, postgresql_where=sa.text('deleted_at IS NULL'))
    op.drop_constraint('uq_fin_import_sha256', 'fin_import', schema=S, type_='unique')
    op.create_index('ux_fin_import_sha256', 'fin_import', ['sha256'], unique=True, schema=S,
                    postgresql_where=sa.text("status <> 'rejected'"))


def downgrade() -> None:
    op.drop_index('ux_fin_import_sha256', table_name='fin_import', schema=S)
    op.create_unique_constraint('uq_fin_import_sha256', 'fin_import', ['sha256'], schema=S)
    op.drop_index('ux_fin_transaction_dedup', table_name='fin_transaction', schema=S)
    op.create_unique_constraint('uq_fin_transaction_dedup', 'fin_transaction', ['account_id', 'dedup_key'], schema=S)
