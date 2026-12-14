"""Облачный бриф: просмотр владельцем и выгрузка (Issue #96).

Только расширяющая: пять необязательных колонок в brief (approved_sha, approved_at, approved_by, exported_sha,
exported_at). Прежний код их не знает и не пишет, существующие строки получают NULL («не просмотрено, не выгружено»).
Откат: код старой версии работает с новой схемой; колонки удалять только вместе с кодом, после того как данные
просмотра не нужны.

Revision ID: 0027
Revises: 0024 (после слияния PR 306 и 307 down_revision меняется на 0026)
Create Date: 2026-12-14
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0027'
down_revision: Union[str, Sequence[str], None] = '0024'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('brief', sa.Column('approved_sha', sa.String(length=12), nullable=True))
    op.add_column('brief', sa.Column('approved_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('brief', sa.Column('approved_by', sa.Uuid(), nullable=True))
    op.add_column('brief', sa.Column('exported_sha', sa.String(length=12), nullable=True))
    op.add_column('brief', sa.Column('exported_at', sa.DateTime(timezone=True), nullable=True))
    op.create_foreign_key('fk_brief_approved_by', 'brief', 'app_user', ['approved_by'], ['id'], ondelete='SET NULL')


def downgrade() -> None:
    op.drop_constraint('fk_brief_approved_by', 'brief', type_='foreignkey')
    for col in ('exported_at', 'exported_sha', 'approved_by', 'approved_at', 'approved_sha'):
        op.drop_column('brief', col)
