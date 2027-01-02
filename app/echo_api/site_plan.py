"""План оптимизации сайта клиента: что исправить, где, почему, насколько срочно и кто может (Issue #364, решение 96).

Чистые функции: сети и базы здесь нет. Вход: результат пробы сайта (site_probe), результат обхода страниц в режиме
detail (audit_crawl), необязательно ответ «Здоровья сайта» (числа Вебмастера и PageSpeed). Проверки сайта и страниц
берутся из бесплатного аудита (audit_checks, audit_pages) без копирования; здесь добавлены проверки, которым нужны
связи между страницами: канонические адреса, переадресации, карта сайта против найденных страниц, битые ссылки,
страницы без входящих ссылок, глубина, язык страницы, разметка JSON-LD, дубли адресов (www, слеш).

Правила честности (AGENTS.md, CLAUDE.md):
- сайт только читается, ничего на нем не меняется; у каждого пункта источник и дата;
- нет данных = «нет данных» (статус no_data с причиной), не «в порядке» и не «ошибка»: проверка, которой не хватило
  страниц, обхода или карты сайта, так и пишется; частичный обход не выдается за полный (страницы без входящих ссылок
  и глубина считаются только по законченному обходу);
- пункт плана это то, что нашла проверка, а не прогноз: позиции, трафик и попадание в ответы нейросетей не обещаются;
- «кто исправит»: клиент вручную, разработчик клиента или хостинг; признак адаптера движка (#365) показывает, подходит ли
  такая правка под безопасную правку (#365, решение 109). Сборка плана ничего не включает: available здесь всегда False,
  а «включена» кабинет показывает при чтении (site_edit.overlay_plan), когда клиент разрешил правку и доступ действует.
"""
import re
import urllib.parse
from collections import deque
from datetime import UTC, datetime

from echo_api import audit_checks, audit_crawl, audit_pages, site_plan_changes

VERSION = 1
MAX_WHERE = 20  # адресов в одном пункте (остальные считаются числом)
DEEP_CLICKS = 3  # глубже этого числа переходов от главной страница считается далекой
# из реестра бесплатного аудита: группа site и закрыт ли сайт роботам, которые ищут ответы для людей (Issue #2064)
SITE_CHECKS = ("robots", "https", "sitemap", "noindex", "response", "speed", "geo_ai_bots")
# у проверки название утверждает, что все в порядке: в списке «Что исправить» оно говорило бы обратное
PROBLEM_TITLES = {"geo_ai_bots": "Сайт закрыт от нейросетей (robots.txt)", "noindex": "Главная закрыта от индексации (noindex)",
                  "robots": "Сайт закрыт от поисковых роботов (robots.txt)", "response": "Как отвечает главная страница"}
NO_ROBOTS_TITLE = "Нет файла robots.txt"  # другая беда той же проверки: сайт при этом не закрыт
NOTE = ("План составлен по тому, что робот Echo AI увидел на сайте за один обход с нашего сервера. Сайт только читается, "
        "ничего на нем не меняется. План не обещает ни позиций, ни трафика, ни попадания в ответы нейросетей.")
ADAPTER_NOTE = ("Безопасная правка через адаптер движка (Issue #365) еще не включена: включить ее можно в разделе «Безопасная правка». "
                "Она меняет только заголовок и краткое описание материалов, опубликованных нами, и только по вашему разрешению; "
                "страницы, меню и тему сайта исправляете вы или разработчик сайта.")

PRIORITY = {"error": "high", "warning": "medium", "info": "low"}
PRIORITY_RANK = {"high": 0, "medium": 1, "low": 2}
GROUPS = {"indexing": "Индексация", "metadata": "Заголовки и описания", "structured_data": "Разметка для поиска",
          "links": "Внутренние ссылки", "speed": "Скорость", "duplicates": "Дубли адресов", "data": "Данные источников"}

