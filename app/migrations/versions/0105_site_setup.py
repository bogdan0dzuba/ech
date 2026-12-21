"""Настройка сайта под ключ: согласие, состояние наблюдения и журнал изменений (Issue #1207).

Только расширяющая: две новые таблицы, существующие данные и код не затрагиваются. Откат удаляет согласия и журнал:
созданное у клиента (счетчик, сайт в Вебмастере, код на сайте) при этом остается, а кнопка «Отменить изменение» после
этого недоступна, поэтому перед откатом схемы установки кода отменяют из кабинета.

Revision ID: 0105
Revises: 0103
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0105"
down_revision = "0103"
branch_labels = None
depends_on = None

STATUSES = ("off", "active", "done", "expired")
ACTIONS = ("counter_create", "webmaster_add", "install_blog", "install_wordpress", "install_repo")
OP_STATUSES = ("sent", "unknown", "done", "failed", "rolling_back", "rolled_back")


def _json():
    return sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    op.create_table(
        "site_setup",
        sa.Column("site_id", sa.Uuid(), primary_key=True),
        sa.Column("client_id", sa.Uuid(), sa.ForeignKey("client.id", ondelete="CASCADE"), nullable=False),
        sa.Column("host", sa.String(253), nullable=False),
        sa.Column("status", sa.String(8), nullable=False, server_default="off"),
        sa.Column("consent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("consent_by", sa.Uuid(), sa.ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True),
        sa.Column("consent_version", sa.String(20), nullable=True),
        sa.Column("consent_source", sa.String(8), nullable=True),
        sa.Column("consent_actions", _json(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("account_mark", sa.String(16), nullable=True),
        sa.Column("needs", _json(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("checks", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("next_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deadline_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_token", sa.Uuid(), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("code_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("data_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["site_id", "client_id"], ["site.id", "site.client_id"], ondelete="CASCADE",
                                name="fk_site_setup_site"),
        sa.CheckConstraint("status IN %s" % (STATUSES,), name="ck_site_setup_status"),
        sa.CheckConstraint("status <> 'active' OR consent_at IS NOT NULL", name="ck_site_setup_consent"),
        sa.CheckConstraint("consent_source IS NULL OR consent_source IN ('owner', 'link')",
                           name="ck_site_setup_source"),
    )
    op.create_index("ix_site_setup_due", "site_setup", ["next_at"], postgresql_where=sa.text("status = 'active'"))
    op.create_table(
        "site_setup_op",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("client_id", sa.Uuid(), sa.ForeignKey("client.id", ondelete="CASCADE"), nullable=False),
        sa.Column("site_id", sa.Uuid(), nullable=False),
        sa.Column("host", sa.String(253), nullable=False),
        sa.Column("action", sa.String(20), nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("resource", sa.String(300), nullable=True),
        sa.Column("before", _json(), nullable=False),
        sa.Column("after", _json(), nullable=False),
        sa.Column("error", sa.String(40), nullable=True),
        sa.Column("actor_role", sa.String(8), nullable=False),
        sa.Column("actor_user_id", sa.Uuid(), sa.ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True),
        sa.Column("undone_by", sa.Uuid(), sa.ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("undone_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["site_id", "client_id"], ["site.id", "site.client_id"], ondelete="CASCADE",
                                name="fk_site_setup_op_site"),
        sa.CheckConstraint("action IN %s" % (ACTIONS,), name="ck_site_setup_op_action"),
        sa.CheckConstraint("status IN %s" % (OP_STATUSES,), name="ck_site_setup_op_status"),
    )
    op.create_index("ux_site_setup_op_open", "site_setup_op", ["site_id", "host", "action"], unique=True,
                    postgresql_where=sa.text("status IN ('sent', 'unknown', 'rolling_back')"))
    op.create_index("ix_site_setup_op_site", "site_setup_op", ["site_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_site_setup_op_site", table_name="site_setup_op")
    op.drop_index("ux_site_setup_op_open", table_name="site_setup_op")
    op.drop_table("site_setup_op")
    op.drop_index("ix_site_setup_due", table_name="site_setup")
    op.drop_table("site_setup")
