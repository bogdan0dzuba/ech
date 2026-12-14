"""Доступ к сайту клиента на WordPress: логин и пароль приложения в зашифрованном виде (решение 76, Issue #108).

Только расширяющая: одна новая таблица wp_credential, существующие таблицы не меняются. Пароль приложения хранится
шифртекстом AES-256-GCM (ключ TOKEN_ENC_KEY вне базы, как токены Яндекса). Откат удаляет таблицу вместе с паролями:
после появления данных откатывать только код, не миграцию. Выкат только после копии базы вне сервера (Issue #18).

Revision ID: 0025
Revises: 0024
Create Date: 2026-12-14
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0025'
down_revision: Union[str, Sequence[str], None] = '0024'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

REASONS = ("credentials", "not_logged_in", "excessive_rights", "insufficient_rights", "forbidden", "rest_disabled",
           "redirect", "url", "resolve", "tls", "network", "unexpected", "not_app_password", "site_changed", "client")


def upgrade() -> None:
    op.create_table(
        'wp_credential',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('client_id', sa.Uuid(), nullable=False),
        sa.Column('site_url', sa.String(length=400), nullable=True),
        sa.Column('username', sa.String(length=60), nullable=True),
        sa.Column('app_password_enc', sa.LargeBinary(), nullable=True),
        sa.Column('app_password_uuid', sa.String(length=36), nullable=True),
        sa.Column('can_reconcile', sa.Boolean(), server_default='false', nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('reason', sa.String(length=32), nullable=True),
        sa.Column('created_by', sa.Uuid(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('checked_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_check_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('revoked_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("status IN ('active', 'needs_action', 'revoked')", name='ck_wp_credential_status'),
        sa.CheckConstraint(
            "(status = 'revoked' AND app_password_enc IS NULL AND username IS NULL AND site_url IS NULL "
            "AND app_password_uuid IS NULL) OR (status <> 'revoked' AND app_password_enc IS NOT NULL "
            "AND username IS NOT NULL AND site_url IS NOT NULL)",
            name='ck_wp_credential_secret'),
        sa.CheckConstraint("reason IS NULL OR reason IN (%s)" % ", ".join("'%s'" % r for r in REASONS),
                           name='ck_wp_credential_reason'),
        sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['created_by'], ['app_user.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('client_id', name='uq_wp_credential_client'),
    )


def downgrade() -> None:
    op.drop_table('wp_credential')
