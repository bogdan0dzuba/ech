"""Замер, когда Яндекс перестает менять числа прошедшего дня (Issue #2069).

Новая пустая таблица: день чтения клиента, сколько дней сравнили, сколько изменилось и возраст самого старого. Показов,
кликов и адресов нет. Прежний код ее не читает; после отката релиза строки остаются в базе.

Revision ID: 0194
Revises: 0191
Create Date: 2026-12-30
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0194'
down_revision: Union[str, Sequence[str], None] = '0191'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'yandex_qa_run',
        sa.Column('client_id', sa.Uuid(), sa.ForeignKey('client.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('read_day', sa.Date(), primary_key=True),
        sa.Column('checked_days', sa.SmallInteger(), nullable=False),
        sa.Column('revised_days', sa.SmallInteger(), nullable=False),
        sa.Column('revised_age', sa.SmallInteger(), nullable=True),
        sa.CheckConstraint('checked_days >= 0 AND revised_days >= 0', name='ck_yandex_qa_run_days'),
        sa.CheckConstraint('revised_age >= 0 AND revised_age < 60', name='ck_yandex_qa_run_age'),
        sa.CheckConstraint('(revised_days = 0) = (revised_age IS NULL)', name='ck_yandex_qa_run_revised'),
    )
    op.create_index('ix_yandex_qa_run_read_day', 'yandex_qa_run', ['read_day'])


def downgrade() -> None:
    op.drop_table('yandex_qa_run')