# кто может исправить: клиент вручную в админке сайта, разработчик клиента (шаблон, сервер), хостинг (сертификат, сервер)
FIX_BY = {
    "robots": ("client", "developer"), "geo_ai_bots": ("client", "developer"), "https": ("developer", "hosting"), "sitemap": ("client", "developer"),
    "noindex": ("client", "developer"), "response": ("developer", "hosting"), "speed": ("developer", "hosting"),
    "page_noindex": ("client", "developer"), "title_missing": ("client",), "title_length": ("client",),
    "title_duplicate": ("client",), "description_missing": ("client",), "description_length": ("client",),
    "h1_missing": ("client", "developer"), "h1_multiple": ("developer",), "canonical_missing": ("developer",),
    "images_alt": ("client",), "viewport_missing": ("developer",), "page_slow": ("developer", "hosting"),
    "thin_content": ("client",), "canonical_broken": ("developer",), "canonical_other": ("developer",),
    "redirect_chain": ("developer",), "internal_redirects": ("client", "developer"), "sitemap_errors": ("client", "developer"),
    "sitemap_noindex": ("client", "developer"), "sitemap_redirects": ("developer",), "not_in_sitemap": ("client", "developer"),
    "broken_links": ("client",), "orphans": ("client",), "deep_pages": ("client", "developer"), "lang_missing": ("developer",),
    "jsonld_invalid": ("developer",), "structured_org": ("developer", "client"), "dup_host": ("developer", "hosting"),
    "dup_slash": ("developer", "hosting"), "speed_pagespeed": ("developer", "hosting"), "indexing_lag": ("client",),
    "heading_skip": ("client", "developer"), "canonical_conflict": ("developer",), "redirect_loop": ("developer", "hosting"),
    "no_outgoing_links": ("client", "developer"), "dup_description": ("client",), "dup_content": ("client", "developer"),
    "js_shell": ("developer",), "pages_blocked": ("developer", "hosting"), "article_no_inbound": ("client", "developer"),
}
# какие пункты закрывает безопасная правка (WordPress, только записи, опубликованные нами, решения 76 и 109, #365):
# заголовок и краткое описание записи. Разметка в теле записи (jsonld_invalid) в первую версию не вошла: тело записи правит
# отдельная задача после проверки на живом WordPress (kses). Главная и страницы клиента адаптером не правятся (нужны права
# выше роли «Автор»), поэтому structured_org сюда не входит. Список совпадает с site_edit.EDIT_ITEMS (тест это держит)
ADAPTER_FITS = frozenset(("title_missing", "title_length", "title_duplicate", "description_missing", "description_length"))
# зачем это исправлять (простыми словами, без обещаний результата)
WHY = {
    "page_noindex": "Страница закрыта от индексации: поисковик ее не покажет. Если закрыли намеренно, пункт можно оставить.",
    "title_missing": "Заголовок (title) это главная строка в выдаче и на вкладке браузера. Без него поисковик выбирает текст сам.",
    "title_length": "Слишком длинный заголовок обрезается в выдаче, слишком короткий почти ничего не говорит о странице.",
    "title_duplicate": "Одинаковые заголовки у разных страниц мешают поиску отличить их друг от друга и людям выбрать нужную.",
    "description_missing": "Описание (meta description) часто становится текстом под заголовком в выдаче. Без него текст подбирается автоматически.",
    "description_length": "Слишком короткое описание ничего не объясняет, слишком длинное обрезается в выдаче.",
    "h1_missing": "Заголовок первого уровня (h1) говорит людям и роботам, о чем страница.",
    "h1_multiple": "Несколько заголовков h1 размывают тему страницы.",
    "canonical_missing": "Канонический адрес (canonical) сообщает поиску основной адрес страницы, когда у нее есть копии с параметрами.",
    "images_alt": "Описание картинки (alt) читают поисковые роботы и программы для слабовидящих.",
    "viewport_missing": "Без настройки для телефонов (метатег viewport) страница на телефоне показывается как уменьшенная версия для компьютера.",
    "page_slow": "Медленные страницы раздражают посетителей. Это один запрос с нашего сервера, а не замер для посетителей.",
    "thin_content": "Страницы с очень малым текстом дают поиску мало оснований показывать их. Для служебных страниц это нормально.",
    "canonical_broken": "Канонический адрес ведет на недоступную или закрытую от индексации страницу: поиск может не показать ни ее, ни эту.",
    "canonical_other": "Страница сообщает, что основной считается другой адрес. Если это сделано не намеренно, страница может выпасть из поиска.",
    "redirect_chain": "Каждая переадресация это лишний запрос для людей и роботов, длинная цепочка замедляет открытие страницы.",
    "internal_redirects": "Ссылки на сайте ведут на адреса, которые переадресуют на другие: роботам и людям приходится делать лишний переход.",
    "sitemap_errors": "Карта сайта должна содержать только рабочие страницы: адрес с ошибкой подрывает доверие робота к карте.",
    "sitemap_noindex": "Карта сайта предлагает роботу страницу, а сама страница запрещает индексацию: сигналы противоречат друг другу.",
    "sitemap_redirects": "В карте сайта должны стоять конечные адреса, а не адреса с переадресацией.",
    "not_in_sitemap": "Робот нашел эти страницы по ссылкам, а в карте сайта их нет: карта неполная.",
    "broken_links": "Ссылки на несуществующие страницы ведут посетителей и роботов в тупик.",
    "orphans": "На такие страницы не ведет ни одна ссылка с других страниц сайта: людям на них не попасть, роботы находят их только по карте.",
    "deep_pages": "До далеких страниц нужно много переходов от главной: роботы ходят к ним реже, люди редко доходят.",
    "lang_missing": "Язык страницы (атрибут lang) нужен поисковым роботам и программам чтения с экрана.",
    "jsonld_invalid": "Разметку для поиска (JSON-LD) с ошибкой роботы не читают: пользы от нее нет.",
    "structured_org": "Разметка организации сообщает поиску название, адрес и контакты компании. Это рекомендация, а не ошибка.",
    "dup_host": "Сайт открывается и с www, и без него отдельными копиями: роботы видят два сайта вместо одного.",
    "dup_slash": "Одна страница открывается и со слешем в конце, и без него как две разные: поиск делит между ними вес страницы.",
    "speed_pagespeed": "Низкая оценка скорости по замеру PageSpeed Insights: посетители с телефонов уходят, не дождавшись страницы.",
    "indexing_lag": "Опубликованные статьи долго не попадают в поиск Яндекса: стоит проверить, что страницы открыты для робота.",
    "heading_skip": "Заголовки идут по уровням, как оглавление: после h2 следует h3, а не h4. Пропуск путает программы чтения с экрана и робота.",
    "canonical_conflict": "Сайт называет основным два разных адреса: в коде страницы и в заголовке ответа сервера. Поиск выберет один сам.",
    "redirect_loop": "Адрес переадресует на другой, тот обратно: страница не открывается ни у людей, ни у роботов.",
    "no_outgoing_links": "С такой страницы некуда пойти дальше: посетитель и робот упираются в тупик.",
    "dup_description": "Одинаковое описание (meta description) у разных страниц не помогает отличить их в выдаче.",
    "dup_content": "Страницы с одним и тем же текстом конкурируют друг с другом: поиск оставит в выдаче одну, и не обязательно нужную.",
    "js_shell": ("Страница в коде почти пустая, текст появляется только после запуска скриптов. Робот Echo AI скрипты не запускает: "
                 "для таких страниц часть проверок (мало текста, нет h1, страницы без входящих ссылок) не выполнялась. Это предположение по коду страницы."),
    "article_no_inbound": "На статью не ведет ни одна ссылка с других страниц сайта: людям и роботам до нее не дойти, в поиск она попадает медленнее.",
    "pages_blocked": "Защита сайта (например, от ботов) ответила роботу отказом или страницей-заглушкой. Такая страница не считается ни битой, ни проверенной.",
}
TITLES = {
    "canonical_broken": "Канонический адрес ведет на недоступную или закрытую страницу",
    "canonical_other": "Страницы указывают другой канонический адрес",
    "redirect_chain": "Страницы открываются через цепочку переадресаций",
    "internal_redirects": "Ссылки на сайте ведут на адреса с переадресацией",
    "sitemap_errors": "В карте сайта адреса с ошибкой (4xx, 5xx)",
    "sitemap_noindex": "В карте сайта страницы, закрытые от индексации",
    "sitemap_redirects": "В карте сайта адреса с переадресацией",
    "not_in_sitemap": "Найденных роботом страниц нет в карте сайта",
    "broken_links": "Внутренние ссылки ведут на несуществующие страницы",
    "orphans": "Страницы без входящих ссылок с других страниц сайта",
    "deep_pages": "Страницы глубже %d переходов от главной" % DEEP_CLICKS,
    "lang_missing": "У страниц не указан язык (атрибут lang)",
    "jsonld_invalid": "Ошибка в разметке для поиска (JSON-LD)",
    "structured_org": "На главной нет разметки организации (рекомендация)",
    "dup_host": "Сайт открывается и с www, и без www отдельными копиями",
    "dup_slash": "Страницы открываются и со слешем в конце, и без него",
    "speed_pagespeed": "Низкая скорость по замеру PageSpeed Insights",
    "indexing_lag": "Статьи не попадают в поиск дольше 14 дней",
    "heading_skip": "На страницах пропущен уровень заголовков (например, h2, затем h4)",
    "canonical_conflict": "Канонический адрес в коде страницы и в заголовке ответа не совпадает",
    "redirect_loop": "Переадресации ходят по кругу",
    "no_outgoing_links": "Страницы без ссылок на другие страницы сайта",
    "dup_description": "Одинаковые описания (meta description) у разных страниц",
    "dup_content": "Разные адреса с одинаковым текстом",
    "js_shell": "Содержимое страниц, возможно, создается скриптом",
    "pages_blocked": "Защита сайта не пустила робота на часть страниц",
    "article_no_inbound": "Статьи Echo AI без ссылок с других страниц сайта",
}
FIXES = {
    "canonical_broken": "Указать каноническим адресом рабочую страницу, которая открыта для индексации, или убрать неверный канонический адрес.",
    "canonical_other": "Проверить, что канонический адрес указан намеренно (страницы фильтров, разбивка на страницы). Иначе указать адрес самой страницы.",
    "redirect_chain": "Сократить цепочку до одной переадресации сразу на итоговый адрес.",
    "internal_redirects": "Заменить такие ссылки на сайте ссылками на итоговый адрес.",
    "sitemap_errors": "Убрать из карты сайта адреса с ошибками или починить сами страницы.",
    "sitemap_noindex": "Либо убрать страницу из карты сайта, либо разрешить индексацию, если страница должна быть в поиске.",
    "sitemap_redirects": "Заменить в карте сайта адреса с переадресацией конечными адресами.",
    "not_in_sitemap": "Добавить важные страницы в карту сайта (обычно это настройка движка или плагина).",
    "broken_links": "Исправить ссылку или вернуть страницу; с удаленной страницы поставить постоянную переадресацию (301) на близкую.",
    "orphans": "Добавить ссылку на страницу из подходящего раздела или меню, либо убрать страницу, если она не нужна.",
    "deep_pages": "Добавить ссылки на важные страницы из меню и разделов верхнего уровня, чтобы до них было не больше трех переходов.",
    "lang_missing": "Указать язык в теге html, например lang=\"ru\".",
    "jsonld_invalid": "Исправить разметку (JSON-LD): проверить запятые, кавычки и скобки, например валидатором разметки Яндекса или Google.",
    "structured_org": "Добавить на главную разметку организации: название, адрес, телефон, ссылки на профили. Для разработчика: JSON-LD, тип Organization или LocalBusiness.",
    "dup_host": "Выбрать один адрес сайта (с www или без) и поставить с другого постоянную переадресацию (301).",
    "dup_slash": "Выбрать вид адреса (со слешем или без) и поставить с другого постоянную переадресацию (301).",
    "speed_pagespeed": "Сжать картинки, включить кеширование, убрать лишние скрипты; открыть отчет PageSpeed Insights по адресу сайта.",
    "indexing_lag": "Проверить в Яндекс Вебмастере, нет ли запретов и ошибок у этих страниц, и отправить их на переобход.",
    "heading_skip": "Расставить заголовки по порядку: h1, затем h2, внутри h2 уровень h3 и так далее, без пропуска уровня.",
    "canonical_conflict": "Оставить один канонический адрес: либо в коде страницы, либо в заголовке ответа, либо сделать их одинаковыми.",
    "redirect_loop": "Найти правило переадресации, которое возвращает на прежний адрес (часто сочетание правил www, слеша и https), и исправить его.",
    "no_outgoing_links": "Добавить на страницу ссылки на связанные страницы сайта и в основное меню или подвал.",
    "dup_description": "Написать для каждой страницы свое описание на 1-2 предложения о том, что на ней.",
    "dup_content": "Оставить одну страницу, с остальных поставить переадресацию 301 или указать canonical на основную; если страницы нужны обе, сделать текст разным.",
    "js_shell": "Проверить в коде страницы (Ctrl+U в браузере), что основной текст и заголовки там есть без запуска скриптов; если нет, включить серверную отрисовку или статическую сборку.",
    "article_no_inbound": "Поставить ссылку на статью с двух-трех подходящих страниц сайта (раздел, связанная услуга, страница-список статей).",
    "pages_blocked": "Если защита закрывает и поисковых роботов, настроить для них исключение; если защита от нашего робота намеренная, пункт можно оставить.",
}
PAGE_SKIP = ("page_status",)  # вместо нее «битые ссылки» с указанием, с каких страниц на них ведут


