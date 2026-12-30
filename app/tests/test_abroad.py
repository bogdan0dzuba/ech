"""Куда сервер ходит и что при этом защищает личные данные клиентов (Катя 29.12.2026: «чтобы за границу ничего не
уходило»). Новый зарубежный адрес или новый файл, который к нему ходит, роняет тест, пока рядом не написано, как из
текста убраны люди и контакты: метки echo_api/labels.py, числа вместо текста или только открытые страницы.
"""
import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "echo_api"
OURS = {"api.echo-ai.tech", "app.echo-ai.tech", "b.echo-ai.tech", "echo-ai.tech", "www.echo-ai.tech"}
RUSSIA = {"business.tbank.ru", "postbox.cloud.yandex.net", "api-metrika.yandex.net", "api.webmaster.yandex.net",
          "api.vk.com", "login.yandex.ru", "oauth.yandex.ru",
          "foundation-models.api.cloud.ru", "searchapi.api.cloud.yandex.net", "yandex.com"}
# адрес стоит в ссылке, подсказке или коде страницы, или оттуда только читаем список роботов: данных туда не шлем
LINKS = {"beget.com", "claude.com", "developers.cloudflare.com", "developers.google.com", "docs.selectel.ru",
         "duckduckgo.com", "dzen.ru", "github.com", "help.reg.ru", "index.commoncrawl.org", "mc.yandex.ru",
         "mistral.ai", "openai.com", "schema.org", "search.developer.apple.com",
         "search.google.com", "t.me", "threads.com",
         "timeweb.com", "vk.com", "vk.ru", "www.bing.com", "www.perplexity.com", "www.threads.com", "www.yandex.ru",
         "accounts.google.com", "api.w.org", "letsencrypt.org", "threads.net", "www.threads.net"}
ABROAD = {
    ("api.telegram.org", "notify/bot.py"): "адрес сайта вместо имени клиента, имена в приходах скрыты (bank_income)",
    ("api.telegram.org", "telegram_publisher.py"): "пост, который видят все; служебные сообщения собирает notify",
    ("api.github.com", "github_app.py"): "доступ к репозиторию сайта, текстов анкеты нет",
    ("api.github.com", "publishing/github_repo.py"): "страницы сайта клиента, они и так открыты всем",
    ("token.actions.githubusercontent.com", "github_oidc.py"): "только читаем ключи подписи",
    ("graph.threads.net", "publishing/threads_channel.py"): "пост, который видят все",
    ("graph.threads.net", "threads_api.py"): "вход клиента в его аккаунт Threads",
    ("pagespeedonline.googleapis.com", "pagespeed_collect.py"): "шлем адрес страницы",
    ("analyticsadmin.googleapis.com", "google_api.py"): "читаем числа счетчика клиента",
    ("analyticsdata.googleapis.com", "google_api.py"): "читаем числа счетчика клиента",
    ("searchconsole.googleapis.com", "google_api.py"): "читаем числа поиска, шлем адрес страницы",
    ("www.googleapis.com", "google_api.py"): "читаем числа поиска, шлем адрес сайта",
    ("www.googleapis.com", "google_oauth.py"): "вход клиента в его аккаунт Google",
    ("oauth2.googleapis.com", "google_oauth.py"): "вход клиента в его аккаунт Google",
    # прототип, ни к чему не подключен (Issue #2073); где стоят серверы Тильды, не проверено, поэтому считаем заграницей
    ("tilda.cc", "publishing/tilda_mcp.py"): "статья, которую видят все на сайте клиента, и ключ этого сайта",
    ("tilda.kz", "publishing/tilda_mcp.py"): "статья, которую видят все на сайте клиента, и ключ этого сайта",
    ("routerai.ru", "ai_gateway.py"): "текст с метками (publishing/rewrite.py, publishing/pictures.py)",
    ("routerai.ru", "ai_probe_live.py"): "вопрос с именем человека зарубежной модели не отдаем (ai_probe_runner)",
}
# кто собирает тексты клиента для зарубежной нейросети или GitHub: модуль обязан прятать людей метками
WITH_LABELS = ("brief.py", "generation_input.py", "niche_reach.py", "page_improve.py", "ai_probe_runner.py",
               "bank_income.py", "publishing/attention.py", "publishing/rewrite.py", "publishing/pictures.py")
PHRASES = "phrases_export.py"  # общие фразы из поиска: фраза с человеком не уходит совсем (query_mask, решение 1853)
# кто зовет платную нейросеть; articles_routes передает ее в rewrite и pictures, сам текста не шлет, admin_routes
# и ai_launch спрашивают у каталога цену картинки
GATEWAY = {"ai_launch.py", "publishing/rewrite.py", "publishing/pictures.py", "articles_routes.py", "admin_routes.py"}


_ADDRESS = re.compile(r"https://([a-z0-9.-]+\.[a-z]{2,})")
_HOST = re.compile(r"(?:[a-z0-9-]+\.)+(?:com|net|org|ai|io|tech|ru|me|dev|app)")
_NETWORK = {"http", "http.client", "httpx", "requests", "smtplib", "socket", "ssl", "urllib.request"}


def _trees():
    for path in sorted(ROOT.rglob("*.py")):
        yield str(path.relative_to(ROOT)), ast.parse(path.read_text(encoding="utf-8"))


def _hosts(tree) -> set[str]:
    """Адреса в строках кода, без пояснений модулей и функций. Имя узла без https:// считаем там, где модуль сам
    открывает соединение."""
    network = any(a.name in _NETWORK for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names) or any(
        n.module in _NETWORK for n in ast.walk(tree) if isinstance(n, ast.ImportFrom))
    docs = {id(n.body[0].value) for n in ast.walk(tree)
            if isinstance(n, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef)
            and n.body and isinstance(n.body[0], ast.Expr)}
    return {host for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs
            for host in _ADDRESS.findall(n.value) + [n.value] * bool(network and _HOST.fullmatch(n.value))}


def test_every_foreign_address_says_how_people_are_hidden():
    seen = {(host, name) for name, tree in _trees() for host in _hosts(tree)}
    new = {x for x in seen if x[0] not in OURS | RUSSIA | LINKS} - set(ABROAD)
    assert not new, "новый адрес: Россия, ссылка или заграница? Для заграницы напишите в ABROAD, чем скрыты люди"
    assert set(ABROAD) <= seen, "адреса больше нет: уберите строку"
    assert {h for h, _ in seen} >= RUSSIA | LINKS, "адреса больше нет: уберите из списка"


def _imports(tree) -> set[str]:
    return {a.name.rpartition(".")[2] for n in ast.walk(tree) if isinstance(n, ast.Import | ast.ImportFrom)
            for a in n.names}


def test_texts_of_clients_for_abroad_use_labels():
    trees = dict(_trees())
    assert [name for name in WITH_LABELS if "labels" not in _imports(trees[name])] == []
    assert "query_mask" in _imports(trees[PHRASES])
    callers = {name for name, tree in trees.items() if "ai_gateway" in _imports(tree)}
    assert callers == GATEWAY, "новый вызов нейросети: спрячьте людей метками labels.py и впишите модуль в оба списка"
