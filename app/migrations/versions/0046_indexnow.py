"""IndexNow для блогов на поддомене: ключ имени и журнал уведомлений (Issue #39, решение 128).

Расширяющая: столбец client_blog.indexnow_key (NULL, прежний код его не читает и не пишет) и новая таблица
indexnow_submission (прежний код ее не знает). Откат релиза возвращает старый код на новую схему без последствий.
Номер 0046: 0045 занимает PR #541 (решение 126), он сливается раньше. ВНИМАНИЕ: пока #541 не в main,
down_revision стоит 0044 (иначе цепочка в ветке обрывается); сразу после слияния #541 сменить его на 0045 и
строку Revises ниже: голова должна быть одна (COORDINATION.md, раздел 6).

Revision ID: 0046
Revises: 0044
Create Date: 2026-12-15
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0046'
down_revision: Union[str, Sequence[str], None] = '0044'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('client_blog', sa.Column('indexnow_key', sa.String(64), nullable=True))
    op.create_table(
        'indexnow_submission',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('client_id', sa.Uuid(), sa.ForeignKey('client.id', ondelete='CASCADE'), nullable=False),
        sa.Column('host', sa.String(253), nullable=False),
        sa.Column('url', sa.String(500), nullable=False),
        sa.Column('sha256', sa.String(64), nullable=False),
        sa.Column('status', sa.String(16), nullable=False),
        sa.Column('attempts', sa.SmallInteger(), nullable=False, server_default=sa.text('1')),
        sa.Column('http_status', sa.SmallInteger(), nullable=True),
        sa.Column('ticket', sa.String(32), nullable=False),
        sa.Column('reserved_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.text('now()')),
        sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('next_try_at', sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint('client_id', 'host', 'url', 'sha256', name='uq_indexnow_version'),
        sa.CheckConstraint("status IN ('reserved', 'received', 'key_pending', 'rate_limited', 'invalid', "
                           "'invalid_key', 'unknown')", name='ck_indexnow_status'),
    )
    op.create_index('ix_indexnow_host_reserved', 'indexnow_submission', ['client_id', 'host', 'reserved_at'])


def downgrade() -> None:
    op.drop_index('ix_indexnow_host_reserved', table_name='indexnow_submission')
    op.drop_table('indexnow_submission')
    op.drop_column('client_blog', 'indexnow_key')