def _iso(value):
    return value.strftime("%Y-%m-%dT%H:%M:%SZ") if isinstance(value, datetime) else None


def _short(url):
    return audit_pages._short_path(url)


def _move(old, new):
    """«откуда → куда». Пути равны, если переадресация только меняет http или www: тогда адреса целиком."""
    a, b = _short(old), _short(new)
    return "%s → %s" % ((old[:120], new[:120]) if a == b else (a, b))


def _key(url):
    """Адрес страницы для сравнения: без схемы, www и слеша в конце (одна страница под разными записями)."""
    try:
        parts = urllib.parse.urlsplit(url)
        host = (parts.hostname or "").lower().rstrip(".")
    except ValueError:
        return url
    if host.startswith("www."):
        host = host[4:]
    return "%s%s%s" % (host, (parts.path or "/").rstrip("/") or "/", "?" + parts.query if parts.query else "")


def _join(base, href):
    try:
        return urllib.parse.urljoin(base, href)
    except ValueError:
        return None  # адрес с ошибкой (например, незакрытая скобка IPv6): канонический адрес не разобрать


def _host_of(url):
    host = _key(url).split("/", 1)[0].split("?", 1)[0]
    return host


def _has_html(p):
    return audit_pages._has_html(p)  # ответ ниже 400 и не страница защиты


def _blocked(p):
    return p.get("response_class") in ("blocked", "rate_limited")


def _row_addr(row):
    """Адрес страницы в строке «Где» (адрес, пробел, пояснение); у строки без адреса весь текст. Ключ сравнения прогонов."""
    row = str(row)
    if not row.startswith(("/", "http")):
        return row
    addr = row.split(" ", 1)[0].rstrip(":")
    return _short(addr) if " → " in row else addr  # у переадресации с http на https адрес в строке целиком (_move)


def _indexable(p):
    return _has_html(p) and not p.get("noindex")


def _source(name, checked_at, kind="crawl"):
    return {"name": name, "kind": kind, "checked_at": checked_at}


def _roles(cid):
    return list(FIX_BY.get(cid, ("developer",)))


def _adapter(cid, engine):
    fits = engine == "wordpress" and cid in ADAPTER_FITS
    return {"fits": fits, "available": False, "note": ADAPTER_NOTE if fits else None}


def _status_words(code: int) -> str:
    """Ответ страницы словами для строки «Где» (Issue #569): код оставляем для разработчика."""
    if code in (404, 410):
        return "страницы нет, код %d" % code
    if code >= 500:
        return "ошибка сайта, код %d" % code
    return "ответ с кодом %d" % code


def _item(cid, group, severity, title, what, where, count, of, source, engine, why=None, fix=None, kind="problem", keys=None):
    """keys: все адреса проблемы для сравнения прогонов (в «Где» только первые MAX_WHERE); по умолчанию из строк «Где»."""
    return {"id": cid, "group": group, "kind": kind, "status": "problem", "severity": severity,
            "priority": PRIORITY[severity], "title": title, "what": what, "where": where[:MAX_WHERE], "count": count,
            "of": of, "why": why if why is not None else WHY.get(cid, ""), "fix": fix if fix is not None else FIXES.get(cid, ""),
            "fix_by": _roles(cid), "adapter": _adapter(cid, engine), "source": source,
            "_keys": [_row_addr(r) for r in where] if keys is None else list(keys)}


PROMPT_ROWS = 10


def agent_prompt(item, site_url):
    """Запрос для ИИ-агента или разработчика по пункту плана: готовый текст из полей пункта, без модели (идея fixPrompt
    у OpenSEO). Только то, что уже есть в плане: адреса, причина, что сделать. Просит менять только перечисленное."""
    rows = [str(r) for r in item.get("where") or []][:PROMPT_ROWS]
    more = max(0, int(item.get("count") or 0) - len(rows))
    verb = "проверить" if item.get("kind") == "recommendation" else "исправить"
    lines = ["Нужно %s на сайте %s: %s." % (verb, site_url or "клиента", item["title"]),
             "Что нашла проверка: %s." % str(item["what"]).rstrip(".")]
    if rows:
        lines.append("Где: %s%s." % ("; ".join(rows), " и еще %d" % more if more else ""))
    if item.get("why"):
        lines.append("Почему это важно: %s" % item["why"])
    if item.get("fix"):
        lines.append("Что сделать: %s" % item["fix"])
    lines.append("Меняй только перечисленное, остальное на сайте не трогай. После правки открой перечисленные адреса и "
                 "напиши, что изменил. Пароли и ключи не запрашивай.")
    return "\n".join(lines)[:2500]


def _cover(cid, title, group, status, reason=None, source=None):
    return {"id": cid, "title": title, "group": group, "status": status, "reason": (reason or None) and str(reason)[:200],
            "source": source}


def _no_data_reason(crawl):
    if isinstance(crawl, dict) and crawl.get("reason"):
        return str(crawl["reason"])[:200]
    return "страницы сайта не удалось получить"


class _Site:
    """Страницы обхода с индексами: по адресу (в том числе адресу до переадресации) и граф ссылок между ними."""

    def __init__(self, crawl):
        self.crawl = crawl
        self.pages = [p for p in (crawl.get("pages") or []) if isinstance(p, dict) and isinstance(p.get("url"), str)]
        self.got = [p for p in self.pages if isinstance(p.get("status"), int)]
        self.complete = crawl.get("stop") is None and crawl.get("status") == "ok"
        self.by_key = {}
        self.by_requested = {p["requested"]: p for p in self.got if isinstance(p.get("requested"), str)}
        for p in self.got:
            self.by_key.setdefault(_key(p["url"]), p)
            if p.get("requested"):
                self.by_key.setdefault(_key(p["requested"]), p)
        self.aliases = {}  # конечный адрес -> адреса, по которым к нему пришли через переадресацию (на них тоже ведут ссылки)
        for p in self.got:
            if p.get("requested"):
                self.aliases.setdefault(_key(p["url"]), set()).add(_key(p["requested"]))
        self.has_links = any("links" in p for p in self.got)
        self.inbound = {}  # адрес -> страницы, с которых на него ведут ссылки
        for p in self.got:
            for target in p.get("links") or []:
                if _key(target) != _key(p["url"]):
                    self.inbound.setdefault(_key(target), []).append(p)
        self.home = self.got[0] if self.got and _has_html(self.got[0]) else None


# ---------------------------------------------------------------- проверки с связями между страницами

def _canon_of(p):
    """Канонический адрес страницы: из кода, иначе из заголовка ответа Link (так поступают поисковые системы)."""
    return p.get("canonical") or p.get("canonical_header")


_PAGE_ID = re.compile(r"[?&](?:p|id|cat|item|(?:page|post|product)_?id)=", re.I)  # запрос называет саму страницу, а не вид списка


