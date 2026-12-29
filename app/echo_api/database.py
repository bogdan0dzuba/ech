import os
import threading
from functools import lru_cache

from fastapi import Depends
from sqlalchemy import create_engine, event
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker


class Base(DeclarativeBase):
    pass


def database_url() -> str:
    # Не подставлять рабочие учетные данные по умолчанию.
    return os.environ["DATABASE_URL"]


# Сколько запросов API одновременно держат сессию базы. Остальные ждут очереди, не занимая
# ни потока, ни соединения. Без этого предела запросы занимали все соединения и ждали
# свободного потока, а все потоки ждали соединений: API замирал на 30 секунд (Issue 1099).
# Место занято до конца ответа и его фоновых задач, поэтому мест столько же, сколько потоков.
DB_REQUESTS = 40
# Соединений больше, чем запросов: до 19 берут фоновые работы API, часть маршрутов берет второе
# (отдельная транзакция, журнал). Постоянно открыты только POOL_SIZE. В одном запросе не больше
# двух соединений сразу: на третьем запас кончается, и взаимная блокировка вернется.
POOL_SIZE = 10
POOL_OVERFLOW = 60
CONNECT_TIMEOUT = 10  # секунд на новое соединение: база не отвечает, значит ошибка, а не вечное ожидание
# Без JIT: наши запросы короткие, а база полсекунды компилировала запрос списка статей ради пяти строк
NO_JIT = "-c jit=off"


def _options() -> str:
    """Свои options заменяют PGOPTIONS целиком, а echo-ctl включает им «только чтение» для проверок: складываем."""
    return ("%s %s" % (os.environ.get("PGOPTIONS", ""), NO_JIT)).strip()


# Пределы на стороне базы, только для запросов API: зависший запрос не держит место в очереди и чужие строки вечно.
# Первое: сколько идет одна команда вместе с ожиданием блокировок. Второе: сколько транзакция молчит, пока маршрут занят
# другим (внешние сервисы отвечают быстрее). Ночные службы, публикатор и миграции без пределов: у них свои сроки, а
# соединения с блокировкой запуска молчат часами.
REQUEST_LIMITS = {"statement_timeout": "60s", "idle_in_transaction_session_timeout": "5min"}
TIMED_OUT = "57014"  # query_canceled: код ошибки по первому сроку (main.database_error)
_LIMITS_SQL = "; ".join("SET LOCAL %s = '%s'" % kv for kv in REQUEST_LIMITS.items())
_LIMITED = "request_limits"  # отметка в Session.info: сессия запроса API


# Классы ошибок PostgreSQL, в текст которых сервер кладет значения: 22 «неверные данные» и 23 «нарушено ограничение»
# (DETAIL: «Failing row contains (...)», то есть строка таблицы целиком).
_VALUE_ERRORS = ("22", "23")


def _hide_values(context) -> None:
    """В тексте ошибки базы остается первая строка: что нарушено и имя ограничения. Значения в журнал службы не
    попадают (Issue #638, A3-08). Код ошибки, `orig` и `diag` прежние. У прочих ошибок (взаимная блокировка, нет
    таблицы) подробности нужны для разбора, значений клиента в них нет."""
    original = context.original_exception
    state = getattr(original, "sqlstate", None) or ""
    if state[:2] not in _VALUE_ERRORS or not original.args:
        return
    full = str(original.args[0])
    short = full.split("\n", 1)[0]
    if state.startswith("22"):  # invalid input syntax for type uuid: "значение"
        head, quote, _ = short.partition('"')  # до конца строки: в самом значении бывают кавычки и перенос строки
        short = head + '"..."' if quote else head
    original.args = (short, *original.args[1:])
    wrapped = context.sqlalchemy_exception
    if wrapped is not None:
        wrapped.args = tuple(a.replace(full, short) if isinstance(a, str) else a for a in wrapped.args)


_lost = threading.local()


def _note_loss(context) -> None:
    """Соединение оборвалось посреди работы или не открылось. Проверка соединения перед выдачей из пула не в счет: она
    сама берет новое."""
    if context.is_pre_ping:
        return
    if context.is_disconnect or (context.connection is None
                                 and isinstance(context.sqlalchemy_exception, OperationalError)):
        _lost.seen = True


def lost_connection() -> bool:
    """Теряла ли работа этого потока соединение с базой после прошлого вызова."""
    seen = getattr(_lost, "seen", False)
    _lost.seen = False
    return seen


def get_engine():
    engine = create_engine(
        database_url(), pool_pre_ping=True, pool_size=POOL_SIZE, max_overflow=POOL_OVERFLOW,
        connect_args={"connect_timeout": CONNECT_TIMEOUT, "options": _options()},
        hide_parameters=True,  # значения запросов не пишутся в текст исключений и журнал
    )
    event.listen(engine, "handle_error", _hide_values)
    event.listen(engine, "handle_error", _note_loss)
    return engine


@lru_cache(maxsize=1)
def session_factory() -> sessionmaker:
    return sessionmaker(bind=get_engine(), expire_on_commit=False)


@event.listens_for(Session, "after_begin")
def _limit_request(session, transaction, connection) -> None:
    """SET LOCAL кончается вместе с транзакцией: соединение вернется в общий пул без пределов."""
    if session.info.get(_LIMITED) and not transaction.nested:
        with connection.connection.cursor() as cursor:
            cursor.execute(_LIMITS_SQL)


async def _db_turn():
    """Место в очереди к базе: занято, пока сессия запроса не закрыта."""
    yield


# Один объект на все маршруты: предел FastAPI считает по объекту Depends, а не по функции.
_DB_TURN = Depends(_db_turn, max_concurrency=DB_REQUESTS)


def get_db(_turn=_DB_TURN):
    """Зависимость FastAPI: одна сессия на запрос; изменения фиксирует код маршрута."""
    with session_factory()() as db:
        db.info[_LIMITED] = True
        yield db


__all__ = ["Base", "Session", "database_url", "get_db", "get_engine", "session_factory"]
