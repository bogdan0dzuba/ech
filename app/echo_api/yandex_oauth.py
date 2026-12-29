"""Подключение аналитики Яндекса (OAuth, code flow) для Echo AI. Только стандартная библиотека.

Приложение Яндекс OAuth: тип «Для авторизации пользователей» (у типа «Для доступа к API» адрес возврата
фиксирован и менять его нельзя, https://yandex.ru/dev/id/doc/ru/register-api), права metrika:read и webmaster:hostinfo
(доступность этих прав для этого типа документацией не подтверждена, проверяется при регистрации).
Адрес возврата: https://api.echo-ai.tech/auth/yandex/callback (совпадают схема, хост, порт и путь).
С решения 29 один и тот же поток служит и входом в кабинет (client_ref='login|<версия согласия>'), и подключением аналитики
(client_ref = id клиента вошедшего пользователя). Человек определяется по yandex_uid из fetch_user_info(), клиент по членству в сессии.
Секреты берутся из окружения, в журналы и ошибки не попадают. Хранение токенов делает вызывающий код
(таблица connection, шифрование ключом вне базы); здесь токены только создаются и проверяются.
"""
import base64
import hashlib
import hmac
import http.client
import json
import os
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime

AUTHORIZE_URL = 'https://oauth.yandex.ru/authorize'
TOKEN_URL = 'https://oauth.yandex.ru/token'
USERINFO_URL = 'https://login.yandex.ru/info?format=json'
REDIRECT_URI = 'https://api.echo-ai.tech/auth/yandex/callback'
LOGIN_SCOPES = ('login:info',)  # только вход: имя и логин (решение 29)
# BASE_SCOPES: без них подключение неполное (connections.complete); SCOPES: что просит подключение аналитики. С решения
# владельца 19.12.2026 (решение подключения, номер = номер PR) подключение сразу просит все права чтения, нужные для
# работы, в том числе webmaster:verify (данные Вебмастера: индексация, поиск, диагностика, Issue #758). Право уже
# включено в приложении Echo AI (решение 838). Подключения без него остаются рабочими: кнопка статистики на шаге
# Вебмастера добирает его отдельно. Расширять только решением владельца.
BASE_SCOPES = ('login:info', 'metrika:read', 'webmaster:hostinfo')
SCOPES = (*BASE_SCOPES, 'webmaster:verify')
# почта из Яндекс ID при входе (решение 949): право login:email запрашивается только с ECHO_YANDEX_EMAIL=on, после того
# как в настройках приложения Яндекс OAuth включен доступ к адресу почты (иначе Яндекс откажет во входе: invalid_scope).
# Передается в optional_scope (необязательные права): человек может снять галочку на экране Яндекса, вход без почты
# работает, адрес только для связи и не способ входа.
EMAIL_SCOPE = 'login:email'
# создание счетчика Метрики (Issue #1207): право просится только с ECHO_METRIKA_WRITE=on, после того как владелец добавит
# его в приложение Яндекс OAuth (решение 838: добавление права отзывает выданные токены, иначе Яндекс откажет:
# invalid_scope). Вход его не просит, только кнопка подключения и страница клиента по ссылке (access_page). Передается в
# optional_scope: человек может отказаться, подключение без него остается рабочим, тогда счетчик он создает сам по
# инструкции.
WRITE_SCOPE = 'metrika:write'


def write_enabled():
    return os.environ.get('ECHO_METRIKA_WRITE', 'off').strip().lower() == 'on'


def write_scopes():
    return (WRITE_SCOPE,) if write_enabled() else ()


STATISTICS_REF = "wm-stats|"  # режим подписан вместе с проектом и сессией
STATISTICS_SCOPES = SCOPES  # кнопка статистики Вебмастера (решение 838): теперь тот же набор, что у подключения
STATE_TTL = 600  # секунд; код авторизации живет 10 минут
STATE_MAX = 4096  # наш state не длиннее 2 КБ и при самом длинном адресе сайта клиента
_SENSITIVE_PARAMS = ('code', 'state', 'access_token', 'refresh_token', 'client_secret')  # сравнение без учета регистра


class OAuthError(RuntimeError):
    """Сообщение без секретов, кодов и тел ответов."""


class OAuthRejected(OAuthError):
    """Яндекс отказал по существу: код или refresh-токен недействительны (error=invalid_grant). Остальное временное."""


