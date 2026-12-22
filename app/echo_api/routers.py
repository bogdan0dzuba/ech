"""Подключение маршрутов без списка в main.py (Issue #1352).

Правило: переменная `router` или `*_router`, объявленная в любом модуле echo_api строкой `имя = APIRouter(...)`
без отступа, подключается к приложению сама. Вложенный роутер, который другой модуль берет через include_router,
называется `subrouter`.

Порядок подключения: модули по пути файла, внутри модуля по порядку объявления. На выбор маршрута он не влияет, пока
пути разных модулей не пересекаются: это проверяет tests/test_routers.py.
"""
import importlib
import re
from pathlib import Path

from fastapi import APIRouter

_DECLARED = re.compile(r"^(router|\w+_router) = APIRouter\(", re.MULTILINE)


def routers() -> list[APIRouter]:
    root = Path(__file__).parent
    found = []
    for path in sorted(root.rglob("*.py")):
        names = _DECLARED.findall(path.read_text(encoding="utf-8"))
        if names:
            module = importlib.import_module(".".join((__package__, *path.relative_to(root).with_suffix("").parts)))
            found += [getattr(module, name) for name in names]
    return found
