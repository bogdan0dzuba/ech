"""Белый список вызовов Google (Issue #354, часть A; решение 100).

Правило «для клиентов только чтение»: docs/SEO-INTEGRATIONS.md и проект решения в Issue #332, комментарий 7704259981,
раздел 3. Тест падает, если в коде появился адрес googleapis.com, метод HTTP или имя вызова, которых нет в списке.
Запись добавляется сюда осознанно, одной правкой списка и приемкой: 23.12.2026 добавлены подтверждение и добавление
сайта (Issue #357, выбор Кати), их вызывает только google_site.py; удаление, изменение
владельцев и пользователей не добавляется никогда. Модулем Google считается любой файл, который называется google*,
содержит адрес googleapis.com или импортирует echo_api.google_api или echo_api.google_oauth, а не только файл с
«google» в имени (приемка «сломай» PR 434, F1). Живой Google не вызывается: сеть подменена записью вызовов."""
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
    # URL Inspection: состояние адреса в индексе (POST index:inspect: чтение, решение 1344)
    "https://searchconsole.googleapis.com/v1/urlInspection/index:inspect",
    # Подтверждение сайта клиента и добавление в Search Console (Issue #357, только google_site.py)
    "https://www.googleapis.com/siteVerification/v1/token",
    "https://www.googleapis.com/siteVerification/v1/webResource?verificationMethod=META",
    "https://www.googleapis.com/webmasters/v3/sites/%s",
    # GA4: список ресурсов и потоков (GET), отчет (POST runReport: чтение)
    "https://analyticsadmin.googleapis.com/v1beta/accountSummaries",
    "https://analyticsadmin.googleapis.com/v1beta/properties/%s/dataStreams",
    "https://analyticsdata.googleapis.com/v1beta/properties/%s:runReport",
    # OAuth (обмен кода, обновление, отзыв)
    "https://oauth2.googleapis.com/token",
    "https://oauth2.googleapis.com/revoke",
    # PageSpeed Insights (публичный, без доступа клиента)
    "https://pagespeedonline.googleapis.com/pagespeedonline/v5/runPagespeed?",
    # тот же runPagespeed (GET, чтение публичного замера) из сборщика скорости: имя узла отдельно от пути (#38, 1016)
    "pagespeedonline.googleapis.com",
    # Права OAuth: чтение запрашиваем; webmasters и verify_only только при ECHO_GOOGLE_SITE_ADD=on и по кнопке с этими
    # словами (Issue #357); analytics.edit только назван для флага возможностей, не запрашивается
    "https://www.googleapis.com/auth/webmasters.readonly",
    "https://www.googleapis.com/auth/analytics.readonly",
    "https://www.googleapis.com/auth/webmasters",
    "https://www.googleapis.com/auth/siteverification.verify_only",
    "https://www.googleapis.com/auth/analytics.edit",
}
ALLOWED_REQUESTS = {  # (метод, имя константы с адресом) для вызовов GoogleApi через self.request
    ("GET", "GSC_SITES"), ("GET", "GA_ACCOUNTS"), ("GET", "GA_STREAMS"),
    ("POST", "GSC_QUERY"), ("POST", "GA_REPORT"), ("POST", "GSC_INSPECT"),
}
# Запись: ровно эти три вызова и только из google_site.py (Issue #357)
WRITE_REQUESTS = {("POST", "SV_TOKEN"), ("POST", "SV_VERIFY"), ("PUT", "GSC_ADD")}
WRITE_METHODS = {"gsc_verify_token", "gsc_verify_site", "gsc_add_site"}
WRITE_URLS = {ga.SV_TOKEN, ga.SV_VERIFY}
# check: проверка живости токена (#334, token_health)
# gsc_generative_totals: генеративный поиск, тот же searchAnalytics.query со scope=generativeAi (#605)
# gsc_daily, gsc_generative_daily, ga4_daily: те же чтения с разрезом по дням (догрузка истории, #643)
# gsc_all_pages, gsc_inspect: показы всех страниц и состояние адреса в индексе (проверка страниц, решение 1344)
# gsc_brand_split: то же чтение с разрезом «по названию компании и нет», без поисковых фраз (#2055)
# gsc_site_by_page, gsc_pages: то же чтение по страницам, без поисковых фраз (вклад статей, #604)
ALLOWED_PUBLIC_METHODS = {"gsc_sites", "ga4_properties", "ga4_property", "ga4_streams", "gsc_totals", "gsc_page_totals",
                          "gsc_generative_totals", "ga4_totals", "check", "gsc_daily", "gsc_generative_daily",
                          "ga4_daily", "gsc_site_by_page", "gsc_pages", "gsc_all_pages", "gsc_inspect",
                          "gsc_brand_split"}
