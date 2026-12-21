"""Строки клиентов, прочитанные заранее одним запросом на таблицу: для списков, где правило одного клиента
(`publish_connection.status`) применяется к сотням. Само правило не меняется: функции чтения строки по клиенту берут
ее через `one`, а она смотрит сначала в прочитанное.

Прочитанное живет только внутри `reading` и в этой сессии. Внутри `reading` эти таблицы не меняют."""
from contextlib import contextmanager

from sqlalchemy import select
from sqlalchemy.orm import Session

_KEY = "echo_client_rows"


@contextmanager
def reading(db: Session, client_ids, *models):
    ids = frozenset(client_ids)
    rows = {m: {r.client_id: r for r in db.scalars(select(m).where(m.client_id.in_(ids)))} if ids else {}
            for m in models}
    before = db.info.get(_KEY)
    db.info[_KEY] = (ids, rows)
    try:
        yield
    finally:
        if before is None:
            del db.info[_KEY]
        else:
            db.info[_KEY] = before


def one(db: Session, model, client_id):
    """Строка таблицы `model` этого клиента (у клиента она одна) или None."""
    ids, rows = db.info.get(_KEY, (frozenset(), {}))
    if client_id in ids and model in rows:
        return rows[model].get(client_id)
    return db.scalar(select(model).where(model.client_id == client_id))