def _c_canonical(site, src, engine, out, cover):
    pages = [p for p in site.got if _indexable(p) and _canon_of(p)]
    seen = [p for p in site.got if _has_html(p)]
    if not seen:
        for cid in ("canonical_broken", "canonical_other", "canonical_conflict"):
            cover.append(_cover(cid, TITLES[cid], "indexing", "no_data", "страницы не открылись"))
        return
    conflict = []
    for p in seen:
        if p.get("canonical") and p.get("canonical_header"):
            html_url, header_url = _join(p["url"], p["canonical"]), _join(p["url"], p["canonical_header"])
            if html_url and header_url and _key(html_url) != _key(header_url):
                conflict.append("%s: в коде страницы %s, в заголовке ответа %s" % (_short(p["url"]), _short(html_url), _short(header_url)))
    if conflict:
        out.append(_item("canonical_conflict", "indexing", "warning", TITLES["canonical_conflict"],
                         "%s: %d из %d страниц" % (TITLES["canonical_conflict"], len(conflict), len(seen)), conflict, len(conflict),
                         len(seen), src, engine))
    cover.append(_cover("canonical_conflict", TITLES["canonical_conflict"], "indexing", "problem" if conflict else "ok", source=src))
    broken, other = [], []
    for p in pages:
        target = _join(p["url"], _canon_of(p))
        if target is None or _key(target) == _key(p["url"]):
            continue
        t = site.by_key.get(_key(target))
        foreign = _host_of(target) != _host_of(p["url"])
        row = "%s → %s" % (_short(p["url"]), target[:120] if foreign else _short(target))
        if t is not None and (not _has_html(t) or t.get("noindex")):
            broken.append(row)
        elif _key(target) != _key(p["url"]).partition("?")[0] or _PAGE_ID.search(p["url"]):  # сортировка и фильтр: так и надо
            other.append(row)
    for cid, rows, sev, group in (("canonical_broken", broken, "error", "indexing"), ("canonical_other", other, "info", "indexing")):
        if rows:
            out.append(_item(cid, group, sev, TITLES[cid], "%s: %d из %d страниц" % (TITLES[cid], len(rows), len(seen)), rows, len(rows),
                             len(seen), src, engine))
        cover.append(_cover(cid, TITLES[cid], group, "problem" if rows else "ok", source=src))


def _c_redirects(site, src, engine, out, cover):
    have = [p for p in site.got if "redirects" in p]
    # цикл: страница не открылась, потому что переадресации вернулись на тот же адрес (признак ставит обход, Issue #970)
    loops = [_short(p["url"]) for p in site.pages if p.get("loop")]
    if loops:
        out.append(_item("redirect_loop", "indexing", "warning", TITLES["redirect_loop"],
                         "%s: %d адресов из %d проверенных" % (TITLES["redirect_loop"], len(loops), len(site.pages)), loops, len(loops),
                         len(site.pages), src, engine))
    if not have and not loops:
        for cid in ("redirect_chain", "internal_redirects", "redirect_loop"):
            cover.append(_cover(cid, TITLES[cid], "indexing", "no_data", "обход не передал переадресации"))
        return
    cover.append(_cover("redirect_loop", TITLES["redirect_loop"], "indexing", "problem" if loops else "ok", source=src))
    if not have:
        for cid in ("redirect_chain", "internal_redirects"):
            cover.append(_cover(cid, TITLES[cid], "indexing", "no_data", "обход не передал переадресации"))
        return
    chain = ["%s: %d переадресации" % (_short(p.get("requested") or p["url"]), p["redirects"]) for p in have if p["redirects"] >= 2]
    internal = []
    for p in have:
        # ссылка именно на этот адрес: _key не различает http, www и слеш в конце, а переадресация часто только в них
        n = sum(1 for s in site.inbound.get(_key(p["requested"]), ()) if p["requested"] in s["links"]) if p.get("requested") else 0
        if n:
            internal.append("%s (ссылок: %d)" % (_move(p["requested"], p["url"]), n))
    for cid, rows, sev in (("redirect_chain", chain, "warning"), ("internal_redirects", internal, "info")):
        if rows:
            out.append(_item(cid, "indexing", sev, TITLES[cid], "%s: %d из %d страниц" % (TITLES[cid], len(rows), len(have)), rows, len(rows),
                             len(have), src, engine))
        cover.append(_cover(cid, TITLES[cid], "indexing", "problem" if rows else "ok", source=src))


def _c_sitemap(site, src, engine, out, cover):
    crawl = site.crawl
    urls = crawl.get("sitemap_urls") or []
    ids = ("sitemap_errors", "sitemap_noindex", "sitemap_redirects", "not_in_sitemap")
    if not urls:
        for cid in ids:
            cover.append(_cover(cid, TITLES[cid], "indexing", "no_data", "карта сайта не найдена или не прочитана"))
        return
    keys = {_key(u) for u in urls}
    found = [(u, site.by_requested.get(u) or site.by_key.get(_key(u))) for u in urls]
    found = [(u, p) for u, p in found if p is not None]
    errors = [_short(u) for u, p in found if not _has_html(p) and p["status"] >= 400 and not _blocked(p) and p["status"] not in (401, 403, 429)]
    noindex = [_short(u) for u, p in found if _has_html(p) and p.get("noindex")]
    # адрес из карты переадресует (в том числе с http на https или на другой путь): в карте должны стоять конечные адреса
    redirects = [_move(u, p["url"]) for u, p in found if _indexable(p) and p.get("requested") == u]
    if not found:
        for cid in ids[:3]:
            cover.append(_cover(cid, TITLES[cid], "indexing", "no_data", "адреса из карты в обход не попали"))
    for cid, rows, sev in (("sitemap_errors", errors, "error"), ("sitemap_noindex", noindex, "warning"),
                           ("sitemap_redirects", redirects, "warning")):
        if not found:
            break
        if rows:
            out.append(_item(cid, "indexing", sev, TITLES[cid], "%s: %d из %d проверенных адресов карты" % (TITLES[cid], len(rows), len(found)),
                             rows, len(rows), len(found), src, engine))
        cover.append(_cover(cid, TITLES[cid], "indexing", "problem" if rows else "ok", source=src))
    # страницы, найденные по ссылкам, но отсутствующие в карте: вывод только по полностью прочитанной карте
    if not crawl.get("sitemap_complete"):
        cover.append(_cover("not_in_sitemap", TITLES["not_in_sitemap"], "indexing", "no_data",
                            "карта сайта прочитана не полностью (много вложенных карт, предел адресов или сбой чтения)"))
        return
    own = audit_pages.own_pages(site.got)  # копиям с другим основным адресом и листанию списка в карте не место
    missing = [_short(p["url"]) for p in own if not p.get("requested") and _key(p["url"]) not in keys]
    checked = len(own)
    if missing:
        note = "" if site.complete else " (обход неполный, найдено среди проверенных страниц)"
        out.append(_item("not_in_sitemap", "indexing", "info", TITLES["not_in_sitemap"],
                         "%s: %d из %d страниц%s" % (TITLES["not_in_sitemap"], len(missing), checked, note), missing, len(missing),
                         checked, src, engine))
    cover.append(_cover("not_in_sitemap", TITLES["not_in_sitemap"], "indexing", "problem" if missing else "ok", source=src))


