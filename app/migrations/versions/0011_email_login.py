"""Вход и регистрация по почте (решение 50): почта и пароль у app_user, коды из писем, неудачные попытки пароля.

Расширяющая: Яндекс-поля app_user становятся необязательными (NOT NULL снимается, данные не меняются), новые колонки
и таблица. Старый код на новой схеме работает, пока нет пользователей только с почтой (их создает только новый код,
и только при ECHO_EMAIL_LOGIN=on). На проде не применять до копии вне сервера и проверки восстановления (#18).

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-09
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0011'
down_revision: Union[str, Sequence[str], None] = '0010'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.alter_column('app_user', 'yandex_uid', existing_type=sa.String(length=64), nullable=True)
    op.alter_column('app_user', 'yandex_login', existing_type=sa.String(length=128), nullable=True)
    op.add_column('app_user', sa.Column('email', sa.String(length=254), nullable=True))
    op.add_column('app_user', sa.Column('email_verified_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('app_user', sa.Column('password_hash', sa.String(length=255), nullable=True))
    op.add_column('app_user', sa.Column('password_changed_at', sa.DateTime(timezone=True), nullable=True))
    op.create_unique_constraint('app_user_email_key', 'app_user', ['email'])
    op.create_check_constraint('ck_app_user_identity', 'app_user', 'yandex_uid IS NOT NULL OR email IS NOT NULL')
    op.create_check_constraint('ck_app_user_email_lower', 'app_user', 'email = lower(email)')
    op.create_check_constraint('ck_app_user_yandex_pair', 'app_user', '(yandex_uid IS NULL) = (yandex_login IS NULL)')
    op.create_table(
        'email_challenge',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('purpose', sa.String(length=8), nullable=False),
        sa.Column('email', sa.String(length=254), nullable=False),
        sa.Column('user_id', sa.Uuid(), nullable=True),
        sa.Column('flow_hash', sa.LargeBinary(length=32), nullable=False),
        sa.Column('code_hash', sa.LargeBinary(length=32), nullable=False),
        sa.Column('consent_version', sa.String(length=32), nullable=True),
        sa.Column('password_hash', sa.String(length=255), nullable=True),
        sa.Column('ip_hash', sa.LargeBinary(length=16), nullable=False),
        sa.Column('attempts', sa.SmallInteger(), server_default='0', nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('used_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("purpose IN ('login', 'link')", name='ck_email_challenge_purpose'),
        sa.CheckConstraint("(purpose = 'link') = (user_id IS NOT NULL)", name='ck_email_challenge_link_user'),
        sa.ForeignKeyConstraint(['user_id'], ['app_user.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('flow_hash'),
    )
    op.create_index('ix_email_challenge_email_at', 'email_challenge', ['email', 'created_at'], unique=False)
    op.create_index('ix_email_challenge_ip_at', 'email_challenge', ['ip_hash', 'created_at'], unique=False)
    op.create_table(
        'password_failure',
        sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('email', sa.String(length=254), nullable=False),
        sa.Column('ip_hash', sa.LargeBinary(length=16), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_password_failure_email_at', 'password_failure', ['email', 'created_at'], unique=False)
    op.create_index('ix_password_failure_ip_at', 'password_failure', ['ip_hash', 'created_at'], unique=False)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.execute(sa.text('SELECT count(*) FROM app_user WHERE yandex_uid IS NULL')).scalar():
        # люди, вошедшие только по почте, потеряли бы вход и данные: откат схемы только вручную
        raise RuntimeError('Есть пользователи без Яндекс ID: откат 0011 удалил бы их вход. Откатите релиз, не схему.')
    op.drop_index('ix_password_failure_ip_at', table_name='password_failure')
    op.drop_index('ix_password_failure_email_at', table_name='password_failure')
    op.drop_table('password_failure')
    op.drop_index('ix_email_challenge_ip_at', table_name='email_challenge')
    op.drop_index('ix_email_challenge_email_at', table_name='email_challenge')
    op.drop_table('email_challenge')
    op.drop_constraint('ck_app_user_yandex_pair', 'app_user', type_='check')
    op.drop_constraint('ck_app_user_email_lower', 'app_user', type_='check')
    op.drop_constraint('ck_app_user_identity', 'app_user', type_='check')
    op.drop_constraint('app_user_email_key', 'app_user', type_='unique')
    op.drop_column('app_user', 'password_changed_at')
    op.drop_column('app_user', 'password_hash')
    op.drop_column('app_user', 'email_verified_at')
    op.drop_column('app_user', 'email')
    op.alter_column('app_user', 'yandex_login', existing_type=sa.String(length=128), nullable=False)
    op.alter_column('app_user', 'yandex_uid', existing_type=sa.String(length=64), nullable=False)
