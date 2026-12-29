"""Отчет бесплатного аудита из результата пробы сайта (решение 59). Чистые функции, сети и базы нет.

Правила честности (AGENTS.md): в отчете только то, что проба увидела, с датой проверки; нет данных = «нет данных»
(статус no_data), не «проблема» и не «в порядке»; позиции, трафик и попадание в ответы нейросетей не обещаются.
Проверки лежат в реестре REGISTRY (id, группа geo или site, вес заметности 1-10, функция с текстом находки и советом);
добавить проверку = написать функцию с декоратором @check. Открытая часть («треть», округление вверх) это самые
заметные находки: проблемы (ошибки раньше предупреждений), затем остальное; состав фиксируется при сборке отчета. Остальное (с пояснением
и что исправить) открывается после заявки. Итоги (число проблем) считаются по всем проверкам.
"""
from echo_api import audit_pages  # noqa: E402
from echo_api.robots_txt import ANSWER_BOTS, TRAINING_BOTS  # noqa: E402

SLOW_MS = 3000  # главная отвечает дольше: замечание (один запрос с нашего сервера, не замер для людей)
MAX_REDIRECTS_OK = 2
GROUPS = ("geo", "site")  # geo: готовность к нейросетям (без обещаний попадания в ответы); site: сайт целиком для поиска.
# Страницы (группа seo_pages: 14 проверок на страницу из обхода) считаются отдельно, не реестром сайта.
SHARE_DIV = 3  # открытая часть: треть проверок (округление вверх), самые заметные

OK, PROBLEM, NO_DATA = "ok", "problem", "no_data"


class Entry:
    """Запись реестра: проверка с группой и весом заметности (1-10). Вес решает, какие находки попадут в открытую треть."""

    def __init__(self, cid, group, weight, fn, needs_crawl=False):
        self.id, self.group, self.weight, self.fn, self.needs_crawl = cid, group, weight, fn, needs_crawl


REGISTRY: list[Entry] = []


def check(cid, group, weight, needs_crawl=False):
    """Добавить проверку в реестр. fn(результат пробы) -> словарь из _check(); падение fn даст «нет данных», не сбой отчета.
    Состав проверок и веса задает реестр, а не код отчета: новая проверка = одна функция с этим декоратором.
    needs_crawl: проверке нужен обход страниц; без обхода (crawl=None) она в отчет не входит."""
    if group not in GROUPS or not (1 <= weight <= 10) or any(e.id == cid for e in REGISTRY):
        raise ValueError("проверка %s: группа %s, вес %s или повтор id" % (cid, group, weight))

    def wrap(fn):
        REGISTRY.append(Entry(cid, group, weight, fn, needs_crawl))
        return fn

    return wrap


def _check(cid, title, status, summary, detail, fix=None, severity=None):
    """severity (error, warning, info) только у проблемы; не задана: по весу проверки (см. build)."""
    return {"id": cid, "title": title, "status": status, "summary": summary, "detail": detail, "fix": fix,
            "severity": severity}


def _no_data(cid, title, reason):
    reason = (reason or "Проверка не дала данных")[:200]
    return _check(cid, title, NO_DATA, "Нет данных: %s" % reason,
                  "Эту проверку сервер выполнить не смог: %s. Это не значит, что с сайтом все в порядке или все плохо." % reason)


def _is_ok(block):
    return isinstance(block, dict) and block.get("status") == "ok"


@check("robots", "site", 10)
def check_robots(r):
    title = "Сайт открыт для поисковых роботов (robots.txt)"
    block = r.get("robots")
    if not _is_ok(block):
        return _no_data("robots", title, (block or {}).get("reason") if isinstance(block, dict) else None)
    if block.get("exists") is False:
        return _check("robots", title, PROBLEM, "Файла robots.txt нет",
                      "По адресу /robots.txt файла нет. Роботы ходят по сайту без подсказок, а адрес карты сайта им "
                      "сообщить негде.",
                      "Создать файл robots.txt в корне сайта: правила для служебных разделов и строка Sitemap с адресом карты сайта.",
                      severity="warning")
    who = ("Яндекса и Google" if block.get("blocks_all") else "Яндекса" if block.get("blocks_yandex") else
           "Google" if block.get("blocks_google") else None)
    if who:
        return _check("robots", title, PROBLEM, "robots.txt закрывает сайт от %s" % who,
                      "В robots.txt роботам %s запрещен весь сайт (Disallow: /). Страницы, которые не открыты отдельной "
                      "строкой Allow, поиск не читает." % who,
                      "Убрать строку Disallow: / для рабочего сайта. Если сайт еще в разработке, вернуть запрет только на время работ.")
    return _check("robots", title, OK, "robots.txt есть, поиску сайт не закрыт",
                  "robots.txt найден, запрета на весь сайт для роботов Яндекса и Google нет.")


