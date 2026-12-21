"""Разрешение владельца на автопубликацию Telegram."""
import sqlalchemy as sa
from alembic import op

revision = "0103"
down_revision = "0102"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tg_channel", sa.Column("autopost_since", sa.DateTime(timezone=True), nullable=True))
    op.add_column("tg_channel", sa.Column("autopost_site_url", sa.String(255), nullable=True))


def downgrade() -> None:
    op.drop_column("tg_channel", "autopost_site_url")
    op.drop_column("tg_channel", "autopost_since")
