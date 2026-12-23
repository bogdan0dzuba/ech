import os
from functools import lru_cache

from fastapi import Depends
from sqlalchemy import create_engine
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


def get_engine():
    return create_engine(
        database_url(), pool_pre_ping=True, pool_size=POOL_SIZE, max_overflow=POOL_OVERFLOW
    )


@lru_cache(maxsize=1)
def session_factory() -> sessionmaker:
    return sessionmaker(bind=get_engine(), expire_on_commit=False)


async def _db_turn():
    """Место в очереди к базе: занято, пока сессия запроса не закрыта."""
    yield


# Один объект на все маршруты: предел FastAPI считает по объекту Depends, а не по функции.
_DB_TURN = Depends(_db_turn, max_concurrency=DB_REQUESTS)


def get_db(_turn=_DB_TURN):
    """Зависимость FastAPI: одна сессия на запрос; изменения фиксирует код маршрута."""
    with session_factory()() as db:
        yield db


__all__ = ["Base", "Session", "database_url", "get_db", "get_engine", "session_factory"]