# чем плох сертификат (site_probe.CERT_PROBLEMS): важность, находка, что видит человек, что исправить
CERTS = {
    "expired": ("error", "Сертификат сайта просрочен", "Срок сертификата вышел или еще не наступил: браузеры показывают "
                "предупреждение вместо сайта.", "Продлить сертификат у хостинга и включить автоматическое продление."),
    "self_signed": ("error", "Сертификат сайта самодельный", "Сертификат выпустил сам сервер, а не удостоверяющий центр: "
                    "браузеры показывают предупреждение вместо сайта.",
                    "Поставить сертификат удостоверяющего центра, у хостинга он обычно бесплатный."),
    "name": ("error", "Сертификат выпущен на другой адрес", "В сертификате указан не этот адрес сайта: браузеры показывают "
             "предупреждение вместо сайта.", "Выпустить сертификат на этот адрес, с www и без."),
    "untrusted": ("warning", "Сертификату доверяют не все браузеры", "Проверить сертификат до конца не удалось. Так бывает, "
                  "когда сервер не отдает промежуточный сертификат или сертификат выпущен российским удостоверяющим центром: "
                  "часть браузеров сайт откроет, часть покажет предупреждение.",
                  "Попросить хостинг установить полную цепочку сертификатов или сертификат, который принимают все браузеры."),
}


@check("https", "site", 7)
def check_https(r):
    title = "Защищенное соединение (HTTPS)"
    block = r.get("https")
    if r.get("tls") in CERTS:  # известно и тогда, когда сам сайт из-за этого не открылся
        severity, found, why, fix = CERTS[r["tls"]]
        return _check("https", title, PROBLEM, found, why, fix, severity=severity)
    if not _is_ok(block):
        return _no_data("https", title, (block or {}).get("reason") if isinstance(block, dict) else None)
    if not block.get("final_https"):
        return _check("https", title, PROBLEM, "Сайт открывается без HTTPS",
                      "Итоговый адрес главной начинается с http://, соединение не защищено. Браузеры помечают такие "
                      "сайты как небезопасные.",
                      "Подключить сертификат (у хостинга он обычно бесплатный) и включить переадресацию с http на https.")
    redirects = block.get("http_redirects_to_https")
    if redirects is False:
        return _check("https", title, PROBLEM, "Адрес с http не переводит на https",
                      "Сайт работает по https, но по адресу с http:// остается отдельная версия без переадресации: "
                      "у одной страницы два адреса.",
                      "Включить постоянную переадресацию (301) со всех адресов http:// на https://.")
    if redirects is None:
        return _check("https", title, NO_DATA, "Нет данных: переадресацию с http проверить не удалось",
                      "Главная открывается по https, но проверка адреса с http:// данных не дала (%s). Это не значит, "
                      "что переадресации нет." % (block.get("http_note") or "нет данных"))
    return _check("https", title, OK, "HTTPS работает, http переводит на https", "Главная открывается по https, "
                  "адрес с http:// переадресует на https.")


@check("sitemap", "site", 6)
def check_sitemap(r):
    title = "Карта сайта (sitemap)"
    block = r.get("sitemap")
    if not _is_ok(block):
        return _no_data("sitemap", title, (block or {}).get("reason") if isinstance(block, dict) else None)
    if block.get("exists") is False:
        return _check("sitemap", title, PROBLEM, "Карта сайта не найдена",
                      "Ни в robots.txt, ни по адресу /sitemap.xml карты сайта нет. Роботам сложнее найти все страницы.",
                      "Сформировать sitemap.xml (в большинстве движков это плагин или настройка), указать его в robots.txt "
                      "строкой Sitemap и добавить в Яндекс Вебмастер.")
    count = block.get("entries")
    tail = " Записей в файле: %s." % count if isinstance(count, int) else ""
    return _check("sitemap", title, OK, "Карта сайта найдена", "Карта сайта: %s.%s" % (block.get("url") or "найдена", tail))