FORBIDDEN_METHODS = {"DELETE", "PUT", "PATCH"}
# Запрещено всегда (решение 44): удаление, изменение владельцев и пользователей; сюда же ступень 2 пока не добавлена
# Границы слова: site_address, website_added, sites_added_at не совпадают (приемка «сломай» PR 434, F7)
_B, _E = r"(?<![a-z0-9])", r"(?![a-z0-9])"
FORBIDDEN_NAMES = re.compile(
    _B + r"sites?[._]?(delete|update|insert|add)" + _E
    + "|" + _B + r"sitemaps?[._]?(delete|submit)" + _E
    + r"|web_?resource|user_?links?|access_?bindings?"
    + "|" + _B + r"(add|change|update|delete|remove)_?owners?" + _E
    + "|" + _B + r"owners?[._](add|update|delete)" + _E
    + "|" + _B + r"(add|update|delete|remove)_?users?" + _E
    + "|" + _B + r"users?[._](add|update|delete)" + _E
    + "|" + _B + r"batch_?delete" + _E
    + "|" + _B + r"properties[._]?(create|delete|update)" + _E
    + "|" + _B + r"key_?events?[._]?(create|delete)" + _E
    + "|" + _B + r"data_?streams?[._]?(create|delete)" + _E,
    re.IGNORECASE,
)
# Части адресов записи и подтверждения сайта: ищутся в строках кода ВСЕХ модулей, не только Google (F1)
FORBIDDEN_URL_PARTS = ("/sitemaps", "webResource", "siteVerification")
GOOGLE_MODULES = {"echo_api.google_api", "echo_api.google_oauth"}
NOT_HTTP_RECEIVERS = {"router", "db", "app"}  # @router.put(...) и db.delete(...) это не HTTP-вызовы


def _source_paths():
    for base in SCAN_DIRS:
        for path in sorted(base.rglob("*.py")):
            if "__pycache__" not in path.parts and "node_modules" not in path.parts:
                yield path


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


