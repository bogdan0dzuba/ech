"""Журнал настройки сайта знает действие counter_reading: учет чтения статей в счетчике Метрики (Issue #2193).

Только расширяет проверку: прежние строки и прежний код ей подходят. Номер 0201 выдан координатором.
Откат миграции: записи журнала об этом действии удаляются, сами настройки счетчиков остаются.

Revision ID: 0201
Revises: 0200
Create Date: 2027-01-02
"""
from typing import Sequence, Union

from alembic import op

revision: str = '0201'
down_revision: Union[str, Sequence[str], None] = '0200'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

BEFORE = "'counter_create', 'webmaster_add', 'install_blog', 'install_wordpress', 'install_repo'"


def upgrade() -> None:
    # destructive-ok: замена CHECK только расширяет допустимое (как 0188): добавлено действие counter_reading
    op.drop_constraint('ck_site_setup_op_action', 'site_setup_op', type_='check')
    op.create_check_constraint('ck_site_setup_op_action', 'site_setup_op',
                               "action IN (%s, 'counter_reading')" % BEFORE)


def downgrade() -> None:
    op.execute("DELETE FROM site_setup_op WHERE action = 'counter_reading'")
    op.drop_constraint('ck_site_setup_op_action', 'site_setup_op', type_='check')
    op.create_check_constraint('ck_site_setup_op_action', 'site_setup_op', "action IN (%s)" % BEFORE)