@check("noindex", "site", 10)
def check_noindex(r):
    title = "Главная не закрыта от индексации (noindex)"
    block = r.get("noindex")
    if not _is_ok(block):
        return _no_data("noindex", title, (block or {}).get("reason") if isinstance(block, dict) else None)
    if block.get("noindex"):
        return _check("noindex", title, PROBLEM, "Главная закрыта от индексации (noindex)",
                      "В коде или заголовках главной найден запрет индексации. Поисковики не покажут страницу в результатах.",
                      "Убрать метатег robots со значением noindex (и заголовок X-Robots-Tag), если сайт должен быть в поиске.")
    return _check("noindex", title, OK, "Запрета индексации на главной не найдено",
                  "В коде и заголовках главной запрета индексации (noindex) нет.")


@check("metrika", "site", 4)
def check_metrika(r):
    title = "Счетчик Яндекс Метрики"
    block = r.get("metrika")
    if not isinstance(block, dict) or block.get("status") not in ("found", "not_found_in_html", "not_determined"):
        return _no_data("metrika", title, (block or {}).get("reason") if isinstance(block, dict) else None)
    if block["status"] == "found":
        if set(block.get("ids") or []) <= set(block.get("inactive") or []) and block.get("ids"):
            return _no_data("metrika", title, "номер счетчика есть в коде, но работающего скрипта с ним на "
                            "странице не видно: так бывает при включении после согласия посетителя или если счетчик отключен")
        ids = ", ".join(str(i) for i in (block.get("ids") or [])[:5])
        return _check("metrika", title, OK, "Счетчик Метрики найден", "Номера счетчиков в коде главной: %s." % ids)
    if block["status"] == "not_determined":
        return _no_data("metrika", title, block.get("reason") or "счетчик может быть внутри тег-менеджера")
    return _check("metrika", title, NO_DATA, "Нет данных: в коде главной счетчика нет",
                  "В коде главной счетчика Метрики не найден. Скрипты, которые подгружаются отдельно, проверка не видит, "
                  "поэтому это не доказывает, что счетчика нет. Если его действительно нет: создать счетчик в Яндекс "
                  "Метрике и установить на все страницы.")


@check("response", "site", 8)
def check_response(r):
    title = "Главная отвечает без ошибок"
    block = r.get("response")
    if not isinstance(block, dict) or not isinstance(block.get("status"), int):
        return _no_data("response", title, r.get("reason"))
    code, chain = block["status"], block.get("redirects") or []
    if code in (401, 403, 429):  # так отвечают защита от ботов и WAF: людям сайт может открываться
        return _no_data("response", title, "сервер ответил нашему роботу кодом %d (возможно, защита от ботов)" % code)
    if code >= 400:
        return _check("response", title, PROBLEM, "Главная отвечает ошибкой %d" % code,
                      "При запросе главной сервер сайта ответил кодом %d." % code,
                      "Открыть главную из разных сетей и устройств; если ошибка повторяется, обратиться к хостингу или разработчику.")
    if len(chain) > MAX_REDIRECTS_OK:
        return _check("response", title, PROBLEM, "Длинная цепочка переадресаций (%d)" % len(chain),
                      "Чтобы открыть главную, нужно пройти %d переадресаций подряд." % len(chain),
                      "Сократить цепочку до одной переадресации сразу на итоговый адрес.")
    return _check("response", title, OK, "Главная отвечает (код %d)" % code,
                  "Код ответа главной: %d, переадресаций: %d." % (code, len(chain)))


@check("speed", "site", 5)
def check_speed(r):
    title = "Скорость ответа главной"
    block = r.get("response")
    if not isinstance(block, dict) or not isinstance(block.get("elapsed_ms"), int) or block.get("status", 500) >= 400:
        return _no_data("speed", title, r.get("reason") or "главная не открылась")
    ms = block["elapsed_ms"]
    note = "Один запрос с нашего сервера, это не замер для посетителей."
    if ms > SLOW_MS:
        return _check("speed", title, PROBLEM, "Главная отвечает медленно (%.1f с)" % (ms / 1000),
                      "Ответ главной занял %.1f с. %s" % (ms / 1000, note),
                      "Проверить хостинг, кеширование и размер страницы; сверить результат с замером Яндекс Метрики или PageSpeed.")
    return _check("speed", title, OK, "Главная отвечает быстро (%.1f с)" % (ms / 1000),
                  "Ответ главной занял %.1f с. %s" % (ms / 1000, note))


