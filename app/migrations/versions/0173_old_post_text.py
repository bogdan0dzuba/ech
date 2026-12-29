"""Правка старых записей WordPress: новый текст статьи по тому же адресу (Issue #1590, этап 4).

Расширяющая: новая колонка необязательная, набор полей стал шире. Прежний код таких правок не создает; показанную ему
правку текста на сайт не пишет: поле ему незнакомо. Откат удаляет правки текста вместе с их событиями и прежними
текстами: вернуть их на сайт из кабинета после этого нельзя, сами статьи на сайтах остаются.

Revision ID: 0173
Revises: 0170
Create Date: 2026-12-29
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0173'
down_revision: Union[str, Sequence[str], None] = '0170'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # destructive-ok: замена CHECK только расширяет допустимое (как 0129): прежние title, excerpt и link остаются,
    # добавлен text; прежний код пишет строки без body, новому CHECK они подходят. Данные upgrade() не меняет.
    op.add_column('site_edit', sa.Column(
        'body', sa.JSON().with_variant(postgresql.JSONB(), 'postgresql'), nullable=True))
    op.drop_constraint('ck_site_edit_field', 'site_edit', type_='check')
    op.create_check_constraint('ck_site_edit_field', 'site_edit', "field IN ('title', 'excerpt', 'link', 'text')")
    op.create_check_constraint('ck_site_edit_body', 'site_edit', "(field = 'text') = (body IS NOT NULL)")


def downgrade() -> None:
    op.execute("DELETE FROM site_edit WHERE field = 'text'")
    op.drop_constraint('ck_site_edit_body', 'site_edit', type_='check')
    op.drop_constraint('ck_site_edit_field', 'site_edit', type_='check')
    op.create_check_constraint('ck_site_edit_field', 'site_edit', "field IN ('title', 'excerpt', 'link')")
    op.drop_column('site_edit', 'body')