def _c_links(site, src, engine, out, cover):
    if not site.has_links:
        for cid in ("broken_links", "orphans", "deep_pages", "no_outgoing_links"):
            cover.append(_cover(cid, TITLES[cid], "links", "no_data", "обход не передал ссылки страниц"))
        return
    broken_rows, targets = [], 0
    for key, sources in sorted(site.inbound.items()):
        p = site.by_key.get(key)
        if p is None:
            continue
        targets += 1
        if p["status"] >= 400 and not _blocked(p) and p["status"] not in (401, 403, 429):  # защита сайта не битая ссылка
            names = sorted({_short(s["url"]) for s in sources})
            more = " и еще %d" % (len(names) - 3) if len(names) > 3 else ""
            broken_rows.append("%s (%s), ссылки с %s%s" % (_short(p["url"]), _status_words(p["status"]), ", ".join(names[:3]), more))
    if broken_rows:
        out.append(_item("broken_links", "links", "error", TITLES["broken_links"],
                         "%s: %d из %d адресов, на которые ведут ссылки. Внешние ссылки не проверяются" % (TITLES["broken_links"], len(broken_rows), targets),
                         broken_rows, len(broken_rows), targets, src, engine))
    cover.append(_cover("broken_links", TITLES["broken_links"], "links", "problem" if broken_rows else "ok", source=src))
    _no_links(site, src, engine, out, cover)
    shells = [p for p in site.got if p.get("js_shell")]
    excluded = int(site.crawl.get("excluded") or 0) or bool(site.crawl.get("exclude_paths"))
    if shells or excluded:
        # ссылки со страниц-оболочек не видны, а исключенные пути не обходились: «на страницу никто не ссылается» и глубину
        # утверждать нельзя (исследование OpenSEO, раздел 4.10)
        reason = ("на сайте есть страницы, содержимое которых создается скриптом (%d): ссылки с них робот не видит" % len(shells)
                  if shells else "часть путей исключена из обхода: без них нельзя сказать, что на страницу никто не ссылается")
        for cid in ("orphans", "deep_pages"):
            cover.append(_cover(cid, TITLES[cid], "links", "no_data", reason))
        return
    if not site.complete or site.home is None:
        reason = "обход неполный (проверено %s из %s страниц): без всех страниц нельзя сказать, что на страницу никто не ссылается" % (
            len(site.got), max(int(site.crawl.get("found") or 0), len(site.got)))
        for cid in ("orphans", "deep_pages"):
            cover.append(_cover(cid, TITLES[cid], "links", "no_data", reason))
        return
    if _unread_reason(site):
        for cid in ("orphans", "deep_pages"):
            cover.append(_cover(cid, TITLES[cid], "links", "no_data", _unread_reason(site)))
        return
    home_key = _key(site.home["url"])
    pool = [p for p in site.got if _indexable(p) and not p.get("requested") and _key(p["url"]) != home_key]
    orphans = [_short(p["url"]) for p in pool if not [s for s in site.inbound.get(_key(p["url"]), []) if _key(s["url"]) != _key(p["url"])]]
    if orphans:
        out.append(_item("orphans", "links", "warning", TITLES["orphans"], "%s: %d из %d страниц" % (TITLES["orphans"], len(orphans), len(pool)),
                         orphans, len(orphans), len(pool), src, engine))
    cover.append(_cover("orphans", TITLES["orphans"], "links", "problem" if orphans else "ok", source=src))
    depth = {home_key: 0}
    queue = deque([site.home])
    while queue:
        page = queue.popleft()
        for target in page.get("links") or []:
            k = _key(target)
            t = site.by_key.get(k)
            if t is not None and _key(t["url"]) not in depth and _has_html(t):
                depth[_key(t["url"])] = depth[_key(page["url"])] + 1
                queue.append(t)
    deep = sorted(((d, _short(p["url"])) for p in pool for d in [depth.get(_key(p["url"]))] if d is not None and d > DEEP_CLICKS), reverse=True)
    reachable = len([p for p in pool if _key(p["url"]) in depth])
    if deep:
        out.append(_item("deep_pages", "links", "info", TITLES["deep_pages"], "%s: %d из %d страниц" % (TITLES["deep_pages"], len(deep), reachable),
                         ["%s (переходов: %d)" % (path, d) for d, path in deep], len(deep), reachable, src, engine))
    cover.append(_cover("deep_pages", TITLES["deep_pages"], "links", "problem" if deep else "ok", source=src))


def _no_links(site, src, engine, out, cover):
    """Страница без единой внутренней ссылки. Только страницы, прочитанные целиком (ссылки не обрезаны), открытые для
    индексации и не оболочки со скриптом: у оболочки ссылки появляются после запуска скриптов."""
    pool = [p for p in site.got if _indexable(p) and "links" in p and not p.get("js_shell")]
    if len(site.pages) == 1 and site.crawl.get("found") == 1:
        pool = []  # сайт из одной страницы: ссылаться не на что
    rows = [_short(p["url"]) for p in pool if not p.get("links_hidden")
            and not [t for t in p["links"] if _key(t) != _key(p["url"])]]
    cid = "no_outgoing_links"
    if rows:
        out.append(_item(cid, "links", "warning", TITLES[cid], "%s: %d из %d страниц" % (TITLES[cid], len(rows), len(pool)), rows,
                         len(rows), len(pool), src, engine))
    cover.append(_cover(cid, TITLES[cid], "links", "problem" if rows else ("ok" if pool else "no_data"),
                        None if pool else "на сайте одна страница или ссылки прочитаны не все", src))


def _norm_desc(p):
    d = p.get("description")
    return " ".join(d.split()).casefold() if isinstance(d, str) and d.strip() else None


def _dup_groups(pool, value):
    """Группы страниц с одинаковым значением value(p) (None: у страницы значения нет). Размер группы 2 и больше."""
    groups = {}
    for p in pool:
        v = value(p)
        if v is not None:
            groups.setdefault(v, []).append(p)
    return [g for g in groups.values() if len(g) > 1]


def _dup_rows(groups):
    rows = []
    for g in sorted(groups, key=lambda g: -len(g)):
        names = [_short(p["url"]) for p in g]
        for name in names:
            others = [n for n in names if n != name]
            more = " и еще %d" % (len(others) - 3) if len(others) > 3 else ""
            rows.append("%s (то же у %s%s)" % (name, ", ".join(others[:3]), more))
    return rows


def _c_content(site, src, engine, out, cover):
    """Проверки текста страниц: порядок заголовков, дубли описаний и текста, страницы-оболочки, защита сайта. Дубли берут
    только страницы, которые поиск мог бы показать сам по себе: открытые для индексации, с ответом 2xx, не оболочки, у которых
    основной адрес это они сами (исследование OpenSEO, разделы 4.1 и 4.10)."""
    html = [p for p in site.got if _has_html(p)]
    # порядок заголовков h1-h6
    seen = [p for p in html if "heading_skip" in p]
    cid = "heading_skip"
    if seen:
        rows = [_short(p["url"]) for p in seen if p["heading_skip"]]
        if rows:
            out.append(_item(cid, "metadata", "info", TITLES[cid], "%s: %d из %d страниц" % (TITLES[cid], len(rows), len(seen)), rows,
                             len(rows), len(seen), src, engine))
        cover.append(_cover(cid, TITLES[cid], "metadata", "problem" if rows else "ok", source=src))
    else:
        cover.append(_cover(cid, TITLES[cid], "metadata", "no_data", "обход не передал порядок заголовков"))

    pool = [p for p in audit_pages.own_pages(html) if 200 <= p["status"] < 300 and not p.get("js_shell")]
    for cid, fn, label in (("dup_description", _norm_desc, "описание"),
                           ("dup_content", lambda p: p.get("content_hash") if not p.get("truncated") else None, "текст")):
        have = [p for p in pool if fn(p) is not None]
        groups = _dup_groups(have, fn)
        if groups:
            rows = _dup_rows(groups)
            n = len(rows)
            out.append(_item(cid, "metadata", "warning", TITLES[cid], "%s: %d из %d страниц, групп: %d" % (TITLES[cid], n, len(have), len(groups)),
                             rows, n, len(have), src, engine))
        cover.append(_cover(cid, TITLES[cid], "metadata", "problem" if groups else ("ok" if len(have) > 1 else "no_data"),
                            None if len(have) > 1 else "нет двух страниц с %s для сравнения" % label, src))
    # страницы-оболочки и защита сайта: пояснение, почему часть проверок по этим страницам не выполнялась
    shells = [_short(p["url"]) for p in html if p.get("js_shell")]
    cid = "js_shell"
    if shells:
        out.append(_item(cid, "indexing", "info", TITLES[cid], "%s: %d из %d страниц" % (TITLES[cid], len(shells), len(html)), shells,
                         len(shells), len(html), src, engine, kind="recommendation"))
    cover.append(_cover(cid, TITLES[cid], "indexing", "problem" if shells else ("ok" if html else "no_data"),
                        None if html else "страницы не открылись", src))
    blocked = [_short(p["url"]) for p in site.got if _blocked(p)]
    cid = "pages_blocked"
    if blocked:
        out.append(_item(cid, "indexing", "info", TITLES[cid], "%s: %d из %d страниц" % (TITLES[cid], len(blocked), len(site.got)), blocked,
                         len(blocked), len(site.got), src, engine, kind="recommendation"))
    cover.append(_cover(cid, TITLES[cid], "indexing", "problem" if blocked else "ok", source=src))


MAX_LINK_PAGES = 200  # страниц в блоке входящих ссылок
MAX_ANCHORS_SHOWN = 3  # анкоров на страницу в блоке (до audit_crawl.MAX_ANCHOR знаков каждый)
MAX_ARTICLES = 200
MAX_FROM = 10  # страниц-источников ссылок на статью в блоке


def _link_sources(site, page):
    """Страницы, ссылающиеся на page: индексируемые, не оболочки, не сама page. Ссылка на адрес до переадресации
    считается ссылкой на конечную страницу. Возвращает [(источник, адрес цели как он стоит в links источника)]."""
    own = _key(page["url"])
    keys = {own} | site.aliases.get(own, set())
    if page.get("requested"):
        keys.add(_key(page["requested"]))
    found, seen = [], set()
    for k in sorted(keys):
        for s in site.inbound.get(k, []):
            sk = _key(s["url"])
            if sk == own or sk in seen or not _indexable(s) or s.get("js_shell"):
                continue
            seen.add(sk)
            found.append((s, k))
    return found


