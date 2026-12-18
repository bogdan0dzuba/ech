"""Передача подключения автоматической публикации: агенту, разработчику или на потом (кабинет, экран «Статьи»).

Только расширяющая. site.publish_handoff: кому клиент передал подключение (agent, developer, later), NULL = не
передавал; site.publish_handoff_at: когда. Передача сама подключением не является: единый статус подключения
(echo_api/publish_connection.py) считается по действующему доступу и ответу клиента, а эта отметка лишь выбирает между
«нужно действие клиента» и «ожидается подключение разработчиком или агентом».

Номер 0079, родитель 0078. Перед слиянием родитель = голова main на момент слияния, голова одна
(docs/COORDINATION.md, раздел 6).
Откат: колонки и ограничение удаляются; отметки передачи теряются (статус подключения от них не зависит).

Revision ID: 0079
Revises: 0078
Create Date: 2026-12-18
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0079'
down_revision: Union[str, Sequence[str], None] = '0078'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('site', sa.Column('publish_handoff', sa.String(length=12), nullable=True))
    op.add_column('site', sa.Column('publish_handoff_at', sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint('ck_site_publish_handoff', 'site',
                               "publish_handoff IS NULL OR publish_handoff IN ('agent', 'developer', 'later')")


def downgrade() -> None:
    op.drop_constraint('ck_site_publish_handoff', 'site', type_='check')
    op.drop_column('site', 'publish_handoff_at')
    op.drop_column('site', 'publish_handoff')
