"""Подключение WordPress кнопкой «Разрешить» (Issue #129, решение 125): встроенная страница
`wp-admin/authorize-application.php`.

Порядок: кабинет просит у сервера адрес (POST /api/connections/wordpress/authorize), сервер сам находит страницу
«Разрешить» на сайте клиента, строит адрес с подписанным state и отдает его кабинету; клиент нажимает «Разрешить»
на своем сайте, WordPress возвращает браузер на наш callback с логином и паролем приложения в строке запроса
(так задумано механизмом).

Здесь только чистая логика без обращений к сети и базе: проверка найденного адреса, адреса возврата, сверка адреса сайта
из ответа WordPress и состояние state. Маршруты и обращения к сайту: wp_routes.py, wp_credentials.py.

Защита:
- адрес страницы «Разрешить» принимается только https, без логина и параметров, на том же хосте, что сайт клиента,
  и ровно по пути `<подкаталог установки>/wp-admin/authorize-application.php`: чужой хост из ответа сайта не годится;
- state подписан тем же ключом, что вход через Яндекс и Google (OAUTH_STATE_KEY), привязан к клиенту, адресу WordPress
  (хост и подкаталог) и сессии, живет 10 минут и одноразовый (таблица oauth_nonce), nonce дополнительно лежит в cookie;
- адрес сайта из ответа WordPress сверяется с адресом из state (хост и подкаталог).
"""
from urllib.parse import urlencode, urlsplit

from echo_api import attempts

APP_NAME = "Echo AI"
# постоянный идентификатор приложения: WordPress только группирует по нему пароли приложения в профиле; каждый вход
# через «Разрешить» создает новый пароль, поэтому прежний пароль после замены отзывает wp_credentials.connect
APP_ID = "6c1f0a52-8d3e-4b7a-9e24-5a1c7d93b0f8"
REF_PREFIX = "wp|"  # client_ref в state: подключение WordPress, не вход, не Яндекс и не Google
CALLBACK_PATH = "/api/connections/wordpress/callback"
COOKIE_PATH = "/api/connections/wordpress"
NONCE_COOKIE = "echo_wp_nonce"
LINK_PREFIX = "wplink|"  # то же по ссылке, без входа в кабинет
LINK_COOKIE = "echo_wp_link_nonce"
AUTHORIZE_FILE = "/wp-admin/authorize-application.php"
PLUGIN_FILE = "/wp-admin/options-general.php"  # страница настроек плагина Echo AI Connect (решение 1325)


def ref(client_id, wp_url: str, attempt: int) -> str:
    """client_ref в state: клиент, номер попытки (`attempts`) и адрес WordPress (https://хост[/подкаталог]) без запроса
    и якоря."""
    return "%s%s|%d|%s" % (REF_PREFIX, client_id, attempt, wp_url)


def _parse(value, prefix: str) -> tuple[str, str, int] | None:
    if not isinstance(value, str) or not value.startswith(prefix):
        return None
    parts = value[len(prefix):].split("|", 2)
    if len(parts) != 3 or not all(parts):
        return None
    attempt = attempts.number(parts[1])
    return None if attempt is None else (parts[0], parts[2], attempt)


def parse_ref(value) -> tuple[str, str, int] | None:
    """(id клиента, адрес WordPress, номер попытки) из ref до проверки подписи: только чтобы выбрать клиента.
    Проверку делает check_state."""
    return _parse(value, REF_PREFIX)


def link_ref(invite_id, wp_url: str, attempt: int) -> str:
    """client_ref в state подключения по ссылке клиента (`access_site`): приглашение вместо клиента и сессии."""
    return "%s%s|%d|%s" % (LINK_PREFIX, invite_id, attempt, wp_url)


def parse_link_ref(value) -> tuple[str, str, int] | None:
    """(id приглашения, адрес WordPress, номер попытки) до проверки подписи, как `parse_ref`."""
    return _parse(value, LINK_PREFIX)


def _host(parts) -> str:
    host = (parts.hostname or "").lower()
    try:
        return host.encode("idna").decode("ascii")
    except UnicodeError:
        return host


def _port_ok(parts) -> bool:
    try:
        return parts.port in (None, 443)
    except ValueError:
        return False


def _https_plain(parts) -> bool:
    return (parts.scheme == "https" and bool(parts.hostname) and not parts.username and not parts.password
            and not parts.fragment and _port_ok(parts))


def valid_endpoint(raw, wp_url: str) -> str | None:
    """Адрес страницы «Разрешить», найденный на сайте, если он годится: https, без логина, параметров и якоря,
    хост как у сайта клиента, путь ровно `<подкаталог>/wp-admin/authorize-application.php` или страница плагина.
    Иначе None (кабинет оставляет инструкцию)."""
    try:
        got, base = urlsplit(raw), urlsplit(wp_url)
    except (ValueError, TypeError, AttributeError):
        return None
    if not _https_plain(got) or got.query or _host(got) != _host(base):
        return None
    if got.path not in (base.path.rstrip("/") + AUTHORIZE_FILE, base.path.rstrip("/") + PLUGIN_FILE):
        return None
    return "https://%s%s" % (_host(got), got.path)


def same_host(site_url, wp_url: str) -> bool:
    """site_url относится к тому же хосту, что wp_url (https, без логина и параметров); подкаталог не сверяется."""
    try:
        got, want = urlsplit(site_url), urlsplit(wp_url)
    except (ValueError, TypeError, AttributeError):
        return False
    return _https_plain(got) and not got.query and _host(got) == _host(want)


def same_install(site_url, wp_url: str) -> bool:
    """site_url из ответа WordPress относится к той же установке, что wp_url из state: хост и подкаталог (регистр пути
    различается, решение 92)."""
    try:
        got, want = urlsplit(site_url), urlsplit(wp_url)
    except (ValueError, TypeError, AttributeError):
        return False
    return (_https_plain(got) and not got.query and _host(got) == _host(want)
            and got.path.rstrip("/") == want.path.rstrip("/"))


def callback_urls(api_origin: str, state: str) -> tuple[str, str] | None:
    """(success_url, reject_url) на наш callback или None, если адрес API не https. Пароль WordPress добавит сам."""
    if not api_origin.startswith("https://"):
        return None
    base = api_origin + CALLBACK_PATH
    return (base + "?" + urlencode({"state": state}),
            base + "?" + urlencode({"state": state, "rejected": "1"}))


def authorize_url(endpoint: str, success_url: str, reject_url: str, state: str) -> str:
    if endpoint.endswith(PLUGIN_FILE):  # адрес возврата зашит в плагин, передаем только state
        return endpoint + "?" + urlencode({"page": "echo-ai-connect", "echo_state": state})
    return endpoint + "?" + urlencode({"app_name": APP_NAME, "app_id": APP_ID,
                                       "success_url": success_url, "reject_url": reject_url})