class AppRejected(OAuthError):
    """Яндекс отказал нашему приложению (error=invalid_client, unauthorized_client: неверный секрет, приложение
    заблокировано или на модерации). Это сбой у нас, а не у клиента: статус подключений не меняется."""


class ScopesMissing(OAuthRejected):
    """Яндекс выдал не все запрошенные права."""


class Tokens:
    def __init__(self, access_token, refresh_token, expires_at, scope):
        self.access_token, self.refresh_token, self.expires_at, self.scope = access_token, refresh_token, expires_at, scope

    def __repr__(self):  # токены не печатаем
        return 'Tokens(***, expires_at=%s)' % self.expires_at


def _b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b'=').decode()


def _unb64(text):
    return base64.urlsafe_b64decode(text + '=' * (-len(text) % 4))


def read_state(state):
    """Содержимое state без проверки подписи: ее делает check_state. Длиннее STATE_MAX и негодное: ValueError."""
    if len(state) > STATE_MAX:
        raise ValueError('state')
    try:
        return json.loads(_unb64(state.split('.', 1)[0]))
    except RecursionError:
        raise ValueError('state') from None


def state_key():
    """Ключ подписи state из OAUTH_STATE_KEY (не короче 32 символов)."""
    key = _env('OAUTH_STATE_KEY').encode()
    if len(key) < 32:
        raise OAuthError('OAUTH_STATE_KEY короче 32 символов')
    return key


def _sign(key, payload):
    if not isinstance(key, bytes) or len(key) < 32:
        raise OAuthError('Ключ state должен быть bytes не короче 32 (см. state_key())')
    return _b64(hmac.new(key, payload.encode(), hashlib.sha256).digest())


def _env(name):
    value = os.environ.get(name, '')
    if not value:
        raise OAuthError('Не задана переменная ' + name)
    return value


class MemoryNonceStore:
    """Только для тестов. В работе: таблица PostgreSQL использованных nonce (auth_service.DbNonceStore): add ничего не пишет,
    consume вставляет строку, повтор = конфликт ключа. Так /start не пишет в базу и вход нельзя закрыть потоком запросов."""

    def __init__(self):
        self.live = {}

    def add(self, nonce, expires_at):
        self.live = {n: e for n, e in self.live.items() if e > expires_at - 2 * STATE_TTL}  # чистка старых
        self.live[nonce] = expires_at

    def consume(self, nonce, now, expires_at=None):
        """Контракт: одноразово, True только при первом вызове и до expires_at; просроченные строки удалять."""
        expires_at = self.live.pop(nonce, None)
        return expires_at is not None and now <= expires_at


def redact_url(url):
    """Убрать code, state и токены из адреса перед записью в журнал."""
    parts = urllib.parse.urlsplit(url)
    pairs = [(k, '***' if k.lower() in _SENSITIVE_PARAMS else v) for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)]
    return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(pairs, safe='*'), fragment=''))


def _session_hash(state_key, session_id):
    return _sign(state_key, 'session:' + str(session_id))[:22]


def make_state(state_key, client_ref, session_id, store, now=None):
    """Подписанный state и nonce для cookie. Общий для Яндекса и Google (google_oauth.py): проверка check_state."""
    if not client_ref or not session_id:
        raise OAuthError('Нет клиента или сессии')
    moment = now if now is not None else time.time()
    now = int(moment)
    nonce = secrets.token_urlsafe(24)
    store.add(nonce, now + STATE_TTL)
    body = _b64(json.dumps({'n': nonce, 'c': client_ref, 's': _session_hash(state_key, session_id), 'e': now + STATE_TTL,
                            't': moment}, separators=(',', ':')).encode())
    return body + '.' + _sign(state_key, body), nonce


def start(state_key, client_ref, session_id, store, now=None, client_id=None, scopes=SCOPES, optional_scopes=()):
    """Вернуть (url, nonce). Ключ: state_key(). Nonce положить в HttpOnly cookie Secure SameSite=Lax на время STATE_TTL.

    client_ref: непрозрачный id клиента из сессии кабинета (не из запроса). session_id: id этой сессии.
    store: хранилище одноразовых nonce на сервере (add/consume).
    optional_scopes: права в параметре optional_scope, от которых человек может отказаться на экране Яндекса
    (https://yandex.ru/dev/id/doc/ru/codes/screen-code). Пустой набор параметр не добавляет.
    """
    state, nonce = make_state(state_key, client_ref, session_id, store, now)
    params = {
        'response_type': 'code', 'client_id': client_id or _env('YANDEX_CLIENT_ID'),
        'redirect_uri': REDIRECT_URI, 'state': state, 'scope': ' '.join(scopes), 'force_confirm': 'yes'}
    if optional_scopes:
        params['optional_scope'] = ' '.join(optional_scopes)
    query = urllib.parse.urlencode(params)
    return AUTHORIZE_URL + '?' + query, nonce


