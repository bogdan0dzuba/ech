"""Канал «репозиторий сайта» (Issue #589, решение 131 предв., docs/SITE-REPO.md).

Только расширяющая:
- publication.repo_round (раунд PR) и publication.repo_blob_sha (blob SHA нашего файла статьи);
- новая таблица repo_access (доступ клиента к git-репозиторию сайта: токен только зашифрованным, формат статьи);
- publication.status получает значение awaiting (PR открыт или слит, страницы на сайте еще нет), отдельный частичный
  индекс для выбора таких строк публикатором (прежний ix_publication_open не трогаем);
- site.engine получает значение static (сайт собран генератором статики из репозитория).
Существующие строки остаются допустимыми, прежний код новых значений не создает и строки awaiting не захватывает.
Номер 0048 предварительный: перед слиянием `down_revision` ставится на голову main (docs/COORDINATION.md, раздел 6).
Откат: строки awaiting становятся unknown с needs_human (решает человек: PR мог быть слит), static становится unknown,
таблица repo_access удаляется (доступы клиентам придется выдать заново).

Revision ID: 0048
Revises: 0047
Create Date: 2026-12-16
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0048'
down_revision: Union[str, Sequence[str], None] = '0047'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OLD_PUB = "status IN ('pending', 'publishing', 'published', 'failed', 'unknown')"
NEW_PUB = "status IN ('pending', 'publishing', 'published', 'failed', 'unknown', 'awaiting')"
OLD_ENGINE = "engine IN ('wordpress', 'tilda', 'bitrix', 'other', 'unknown')"
NEW_ENGINE = "engine IN ('wordpress', 'tilda', 'bitrix', 'other', 'unknown', 'static')"
REASONS = ("token_invalid", "repo_not_found", "archived", "contents_unreadable", "pulls_unreadable", "forbidden",
           "network", "unexpected", "format", "client", "site_changed", "repo_moved")


def upgrade() -> None:
    # destructive-ok: только расширение списков допустимых значений ck_publication_status (awaiting) и ck_site_engine
    # (static); существующие строки остаются допустимыми, прежний код продолжает работать (образец миграции 0012).
    op.drop_constraint('ck_publication_status', 'publication', type_='check')
    op.create_check_constraint('ck_publication_status', 'publication', NEW_PUB)
    op.drop_constraint('ck_site_engine', 'site', type_='check')
    op.create_check_constraint('ck_site_engine', 'site', NEW_ENGINE)
    # раунд PR (растет только по решению человека после закрытого без слияния PR) и blob SHA нашего файла статьи
    op.add_column('publication', sa.Column('repo_round', sa.SmallInteger(), server_default='0', nullable=False))
    op.add_column('publication', sa.Column('repo_blob_sha', sa.String(length=40), nullable=True))
    op.create_index('ix_publication_awaiting', 'publication', ['client_id', 'channel'],
                    postgresql_where=sa.text("status = 'awaiting'"))
    op.create_table(
        'repo_access',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('client_id', sa.Uuid(), nullable=False),
        sa.Column('provider', sa.String(length=16), server_default='github', nullable=False),
        sa.Column('repo', sa.String(length=141), nullable=True),
        sa.Column('base_branch', sa.String(length=100), nullable=True),
        sa.Column('token_enc', sa.LargeBinary(), nullable=True),
        sa.Column('token_last4', sa.String(length=4), nullable=True),
        sa.Column('token_expires_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('format', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'),
                  nullable=True),
        sa.Column('format_confirmed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('reason', sa.String(length=32), nullable=True),
        sa.Column('consented_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_by', sa.Uuid(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('checked_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_check_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('revoked_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("provider IN ('github')", name='ck_repo_access_provider'),
        sa.CheckConstraint("status IN ('active', 'needs_action', 'revoked')", name='ck_repo_access_status'),
        sa.CheckConstraint(
            "(status = 'revoked' AND token_enc IS NULL AND token_last4 IS NULL AND repo IS NULL) OR "
            "(status <> 'revoked' AND token_enc IS NOT NULL AND token_last4 IS NOT NULL AND repo IS NOT NULL "
            "AND consented_at IS NOT NULL)",
            name='ck_repo_access_secret'),
        sa.CheckConstraint("reason IS NULL OR reason IN (%s)" % ", ".join("'%s'" % r for r in REASONS),
                           name='ck_repo_access_reason'),
        sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['created_by'], ['app_user.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('client_id', name='uq_repo_access_client'),
    )


def downgrade() -> None:
    op.drop_table('repo_access')
    op.drop_column('publication', 'repo_blob_sha')
    op.drop_column('publication', 'repo_round')
    op.drop_index('ix_publication_awaiting', table_name='publication')
    op.execute("UPDATE publication SET status = 'unknown', needs_human = true, "
               "last_reason = 'downgrade_from_awaiting' WHERE status = 'awaiting'")
    op.execute("UPDATE site SET engine = 'unknown' WHERE engine = 'static'")
    op.drop_constraint('ck_site_engine', 'site', type_='check')
    op.create_check_constraint('ck_site_engine', 'site', OLD_ENGINE)
    op.drop_constraint('ck_publication_status', 'publication', type_='check')
    op.create_check_constraint('ck_publication_status', 'publication', OLD_PUB)
