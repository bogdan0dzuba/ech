"""Странный и огромный ввод на каждый маршрут: отказ бывает любым, сбоя сервера (500) не бывает.

Маршруты и поля берутся из самого приложения: новый маршрут попадает сюда сам. Наружу тест не ходит: чужой адрес
отвечает как недоступный. В CI каждое поле получает часть странных значений, полный перебор (около 2 минут):
ECHO_ODD_INPUT=full python3 scripts/dev_check.py --env -- pytest -q tests/test_odd_input.py
"""
import json
import os
import re
import socket
from typing import get_args

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from pydantic import BaseModel
from sqlalchemy import text

from echo_api import source_limit, yandex_oauth
from echo_api.admin_routes import api_routes
from echo_api.main import app
from echo_api.models import Site

NOBODY = "00000000-0000-0000-0000-000000000000"
# байт NUL (PostgreSQL его не хранит), половина суррогатной пары, длинное, число вне bigint, не тот вид
VALUES = ["слово и\x00 еще слово", "\ud800", 10**30, "ж" * 20_000, "", "https://[::1", -1, None, {"a\x00b": "a\x00b"},
          ["a\x00b"], [None], "-1", 0, True, [], {}]
PATHS = ["a%00b", "нет🙂", "x" * 3000, "9" * 40, "-1", NOBODY]
QUERIES = ["a\x00b", "9" * 40, "ж" * 500, "", "-1", "2026-13-45"]
FULL = os.getenv("ECHO_ODD_INPUT") == "full"
# Сервис не настроен или недоступен: честный отказ, а не сбой.
HONEST = {"not_configured", "yandex_unavailable", "google_unavailable", "storage_unavailable"}


def fields_of(kind) -> dict:
    """Поля модели тела, в том числе внутри Optional и Annotated."""
    if isinstance(kind, type) and issubclass(kind, BaseModel):
        return dict(kind.model_fields)
    return next((found for inner in get_args(kind) if (found := fields_of(inner))), {})


def plausible(name, field):
    """Правдоподобное значение: модель пропускает тело, и до обработчика доходит одно странное поле."""
    kind = str(field.annotation)
    if "Literal" in kind:
        return next((a for a in get_args(field.annotation) if isinstance(a, str)), "on")
    for mark, value in (("bool", True), ("int", 1), ("float", 1.0), ("list", []), ("dict", {}), ("date", "2026-12-01")):
        if mark in kind:
            return value
    if "UUID" in kind or name.endswith("_id"):
        return NOBODY
    if "url" in name or "site" in name:
        return "https://client.example"
    return "ivan@example.com" if "mail" in name else "текст"


def query_names(dependant):
    """Параметры маршрута и его зависимостей."""
    yield from (q.alias for q in dependant.query_params)
    for inner in dependant.dependencies:
        yield from query_names(inner)


def some(values, turn):
    """Первые два значения всегда, остальные по очереди: соседние поля вместе проходят весь список."""
    return values if FULL else [*values[:2], values[2 + turn % (len(values) - 2)]]


def requests_for(path, method, dependant, own):
    """Запросы к маршруту: (адрес, тело, параметры). own: свой проект, иначе дальше проверки клиента не пройти."""
    names = re.findall(r"{(\w+)(?::path)?}", path)

    def url(value):
        return re.sub(r"{(\w+)(?::path)?}", lambda m: own if m[1] == "client_id" and value == NOBODY else value, path)

    for value in some(PATHS, len(path)) if names else []:
        yield url(value), {}, {}
    for turn, query in enumerate(query_names(dependant), len(path)):
        for value in some(QUERIES, turn):
            yield url(NOBODY), {}, {query: value}
    if method not in ("POST", "PUT", "PATCH"):
        return
    fields = fields_of(dependant.body_params[0].field_info.annotation) if dependant.body_params else {}
    good = {name: plausible(name, f) for name, f in fields.items()}
    yield url(NOBODY), good, {}
    for turn, name in enumerate(fields, len(path)):
        for value in some(VALUES, turn):
            yield url(NOBODY), {**good, name: value}, {}


def own_project(db, uid):
    """Проект вошедшего человека с адресом сайта; выбор повторяется, потому что запросы проекты создают и убирают."""
    own = db.scalar(text("SELECT m.client_id FROM membership m JOIN app_user u ON u.id = m.user_id "
                         "WHERE u.yandex_uid = :u ORDER BY 1 LIMIT 1"), {"u": uid})
    if own and not db.scalar(text("SELECT 1 FROM site WHERE client_id = :c"), {"c": own}):
        db.add(Site(client_id=own, url="https://%s.example" % uid))
    db.commit()
    return str(own or NOBODY)


@pytest.fixture
def offline(monkeypatch):
    """Обрыв любого соединения из Python, в том числе через прокси; база ходит через libpq и сюда не попадает."""
    def refuse(sock, address):
        raise ConnectionRefusedError("наружу в тестах нельзя: %r" % (address,))

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, *a, **k: refuse(None, host))


@pytest.mark.parametrize("uid, admin", [("1001", True), ("2002", False)], ids=["суперадмин", "клиент"])
def test_no_route_breaks_on_odd_input(web, gw, db, offline, monkeypatch, uid, admin):
    monkeypatch.setenv("ECHO_COMPANY_PROFILE", "all")  # выключенный экран отвечал бы 404 до разбора ввода
    if admin:
        monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    gw.info = yandex_oauth.YandexUser(uid, "ivan" if admin else "petr", "Имя")
    c = TestClient(app, follow_redirects=False, raise_server_exceptions=False)
    sign_in(c)
    broken, answered = {}, 0
    for path, methods, dependant in sorted(api_routes(app), key=lambda r: r[0]):
        if path.startswith("/api/admin/") and not admin:
            continue  # клиента туда не пускает матрица test_admin_ai_keys
        origin = "https://api.echo-ai.tech" if path.startswith("/access-link") else ORIGIN
        for method in sorted(methods - {"HEAD"}):
            own = own_project(db, uid)
            for url, body, query in requests_for(path, method, dependant, own):
                source_limit.shared_counters.reset()
                r = c.request(method, url, params=query,
                              headers={"Origin": origin, "X-Echo-Project": own, "Content-Type": "application/json"},
                              content=json.dumps(body) if method in ("POST", "PUT", "PATCH") else None)
                answered += r.status_code not in (401, 403)
                if r.status_code >= 500 and not any(code in r.text for code in HONEST):
                    case = (url[:80], repr(body)[:200], repr(query)[:80])
                    broken.setdefault((method, path, r.status_code), []).append(case)
                if r.status_code == 401:
                    sign_in(c)  # выход, удаление сеансов: войти заново и идти дальше
    assert not broken, "\n".join("%s: %d, %s" % (where, len(how), how[:5]) for where, how in broken.items())
    assert answered > 500  # не заперты на входе: запросы доходят до обработчиков