def check_state(state_key, state, cookie_nonce, session_id, store, now=None):
    """Проверить подпись, срок, cookie, сессию и одноразовость. Вернуть client_ref (его сверить с клиентом сессии)."""
    now = int(now if now is not None else time.time())
    try:
        body, sig = state.split('.', 1)
        if not hmac.compare_digest(sig, _sign(state_key, body)):
            raise ValueError
        data = read_state(state)
        if now > int(data['e']) or not cookie_nonce or not hmac.compare_digest(str(data['n']), cookie_nonce):
            raise ValueError
        if not hmac.compare_digest(str(data['s']), _session_hash(state_key, session_id)):
            raise ValueError
        if not store.consume(data['n'], now, int(data['e'])):
            raise ValueError
        return data['c']
    except (ValueError, KeyError, TypeError, AttributeError):
        raise OAuthError('Неверный или просроченный state') from None


def started_at(state):
    """Когда человек начал подключение. Только после check_state: подпись здесь не проверяется."""
    data = read_state(state)
    # state, выданный до решения 1428, хранит только срок с точностью до секунды
    return datetime.fromtimestamp(data['t'] if 't' in data else data['e'] - STATE_TTL, UTC)


# Обновление идет под блокировкой строки, но короче 20 с не делаем: если Яндекс ответит позже и уже сменил
# refresh-токен, новый токен потеряется, а старый может стать недействительным (клиенту пришлось бы переподключаться).
REFRESH_TIMEOUT = 20
_APP_ERRORS = ('invalid_client', 'unauthorized_client')


def _oauth_error_code(e):
    """Код ошибки из тела ответа Яндекса (поле error, https://yandex.ru/dev/id/doc/ru/tokens/refresh-client).
    Тело не печатается и не возвращается: берется только короткий код из известного набора символов."""
    try:
        code = json.loads(e.read(4096)).get('error')
    except Exception:  # тела может не быть, это может быть не JSON
        return None
    return code if isinstance(code, str) and code.replace('_', '').isalpha() and len(code) <= 40 else None


