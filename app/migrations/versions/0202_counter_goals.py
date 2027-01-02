"""Журнал настройки сайта знает действие counter_goals: цели-заявки в счетчике Метрики (Issue #2233).

Только расширяет проверку: прежние строки и прежний код ей подходят. Номер 0202 выдан координатором.
Откат миграции: записи журнала об этом действии удаляются, сами цели в счетчиках остаются.

Revision ID: 0202
Revises: 0201
Create Date: 2027-01-02
"""
from typing import Sequence, Union

from alembic import op

revision: str = '0202'
down_revision: Union[str, Sequence[str], None] = '0201'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

BEFORE = "'counter_create', 'webmaster_add', 'install_blog', 'install_wordpress', 'install_repo', " \
         "'counter_reading'"


def upgrade() -> None:
    # destructive-ok: замена CHECK только расширяет допустимое (как 0201): добавлено действие counter_goals
    op.drop_constraint('ck_site_setup_op_action', 'site_setup_op', type_='check')
    op.create_check_constraint('ck_site_setup_op_action', 'site_setup_op',
                               "action IN (%s, 'counter_goals')" % BEFORE)


def downgrade() -> None:
    op.execute("DELETE FROM site_setup_op WHERE action = 'counter_goals'")
    op.drop_constraint('ck_site_setup_op_action', 'site_setup_op', type_='check')
    op.create_check_constraint('ck_site_setup_op_action', 'site_setup_op', "action IN (%s)" % BEFORE)
