"""Ручной канал Threads."""
import sqlalchemy as sa
from alembic import op

revision = "0104"
down_revision = "0103"
branch_labels = None
depends_on = None

OLD = "('site', 'tg', 'max', 'vk', 'ok', 'dzen')"
NEW = "('site', 'tg', 'max', 'vk', 'ok', 'dzen', 'threads')"


def _channels(values):
    op.drop_constraint("ck_article_variant_channel", "article_variant", type_="check")
    op.create_check_constraint("ck_article_variant_channel", "article_variant",
                               f"channel IN {values} AND channel <> 'site'")
    op.drop_constraint("ck_publication_channel", "publication", type_="check")
    op.create_check_constraint("ck_publication_channel", "publication", f"channel IN {values}")


def upgrade() -> None:
    _channels(NEW)
    op.create_check_constraint("ck_publication_threads_target", "publication",
                               "channel <> 'threads' OR mode = 'manual' OR "
                               "(target IS NOT NULL AND target ~ '^threads:[0-9]{1,32}$')")


def downgrade() -> None:
    # Не удаляем материалы и историю. Откат возможен только после отдельного решения по данным.
    exists = op.get_bind().execute(sa.text(
        "SELECT EXISTS (SELECT 1 FROM article_variant WHERE channel = 'threads') "
        "OR EXISTS (SELECT 1 FROM publication WHERE channel = 'threads')"
    )).scalar()
    if exists:
        raise RuntimeError("Откат остановлен: в базе есть материалы Threads")
    op.drop_constraint("ck_publication_threads_target", "publication", type_="check")
    _channels(OLD)
