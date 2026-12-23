"""Общее для маршрутов (echo_api/route_tools.py, Issue #1352)."""
import json
import re
import uuid
from pathlib import Path

import pytest

import echo_api
from echo_api.models import Client
from echo_api.route_tools import client_id_or_none, reply


def test_reply_is_never_cached_and_keeps_status():
    res = reply({"error": "not_found"}, 404)
    assert res.status_code == 404 and json.loads(res.body) == {"error": "not_found"}
    assert res.headers["cache-control"] == "no-store" and res.headers["referrer-policy"] == "no-referrer"
    assert reply({}).status_code == 200


def test_reply_adds_extra_header_and_keeps_no_store():
    res = reply({"error": "busy"}, 429, {"Retry-After": "30"})
    assert res.headers["retry-after"] == "30"
    assert res.headers["cache-control"] == "no-store" and res.headers["referrer-policy"] == "no-referrer"
    assert "retry-after" not in reply({}).headers  # заголовок одного ответа не остается следующим


def test_client_id_only_for_existing_client(db):
    client = Client(name="Первый", slug="pervyi")
    db.add(client)
    db.commit()
    assert client_id_or_none(db, str(client.id)) == client.id
    assert client_id_or_none(db, str(uuid.uuid4())) is None


@pytest.mark.parametrize("raw", ["", "нет", "1", None, 7])
def test_bad_client_id_is_none_not_error(db, raw):
    assert client_id_or_none(db, raw) is None


def test_reply_copies_only_shrink():
    """Модули со своим `reply(body, ...)`, которые остались до переноса: новый берет общий, список только убывает."""
    left = {"admin_index_gate_routes.py", "audit_routes.py"}
    copy = re.compile(r"^def _?reply\(body\b", re.MULTILINE)
    found = {p.name for p in Path(echo_api.__file__).parent.rglob("*.py")
             if p.name != "route_tools.py" and copy.search(p.read_text(encoding="utf-8"))}
    assert found == left, "новой копии не заводить (echo_api/route_tools.py), перенесенный модуль убрать из списка"
