"""Решения человека по файлам репозитория статей, который выкладываем сами (решение 895, часть 5а).

docs/SITE-REPO-ISOLATION.md, раздел 3.

Только расширяющая: новая таблица repo_blob_approval, существующие не меняются. Строка = репозиторий (номер GitHub),
путь файла и переход от выложенной версии base_sha (пусто: файла нет) к версии вершины blob_sha (пусто: удаление) с
состоянием pending, approved или rejected. Пишет ее сверка выкладки блога
echo-ai.tech (python -m echo_api.site_blog decide, вызов echo-ctl site-blog-decide), решение принимает человек.
Причина публикации merged_held (часть 5в) хранится в publication.last_reason (текст без CHECK), миграции не требует.

Номер 0095 выдан координатором (0092 у PR #945 и 0093 у PR #949 влиты, 0094 у PR #956). Родитель = голова main при
слиянии (сейчас 0093; влит #956 раньше: 0094); голова одна (docs/COORDINATION.md, раздел 6).
Откат: таблица удаляется (решения по файлам теряются; удержанные файлы останутся удержанными до нового решения).

Revision ID: 0095
Revises: 0093
Create Date: 2026-12-18
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0095'
down_revision: Union[str, Sequence[str], None] = '0093'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'repo_blob_approval',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('client_id', sa.Uuid(), nullable=False),
        sa.Column('repository_id', sa.BigInteger(), nullable=False),
        sa.Column('path', sa.String(length=200), nullable=False),
        sa.Column('base_sha', sa.String(length=40), server_default='', nullable=False),
        sa.Column('blob_sha', sa.String(length=40), server_default='', nullable=False),
        sa.Column('state', sa.String(length=16), server_default='pending', nullable=False),
        sa.Column('first_seen_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('last_seen_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('decided_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('decided_by', sa.Uuid(), nullable=True),
        sa.CheckConstraint("state IN ('pending', 'approved', 'rejected')", name='ck_repo_blob_approval_state'),
        sa.CheckConstraint('length(blob_sha) IN (0, 40) AND length(base_sha) IN (0, 40) AND base_sha <> blob_sha',
                           name='ck_repo_blob_approval_blob'),
        sa.CheckConstraint("(state = 'pending') = (decided_at IS NULL)", name='ck_repo_blob_approval_decided'),
        sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['decided_by'], ['app_user.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('repository_id', 'path', 'base_sha', 'blob_sha', name='uq_repo_blob_approval'),
    )
    op.create_index('ix_repo_blob_approval_client', 'repo_blob_approval', ['client_id', 'state'])


def downgrade() -> None:
    op.drop_index('ix_repo_blob_approval_client', table_name='repo_blob_approval')
    op.drop_table('repo_blob_approval')
