"""Улучшение записей WordPress без человека (Issue #1605): признак auto у правок site_edit и связь с page_improve.

Только добавляющая: прежний код новых колонок не читает, строки заполняются значением по умолчанию.
Откат удаляет незаконченные улучшения записей WordPress и связь остальных с правками; сами правки и возврат остаются
в site_edit.

Revision ID: 0136
Revises: 0135
Create Date: 2026-12-24
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0136'
down_revision: Union[str, Sequence[str], None] = '0135'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('site_edit', sa.Column('auto', sa.Boolean(), server_default='false', nullable=False))
    op.add_column('page_improve', sa.Column('wp', sa.Boolean(), server_default='false', nullable=False))
    op.add_column('page_improve', sa.Column('site_edit_id', sa.Uuid(), nullable=True))
    op.create_foreign_key('fk_page_improve_site_edit', 'page_improve', 'site_edit', ['site_edit_id'], ['id'],
                          ondelete='SET NULL')


def downgrade() -> None:
    # прежний код принял бы их за страницы из репозитория
    op.execute("DELETE FROM page_improve WHERE wp")
    op.drop_constraint('fk_page_improve_site_edit', 'page_improve', type_='foreignkey')
    op.drop_column('page_improve', 'site_edit_id')
    op.drop_column('page_improve', 'wp')
    op.drop_column('site_edit', 'auto')
