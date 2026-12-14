"""Исходный срез показателей сайта до первой публикации (Issue #377, решение 87).

Только создание: две таблицы (срез один на клиента и адрес сайта), индексы, функции и триггеры неизменности.
Существующих строк и столбцов не трогает.
Триггеры нужны, потому что срез это доказательство «до»: после печати он неизменен, а наблюдения только добавляются.
Правила (docs/DECISIONS.md, решение 87):
- site_baseline_item: UPDATE запрещен (исключение: обнуление recorded_by действием удаления автора, SET NULL,
  то есть только изнутри другого триггера, не вручную),
  прямой DELETE запрещен; каскад при удалении клиента (заявка на удаление, решение 79) проходит:
  у него pg_trigger_depth() > 1;
- вставка наблюдения в запечатанный срез запрещена (строка среза блокируется FOR SHARE, гонка с печатью исключена);
- site_baseline: изменить можно только контрольную страницу (пока не запечатан), поставить печать один раз
  и обнулить автора (ON DELETE SET NULL); прямой DELETE запрещен, каскад клиента проходит.
Номер 0033 и родитель 0030 назначены предварительно (0030 занят влитым PR 325; PR 339 и 352 в очереди
держат 0031 и 0032): при слиянии номер и родитель
выставляет сливаемый, голова одна (docs/COORDINATION.md, раздел 6). Выкат только после копии базы вне сервера (#18).

Revision ID: 0033
Revises: 0030
Create Date: 2026-12-14
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0033'
down_revision: Union[str, Sequence[str], None] = '0030'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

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
  IF pg_trigger_depth() < 2 THEN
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
  IF pg_trigger_depth() < 2 THEN
    RAISE EXCEPTION 'site_baseline_immutable' USING ERRCODE = 'check_violation';
  END IF;
  RETURN OLD;
END
$fn$
"""


def upgrade() -> None:
    op.create_table('site_baseline',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('client_id', sa.Uuid(), nullable=False),
    sa.Column('site_url', sa.String(length=255), nullable=False),
    sa.Column('control_url', sa.String(length=500), nullable=True),
    sa.Column('control_reason', sa.String(length=24), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('created_by', sa.Uuid(), nullable=True),
    sa.Column('sealed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('sealed_by', sa.Uuid(), nullable=True),
    sa.Column('sealed_role', sa.String(length=16), nullable=True),
    sa.CheckConstraint('control_url IS NULL OR control_reason IS NULL', name='ck_site_baseline_control_one'),
    sa.CheckConstraint("control_reason IS NULL OR control_reason IN ('no_suitable_page', 'single_page_site')",
                       name='ck_site_baseline_control_reason'),
    sa.CheckConstraint('(sealed_at IS NULL) = (sealed_role IS NULL)', name='ck_site_baseline_sealed_pair'),
    sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['created_by'], ['app_user.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['sealed_by'], ['app_user.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('client_id', 'site_url', name='uq_site_baseline_client_url'),
    sa.UniqueConstraint('id', 'client_id', name='uq_site_baseline_id_client')
    )
    op.create_table('site_baseline_item',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('baseline_id', sa.Uuid(), nullable=False),
    sa.Column('client_id', sa.Uuid(), nullable=False),
    sa.Column('source', sa.String(length=16), nullable=False),
    sa.Column('origin', sa.String(length=24), nullable=False),
    sa.Column('status', sa.String(length=12), nullable=False),
    sa.Column('reason', sa.String(length=24), nullable=True),
    sa.Column('subject', sa.String(length=300), nullable=False),
    sa.Column('region', sa.String(length=64), nullable=True),
    sa.Column('query', sa.String(length=300), nullable=True),
    sa.Column('device', sa.String(length=8), nullable=True),
    sa.Column('method', sa.String(length=12), nullable=False),
    sa.Column('target_version', sa.String(length=64), nullable=True),
    sa.Column('data', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=True),
    sa.Column('period_from', sa.DateTime(timezone=True), nullable=True),
    sa.Column('period_to', sa.DateTime(timezone=True), nullable=True),
    sa.Column('captured_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('recorded_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('recorded_by', sa.Uuid(), nullable=True),
    sa.CheckConstraint("status IN ('ok', 'unavailable')", name='ck_site_baseline_item_status'),
    sa.CheckConstraint("source IN ('speed', 'indexing', 'search', 'goals')", name='ck_site_baseline_item_source'),
    sa.CheckConstraint("method IN ('api', 'projection', 'export', 'manual')", name='ck_site_baseline_item_method'),
    sa.CheckConstraint("(status = 'ok') = (data IS NOT NULL)", name='ck_site_baseline_item_data'),
    sa.CheckConstraint("(status = 'unavailable') = (reason IS NOT NULL)", name='ck_site_baseline_item_reason'),
    sa.ForeignKeyConstraint(['baseline_id', 'client_id'], ['site_baseline.id', 'site_baseline.client_id'],
                            name='fk_site_baseline_item_baseline', ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['recorded_by'], ['app_user.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_site_baseline_item_baseline', 'site_baseline_item', ['baseline_id', 'recorded_at'],
                    unique=False)
    op.execute(ITEM_GUARD)
    op.execute("CREATE TRIGGER site_baseline_item_guard BEFORE INSERT OR UPDATE OR DELETE ON site_baseline_item "
               "FOR EACH ROW EXECUTE FUNCTION site_baseline_item_guard()")
    op.execute(BASELINE_GUARD)
    op.execute("CREATE TRIGGER site_baseline_guard BEFORE UPDATE OR DELETE ON site_baseline "
               "FOR EACH ROW EXECUTE FUNCTION site_baseline_guard()")


def downgrade() -> None:
    op.execute("DROP TRIGGER site_baseline_guard ON site_baseline")
    op.execute("DROP FUNCTION site_baseline_guard()")
    op.execute("DROP TRIGGER site_baseline_item_guard ON site_baseline_item")
    op.execute("DROP FUNCTION site_baseline_item_guard()")
    op.drop_index('ix_site_baseline_item_baseline', table_name='site_baseline_item')
    op.drop_table('site_baseline_item')
    op.drop_table('site_baseline')
