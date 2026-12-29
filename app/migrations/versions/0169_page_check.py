"""Своя суточная проверка страниц карты сайта (Issue #1768, docs/PAGE-WATCH.md, раздел 8).

Новая таблица page_check: память о плохих страницах сайта. У причин поиска (search_problem) третий источник, site:
список CHECK расширяется, прежние строки ему подходят. Прежний код новых строк не показывает и не трогает. Откат
удаляет строки источника site и таблицу: проверка соберет их заново за день-два.

Revision ID: 0169
Revises: 0178
Create Date: 2026-12-29
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0169'
down_revision: Union[str, Sequence[str], None] = '0178'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'page_check',
        sa.Column('client_id', sa.Uuid(), nullable=False),
        sa.Column('subject', sa.String(length=300), nullable=False),
        sa.Column('run_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('run_error', sa.String(length=40), nullable=True),
        sa.Column('trouble', sa.String(length=16), nullable=True),
        sa.Column('total', sa.Integer(), nullable=True),
        sa.Column('checked', sa.Integer(), nullable=False),
        sa.Column('cursor', sa.String(length=16), nullable=True),
        sa.Column('bad', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.CheckConstraint("trouble IS NULL OR trouble IN ('sitemap', 'unreachable')", name='ck_page_check_trouble'),
        sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('client_id'),
    )
    # destructive-ok: замена CHECK только расширяет допустимое (как 0129, 0153): добавлен источник site, прежние строки
    # и прежний код новое условие проходят, данные не удаляются
    op.drop_constraint('ck_search_problem_engine', 'search_problem', type_='check')
    op.create_check_constraint('ck_search_problem_engine', 'search_problem', "engine IN ('google', 'yandex', 'site')")


def downgrade() -> None:
    op.execute("DELETE FROM search_problem WHERE engine = 'site'")
    op.drop_constraint('ck_search_problem_engine', 'search_problem', type_='check')
    op.create_check_constraint('ck_search_problem_engine', 'search_problem', "engine IN ('google', 'yandex')")
    op.drop_table('page_check')
