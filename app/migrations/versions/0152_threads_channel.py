"""Threads (Issue #1133, docs/THREADS.md): профиль клиента для анонсов, приложение Echo AI в Meta и канал threads.

Расширяющая: две новые таблицы, а списки каналов только дополняются, прежний код нового значения не пишет. Откат: обе
таблицы удаляются (профиль подключают заново), строки канала threads удаляются, иначе прежние списки их не примут;
вышедшие посты на площадке остаются.

Revision ID: 0152
Revises: 0151
Create Date: 2026-12-28
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0152'
down_revision: Union[str, Sequence[str], None] = '0151'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OLD, NEW = "'site', 'tg', 'max', 'vk', 'ok', 'dzen'", "'site', 'tg', 'max', 'vk', 'ok', 'dzen', 'threads'"
CHECKS = (  # имя, таблица, прежнее условие, новое
    ('ck_article_variant_channel', 'article_variant', f"channel IN ({OLD}) AND channel <> 'site'",
     f"channel IN ({NEW}) AND channel <> 'site'"),
    ('ck_publication_channel', 'publication', f'channel IN ({OLD})', f'channel IN ({NEW})'),
    ('ck_channel_autopost_channel', 'channel_autopost', "channel IN ('tg', 'vk')",
     "channel IN ('tg', 'vk', 'threads')"),
)


def upgrade() -> None:
    op.create_table(
        'threads_channel',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('client_id', sa.Uuid(), nullable=False),
        sa.Column('token_enc', sa.LargeBinary(), nullable=True),
        sa.Column('user_id', sa.String(length=32), nullable=True),
        sa.Column('username', sa.String(length=64), nullable=True),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('refreshed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('reason', sa.String(length=32), nullable=True),
        sa.Column('created_by', sa.Uuid(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('checked_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_check_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('revoked_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("status IN ('active', 'needs_action', 'revoked')", name='ck_threads_channel_status'),
        sa.CheckConstraint("(status = 'revoked') = (user_id IS NULL) AND (status = 'revoked') = (token_enc IS NULL) "
                           "AND (status = 'revoked') = (username IS NULL)", name='ck_threads_channel_access'),
        sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['created_by'], ['app_user.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('client_id', name='uq_threads_channel_client'),
    )
    op.create_index('ux_threads_channel_user', 'threads_channel', ['user_id'], unique=True,
                    postgresql_where=sa.text('user_id IS NOT NULL'))
    op.create_table(
        'threads_app',
        sa.Column('id', sa.SmallInteger(), autoincrement=False, nullable=False),
        sa.Column('app_id', sa.String(length=32), nullable=False),
        sa.Column('secret_enc', sa.LargeBinary(), nullable=False),
        sa.Column('updated_by', sa.Uuid(), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint('id = 1', name='ck_threads_app_single'),
        sa.ForeignKeyConstraint(['updated_by'], ['app_user.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
    )
    for name, table, _old, new in CHECKS:
        # destructive-ok: замена CHECK только добавляет в список канал threads; существующие строки и прежний код
        # новое условие проходят, блокировка таблицы на миллисекунды (таблицы небольшие)
        op.drop_constraint(name, table, type_='check')
        op.create_check_constraint(name, table, new)


def downgrade() -> None:
    for table in ('publication', 'article_variant', 'channel_autopost'):
        op.execute(f"DELETE FROM {table} WHERE channel = 'threads'")
    for name, table, old, _new in CHECKS:
        op.drop_constraint(name, table, type_='check')
        op.create_check_constraint(name, table, old)
    op.drop_table('threads_app')
    op.drop_table('threads_channel')
