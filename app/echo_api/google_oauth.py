"""Подключение Google Search Console и Google Analytics 4 клиента (OAuth 2.0, code flow для веб-сервера). Issue #332.

Это доступ к данным, а не вход: в кабинет клиент входит почтой или Яндекс ID (решение 29, 50), вход через Google не
делаем (docs/SEO-INTEGRATIONS.md). Поэтому права openid, email и profile не запрашиваются: личность в Google нам не
нужна, хранится только выданный доступ к двум сервисам.

Права на чтение (минимально нужные):
- https://www.googleapis.com/auth/webmasters.readonly: список сайтов Search Console и поисковая статистика;
- https://www.googleapis.com/auth/analytics.readonly: список ресурсов GA4 и отчеты.
Google показывает права по отдельности (детальное согласие): клиент может дать только одно. Подключение считается
рабочим, если выдано хотя бы одно из двух (complete()); какие именно, видно в scopes подключения.

Добавление сайта за клиента (Issues #343, #357, docs/SITE-SETUP.md): с ECHO_GOOGLE_SITE_ADD=on и только по кнопке, у
которой об этом сказано, вместо webmasters.readonly просим webmasters (в него чтение входит) и
siteverification.verify_only.
Право изменить или удалить владельцев сайта (полное siteverification) не просим никогда. Выключатель включают, когда
эти права добавлены в приложение Google (docs/oauth-google.md, раздел «Добавление сайта за клиента»).

Набор предлагаемых прав задает настройка сервера ECHO_GOOGLE_SCOPES (Issue #354, решение 103): `gsc` (только Search
Console), `gsc,ga4` (оба, по умолчанию, когда настройка не задана) или `ga4`. Из предлагаемого одно согласие просит
Search Console всегда, а GA4 только по явному согласию клиента в кабинете или когда ресурс GA4 у клиента уже выбран
(решение 802: GA4 необязателен, а стандартная установка счетчика на российском сайте может считаться трансграничной
передачей персональных данных посетителей, поэтому по умолчанию его не предлагаем и не просим; requested_for).
Недопустимое значение: Google считается не настроенным (configured() = False), в журнал одна строка предупреждения.
Что клиент получил, видно по выданным правам подключения (capabilities()), а не по настройке: клиент, раньше
выдавший GA4, работает и после переключения.

Документация (прочитано 14.12.2026, на живом аккаунте не проверено: приложения Google у сервиса еще нет):
https://developers.google.com/identity/protocols/oauth2/web-server
Адрес возврата: https://api.echo-ai.tech/auth/google/callback (регистрируется в клиенте OAuth Google Cloud).
Секреты GOOGLE_CLIENT_ID и GOOGLE_CLIENT_SECRET берутся из окружения, в журналы и ошибки не попадают; без них
подключение Google выключено (not_configured), остальной кабинет работает.

Исключения общие с Яндексом (yandex_oauth.OAuthError и потомки): хранилище токенов (connections.py) и проверка
живости разбирают их одинаково. Подпись state и одноразовый nonce тоже общие (yandex_oauth.make_state, check_state).
"""
import http.client
import logging
import os
import time
import urllib.error
import urllib.parse
import urllib.request

from echo_api import yandex_oauth as y

log = logging.getLogger(__name__)

AUTHORIZE_URL = 'https://accounts.google.com/o/oauth2/v2/auth'
TOKEN_URL = 'https://oauth2.googleapis.com/token'
REVOKE_URL = 'https://oauth2.googleapis.com/revoke'
REDIRECT_URI = 'https://api.echo-ai.tech/auth/google/callback'
GSC_SCOPE = 'https://www.googleapis.com/auth/webmasters.readonly'
GA4_SCOPE = 'https://www.googleapis.com/auth/analytics.readonly'
# известные права чтения: без одного из них подключение не рабочее
SCOPES = (GSC_SCOPE, GA4_SCOPE)
# Права записи: в SCOPES не входят. Первые два просит только добавление сайта (start, add=True); GA4_EDIT_SCOPE не
# запрашивается, это имя для флага
GSC_WRITE_SCOPE = 'https://www.googleapis.com/auth/webmasters'
SITE_VERIFY_SCOPE = 'https://www.googleapis.com/auth/siteverification.verify_only'
GA4_EDIT_SCOPE = 'https://www.googleapis.com/auth/analytics.edit'
ADD_SCOPES = (GSC_WRITE_SCOPE, SITE_VERIFY_SCOPE)
ADD_ENV = 'ECHO_GOOGLE_SITE_ADD'  # несекретная настройка: on | off (по умолчанию off)
SCOPES_ENV = 'ECHO_GOOGLE_SCOPES'  # несекретная настройка (/etc/echo/api-public.env): gsc | ga4 | gsc,ga4
SERVICES = {'gsc': GSC_SCOPE, 'ga4': GA4_SCOPE}  # порядок = порядок прав в запросе
_warned = set()  # недопустимые значения настройки, о которых уже написано в журнал (одна строка на значение)
REF_PREFIX = 'google|'  # client_ref в state: подключение Google, не вход и не Яндекс
LABEL = 'Google OAuth'


