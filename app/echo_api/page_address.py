"""Адрес страницы: один ключ для Метрики и Search Console (решение по PR, Issue #875).

Одну страницу сервисы отдают разными адресами: с www и без, http и https, с метками рекламы (`?gclid=`, `?srsltid=`), с
якорем. url_key сводит их к одному ключу; google_regex дает фильтр Search Console, который эти адреса не теряет."""
import re
import urllib.parse

# Параметры запроса, которые меняют источник визита, а не страницу: метки кампаний и отметки переходов из поиска и
# рекламы. Остальные параметры (например, ?p=123 у WordPress без ЧПУ) значимы и входят в ключ.
TRACKING_PARAMS = frozenset({"yclid", "ysclid", "gclid", "fbclid", "msclkid", "dclid", "_openstat", "from", "etext",
                             "ybaip", "_ga", "_gl", "openstat", "srsltid", "gad_source", "gbraid", "wbraid"})
TRACKING_PREFIXES = ("utm_", "_ym")
_PCT = re.compile(r"%[0-9a-fA-F]{2}")
_PAGE_URL = re.compile(r"https?://[^\s<>\"'#]{1,400}", re.IGNORECASE)


def _tracking(name: str) -> bool:
    name = name.lower()
    return name.startswith(TRACKING_PREFIXES) or name in TRACKING_PARAMS


def url_key(url: str | None) -> str | None:
    """Ключ страницы: имя сайта без www строчными (кириллица в punycode), путь без %-кодов и косой черты на конце
    (регистр пути сохраняется: пути различают регистр), значимые параметры запроса по алфавиту; схема, порт, метки
    (utm_*, yclid, gclid и другие из TRACKING_PARAMS) и якорь не важны. Так /?p=123 у WordPress без ЧПУ не совпадает с
    главной и с /?p=456."""
    if not isinstance(url, str) or not url.strip():
        return None
    try:
        parts = urllib.parse.urlsplit(url.strip() if "//" in url else "//" + url.strip())
        host = (parts.hostname or "").encode("idna").decode().lower()
    except (ValueError, UnicodeError):
        return None
    if not host:
        return None
    host = host[4:] if host.startswith("www.") else host
    path = urllib.parse.unquote(parts.path or "/").rstrip("/")
    query = sorted((k, v) for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
                   if k and not _tracking(k))
    return host + path + ("?" + urllib.parse.urlencode(query) if query else "")


# одна метка в запросе адреса, как ее пишет Google; имена без учета регистра (как в _tracking)
_TRACK = "(?i:(?:%s)[^=&#]*|%s)(?:=[^&#]*)?" % ("|".join(TRACKING_PREFIXES), "|".join(sorted(TRACKING_PARAMS)))


def in_section(subject: str | None, url: str | None) -> bool:
    """Входит ли адрес в раздел, выбранный в Search Console (https://имя/blog/): Google отдает по нему только адреса
    этого раздела. Ресурс всего сайта и домена (sc-domain:) раздела не задает."""
    if not subject or subject.startswith("sc-domain:"):
        return True
    section, path = (urllib.parse.unquote(urllib.parse.urlsplit(u or "").path) for u in (subject, url))
    return path.startswith(section) or section == "/"


def google_regex(page_url: str, exact: bool = True) -> str | None:
    """Регулярное выражение (RE2) фильтра страницы Search Console: этот адрес с www и без, http и https, с косой чертой
    на конце и без, с якорем (Google отдает такие строки у ссылок на часть страницы). Адрес приводится к виду, в каком
    его хранит Google: кириллическое имя в punycode, путь и запрос с %-кодами (цифры заглавными).
    exact: в запросе кроме значимых параметров самого адреса допускаются только метки (_TRACK): годится для итога по
    одной странице, где строк с адресами в ответе нет. Без exact запрос любой, фильтр короче: строки с адресами после
    чтения сверяются по url_key. None: адрес не подходит (не http(s), пробелы, якорь, слишком длинный)."""
    if not isinstance(page_url, str) or _PAGE_URL.fullmatch(page_url.strip()) is None:
        return None
    try:
        parts = urllib.parse.urlsplit(page_url.strip())
        host = (parts.hostname or "").encode("idna").decode().lower()
        port = parts.port
    except (ValueError, UnicodeError):
        return None
    host = host[4:] if host.startswith("www.") else host
    if not host or parts.username is not None or parts.password is not None:
        return None
    safe = ":/%@!$&'()*+,;=-._~"

    def coded(text: str) -> str:
        return re.escape(_PCT.sub(lambda m: m.group(0).upper(), text))

    path = urllib.parse.quote(parts.path, safe=safe).rstrip("/")
    own = [p for p in parts.query.split("&") if p and not _tracking(urllib.parse.unquote_plus(p.partition("=")[0]))]
    query = coded(urllib.parse.quote("&".join(own), safe=safe + "?"))
    if not exact:
        # у адреса с параметрами (?p=123) хватает первого: порядок и остальное проверит url_key
        first = coded(urllib.parse.quote(own[0], safe=safe + "?")) if own else ""
        tail = r"\?(?:.*&)?%s(?:[&#].*)?" % first if own else r"(?:[?#].*)?"
    elif own:
        tail = r"\?(?:%s&)*%s(?:&%s)*(?:#.*)?" % (_TRACK, query, _TRACK)
    else:
        tail = r"(?:\?%s(?:&%s)*)?(?:#.*)?" % (_TRACK, _TRACK)
    return r"^https?://(?:www\.)?%s%s%s/?%s$" % (re.escape(host), ":%d" % port if port else "", coded(path), tail)
