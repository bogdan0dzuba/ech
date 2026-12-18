"""Постоянный пароль для входа по почте, неверные попытки пароля, способ и устройство сеанса (Issue #889).

Только расширяющая. user_password: строка argon2id, зашифрованная TOKEN_ENC_KEY, одна на человека (каскад с
app_user: при слиянии и удалении пароль не переносится). password_attempt: HMAC адреса и IP неверных попыток для
пределов перебора (строки старше суток удаляет приложение). user_session.method и device: способ входа и грубое
название устройства для списка сеансов; у прежних сеансов null.

Номер 0084, родитель 0083 (голова main на 18.12.2026 12:55 UTC после PR #894). Номер 0084 заявляет и PR #886: по порядку
координатора он сливается раньше, тогда эта миграция становится 0085 с родителем 0084.
Перед слиянием родитель = голова main на момент слияния, голова одна (docs/COORDINATION.md, раздел 6).
Откат: таблицы и колонки удаляются; пароли пропадут, люди войдут по коду из письма или Яндекс ID и зададут их заново.

Revision ID: 0084
Revises: 0083
Create Date: 2026-12-18
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0084'
down_revision: Union[str, Sequence[str], None] = '0083'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('user_password',
    sa.Column('user_id', sa.Uuid(), nullable=False),
    sa.Column('hash_enc', sa.LargeBinary(), nullable=False),
    sa.Column('set_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['user_id'], ['app_user.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('user_id')
    )
    op.create_table('password_attempt',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('email_mac', sa.LargeBinary(length=16), nullable=False),
    sa.Column('ip_hash', sa.LargeBinary(length=16), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_password_attempt_email_at', 'password_attempt', ['email_mac', 'created_at'], unique=False)
    op.create_index('ix_password_attempt_ip_at', 'password_attempt', ['ip_hash', 'created_at'], unique=False)
    op.add_column('user_session', sa.Column('method', sa.String(length=16), nullable=True))
    op.add_column('user_session', sa.Column('device', sa.String(length=64), nullable=True))
    op.create_check_constraint('ck_user_session_method', 'user_session',
                               "method IN ('yandex', 'email', 'password', 'merge')")


def downgrade() -> None:
    op.drop_constraint('ck_user_session_method', 'user_session', type_='check')
    op.drop_column('user_session', 'device')
    op.drop_column('user_session', 'method')
    op.drop_index('ix_password_attempt_ip_at', table_name='password_attempt')
    op.drop_index('ix_password_attempt_email_at', table_name='password_attempt')
    op.drop_table('password_attempt')
    op.drop_table('user_password')
