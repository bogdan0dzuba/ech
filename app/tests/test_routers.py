"""Маршруты подключаются обходом пакета (echo_api/routers.py, Issue #1352): ничего не пропадает и не заслоняет."""
import re
from itertools import combinations
from pathlib import Path

from fastapi import FastAPI

from echo_api import access_github, access_site, access_social, access_telegram
from echo_api.admin_routes import api_routes
from echo_api.main import app
from echo_api.routers import routers

PACKAGE = Path(__file__).resolve().parents[1] / "echo_api"


def _routes():
    """(метод, путь, номер роутера) всех маршрутов, подключенных обходом."""
    found = []
    for number, router in enumerate(routers()):
        single = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
        single.include_router(router)
        found += [(method, path, number) for path, methods, _ in api_routes(single) for method in methods]
    return found


def _overlap(a, b):
    """Могут ли два шаблона пути совпасть на одном адресе (с запасом: часть с параметром подходит к любой)."""
    left, right = a.split("/"), b.split("/")
    for x, y in zip(left, right, strict=False):
        if ":path}" in x or ":path}" in y:
            return True
        if x != y and "{" not in x and "{" not in y:
            return False
    return len(left) == len(right)


def test_every_declared_router_is_connectable():
    """Роутер с другим именем или с отступом обход не увидит: такая строка роняет тест."""
    bad = []
    for path in PACKAGE.rglob("*.py"):
        if path.name == "routers.py":
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            if "APIRouter(" in line and not re.match(r"(router|\w+_router|subrouter) = APIRouter\(", line):
                bad.append("%s: %s" % (path.relative_to(PACKAGE), line.strip()))
    assert not bad


def test_every_subrouter_is_included():
    """subrouter обход пропускает: его маршруты должны дойти до приложения через чей-то include_router."""
    served = {(path, frozenset(methods)) for path, methods, _ in api_routes(app)}
    declared = {p.stem for p in PACKAGE.rglob("*.py")
                if re.search(r"^subrouter = APIRouter\(", p.read_text(encoding="utf-8"), re.MULTILINE)}
    modules = (access_github, access_site, access_social, access_telegram)
    assert declared == {m.__name__.rsplit(".", 1)[1] for m in modules}  # новый вложенный роутер добавить сюда
    for module in modules:
        for route in module.subrouter.routes:
            assert (route.path, frozenset(route.methods)) in served, route.path


def test_no_route_depends_on_module_order():
    """Порядок роутеров задан именами файлов. Пересечение путей одного метода из разных роутеров сделало бы выбор
    маршрута зависимым от имени файла: такие маршруты держать в одном роутере (там порядок задан явно)."""
    bad = [(a, b) for a, b in combinations(_routes(), 2)
           if a[0] == b[0] and _overlap(a[1], b[1]) and (a[2] != b[2] or a[1] == b[1])]
    assert not bad


def test_every_handler_is_served_once():
    """Двойное подключение открыло бы маршрут второй раз, возможно мимо защиты родителя: вложенный роутер с именем
    *_router или ручной include_router в main.py рядом с обходом."""
    seen = [(method, dependant.call) for _, methods, dependant in api_routes(app) for method in methods]
    twice = sorted({"%s %s.%s" % (m, f.__module__, f.__qualname__) for m, f in seen if seen.count((m, f)) > 1})
    assert not twice
