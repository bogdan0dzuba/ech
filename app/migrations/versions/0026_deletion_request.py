"""Заявки на удаление аккаунта и данных (Issue #195, решение 77).

Только расширяющая: новая таблица deletion_request, существующие таблицы не трогаются. Заявка ничего не удаляет:
исполнение отдельным шагом по разрешению владельца платформы. Одна действующая заявка (new, approved) на клиента:
частичный уникальный индекс. Откат удаляет таблицу вместе с заявками: после появления данных откатывать только код,
не миграцию. Выкат только после копии базы вне сервера (Issue #18).

Revision ID: 0026
Revises: 0024 (после слияния PR 306 с миграцией 0025 down_revision меняется на 0025)
Create Date: 2026-12-14
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0026'
down_revision: Union[str, Sequence[str], None] = '0024'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'deletion_request',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('client_id', sa.Uuid(), sa.ForeignKey('client.id', ondelete='SET NULL'), nullable=True),
        sa.Column('client_ref', sa.String(64), nullable=False),
        sa.Column('requested_by', sa.Uuid(), sa.ForeignKey('app_user.id', ondelete='SET NULL'), nullable=True),
        sa.Column('status', sa.String(16), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('decided_by', sa.Uuid(), sa.ForeignKey('app_user.id', ondelete='SET NULL'), nullable=True),
        sa.Column('decided_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('note', sa.String(500), nullable=True),
        sa.Column('withdrawn_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("status IN ('new', 'approved', 'done', 'declined', 'withdrawn')",
                           name='ck_deletion_request_status'),
    )
    op.create_index('ux_deletion_request_active', 'deletion_request', ['client_id'], unique=True,
                    postgresql_where=sa.text("status IN ('new', 'approved')"))
    op.create_index('ix_deletion_request_status', 'deletion_request', ['status', 'created_at'])


def downgrade() -> None:
    # заявки это учет обращений по 152-ФЗ: откат при наличии строк отказывает, а не стирает их молча
    if op.get_bind().execute(sa.text('SELECT EXISTS (SELECT 1 FROM deletion_request)')).scalar():
        raise RuntimeError('deletion_request не пуста: откат стер бы учет заявок. Откатывайте только код, не миграцию.')
    op.drop_table('deletion_request')
