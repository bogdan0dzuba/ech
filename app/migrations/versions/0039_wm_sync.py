"""Вебмастер клиента: карта сайта и источник «diagnostics» в site_metric (Issue #36, решение 96).

Расширяющая: одна новая таблица wm_sync (что прочитали из карты сайта клиента, что и когда отправили в Вебмастер,
пауза после ответа 429) и расширение списка источников в ck_site_metric_source значением `diagnostics`. Прежний код
пишет только четыре прежних источника, поэтому более широкая проверка ему не мешает; существующие строки остаются
допустимыми. Откат удаляет таблицу и строки `diagnostics` (их пишет только сборщик Вебмастера), затем возвращает
прежнюю проверку: после появления данных откатывать только код. Выкат после копии базы вне сервера (Issue #18).
Номер 0039 следующий свободный в main (0038: PR публикатора, оповещения); при слиянии с другим номером сверить цепочку (COORDINATION.md,
раздел 6): голова должна быть одна.

Revision ID: 0039
Revises: 0038
Create Date: 2026-12-15
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0039'
down_revision: Union[str, Sequence[str], None] = '0038'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # destructive-ok: только расширение списка допустимых источников в ck_site_metric_source (diagnostics);
    # существующие строки остаются допустимыми, прежний код продолжает работать (решение 6, образец миграции 0012).
    op.drop_constraint('ck_site_metric_source', 'site_metric', type_='check')
    op.create_check_constraint('ck_site_metric_source', 'site_metric',
                               "source IN ('speed', 'indexing', 'search', 'goals', 'diagnostics')")
    op.create_table(
        'wm_sync',
        sa.Column('client_id', sa.Uuid(), sa.ForeignKey('client.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('host_id', sa.String(300), nullable=False),
        sa.Column('sitemap_url', sa.String(500), nullable=True),
        sa.Column('sitemap_hash', sa.String(64), nullable=True),
        sa.Column('sitemap_urls', sa.Integer(), nullable=True),
        sa.Column('read_status', sa.String(16), nullable=True),
        sa.Column('read_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('submit_status', sa.String(24), nullable=True),
        sa.Column('submit_hash', sa.String(64), nullable=True),
        sa.Column('submitted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('attempted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('retry_after_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.text('now()')),
    )


def downgrade() -> None:
    op.drop_table('wm_sync')
    op.execute("DELETE FROM site_metric WHERE source = 'diagnostics'")
    op.drop_constraint('ck_site_metric_source', 'site_metric', type_='check')
    op.create_check_constraint('ck_site_metric_source', 'site_metric',
                               "source IN ('speed', 'indexing', 'search', 'goals')")
