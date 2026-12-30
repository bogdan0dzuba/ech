"""Статьи в ответах ИИ Google: источник google_genai у снимков article_window (Issue #2036).

Выкат ручной: проверка источника становится шире, прежние строки ей подходят, прежний код нового источника не пишет.
Откат кода только вместе с downgrade: прежний код не стирает строки google_genai при отключении Google (решение 110).

Revision ID: 0197
Revises: 0192
Create Date: 2026-12-29
"""
from typing import Sequence, Union

from alembic import op

revision: str = '0197'
down_revision: Union[str, Sequence[str], None] = '0192'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # destructive-ok: замена CHECK только расширяет допустимое (как 0153, 0188): добавлен google_genai
    op.drop_constraint('ck_article_window_source', 'article_window', type_='check')
    op.create_check_constraint('ck_article_window_source', 'article_window',
                               "source IN ('google_search', 'metrika', 'google_genai')")


def downgrade() -> None:
    op.execute("DELETE FROM article_window WHERE source = 'google_genai'")
    op.drop_constraint('ck_article_window_source', 'article_window', type_='check')
    op.create_check_constraint('ck_article_window_source', 'article_window', "source IN ('google_search', 'metrika')")