def offered():
    """Какие сервисы сейчас предлагаем клиенту: ('gsc',), ('ga4',) или ('gsc', 'ga4'); None, если настройка недопустима.

    Не задана или пуста: оба (режим до настройки). Регистр и пробелы не важны, порядок и повторы нормализуются; пустой
    элемент ('gsc,,ga4') и любое незнакомое имя недопустимы. Читается при каждом вызове, не при импорте модуля."""
    raw = os.environ.get(SCOPES_ENV)
    if raw is None or not raw.strip():
        return tuple(SERVICES)
    names = {part.strip().lower() for part in raw.split(',')}
    if not names <= set(SERVICES):
        if raw not in _warned:
            _warned.add(raw)
            # значение в журнал не пишем (мог попасть чужой текст, например слитая строка с ключом): только длина
            log.warning('%s: недопустимое значение (длина %d; допустимы gsc и ga4 через запятую), Google выключен',
                        SCOPES_ENV, len(raw))
        return None
    return tuple(name for name in SERVICES if name in names)


def requested_scopes():
    """Права для запроса согласия по настройке (адреса); None, если настройка недопустима."""
    names = offered()
    return None if names is None else tuple(SERVICES[n] for n in names)


def requested_for(ga4: bool):
    """Права одного согласия (адреса): Search Console, если предлагается; GA4, только если предлагается и ga4=True
    (клиент явно согласился или ресурс GA4 у него уже выбран: повторное согласие не должно его отнять, решение 103,
    п. 2). None: настройка недопустима; пустой кортеж: просить нечего (предлагается только GA4, а согласия нет)."""
    names = offered()
    if names is None:
        return None
    return tuple(SERVICES[n] for n in names if n == 'gsc' or ga4)


def add_enabled() -> bool:
    """Предлагаем ли добавить сайт клиента в Search Console. Читается при каждом вызове."""
    return (os.environ.get(ADD_ENV, 'off').strip().lower() == 'on' and configured()
            and 'gsc' in (offered() or ()))


def can_add(scope) -> bool:
    """Выданы ли оба права, которыми сайт подтверждают и добавляют."""
    return set(ADD_SCOPES) <= granted_set(scope)


def with_add(scopes):
    """Набор чтения scopes с правами на добавление сайта: webmasters заменяет webmasters.readonly."""
    return (*(GSC_WRITE_SCOPE if s == GSC_SCOPE else s for s in scopes), SITE_VERIFY_SCOPE)


def configured() -> bool:
    return (bool(os.environ.get('GOOGLE_CLIENT_ID')) and bool(os.environ.get('GOOGLE_CLIENT_SECRET'))
            and offered() is not None)


def granted_set(scope):
    return set((scope or '').split())


def complete(scope) -> bool:
    """Подключение рабочее, если выдано хотя бы одно право на данные (Search Console или Analytics)."""
    return bool(granted_set(scope) & set(SCOPES))


def capabilities(scope) -> dict:
    """Возможности по фактически выданным правам подключения (scope: строка прав через пробел, как connection.scopes).

    gsc_write и site_verify выданы вместе с согласием на добавление сайта; ga4_edit не запрашивается."""
    granted = granted_set(scope)
    return {
        'gsc_read': GSC_SCOPE in granted, 'ga4_read': GA4_SCOPE in granted,
        'gsc_write': GSC_WRITE_SCOPE in granted, 'site_verify': SITE_VERIFY_SCOPE in granted,
        'ga4_edit': GA4_EDIT_SCOPE in granted}


def client_ref(client_id) -> str:
    return REF_PREFIX + str(client_id)


def start(state_key, client_id, session_id, store, now=None, app_client_id=None, ga4=False, add=False):
    """Вернуть (url, nonce). nonce положить в HttpOnly cookie на путь /auth/google на время y.STATE_TTL.

    access_type=offline и prompt=consent: Google выдает refresh-токен (без него доступ кончится через час).
    include_granted_scopes=false: не присоединять к доступу права, выданные приложению раньше (только настроенные).
    Права: requested_for(ga4) из настройки ECHO_GOOGLE_SCOPES; недопустимая настройка или пустой набор: OAuthError.
    add: человек нажал кнопку со словами про добавление сайта; без выключателя ECHO_GOOGLE_SITE_ADD ничего не меняет.
    """
    scopes = requested_for(ga4)
    if not scopes:
        raise y.OAuthError('Недопустимая настройка прав Google или нечего запрашивать')
    if add and add_enabled():
        scopes = with_add(scopes)
    state, nonce = y.make_state(state_key, client_ref(client_id), session_id, store, now)
    query = urllib.parse.urlencode({
        'response_type': 'code', 'client_id': app_client_id or y._env('GOOGLE_CLIENT_ID'),
        'redirect_uri': REDIRECT_URI, 'scope': ' '.join(scopes), 'state': state,
        'access_type': 'offline', 'prompt': 'consent', 'include_granted_scopes': 'false'})
    return AUTHORIZE_URL + '?' + query, nonce


