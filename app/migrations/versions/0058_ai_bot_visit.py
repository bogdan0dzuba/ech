"""Роботы нейросетей на блогах клиентов: агрегаты визитов и состояние службы (Issue #611, решение 152 предв.).

Только расширяющая: две новые таблицы, существующие не меняются. ai_bot_visit хранит только агрегаты (клиент, день по
Москве, семейство робота, класс, путь, статус проверки адреса, число); адресов и строк агента в базе нет.
ai_bot_collector: одна строка состояния службы echo-ai-bots (по ней кабинет отличает «нет данных» от нуля). Прежний
код (откат релиза) таблиц не знает и не трогает. Откат (downgrade) удаляет обе таблицы: счет визитов пропадает,
восстановить его нельзя (журнал Caddy не хранится), это допустимо: показатель вспомогательный.

Номер 0058 назначен координатором по порядку влития (0055 PR #678, 0056 PR #683, 0057 PR #680). Пока 0057 нет в main,
родитель равен голове main 0054; при слиянии после PR #680 down_revision меняется на 0057. Перед слиянием номер и
down_revision сверяются с main, голова должна быть ровно одна (docs/COORDINATION.md, раздел 6).

Revision ID: 0058
Revises: 0054
Create Date: 2026-12-16
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0058'
down_revision: Union[str, Sequence[str], None] = '0054'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'ai_bot_visit',
        sa.Column('client_id', sa.Uuid(), nullable=False),
        sa.Column('day', sa.Date(), nullable=False),
        sa.Column('family', sa.String(length=40), nullable=False),
        sa.Column('bot_class', sa.String(length=16), nullable=False),
        sa.Column('path', sa.String(length=300), nullable=False),
        sa.Column('verification', sa.String(length=12), nullable=False),
        sa.Column('hits', sa.BigInteger(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("bot_class IN ('search', 'ai_training', 'ai_search', 'ai_user')",
                           name='ck_ai_bot_visit_class'),
        sa.CheckConstraint("verification IN ('confirmed', 'unconfirmed', 'no_ranges', 'fake')",
                           name='ck_ai_bot_visit_status'),
        sa.CheckConstraint('hits > 0', name='ck_ai_bot_visit_hits'),
        sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('client_id', 'day', 'family', 'bot_class', 'path', 'verification'),
    )
    op.create_index('ix_ai_bot_visit_day', 'ai_bot_visit', ['day'])
    op.create_table(
        'ai_bot_collector',
        sa.Column('id', sa.SmallInteger(), nullable=False),
        sa.Column('started_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('flushed_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('ranges', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('received', sa.BigInteger(), server_default='0', nullable=False),
        sa.Column('dropped', sa.BigInteger(), server_default='0', nullable=False),
        sa.Column('unknown_host', sa.BigInteger(), server_default='0', nullable=False),
        sa.CheckConstraint('id = 1', name='ck_ai_bot_collector_single'),
        sa.PrimaryKeyConstraint('id'),
    )


def downgrade() -> None:
    op.drop_table('ai_bot_collector')
    op.drop_index('ix_ai_bot_visit_day', table_name='ai_bot_visit')
    op.drop_table('ai_bot_visit')
