"""Сторож: каждое зашифрованное поле моделей (*_enc) знают `rewrap` и `backup_check` (аудит A3-06, Issue #631).

Иначе после смены TOKEN_ENC_KEY или восстановления из копии поле тихо станет нечитаемым, а проверка скажет
«нечитаемых 0».
"""
import inspect

import pytest
from sqlalchemy import LargeBinary, event

from echo_api import (
    ai_keys,
    audit_service,
    backup_check,
    bank_income,
    connections,
    mfa,
    passwords,
    repo_access,
    rewrap,
    sales,
    threads_access,
    threads_app,
    vk_access,
    vk_reader,
    wp_credentials,
)
from echo_api.models import Base
from echo_api.notify import bot as notify_bot

# Поля, которые код больше не читает и не пишет: остаток решения 810, столбец удалит отдельная миграция (0106).
ABANDONED = {("tg_channel", "token_enc")}
REWRAP_MODULES = (ai_keys, audit_service, bank_income, connections, mfa, notify_bot, passwords, repo_access, sales,
                  threads_access, threads_app, vk_access,
                  vk_reader,
                  wp_credentials)


MODELS = {m.class_.__tablename__: m.class_.__name__ for m in Base.registry.mappers}


def encrypted_columns():
    return sorted((t.name, c.name) for t in Base.metadata.tables.values() for c in t.columns
                  if c.name.endswith("_enc") and isinstance(c.type, LargeBinary) and (t.name, c.name) not in ABANDONED)


def tables_read(db, func):
    seen = []

    def spy(_conn, _cur, statement, *_a):
        seen.append(statement)

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", spy)
    try:
        func()
    finally:
        event.remove(engine, "before_cursor_execute", spy)
    return " ".join(seen)


def test_the_list_is_not_empty():
    assert ("user_totp", "pending_enc") in encrypted_columns() and len(encrypted_columns()) >= 10


@pytest.mark.parametrize("name", ["rewrap", "backup_check"])
def test_every_encrypted_column_is_covered(db, name, capsys):
    # Кусок кода на одну таблицу: функция rewrap_all модуля или цикл проверки копии. Имени столбца во всем тексте мало:
    # `token_enc` есть у нескольких таблиц, и пропуск одной скрылся бы за другой.
    if name == "rewrap":
        sql = tables_read(db, rewrap.main)
        pieces = [inspect.getsource(m.rewrap_all) for m in REWRAP_MODULES]
    else:
        sql = tables_read(db, lambda: backup_check.check(db))
        db.rollback()
        pieces = inspect.getsource(backup_check.check).split("\n    for ")
    missed = [f"{t}.{c}" for t, c in encrypted_columns()
              if f"{t}.{c}" not in sql or not any(MODELS[t] in p and c in p for p in pieces)]
    assert not missed, f"{name} не видит зашифрованные поля: {missed}"
