"""Приглашения для подключения конкретного сайта и одноразовые состояния OAuth."""
import sqlalchemy as sa
from alembic import op

revision = "0103"
down_revision = "0102"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("connection", sa.Column("delegated_domain", sa.String(255), nullable=True))
    op.add_column("connection", sa.Column("write_consent_at", sa.DateTime(timezone=True), nullable=True))
    op.create_table(
        "access_invite",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("client_id", sa.Uuid(), sa.ForeignKey("client.id", ondelete="CASCADE"), nullable=False),
        sa.UniqueConstraint("id", "client_id", name="uq_access_invite_project"),
        sa.Column("domain", sa.String(255), nullable=False),
        sa.Column("secret_hash", sa.LargeBinary(), nullable=False, unique=True),
        sa.Column("created_by", sa.Uuid(), sa.ForeignKey("app_user.id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_access_invite_client", "access_invite", ["client_id"])
    op.create_index("uq_access_invite_open", "access_invite", ["client_id"], unique=True,
                    postgresql_where=sa.text("revoked_at IS NULL"))
    op.create_table(
        "access_invite_provider",
        sa.Column("invite_id", sa.Uuid(), primary_key=True),
        sa.Column("client_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(["invite_id", "client_id"], ["access_invite.id", "access_invite.client_id"],
                                name="fk_access_invite_step", ondelete="CASCADE"),
        sa.Column("provider", sa.String(16), primary_key=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("reason", sa.String(32)),
        sa.Column("create_allowed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("state_hash", sa.LargeBinary(), unique=True),
        sa.Column("browser_hash", sa.LargeBinary()),
        sa.Column("state_expires_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("provider IN ('yandex', 'google')", name="ck_access_invite_provider"),
        sa.CheckConstraint("status IN ('pending', 'connected', 'skipped', 'failed', 'waiting', 'missing')",
                           name="ck_access_invite_status"),
    )


def downgrade():
    op.drop_table("access_invite_provider")
    op.drop_table("access_invite")
    # Доступы, выданные по ссылке, ограничены доменом только этой меткой. Без нее прежний код показал бы сотруднику
    # все сайты аккаунта клиента, поэтому такие токены стираются: клиент даст доступ заново.
    op.execute("""UPDATE connection SET access_token_enc = NULL, refresh_token_enc = NULL, expires_at = NULL,
        status = 'revoked', reason = NULL, revoked_at = now(), updated_at = now()
        WHERE delegated_domain IS NOT NULL AND status <> 'revoked'""")
    op.drop_column("connection", "write_consent_at")
    op.drop_column("connection", "delegated_domain")
