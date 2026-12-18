"""Предложение формата статьи и его источник (решение 895 (4), часть 4; docs/SITE-REPO-ISOLATION.md, раздел 6).

Только расширяющая: три столбца в repo_access, существующие не меняются.
- format_proposal (JSONB): последнее предложение сервера по репозиторию клиента (договор `.echo-ai.json` или
  распознавание генератора): формат или null, коды предупреждений, сведения проверки (пути, число статей, имена работ
  сборки; текста статей нет), источник, уверенность (high: подтверждает владелец клиента; team: команда Echo AI) и
  репозиторий, по которому оно составлено. Предложение ничего не публикует.
- format_proposed_at: когда составлено (вместе с format_proposal: оба пусты или оба заданы).
- format_source: откуда подтвержденный формат: contract или detect (подтвердил владелец клиента предложение этого
  источника), admin (сохранил админ Echo AI). У форматов до миграции пусто (подтверждал админ).

Номер 0099 дал координатор: 0098 у открытого PR 1016. Пока 1016 не слит, родитель 0097 (голова main); после его
слияния родитель 0098. Перед слиянием родитель = голова main на момент слияния, голова одна (docs/COORDINATION.md, раздел 6).
Откат: столбцы удаляются; предложения теряются (их можно составить заново), подтвержденные форматы остаются.

Revision ID: 0099
Revises: 0097
Create Date: 2026-12-18
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0099'
down_revision: Union[str, Sequence[str], None] = '0097'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('repo_access', sa.Column('format_proposal', postgresql.JSONB(), nullable=True))
    op.add_column('repo_access', sa.Column('format_proposed_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('repo_access', sa.Column('format_source', sa.String(length=16), nullable=True))
    op.create_check_constraint('ck_repo_access_format_source', 'repo_access',
                               "format_source IS NULL OR format_source IN ('contract', 'detect', 'admin')")
    op.create_check_constraint('ck_repo_access_format_proposal', 'repo_access',
                               "(format_proposal IS NULL) = (format_proposed_at IS NULL)")


def downgrade() -> None:
    op.drop_constraint('ck_repo_access_format_proposal', 'repo_access', type_='check')
    op.drop_constraint('ck_repo_access_format_source', 'repo_access', type_='check')
    op.drop_column('repo_access', 'format_source')
    op.drop_column('repo_access', 'format_proposed_at')
    op.drop_column('repo_access', 'format_proposal')
