"""Отключение сайта владельцем проекта (решение 916 предв., просьба владельца 18.12.2026).

Только расширяющая. client.site_off_at и client.site_off_by: сайт отключен владельцем проекта, вся работа по клиенту
стоит (service_hold.SITE_OFF, полная ступень), данные и доступы к сервисам сохраняются. Пишет и снимает только
кабинет владельца (POST /api/site/off и /api/site/on), отметки в журнале клиента site.off и site.on.

Номер 0085, родитель 0081 (голова main на 18.12.2026 12:20 UTC; номера 0082-0084 заняты PR 886, 894, 900). Перед
слиянием родитель = голова main на момент слияния, голова одна (docs/COORDINATION.md, раздел 6).
Откат: столбцы удаляются; отключенный сайт после отката считается включенным (работа по клиенту возобновится).

Revision ID: 0085
Revises: 0081
Create Date: 2026-12-18
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0085'
down_revision: Union[str, Sequence[str], None] = '0081'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('client', sa.Column('site_off_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('client', sa.Column('site_off_by', sa.Uuid(), nullable=True))
    op.create_foreign_key('fk_client_site_off_by', 'client', 'app_user', ['site_off_by'], ['id'], ondelete='SET NULL')


def downgrade() -> None:
    op.drop_constraint('fk_client_site_off_by', 'client', type_='foreignkey')
    op.drop_column('client', 'site_off_by')
    op.drop_column('client', 'site_off_at')
