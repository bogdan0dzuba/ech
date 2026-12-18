"""План месяца: комментарий клиента к теме и явная замена темы из резерва (приоритет 3 владельца 18.12.2026).

Только расширяющая: две новые таблицы, существующие не меняются.
- strategy_topic_note: комментарий клиента к теме плана без отклонения (ключ темы, запрос как был, текст 1-1000 знаков,
  кто и когда). План, его хеш и согласование комментарий не меняет.
- strategy_topic_pin: закрепление темы из резерва на место замененной темы (ключ закрепленной, ключ и запрос замененной,
  номер места в плане, кто и когда). Замененная тема при этом отклоняется клиентом как обычно (strategy_topic_veto).
Обе таблицы с client_id и сайтом составным ключом (решение 88, миграция 0035: чужой сайт не сослать), ON DELETE
CASCADE от клиента и сайта, ссылка на человека ON DELETE SET NULL.

Номер 0094 назначил координатор 18.12.2026 (0089 влит PR #944, 0090 PR #942, 0092 PR #945, 0093 PR #949); родитель 0090
(голова main при подготовке; 0090 влит). Перед слиянием родитель = голова main на момент слияния, голова одна
(docs/COORDINATION.md, раздел 6).
Откат: таблицы удаляются; комментарии клиентов и закрепления тем теряются, план собирается как до миграции
(замененные темы остаются отклоненными).

Revision ID: 0094
Revises: 0090
Create Date: 2026-12-18
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0094'
down_revision: Union[str, Sequence[str], None] = '0090'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('strategy_topic_note',
    sa.Column('client_id', sa.Uuid(), nullable=False),
    sa.Column('site_id', sa.Uuid(), nullable=False),
    sa.Column('topic_key', sa.String(length=200), nullable=False),
    sa.Column('query', sa.String(length=200), nullable=False),
    sa.Column('note', sa.String(length=1000), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_by', sa.Uuid(), nullable=True),
    sa.CheckConstraint('length(note) BETWEEN 1 AND 1000', name='ck_strategy_topic_note_len'),
    sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['updated_by'], ['app_user.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['site_id', 'client_id'], ['site.id', 'site.client_id'],
                            name='fk_strategy_topic_note_site', ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('client_id', 'site_id', 'topic_key')
    )
    op.create_table('strategy_topic_pin',
    sa.Column('client_id', sa.Uuid(), nullable=False),
    sa.Column('site_id', sa.Uuid(), nullable=False),
    sa.Column('topic_key', sa.String(length=200), nullable=False),
    sa.Column('query', sa.String(length=200), nullable=False),
    sa.Column('replaces_key', sa.String(length=200), nullable=False),
    sa.Column('replaces_query', sa.String(length=200), nullable=False),
    sa.Column('slot', sa.SmallInteger(), nullable=False),
    sa.Column('pinned_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('pinned_by', sa.Uuid(), nullable=True),
    sa.CheckConstraint('slot BETWEEN 0 AND 59', name='ck_strategy_topic_pin_slot'),
    sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['pinned_by'], ['app_user.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['site_id', 'client_id'], ['site.id', 'site.client_id'],
                            name='fk_strategy_topic_pin_site', ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('client_id', 'site_id', 'topic_key')
    )


def downgrade() -> None:
    op.drop_table('strategy_topic_pin')
    op.drop_table('strategy_topic_note')
