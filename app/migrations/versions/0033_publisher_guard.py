"""Публикатор после восстановления базы: опознание базы, запрет отправки, сверка окна (Issue #373, решение 87).

Расширяющая: новая таблица publisher_guard (одна строка) и столбец publication.restore_check (по умолчанию false).
Строка publisher_guard создается здесь же с опознанием ТЕКУЩЕЙ базы (идентификатор кластера и oid базы): копия,
снятая после этой миграции и восстановленная в новую базу или на другом сервере, несет старое значение, и публикатор
сам включает запрет отправки. Копия СТАРШЕ этой миграции (в ней нет таблицы publisher_guard), восстановленная и
обновленная `alembic upgrade`, получает опознание уже восстановленной базы: запрет сам не включится, его включают
вручную (`restore-hold --since`) до первого запуска публикатора (docs/BACKUP.md; приемка «сломай» PR 399, A1). Таймер
публикатора включается только при копии, снятой после этой миграции. Старый код таблицу и столбец не знает и работает
как раньше. Откат удаляет таблицу и столбец, поэтому он отказывает, пока действует запрет или есть строки с пометкой
сверки (иначе откат молча снимал бы защиту, A4). Выкат обычным путем
после копии базы вне сервера (Issue #18).

Revision ID: 0033
Revises: 0030
Create Date: 2026-12-14
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0033'
# номер предварительный (решение 87): перед слиянием сверить с main и Issue #181 (COORDINATION.md, раздел 6)
down_revision: Union[str, Sequence[str], None] = '0030'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# то же выражение, что restore_guard.IDENTITY_SQL (копия: миграция не импортирует код приложения)
IDENTITY_SQL = (
    "(CASE WHEN has_function_privilege('pg_control_system()', 'EXECUTE') "
    "THEN (SELECT system_identifier::text FROM pg_control_system()) ELSE '-' END) "
    "|| ':' || (SELECT oid::text FROM pg_database WHERE datname = current_database())"
)


def upgrade() -> None:
    op.create_table(
        'publisher_guard',
        sa.Column('id', sa.SmallInteger(), autoincrement=False, nullable=False),
        sa.Column('db_identity', sa.String(length=80), nullable=False),
        sa.Column('last_run_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('hold_since', sa.DateTime(timezone=True), nullable=True),
        sa.Column('hold_reason', sa.String(length=64), nullable=False),
        sa.Column('window_from', sa.DateTime(timezone=True), nullable=True),
        sa.Column('alert_pending', sa.Boolean(), nullable=False),
        sa.Column('released_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('released_by', sa.Uuid(), nullable=True),
        sa.Column('release_note', sa.String(length=300), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint('id = 1', name='ck_publisher_guard_single'),
        sa.ForeignKeyConstraint(['released_by'], ['app_user.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.execute("INSERT INTO publisher_guard (id, db_identity, hold_reason, alert_pending, release_note, updated_at) "
               "SELECT 1, " + IDENTITY_SQL + ", '', false, '', now()")
    # server_default остается: старый код после отката релиза вставляет строки без этого столбца (решение 6)
    op.add_column('publication', sa.Column('restore_check', sa.Boolean(), nullable=False, server_default='false'))


def downgrade() -> None:
    bind = op.get_bind()
    held = bind.execute(sa.text("SELECT count(*) FROM publisher_guard WHERE hold_since IS NOT NULL")).scalar()
    marked = bind.execute(sa.text("SELECT count(*) FROM publication WHERE restore_check")).scalar()
    if held or marked:
        raise RuntimeError("0033: действует запрет публикатора после восстановления или есть строки на сверке; "
                           "откат снял бы защиту от повторного поста (docs/BACKUP.md)")
    op.drop_column('publication', 'restore_check')
    op.drop_table('publisher_guard')
