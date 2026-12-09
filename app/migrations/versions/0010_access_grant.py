"""Допуск регистрации, приглашения админов и доступы админов по разделам из кабинета (решение 52).

Только расширяющая: три новые таблицы. Пока строки platform_setting нет, режим регистрации берется из ECHO_SIGNUP,
поэтому после миграции поведение прода не меняется. На проде не применять до копии вне сервера (#18).
admin_access добавлена в эту же ревизию до слияния PR 151: 0010 нигде не применялась (прод на 0008 и ниже).

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-09
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0010'
down_revision: Union[str, Sequence[str], None] = '0009'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('access_grant',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('kind', sa.String(length=16), nullable=False),
    sa.Column('identity', sa.String(length=330), nullable=False),
    sa.Column('label', sa.String(length=320), nullable=False),
    sa.Column('created_by', sa.Uuid(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('used_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('used_by', sa.Uuid(), nullable=True),
    sa.CheckConstraint("kind IN ('signup', 'admin_invite')", name='ck_access_grant_kind'),
    sa.ForeignKeyConstraint(['created_by'], ['app_user.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['used_by'], ['app_user.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('kind', 'identity', name='uq_access_grant_kind_identity')
    )
    op.create_table('platform_setting',
    sa.Column('key', sa.String(length=64), nullable=False),
    sa.Column('value', sa.String(length=64), nullable=False),
    sa.Column('updated_by', sa.Uuid(), nullable=True),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['updated_by'], ['app_user.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('key')
    )
    op.create_table('admin_access',
    sa.Column('user_id', sa.Uuid(), nullable=False),
    sa.Column('section', sa.String(length=32), nullable=False),
    sa.Column('granted_by', sa.Uuid(), nullable=True),
    sa.Column('granted_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['user_id'], ['app_user.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['granted_by'], ['app_user.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('user_id', 'section')
    )


def downgrade() -> None:
    op.drop_table('admin_access')
    op.drop_table('platform_setting')
    op.drop_table('access_grant')
