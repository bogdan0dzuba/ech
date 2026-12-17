"""Подключение Тильды у клиента: проект и адрес потока в админке Тильды (Issue #807, docs/TILDA-PUBLISHER.md).

Только расширяющая: два новых столбца site.tilda_project_id и site.tilda_feed_url. Задает только админ Echo AI
после проверки соавторства нашей учетки в проекте клиента (клиент их не видит и не меняет); NULL у обоих = канала
Тильды у клиента нет. Публичный адрес блога на Тильде берется из ответа клиента «В разделе моего сайта»
(site.blog_url, решение 768). Прежний код (откат релиза) столбцов не знает и не трогает. Откат (downgrade) удаляет
столбцы: подключения Тильды придется задать заново, других данных это не затрагивает.

Номер 0075 и родитель 0073 предварительные (после PR 810 родитель 0074): перед слиянием родитель = голова main, номер head+1 или следующий
свободный; голова должна быть ровно одна (docs/COORDINATION.md, раздел 6).

Revision ID: 0075
Revises: 0073
Create Date: 2026-12-17
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0075'
down_revision: Union[str, Sequence[str], None] = '0073'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('site', sa.Column('tilda_project_id', sa.String(length=12), nullable=True))
    op.add_column('site', sa.Column('tilda_feed_url', sa.String(length=300), nullable=True))
    # оба поля вместе или ни одного; project_id только цифры без ведущего нуля (как у tilda_config.check_project)
    op.create_check_constraint('ck_site_tilda', 'site',
                               "(tilda_project_id IS NULL) = (tilda_feed_url IS NULL) AND "
                               "(tilda_project_id IS NULL OR tilda_project_id ~ '^[1-9][0-9]{0,11}$')")
    # один проект Тильды у одного клиента (NULL уникальности не мешают)
    op.create_unique_constraint('uq_site_tilda_project', 'site', ['tilda_project_id'])


def downgrade() -> None:
    op.drop_constraint('uq_site_tilda_project', 'site', type_='unique')
    op.drop_constraint('ck_site_tilda', 'site', type_='check')
    op.drop_column('site', 'tilda_feed_url')
    op.drop_column('site', 'tilda_project_id')
