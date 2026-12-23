"""Раздел WordPress, в который выходят статьи.

Только добавляющая: четыре столбца wp_credential, все допускают NULL. NULL в section_source: раздел не выбирали,
публикация идет как до миграции (рубрика по умолчанию сайта). Прежний код столбцы не знает и не пишет.
Откат удаляет столбцы: выбранный раздел забывается, доступы остаются.

Revision ID: 0120
Revises: 0119
Create Date: 2026-12-23
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0120'
down_revision: Union[str, Sequence[str], None] = '0119'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('wp_credential', sa.Column('section_id', sa.Integer(), nullable=True))
    op.add_column('wp_credential', sa.Column('section_name', sa.String(200), nullable=True))
    op.add_column('wp_credential', sa.Column('section_source', sa.String(8), nullable=True))
    op.add_column('wp_credential', sa.Column('sections', sa.JSON(none_as_null=True), nullable=True))
    op.create_check_constraint('ck_wp_credential_section', 'wp_credential',
                               "section_source IS NULL OR section_source IN ('auto', 'manual')")


def downgrade() -> None:
    op.drop_constraint('ck_wp_credential_section', 'wp_credential', type_='check')
    op.drop_column('wp_credential', 'sections')
    op.drop_column('wp_credential', 'section_source')
    op.drop_column('wp_credential', 'section_name')
    op.drop_column('wp_credential', 'section_id')