def _http_post(url, data, headers, timeout=20, label='Яндекс OAuth'):
    req = urllib.request.Request(url, data=urllib.parse.urlencode(data).encode(), headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        code = e.code
        reason = _oauth_error_code(e) if code in (400, 401) else None
        e.close()
        text = '%s HTTP %d%s' % (label, code, ' ' + reason if reason else '')
        # отказ по существу только invalid_grant: иначе сбой у нас (секрет, модерация) перевел бы всех клиентов в «нужно действие»
        if reason == 'invalid_grant':
            raise OAuthRejected(text) from None
        if reason in _APP_ERRORS:
            raise AppRejected(text) from None
        raise OAuthError(text) from None  # 5xx, неизвестный ответ: повторить позже
    except (OSError, ValueError, http.client.HTTPException):
        raise OAuthError(label + ' недоступен') from None


def _http_post_refresh(url, data, headers):
    return _http_post(url, data, headers, timeout=REFRESH_TIMEOUT)


def _http_get(url, headers):
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        code = e.code
        e.close()
        raise OAuthError('Яндекс ID HTTP ' + str(code)) from None
    except (OSError, ValueError, http.client.HTTPException):
        raise OAuthError('Яндекс ID недоступен') from None


class YandexUser:
    def __init__(self, uid, login, display_name, email=None):
        self.uid, self.login, self.display_name = uid, login, display_name
        self.email = email  # default_email по праву login:email или None; не способ входа (решение 949)

    def __repr__(self):  # без персональных данных в журналах
        return 'YandexUser(uid=%s)' % self.uid


def _email_of(reply) -> str | None:
    """default_email ответа (есть только при праве login:email). Неправильный адрес = нет адреса: вход из-за него не
    ломается. По документации массив emails содержит только адрес по умолчанию, поэтому берется default_email."""
    raw = reply.get('default_email')
    if not isinstance(raw, str):
        return None
    email = raw.strip().lower()
    if len(email) > 254 or email.count('@') != 1 or any(c.isspace() or ord(c) < 32 for c in email):
        return None
    local, _, domain = email.partition('@')
    return email if local and '.' in domain and not domain.startswith('.') and not domain.endswith('.') else None


def fetch_user_info(access_token, get=_http_get):
    """Кто вошел: id, логин, имя (право login:info). Формат ответа login.yandex.ru/info по документации, на живом токене не проверен."""
    reply = get(USERINFO_URL, {'Authorization': 'OAuth ' + access_token})
    try:
        uid, login = str(reply['id']).strip(), str(reply['login']).strip()
        if not uid or not login or len(uid) > 64 or len(login) > 128:
            raise ValueError
        name = str(reply.get('display_name') or reply.get('real_name') or login).strip()[:200]
        return YandexUser(uid, login, name or login, _email_of(reply))
    except (KeyError, TypeError, ValueError, AttributeError):
        raise OAuthError('Неожиданный ответ Яндекс ID') from None


def _token_call(data, client_id, client_secret, post, now, old_refresh=None, required=SCOPES):
    basic = base64.b64encode((client_id + ':' + client_secret).encode()).decode()
    reply = post(TOKEN_URL, data, {'Authorization': 'Basic ' + basic, 'Content-Type': 'application/x-www-form-urlencoded'})
    try:
        granted = reply.get('scope')
        if granted is not None and not set(required) <= set(granted.split()):
            raise ScopesMissing('Выданы не все нужные права')  # токены остаются у Яндекса: клиент отзывает их в настройках Яндекс ID; формат scope проверить на живом токене (#31). scope приходит только если выдано меньше запрошенного
        return Tokens(reply['access_token'], reply.get('refresh_token') or old_refresh, int(now) + int(reply['expires_in']), granted)
    except (KeyError, TypeError, ValueError, AttributeError):
        raise OAuthError('Неожиданный ответ Яндекс OAuth') from None


def exchange_code(code, post=_http_post, now=None, required=BASE_SCOPES):
    now = now if now is not None else time.time()
    return _token_call({'grant_type': 'authorization_code', 'code': code}, _env('YANDEX_CLIENT_ID'), _env('YANDEX_CLIENT_SECRET'), post, now, required=required)


def refresh(refresh_token, post=_http_post_refresh, now=None):
    """Обновление по https://yandex.ru/dev/id/doc/ru/tokens/refresh-client (прочитано 09.12.2026): ответ access_token,
    новый refresh_token, expires_in; срок refresh-токена равен сроку OAuth-токена; при большом остатке срока токен может
    не смениться. На живом токене не проверено (Issue #31, #111)."""
    now = now if now is not None else time.time()
    # Права здесь не проверяются (required=()): Яндекс мог уже сменить refresh-токен, и отбросить ответ значит потерять
    # рабочие токены. Неполные права вызывающий код сохраняет и ставит «нужно действие» (connections.refresh).
    return _token_call({'grant_type': 'refresh_token', 'refresh_token': refresh_token}, _env('YANDEX_CLIENT_ID'),
                       _env('YANDEX_CLIENT_SECRET'), post, now, old_refresh=refresh_token, required=())  # сохранять tokens.refresh_token целиком


def handle_callback(query, cookie_nonce, session_id, expected_client_ref, state_key, store, post=_http_post, now=None):
    """После вызова сразу удалить cookie с nonce. query: dict параметров адреса возврата. Вернуть (client_ref, Tokens). Отказ клиента и ошибки Яндекса дают OAuthError."""
    if query.get('error'):
        raise OAuthError('Подключение отменено или отклонено')
    # state одноразовый: при любой ошибке после проверки (в т.ч. сбой Яндекса) подключение начинают заново через start()
    client_ref = check_state(state_key, query.get('state', ''), cookie_nonce, session_id, store, now)
    if not expected_client_ref or not hmac.compare_digest(str(client_ref), str(expected_client_ref)):
        raise OAuthError('Клиент сессии не совпадает с клиентом в state')
    if not query.get('code'):
        raise OAuthError('Нет кода авторизации')
    return client_ref, exchange_code(query['code'], post, now)