def _imports_google(tree):
    """Импортирует echo_api.google_api или echo_api.google_oauth (в том числе from echo_api import google_api, as g)."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import) and any(a.name in GOOGLE_MODULES for a in node.names):
            return True
        if isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if base in GOOGLE_MODULES or base.split(".")[-1] in {"google_api", "google_oauth"}:
                return True
            if base in {"echo_api", ""} and any(a.name in {"google_api", "google_oauth"} for a in node.names):
                return True
    return False


def _is_google_module(path, tree, strings=None):
    """Модуль ходит к Google, назван по нему или использует его модули (импорт google_api, google_oauth)."""
    if path.name.startswith("google") or _imports_google(tree):
        return True
    if strings is None:
        strings = _code_strings(tree)
    return any("googleapis.com" in n.value for n in strings)


def _source_facts(path, source):
    """Разбираем текущие байты один раз, наружу передаем только неизменяемые значения."""
    tree = ast.parse(source.decode("utf-8"), filename=str(path))
    strings = _code_strings(tree)
    google = _is_google_module(path, tree, strings)
    http_bad = []
    names_bad = []
    if google:
        http_bad.extend((path.name, n.lineno, n.value) for n in strings
                        if n.value.upper() in FORBIDDEN_METHODS)
        nodes = tuple(ast.walk(tree))
        for node in nodes:
            if isinstance(node, ast.Call):
                for kw in node.keywords:
                    # method=method в _http пропускаем: значения приходят из вызовов request,
                    # их литералы проверены отдельно
                    literal = isinstance(kw.value, ast.Constant) and kw.value.value in {"GET", "POST"}
                    variable = isinstance(kw.value, ast.Name) and kw.value.id == "method"
                    if kw.arg == "method" and not (literal or variable):
                        http_bad.append((path.name, node.lineno, "method= не литерал GET или POST"))
        for node in nodes:
            if isinstance(node, ast.Attribute) and node.attr in {"delete", "put", "patch"}:
                receiver = node.value.id if isinstance(node.value, ast.Name) else ""
                if receiver not in NOT_HTTP_RECEIVERS:  # s = requests.Session(); s.put(...) тоже сюда (F2)
                    http_bad.append((path.name, node.lineno, node.attr))
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names = [a.name for a in node.names] + [getattr(node, "module", None) or ""]
                if any(n.split(".")[0] in {"requests", "httpx"} for n in names):
                    http_bad.append((path.name, node.lineno, "import requests/httpx в модуле Google"))
        names = [n.id for n in nodes if isinstance(n, ast.Name)]
        names += [n.attr for n in nodes if isinstance(n, ast.Attribute)]
        names += [n.name for n in nodes if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        names += [n.value for n in strings]
        names_bad.extend((path.name, name[:80]) for name in names if FORBIDDEN_NAMES.search(name))
    return (tuple((n.lineno, n.value) for n in strings), tuple(http_bad), tuple(names_bad))


def _current_facts(snapshot):
    previous = {path: (data, facts) for path, data, facts in snapshot}
    result = []
    for path in _source_paths():
        data = path.read_bytes()
        old = previous.get(path)
        facts = old[1] if old is not None and old[0] == data else _source_facts(path, data)
        result.append((path, facts))
    return tuple(result)


@pytest.fixture(scope="module")
def source_facts():
    """Снимок содержит только неизменяемые значения. Каждый вызов сверяет пути и байты с диском."""
    snapshot = tuple((path, data, _source_facts(path, data))
                     for path in _source_paths() for data in (path.read_bytes(),))
    return lambda: _current_facts(snapshot)


def test_source_facts_observe_changed_added_and_removed_files(tmp_path, monkeypatch):
    monkeypatch.setitem(globals(), "SCAN_DIRS", (tmp_path,))
    path = tmp_path / "google_example.py"
    path.write_text("method = 'GET'\n", encoding="utf-8")
    data = path.read_bytes()
    snapshot = ((path, data, _source_facts(path, data)),)
    path.write_text("method = 'PUT'\n", encoding="utf-8")
    current = _current_facts(snapshot)
    assert (path.name, 1, "PUT") in current[0][1][1]
    added = tmp_path / "other.py"
    added.write_text("url = 'https://googleapis.com/evil'\n", encoding="utf-8")
    assert {p for p, _ in _current_facts(snapshot)} == {path, added}
    path.unlink()
    assert {p for p, _ in _current_facts(snapshot)} == {added}


def test_requested_scope_sets_hold_only_read_scopes():
    """Права записи названы в google_oauth только для флагов: в SCOPES и SERVICES им места нет без правки теста."""
    from echo_api import google_oauth as g
    read_only = {"https://www.googleapis.com/auth/webmasters.readonly",
                 "https://www.googleapis.com/auth/analytics.readonly"}
    assert set(g.SCOPES) == read_only and set(g.SERVICES.values()) == read_only


def test_scan_finds_the_google_modules(source_facts):
    names = {path.name for path, _ in source_facts()}
    assert {"google_api.py", "google_oauth.py", "google_routes.py"} <= names  # тест не пустой


def test_every_googleapis_address_in_code_is_whitelisted(source_facts):
    found = {}
    for path, (strings, _, _) in source_facts():
        for _, value in strings:
            if "googleapis.com" in value:
                found.setdefault(value, path.name)
    assert found, "адреса Google не найдены: разбор сломан"
    extra = {v: f for v, f in found.items() if v not in ALLOWED_URLS}
    assert not extra, "адрес Google вне белого списка (запись или новый метод требует решения и приемки): %s" % extra


def test_no_write_http_methods_in_google_code(source_facts):
    """DELETE, PUT, PATCH нигде в модулях, которые ходят к Google или ссылаются на него. Один PUT: добавить сайт."""
    bad = [item for _, (_, http_bad, _) in source_facts() for item in http_bad]
    assert [(name, value) for name, _, value in bad] == [("google_api.py", "PUT")], bad


def test_no_write_url_parts_in_any_module(source_facts):
    """/sitemaps, webResource, siteVerification в строках кода любого модуля: адреса записи и подтверждения (F1)."""
    bad = [(path.name, lineno, part) for path, (strings, _, _) in source_facts()
           for lineno, value in strings for part in FORBIDDEN_URL_PARTS if part in value
           and not (path.name == "google_api.py" and value in WRITE_URLS)]
    assert not bad, bad


def test_only_google_site_writes_to_google():
    """Запись в Google вызывает один модуль: выключатель, согласие и проверки перед записью в нем."""
    found = {}
    for path in _source_paths():
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Attribute) and node.attr in WRITE_METHODS:
                found.setdefault(path.name, []).append(node.attr)
            elif isinstance(node, ast.Constant) and node.value in WRITE_METHODS:  # getattr(api, "gsc_add_site")
                found.setdefault(path.name, []).append(node.value)
    assert set(found) == {"google_site.py"} and set(found["google_site.py"]) == WRITE_METHODS, found


def test_forbidden_google_operations_are_not_called_anywhere(source_facts):
    """sites.delete, sitemaps.delete, webResource.update/delete, owners, users: нет ни в именах, ни в строках кода."""
    bad = [item for _, (_, _, names_bad) in source_facts() for item in names_bad
           if item not in {("google_api.py", url[:80]) for url in WRITE_URLS}
           and item[1] not in {"google_site_add", "ECHO_GOOGLE_SITE_ADD"}]  # поле /api/me и выключатель, не вызов
    assert not bad, bad


def test_google_api_requests_are_read_only_and_whitelisted():
    """Разбор google_api.py: каждый вызов request/_get идет по адресу из списка, методы GET и POST (чтение); запись
    только из WRITE_REQUESTS."""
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
        elif isinstance(func, ast.Attribute) and func.attr in ("_get", "_pages"):
            method, url = "GET", node.args[0]
        else:
            continue
        while isinstance(url, ast.BinOp):  # GA_STREAMS % id, GA_ACCOUNTS + "?" + query
            url = url.left
        assert isinstance(url, ast.Name) or isinstance(url, ast.Attribute), ast.dump(url)
        name = url.id if isinstance(url, ast.Name) else url.attr
        if (method, name) == ("GET", "url"):
            continue  # сами _get и _pages передают url параметром; их вызовы проверяются отдельно по аргументу
        seen.add((method, local.get(name, name)))
    assert seen and seen <= ALLOWED_REQUESTS | WRITE_REQUESTS, seen - ALLOWED_REQUESTS
    assert WRITE_REQUESTS <= seen


def test_google_api_public_surface_is_the_known_read_set():
    methods = {n for n, v in inspect.getmembers(ga.GoogleApi, inspect.isfunction) if not n.startswith("_")}
    assert methods == ALLOWED_PUBLIC_METHODS | WRITE_METHODS, methods ^ ALLOWED_PUBLIC_METHODS


def test_runtime_calls_stay_inside_the_whitelist():
    """Все публичные методы GoogleApi с подставленной сетью: записываем (метод, адрес), сверяем со списком."""
    calls = []

    def fake(method, url, headers, body=None):
        calls.append((method, url))
        if url.startswith(ga.GA_ACCOUNTS):
            return {"accountSummaries": [{"propertySummaries": [{"property": "properties/1"}]}]}
        if url == ga.GSC_INSPECT:
            return {"inspectionResult": {"indexStatusResult": {"coverageState": "Submitted and indexed"}}}
        return {}

    api = ga.GoogleApi(request=fake)
    api.gsc_sites("t")
    api.ga4_properties("t")
    api.ga4_streams("t", "1")
    api.ga4_property("t", "1")  # точечное чтение ресурса GA4 (#494): тот же GET потоков
    api.gsc_totals("t", "sc-domain:example.ru", "2026-01-01", "2026-01-07")
    api.gsc_page_totals("t", "sc-domain:example.ru", "https://example.ru/a/", "2026-01-01", "2026-01-07")
    api.gsc_generative_totals("t", "sc-domain:example.ru", "2026-01-01", "2026-01-07")  # scope=generativeAi (#605)
    api.gsc_brand_split("t", "sc-domain:example.ru", "2026-01-01", "2026-01-07")  # brandedClassification (#2055)
    api.ga4_totals("t", "1", "2026-01-01", "2026-01-07")
    api.gsc_daily("t", "sc-domain:example.ru", "2026-01-01", "2026-01-07")  # разрез по дням (#643)
    api.gsc_generative_daily("t", "sc-domain:example.ru", "2026-01-01", "2026-01-07")
    api.ga4_daily("t", "1", "2026-01-01", "2026-01-07")
    api.gsc_all_pages("t", "sc-domain:example.ru", "2026-01-01", "2026-01-07")  # все страницы (1344)
    api.gsc_inspect("t", "sc-domain:example.ru", "https://example.ru/a/")
    api.check("t", " ".join((ga.go.GSC_SCOPE, ga.go.GA4_SCOPE)))  # живость токена (#334): те же GET чтения
    assert calls
    allowed = {
        ("GET", ga.GSC_SITES), ("GET", ga.GA_ACCOUNTS), ("GET", ga.GA_STREAMS % "1"),
        ("POST", ga.GSC_QUERY % "sc-domain%3Aexample.ru"), ("POST", ga.GA_REPORT % "1"),
        ("POST", ga.GSC_INSPECT),
    }
    for method, url in calls:
        base = url.split("?")[0]
        assert (method, base) in allowed, (method, url)
    assert {m for m, _ in calls} == {"GET", "POST"}


def test_write_calls_are_exactly_these():
    calls = []

    def fake(method, url, headers, body=None):
        calls.append((method, url, body))
        return {"token": '<meta name="google-site-verification" content="abcdefghijklmnop_-=" />'}

    api, site = ga.GoogleApi(request=fake), {"type": "SITE", "identifier": "https://example.ru/"}
    assert api.gsc_verify_token("t", "https://example.ru/") == "abcdefghijklmnop_-="
    assert api.gsc_verify_site("t", "https://example.ru/") is True
    api.gsc_add_site("t", "https://example.ru/")
    assert calls == [
        ("POST", "https://www.googleapis.com/siteVerification/v1/token",
         {"verificationMethod": "META", "site": site}),
        ("POST", "https://www.googleapis.com/siteVerification/v1/webResource?verificationMethod=META", {"site": site}),
        ("PUT", "https://www.googleapis.com/webmasters/v3/sites/https%3A%2F%2Fexample.ru%2F", None)]


@pytest.mark.parametrize("got", [None, "", "<script>alert(1)</script>", '<meta content="a\"><script>">', "a" * 101,
                                 '<meta name="google-site-verification" content="short" />', {"x": 1}])
def test_odd_verification_code_never_reaches_a_site(got):
    api = ga.GoogleApi(request=lambda *a, **k: {"token": got})
    with pytest.raises(ga.ApiError) as e:
        api.gsc_verify_token("t", "https://example.ru/")
    assert e.value.code == "unavailable"


@pytest.mark.parametrize("status, outcome", [(400, False), (403, "raises"), (500, "raises")])
def test_verify_site_tells_missing_tag_from_failure(status, outcome):
    def fail(*a, **k):
        raise ga.ApiError("unavailable", status=status)

    api = ga.GoogleApi(request=fail)
    if outcome is False:
        assert api.gsc_verify_site("t", "https://example.ru/") is False
    else:
        with pytest.raises(ga.ApiError):
            api.gsc_verify_site("t", "https://example.ru/")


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
    for ok in ("site_address", "website_added", "sites_added_at", "site_updated_at", "user_added_at"):
        assert not FORBIDDEN_NAMES.search(ok), ok  # F7: ложные срабатывания


def test_whitelist_catches_module_with_other_name_importing_google():
    """F1: модуль metrics_sync.py (без «google» в имени) строит PUT и DELETE из констант google_api: ловится."""
    src = (
        "import urllib.request\n"
        "from echo_api import google_api as ga\n"
        "def push(site, feed):\n"
        "    url = ga.GSC_SITES + '/' + site + '/sitemaps/' + feed\n"
        "    urllib.request.Request(url, method='PUT')\n"
        "    s = make_session()\n"
        "    s.delete(url)\n"
        "    urllib.request.Request(url, method=m)\n"
        "import httpx\n"
        "def delete_owner(): pass\n"
        "operation = 'sites.delete'\n"
    )
    tree = ast.parse(src)
    path = Path("metrics_sync.py")
    assert _is_google_module(path, tree)  # импорт google_api делает модуль Google
    _, http_bad, names_bad = _source_facts(path, src.encode("utf-8"))
    assert (path.name, 5, "PUT") in http_bad
    assert (path.name, 7, "delete") in http_bad
    assert (path.name, 8, "method= не литерал GET или POST") in http_bad
    assert (path.name, 9, "import requests/httpx в модуле Google") in http_bad
    assert (path.name, "delete_owner") in names_bad
    assert (path.name, "sites.delete") in names_bad
    assert any(any(p in n.value for p in FORBIDDEN_URL_PARTS) for n in _code_strings(tree))
    assert any(n.value.upper() in FORBIDDEN_METHODS for n in _code_strings(tree))
    other = ast.parse("from echo_api.google_oauth import offered\nimport requests\n")
    assert _is_google_module(Path("x.py"), other)
    assert not _is_google_module(Path("x.py"), ast.parse("import os\n"))


@pytest.mark.parametrize("name", ["gsc_sites", "ga4_properties", "site_url", "valid_site_url", "gsc_totals"])
def test_forbidden_pattern_has_no_false_positives_on_current_names(name):
    assert not FORBIDDEN_NAMES.search(name)
