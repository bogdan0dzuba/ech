"""Журнал выгрузки облачного брифа (Issue #371, решение 86, замечание A-DATA-01 аудита).

Только расширяющая: новая таблица brief_export. Прежний код ее не знает и не пишет (выгрузка тогда идет без журнала,
как до этой версии: колонки exported_sha, exported_at в brief остаются). Откат при наличии строк отказывает: журнал
это учет производных копий брифа вне России, стирать его молча нельзя. Выкат обычным путем после копии базы вне
сервера (Issue #18).

Revision ID: 0033
Revises: 0032
Create Date: 2026-12-14
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0033'
down_revision: Union[str, Sequence[str], None] = '0032'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'brief_export',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('client_id', sa.Uuid(), sa.ForeignKey('client.id', ondelete='SET NULL'), nullable=True),
        sa.Column('client_ref', sa.String(64), nullable=False),
        sa.Column('sha', sa.String(64), nullable=False),
        sa.Column('schema_version', sa.SmallInteger(), nullable=False),
        sa.Column('fields', sa.JSON().with_variant(postgresql.JSONB(), 'postgresql'), nullable=False),
        sa.Column('recipient', sa.String(32), nullable=False),
        sa.Column('path', sa.String(200), nullable=False),
        sa.Column('approved_by', sa.Uuid(), sa.ForeignKey('app_user.id', ondelete='SET NULL'), nullable=True),
        sa.Column('approved_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('exported_by', sa.Uuid(), sa.ForeignKey('app_user.id', ondelete='SET NULL'), nullable=True),
        sa.Column('exported_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('copy_deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('copy_deleted_by', sa.Uuid(), sa.ForeignKey('app_user.id', ondelete='SET NULL'), nullable=True),
        sa.CheckConstraint("recipient IN ('ech-content', 'ech')", name='ck_brief_export_recipient'),
    )
    op.create_index('ix_brief_export_client_ref', 'brief_export', ['client_ref', 'exported_at'])
    op.create_index('ix_brief_export_outstanding', 'brief_export', ['client_ref'],
                    postgresql_where=sa.text('copy_deleted_at IS NULL'))


def downgrade() -> None:
    if op.get_bind().execute(sa.text('SELECT EXISTS (SELECT 1 FROM brief_export)')).scalar():
        raise RuntimeError('brief_export не пуста: откат стер бы учет копий брифа вне России. Откатывайте только код.')
    op.drop_index('ix_brief_export_outstanding', table_name='brief_export',
                  postgresql_where=sa.text('copy_deleted_at IS NULL'))
    op.drop_index('ix_brief_export_client_ref', table_name='brief_export')
    op.drop_table('brief_export')
