"""Разрешения владельцев на автопубликацию VK и Threads."""
import sqlalchemy as sa
from alembic import op

revision = "0105"
down_revision = "0104"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("ck_publication_threads_manual", "publication", type_="check")
    op.create_table(
        "social_autopost",
        sa.Column("client_id", sa.Uuid(), sa.ForeignKey("client.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("channel", sa.String(8), primary_key=True),
        sa.Column("connection_id", sa.Uuid(), sa.ForeignKey("connection.id", ondelete="CASCADE"), nullable=False),
        sa.Column("connection_updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("site_id", sa.Uuid(), sa.ForeignKey("site.id", ondelete="CASCADE"), nullable=False),
        sa.Column("site_url", sa.String(255), nullable=False),
        sa.Column("target", sa.String(64), nullable=False),
        sa.Column("enabled_since", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("channel IN ('vk', 'threads')", name="ck_social_autopost_channel"),
    )
    # Возврат прежнего адреса не восстанавливает старое согласие.
    op.execute("""
        CREATE FUNCTION invalidate_social_autopost_site() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF NEW.url IS DISTINCT FROM OLD.url THEN
            NEW.updated_at := clock_timestamp();
            DELETE FROM social_autopost WHERE site_id = OLD.id;
          END IF;
          RETURN NEW;
        END $$
    """)
    op.execute("""
        CREATE TRIGGER social_autopost_site_changed BEFORE UPDATE OF url ON site
        FOR EACH ROW EXECUTE FUNCTION invalidate_social_autopost_site()
    """)
    op.execute("""
        CREATE FUNCTION invalidate_social_autopost_connection() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF ROW(NEW.updated_at, NEW.status, NEW.provider_uid, NEW.scopes, NEW.access_token_enc, NEW.expires_at)
             IS DISTINCT FROM
             ROW(OLD.updated_at, OLD.status, OLD.provider_uid, OLD.scopes, OLD.access_token_enc, OLD.expires_at) THEN
            DELETE FROM social_autopost WHERE connection_id = OLD.id;
          END IF;
          RETURN NEW;
        END $$
    """)
    op.execute("""
        CREATE TRIGGER social_autopost_connection_changed AFTER UPDATE ON connection
        FOR EACH ROW EXECUTE FUNCTION invalidate_social_autopost_connection()
    """)



def downgrade() -> None:
    exists = op.get_bind().execute(sa.text(
        "SELECT EXISTS (SELECT 1 FROM social_autopost) OR EXISTS "
        "(SELECT 1 FROM publication WHERE channel IN ('vk', 'threads') AND mode = 'auto')"
    )).scalar()
    if exists:
        raise RuntimeError("Откат остановлен: есть разрешения или автоматические строки VK или Threads")
    op.execute("DROP TRIGGER social_autopost_site_changed ON site")
    op.execute("DROP FUNCTION invalidate_social_autopost_site()")
    op.execute("DROP TRIGGER social_autopost_connection_changed ON connection")
    op.execute("DROP FUNCTION invalidate_social_autopost_connection()")
    op.drop_table("social_autopost")
    op.create_check_constraint("ck_publication_threads_manual", "publication",
                               "channel <> 'threads' OR mode = 'manual'")
