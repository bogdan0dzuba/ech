from alembic import context
from sqlalchemy import text

from echo_api import (  # noqa: F401
    models,  # noqa: F401  (регистрирует таблицы для autogenerate и alembic check)
    proposals,
    sales,
    service_activation,
)
from echo_api.database import Base, database_url, get_engine
from echo_api.finance import models as finance_models  # noqa: F401  (схема finance)

target_metadata = Base.metadata

# Миграция идет при работающем прежнем релизе, в том числе автовыкатом без человека. Пока ALTER TABLE ждет блокировку
# таблицы, за ним в очередь встают все запросы к ней. Предел действует на каждую блокировку отдельно, а уже взятые
# держатся до конца транзакции, поэтому он короткий. Не дождались: вся миграция отменяется (одна транзакция), выкат
# останавливается до переключения релиза, следующий запуск повторит. Другое значение на один запуск:
# alembic -x lock_timeout=30s upgrade head.
LOCK_TIMEOUT = "5s"


def include_object(obj, name, type_, reflected, compare_to):
    """Сравниваем только схемы public и finance: прочие схемы базы (служебные) в проверку не входят."""
    if type_ == "table" and reflected:
        return getattr(obj, "schema", None) in (None, "public", "finance")
    return True


def run_migrations_offline():
    context.configure(
        url=database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online():
    engine = get_engine()
    try:
        with engine.connect() as connection:
            context.configure(connection=connection, target_metadata=target_metadata, include_schemas=True,
                              include_object=include_object)
            with context.begin_transaction():
                limit = context.get_x_argument(as_dictionary=True).get("lock_timeout", LOCK_TIMEOUT)
                connection.execute(text("SELECT set_config('lock_timeout', :limit, true)"), {"limit": limit})
                context.run_migrations()
    finally:
        engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
