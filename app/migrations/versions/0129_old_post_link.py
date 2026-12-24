"""Правка старых записей WordPress: внутренняя ссылка в тексте (Issue #1590, этап 2).

Расширяющая: новая колонка необязательная, набор полей стал шире. Прежний код таких правок не создает, а показанную
ссылку на сайт не пишет: поле ему незнакомо. Откат удаляет правки ссылок вместе с их событиями, сами ссылки на сайтах
остаются.

Revision ID: 0129
Revises: 0128
Create Date: 2026-12-24
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0129'
down_revision: Union[str, Sequence[str], None] = '0128'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # destructive-ok: замена CHECK только расширяет допустимое (как 0089, 0106): прежние title и excerpt остаются,
    # добавлен link; прежний код пишет строки без link, новому CHECK они подходят. Данные upgrade() не меняет.
    op.add_column('site_edit', sa.Column(
        'link', sa.JSON().with_variant(postgresql.JSONB(), 'postgresql'), nullable=True))
    op.drop_constraint('ck_site_edit_field', 'site_edit', type_='check')
    op.create_check_constraint('ck_site_edit_field', 'site_edit', "field IN ('title', 'excerpt', 'link')")
    op.create_check_constraint('ck_site_edit_link', 'site_edit', "(field = 'link') = (link IS NOT NULL)")


def downgrade() -> None:
    op.execute("DELETE FROM site_edit WHERE field = 'link'")
    op.drop_constraint('ck_site_edit_link', 'site_edit', type_='check')
    op.drop_constraint('ck_site_edit_field', 'site_edit', type_='check')
    op.create_check_constraint('ck_site_edit_field', 'site_edit', "field IN ('title', 'excerpt')")
    op.drop_column('site_edit', 'link')
