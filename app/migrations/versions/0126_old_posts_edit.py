"""Правка старых записей WordPress: отдельное разрешение и правка без публикации Echo AI (Issue #1590, этап 1).

Расширяющая: новые колонки необязательные, publication_id больше не обязателен. Прежний код таких правок не создает.
Откат удаляет правки старых записей вместе с их событиями: прежняя схема без публикации их не хранит.

Revision ID: 0126
Revises: 0125
Create Date: 2026-12-24
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0126'
down_revision: Union[str, Sequence[str], None] = '0125'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('site_edit_setting', sa.Column('old_version', sa.String(32), nullable=True))
    op.add_column('site_edit_setting', sa.Column('old_by', sa.Uuid(), nullable=True))
    op.add_column('site_edit_setting', sa.Column('old_at', sa.DateTime(timezone=True), nullable=True))
    op.create_foreign_key('fk_site_edit_setting_old_by', 'site_edit_setting', 'app_user', ['old_by'], ['id'],
                          ondelete='SET NULL')
    op.add_column('site_edit', sa.Column('before_state', sa.String(64), nullable=True))
    op.alter_column('site_edit', 'publication_id', existing_type=sa.Uuid(), nullable=True)
    op.create_index('ux_site_edit_open_old', 'site_edit', ['site_id', 'post_id', 'field'], unique=True,
                    postgresql_where=sa.text("status = 'proposed' AND publication_id IS NULL"))


def downgrade() -> None:
    op.drop_index('ux_site_edit_open_old', table_name='site_edit')
    op.execute('DELETE FROM site_edit WHERE publication_id IS NULL')
    op.alter_column('site_edit', 'publication_id', existing_type=sa.Uuid(), nullable=False)
    op.drop_column('site_edit', 'before_state')
    op.drop_constraint('fk_site_edit_setting_old_by', 'site_edit_setting', type_='foreignkey')
    for name in ('old_at', 'old_by', 'old_version'):
        op.drop_column('site_edit_setting', name)