def _post(url, data, headers):
    return y._http_post(url, data, headers, label=LABEL)


def _post_refresh(url, data, headers):
    return y._http_post(url, data, headers, timeout=y.REFRESH_TIMEOUT, label=LABEL)


_FORM = {'Content-Type': 'application/x-www-form-urlencoded'}


def _token_call(data, post, now, old_refresh=None, check_scopes=True, revoker=None):
    data = dict(data, client_id=y._env('GOOGLE_CLIENT_ID'), client_secret=y._env('GOOGLE_CLIENT_SECRET'))
    reply = post(TOKEN_URL, data, dict(_FORM))
    try:
        granted = reply.get('scope')
        if granted is not None and not isinstance(granted, str):
            raise ValueError
        if granted is not None and GSC_WRITE_SCOPE in granted.split() and GSC_SCOPE not in granted.split():
            granted += ' ' + GSC_SCOPE  # чтение входит в право записи, а остальной код проверяет право чтения
        if check_scopes and not complete(granted):
            # Google выдал токен без прав на данные: клиент снял обе галочки. Не храним и отзываем (лучшее усилие)
            issued = reply.get('refresh_token') or reply.get('access_token')
            if revoker is not None and isinstance(issued, str) and issued:
                revoker(issued)
            raise y.ScopesMissing('Не выдано ни одного права на данные')
        access = reply['access_token']
        if not isinstance(access, str) or not access:
            raise ValueError
        refresh = reply.get('refresh_token') or old_refresh
        return y.Tokens(access, refresh, int(now) + int(reply['expires_in']), granted)
    except (KeyError, TypeError, ValueError, AttributeError):
        raise y.OAuthError('Неожиданный ответ Google OAuth') from None


def exchange_code(code, post=_post, now=None, revoker=None, revoke_missing=True):
    """Обмен кода на токены. revoke_missing=False: если права на данные не выданы, выданный токен у Google не
    отзываем. Так вызывает маршрут, когда у клиента уже есть рабочее подключение Google или этим аккаунтом может быть
    подключен другой проект (connections.google_shared): отзыв токена пустого согласия
    может снять весь грант аккаунта вместе с прежним refresh-токеном (RFC 7009, п. 2.1), а наша строка осталась бы
    active (приемка PR 339, F1). Пустое согласие без прав ничего не открывает, отзывать его незачем."""
    now = now if now is not None else time.time()
    if not revoke_missing:
        revoker = None
    elif revoker is None:
        revoker = revoke
    return _token_call({'grant_type': 'authorization_code', 'code': code, 'redirect_uri': REDIRECT_URI}, post, now,
                       revoker=revoker)


def refresh(refresh_token, post=_post_refresh, now=None):
    """Google при обновлении обычно не выдает новый refresh-токен: прежний остается (old_refresh). Права здесь не
    проверяются: урезанные права сохраняет и помечает connections.refresh (как у Яндекса)."""
    now = now if now is not None else time.time()
    return _token_call({'grant_type': 'refresh_token', 'refresh_token': refresh_token}, post, now,
                       old_refresh=refresh_token, check_scopes=False)


def _post_status(url, data, headers) -> int:
    """POST без разбора тела (у отзыва тело пустое или не нужно): HTTP-статус, 0 при сбое сети."""
    req = urllib.request.Request(url, data=urllib.parse.urlencode(data).encode(), headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status
    except urllib.error.HTTPError as e:
        code = e.code
        e.close()
        return code
    except (OSError, ValueError, http.client.HTTPException):
        return 0


def revoke(token, post=_post_status) -> bool:
    """Отозвать доступ у Google (отзыв refresh-токена снимает весь выданный доступ). Лучшее усилие: True при 200,
    иначе False (уже отозван, сеть). Токен уходит только в тело запроса к Google, в журнал и ошибки не попадает."""
    return post(REVOKE_URL, {'token': token}, dict(_FORM)) == 200


class GoogleGateway:
    """Вызовы Google OAuth одним объектом: в тестах подменяется зависимостью FastAPI."""

    def exchange_code(self, code, revoke_missing=True):
        return exchange_code(code, revoke_missing=revoke_missing)

    def refresh(self, refresh_token):
        return refresh(refresh_token)

    def revoke(self, token):
        return revoke(token)


def get_google_gateway() -> GoogleGateway:
    return GoogleGateway()
