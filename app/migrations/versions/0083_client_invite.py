"""Приглашение клиента из админки (раздел «Клиенты», поручение владельца 18.12.2026, решение по номеру PR).

Только расширяющая. access_grant получает третий вид client_invite и поля приглашения: компания, сайт и тариф,
которые админ указал при приглашении, и след письма (статус, время и число попыток). Строки других видов эти поля не
используют (CHECK). Допуск по-прежнему по ключу человека (identity), отдельной таблицы и ссылки на client нет: правила
удаления данных у access_grant уже есть (PERSON по identity), правило слияния не нужно.

Номер 0083 (0082 остался пропущенным: PR #886 перенумерован в 0084 с родителем 0083), родитель 0081
(голова main на 18.12.2026 11:40 UTC). Перед слиянием
родитель = голова main на момент слияния, голова одна (docs/COORDINATION.md, раздел 6).
Откат: downgrade удаляет строки client_invite (иначе прежний CHECK не встанет), зарегистрированных клиентов не трогает.

Revision ID: 0083
Revises: 0081
Create Date: 2026-12-18
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0083'
down_revision: Union[str, Sequence[str], None] = '0081'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('access_grant', sa.Column('company', sa.String(length=200), nullable=True))
    op.add_column('access_grant', sa.Column('site_url', sa.String(length=255), nullable=True))
    op.add_column('access_grant', sa.Column('plan_id', sa.Uuid(), nullable=True))
    op.add_column('access_grant', sa.Column('mail_status', sa.String(length=16), nullable=True))
    op.add_column('access_grant', sa.Column('mail_sent_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('access_grant', sa.Column('mail_count', sa.SmallInteger(), server_default='0', nullable=False))
    op.create_foreign_key('fk_access_grant_plan', 'access_grant', 'service_plan', ['plan_id'], ['id'],
                          ondelete='SET NULL')
    # destructive-ok: только расширение списка допустимых видов в ck_access_grant_kind (client_invite); существующие
    # строки остаются допустимыми, прежний код (откат релиза) этот вид не читает и не пишет (как 0012 и 0064).
    op.drop_constraint('ck_access_grant_kind', 'access_grant', type_='check')
    op.create_check_constraint('ck_access_grant_kind', 'access_grant',
                               "kind IN ('signup', 'admin_invite', 'client_invite')")
    op.create_check_constraint('ck_access_grant_client_fields', 'access_grant',
                               "kind = 'client_invite' OR (company IS NULL AND site_url IS NULL AND plan_id IS NULL)")
    op.create_check_constraint('ck_access_grant_client_expires', 'access_grant',
                               "kind <> 'client_invite' OR expires_at IS NOT NULL")
    op.create_check_constraint('ck_access_grant_mail_count', 'access_grant', "mail_count BETWEEN 0 AND 100")


def downgrade() -> None:
    op.execute("DELETE FROM access_grant WHERE kind = 'client_invite'")
    op.drop_constraint('ck_access_grant_mail_count', 'access_grant', type_='check')
    op.drop_constraint('ck_access_grant_client_expires', 'access_grant', type_='check')
    op.drop_constraint('ck_access_grant_client_fields', 'access_grant', type_='check')
    op.drop_constraint('ck_access_grant_kind', 'access_grant', type_='check')
    op.create_check_constraint('ck_access_grant_kind', 'access_grant', "kind IN ('signup', 'admin_invite')")
    op.drop_constraint('fk_access_grant_plan', 'access_grant', type_='foreignkey')
    op.drop_column('access_grant', 'mail_count')
    op.drop_column('access_grant', 'mail_sent_at')
    op.drop_column('access_grant', 'mail_status')
    op.drop_column('access_grant', 'plan_id')
    op.drop_column('access_grant', 'site_url')
    op.drop_column('access_grant', 'company')