def _anchors_of(sources):
    """Анкоры ссылок на страницу (до MAX_ANCHORS_SHOWN разных, каждый до MAX_ANCHOR знаков)."""
    out = []
    for s, k in sources:
        for target in s.get("links") or []:
            if _key(target) == k:
                text = (s.get("anchors") or {}).get(target)
                if text and text not in out and len(out) < MAX_ANCHORS_SHOWN:
                    out.append(text[:audit_crawl.MAX_ANCHOR])
    return out


def _links_state(site):
    """Можно ли считать входящие ссылки: только по полному обходу, у которого видны все ссылки всех страниц. Иначе причина
    «нет данных» (числа по неполному обходу занижены: страница, на которую ссылаются, могла остаться за пределом обхода)."""
    if not site.has_links:
        return "обход не передал ссылки страниц"
    if not site.complete or site.home is None:
        return "обход неполный (проверено %d страниц из %d): число входящих ссылок по нему занижено" % (
            len(site.got), max(int(site.crawl.get("found") or 0), len(site.got)))
    if any(p.get("js_shell") for p in site.got):
        return "на сайте есть страницы, содержимое которых создается скриптом: ссылки с них робот не видит"
    if int(site.crawl.get("excluded") or 0) or site.crawl.get("exclude_paths"):
        return "часть путей исключена из обхода"
    if _unread_reason(site):
        return _unread_reason(site)
    if any(p.get("links_hidden") for p in site.got):
        return "у части страниц прочитаны не все ссылки (обрезаны по пределу чтения)"
    return None


def links_block(site, articles):
    """Блок `links` плана: входящие внутренние ссылки страниц и состояние статей Echo AI (Issue #971, решение 1003). Только
    по полному обходу, иначе status no_data с причиной, а не нули. Внутренний: клиенту в ответ не отдается (public()), его
    читает админка для подбора страниц под ссылку на новую статью."""
    reason = _links_state(site)
    if reason:
        return {"status": "no_data", "reason": reason, "pages": [], "articles": []}
    pages = []
    for p in site.got:
        if len(pages) >= MAX_LINK_PAGES:
            break
        if not _indexable(p) or p.get("js_shell"):
            continue
        sources = _link_sources(site, p)
        pages.append({"url": p["url"][:500], "inbound": len(sources), "anchors": _anchors_of(sources)})
    return {"status": "ok", "reason": None, "pages": pages, "articles": _article_links(site, articles)}


def _same_site(site, url):
    return _host_of(url) == _host_of(site.home["url"])


def _article_links(site, articles):
    """Состояние каждой вышедшей статьи: ok (есть входящие ссылки), no_inbound (нет ни одной), other_host (статья не на
    сайте, который обходит Echo AI: например блог на поддомене), noindex, unreachable (страница не открывается)."""
    out = []
    for a in (articles or [])[:MAX_ARTICLES]:
        url = a.get("url") if isinstance(a, dict) else None
        if not isinstance(url, str) or not url:
            continue
        row = {"id": str(a.get("id") or ""), "title": str(a.get("title") or "")[:300], "url": url[:500], "state": None,
               "inbound": None, "anchors": [], "from": []}
        out.append(row)
        if not _same_site(site, url):
            row["state"] = "other_host"
            continue
        page = site.by_key.get(_key(url))
        if page is not None and page.get("noindex"):
            row["state"] = "noindex"
            continue
        if page is not None and not _has_html(page):
            row["state"] = "unreachable"
            continue
        # страницы, не найденной обходом (ни ссылок, ни карты сайта), в базе обхода нет: ссылки на нее считаем по графу
        probe = page if page is not None else {"url": url}
        sources = _link_sources(site, probe)
        row["inbound"] = len(sources)
        row["state"] = "ok" if sources else "no_inbound"
        row["anchors"] = _anchors_of(sources)
        row["from"] = [s["url"][:500] for s, _k in sources[:MAX_FROM]]
        row["found_in_crawl"] = page is not None
    return out


def _c_articles(site, articles, src, engine, out, cover, links):
    """Находка «статья Echo AI без входящих ссылок» по вышедшим статьям клиента (канал site). Только по полному обходу."""
    cid = "article_no_inbound"
    if articles is None:
        cover.append(_cover(cid, TITLES[cid], "links", "no_data", "список вышедших статей не получен"))
        return
    if not articles:
        cover.append(_cover(cid, TITLES[cid], "links", "no_data", "вышедших статей Echo AI на этом сайте пока нет"))
        return
    if links["status"] != "ok":
        cover.append(_cover(cid, TITLES[cid], "links", "no_data", links["reason"]))
        return
    judged = [a for a in links["articles"] if a["state"] in ("ok", "no_inbound")]
    rows = ["%s (%s)" % (_short(a["url"]), a["title"][:80]) for a in judged if a["state"] == "no_inbound"]
    if rows:
        out.append(_item(cid, "links", "warning", TITLES[cid],
                         "%s: %d из %d вышедших статей" % (TITLES[cid], len(rows), len(judged)), rows, len(rows), len(judged), src,
                         engine, keys=[_short(a["url"]) for a in judged if a["state"] == "no_inbound"]))
    cover.append(_cover(cid, TITLES[cid], "links", "problem" if rows else ("ok" if judged else "no_data"),
                        None if judged else "вышедшие статьи не на этом сайте или не открываются", src))


def _c_markup(site, src, engine, out, cover):
    html = [p for p in site.got if _has_html(p)]
    if not html:
        for cid in ("lang_missing", "jsonld_invalid", "structured_org"):
            cover.append(_cover(cid, TITLES[cid], "metadata" if cid == "lang_missing" else "structured_data", "no_data", "страницы не открылись"))
        return
    if any("lang" in p for p in html):
        rows = [_short(p["url"]) for p in html if not p.get("lang")]
        if rows:
            out.append(_item("lang_missing", "metadata", "info", TITLES["lang_missing"], "%s: %d из %d страниц" % (TITLES["lang_missing"], len(rows), len(html)),
                             rows, len(rows), len(html), src, engine))
        cover.append(_cover("lang_missing", TITLES["lang_missing"], "metadata", "problem" if rows else "ok", source=src))
    else:
        cover.append(_cover("lang_missing", TITLES["lang_missing"], "metadata", "no_data", "обход не передал язык страниц"))
    if any("ld_invalid" in p for p in html):
        rows = ["%s (блоков с ошибкой: %d)" % (_short(p["url"]), p["ld_invalid"]) for p in html if p.get("ld_invalid")]
        if rows:
            out.append(_item("jsonld_invalid", "structured_data", "warning", TITLES["jsonld_invalid"],
                             "%s: %d из %d страниц" % (TITLES["jsonld_invalid"], len(rows), len(html)), rows, len(rows), len(html), src, engine))
        cover.append(_cover("jsonld_invalid", TITLES["jsonld_invalid"], "structured_data", "problem" if rows else "ok", source=src))
    else:
        cover.append(_cover("jsonld_invalid", TITLES["jsonld_invalid"], "structured_data", "no_data", "обход не передал разбор разметки"))
    home = site.home
    if home is None:
        cover.append(_cover("structured_org", TITLES["structured_org"], "structured_data", "no_data", "главная не открылась"))
        return
    kinds = [str(t).lower() for t in (home.get("ld_types") or [])]
    has_org = any("organization" in t or "business" in t or "store" in t for t in kinds)
    if not has_org:
        have = ", ".join((home.get("ld_types") or [])[:5]) or "разметки нет"
        out.append(_item("structured_org", "structured_data", "info", TITLES["structured_org"], "На главной: %s" % have, ["/"], 1, 1, src,
                         engine, kind="recommendation"))
    cover.append(_cover("structured_org", TITLES["structured_org"], "structured_data", "problem" if not has_org else "ok", source=src))


