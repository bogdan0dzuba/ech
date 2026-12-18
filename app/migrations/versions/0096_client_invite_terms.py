"""Расширенное приглашение клиента (поручение владельца 18.12.2026, раздел «Клиенты», п. 4; решение 945, п. 7).

Только расширяющая: новые колонки access_grant, все допускают NULL, существующие строки не меняются, прежний код
(откат релиза) их не читает и не пишет. Значения только у вида client_invite (ck_access_grant_invite_terms).

contact_name, contact_phone: контакт клиента; при регистрации переносятся в client.contact_* (client_contacts).
note: внутренний комментарий админа к приглашению, клиенту не показывается.
start_mode: когда начинается обслуживание по тарифу из приглашения: signup (день регистрации), admin (после активации
администратором: при регистрации пакет не создается), date (с даты start_on, но не раньше дня регистрации).
package_kind, price_minor, term_months, trial_days: условия пакета (вид, цена в месяц в копейках только у paid, срок
месяцами у paid и free, срок днями у trial). Цена видна только разделу «finance».
package_applied_at: когда пакет из приглашения создан (при регистрации или активацией админа).
invited_client_id: клиент, созданный регистрацией по этому приглашению (только когда приглашение применено к новому
аккаунту); по нему ищется «Тариф ждет активации». ON DELETE SET NULL: клиент удален, ожидания нет.

Номер 0096 по распределению координатора; родитель 0093 (голова main на 18.12.2026 17:00 UTC). Перед слиянием
номер и down_revision сверяются с main (PR 956 берет 0094, PR 981 0095), голова alembic должна быть одна.

Revision ID: 0096
Revises: 0093
Create Date: 2026-12-18
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0096'
down_revision: Union[str, Sequence[str], None] = '0093'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

COLUMNS = ('contact_name', 'contact_phone', 'note', 'start_mode', 'start_on', 'package_kind', 'price_minor',
           'term_months', 'trial_days', 'package_applied_at', 'invited_client_id')
CHECKS = {
    'ck_access_grant_invite_terms': "kind = 'client_invite' OR (" + " AND ".join(c + " IS NULL" for c in COLUMNS) + ")",
    'ck_access_grant_start_mode': "start_mode IN ('signup', 'admin', 'date')",
    'ck_access_grant_start_on': "(start_on IS NULL OR start_mode = 'date') AND "
                                "(start_mode IS DISTINCT FROM 'date' OR start_on IS NOT NULL)",
    'ck_access_grant_package_kind': "package_kind IN ('paid', 'trial', 'free')",
    'ck_access_grant_price': "price_minor IS NULL OR (package_kind = 'paid' AND price_minor BETWEEN 1 AND "
                             "100000000000)",
    'ck_access_grant_term': "term_months IS NULL OR (term_months BETWEEN 1 AND 36 AND package_kind <> 'trial')",
    'ck_access_grant_trial': "(trial_days IS NULL OR (package_kind = 'trial' AND trial_days BETWEEN 1 AND 366)) "
                             "AND (package_kind IS DISTINCT FROM 'trial' OR trial_days IS NOT NULL)",
}


def upgrade() -> None:
    op.add_column('access_grant', sa.Column('contact_name', sa.String(200), nullable=True))
    op.add_column('access_grant', sa.Column('contact_phone', sa.String(32), nullable=True))
    op.add_column('access_grant', sa.Column('note', sa.String(500), nullable=True))
    op.add_column('access_grant', sa.Column('start_mode', sa.String(8), nullable=True))
    op.add_column('access_grant', sa.Column('start_on', sa.Date(), nullable=True))
    op.add_column('access_grant', sa.Column('package_kind', sa.String(8), nullable=True))
    op.add_column('access_grant', sa.Column('price_minor', sa.BigInteger(), nullable=True))
    op.add_column('access_grant', sa.Column('term_months', sa.SmallInteger(), nullable=True))
    op.add_column('access_grant', sa.Column('trial_days', sa.SmallInteger(), nullable=True))
    op.add_column('access_grant', sa.Column('package_applied_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('access_grant', sa.Column('invited_client_id', sa.Uuid(), nullable=True))
    op.create_foreign_key('fk_access_grant_invited_client', 'access_grant', 'client', ['invited_client_id'], ['id'],
                          ondelete='SET NULL')
    for name, condition in CHECKS.items():
        op.create_check_constraint(name, 'access_grant', condition)


def downgrade() -> None:
    for name in reversed(list(CHECKS)):
        op.drop_constraint(name, 'access_grant', type_='check')
    op.drop_constraint('fk_access_grant_invited_client', 'access_grant', type_='foreignkey')
    for col in reversed(COLUMNS):
        op.drop_column('access_grant', col)
