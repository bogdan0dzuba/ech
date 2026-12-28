"""Связи между таблицами одного клиента держат и id клиента (Issue #638, A6-05, продолжение решения 88).

Только расширяющая, по образцу 0035: уникальные ключи (id, client_id) у шести таблиц и составные внешние ключи к ним;
столбцы и прежние одностолбцовые ключи остаются. База сама отклонит строку одного клиента со ссылкой на публикацию,
чат, правку, объединение, сайт или пакет другого. Пустая ссылка не проверяется (MATCH SIMPLE).

Действие при удалении то же, что у прежнего ключа столбца. SET NULL со списком столбцов (PostgreSQL 15+) стирает
только ссылку: client_id обязателен, стереть и его база не дала бы.

Порядок: ключи добавляются NOT VALID (новые записи проверяются сразу), затем считаются прежние строки. Противоречий
нет: ключ проверяется целиком. Есть: ключ остается NOT VALID, миграция печатает имя ключа и число строк и данные не
меняет (разбор: docs/DATA-INTEGRITY.md). Выкат из-за старых строк не останавливается.

alembic выполняет миграцию одной транзакцией: блокировки держатся до ее конца, чтение таблиц с новым уникальным
ключом ждет (таблицы малы). Занятая таблица дает отказ без изменений: общий предел ожидания в migrations/env.py.

Revision ID: 0166
Revises: 0165
Create Date: 2026-12-28
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0166'
down_revision: Union[str, Sequence[str], None] = '0165'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

PARENTS = ("publication", "notify_chat", "site_edit", "page_edit", "page_merge_batch", "service_package")

# (таблица, столбец ссылки, куда, действие при удалении)
LINKS = (
    ("article_day_page", "publication_id", "publication", "CASCADE"),
    ("article_reading_page", "publication_id", "publication", "CASCADE"),
    ("article_result", "publication_id", "publication", "CASCADE"),
    ("article_search_day", "publication_id", "publication", "CASCADE"),
    ("article_window_page", "publication_id", "publication", "CASCADE"),
    ("social_post_stat", "publication_id", "publication", "CASCADE"),
    ("site_edit", "publication_id", "publication", "NO ACTION"),
    ("notify_message", "chat_id", "notify_chat", "CASCADE"),
    ("notify_report_message", "chat_id", "notify_chat", "CASCADE"),
    ("notify_link_code", "used_chat", "notify_chat", "SET NULL (used_chat)"),
    ("site_edit_event", "edit_id", "site_edit", "CASCADE"),
    ("page_edit", "rollback_of", "page_edit", "CASCADE"),
    ("page_improve", "site_edit_id", "site_edit", "SET NULL (site_edit_id)"),
    ("page_improve", "edit_id", "page_edit", "SET NULL (edit_id)"),
    ("page_improve", "back_id", "page_edit", "SET NULL (back_id)"),
    ("page_merge_item", "batch_id", "page_merge_batch", "SET NULL (batch_id)"),
    ("page_merge_item", "rollback_id", "page_merge_batch", "SET NULL (rollback_id)"),
    ("service_activation", "site_id", "site", "CASCADE"),
    ("service_activation", "package_id", "service_package", "CASCADE"),
    ("service_package_event", "package_id", "service_package", "SET NULL (package_id)"),
)


def _name(table: str, column: str) -> str:
    return "fk_%s_%s_client" % (table, column)


def mismatched(table: str, column: str, parent: str) -> str:
    """Сколько строк ссылается на строку другого клиента (тот же запрос в docs/DATA-INTEGRITY.md)."""
    return ("SELECT count(*) FROM %s x JOIN %s p ON p.id = x.%s WHERE p.client_id <> x.client_id"
            % (table, parent, column))


def upgrade() -> None:
    for parent in PARENTS:
        op.create_unique_constraint("uq_%s_id_client" % parent, parent, ["id", "client_id"])
    for table, column, parent, action in LINKS:
        op.execute("ALTER TABLE %s ADD CONSTRAINT %s FOREIGN KEY (%s, client_id) REFERENCES %s (id, client_id)"
                   " ON DELETE %s NOT VALID" % (table, _name(table, column), column, parent, action))
    bind = op.get_bind()
    for table, column, parent, _action in LINKS:
        bad = bind.execute(sa.text(mismatched(table, column, parent))).scalar()
        if bad:
            print("0166: %s оставлен NOT VALID, строк другого клиента: %d (docs/DATA-INTEGRITY.md)"
                  % (_name(table, column), bad))
        else:
            op.execute("ALTER TABLE %s VALIDATE CONSTRAINT %s" % (table, _name(table, column)))


def downgrade() -> None:
    for table, column, _parent, _action in reversed(LINKS):
        op.drop_constraint(_name(table, column), table, type_='foreignkey')
    for parent in reversed(PARENTS):
        op.drop_constraint("uq_%s_id_client" % parent, parent, type_='unique')
