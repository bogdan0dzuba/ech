"""Исполнение удаления данных клиента: статус клиента deleted, дата исполнения и итог отзыва доступов у заявки
(Issue #627, PR 2 плана, docs/DATA-DELETION.md, разделы 5.1-5.4, решение 139).

Только расширяющая. ck_client_status получает значение deleted (строка клиента после исполнения становится
обезличенной заглушкой, на нее ссылаются денежные записи). У deletion_request три новых пустых колонки:
executed_at (дата исполнения, ее пишет только `python -m echo_api.client_delete --apply`), revoked_at и revoke_state
(когда и с каким итогом отозваны внешние доступы: только коды итога по видам доступа, без токенов, адресов и имен).
Проверка ck_deletion_request_done: статус done тогда и только тогда, когда есть дата исполнения; done до этой миграции
никто не ставил (решение 79), поэтому существующие строки ей удовлетворяют. Прежний код (откат релиза) этих колонок
не читает и статусов deleted и done не пишет.
Откат (downgrade) отказывает, если удаление уже исполнялось хотя бы раз (есть клиент deleted или заявка с датой
исполнения): прежняя проверка статуса не пропустит заглушку, а стирание даты исполнения потеряло бы учет удалений.

Номер 0057 по очереди координатора 16.12.2026: 0055 у PR #678, 0056 у PR #683, этот PR вливается после них.
Родитель 0055 (#678 влит); после влития #683 родитель 0056. Перед слиянием номер и down_revision
сверяются с main, голова должна быть ровно одна (docs/COORDINATION.md, раздел 6).

Revision ID: 0057
Revises: 0055
Create Date: 2026-12-16
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0057'
down_revision: Union[str, Sequence[str], None] = '0055'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OLD_STATUS = "status IS NULL OR status IN ('trial', 'active', 'suspended', 'closed')"
NEW_STATUS = "status IS NULL OR status IN ('trial', 'active', 'suspended', 'closed', 'deleted')"


def upgrade() -> None:
    # destructive-ok: только расширение списка допустимых статусов клиента (deleted) в ck_client_status; существующие
    # строки остаются допустимыми, прежний код продолжает работать.
    op.drop_constraint('ck_client_status', 'client', type_='check')
    op.create_check_constraint('ck_client_status', 'client', NEW_STATUS)
    op.add_column('deletion_request', sa.Column('executed_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('deletion_request', sa.Column('revoked_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('deletion_request', sa.Column('revoke_state', postgresql.JSONB(astext_type=sa.Text()),
                                                nullable=True))
    op.create_check_constraint('ck_deletion_request_done', 'deletion_request',
                               "(status = 'done') = (executed_at IS NOT NULL)")


def downgrade() -> None:
    bind = op.get_bind()
    used = bind.execute(sa.text(
        "SELECT (SELECT count(*) FROM client WHERE status = 'deleted') "
        "+ (SELECT count(*) FROM deletion_request WHERE executed_at IS NOT NULL OR revoked_at IS NOT NULL "
        "OR revoke_state IS NOT NULL)")).scalar()
    if used:
        raise RuntimeError('0057: удаление данных уже исполнялось или доступы отозваны (хотя бы частично): '
                           'откат стер бы учет исполнения и не пропустил бы заглушку клиента. '
                           'Откатывайте только код, не миграцию.')
    op.drop_constraint('ck_deletion_request_done', 'deletion_request', type_='check')
    op.drop_column('deletion_request', 'revoke_state')
    op.drop_column('deletion_request', 'revoked_at')
    op.drop_column('deletion_request', 'executed_at')
    op.drop_constraint('ck_client_status', 'client', type_='check')
    op.create_check_constraint('ck_client_status', 'client', OLD_STATUS)
