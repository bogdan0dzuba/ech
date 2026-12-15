"""Событие оповещения о сбое публикации: попытка, время, число неподтвержденных отправок (Issue #322, решение 93).

Только расширяющая: три столбца в publication, все допускают пустое значение или имеют умолчание, старый код их не
знает и не ломается (откат релиза после миграции безопасен). Номер миграции и родитель назначаются при слиянии по
очереди Issue 181. Откат удаляет столбцы: журнал событий оповещений в audit_log (publication_alert_sent) остается.

Revision ID: 0038
Revises: 0037
Create Date: 2026-12-15
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0038'
down_revision: Union[str, Sequence[str], None] = '0037'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("publication", sa.Column("alert_attempt_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.add_column("publication", sa.Column("alert_since", sa.DateTime(timezone=True), nullable=True))
    op.add_column("publication", sa.Column("alert_tries", sa.SmallInteger(), server_default="0", nullable=False))
    # строки, у которых оповещение уже ждет отправки, получают возраст «с момента последнего изменения»
    op.execute("UPDATE publication SET alert_since = updated_at, alert_attempt_id = attempt_id WHERE alert_pending")


def downgrade() -> None:
    op.drop_column("publication", "alert_tries")
    op.drop_column("publication", "alert_since")
    op.drop_column("publication", "alert_attempt_id")
