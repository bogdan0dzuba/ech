"""Подписи сайта и Дзена (Issue #1954, publishing/page_call.py).

Выкат ручной: проверка каналов у post_call становится шире (добавлены site и dzen), прежние строки ей подходят. Столбцы
новые и пустые. Прежний код пишет только tg, vk и threads и новых столбцов не знает.

Revision ID: 0188
Revises: 0187
Create Date: 2026-12-29
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0188'
down_revision: Union[str, Sequence[str], None] = '0187'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # destructive-ok: замена CHECK только расширяет допустимое (как 0153, 0169): добавлены каналы site и dzen, прежние
    # строки и прежний код новой проверке подходят
    op.drop_constraint('ck_post_call_channel', 'post_call', type_='check')
    op.create_check_constraint('ck_post_call_channel', 'post_call',
                               "channel IN ('site', 'dzen', 'tg', 'vk', 'threads')")
    op.add_column('publication', sa.Column('feed_call_text', sa.Text(), nullable=True))
    op.add_column('publication', sa.Column('feed_number', sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column('publication', 'feed_number')
    op.drop_column('publication', 'feed_call_text')
    op.execute("DELETE FROM post_call WHERE channel IN ('site', 'dzen')")
    op.drop_constraint('ck_post_call_channel', 'post_call', type_='check')
    op.create_check_constraint('ck_post_call_channel', 'post_call', "channel IN ('tg', 'vk', 'threads')")
