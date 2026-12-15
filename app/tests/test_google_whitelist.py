"""Белый список вызовов Google (Issue #354, часть A; решения 44 и 97): сейчас только чтение. Тест падает, если в коде
появился адрес googleapis.com, метод HTTP или имя вызова, которых нет в списке. Запись (ступень 2, часть B) добавляется
сюда осознанно, одной правкой списка и приемкой; удаление, изменение владельцев и пользователей не добавляется никогда
(решение 44: запрещено всегда). Живой Google не вызывается: сеть подменена записью вызовов."""
import ast
import inspect
import re
from pathlib import Path

import pytest

from echo_api import google_api as ga

REPO = Path(__file__).resolve().parents[2]
SCAN_DIRS = (REPO / "app" / "echo_api", REPO / "api")  # код сервера и скрипты проверок; веб-кабинет к Google не ходит

# Все адреса googleapis.com, которые вправе встречаться в коде (вне docstring): точные значения строк.
ALLOWED_URLS = {
    # Search Console: список сайтов (GET) и поисковая статистика (POST searchAnalytics.query: чтение)
    "https://www.googleapis.com/webmasters/v3/sites",
    "https://www.googleapis.com/webmasters/v3/sites/%s/searchAnalytics/query",
    # GA4: список ресурсов и потоков (GET), отчет (POST runReport: чтение)
    "https://analyticsadmin.googleapis.com/v1beta/accountSummaries",
    "https://analyticsadmin.googleapis.com/v1beta/properties/%s/dataStreams",
    "https://analyticsdata.googleapis.com/v1beta/properties/%s:runReport",
    # OAuth (обмен кода, обновление, отзыв)
    "https://oauth2.googleapis.com/token",
    "https://oauth2.googleapis.com/revoke",
    # PageSpeed Insights (публичный, без доступа клиента)
    "https://pagespeedonline.googleapis.com/pagespeedonline/v5/runPagespeed?",
    # Права OAuth: чтение запрашиваем; три права ступени 2 только названы для флагов возможностей, не запрашиваются
    "https://www.googleapis.com/auth/webmasters.readonly",
    "https://www.googleapis.com/auth/analytics.readonly",
    "https://www.googleapis.com/auth/webmasters",
    "https://www.googleapis.com/auth/siteverification.verify_only",
    "https://www.googleapis.com/auth/analytics.edit",
}
ALLOWED_REQUESTS = {  # (метод, имя константы с адресом) для вызовов GoogleApi через self.request
    ("GET", "GSC_SITES"), ("GET", "GA_ACCOUNTS"), ("GET", "GA_STREAMS"),
    ("POST", "GSC_QUERY"), ("POST", "GA_REPORT"),
}
ALLOWED_PUBLIC_METHODS = {"gsc_sites", "ga4_properties", "ga4_streams", "gsc_totals", "ga4_totals"}
FORBIDDEN_METHODS = {"DELETE", "PUT", "PATCH"}
# Запрещено всегда (решение 44): удаление, изменение владельцев и пользователей; сюда же ступень 2 пока не добавлена
FORBIDDEN_NAMES = re.compile(
    r"sites?[._]?(delete|update|insert|add)|sitemaps?[._]?(delete|submit)|web_?resource|user_?links?|access_?bindings?"
    r"|(add|change|update|delete|remove)_?owners?|owners?[._](add|update|delete)|(add|update|delete|remove)_?users?\b|users?[._](add|update|delete)"
    r"|batch_?delete|properties[._]?(create|delete|update)|key_?events?[._]?(create|delete)|data_?streams?[._]?(create|delete)",
    re.IGNORECASE,
)


def _sources():
    for base in SCAN_DIRS:
        for path in sorted(base.rglob("*.py")):
            if "__pycache__" in path.parts or "node_modules" in path.parts:
                continue
            yield path, ast.parse(path.read_text(encoding="utf-8"))


def _docstrings(tree):
    ids = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                ids.add(id(body[0].value))
    return ids


def _code_strings(tree):
    skip = _docstrings(tree)
    return [n for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in skip]


def _is_google_module(path, tree):
    """Модуль ходит к Google или назван по нему: google_*.py и любой с адресом googleapis.com в коде."""
    return path.name.startswith("google") or any("googleapis.com" in n.value for n in _code_strings(tree))


def test_scan_finds_the_google_modules():
    names = {p.name for p, _ in _sources()}
    assert {"google_api.py", "google_oauth.py", "google_routes.py"} <= names  # тест не пустой


def test_every_googleapis_address_in_code_is_whitelisted():
    found = {}
    for path, tree in _sources():
        for node in _code_strings(tree):
            if "googleapis.com" in node.value:
                found.setdefault(node.value, path.name)
    assert found, "адреса Google не найдены: разбор сломан"
    extra = {v: f for v, f in found.items() if v not in ALLOWED_URLS}
    assert not extra, "адрес Google вне белого списка (запись или новый метод требует решения и приемки): %s" % extra


def test_no_write_http_methods_in_google_code():
    """DELETE, PUT, PATCH нигде в модулях, которые ходят к Google или ссылаются на него."""
    bad = []
    for path, tree in _sources():
        if not _is_google_module(path, tree):
            continue
        for node in _code_strings(tree):
            if node.value.upper() in FORBIDDEN_METHODS:
                bad.append((path.name, node.lineno, node.value))
        for node in ast.walk(tree):
            for kw in (node.keywords if isinstance(node, ast.Call) else []):
                # method=method в _http пропускаем: значения приходят из вызовов request, их литералы проверены отдельно
                literal = isinstance(kw.value, ast.Constant) and kw.value.value in {"GET", "POST"}
                if kw.arg == "method" and not (literal or (isinstance(kw.value, ast.Name) and kw.value.id == "method")):
                    bad.append((path.name, node.lineno, "method= не литерал GET или POST"))
        for node in ast.walk(tree):
            is_name = isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
            if is_name and node.attr in {"delete", "put", "patch"} and node.value.id in {"requests", "httpx", "client"}:
                bad.append((path.name, node.lineno, node.attr))
    assert not bad, bad


