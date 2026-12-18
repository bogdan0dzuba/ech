"""Тестовый сайт с известными ошибками для проверок аудита и плана оптимизации (Issue #970, решение 982).

Идея из тестов OpenSEO (tests/badseo, MIT, every-app/open-seo, коммит 90ec204): у каждой страницы заранее записано, какие
находки она должна дать, и проверка сверяет весь набор. Здесь без сети: сайт это словарь адрес -> ответ, обход идет через
настоящий audit_crawl с подставным fetch. Новая проверка добавляется страницей сюда и строкой в EXPECTED.
"""
from echo_api.site_probe import ProbeError, Response

HOST = "https://bad.example"
HOME = HOST + "/"
BODY = " ".join("слово%d" % i for i in range(130))  # 130 разных слов: страница не «мало текста»


def page(title, h1="Заголовок", desc=None, body=None, links=(), head="", extra="", lang="ru", headings=None):
    """Страница сайта. У каждой свой title, описание и текст, если тест не просит иного."""
    desc = desc if desc is not None else "Описание страницы про %s: что на ней, для кого и что делать дальше" % title
    body = body if body is not None else "%s %s" % (BODY, title)
    head_text = "<title>%s</title><meta name=viewport content='width=device-width'>%s%s" % (
        title, "<meta name=description content='%s'>" % desc if desc else "", head)
    parts = headings if headings is not None else ["<h1>%s</h1><h2>Раздел</h2>" % h1 if h1 else "<h2>Раздел</h2>"]
    return "<html lang=%s><head>%s</head><body>%s<p>%s</p>%s%s</body></html>" % (
        lang, head_text, "".join(parts), body, "".join("<a href='%s'>ссылка %s</a>" % (u, u) for u in links), extra)


SHELL = ("<html lang=ru><head><title>Приложение</title></head><body><div id=root></div>"
         "<script src='/app.js'></script></body></html>")
WALL = "<html><head><title>Just a moment...</title></head><body>Проверка браузера</body></html>"

# адрес -> (код, тело, заголовки) или ("redirect", адрес) или исключение
PAGES = {
    HOST + "/robots.txt": (200, "User-agent: *\nDisallow: /cart\n", [("content-type", "text/plain")]),
    HOME: (200, page("Главная магазина", links=["/skip", "/decor", "/dup1", "/dup2", "/dup-noindex", "/dup-canon", "/conflict",
                                              "/nolinks", "/shell", "/loop-a", "/wall", "/fine"],
                     head="<link rel=canonical href='%s'>" % HOME), []),
    # пропуск уровня заголовков: h1 -> h3
    HOST + "/skip": (200, page("Страница с пропуском", links=["/"], headings=["<h1>Один</h1><h3>Сразу третий</h3>"]), []),
    # картинки: alt="" декоративная картинка допустима, картинка без alt нет
    HOST + "/decor": (200, page("Страница с картинками", links=["/"], extra="<img src=a.png alt=''><img src=b.png>"), []),
    HOST + "/fine": (200, page("Хорошая страница", links=["/"], extra="<img src=a.png alt=''><img src=b.png alt='Диван'>"), []),
    # дубли: одинаковое описание и текст
    HOST + "/dup1": (200, page("Диваны", links=["/"], desc="Одно и то же описание двух страниц магазина", body=BODY), []),
    HOST + "/dup2": (200, page("Кровати", links=["/"], desc="Одно и то же описание двух страниц магазина", body=BODY), []),
    # те же текст и описание, но страница закрыта от индексации или указывает основной адрес: в дубли не входит
    HOST + "/dup-noindex": (200, page("Матрасы", links=["/"], desc="Одно и то же описание двух страниц магазина", body=BODY,
                                      head="<meta name=robots content=noindex>"), []),
    HOST + "/dup-canon": (200, page("Шкафы", links=["/"], desc="Одно и то же описание двух страниц магазина", body=BODY,
                                    head="<link rel=canonical href='/dup1'>"), []),
    # canonical в коде и в заголовке Link разные
    HOST + "/conflict": (200, page("Спор о каноническом адресе", links=["/"], head="<link rel=canonical href='/conflict'>"),
                         [("link", '<%s/other>; rel="canonical"' % HOST)]),
    # страница без ссылок на другие страницы сайта
    HOST + "/nolinks": (200, page("Тупик", links=[]), []),
    # оболочка приложения: текст создает скрипт
    HOST + "/shell": (200, SHELL, []),
    # цикл переадресаций
    HOST + "/loop-a": ("redirect", HOST + "/loop-b"),
    HOST + "/loop-b": ("redirect", HOST + "/loop-a"),
    # защита сайта: страница-заглушка с кодом 200
    HOST + "/wall": (200, WALL, []),
}

# что находит план на этом сайте: вид проверки -> адреса (пути). Список полный: лишнего быть не должно.
EXPECTED = {
    "heading_skip": {"/skip"},
    "images_alt": {"/decor"},
    "dup_description": {"/dup1", "/dup2"},
    "dup_content": {"/dup1", "/dup2"},
    "canonical_conflict": {"/conflict"},
    "no_outgoing_links": {"/nolinks"},
    "js_shell": {"/shell"},
    "redirect_loop": {"/loop-a"},
    "pages_blocked": {"/wall"},
}


class BadSite:
    """Поддельный сайт: считает запросы, переадресует до трех переходов, на цикле отдает ошибку с цепочкой, как Fetcher."""

    def __init__(self, pages=None):
        self.pages = dict(PAGES if pages is None else pages)
        self.calls = []

    def __call__(self, url, limit):
        self.calls.append(url)
        chain, current, seen = [], url, [url]
        for _hop in range(4):
            item = self.pages.get(current)
            if isinstance(item, Exception):
                raise item
            if item is None:
                item = (404, "not found", [])
            if item[0] == "redirect":
                chain.append((301, current))
                current = item[1]
                seen.append(current)
                continue
            status, body = item[0], item[1]
            headers = list(item[2]) if len(item) > 2 else []
            if not any(k == "content-type" for k, _v in headers):
                headers.insert(0, ("content-type", "text/html"))
            return Response(current, status, headers, body.encode(), bool(item[3]) if len(item) > 3 else False, chain, 100)
        error = ProbeError("too_many_redirects", "много переадресаций")
        error.chain = seen
        raise error


def probe(**over):
    result = {"status": "ok", "url": HOST, "final_url": HOME, "checked_at": "2026-12-18T10:00:00Z",
              "response": {"status": 200, "redirects": [], "elapsed_ms": 300},
              "https": {"status": "ok", "final_https": True, "http_redirects_to_https": True},
              "robots": {"status": "ok", "exists": True, "blocks_all": False, "blocks_yandex": False},
              "sitemap": {"status": "ok", "exists": False}, "noindex": {"status": "ok", "noindex": False},
              "metrika": {"status": "not_found_in_html"}, "engine": {"value": "wordpress"}}
    result.update(over)
    return result
