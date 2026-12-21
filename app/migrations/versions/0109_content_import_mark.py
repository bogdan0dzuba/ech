"""Отметка последнего полного импорта статей в базе (Issue #622, A5-02, A12-03, решение НОМЕР).

Новая таблица content_import_mark (одна строка на источник `release` и `ext`). Раньше отметка импорта жила только на
диске сервера (/var/lib/echo-ctl): после восстановления базы из копии доставка ech-content считала коммит уже
импортированным, а снятие запрета публикатора ничего об импорте не знало.

Кроме таблицы: у действующей строки publisher_guard без запрета время последнего запуска старше часа стирается. Таймер
публикатора до этого выката не включали, последний запуск это ручной проход. По новому правилу разрыва (run_gap) первый
же проход принял бы такой простой за откат базы и включил запрет. Стирается один раз: при пустом значении первый
проход разрыва не видит и начинает отсчет. Если таймер работает, запуск моложе часа и строка не меняется.
Откат релиза (код без таблицы): строки остаются, старый код их не читает. Откат миграции: таблица удаляется, доставка
ech-content возвращается к отметке на диске, снятие запрета снова не требует импорта; стертое время не возвращается.

Revision ID: 0109
Revises: 0103
Create Date: 2026-12-21
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0109'
down_revision: Union[str, Sequence[str], None] = '0103'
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
    op.execute("UPDATE publisher_guard SET last_run_at = NULL "
               "WHERE hold_since IS NULL AND last_run_at < now() - interval '1 hour'")


def downgrade() -> None:
    op.drop_table('content_import_mark')
