import os

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass


def database_url() -> str:
    # Не подставлять рабочие учетные данные по умолчанию.
    return os.environ["DATABASE_URL"]


def get_engine():
    return create_engine(database_url(), pool_pre_ping=True)
