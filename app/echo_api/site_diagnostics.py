"""Подсказки по публичной пробе сайта. Наличие кода не доказывает доступ к сервису."""

import datetime as dt

from echo_api import site_probe

MAX_AGE = dt.timedelta(hours=24)


def _same_site(result, url):
    try:
        asked = site_probe.parse_url(url)[1]
        final = site_probe.parse_url(result.get("final_url"))[1]
        return final in site_probe.site_hosts(asked)
    except (site_probe.ProbeError, TypeError, ValueError):
        return False


def diagnose(result, url):
    """Только публичные признаки. Права и работу сервисов подтверждает отдельная проверка подключения."""
    items = {}

    def add(key, state, action, message):
        items[key] = {"state": state, "action": action, "message": message}

    usable = result.get("status") == "ok" and _same_site(result, url)
    if not usable:
        for key in (
            "engine",
            "metrika",
            "ga4",
            "tag_manager",
            "verification",
            "google_search_console",
            "yandex_webmaster",
            "blog",
            "https",
            "indexing",
            "sitemap",
        ):
            add(key, "unknown", "retry_probe", "Не удалось проверить этот сайт. Повторите проверку.")
        return items

    engine = (result.get("engine") or {}).get("value")
    if engine in ("wordpress", "tilda", "bitrix", "static"):
        add("engine", "detected_access_required", "request_site_access", "Проверьте доступ к сайту перед настройкой.")
    else:
        add("engine", "unknown", "identify_site_platform", "Уточните у разработчика, как устроен сайт.")

    for key, field in (("metrika", "metrika"), ("ga4", "ga4")):
        status = (result.get(field) or {}).get("status")
        if status == "found":
            add(
                key,
                "detected_access_required",
                "connect_existing",
                "Код найден на сайте. Подключите существующий ресурс и проверьте поступление данных.",
            )
        elif status == "not_found_in_html":
            add(
                key,
                "not_detected",
                "check_existing",
                "В коде главной не нашли. Проверьте существующие ресурсы перед созданием нового.",
            )
        else:
            add(
                key,
                "unknown",
                "check_existing",
                "По публичному коду определить не удалось. Проверьте существующие ресурсы с доступом.",
            )

    managers = (result.get("metrika") or {}).get("tag_managers") or []
    if managers:
        add(
            "tag_manager",
            "detected_access_required",
            "check_tag_manager",
            "Найден диспетчер тегов. Проверьте настроенные в нем счетчики с доступом.",
        )
    else:
        add(
            "tag_manager",
            "unknown",
            "check_tag_manager",
            "Наличие диспетчера тегов по публичному коду не подтверждено.",
        )

    verification = result.get("verification")
    if isinstance(verification, dict) and any(v is True for v in verification.values()):
        add(
            "verification",
            "detected_access_required",
            "check_ownership",
            "Метатег найден. Проверьте подтверждение прав в подключенном аккаунте.",
        )
    else:
        add(
            "verification",
            "unknown",
            "check_ownership",
            "Проверьте права в сервисах для вебмастеров. По метатегам их наличие не определить.",
        )

    for key, provider in (("google_search_console", "google"), ("yandex_webmaster", "yandex")):
        if isinstance(verification, dict) and verification.get(provider) is True:
            add(
                key,
                "detected_access_required",
                "check_ownership",
                "Метатег найден. Проверьте права в подключенном аккаунте.",
            )
        elif isinstance(verification, dict) and verification.get(provider) is False:
            add(key, "not_detected", "check_ownership", "Метатег не найден. Права могли подтвердить другим способом.")
        else:
            add(key, "unknown", "check_ownership", "Проверьте права в подключенном аккаунте.")

    blog = (result.get("blog") or {}).get("status")
    if blog in ("found", "subdomain_found"):
        add(
            "blog",
            "detected_access_required",
            "check_publishing",
            "Есть признаки блога. Проверьте возможность публикации и доступ к нему.",
        )
    else:
        add(
            "blog",
            "unknown" if blog != "none" else "not_detected",
            "check_publishing",
            "Проверьте способ публикации с владельцем сайта или разработчиком.",
        )

    https = result.get("https") or {}
    if https.get("final_https") is True:
        add("https", "detected", None, "Главная открывается по HTTPS.")
    elif https.get("final_https") is False:
        add("https", "needs_setup", "enable_https", "Попросите администратора включить HTTPS.")
    else:
        add("https", "unknown", "retry_probe", "Проверка HTTPS не завершена.")

    noindex = result.get("noindex") or {}
    robots = result.get("robots") or {}
    if noindex.get("noindex") is True or any(robots.get(k) for k in ("blocks_all", "blocks_yandex", "blocks_google")):
        add(
            "indexing",
            "needs_setup",
            "review_indexing",
            "Есть запрет индексации. Проверьте с владельцем, должен ли сайт быть открытым для поиска.",
        )
    elif (
        noindex.get("status") == "ok"
        and robots.get("status") == "ok"
        and not robots.get("truncated")
        and not (result.get("response") or {}).get("truncated")
    ):
        add("indexing", "detected", None, "На главной не нашли общего запрета индексации.")
    else:
        add("indexing", "unknown", "retry_probe", "Не удалось полностью проверить индексацию.")

    sitemap = result.get("sitemap") or {}
    if sitemap.get("status") == "ok" and sitemap.get("exists") is True:
        add("sitemap", "detected", None, "Карта сайта найдена.")
    elif sitemap.get("status") == "ok" and sitemap.get("exists") is False:
        add("sitemap", "not_detected", "prepare_sitemap", "Карту сайта не нашли. Проверьте ее настройку.")
    else:
        add("sitemap", "unknown", "retry_probe", "Карту сайта не удалось проверить.")
    return items


def freshness(checked_at, now=None):
    """Срок отсчитывается от исходной пробы, включая копии из кеша."""
    try:
        checked = dt.datetime.strptime(checked_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
        age = (now or dt.datetime.now(dt.timezone.utc)) - checked
    except (TypeError, ValueError):
        return "unknown"
    if age < dt.timedelta(0):
        return "unknown"
    return "stale" if age >= MAX_AGE else "fresh"


def with_freshness(view):
    """Старые результаты без диагностики остаются читаемыми. Для устаревших сначала нужна новая проба."""
    view = dict(view)
    state = freshness(view.get("checked_at"))
    view["freshness"] = state
    if state != "fresh" or not isinstance(view.get("diagnostics"), dict):
        view["next_action"] = "retry_probe"
        view["diagnostics_current"] = False
    else:
        view["diagnostics_current"] = True
        view["next_action"] = None
    return view
