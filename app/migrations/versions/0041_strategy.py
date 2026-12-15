"""Стратегия продвижения сайта клиента (Issue #452, docs/STRATEGY.md; номер решения выдается при слиянии).

Только расширяющая: столбец client.strategy_month_articles (NULL: не задан), ограничение uq_site_id_client на site
(опора составных ключей, данные не меняются: id уже уникален) и три новые таблицы. Откат удаляет таблицы стратегии
вместе с версиями, наборами тем и отклонениями клиента: перед откатом на боевой базе нужна копия (решение 6). Номер и
родитель предварительные: выставляются при слиянии по main (COORDINATION, раздел 6).

Revision ID: 0041
Revises: 0040
Create Date: 2026-12-15
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0041'
down_revision = '0040'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

JSONB = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql')


def upgrade() -> None:
    op.add_column('client', sa.Column('strategy_month_articles', sa.SmallInteger(), nullable=True))
    op.create_check_constraint('ck_client_strategy_month', 'client',
                               'strategy_month_articles IS NULL OR strategy_month_articles BETWEEN 1 AND 60')
    op.create_unique_constraint('uq_site_id_client', 'site', ['id', 'client_id'])
    op.create_table(
        'strategy_topic_set',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('client_id', sa.Uuid(), sa.ForeignKey('client.id', ondelete='CASCADE'), nullable=False),
        sa.Column('site_id', sa.Uuid(), nullable=False),
        sa.Column('site_url', sa.String(255), nullable=False),
        sa.Column('source', sa.String(8), nullable=False),
        sa.Column('generator', sa.String(100), nullable=False),
        sa.Column('sha256', sa.String(64), nullable=False),
        sa.Column('brief_sha', sa.String(64), nullable=False),
        sa.Column('topics', JSONB, nullable=False),
        sa.Column('imported_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('imported_by', sa.Uuid(), sa.ForeignKey('app_user.id', ondelete='SET NULL'), nullable=True),
        sa.ForeignKeyConstraint(['site_id', 'client_id'], ['site.id', 'site.client_id'], ondelete='CASCADE',
                                name='fk_strategy_topic_set_site'),
        sa.CheckConstraint("source IN ('model', 'manual')", name='ck_strategy_topic_set_source'),
        sa.UniqueConstraint('id', 'client_id', name='uq_strategy_topic_set_id_client'),
    )
    op.create_index('ix_strategy_topic_set_site', 'strategy_topic_set', ['site_id', 'imported_at'])
    op.create_table(
        'strategy',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('client_id', sa.Uuid(), sa.ForeignKey('client.id', ondelete='CASCADE'), nullable=False),
        sa.Column('site_id', sa.Uuid(), nullable=False),
        sa.Column('site_url', sa.String(255), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('topic_set_id', sa.Uuid(), nullable=True),
        sa.Column('veto_sha', sa.String(64), nullable=False),
        sa.Column('inputs', JSONB, nullable=False),
        sa.Column('result', JSONB, nullable=False),
        sa.Column('plan_sha', sa.String(64), nullable=False),
        sa.Column('built_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('built_by', sa.Uuid(), sa.ForeignKey('app_user.id', ondelete='SET NULL'), nullable=True),
        sa.Column('approved_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('approved_by', sa.Uuid(), sa.ForeignKey('app_user.id', ondelete='SET NULL'), nullable=True),
        sa.Column('approved_sha', sa.String(64), nullable=True),
        sa.ForeignKeyConstraint(['site_id', 'client_id'], ['site.id', 'site.client_id'], ondelete='CASCADE',
                                name='fk_strategy_site'),
        sa.ForeignKeyConstraint(['topic_set_id', 'client_id'],
                                ['strategy_topic_set.id', 'strategy_topic_set.client_id'],
                                name='fk_strategy_topic_set'),
        sa.UniqueConstraint('site_id', 'version', name='uq_strategy_site_version'),
        sa.CheckConstraint('version >= 1', name='ck_strategy_version'),
        sa.CheckConstraint('(approved_at IS NULL) = (approved_sha IS NULL)', name='ck_strategy_approved_pair'),
    )
    op.create_index('ix_strategy_client_built', 'strategy', ['client_id', 'built_at'])
    op.create_table(
        'strategy_topic_veto',
        sa.Column('client_id', sa.Uuid(), sa.ForeignKey('client.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('site_id', sa.Uuid(), primary_key=True),
        sa.Column('topic_key', sa.String(200), primary_key=True),
        sa.Column('query', sa.String(200), nullable=False),
        sa.Column('reason', sa.String(500), nullable=False),
        sa.Column('rejected_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('rejected_by', sa.Uuid(), sa.ForeignKey('app_user.id', ondelete='SET NULL'), nullable=True),
        sa.ForeignKeyConstraint(['site_id', 'client_id'], ['site.id', 'site.client_id'], ondelete='CASCADE',
                                name='fk_strategy_topic_veto_site'),
    )


def downgrade() -> None:
    op.drop_table('strategy_topic_veto')
    op.drop_index('ix_strategy_client_built', table_name='strategy')
    op.drop_table('strategy')
    op.drop_index('ix_strategy_topic_set_site', table_name='strategy_topic_set')
    op.drop_table('strategy_topic_set')
    op.drop_constraint('uq_site_id_client', 'site', type_='unique')
    op.drop_constraint('ck_client_strategy_month', 'client', type_='check')
    op.drop_column('client', 'strategy_month_articles')
