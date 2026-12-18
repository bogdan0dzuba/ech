"""Причины repo_protected и repo_not_allowed у доступа к репозиторию сайта (решение 895, (1), часть 3).

Только расширяющая: CHECK ck_repo_access_reason дополнен двумя причинами защиты репозиториев продукта Echo AI
(`echo_api.gh_guard`): repo_protected (репозиторий продукта по номеру) и repo_not_allowed (репозиторий аккаунта под
охраной вне разрешенного списка). Строки прежнего кода проходят новый CHECK так же, как старый.

Номер 0089 назначил координатор 18.12.2026 (0088 у PR 937, оперативные числа); пока PR 937 не влит, родитель 0087.
Перед слиянием родитель = голова main на момент слияния, голова одна (docs/COORDINATION.md, раздел 6).
Откат: строки с новыми причинами получают причину forbidden (доступ остается needs_action, клиент видит «нужно
действие»), CHECK возвращается прежний.

Revision ID: 0089
Revises: 0087
Create Date: 2026-12-18
"""
from typing import Sequence, Union

from alembic import op

revision: str = '0089'
down_revision: Union[str, Sequence[str], None] = '0087'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OLD_REASONS = ("token_invalid", "repo_not_found", "archived", "contents_unreadable", "pulls_unreadable",
               "forbidden", "network", "unexpected", "format", "client", "site_changed", "repo_moved",
               "app_removed", "app_repo_removed", "app_suspended")
NEW_REASONS = OLD_REASONS + ("repo_protected", "repo_not_allowed")


def _reasons(values) -> str:
    return "reason IS NULL OR reason IN (%s)" % ", ".join("'%s'" % r for r in values)


def upgrade() -> None:
    # destructive-ok: замена CHECK только расширяет допустимое (как 0076): причины только добавлены
    op.drop_constraint('ck_repo_access_reason', 'repo_access', type_='check')
    op.create_check_constraint('ck_repo_access_reason', 'repo_access', _reasons(NEW_REASONS))


def downgrade() -> None:
    op.execute("UPDATE repo_access SET reason = 'forbidden' WHERE reason IN ('repo_protected', 'repo_not_allowed')")
    op.drop_constraint('ck_repo_access_reason', 'repo_access', type_='check')
    op.create_check_constraint('ck_repo_access_reason', 'repo_access', _reasons(OLD_REASONS))