def _c_variants(site, src, engine, out, cover):
    v = site.crawl.get("variants")
    for cid, key, group in (("dup_host", "host", "duplicates"), ("dup_slash", "slash", "duplicates")):
        block = v.get(key) if isinstance(v, dict) else None
        if not isinstance(block, dict) or block.get("status") != "ok":
            reason = (block or {}).get("reason") if isinstance(block, dict) else None
            cover.append(_cover(cid, TITLES[cid], group, "no_data", reason or "варианты адреса не проверялись (обход неполный или не выполнялся)"))
            continue
        if cid == "dup_host":
            dup = bool(block.get("duplicate"))
            alt = (block.get("alt_url") or "")[:120]
            rows, n, of = ([alt], 1, 1) if dup else ([], 0, 1)
            what = "Главная открывается по двум адресам без переадресации: %s" % alt
        else:
            rows = [_short(u) for u in block.get("duplicates") or []]
            n, of = len(rows), block.get("checked") or 0
            what = "%s: %d из %d проверенных страниц" % (TITLES[cid], n, of)
        if n:
            out.append(_item(cid, group, "error" if cid == "dup_host" else "warning", TITLES[cid], what, rows, n, of, src, engine))
        cover.append(_cover(cid, TITLES[cid], group, "problem" if n else "ok", source=src))


# ---------------------------------------------------------------- данные подключенных источников (Вебмастер, PageSpeed)

def _health_by_key(health):
    sources = (health or {}).get("sources") if isinstance(health, dict) else None
    return {s.get("key"): s for s in sources or [] if isinstance(s, dict)}


def _value(source, key):
    for i in source.get("items") or []:
        if i.get("key") == key and isinstance(i.get("value"), (int, float)) and not isinstance(i.get("value"), bool):
            return i["value"]
    return None


def _c_health(health, engine, out, cover):
    """Числа подключенных источников подмешиваются, когда они есть; без них «нет данных», не ноль и не «в порядке».
    Устаревшие (stale) числа в пункты не берутся: их свежесть не доказана."""
    by = _health_by_key(health)
    for cid, key, title, group in (("speed_pagespeed", "speed", TITLES["speed_pagespeed"], "speed"),
                                   ("indexing_lag", "indexing", TITLES["indexing_lag"], "indexing")):
        s = by.get(key)
        if s is None or s.get("status") != "ok" or not s.get("observed_at"):
            reason = "источник не подключен или данных пока нет"
            if isinstance(s, dict) and s.get("status") == "stale":
                reason = "данные источника устарели"
            cover.append(_cover(cid, title, group, "no_data", reason, _source((s or {}).get("origin") or "источник", None, "integration")))
            continue
        src = _source(s.get("origin") or "источник", s.get("observed_at"), "integration")
        if cid == "speed_pagespeed":
            mobile = _value(s, "perf_mobile")
            if mobile is None:
                cover.append(_cover(cid, title, group, "no_data", "оценка для телефона не получена", src))
            elif mobile < 50:
                out.append(_item(cid, group, "warning", title, "Оценка скорости на телефоне: %d из 100" % mobile, ["главная страница"], 1, 1, src, engine))
                cover.append(_cover(cid, title, group, "problem", source=src))
            else:
                cover.append(_cover(cid, title, group, "ok", source=src))
        else:
            lag = _value(s, "articles_not_in_search_14d")
            if lag is None:
                cover.append(_cover(cid, title, group, "no_data", "число не получено", src))
            elif lag > 0:
                out.append(_item(cid, group, "warning", title, "Не в поиске дольше 14 дней: %d" % lag, ["статьи, опубликованные нами"], int(lag),
                                 int(_value(s, "articles_published") or lag), src, engine))
                cover.append(_cover(cid, title, group, "problem", source=src))
            else:
                cover.append(_cover(cid, title, group, "ok", source=src))
    s = by.get("search")
    cover.append(_cover("search_data", "Показы и клики в поиске (для отчетов, план не меняет)", "data",
                        "ok" if s and s.get("status") == "ok" else "no_data",
                        None if s and s.get("status") == "ok" else "источник не подключен или данных пока нет",
                        _source((s or {}).get("origin") or "Яндекс Вебмастер", (s or {}).get("observed_at"), "integration")))


# ---------------------------------------------------------------- сборка

MAX_INDEX = 200  # страниц в индексе для стратегии (обход не дает больше 100, запас на адреса до переадресации)


_INDEX_SPACE = re.compile(r"[\s\x00-\x1f\x7f\u0085\u2028\u2029]+")


def _index_text(value, limit):
    """title и h1 сайта как есть содержат табуляции, переводы строк и управляющие знаки: для индекса и выгрузки
    в plan.tsv (#320) одна строка без них (приемка PR 465, З6)."""
    if not isinstance(value, str):
        return None
    value = _INDEX_SPACE.sub(" ", value).strip()
    return value[:limit] or None


# окончательные ответы «это не своя страница»: ссылка ведет на другой сайт или запрещенный адрес (приемка PR 465, B4)
_OFFSITE_ERRORS = audit_crawl.OFFSITE_ERRORS
_UNREADABLE_CODES = frozenset({401, 403, 408, 429})


def _unread_reason(site):
    """Причина «нет данных» для проверок связей между страницами, если часть страниц своего сайта не прочитана (5xx, таймаут,
    401, 403, 408, 429, страница защиты): их ссылки неизвестны, поэтому «на страницу никто не ссылается» утверждать нельзя
    (Issue #970, #971; 404 не в счет: на битой странице ссылок нет на самом деле). None: все страницы прочитаны."""
    n = _unreadable(site) + sum(1 for p in site.got if _blocked(p) and p["status"] not in _UNREADABLE_CODES and p["status"] < 500)
    if n:
        return "часть страниц сайта не прочитана (%d: ошибка сайта, таймаут или защита): их ссылки неизвестны" % n
    return None


def _unreadable(site):
    """Страницы своего сайта, которые не ответили: 401, 403, 408, 429, 5xx, сбой сети (таймаут, соединение, TLS, DNS,
    незнакомый код). Такая страница может существовать, поэтому индекс страниц для стратегии с ними неполный (B2).
    Переадресация на другой сайт и запрещенный адрес не считаются: это ответ «не своя страница» (B4)."""
    n = 0
    for p in site.pages:
        status = p.get("status")
        if status is None:
            n += p.get("error") not in _OFFSITE_ERRORS
        elif isinstance(status, int) and (status in _UNREADABLE_CODES or status >= 500):
            n += 1
    return n


def _pages_index(site):
    """Индекс своих страниц для стратегии (Issue #452, docs/STRATEGY.md): адрес, title и h1 страниц сайта, отметка noindex.
    Публичные данные сайта, без текста страниц. Нужен, чтобы тема не стала новой статьей при уже существующей странице.
    Страница, закрытая noindex, тоже своя: дубль темы со своей страницей от noindex не зависит, а сайт целиком под
    noindex иначе получал пустой индекс (Issue #624, A9-02)."""
    out, seen = [], set()
    for p in site.got:
        if not _has_html(p) or len(out) >= MAX_INDEX:
            continue
        key = _key(p["url"])
        if key in seen:
            continue
        seen.add(key)
        out.append({"url": p["url"][:500], "title": _index_text(p.get("title"), 300), "h1": _index_text(p.get("h1_text"), 120),
                    "noindex": bool(p.get("noindex"))})
    return out


def _page_seen(got):
    """Число страниц, на которых проверка дала данные (нет данных в долю не входит): для статуса «в порядке» или «нет данных»."""
    seen = {}
    for cid, _sev, _title, _fix, fn in audit_pages.PAGE_CHECKS:
        if cid == "title_duplicate":
            seen[cid] = sum(1 for p in got if audit_pages._ok_page(p) and p.get("title"))
        else:
            seen[cid] = sum(1 for p in got if fn(p) is not None)
    return seen


def _clean(node):
    """Из строк сайта убираем то, что не принимает JSONB: символ NUL и одиночные суррогаты (иначе запись плана падает и
    проверка остается «идущей»). Остальной текст сайта не меняется."""
    if isinstance(node, str):
        return node.replace("\x00", "").encode("utf-8", "ignore").decode("utf-8")
    if isinstance(node, list):
        return [_clean(x) for x in node]
    if isinstance(node, dict):
        return {_clean(k) if isinstance(k, str) else k: _clean(v) for k, v in node.items()}
    return node


