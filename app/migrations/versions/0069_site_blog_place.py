"""Где у клиента выходят статьи: ответ клиента в шаге «Как будут выходить статьи» (решение 768).

Только расширяющая: два новых столбца site.blog_place и site.blog_url. NULL = клиент еще не ответил, кабинет
задает вопрос; у клиентов с подтвержденным блогом на поддомене (client_blog.verified_at) ответ ставится subdomain.
Прежний код (откат релиза) столбцов не знает и не трогает. Откат (downgrade)
удаляет столбцы: ответы клиентов пропадут, кабинет спросит заново; других данных это не затрагивает.

Номер 0069 и родитель 0067: голова main на 16.12.2026 21:00 UTC 0067 (PR #684); 0065, 0066 и 0068 заявлены PR #717,
#718 и #744. Перед слиянием родитель = голова main на момент слияния, номер head+1 или следующий свободный; голова
должна быть ровно одна (docs/COORDINATION.md, раздел 6).

Revision ID: 0069
Revises: 0067
Create Date: 2026-12-16
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0069'
down_revision: Union[str, Sequence[str], None] = '0067'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('site', sa.Column('blog_place', sa.String(length=12), nullable=True))
    op.add_column('site', sa.Column('blog_url', sa.String(length=300), nullable=True))
    op.create_check_constraint('ck_site_blog_place', 'site',
                               "blog_place IS NULL OR blog_place IN ('path', 'subdomain', 'none')")
    # адрес раздела есть ровно у ответа path: path без адреса кабинет показать не может
    op.create_check_constraint('ck_site_blog_url_path', 'site',
                               "(blog_url IS NOT NULL) = (blog_place IS NOT NULL AND blog_place = 'path')")
    # у кого блог на поддомене уже работает (домен подтвержден), ответ известен: вопрос ему не задаем и блог не прячем.
    # Неподтвержденная заявка ответом не считается: клиент мог завести ее только потому, что кабинет предлагал поддомен
    op.execute("UPDATE site SET blog_place = 'subdomain' WHERE blog_place IS NULL AND client_id IN "
               "(SELECT client_id FROM client_blog WHERE verified_at IS NOT NULL)")


def downgrade() -> None:
    op.drop_constraint('ck_site_blog_url_path', 'site', type_='check')
    op.drop_constraint('ck_site_blog_place', 'site', type_='check')
    op.drop_column('site', 'blog_url')
    op.drop_column('site', 'blog_place')