def test_forbidden_google_operations_are_not_called_anywhere():
    """sites.delete, sitemaps.delete, webResource.update/delete, owners, users: нет ни в именах, ни в строках кода."""
    bad = []
    for path, tree in _sources():
        if not _is_google_module(path, tree):
            continue
        names = [n.id for n in ast.walk(tree) if isinstance(n, ast.Name)]
        names += [n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)]
        names += [n.name for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        names += [n.value for n in _code_strings(tree)]
        bad += [(path.name, s[:80]) for s in names if FORBIDDEN_NAMES.search(s)]
    assert not bad, bad


def test_google_api_requests_are_read_only_and_whitelisted():
    """Разбор google_api.py: каждый вызов request/_get идет по адресу из списка, методы только GET и POST (чтение)."""
    tree = ast.parse(Path(inspect.getsourcefile(ga)).read_text(encoding="utf-8"))
    seen = set()
    local = {}  # url = GSC_QUERY % ...: имя переменной -> константа адреса (в пределах файла, имена не повторяются)
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            value = node.value
            while isinstance(value, ast.BinOp):
                value = value.left
            if isinstance(value, ast.Name) and value.id.isupper():
                local[node.targets[0].id] = value.id
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr == "request":
            assert isinstance(node.args[0], ast.Constant), "метод HTTP должен быть литералом"
            method, url = node.args[0].value, node.args[1]
        elif isinstance(func, ast.Attribute) and func.attr == "_get":
            method, url = "GET", node.args[0]
        else:
            continue
        while isinstance(url, ast.BinOp):  # GA_STREAMS % id, GA_ACCOUNTS + "?" + query
            url = url.left
        assert isinstance(url, ast.Name) or isinstance(url, ast.Attribute), ast.dump(url)
        name = url.id if isinstance(url, ast.Name) else url.attr
        if (method, name) == ("GET", "url"):
            continue  # сам _get передает url параметром; его вызовы проверяются отдельно по аргументу
        seen.add((method, local.get(name, name)))
    assert seen and seen <= ALLOWED_REQUESTS, seen - ALLOWED_REQUESTS


def test_google_api_public_surface_is_the_known_read_set():
    methods = {n for n, v in inspect.getmembers(ga.GoogleApi, inspect.isfunction) if not n.startswith("_")}
    assert methods == ALLOWED_PUBLIC_METHODS, methods ^ ALLOWED_PUBLIC_METHODS


def test_runtime_calls_stay_inside_the_whitelist():
    """Все публичные методы GoogleApi с подставленной сетью: записываем (метод, адрес), сверяем со списком."""
    calls = []

    def fake(method, url, headers, body=None):
        calls.append((method, url))
        if url.startswith(ga.GA_ACCOUNTS):
            return {"accountSummaries": [{"propertySummaries": [{"property": "properties/1"}]}]}
        return {}

    api = ga.GoogleApi(request=fake)
    api.gsc_sites("t")
    api.ga4_properties("t")
    api.ga4_streams("t", "1")
    api.gsc_totals("t", "sc-domain:example.ru", "2026-01-01", "2026-01-07")
    api.ga4_totals("t", "1", "2026-01-01", "2026-01-07")
    assert calls
    allowed = {
        ("GET", ga.GSC_SITES), ("GET", ga.GA_ACCOUNTS), ("GET", ga.GA_STREAMS % "1"),
        ("POST", ga.GSC_QUERY % "sc-domain%3Aexample.ru"), ("POST", ga.GA_REPORT % "1"),
    }
    for method, url in calls:
        base = url.split("?")[0]
        assert (method, base) in allowed, (method, url)
    assert {m for m, _ in calls} == {"GET", "POST"}


def test_whitelist_test_catches_a_violation(tmp_path, monkeypatch):
    """Проверка самого теста: подложенный модуль с DELETE и сайтом-удалением ловится теми же правилами."""
    src = 'import urllib.request\nURL = "https://www.googleapis.com/webmasters/v3/sites/x"\n' \
          'def f():\n    return urllib.request.Request(URL, method="DELETE")\n'
    tree = ast.parse(src)
    strings = [n.value for n in _code_strings(tree)]
    assert any("googleapis.com" in s and s not in ALLOWED_URLS for s in strings)
    assert any(s.upper() in FORBIDDEN_METHODS for s in strings)
    assert FORBIDDEN_NAMES.search("sitemaps.delete") and FORBIDDEN_NAMES.search("webResource.update")
    assert FORBIDDEN_NAMES.search("sites.delete") and FORBIDDEN_NAMES.search("add_owner")
    assert not FORBIDDEN_NAMES.search("gsc_sites") and not FORBIDDEN_NAMES.search("sitemap_hash")


@pytest.mark.parametrize("name", ["gsc_sites", "ga4_properties", "site_url", "valid_site_url", "gsc_totals"])
def test_forbidden_pattern_has_no_false_positives_on_current_names(name):
    assert not FORBIDDEN_NAMES.search(name)