def build(probe, crawl, engine="unknown", site_url=None, health=None, now=None, articles=None):
    """Результат пробы и обхода (режим detail) -> план. Не бросает исключений на неожиданный вид входных данных:
    сломанная проверка дает «нет данных», а не сбой плана. articles: вышедшие статьи клиента на его сайте
    [{id, title, url}] (None: список не получен), нужны проверке «статья без входящих ссылок» (Issue #971)."""
    stamp = _iso(now or datetime.now(UTC))
    probe = probe if isinstance(probe, dict) else {}
    crawl = crawl if isinstance(crawl, dict) else {"status": "no_data", "reason": "обход не выполнен", "pages": []}
    if engine not in ("wordpress", "tilda", "bitrix"):
        found_engine = probe.get("engine")
        found_engine = found_engine.get("value") if isinstance(found_engine, dict) else None
        engine = found_engine if found_engine in ("wordpress", "tilda", "bitrix") else "unknown"
    checked_at = probe.get("checked_at") if isinstance(probe.get("checked_at"), str) else stamp
    src = _source("Обход сайта Echo AI", checked_at)
    probe_src = _source("Проба сайта Echo AI", checked_at, "probe")
    base = audit_checks.build(probe, crawl=crawl)
    items, coverage = [], []
    for c in base["checks"]:
        if c["id"] not in SITE_CHECKS:
            continue
        if c["status"] == audit_checks.PROBLEM:
            sev = c.get("severity") or audit_pages.severity_of_weight(c.get("weight", 5))
            title = PROBLEM_TITLES.get(c["id"], c["title"])
            if c["id"] == "robots" and probe["robots"].get("exists") is False:
                title = NO_ROBOTS_TITLE
            items.append(_item(c["id"], "speed" if c["id"] == "speed" else "indexing", sev, title, c["summary"], [], 1, 1,
                               probe_src, engine, why=c.get("detail") or "", fix=c.get("fix") or ""))
        coverage.append(_cover(c["id"], c["title"], "speed" if c["id"] == "speed" else "indexing", c["status"],
                               c["summary"] if c["status"] == audit_checks.NO_DATA else None, probe_src))
    site = _Site(crawl)
    crawl_ok = crawl.get("status") == "ok" and bool(site.got)
    pages_block = base.get("pages") or {}
    if crawl_ok:
        seen = _page_seen(site.got)
        issues = {i["id"]: i for i in pages_block.get("issues", [])}
        full = {i["id"]: i["pages"] for i in audit_pages.analyze(site.got, cap=None)}  # все адреса для сравнения прогонов
        for cid, _sev, title, fix, _fn in audit_pages.PAGE_CHECKS:
            if cid in PAGE_SKIP:
                continue
            i = issues.get(cid)
            if i:  # заголовок и совет из находки: у справки о noindex они свои
                items.append(_item(cid, "metadata" if cid != "page_noindex" else "indexing", i["severity"], i["title"],
                                   "%s: %d из %d страниц" % (i["title"], i["count"], i["of"]), list(i.get("pages") or []), i["count"],
                                   i["of"], src, engine, fix=i["fix"] if audit_pages.is_notice(i) else None, keys=full.get(cid)))
            cover_status = "problem" if i else ("ok" if seen.get(cid) else "no_data")
            coverage.append(_cover(cid, title, "metadata" if cid != "page_noindex" else "indexing", cover_status,
                                   None if cover_status != "no_data" else "для проверки не хватило страниц с данными", src))
        for check in (_c_canonical, _c_redirects, _c_sitemap, _c_links, _c_content, _c_markup, _c_variants):
            try:
                check(site, src, engine, items, coverage)
            except Exception:  # noqa: BLE001 - одна сломанная проверка не роняет план: по ней «нет данных»
                coverage.append(_cover(check.__name__, check.__name__, "data", "no_data", "внутренняя ошибка проверки"))
        try:
            links = links_block(site, articles)
            _c_articles(site, articles, src, engine, items, coverage, links)
        except Exception:  # noqa: BLE001
            links = None
            coverage.append(_cover("article_no_inbound", TITLES["article_no_inbound"], "links", "no_data", "внутренняя ошибка проверки"))
    else:
        links = None
        reason = _no_data_reason(crawl)
        for cid, _sev, title, _fix, _fn in audit_pages.PAGE_CHECKS:
            if cid not in PAGE_SKIP:
                coverage.append(_cover(cid, title, "metadata", "no_data", reason))
        for cid in ("canonical_broken", "canonical_other", "redirect_chain", "internal_redirects", "sitemap_errors", "sitemap_noindex",
                    "sitemap_redirects", "not_in_sitemap", "broken_links", "orphans", "deep_pages", "lang_missing", "jsonld_invalid",
                    "structured_org", "dup_host", "dup_slash", "canonical_conflict", "redirect_loop", "no_outgoing_links",
                    "heading_skip", "dup_description", "dup_content", "js_shell", "pages_blocked", "article_no_inbound"):
            coverage.append(_cover(cid, TITLES[cid], "links", "no_data", reason))
    try:
        _c_health(health, engine, items, coverage)
    except Exception:  # noqa: BLE001
        coverage.append(_cover("health", "Данные подключенных источников", "data", "no_data", "внутренняя ошибка проверки"))
    items.sort(key=lambda i: (PRIORITY_RANK[i["priority"]], -i["count"], i["id"]))
    site_status = base.get("site_status")
    status = "ok" if site_status == "ok" and crawl_ok else "no_data"
    reason = None
    if status == "no_data":
        reason = str(probe.get("reason") or _no_data_reason(crawl))[:200] if site_status != "ok" else _no_data_reason(crawl)
    got = len(site.got)
    found = max(int(crawl.get("found") or 0), len(site.pages))
    partial = crawl.get("stop") is not None
    complete_run = status == "ok" and crawl_ok and not partial
    baseline = (site_plan_changes.snapshot(items, coverage, checked_at, site_url, known=[_short(p["url"]) for p in site.pages],
                                           read=[_short(p["url"]) for p in site.got
                                                 if _indexable(p) and not (p.get("truncated") and not p.get("h1"))])
                if complete_run else None)
    for it in items:
        it["prompt"] = agent_prompt(it, site_url)
        it.pop("_keys", None)
    totals = {"items": len(items), "high": sum(1 for i in items if i["priority"] == "high"),
              "medium": sum(1 for i in items if i["priority"] == "medium"), "low": sum(1 for i in items if i["priority"] == "low"),
              "checks": len(coverage), "ok": sum(1 for c in coverage if c["status"] == "ok"),
              "no_data": sum(1 for c in coverage if c["status"] == "no_data")}
    return _clean({"v": VERSION, "status": status, "reason": reason, "site_url": site_url, "engine": engine, "checked_at": checked_at,
                   "built_at": stamp, "crawl": {"checked": got, "found": found, "stop": crawl.get("stop"), "partial": partial,
                                                "skipped_by_robots": int(crawl.get("skipped_by_robots") or 0),
                                                "excluded": int(crawl.get("excluded") or 0),
                                                "unreadable": _unreadable(site),
                                                "offsite": sum(1 for p in site.pages if p.get("status") is None
                                                               and p.get("error") in _OFFSITE_ERRORS),
                                                # для полноты индекса страниц (стратегия): файлы вместо страниц, ссылки
                                                # сверх предела списка, состояние карты сайта; нет поля: неизвестно
                                                "files": crawl.get("files"), "links_dropped": crawl.get("links_dropped"),
                                                "sitemap": crawl.get("sitemap_state")},
                   "items": items, "coverage": coverage, "totals": totals, "groups": GROUPS, "note": NOTE,
                   # сравнение с прошлым полным прогоном дописывает запуск (site_plan_changes.attach); baseline внутренний
                   "changes": None, "baseline": baseline, "links": links,
                   # индекс страниц только по полному или частичному обходу с данными; нет обхода: None («нет данных»)
                   "pages": _pages_index(site) if crawl_ok else None})


def failed(site_url, reason, stamp=None):
    """План, который собрать не удалось: «нет данных» с причиной простыми словами, без технических деталей."""
    return {"v": VERSION, "status": "no_data", "reason": str(reason)[:200], "site_url": site_url, "engine": "unknown",
            "checked_at": None, "built_at": stamp or _iso(datetime.now(UTC)),
            "crawl": {"checked": 0, "found": 0, "stop": None, "partial": False, "skipped_by_robots": 0, "excluded": 0, "unreadable": 0,
                     "offsite": 0, "files": None, "links_dropped": None, "sitemap": None},
            "items": [], "coverage": [], "totals": {"items": 0, "high": 0, "medium": 0, "low": 0, "checks": 0, "ok": 0, "no_data": 0},
            "groups": GROUPS, "note": NOTE, "pages": None, "changes": None, "baseline": None, "links": None}
