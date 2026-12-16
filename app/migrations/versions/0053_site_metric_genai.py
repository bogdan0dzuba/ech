"""Здоровье сайта: источник google_genai (генеративный поиск Google) в site_metric и истории (Issue #605).

Только расширяющая. Меняются два списка допустимых значений source: ck_site_metric_source и
ck_site_metric_history_source получают google_genai (Search Console, searchAnalytics.query со scope=generativeAi:
показы, клики, CTR AI Overviews и AI Mode). Колонок и таблиц не добавляется, существующие строки остаются
допустимыми, прежний код (откат релиза) продолжает писать и читать свои источники и новых строк не создает.
Откат (downgrade) сначала удаляет строки google_genai (прежней проверке они не подходят) и историю этого источника,
потом возвращает прежние списки: числа пересоберутся сборщиком.

Номер 0053 и родитель 0052 предварительные (по main на 16.12.2026 голова 0052; 0053 может занять другой PR).
Перед слиянием номер и down_revision сверяются с main, голова должна быть ровно одна (docs/COORDINATION.md, раздел 6).

Revision ID: 0053
Revises: 0052
Create Date: 2026-12-16
"""
from typing import Sequence, Union

from alembic import op

revision: str = '0053'
down_revision: Union[str, Sequence[str], None] = '0052'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OLD = "source IN ('speed', 'indexing', 'search', 'goals', 'google_search', 'google_traffic', 'diagnostics')"
NEW = ("source IN ('speed', 'indexing', 'search', 'goals', 'google_search', 'google_traffic', 'diagnostics', "
       "'google_genai')")


def upgrade() -> None:
    # destructive-ok: только расширение списков допустимых источников (google_genai) в ck_site_metric_source и
    # ck_site_metric_history_source; существующие строки остаются допустимыми, старый код продолжает работать.
    for table, name in (('site_metric', 'ck_site_metric_source'),
                        ('site_metric_history', 'ck_site_metric_history_source')):
        op.drop_constraint(name, table, type_='check')
        op.create_check_constraint(name, table, NEW)


def downgrade() -> None:
    op.execute("DELETE FROM site_metric_history WHERE source = 'google_genai'")
    op.execute("DELETE FROM site_metric WHERE source = 'google_genai'")
    for table, name in (('site_metric_history', 'ck_site_metric_history_source'),
                        ('site_metric', 'ck_site_metric_source')):
        op.drop_constraint(name, table, type_='check')
        op.create_check_constraint(name, table, OLD)
