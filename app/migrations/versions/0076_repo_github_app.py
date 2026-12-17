"""Доступ к репозиторию сайта через GitHub App Echo AI (Issue #757, этап 5 docs/SITE-REPO.md, docs/GITHUB-APP.md).

Только расширяющая. repo_access: method ('token' ключ клиента, как было; 'app' установка нашего приложения),
installation_id и repository_id (номера GitHub, секрета на клиента нет), CHECK ck_repo_access_method, уникальный
индекс uq_repo_access_repository (один репозиторий у одного клиента); CHECK
ck_repo_access_secret заменяется: у 'token' по-прежнему токен и маска, у 'app' их нет, а есть оба номера; у отключенного
доступа ничего. Причины ck_repo_access_reason дополнены app_removed, app_repo_removed, app_suspended.

Откат релиза ниже этого: прежний код не знает method и у строк 'app' попытается расшифровать пустой токен (сбой на
клиенте, не на всех). Перед таким откатом поставить на паузу клиентов с method = 'app' (как при откате ниже этапа 2,
SITE-REPO.md, раздел 7). downgrade удаляет строки 'app' (доступ клиент подключает заново) и возвращает прежние CHECK.

Номер 0076 и родитель 0073 предварительные: голова main на 17.12.2026 09:40 UTC 0073 (PR #812), 0074 и 0075 заявлены
открытыми PR #810, #813. Перед слиянием родитель = голова main на момент слияния, голова одна
(docs/COORDINATION.md, раздел 6).

Revision ID: 0076
Revises: 0073
Create Date: 2026-12-17
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0076'
down_revision: Union[str, Sequence[str], None] = '0073'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OLD_REASONS = ("token_invalid", "repo_not_found", "archived", "contents_unreadable", "pulls_unreadable",
               "forbidden", "network", "unexpected", "format", "client", "site_changed", "repo_moved")
NEW_REASONS = OLD_REASONS + ("app_removed", "app_repo_removed", "app_suspended")
OLD_SECRET = ("(status = 'revoked' AND token_enc IS NULL AND token_last4 IS NULL AND repo IS NULL) OR "
              "(status <> 'revoked' AND token_enc IS NOT NULL AND token_last4 IS NOT NULL AND repo IS NOT NULL "
              "AND consented_at IS NOT NULL)")
NEW_SECRET = ("(status = 'revoked' AND token_enc IS NULL AND token_last4 IS NULL AND repo IS NULL "
              "AND installation_id IS NULL AND repository_id IS NULL) OR "
              "(status <> 'revoked' AND repo IS NOT NULL AND consented_at IS NOT NULL AND ("
              "(method = 'token' AND token_enc IS NOT NULL AND token_last4 IS NOT NULL "
              "AND installation_id IS NULL AND repository_id IS NULL) OR "
              "(method = 'app' AND token_enc IS NULL AND token_last4 IS NULL "
              "AND installation_id IS NOT NULL AND repository_id IS NOT NULL)))")


def _reasons(values) -> str:
    return "reason IS NULL OR reason IN (%s)" % ", ".join("'%s'" % r for r in values)


def upgrade() -> None:
    op.add_column('repo_access', sa.Column('method', sa.String(length=8), server_default='token', nullable=False))
    op.add_column('repo_access', sa.Column('installation_id', sa.BigInteger(), nullable=True))
    op.add_column('repo_access', sa.Column('repository_id', sa.BigInteger(), nullable=True))
    op.create_check_constraint('ck_repo_access_method', 'repo_access', "method IN ('token', 'app')")
    op.create_index('uq_repo_access_repository', 'repo_access', ['repository_id'], unique=True,
                    postgresql_where=sa.text('repository_id IS NOT NULL'))
    # destructive-ok: замена двух CHECK только расширяет допустимое (как 0062, 0064): строки прежнего кода
    # (method по умолчанию 'token', номера установки NULL) проходят новый ck_repo_access_secret так же, как старый;
    # причины только добавлены
    op.drop_constraint('ck_repo_access_secret', 'repo_access', type_='check')
    op.create_check_constraint('ck_repo_access_secret', 'repo_access', NEW_SECRET)
    op.drop_constraint('ck_repo_access_reason', 'repo_access', type_='check')
    op.create_check_constraint('ck_repo_access_reason', 'repo_access', _reasons(NEW_REASONS))


def downgrade() -> None:
    op.execute("DELETE FROM repo_access WHERE method = 'app'")
    op.execute("UPDATE repo_access SET reason = NULL "
               "WHERE reason IN ('app_removed', 'app_repo_removed', 'app_suspended')")
    op.drop_constraint('ck_repo_access_reason', 'repo_access', type_='check')
    op.create_check_constraint('ck_repo_access_reason', 'repo_access', _reasons(OLD_REASONS))
    op.drop_constraint('ck_repo_access_secret', 'repo_access', type_='check')
    op.create_check_constraint('ck_repo_access_secret', 'repo_access', OLD_SECRET)
    op.drop_index('uq_repo_access_repository', table_name='repo_access')
    op.drop_constraint('ck_repo_access_method', 'repo_access', type_='check')
    op.drop_column('repo_access', 'repository_id')
    op.drop_column('repo_access', 'installation_id')
    op.drop_column('repo_access', 'method')
