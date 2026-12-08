import os
from functools import lru_cache

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker


class Base(DeclarativeBase):
    pass


def database_url() -> str:
    # Не подставлять рабочие учетные данные по умолчанию.
    return os.environ["DATABASE_URL"]


def get_engine():
    return create_engine(database_url(), pool_pre_ping=True)


@lru_cache(maxsize=1)
def session_factory() -> sessionmaker:
    return sessionmaker(bind=get_engine(), expire_on_commit=False)


def get_db():
    """Зависимость FastAPI: одна сессия на запрос; изменения фиксирует код маршрута."""
    with session_factory()() as db:
        yield db


__all__ = ["Base", "Session", "database_url", "get_db", "get_engine", "session_factory"]
