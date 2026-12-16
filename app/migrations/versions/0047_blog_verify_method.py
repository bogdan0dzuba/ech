"""Путь подтверждения владения доменом блога: txt или cname (Issue #497, решение 129).

Только расширяющая: одна новая необязательная колонка client_blog.verify_method. У уже подтвержденных блогов она
остается пустой (подтверждены записью TXT до решения 129, кабинет показывает им прежние две записи). Номер 0047:
0046 занял PR #543 (IndexNow, влит); перед слиянием `down_revision` ставится на голову main
(docs/COORDINATION.md, раздел 6).
Откат удаляет колонку: данные о пути подтверждения теряются, подтверждение владения (verified_at) остается.

Revision ID: 0047
Revises: 0046
Create Date: 2026-12-16
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0047'
down_revision: Union[str, Sequence[str], None] = '0046'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('client_blog', sa.Column('verify_method', sa.String(8), nullable=True))
    op.create_check_constraint('ck_client_blog_verify_method', 'client_blog',
                               "verify_method IS NULL OR verify_method IN ('txt', 'cname')")


def downgrade() -> None:
    op.drop_constraint('ck_client_blog_verify_method', 'client_blog', type_='check')
    op.drop_column('client_blog', 'verify_method')
