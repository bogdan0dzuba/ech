"""Сайт клиента: выбранный сайт Google Search Console и ресурс GA4 (Issue #332).

Только расширяющая: две колонки, допускающие NULL (NULL = не выбрано). Токены Google хранятся в connection
(provider = 'google') без изменения схемы: уникальность (client_id, provider) уже есть.

Revision ID: 0040
Revises: 0039
Create Date: 2026-12-14
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0040'
# номер и родитель выставлены по main на 15.12.2026 (голова 0039); номер берет сливаемый PR (COORDINATION, раздел 6)
down_revision = '0039'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('site', sa.Column('gsc_site_url', sa.String(length=300), nullable=True))
    op.add_column('site', sa.Column('ga4_property_id', sa.String(length=20), nullable=True))


def downgrade() -> None:
    op.drop_column('site', 'ga4_property_id')
    op.drop_column('site', 'gsc_site_url')
