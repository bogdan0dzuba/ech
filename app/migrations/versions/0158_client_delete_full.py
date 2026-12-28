"""Удаление данных клиента (Issue #627): исходный срез сайта удаляется вместе с клиентом, расходы его замеров
нейросетей остаются в общем лимите.

1. Срез сайта (миграция 0032) база дает удалить только каскадом от клиента, а исполнение заявки оставляет строку
клиента заглушкой и удаляет таблицы явно, поэтому у клиента со срезом оно отказывало. Теперь прямое удаление проходит,
если транзакция назвала именно этого клиента в echo.client_delete; в остальном защита прежняя.
2. ai_probe_spend_past: сколько потрачено на замеры удаленных клиентов по дням и системам, без клиента.

Только добавляющая: прежний код новую таблицу не читает, а защита среза для него не меняется. Откат теряет суммы
расходов удаленных клиентов, поэтому при непустой таблице отказывает.

Revision ID: 0158
Revises: 0154
Create Date: 2026-12-28
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0158'
down_revision: Union[str, Sequence[str], None] = '0154'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# в скобках условие удаления: каскад (0032) или явное удаление клиента этой же транзакцией
CASCADE_ONLY = "pg_trigger_depth() < 2"
OR_CLIENT_DELETE = (CASCADE_ONLY
                    + " AND current_setting('echo.client_delete', true) IS DISTINCT FROM OLD.client_id::text")

ITEM_GUARD = """
CREATE OR REPLACE FUNCTION site_baseline_item_guard() RETURNS trigger LANGUAGE plpgsql AS $fn$
DECLARE sealed timestamptz;
BEGIN
  IF TG_OP = 'INSERT' THEN
    -- FOR SHARE конфликтует с печатью (UPDATE строки среза): вставка и печать не расходятся при гонке
    SELECT sealed_at INTO sealed FROM site_baseline WHERE id = NEW.baseline_id FOR SHARE;
    IF sealed IS NOT NULL THEN
      RAISE EXCEPTION 'site_baseline_sealed' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
  ELSIF TG_OP = 'UPDATE' THEN
    IF pg_trigger_depth() > 1 AND NEW.recorded_by IS NULL
       AND (to_jsonb(NEW) - 'recorded_by') IS NOT DISTINCT FROM (to_jsonb(OLD) - 'recorded_by') THEN
      RETURN NEW;
    END IF;
    RAISE EXCEPTION 'site_baseline_item_append_only' USING ERRCODE = 'check_violation';
  END IF;
  IF __DELETE__ THEN
    RAISE EXCEPTION 'site_baseline_item_append_only' USING ERRCODE = 'check_violation';
  END IF;
  RETURN OLD;
END
$fn$
"""

BASELINE_GUARD = """
CREATE OR REPLACE FUNCTION site_baseline_guard() RETURNS trigger LANGUAGE plpgsql AS $fn$
BEGIN
  IF TG_OP = 'UPDATE' THEN
    IF (to_jsonb(NEW) - ARRAY['control_url', 'control_reason', 'created_by', 'sealed_at', 'sealed_by', 'sealed_role'])
       IS DISTINCT FROM
       (to_jsonb(OLD) - ARRAY['control_url', 'control_reason', 'created_by', 'sealed_at', 'sealed_by', 'sealed_role'])
       OR (NEW.created_by IS NOT NULL AND NEW.created_by IS DISTINCT FROM OLD.created_by)
       OR (pg_trigger_depth() < 2 AND (NEW.created_by IS DISTINCT FROM OLD.created_by
                                       OR (OLD.sealed_at IS NOT NULL AND NEW.sealed_by IS DISTINCT FROM OLD.sealed_by)))
    THEN
      RAISE EXCEPTION 'site_baseline_immutable' USING ERRCODE = 'check_violation';
    END IF;
    IF OLD.sealed_at IS NOT NULL THEN
      IF NEW.sealed_at IS DISTINCT FROM OLD.sealed_at OR NEW.sealed_role IS DISTINCT FROM OLD.sealed_role
         OR NEW.control_url IS DISTINCT FROM OLD.control_url
         OR NEW.control_reason IS DISTINCT FROM OLD.control_reason
         OR (NEW.sealed_by IS NOT NULL AND NEW.sealed_by IS DISTINCT FROM OLD.sealed_by) THEN
        RAISE EXCEPTION 'site_baseline_sealed' USING ERRCODE = 'check_violation';
      END IF;
    END IF;
    RETURN NEW;
  END IF;
  IF __DELETE__ THEN
    RAISE EXCEPTION 'site_baseline_immutable' USING ERRCODE = 'check_violation';
  END IF;
  RETURN OLD;
END
$fn$
"""


def upgrade() -> None:
    op.create_table(
        'ai_probe_spend_past',
        sa.Column('day', sa.Date(), nullable=False),
        sa.Column('system', sa.String(length=32), nullable=False),
        sa.Column('mode', sa.String(length=4), nullable=False),
        sa.Column('kop', sa.BigInteger(), nullable=False),
        sa.CheckConstraint('kop > 0', name='ck_ai_probe_spend_past_kop'),
        sa.PrimaryKeyConstraint('day', 'system', 'mode'),
    )
    for guard in (ITEM_GUARD, BASELINE_GUARD):
        op.execute(guard.replace("__DELETE__", OR_CLIENT_DELETE))


def downgrade() -> None:
    if op.get_bind().execute(sa.text("SELECT EXISTS (SELECT 1 FROM ai_probe_spend_past)")).scalar():
        raise RuntimeError("0158: в ai_probe_spend_past есть расходы удаленных клиентов, откат их потеряет")
    for guard in (ITEM_GUARD, BASELINE_GUARD):
        op.execute(guard.replace("__DELETE__", CASCADE_ONLY))
    op.drop_table('ai_probe_spend_past')
