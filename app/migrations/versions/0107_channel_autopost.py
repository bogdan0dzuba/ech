"""Разрешение автопубликации в канал клиента и происхождение варианта анонса (Issue #1131).

Расширяющая: новая таблица channel_autopost (одно разрешение на канал клиента) и колонка article_variant.origin
(import: анонс из репозитория статей, auto: собран сервером из вышедшей статьи). Прежний код их не читает.
Откат: таблица и колонка удаляются, разрешения клиент дает заново.

Revision ID: 0107
Revises: 0106
Create Date: 2026-12-21
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0107'
down_revision: Union[str, Sequence[str], None] = '0106'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'channel_autopost',
        sa.Column('client_id', sa.Uuid(), nullable=False),
        sa.Column('channel', sa.String(length=8), nullable=False),
        sa.Column('enabled', sa.Boolean(), nullable=False),
        sa.Column('target', sa.String(length=255), nullable=False),
        sa.Column('site_url', sa.String(length=255), nullable=False),
        sa.Column('since', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_by', sa.Uuid(), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("channel IN ('tg', 'vk')", name='ck_channel_autopost_channel'),
        sa.CheckConstraint("target <> ''", name='ck_channel_autopost_target'),
        sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['updated_by'], ['app_user.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('client_id', 'channel'),
    )
    op.add_column('article_variant', sa.Column('origin', sa.String(length=8), nullable=False, server_default='import'))
    op.create_check_constraint('ck_article_variant_origin', 'article_variant', "origin IN ('import', 'auto')")


def downgrade() -> None:
    op.drop_constraint('ck_article_variant_origin', 'article_variant', type_='check')
    op.drop_column('article_variant', 'origin')
    op.drop_table('channel_autopost')