@check("engine", "site", 1)
def check_engine(r):
    title = "Движок сайта"
    block = r.get("engine")
    value = block.get("value") if isinstance(block, dict) else None
    names = {"wordpress": "WordPress", "tilda": "Тильда", "bitrix": "1С-Битрикс", "static": "сайт из файлов (статический генератор)"}
    if value in names:
        return _check("engine", title, OK, "Движок: %s" % names[value], "По признакам в коде страницы это %s." % names[value])
    if value == "unknown":
        return _check("engine", title, NO_DATA, "Нет данных: движок не определен",
                      "Явных признаков известных движков (WordPress, Тильда, Битрикс) не найдено; это не проблема сайта.")
    return _no_data("engine", title, (block or {}).get("reason") if isinstance(block, dict) else None)


# ---------------------------------------------------------------- GEO: факты о доступности и разметке (решение 71)
# Без обещаний попасть в ответы нейросетей. llms.txt не проверяется: это не инструмент продвижения (Issue 200).

def _crawl_ok(r):
    c = r.get("crawl")
    return c if isinstance(c, dict) and c.get("status") == "ok" and c.get("pages") else None


def _home(c):
    p = c["pages"][0]
    return p if isinstance(p.get("status"), int) and p["status"] < 400 else None


def _geo_no_data(cid, title, r):
    c = r.get("crawl") if isinstance(r.get("crawl"), dict) else {}
    return _no_data(cid, title, c.get("reason") or "страницы сайта не удалось получить")


@check("geo_ai_bots", "geo", 9, needs_crawl=True)
def check_geo_ai_bots(r):
    title = "Сайт открыт для нейросетей (robots.txt)"
    c = r.get("crawl") if isinstance(r.get("crawl"), dict) else {}
    robots = c.get("robots") if isinstance(c.get("robots"), dict) else {}
    if robots.get("status") != "ok":
        return _no_data("geo_ai_bots", title, "robots.txt не удалось прочитать")
    ai = robots.get("ai") or {}
    closed = [ANSWER_BOTS[b] for b in ai.get("blocked") or []]
    if closed:
        names = ", ".join(closed)
        return _check("geo_ai_bots", title, PROBLEM, "robots.txt закрывает сайт от нейросетей: %s" % names,
                      "В robots.txt роботам этих нейросетей запрещен весь сайт (%s). Они не прочитают страницы и не сошлются на них "
                      "в ответах. Если запрет сделан намеренно, это ваше решение." % names,
                      "Если сайт должен появляться в ответах нейросетей, открыть их роботов: %s." %
                      ", ".join(ai["blocked"]), severity="warning")
    training = [TRAINING_BOTS[b] for b in ai.get("training") or []]
    note = (" Закрыты только роботы, которые собирают тексты для обучения моделей (%s): на ответы со ссылками это не влияет."
            % ", ".join(training) if training else "")
    return _check("geo_ai_bots", title, OK, "Нейросетям сайт в robots.txt не закрыт",
                  "Роботам, которые ищут ответы для людей (%s), запрета на весь сайт нет.%s" %
                  (", ".join(ANSWER_BOTS.values()), note))


@check("geo_text_in_html", "geo", 8, needs_crawl=True)
def check_geo_text(r):
    title = "Текст главной есть в коде страницы"
    c = _crawl_ok(r)
    home = _home(c) if c else None
    if home is None:
        return _geo_no_data("geo_text_in_html", title, r)
    words = home.get("words", 0)
    if words < 60 and home.get("truncated"):
        return _no_data("geo_text_in_html", title, "главная слишком большая, прочитано только ее начало")
    if words < 60:
        return _check("geo_text_in_html", title, PROBLEM, "В коде главной мало текста (%d слов)" % words,
                      "В исходном коде главной около %d слов видимого текста. Если остальное подгружается скриптами, "
                      "многие роботы, в том числе ИИ-роботы, его не увидят." % words,
                      "Проверить, что основной текст главной (кто вы, что и для кого делаете) есть в коде страницы, а не только "
                      "появляется после работы скриптов.", severity="warning")
    return _check("geo_text_in_html", title, OK, "Текст главной есть в коде (%d слов)" % words,
                  "В исходном коде главной около %d слов видимого текста." % words)


