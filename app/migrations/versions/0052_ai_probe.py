"""Контрольные вопросы к нейросетям: панель, замеры, ответы, расходы (Issue #658, docs/AI-VISIBILITY.md, 3.6).

Только расширяющая: шесть новых таблиц, существующие не меняются, данных не переносится. Ни одна таблица не заполняется
при миграции; платных запросов нет (режим замеров выключен, #661). Все таблицы с client_id и составными ключами
(ответ не может сослаться на замер или панель другого клиента). Номер 0052 предварительный: перед слиянием
`down_revision` сверяется с головой main (docs/COORDINATION.md, раздел 6).
Откат: таблицы удаляются (теряются только панели и замеры нейросетей; остальные данные не затрагиваются).

Revision ID: 0052
Revises: 0051
Create Date: 2026-12-16
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0052"
down_revision: Union[str, Sequence[str], None] = "0051"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "ai_panel",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("client_id", sa.Uuid(), nullable=False),
        sa.Column("site_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("locale", sa.String(length=16), server_default="ru", nullable=False),
        sa.Column("region", sa.String(length=100), nullable=True),
        sa.Column("status", sa.String(length=12), server_default="draft", nullable=False),
        sa.Column("brief_sha", sa.String(length=64), nullable=True),
        sa.Column("transfer_ack", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("approved_by", sa.Uuid(), nullable=True),
        sa.Column("superseded_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("(status = 'draft') = (approved_at IS NULL)", name="ck_ai_panel_approved_pair"),
        sa.CheckConstraint("status IN ('draft', 'approved', 'superseded')", name="ck_ai_panel_status"),
        sa.CheckConstraint("version >= 1", name="ck_ai_panel_version"),
        sa.ForeignKeyConstraint(["approved_by"], ["app_user.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["client_id"], ["client.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by"], ["app_user.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["site_id", "client_id"], ["site.id", "site.client_id"], name="fk_ai_panel_site", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("client_id", "version", name="uq_ai_panel_version"),
        sa.UniqueConstraint("id", "client_id", name="uq_ai_panel_id_client"),
    )
    op.create_index(
        "uq_ai_panel_one_approved",
        "ai_panel",
        ["client_id"],
        unique=True,
        postgresql_where=sa.text("status = 'approved'"),
    )
    op.create_index(
        "uq_ai_panel_one_draft", "ai_panel", ["client_id"], unique=True, postgresql_where=sa.text("status = 'draft'")
    )
    op.create_table(
        "ai_brand_alias",
        sa.Column("panel_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("value", sa.String(length=255), nullable=False),
        sa.Column("client_id", sa.Uuid(), nullable=False),
        sa.Column("label", sa.String(length=100), nullable=True),
        sa.CheckConstraint(
            "(kind IN ('competitor_name', 'competitor_domain')) = (label IS NOT NULL)", name="ck_ai_brand_alias_label"
        ),
        sa.CheckConstraint(
            "kind IN ('brand', 'domain', 'competitor_name', 'competitor_domain')", name="ck_ai_brand_alias_kind"
        ),
        sa.CheckConstraint("char_length(value) BETWEEN 1 AND 255", name="ck_ai_brand_alias_value"),
        sa.ForeignKeyConstraint(["client_id"], ["client.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["panel_id", "client_id"],
            ["ai_panel.id", "ai_panel.client_id"],
            name="fk_ai_brand_alias_panel",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("panel_id", "kind", "value"),
    )
    op.create_table(
        "ai_panel_question",
        sa.Column("panel_id", sa.Uuid(), nullable=False),
        sa.Column("question_key", sa.String(length=32), nullable=False),
        sa.Column("client_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(length=8), nullable=False),
        sa.Column("text", sa.String(length=300), nullable=False),
        sa.Column("topic", sa.String(length=100), nullable=True),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.Column("suggested_text", sa.String(length=300), nullable=True),
        sa.Column("suggested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("suggested_by", sa.Uuid(), nullable=True),
        sa.CheckConstraint("kind IN ('general', 'branded')", name="ck_ai_panel_question_kind"),
        sa.CheckConstraint("question_key ~ '^[a-z0-9-]{1,32}$'", name="ck_ai_panel_question_key"),
        sa.CheckConstraint("(suggested_text IS NULL) = (suggested_at IS NULL)", name="ck_ai_panel_question_suggest"),
        sa.CheckConstraint("char_length(text) BETWEEN 1 AND 300", name="ck_ai_panel_question_text"),
        sa.CheckConstraint("position BETWEEN 1 AND 99", name="ck_ai_panel_question_position"),
        sa.ForeignKeyConstraint(["client_id"], ["client.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["panel_id", "client_id"],
            ["ai_panel.id", "ai_panel.client_id"],
            name="fk_ai_panel_question_panel",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(["suggested_by"], ["app_user.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("panel_id", "question_key"),
    )
    op.create_table(
        "ai_probe_run",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("client_id", sa.Uuid(), nullable=False),
        sa.Column("panel_id", sa.Uuid(), nullable=False),
        sa.Column("system", sa.String(length=32), nullable=False),
        sa.Column("kind", sa.String(length=8), nullable=False),
        sa.Column("route", sa.String(length=32), nullable=False),
        sa.Column("model", sa.String(length=100), nullable=True),
        sa.Column("model_version", sa.String(length=100), nullable=True),
        sa.Column("region_requested", sa.String(length=100), nullable=True),
        sa.Column("region_applied", sa.String(length=100), nullable=True),
        sa.Column("planned_for", sa.Date(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(length=8), server_default="planned", nullable=False),
        sa.Column("mode", sa.String(length=4), nullable=False),
        sa.Column("cost_kop", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("cost_estimated", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("kind IN ('search', 'model')", name="ck_ai_probe_run_kind"),
        sa.CheckConstraint("mode IN ('fake', 'live')", name="ck_ai_probe_run_mode"),
        sa.CheckConstraint(
            "status IN ('planned', 'running', 'done', 'limit', 'failed')", name="ck_ai_probe_run_status"
        ),
        sa.CheckConstraint("cost_kop >= 0", name="ck_ai_probe_run_cost"),
        sa.ForeignKeyConstraint(["client_id"], ["client.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["panel_id", "client_id"],
            ["ai_panel.id", "ai_panel.client_id"],
            name="fk_ai_probe_run_panel",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("client_id", "panel_id", "system", "kind", "planned_for", name="uq_ai_probe_run_plan"),
        sa.UniqueConstraint("id", "client_id", "panel_id", name="uq_ai_probe_run_scope"),
        sa.UniqueConstraint("id", "client_id", name="uq_ai_probe_run_id_client"),
    )
    op.create_index("ix_ai_probe_run_client_day", "ai_probe_run", ["client_id", "planned_for"], unique=False)
    op.create_table(
        "ai_probe_answer",
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("question_key", sa.String(length=32), nullable=False),
        sa.Column("client_id", sa.Uuid(), nullable=False),
        sa.Column("panel_id", sa.Uuid(), nullable=False),
        sa.Column("asked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(length=10), nullable=False),
        sa.Column("attempts", sa.SmallInteger(), server_default="1", nullable=False),
        sa.Column("text", sa.Text(), nullable=True),
        sa.Column("text_purged_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "citations", sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"), nullable=False
        ),
        sa.Column("brand_mentioned", sa.Boolean(), nullable=True),
        sa.Column("domain_mentioned", sa.Boolean(), nullable=True),
        sa.Column("domain_linked", sa.Boolean(), nullable=True),
        sa.Column("site_linked", sa.Boolean(), nullable=True),
        sa.Column(
            "links", sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"), nullable=False
        ),
        sa.Column(
            "competitors", sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"), nullable=False
        ),
        sa.Column(
            "first_order", sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"), nullable=False
        ),
        sa.Column("parser_version", sa.SmallInteger(), server_default="1", nullable=False),
        sa.Column("tokens_in", sa.Integer(), nullable=True),
        sa.Column("tokens_out", sa.Integer(), nullable=True),
        sa.Column("search_calls", sa.SmallInteger(), nullable=True),
        sa.Column("cost_kop", sa.Integer(), server_default="0", nullable=False),
        sa.Column("cost_estimated", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("error", sa.String(length=32), nullable=True),
        sa.CheckConstraint(
            "status <> 'ok' OR (brand_mentioned IS NOT NULL AND domain_mentioned IS NOT NULL "
            "AND domain_linked IS NOT NULL AND site_linked IS NOT NULL)",
            name="ck_ai_probe_answer_ok_flags",
        ),
        sa.CheckConstraint(
            "status IN ('ok', 'partial') OR (brand_mentioned IS NULL AND domain_mentioned IS NULL "
            "AND domain_linked IS NULL AND site_linked IS NULL)",
            name="ck_ai_probe_answer_empty_flags",
        ),
        sa.CheckConstraint("status IN ('ok', 'partial', 'no_answer', 'limit')", name="ck_ai_probe_answer_status"),
        sa.CheckConstraint("attempts BETWEEN 1 AND 9", name="ck_ai_probe_answer_attempts"),
        sa.CheckConstraint("cost_kop >= 0", name="ck_ai_probe_answer_cost"),
        sa.CheckConstraint("text_purged_at IS NULL OR text IS NULL", name="ck_ai_probe_answer_purged"),
        sa.ForeignKeyConstraint(["client_id"], ["client.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["panel_id", "question_key"],
            ["ai_panel_question.panel_id", "ai_panel_question.question_key"],
            name="fk_ai_probe_answer_question",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["run_id", "client_id", "panel_id"],
            ["ai_probe_run.id", "ai_probe_run.client_id", "ai_probe_run.panel_id"],
            name="fk_ai_probe_answer_run",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("run_id", "question_key"),
    )
    op.create_index(
        "ix_ai_probe_answer_text",
        "ai_probe_answer",
        ["asked_at"],
        unique=False,
        postgresql_where=sa.text("text IS NOT NULL"),
    )
    op.create_table(
        "ai_probe_spend",
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("question_key", sa.String(length=32), nullable=False),
        sa.Column("attempt", sa.SmallInteger(), nullable=False),
        sa.Column("client_id", sa.Uuid(), nullable=False),
        sa.Column("panel_id", sa.Uuid(), nullable=False),
        sa.Column("system", sa.String(length=32), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("reserved_kop", sa.Integer(), nullable=False),
        sa.Column("actual_kop", sa.Integer(), nullable=True),
        sa.Column("estimated", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("outcome", sa.String(length=14), server_default="reserved", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("settled_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("(outcome = 'answered') = (actual_kop IS NOT NULL)", name="ck_ai_probe_spend_actual"),
        sa.CheckConstraint("estimated IS FALSE OR outcome = 'answered'", name="ck_ai_probe_spend_estimated"),
        sa.CheckConstraint(
            "outcome IN ('reserved', 'answered', 'not_sent', 'sent_no_answer')", name="ck_ai_probe_spend_outcome"
        ),
        sa.CheckConstraint("attempt BETWEEN 1 AND 9", name="ck_ai_probe_spend_attempt"),
        sa.CheckConstraint(
            "reserved_kop >= 0 AND (actual_kop IS NULL OR actual_kop >= 0)", name="ck_ai_probe_spend_sums"
        ),
        sa.ForeignKeyConstraint(["client_id"], ["client.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["panel_id", "question_key"],
            ["ai_panel_question.panel_id", "ai_panel_question.question_key"],
            name="fk_ai_probe_spend_question",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["run_id", "client_id", "panel_id"],
            ["ai_probe_run.id", "ai_probe_run.client_id", "ai_probe_run.panel_id"],
            name="fk_ai_probe_spend_run",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("run_id", "question_key", "attempt"),
    )
    op.create_index("ix_ai_probe_spend_client_day", "ai_probe_spend", ["client_id", "day"], unique=False)
    op.create_index("ix_ai_probe_spend_system_day", "ai_probe_spend", ["system", "day"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_ai_probe_spend_system_day", table_name="ai_probe_spend")
    op.drop_index("ix_ai_probe_spend_client_day", table_name="ai_probe_spend")
    op.drop_table("ai_probe_spend")
    op.drop_index("ix_ai_probe_answer_text", table_name="ai_probe_answer", postgresql_where=sa.text("text IS NOT NULL"))
    op.drop_table("ai_probe_answer")
    op.drop_index("ix_ai_probe_run_client_day", table_name="ai_probe_run")
    op.drop_table("ai_probe_run")
    op.drop_table("ai_panel_question")
    op.drop_table("ai_brand_alias")
    op.drop_index("uq_ai_panel_one_draft", table_name="ai_panel", postgresql_where=sa.text("status = 'draft'"))
    op.drop_index("uq_ai_panel_one_approved", table_name="ai_panel", postgresql_where=sa.text("status = 'approved'"))
    op.drop_table("ai_panel")
