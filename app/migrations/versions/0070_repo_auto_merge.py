"""Автослияние PR статьи по согласию клиента (канал «репозиторий сайта», Issue #755).

Только расширяющая. repo_access: auto_merge_at и auto_merge_version (согласие клиента и версия его текста, пусто =
выключено) и CHECK ck_repo_access_auto_merge (оба пусты или оба заданы; у отключенного доступа согласия нет).
publication: merge_tries (отказы GitHub в слиянии раунда) с server_default 0: прежний код после отката релиза
вставляет строки без столбца. Прежний код новые столбцы не читает: автослияние просто не идет. Откат (downgrade)
удаляет столбцы и CHECK: согласия клиентов пропадают (их надо дать заново), это допустимо, режим выключен по умолчанию.

Номер 0070 и родитель 0067: голова main на 16.12.2026 22:05 UTC 0067 (PR #766 влит поверх); 0065, 0066, 0068 и 0069
заявлены открытыми PR #717, #718, #744, #768. Перед слиянием родитель = голова main на момент слияния, голова одна
(docs/COORDINATION.md, раздел 6).

Revision ID: 0070
Revises: 0067
Create Date: 2026-12-16
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0070'
down_revision: Union[str, Sequence[str], None] = '0067'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('repo_access', sa.Column('auto_merge_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('repo_access', sa.Column('auto_merge_version', sa.String(length=32), nullable=True))
    op.create_check_constraint(
        'ck_repo_access_auto_merge', 'repo_access',
        "(auto_merge_at IS NULL) = (auto_merge_version IS NULL) AND (status <> 'revoked' OR auto_merge_at IS NULL)")
    op.add_column('publication', sa.Column('merge_tries', sa.SmallInteger(), server_default='0', nullable=False))


def downgrade() -> None:
    op.drop_column('publication', 'merge_tries')
    op.drop_constraint('ck_repo_access_auto_merge', 'repo_access', type_='check')
    op.drop_column('repo_access', 'auto_merge_version')
    op.drop_column('repo_access', 'auto_merge_at')
