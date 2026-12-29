"""Подписи по правилу и предложение «применить или оставить прежний» (Issue #1954, post_calls.py, rewrite.py).

Только добавляющая: новая пустая таблица и столбцы, пустые или с прежним поведением (every = 1: призыв в каждом посте).
Прежний код столбцов не знает: общий призыв он поставит в каждый пост, а версии ждут «Утвердить», как и раньше.

Revision ID: 0186
Revises: 0183
Create Date: 2026-12-29
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0186'
down_revision: Union[str, Sequence[str], None] = '0183'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'call_template',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('client_id', sa.Uuid(), nullable=False),
        sa.Column('channel', sa.String(length=8), nullable=False),
        sa.Column('name', sa.String(length=45), nullable=False),
        sa.Column('text', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("channel IN ('site', 'dzen', 'tg', 'vk', 'threads')", name='ck_call_template_channel'),
        sa.CheckConstraint("text <> '' AND char_length(text) <= 200", name='ck_call_template_text'),
        sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('client_id', 'channel', 'name', name='uq_call_template_name'),
    )
    op.add_column('post_call', sa.Column('every', sa.SmallInteger(), server_default='1', nullable=False))
    op.add_column('post_call', sa.Column('template_id', sa.Uuid(), nullable=True))
    op.create_check_constraint('ck_post_call_every', 'post_call', 'every IN (1, 3, 5)')
    op.create_foreign_key('post_call_template_id_fkey', 'post_call', 'call_template', ['template_id'], ['id'],
                          ondelete='SET NULL')
    op.create_index('ix_post_call_template', 'post_call', ['template_id'],
                    postgresql_where=sa.text('template_id IS NOT NULL'))
    op.add_column('draft_version', sa.Column('base_id', sa.Uuid(), nullable=True))
    op.add_column('draft_version', sa.Column('base_state', postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    op.add_column('publication', sa.Column('post_number', sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column('publication', 'post_number')
    op.drop_column('draft_version', 'base_state')
    op.drop_column('draft_version', 'base_id')
    op.drop_index('ix_post_call_template', table_name='post_call')
    op.drop_constraint('post_call_template_id_fkey', 'post_call', type_='foreignkey')
    op.drop_constraint('ck_post_call_every', 'post_call', type_='check')
    op.drop_column('post_call', 'template_id')
    op.drop_column('post_call', 'every')
    op.drop_table('call_template')
