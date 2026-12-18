"""Контакты клиента и почта из Яндекс ID (поручение владельца 18.12.2026, раздел «Клиенты», п. 1; решение 949).

Только расширяющая: новые колонки, все допускают NULL, существующие строки не меняются, прежний код (откат релиза)
их не читает и не пишет.

client.contact_name, contact_email, contact_phone: контакт для связи по клиенту (имя, почта, телефон), задает админ с
разделом «Клиенты» (перенос из приглашения клиента отложен, решение 949).
Контактная почта не способ входа и не подтверждается.
contact_updated_at и contact_updated_by: кто и когда менял контакты последним.
app_user.yandex_email, yandex_email_at: адрес, который Яндекс ID отдал по праву login:email при входе (выключатель
ECHO_YANDEX_EMAIL). Не способ входа и без UNIQUE: один адрес может прийти двум аккаунтам, аккаунты по нему не
связываются и не объединяются. Способ входа по почте появляется только после кода из письма (app_user.email).

Удаление данных клиента стирает контакты (client_delete), удаление человека удаляет строку app_user целиком.

Номер 0093, родитель 0088 (голова main на 18.12.2026 15:10 UTC). С 15:30 UTC на main 0089 (PR 944); 0090 у PR 942,
0092 у PR 945; перед слиянием номер и down_revision сверяются с main, голова должна быть ровно одна
(docs/COORDINATION.md, раздел 6).

Revision ID: 0093
Revises: 0088
Create Date: 2026-12-18
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0093'
down_revision: Union[str, Sequence[str], None] = '0088'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('client', sa.Column('contact_name', sa.String(200), nullable=True))
    op.add_column('client', sa.Column('contact_email', sa.String(254), nullable=True))
    op.add_column('client', sa.Column('contact_phone', sa.String(32), nullable=True))
    op.add_column('client', sa.Column('contact_updated_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('client', sa.Column('contact_updated_by', sa.Uuid(), nullable=True))
    op.create_foreign_key('fk_client_contact_updated_by', 'client', 'app_user', ['contact_updated_by'], ['id'],
                          ondelete='SET NULL')
    op.create_check_constraint('ck_client_contact_email_lower', 'client', 'contact_email = lower(contact_email)')
    op.add_column('app_user', sa.Column('yandex_email', sa.String(254), nullable=True))
    op.add_column('app_user', sa.Column('yandex_email_at', sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint('ck_app_user_yandex_email_lower', 'app_user', 'yandex_email = lower(yandex_email)')


def downgrade() -> None:
    op.drop_constraint('ck_app_user_yandex_email_lower', 'app_user', type_='check')
    op.drop_column('app_user', 'yandex_email_at')
    op.drop_column('app_user', 'yandex_email')
    op.drop_constraint('ck_client_contact_email_lower', 'client', type_='check')
    op.drop_constraint('fk_client_contact_updated_by', 'client', type_='foreignkey')
    for col in ('contact_updated_by', 'contact_updated_at', 'contact_phone', 'contact_email', 'contact_name'):
        op.drop_column('client', col)
