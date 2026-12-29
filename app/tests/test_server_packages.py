"""На сервер едет только requirements.lock (deploy.yml), а в CI рядом стоят пакеты проверок: возьми код сервера один
из них, тесты прошли бы, а служба после выката не запустилась."""
import ast
import re
import sys
from importlib.metadata import packages_distributions
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
# playwright: прототип Тильды со своим requirements-tilda.lock, на сервер не ставится (docs/TILDA-PUBLISHER.md)
KNOWN = sys.stdlib_module_names | {"echo_api", "playwright"}


def plain(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def imported(text):
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Import):
            yield from (a.name.partition(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and not node.level:
            yield node.module.partition(".")[0]


def missing(modules):
    """Чужие модули, пакета которых в requirements.lock нет."""
    lock = (APP / "requirements.lock").read_text(encoding="utf-8")
    server = {plain(name) for name in re.findall(r"^([\w.-]+)(?:\[[^\]]*\])?==", lock, re.M)}
    owners = packages_distributions()
    return {m for m in modules - KNOWN if not server & {plain(d) for d in owners.get(m, ())}}


def test_server_code_uses_only_server_packages():
    files = [*(APP / "echo_api").rglob("*.py"), *(APP / "migrations").rglob("*.py")]
    found = {m for f in files for m in imported(f.read_text(encoding="utf-8"))}
    assert {"fastapi", "sqlalchemy", "alembic", "PIL"} <= found
    assert missing(found) == set()


def test_check_tools_are_caught():
    text = "import pytest\ndef f():\n    from _pytest.x import y\nfrom . import a\nimport os.path, pygments.x, unknown"
    assert missing(set(imported(text))) == {"pytest", "_pytest", "pygments", "unknown"}