@check("geo_structured_data", "geo", 7, needs_crawl=True)
def check_geo_markup(r):
    title = "Разметка schema.org на главной"
    c = _crawl_ok(r)
    home = _home(c) if c else None
    if home is None:
        return _geo_no_data("geo_structured_data", title, r)
    types = home.get("ld_types") or []
    if types or home.get("microdata"):
        what = ", ".join(types[:5]) if types else "микроразметка"
        return _check("geo_structured_data", title, OK, "Разметка найдена: %s" % what,
                      "На главной есть разметка schema.org (%s): она помогает роботам понять, что за организация или товар на странице." % what)
    return _check("geo_structured_data", title, PROBLEM, "Разметки schema.org на главной нет",
                  "В коде главной не найдено ни JSON-LD, ни микроразметки schema.org. Роботам приходится догадываться, "
                  "что за организация, товар или услуга описаны на странице.",
                  "Добавить JSON-LD с типом Organization (или LocalBusiness) и сведениями о компании; для статей, товаров "
                  "и вопросов-ответов использовать подходящие типы.", severity="warning")


@check("geo_structure", "geo", 5, needs_crawl=True)
def check_geo_structure(r):
    title = "Структура заголовков страниц"
    c = _crawl_ok(r)
    pages = [p for p in (c or {}).get("pages", []) if audit_pages._ok_page(p) and not p.get("js_shell")]
    if not pages:
        return _geo_no_data("geo_structure", title, r)
    good = sum(1 for p in pages if p.get("h1") and p.get("h2"))
    share = good / len(pages)
    if len(pages) >= 2 and share < 0.5:
        return _check("geo_structure", title, PROBLEM, "У %d из %d страниц нет четкой структуры заголовков" % (len(pages) - good, len(pages)),
                      "Страницы с заголовком h1 и подзаголовками h2 понятнее и роботам, и нейросетям: из них проще взять ответ на вопрос. "
                      "Такая структура есть у %d из %d проверенных страниц." % (good, len(pages)),
                      "Выделять тему страницы заголовком h1, разделы подзаголовками h2, вопросы клиентов отдельными заголовками.",
                      severity="info")
    return _check("geo_structure", title, OK, "Структура заголовков есть у %d из %d страниц" % (good, len(pages)),
                  "Страниц с заголовком h1 и подзаголовками h2: %d из %d проверенных." % (good, len(pages)))


@check("geo_contacts", "geo", 4, needs_crawl=True)
def check_geo_contacts(r):
    title = "Контакты компании на сайте"
    c = _crawl_ok(r)
    home = _home(c) if c else None
    if home is None:
        return _geo_no_data("geo_contacts", title, r)
    if home.get("contacts"):
        return _check("geo_contacts", title, OK, "Телефон или почта есть на главной",
                      "На главной есть телефон или почта: ссылкой, текстом или в разметке.")
    other = next((p for p in c["pages"] if audit_pages._has_html(p) and p.get("contacts")), None)
    if other:
        return _check("geo_contacts", title, OK, "Телефон или почта есть на странице %s" % audit_pages._short_path(other["url"]),
                      "На главной контактов в коде нет, но они есть на другой странице сайта.")
    if home.get("js_shell"):
        return _no_data("geo_contacts", title, "содержимое главной создает скрипт, робот его не видит")
    return _check("geo_contacts", title, PROBLEM, "Контактов на проверенных страницах не найдено",
                  "На проверенных страницах нет телефона и почты ни ссылкой, ни текстом, ни в разметке. Нейросети и поиск реже "
                  "берут сведения о компании, которые нельзя проверить.",
                  "Добавить на главную телефон и почту ссылками (tel:, mailto:) и контакты в разметке Organization.",
                  severity="info")


