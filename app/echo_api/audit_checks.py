"""Отчет бесплатного аудита из результата пробы сайта (решение 59). Чистые функции, сети и базы нет.

Правила честности (AGENTS.md): в отчете только то, что проба увидела, с датой проверки; нет данных = «нет данных»
(статус no_data), не «проблема» и не «в порядке»; позиции, трафик и попадание в ответы нейросетей не обещаются.
Проверки лежат в реестре REGISTRY (id, группа geo или site, вес заметности 1-10, функция с текстом находки и советом);
добавить проверку = написать функцию с декоратором @check. Открытая часть («треть», округление вверх) это самые
заметные находки: проблемы по убыванию веса, затем остальное; состав фиксируется при сборке отчета. Остальное (с пояснением
и что исправить) открывается после заявки. Итоги (число проблем) считаются по всем проверкам.
"""
SLOW_MS = 3000  # главная отвечает дольше: замечание (один запрос с нашего сервера, не замер для людей)
MAX_REDIRECTS_OK = 2
GROUPS = ("geo", "site")  # geo: готовность к нейросетям (без обещаний попадания в ответы); site: сайт целиком для поиска.
# Страницы (группа seo_pages: 14 проверок на страницу из обхода sitemap) считаются отдельно, не реестром сайта.
SHARE_DIV = 3  # открытая часть: треть проверок (округление вверх), самые заметные

OK, PROBLEM, NO_DATA = "ok", "problem", "no_data"


class Entry:
    """Запись реестра: проверка с группой и весом заметности (1-10). Вес решает, какие находки попадут в открытую треть."""

    def __init__(self, cid, group, weight, fn):
        self.id, self.group, self.weight, self.fn = cid, group, weight, fn


REGISTRY: list[Entry] = []


def check(cid, group, weight):
    """Добавить проверку в реестр. fn(результат пробы) -> словарь из _check(); падение fn даст «нет данных», не сбой отчета.
    Состав проверок и веса задает реестр, а не код отчета: новая проверка = одна функция с этим декоратором."""
    if group not in GROUPS or not (1 <= weight <= 10) or any(e.id == cid for e in REGISTRY):
        raise ValueError("проверка %s: группа %s, вес %s или повтор id" % (cid, group, weight))

    def wrap(fn):
        REGISTRY.append(Entry(cid, group, weight, fn))
        return fn

    return wrap


def _check(cid, title, status, summary, detail, fix=None):
    return {"id": cid, "title": title, "status": status, "summary": summary, "detail": detail, "fix": fix}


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
                      "Создать файл robots.txt в корне сайта: правила для служебных разделов и строка Sitemap с адресом карты сайта.")
    if block.get("blocks_all") or block.get("blocks_yandex"):
        who = "всех роботов" if block.get("blocks_all") else "робота Яндекса"
        return _check("robots", title, PROBLEM, "robots.txt закрывает сайт от %s" % who,
                      "В robots.txt для %s стоит запрет на весь сайт (Disallow: /). Страницы не будут "
                      "обходиться и попадать в поиск." % who,
                      "Убрать строку Disallow: / для рабочего сайта. Если сайт еще в разработке, вернуть запрет только на время работ.")
    return _check("robots", title, OK, "robots.txt есть, сайт для роботов не закрыт",
                  "robots.txt найден, запрета на весь сайт нет.")


@check("https", "site", 7)
def check_https(r):
    title = "Защищенное соединение (HTTPS)"
    block = r.get("https")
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
    names = {"wordpress": "WordPress", "tilda": "Тильда", "bitrix": "1С-Битрикс"}
    if value in names:
        return _check("engine", title, OK, "Движок: %s" % names[value], "По признакам в коде страницы это %s." % names[value])
    if value == "unknown":
        return _check("engine", title, NO_DATA, "Нет данных: движок не определен",
                      "Явных признаков известных движков (WordPress, Тильда, Битрикс) не найдено; это не проблема сайта.")
    return _no_data("engine", title, (block or {}).get("reason") if isinstance(block, dict) else None)


def build(probe_result):
    """Результат пробы -> {site_status, checks[полные], preview_ids, totals}. Не бросает исключений на неожиданный вид пробы.
    Состав открытой трети (preview_ids) фиксируется при сборке: позднее изменение весов реестра отчет не перекраивает."""
    r = probe_result if isinstance(probe_result, dict) else {}
    checks = []
    for entry in REGISTRY:
        try:
            c = entry.fn(r)
        except Exception:  # noqa: BLE001 - одна сломанная проверка не должна ронять отчет: «нет данных»
            c = _no_data(entry.id, entry.id, "внутренняя ошибка проверки")
        checks.append(dict(c, id=entry.id, group=entry.group, weight=entry.weight))
    status = r.get("status")
    site_status = status if status in ("ok", "bad_response", "bot_check", "unavailable") else "unavailable"
    ids = preview_ids(checks)
    return {"site_status": site_status, "checks": checks, "preview_ids": ids, "totals": totals(checks, ids)}


def preview_ids(checks):
    """Самые заметные находки: сначала проблемы по убыванию веса, затем в порядке (ok, нет данных) тоже по весу."""
    rank = {PROBLEM: 0, OK: 1, NO_DATA: 2}
    order = sorted(range(len(checks)), key=lambda i: (rank[checks[i]["status"]], -checks[i]["weight"], i))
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
    checks = [{k: c[k] for k in ("id", "group", "title", "status", "summary")} for c in shown]
    return {"checks": checks, "totals": totals(stored["checks"], shown)}


# Проверки, которые дописываются в полный отчет позже (асинхронно); пока в ответе со статусом «готовится». В итоги не входят.
PENDING = ({"id": "ai_mentions", "group": "geo", "title": "Упоминают ли ваш сайт нейросети", "status": "preparing"},)


def full(stored):
    checks = [{k: v for k, v in c.items() if k != "weight"} for c in stored["checks"]]
    return {"checks": checks, "pending": [dict(p) for p in PENDING],
            "totals": totals(stored["checks"], stored["checks"])}
