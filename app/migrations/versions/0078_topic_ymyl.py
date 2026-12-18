"""Тематика ymyl темы согласованного плана, названная человеком (PR #833, docs/CLIENT-PIPELINE.md, задача З2).

Только расширяющая. strategy_topic_ymyl: одна строка на тему сайта клиента (ключ темы, как у strategy_topic_review):
значение ymyl (нет, медицина, право, финансы, безопасность), облачный бриф плана, при котором он назван (`brief_sha`:
под другим брифом значение не действует, человек его подтверждает), кто и когда назвал. Сервер ymyl не угадывает
(решения 119 и 734): его называет человек на экране «Стратегия» админки, сервер хранит, и план месяца для генерации
(approved_plan) несет его в карточке темы. Канал входа ech-content (З6) кладет plan.tsv, только когда ymyl назван у
каждой темы.

Номер 0078, родитель 0077 (голова main на 17.12.2026 13:50 UTC, PR #827). Перед слиянием родитель = голова main на
момент слияния, голова одна (docs/COORDINATION.md, раздел 6).
Откат: таблица удаляется; ymyl тем придется назвать заново (ручная выгрузка для генерации снова спросит его у человека).

Revision ID: 0078
Revises: 0077
Create Date: 2026-12-17
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0078'
down_revision: Union[str, Sequence[str], None] = '0077'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('strategy_topic_ymyl',
    sa.Column('client_id', sa.Uuid(), nullable=False),
    sa.Column('site_id', sa.Uuid(), nullable=False),
    sa.Column('topic_key', sa.String(length=200), nullable=False),
    sa.Column('ymyl', sa.String(length=16), nullable=False),
    sa.Column('brief_sha', sa.String(length=64), nullable=False),
    sa.Column('decided_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('decided_by', sa.Uuid(), nullable=True),
    sa.CheckConstraint("ymyl IN ('нет', 'медицина', 'право', 'финансы', 'безопасность')",
                       name='ck_strategy_topic_ymyl_value'),
    sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['decided_by'], ['app_user.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['site_id', 'client_id'], ['site.id', 'site.client_id'],
                            name='fk_strategy_topic_ymyl_site', ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('client_id', 'site_id', 'topic_key')
    )


def downgrade() -> None:
    op.drop_table('strategy_topic_ymyl')
