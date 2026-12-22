"""Срок платного тарифа начинается с первой статьи клиента на сайте (решение __PR__).

Добавляющая: столбец service_package.awaits_first_article и действие start в истории тарифа. Открытые платные тарифы без
явного последнего дня у клиентов, чья первая статья еще не вышла, отмечаются ожидающими: записанная дата начала не
меняется. Прежний код столбца не знает и считает срок от записанной даты. Откат удаляет столбец и записи start; срок и
периоды оплат, уже начатые первой статьей, остаются.

Revision ID: 0116
Revises: 0115
Create Date: 2026-12-23
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0116'
down_revision: Union[str, Sequence[str], None] = '0115'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

ACTIONS = ('assign', 'replace', 'extend', 'end', 'suspend', 'resume', 'close', 'internal_on', 'internal_off')
CHECK = 'ck_service_package_event_action'


def _actions(names) -> None:
    op.drop_constraint(CHECK, 'service_package_event', type_='check')
    op.create_check_constraint(CHECK, 'service_package_event', "action IN (%s)" % ", ".join(f"'{a}'" for a in names))


def upgrade() -> None:
    op.add_column('service_package', sa.Column('awaits_first_article', sa.Boolean(), nullable=False,
                                               server_default=sa.text('false')))
    op.execute("""
        UPDATE service_package p SET awaits_first_article = true
        WHERE p.closed_at IS NULL AND p.kind = 'paid' AND p.ends_on IS NULL
          AND NOT EXISTS (SELECT 1 FROM publication b WHERE b.client_id = p.client_id AND b.channel = 'site'
                          AND b.published_at IS NOT NULL)
    """)
    _actions((*ACTIONS, 'start'))


def downgrade() -> None:
    op.execute("DELETE FROM service_package_event WHERE action = 'start'")
    _actions(ACTIONS)
    op.drop_column('service_package', 'awaits_first_article')
