"""Картинки статьи: таблица article_media и текст статьи article.body_md (Issue #806, docs/ARTICLE-MEDIA.md).

Расширяющая: новая таблица и новая колонка с пустым значением по умолчанию. Прежний код (откат релиза) колонку и таблицу
не знает и не использует: статьи без картинок работают как раньше. Строки article_media при откате остаются нетронутыми.
Откат (downgrade) удаляет таблицу и колонку (картинки возвращаются следующим импортом из main (повторный импорт с прежним хешем восстанавливает строки), текст статьи тоже).

Составной внешний ключ (article_id, client_id) на article повторяет решение 88: картинка и статья одного клиента, база
не примет строку чужого клиента. Номер 0073 предварительный: перед слиянием родитель равен голове main на момент
слияния, голова ровно одна (docs/COORDINATION.md, раздел 6).

Revision ID: 0073
Revises: 0072
Create Date: 2026-12-17
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0073'
down_revision: Union[str, Sequence[str], None] = '0072'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('article', sa.Column('body_md', sa.Text(), server_default='', nullable=False))
    op.create_table(
        'article_media',
        sa.Column('article_id', sa.Uuid(), nullable=False),
        sa.Column('name', sa.String(length=70), nullable=False),
        sa.Column('role', sa.String(length=8), nullable=False),
        sa.Column('client_id', sa.Uuid(), nullable=False),
        sa.Column('mime', sa.String(length=16), nullable=False),
        sa.Column('width', sa.Integer(), nullable=False),
        sa.Column('height', sa.Integer(), nullable=False),
        sa.Column('size', sa.Integer(), nullable=False),
        sa.Column('sha256', sa.String(length=64), nullable=False),
        sa.Column('alt', sa.String(length=200), nullable=False),
        sa.Column('data', sa.LargeBinary(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("role IN ('inline', 'cover')", name='ck_article_media_role'),
        sa.CheckConstraint("mime IN ('image/webp', 'image/jpeg', 'image/png')", name='ck_article_media_mime'),
        sa.CheckConstraint('width BETWEEN 1 AND 4000 AND height BETWEEN 1 AND 4000 AND size BETWEEN 1 AND 1000000',
                           name='ck_article_media_dims'),
        sa.ForeignKeyConstraint(['article_id', 'client_id'], ['article.id', 'article.client_id'],
                                name='fk_article_media_article', ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('article_id', 'name', 'role'),
    )


def downgrade() -> None:
    # destructive-ok: откат удаляет картинки статей и текст статьи; оба восстанавливаются повторным импортом из main
    op.drop_table('article_media')
    op.drop_column('article', 'body_md')
