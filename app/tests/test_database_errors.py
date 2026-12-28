"""В тексте ошибок базы нет значений запроса и строки таблицы (Issue #638, A3-08)."""
import logging
import traceback

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DataError, DBAPIError, IntegrityError, ProgrammingError

from echo_api.models import Client

SECRET = "tajna-klienta"


def shown(e):
    """Все, что увидит журнал: сама ошибка, причина и след вызова."""
    return "".join(traceback.format_exception(e)) + repr(e) + str(e.orig) + repr(e.orig)


@pytest.mark.parametrize("sql,params,error,state,left", [
    ("INSERT INTO client (id, name, slug) SELECT gen_random_uuid(), :v, slug FROM client LIMIT 1", {"v": SECRET},
     IntegrityError, "23", "constraint"),
    ("INSERT INTO client (id, name) VALUES (NULL, :v)", {"v": SECRET}, IntegrityError, "23502", "null value"),
    ("SELECT CAST(:v AS uuid)", {"v": SECRET}, DataError, "22P02", 'type uuid: "..."'),
    ("SELECT CAST(:v AS integer)", {"v": SECRET}, DataError, "22P02", 'type integer: "..."'),
    ("SELECT CAST(:v AS uuid)", {"v": 'a"' + SECRET}, DataError, "22P02", 'type uuid: "..."'),
    ("SELECT CAST(:v AS integer)", {"v": SECRET + "\nb"}, DataError, "22P02", 'type integer: "..."'),
])
def test_values_do_not_reach_error_text(db, sql, params, error, state, left):
    db.add(Client(name="Первый", slug="pervyj"))
    db.commit()
    with pytest.raises(error) as e:
        db.execute(text(sql), params)
    db.rollback()
    out = shown(e.value)
    assert SECRET not in out, out
    assert left in out  # что нарушено, по-прежнему видно
    assert e.value.orig.sqlstate.startswith(state)


def test_constraint_name_stays_readable(db):
    db.add(Client(name="Первый", slug="odin"))
    db.commit()
    db.add(Client(name=SECRET, slug="odin"))
    with pytest.raises(IntegrityError) as e:
        db.flush()
    db.rollback()
    assert e.value.orig.diag.constraint_name in str(e.value)  # по имени ограничения код различает отказы
    assert SECRET not in shown(e.value) and "odin" not in str(e.value.orig)


def test_other_errors_keep_details_but_not_parameters(db, caplog):
    with pytest.raises(ProgrammingError) as e:
        db.execute(text("SELECT :v FROM net_takoj_tablicy"), {"v": SECRET})
    db.rollback()
    assert "net_takoj_tablicy" in str(e.value.orig) and SECRET not in shown(e.value)
    with caplog.at_level(logging.ERROR):
        try:
            db.execute(text("SELECT CAST(:v AS uuid)"), {"v": SECRET})
        except DBAPIError:
            logging.getLogger("echo_api").exception("сбой")
    db.rollback()
    assert "сбой" in caplog.text and SECRET not in caplog.text
