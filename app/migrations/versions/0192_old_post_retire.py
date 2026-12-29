"""Старые статьи WordPress: адрес похожей ведет на сильную, ненужная в корзине (Issue #1590, этапы 5 и 6).

Расширяющая: новые колонки необязательные или со значением по умолчанию, набор полей стал шире. Прежний код таких правок
не создает, а показанную ему на сайт не пишет: поле ему незнакомо. Откат удаляет эти правки вместе с событиями: вернуть
статьи из кабинета после этого нельзя, на сайтах их возвращают в админке WordPress (docs/PAGE-EDIT.md).

Revision ID: 0192
Revises: 0191
Create Date: 2026-12-29
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0192'
down_revision: Union[str, Sequence[str], None] = '0191'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # destructive-ok: замена CHECK только расширяет допустимое (как 0173): прежние поля остаются, добавлены merge и
    # trash; прежний код пишет строки без retire, новому CHECK они подходят. Данные upgrade() не меняет.
    op.add_column('wp_credential', sa.Column('can_retire', sa.Boolean(), server_default='false', nullable=False))
    op.add_column('site_edit', sa.Column(
        'retire', sa.JSON().with_variant(postgresql.JSONB(), 'postgresql'), nullable=True))
    op.drop_constraint('ck_site_edit_field', 'site_edit', type_='check')
    op.create_check_constraint('ck_site_edit_field', 'site_edit',
                               "field IN ('title', 'excerpt', 'link', 'text', 'merge', 'trash')")
    op.create_check_constraint('ck_site_edit_retire', 'site_edit',
                               "(field IN ('merge', 'trash')) = (retire IS NOT NULL)")


def downgrade() -> None:
    op.execute("DELETE FROM site_edit WHERE field IN ('merge', 'trash')")
    op.drop_constraint('ck_site_edit_retire', 'site_edit', type_='check')
    op.drop_constraint('ck_site_edit_field', 'site_edit', type_='check')
    op.create_check_constraint('ck_site_edit_field', 'site_edit', "field IN ('title', 'excerpt', 'link', 'text')")
    op.drop_column('site_edit', 'retire')
    op.drop_column('wp_credential', 'can_retire')
