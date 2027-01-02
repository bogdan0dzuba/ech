"""Сравнение двух прогонов плана оптимизации: что исправлено, что новое, что осталось (Issue #970, решение 982).

Чистые функции, сети и базы нет. Идея из исследования OpenSEO (docs/research/openseo/README.md, пакет П1а; 04-site-audit.md,
строки A14-A19: «сравнения прогонов в коде нет»), своя реализация.

Ключ находки: вид проверки + адрес страницы (у проверок всего сайта адрес пуст). Сравниваются два последних ПОЛНЫХ
прогона по одному адресу сайта. Неполный прогон (обход остановлен, по сайту «нет данных») не сравнивается и прежний полный
не затирает: иначе страницы, которые мы просто не успели увидеть, выглядели бы как «исправлено». Сравниваются только те
виды проверок, у которых в ОБОИХ прогонах был результат (ok или problem): проверка, которой в одном из прогонов не хватило
данных, не дает ни «исправлено», ни «новое».

Хранится компактный срез `baseline` внутри результата плана (отдельной таблицы и миграции нет): виды проверок с заголовками и
адресами проблемных страниц (адреса как в плане, без текста страниц). Срез отдается клиенту только как итог `changes`.
"""
MAX_ADDRS = 300  # адресов одного вида проверки в срезе
MAX_KEYS = 3000  # всего ключей в срезе; больше: срез помечен capped, сравнение «нет данных»
RULES = 3  # номер правил проверки: поднять, когда та же страница стала оцениваться иначе. Срезы разных правил не сравниваются
# проверки, которым нужен robots.txt: сервер его не отдал (403, 429), значит, ни «исправлено», ни «новое» по ним сказать нельзя
FROM_ROBOTS = {"geo_ai_bots", "sitemap"}
MAX_SHOWN = 50  # строк «исправлено» и «новое» в ответе (остальные считаются числом)


def snapshot(items, coverage, checked_at, site_url, known=(), read=()):
    """Срез полного прогона. items: пункты плана с полем `_keys` (все адреса проблемы, не только первые 20).
    known: адреса всех страниц обхода; read: адреса страниц, которые прочитаны (ответ с кодом страницы без защиты и ошибки).
    По ним сравнение отличает «исправлено» от «страница просто не дала данных» (таймаут, 5xx, заглушка защиты)."""
    known, read = sorted({str(a) for a in known}), sorted({str(a) for a in read})
    out, total, capped = {}, len(known) + len(read), False
    for item in items:
        keys = list(item.get("_keys") or [""])  # у находки про весь сайт адресов нет: один пустой ключ, иначе ее не сравнить
        if len(keys) > MAX_ADDRS:
            keys, capped = keys[:MAX_ADDRS], True
        total += len(keys)
        out[item["id"]] = {"title": item["title"], "addrs": sorted(set(keys))}
    if total > MAX_KEYS:
        capped = True
    checked = {c["id"] for c in coverage if c.get("status") in ("ok", "problem")}
    if any(c["id"] == "robots" and c.get("status") == "no_data" for c in coverage):
        checked -= FROM_ROBOTS
    return {"at": checked_at, "site_url": site_url, "rules": RULES, "items": out if not capped else {}, "checked": sorted(checked), "capped": capped,
            "known": known if not capped else [], "read": read if not capped else []}


def compare(old, new):
    """Что изменилось между прежним и новым полным срезом."""
    if old.get("capped") or new.get("capped"):
        return {"status": "no_data", "reason": "Находок слишком много для точного сравнения прогонов", "since": old.get("at")}
    if old.get("rules") != new.get("rules"):
        return {"status": "no_data", "reason": "Проверка стала точнее: сравнение появится после следующей", "since": old.get("at")}
    comparable = set(old.get("checked") or []) & set(new.get("checked") or [])
    fixed, fresh, remaining, unread = [], [], 0, 0
    old_known, old_read = set(old.get("known") or []), set(old.get("read") or [])
    new_read = set(new.get("read") or [])
    for cid in sorted(comparable):
        before = set((old["items"].get(cid) or {}).get("addrs") or [])
        after = set((new["items"].get(cid) or {}).get("addrs") or [])
        remaining += len(before & after)
        for addr in sorted(before - after):
            # страница была в прежнем обходе, а сейчас не прочитана (таймаут, 5xx, защита): не «исправлено», а «нет данных»
            if addr in old_known and addr not in new_read:
                unread += 1
                continue
            fixed.append({"id": cid, "title": (old["items"].get(cid) or {}).get("title") or cid, "address": addr or None})
        for addr in sorted(after - before):
            # страница была в прежнем обходе, но не прочитана: прежнего «в порядке» у нее нет, «новым» не считаем
            if addr in old_known and addr not in old_read:
                unread += 1
                continue
            fresh.append({"id": cid, "title": (new["items"].get(cid) or {}).get("title") or cid, "address": addr or None})
    skipped = len((set(new.get("checked") or []) | set(old.get("checked") or [])) - comparable)
    return {"status": "ok", "reason": None, "since": old.get("at"),
            "counts": {"fixed": len(fixed), "new": len(fresh), "remaining": remaining},
            "fixed": fixed[:MAX_SHOWN], "new": fresh[:MAX_SHOWN], "not_compared": skipped, "unread": unread}


def _no_data(reason, since=None):
    return {"status": "no_data", "reason": reason, "since": since}


def attach(plan, previous):
    """Дописать в только что собранный план `changes` и `baseline`. previous: результат прошлого запуска (или None).
    Полный прогон сравнивается с последним полным срезом по тому же адресу сайта и становится новым срезом. Неполный прогон
    сравнения не получает, а прежний срез переносит дальше (следующий полный прогон сравнится с ним)."""
    if not isinstance(plan, dict):
        return plan
    old = previous.get("baseline") if isinstance(previous, dict) and isinstance(previous.get("baseline"), dict) else None
    if old is not None and old.get("site_url") != plan.get("site_url"):
        old = None  # адрес сайта сменился: прежний срез относится к другому сайту
    new = plan.get("baseline") if isinstance(plan.get("baseline"), dict) else None
    if new is None:
        plan["baseline"] = old
        plan["changes"] = _no_data("Обход неполный или не удался: прогон не сравнивается, чтобы не принять невиденное за исправленное",
                                   old.get("at") if old else None)
    elif old is None:
        plan["changes"] = _no_data("Это первый полный прогон по этому адресу: сравнивать пока не с чем")
    else:
        plan["changes"] = compare(old, new)
    return plan


INTERNAL = ("baseline", "links", "retries")


def public(plan):
    """План для ответа клиенту: без внутреннего среза и счета повторов (они нужны следующему прогону) и без блока входящих ссылок (его читает
    админка, Issue #971)."""
    if isinstance(plan, dict) and any(k in plan for k in INTERNAL):
        plan = {k: v for k, v in plan.items() if k not in INTERNAL}
    return plan
