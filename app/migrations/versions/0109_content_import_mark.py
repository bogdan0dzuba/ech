"""Отметка последнего полного импорта статей в базе (Issue #622, A5-02, A12-03, решение 1259).

Новая таблица content_import_mark (одна строка на источник `release` и `ext`). Раньше отметка импорта жила только на
диске сервера (/var/lib/echo-ctl): после восстановления базы из копии доставка ech-content считала коммит уже
импортированным, а снятие запрета публикатора ничего об импорте не знало.

Новая таблица restore_unaccepted: статьи, которые полный импорт во время запрета не принял (sha256 имени клиента и
slug, без самих имен). Такая статья могла выйти до аварии; когда импорт примет ее позже, строка
пойдет на сверку при любой дате.

Кроме таблиц: у действующей строки publisher_guard без запрета время последнего запуска старше часа стирается. Таймер
публикатора до этого выката не включали, последний запуск это ручной проход. По новому правилу разрыва (run_gap) первый
же проход принял бы такой простой за откат базы и включил запрет. При пустом значении первый проход разрыва не видит и
начинает отсчет. Если таймер работает, запуск моложе часа и строка не меняется. В базе с чужим опознанием (восстановлена
из копии) время не стирается: по нему публикатор ставит начало окна. Копия, снятая до этой миграции и восстановленная с
прежним опознанием, время теряет и разрыва не покажет: запрет включают вручную (docs/BACKUP.md).
Откат релиза (код без таблиц): строки остаются, старый код их не читает. Откат миграции: таблицы удаляются, доставка
ech-content возвращается к отметке на диске, снятие запрета снова не требует импорта; стертое время не возвращается.

Revision ID: 0109
Revises: 0108
Create Date: 2026-12-21
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0109'
down_revision: Union[str, Sequence[str], None] = '0108'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# то же выражение, что restore_guard.IDENTITY_SQL и миграция 0033 (копия: миграция не зависит от кода приложения)
IDENTITY_SQL = (
    "(CASE WHEN has_function_privilege('pg_control_system()', 'EXECUTE') "
    "THEN (SELECT system_identifier::text FROM pg_control_system()) ELSE '-' END) "
    "|| ':' || (SELECT oid::text FROM pg_database WHERE datname = current_database())"
)
FORGET_IDLE_SQL = (
    "UPDATE publisher_guard SET last_run_at = NULL "
    "WHERE hold_since IS NULL AND last_run_at < now() - interval '1 hour' AND db_identity = " + IDENTITY_SQL
)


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
    op.create_table('restore_unaccepted',
    sa.Column('key', sa.String(length=64), nullable=False),
    sa.Column('client_key', sa.String(length=64), nullable=False),
    sa.Column('noted_at', sa.DateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint('key')
    )
    op.execute(FORGET_IDLE_SQL)


def downgrade() -> None:
    op.drop_table('restore_unaccepted')
    op.drop_table('content_import_mark')
