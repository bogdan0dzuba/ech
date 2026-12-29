"""Картинки постов по описанию клиента и его шаблоны описаний (Issue #1131, publishing/pictures.py).

Только добавляющая: две новые пустые таблицы и пустой столбец article_variant.picture_id. Прежний код столбца не знает:
пост с картинкой клиента он соберет без нее, а хеш версии с картинкой ему не нужен, он сверяет только согласие.

Revision ID: 0182
Revises: 0181
Create Date: 2026-12-29
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0182'
down_revision: Union[str, Sequence[str], None] = '0181'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'draft_picture',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('client_id', sa.Uuid(), nullable=False),
        sa.Column('article_id', sa.Uuid(), nullable=False),
        sa.Column('channel', sa.String(length=8), nullable=False),
        sa.Column('status', sa.String(length=8), nullable=False),
        sa.Column('ask', sa.Text(), nullable=False),
        sa.Column('data', sa.LargeBinary(), nullable=True),
        sa.Column('name', sa.String(length=70), nullable=True),
        sa.Column('sha256', sa.String(length=64), nullable=True),
        sa.Column('error', sa.String(length=32), nullable=True),
        sa.Column('model', sa.String(length=100), nullable=True),
        sa.Column('cost_kop', sa.Integer(), nullable=False),
        sa.Column('day', sa.Date(), nullable=False),
        sa.Column('created_by', sa.Uuid(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('working', 'done', 'failed', 'original')", name='ck_draft_picture_status'),
        sa.CheckConstraint("(data IS NOT NULL) = (status IN ('done', 'original')) AND "
                           "(sha256 IS NOT NULL) = (status IN ('done', 'original'))",
                           name='ck_draft_picture_data'),
        sa.CheckConstraint('cost_kop >= 0', name='ck_draft_picture_cost'),
        sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['article_id', 'client_id'], ['article.id', 'article.client_id'], ondelete='CASCADE',
                                name='fk_draft_picture_article'),
        sa.ForeignKeyConstraint(['created_by'], ['app_user.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('id', 'client_id', name='uq_draft_picture_id_client'),
    )
    op.create_index('ix_draft_picture_post', 'draft_picture', ['article_id', 'channel', 'created_at'])
    op.create_index('ix_draft_picture_month', 'draft_picture', ['client_id', 'day'])
    op.create_index('ix_draft_picture_working', 'draft_picture', ['created_at'],
                    postgresql_where=sa.text("status = 'working'"))
    op.create_table(
        'picture_template',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('client_id', sa.Uuid(), nullable=False),
        sa.Column('name', sa.String(length=40), nullable=False),
        sa.Column('text', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('client_id', 'name', name='uq_picture_template_name'),
    )
    op.add_column('article_variant', sa.Column('picture_id', sa.Uuid(), nullable=True))
    op.create_foreign_key('fk_article_variant_picture', 'article_variant', 'draft_picture',
                          ['picture_id', 'client_id'], ['id', 'client_id'], ondelete='SET NULL (picture_id)')
    op.create_index('ix_article_variant_picture', 'article_variant', ['picture_id'],
                    postgresql_where=sa.text('picture_id IS NOT NULL'))


def downgrade() -> None:
    op.drop_index('ix_article_variant_picture', table_name='article_variant')
    op.drop_constraint('fk_article_variant_picture', 'article_variant', type_='foreignkey')
    op.drop_column('article_variant', 'picture_id')
    op.drop_table('picture_template')
    op.drop_index('ix_draft_picture_working', table_name='draft_picture')
    op.drop_index('ix_draft_picture_month', table_name='draft_picture')
    op.drop_index('ix_draft_picture_post', table_name='draft_picture')
    op.drop_table('draft_picture')
