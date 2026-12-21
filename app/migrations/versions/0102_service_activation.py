"""Разрешение автопубликации для конкретного сайта и пакета.

Новых разрешений по умолчанию нет. Откат удаляет только назначения автопубликации.
"""
import sqlalchemy as sa
from alembic import op

revision = "0102"
down_revision = "0101"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "service_activation",
        sa.Column("client_id", sa.Uuid(), sa.ForeignKey("client.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("site_id", sa.Uuid(), sa.ForeignKey("site.id", ondelete="CASCADE"), nullable=False),
        sa.Column("package_id", sa.Uuid(), sa.ForeignKey("service_package.id", ondelete="CASCADE"), nullable=False),
        sa.Column("site_url", sa.String(255), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.false(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("service_activation")
