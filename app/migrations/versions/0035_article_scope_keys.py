"""Составные ключи согласованности статьи, варианта и публикации одного клиента (Issue #382, A-DB-02, решение 88).

Только расширяющая: к существующим таблицам добавляются уникальные ключи и составные внешние ключи; столбцы и прежние
одностолбцовые ключи остаются (старый код работает как раньше, решение 6). Что выражает схема:
- article_variant (article_id, client_id) -> article (id, client_id): вариант принадлежит тому же клиенту, что статья;
- publication (article_id, client_id) -> article (id, client_id): так же для публикации;
- publication (variant_id, client_id, article_id, channel) -> article_variant (id, client_id, article_id, channel):
  публикация варианта той же статьи, того же клиента и того же канала.
Сайт (канал site) варианта не имеет: variant_id пуст, и составной ключ по правилу MATCH SIMPLE для такой строки не
проверяется. Это намеренно: пустой variant_id у канала не site запрещает прежняя проверка ck_publication_variant,
а согласованность статьи и клиента у строки site держит ключ publication -> article.

Порядок на живой базе (поэтапная проверка): 1) проверка целостности существующих строк только чтением, при
противоречии миграция отказывает и называет число строк (значений не печатает: исправление обнаруженных данных
согласуется отдельно, молча миграция данные не правит); 2) уникальные ключи; 3) внешние ключи NOT VALID: новые
записи проверяются сразу, существующие нет; 4) VALIDATE CONSTRAINT проверяет существующие.
Остановки эта последовательность не избегает: alembic выполняет миграцию одной транзакцией, поэтому
блокировки, взятые добавлением ключей, держатся до ее конца: чтение и запись article и article_variant и запись
publication ждут (таблицы малы, ожидание короткое).
lock_timeout 10 секунд: если таблица занята, миграция ждет не дольше 10 секунд и отказывает, ничего не изменив; пока
она ждет, запросы приложения к этим таблицам, и чтение тоже, стоят за ней. Параметр действует до конца транзакции
всего `alembic upgrade head`, то есть и на следующие миграции того же запуска.
Откат только снимает добавленные ограничения. Выкат обычным путем после копии базы вне сервера (Issue #18).

Revision ID: 0035
Revises: 0034
Create Date: 2026-12-15
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0035'
# номер следующий свободный по main на 15.12.2026; перед слиянием сверить с main (COORDINATION.md, раздел 6)
down_revision: Union[str, Sequence[str], None] = '0034'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# (имя проверки, запрос числа противоречивых строк); те же запросы в docs/DATA-INTEGRITY.md и тесте миграции
CHECKS = (
    ("вариант и статья у разных клиентов",
     "SELECT count(*) FROM article_variant v JOIN article a ON a.id = v.article_id WHERE a.client_id <> v.client_id"),
    ("публикация и статья у разных клиентов",
     "SELECT count(*) FROM publication p JOIN article a ON a.id = p.article_id WHERE a.client_id <> p.client_id"),
    ("публикация и вариант расходятся по клиенту, статье или каналу",
     "SELECT count(*) FROM publication p JOIN article_variant v ON v.id = p.variant_id "
     "WHERE v.client_id <> p.client_id OR v.article_id <> p.article_id OR v.channel <> p.channel"),
)

FKS = (
    ("article_variant", "fk_article_variant_article", "(article_id, client_id)", "article (id, client_id)",
     " ON DELETE CASCADE"),
    ("publication", "fk_publication_article", "(article_id, client_id)", "article (id, client_id)", ""),
    ("publication", "fk_publication_variant", "(variant_id, client_id, article_id, channel)",
     "article_variant (id, client_id, article_id, channel)", ""),
)


def upgrade() -> None:
    bind = op.get_bind()
    bad = [(name, bind.execute(sa.text(sql)).scalar()) for name, sql in CHECKS]
    bad = [(name, n) for name, n in bad if n]
    if bad:
        raise RuntimeError("0035: в базе есть противоречивые строки, ключи не добавлены, данные не изменены: "
                           + "; ".join("%s: %d" % b for b in bad) + " (docs/DATA-INTEGRITY.md)")
    op.execute("SET LOCAL lock_timeout = '10s'")
    op.create_unique_constraint('uq_article_id_client', 'article', ['id', 'client_id'])
    op.create_unique_constraint('uq_article_variant_scope', 'article_variant',
                                ['id', 'client_id', 'article_id', 'channel'])
    for table, name, cols, ref, action in FKS:
        op.execute("ALTER TABLE %s ADD CONSTRAINT %s FOREIGN KEY %s REFERENCES %s%s NOT VALID"
                   % (table, name, cols, ref, action))
    for table, name, _cols, _ref, _action in FKS:
        op.execute("ALTER TABLE %s VALIDATE CONSTRAINT %s" % (table, name))


def downgrade() -> None:
    for table, name, _cols, _ref, _action in reversed(FKS):
        op.drop_constraint(name, table, type_='foreignkey')
    op.drop_constraint('uq_article_variant_scope', 'article_variant', type_='unique')
    op.drop_constraint('uq_article_id_client', 'article', type_='unique')
