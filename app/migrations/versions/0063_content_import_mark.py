"""Отметка последнего полного импорта статей в базе (Issue #622, A5-02, A12-03, решение 155 предв.).

Только расширяющая: новая таблица content_import_mark (одна строка на источник `release` и `ext`), существующие не
меняются. Раньше отметка импорта жила только на диске сервера (/var/lib/echo-ctl): после восстановления базы из копии
доставка ech-content считала коммит уже импортированным, а снятие запрета публикатора ничего об импорте не знало.
Номер и родитель: голова main + 1 на момент слияния (распоряжение координатора 16.12); сейчас 0063 от 0062. Перед
слиянием `alembic heads` на main, номер и `down_revision` перестраиваются (docs/COORDINATION.md, раздел 6).
Откат релиза (код без таблицы): строки остаются, старый код их не читает. Откат миграции: таблица удаляется, доставка
ech-content возвращается к отметке на диске, снятие запрета снова не требует импорта.

Revision ID: 0063
Revises: 0062
Create Date: 2026-12-16
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0063'
down_revision: Union[str, Sequence[str], None] = '0062'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('content_import_mark',
    sa.Column('source', sa.String(length=16), nullable=False),
    sa.Column('sha', sa.String(length=40), nullable=False),
    sa.Column('commit_time', sa.BigInteger(), nullable=True),
    sa.Column('missing', sa.Integer(), nullable=False),
    sa.Column('rc', sa.SmallInteger(), nullable=False),
    sa.Column('started_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('finished_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("source IN ('release', 'ext')", name='ck_content_import_mark_source'),
    sa.PrimaryKeyConstraint('source')
    )


def downgrade() -> None:
    op.drop_table('content_import_mark')
