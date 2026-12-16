"""Индекс страниц сайта для стратегии и решения человека по темам (Issue #624, A9-02, решение 137 предв.).

Только расширяющая: три новые таблицы, существующие не меняются.
- site_index: состояние индекса страниц сайта клиента (адреса карты сайта целиком и страницы обхода, ход дочитывания);
- site_index_page: ответ сайта по каждому адресу индекса (вид ответа, title, h1, noindex, свои ссылки страницы),
  без текста страниц;
- strategy_topic_review: решение человека Echo AI по теме стратегии («новая» вместо «нужна проверка» или «отказ»).
Номер 0050 предварительный (0050 заявлена и PR #645: кто вливается вторым, берет следующий номер); перед слиянием
`down_revision` сверяется с головой main (docs/COORDINATION.md, раздел 6).
Откат: таблицы удаляются; индекс страниц заново наполнит следующий запуск плана оптимизации, решения по темам придется
принять заново (стратегия вернется к «нужна проверка»).

Revision ID: 0050
Revises: 0049
Create Date: 2026-12-16
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0050'
down_revision: Union[str, Sequence[str], None] = '0049'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('site_index',
    sa.Column('client_id', sa.Uuid(), nullable=False),
    sa.Column('site_id', sa.Uuid(), nullable=False),
    sa.Column('site_url', sa.String(length=255), nullable=False),
    sa.Column('targets', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.Column('sitemap_count', sa.Integer(), server_default='0', nullable=False),
    sa.Column('sitemap_state', sa.String(length=16), nullable=False),
    sa.Column('targets_cut', sa.Boolean(), server_default='false', nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('running', sa.Boolean(), server_default='false', nullable=False),
    sa.Column('heartbeat_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('stop', sa.String(length=16), nullable=True),
    sa.Column('pass_id', sa.String(length=32), nullable=True),
    sa.CheckConstraint("sitemap_state IN ('complete', 'partial', 'none')", name='ck_site_index_sitemap'),
    sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['site_id', 'client_id'], ['site.id', 'site.client_id'], name='fk_site_index_site',
                            ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('client_id')
    )
    op.create_table('site_index_page',
    sa.Column('client_id', sa.Uuid(), nullable=False),
    sa.Column('url', sa.String(length=2048), nullable=False),
    sa.Column('site_id', sa.Uuid(), nullable=False),
    sa.Column('kind', sa.String(length=16), nullable=False),
    sa.Column('status', sa.SmallInteger(), nullable=True),
    sa.Column('final_url', sa.String(length=2048), nullable=True),
    sa.Column('title', sa.String(length=300), nullable=True),
    sa.Column('h1', sa.String(length=120), nullable=True),
    sa.Column('noindex', sa.Boolean(), server_default='false', nullable=False),
    sa.Column('links', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=True),
    sa.Column('links_lost', sa.SmallInteger(), server_default='0', nullable=False),
    sa.Column('fetched_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("kind IN ('page', 'gone', 'file', 'offsite', 'robots', 'unreadable')",
                       name='ck_site_index_page_kind'),
    sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['site_id', 'client_id'], ['site.id', 'site.client_id'], name='fk_site_index_page_site',
                            ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('client_id', 'url')
    )
    op.create_table('strategy_topic_review',
    sa.Column('client_id', sa.Uuid(), nullable=False),
    sa.Column('site_id', sa.Uuid(), nullable=False),
    sa.Column('topic_key', sa.String(length=200), nullable=False),
    sa.Column('query', sa.String(length=200), nullable=False),
    sa.Column('decision', sa.String(length=8), nullable=False),
    sa.Column('reason', sa.String(length=500), nullable=False),
    sa.Column('decided_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('decided_by', sa.Uuid(), nullable=True),
    sa.CheckConstraint("decision IN ('new', 'refuse')", name='ck_strategy_topic_review_decision'),
    sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['decided_by'], ['app_user.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['site_id', 'client_id'], ['site.id', 'site.client_id'],
                            name='fk_strategy_topic_review_site', ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('client_id', 'site_id', 'topic_key')
    )


def downgrade() -> None:
    op.drop_table('strategy_topic_review')
    op.drop_table('site_index_page')
    op.drop_table('site_index')
