"""Здоровье сайта: источники Google в site_metric (Issue #335, решение 111).

Только расширяющая. Меняется один список допустимых значений: в проверку ck_site_metric_source добавляются источники
google_search (Search Console: показы, клики, CTR, средняя позиция) и google_traffic (GA4: сеансы, пользователи).
Колонок и таблиц не добавляется, существующие строки остаются допустимыми, прежний код (откат релиза) продолжает
писать и читать свои четыре источника. Откат (downgrade) сначала удаляет строки Google (они прежней проверке не
подходят), потом возвращает прежний список: числа Google пересоберутся сборщиком.

Номер 0042 и родитель 0041 предварительные (по main на 15.12.2026 голова 0041, site_edit; PR 465 с 0041_strategy
перенумеруется). Перед слиянием номер и down_revision сверяются с main, голова должна быть ровно одна
(docs/COORDINATION.md, раздел 6).

Revision ID: 0042
Revises: 0041
Create Date: 2026-12-15
"""
from typing import Sequence, Union

from alembic import op

revision: str = '0042'
down_revision: Union[str, Sequence[str], None] = '0041'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OLD = "source IN ('speed', 'indexing', 'search', 'goals')"
NEW = "source IN ('speed', 'indexing', 'search', 'goals', 'google_search', 'google_traffic')"


def upgrade() -> None:
    # destructive-ok: только расширение списка допустимых источников в ck_site_metric_source (google_search,
    # google_traffic); существующие строки остаются допустимыми, старый код продолжает работать (решение 111).
    op.drop_constraint('ck_site_metric_source', 'site_metric', type_='check')
    op.create_check_constraint('ck_site_metric_source', 'site_metric', NEW)


def downgrade() -> None:
    op.execute("DELETE FROM site_metric WHERE source IN ('google_search', 'google_traffic')")
    op.drop_constraint('ck_site_metric_source', 'site_metric', type_='check')
    op.create_check_constraint('ck_site_metric_source', 'site_metric', OLD)