def build(probe_result, crawl=None, final=True):
    """Результат пробы (и обхода страниц, если он был) -> {site_status, checks[полные], preview_ids, totals, pages, final}.
    Не бросает исключений на неожиданный вид пробы. crawl=None: обход не запускался, проверки GEO и страницы не входят
    (старые отчеты и первый этап: проверки сайта готовы раньше страниц); crawl любого вида (даже «нет данных») добавляет
    проверки GEO, у которых при отсутствии данных честный статус no_data. final=False: страницы еще проверяются.
    Состав открытой трети (preview_ids) фиксируется при сборке: позднее изменение весов реестра отчет не перекраивает."""
    r = dict(probe_result) if isinstance(probe_result, dict) else {}
    if crawl is not None:
        r["crawl"] = crawl if isinstance(crawl, dict) else {"status": "no_data", "reason": "обход не выполнен"}
    checks = []
    for entry in REGISTRY:
        if entry.needs_crawl and crawl is None:
            continue
        try:
            c = entry.fn(r)
        except Exception:  # noqa: BLE001 - одна сломанная проверка не должна ронять отчет: «нет данных»
            c = _no_data(entry.id, entry.id, "внутренняя ошибка проверки")
        c = dict(c, id=entry.id, group=entry.group, weight=entry.weight)
        c["severity"] = (c.get("severity") or audit_pages.severity_of_weight(entry.weight)) if c["status"] == PROBLEM else None
        checks.append(c)
    status = r.get("status")
    site_status = status if status in ("ok", "bad_response", "bot_check", "unavailable") else "unavailable"
    ids = preview_ids(checks)
    return {"v": 2, "site_status": site_status, "checks": checks, "preview_ids": ids, "totals": totals(checks, ids),
            "pages": audit_pages.build_pages(crawl) if crawl is not None else None, "final": bool(final),
            **({"activity": crawl["activity"]} if isinstance(crawl, dict) and "activity" in crawl else {})}


def preview_ids(checks):
    """Самые заметные находки: сначала проблемы (ошибки раньше предупреждений, при равенстве по весу), затем в порядке и
    нет данных по весу."""
    rank = {PROBLEM: 0, OK: 1, NO_DATA: 2}
    order = sorted(range(len(checks)), key=lambda i: (rank[checks[i]["status"]], audit_pages.SEV_RANK.get(checks[i].get("severity"), 0),
                                                      -checks[i]["weight"], i))
    count = -(-len(checks) // SHARE_DIV)
    return [checks[i]["id"] for i in order[:count]]


def totals(checks, shown_ids):
    def count(items, status=None):
        return sum(1 for c in items if status is None or c["status"] == status)

    groups = {g: {"checks": count(items), "problems": count(items, PROBLEM)}
              for g in GROUPS if (items := [c for c in checks if c["group"] == g])}
    return {
        "checks": len(checks), "ok": count(checks, OK), "problems": count(checks, PROBLEM),
        "no_data": count(checks, NO_DATA), "shown": len(shown_ids), "hidden": len(checks) - len(shown_ids),
        "groups": groups,
    }


def preview(stored):
    """Открытая треть: самые заметные проверки без пояснений и советов + итоги по всем проверкам."""
    by_id = {c["id"]: c for c in stored["checks"]}
    shown = [by_id[i] for i in stored["preview_ids"] if i in by_id]
    checks = [{k: c.get(k) for k in ("id", "group", "title", "status", "summary", "severity")} for c in shown]
    return {"checks": checks, "totals": totals(stored["checks"], shown)}


def full(stored):
    checks = [{k: v for k, v in c.items() if k != "weight"} for c in stored["checks"]]
    return {"checks": checks, "pending": [],  # поле договора: сайт и кабинет его читают, отложенных проверок нет
            "totals": totals(stored["checks"], stored["checks"])}


def pages(stored, is_full):
    """Блок «страницы» ответа (контракт v2) или None, если обход не запускался."""
    return audit_pages.pages_view(stored.get("pages"), is_full)


def summary(stored, is_full):
    """Сводка ответа (контракт v2): оценки SEO и GEO с составом, число ошибок и предупреждений, главное, что мешает.
    Оценки и числа считаются по всем проверкам и страницам; «главное, что мешает» берется только из того, что показывается
    посетителю (в открытой части скрытые проверки и страницы не раскрываются)."""
    checks = stored["checks"]
    block = stored.get("pages")
    shown_ids = {c["id"] for c in checks} if is_full else set(stored["preview_ids"])
    pv = audit_pages.pages_view(block, is_full)
    return {
        "scores": {"seo": audit_pages.seo_score(checks, block), "geo": audit_pages.geo_score(checks)},
        "counts": audit_pages.counts(checks, block),
        "top_problems": audit_pages.top_problems([c for c in checks if c["id"] in shown_ids], (pv or {}).get("issues", [])),
        "note": audit_pages.NOTE,
        "final": bool(stored.get("final", True)),
    }
