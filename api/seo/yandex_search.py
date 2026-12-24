"""Клиент выдачи Яндекса: Yandex Search API v2, отложенный поиск searchAsync (пакет П8, Issue #976). Стандартная библиотека.

Контракт по спецификации Yandex Cloud (github.com/yandex-cloud/cloudapi, yandex/cloud/searchapi/v2/search_service.proto
и search_query.proto; операции yandex/cloud/operation/operation_service.proto) и исследованию T2 (#976
issuecomment-7854244529): POST https://searchapi.api.cloud.yandex.net/v2/web/searchAsync возвращает операцию; ее
результат GET https://operation.api.cloud.yandex.net/operations/{id}, поле response.rawData (base64) с XML выдачи.
Результат хранится у Яндекса не дольше 12 часов, обработка не быстрее 5 минут.

Правила:
- каждый платный вызов только после резерва в журнале (serp_guard.reserve), при отказе сети нет;
- неясный исход отправки (обрыв, таймаут, ответ не JSON) не повторяется автоматически: это исход 'unknown', запрос
  считается оплаченным, новый запрос будет новой оплаченной попыткой;
- одна страница (page 0), 20 документов плоской выдачей, XML (только органика), без расширенных ответов;
- поддерживается только SEARCH_TYPE_RU с числовым регионом: пара регион-тип проверяется до платного вызова, другие типы
  поиска не включены, пока их регионы не сверены;
- ключ и каталог не печатаются и не сохраняются; ошибки без тел ответов; переадресации выключены (ключ в заголовке);
- позиция это порядок документа в плоской выдаче; неполный ответ значит «позиция неизвестна», а не «сайта нет».
"""
import base64
import binascii
import http.client
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from xml.parsers import expat

from . import serp_guard

SEARCH_URL = 'https://searchapi.api.cloud.yandex.net/v2/web/searchAsync'
OPERATION_URL = 'https://operation.api.cloud.yandex.net/operations/'
GROUPS = 20
SEARCH_TYPE = 'SEARCH_TYPE_RU'
MAX_REPLY = 5_000_000
MAX_XML = 3_000_000
NO_RESULTS = '15'  # код ошибки XML «искомая комбинация слов нигде не встречается»
CONTROL = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')


class SearchError(RuntimeError):
    """Отказ или сбой. code: HTTP-код, если он есть."""

    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


class SearchUnknown(SearchError):
    """Неясно, принят ли запрос: автоматически не повторять, оплата учтена."""


class SearchAccessDenied(SearchError):
    """Запрос отклонен до чтения ключа, резерва и сети."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _http(method, url, key, body=None):
    """Код и JSON ответа. HTTPError -> SearchError с кодом; сеть или не JSON -> SearchUnknown."""
    data = None if body is None else json.dumps(body).encode()
    headers = {'Authorization': 'Api-Key ' + key}
    if data is not None:
        headers['Content-Type'] = 'application/json'
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.build_opener(_NoRedirect).open(request, timeout=60) as reply:
            raw = reply.read(MAX_REPLY + 1)
    except urllib.error.HTTPError as error:
        code = error.code
        error.close()
        raise SearchError('Search API HTTP %d' % code, code) from None
    except (OSError, http.client.HTTPException):  # второе: ответ оборван посреди чтения
        raise SearchUnknown('Search API: нет ответа') from None
    if len(raw) > MAX_REPLY:
        raise SearchUnknown('Search API: ответ слишком большой')
    try:
        value = json.loads(raw)
    except ValueError:
        raise SearchUnknown('Search API: ответ не JSON') from None
    if not isinstance(value, dict):
        raise SearchUnknown('Search API: ответ не объект')
    return value


def request_body(query, region, folder_id):
    """Тело запроса или SearchError до любого вызова: пустая или длинная фраза, регион не число."""
    if not isinstance(query, str) or not query.strip() or len(query) > 400 or CONTROL.search(query):
        raise SearchError('Недопустимая фраза')
    if not isinstance(region, str) or not re.fullmatch(r'[1-9][0-9]{0,8}', region):
        raise SearchError('Недопустимый регион')
    if not isinstance(folder_id, str) or not re.fullmatch(r'[A-Za-z0-9]{1,50}', folder_id):
        raise SearchError('Не настроен каталог')
    return {
        'query': {'searchType': SEARCH_TYPE, 'queryText': query.strip(), 'page': '0'},
        'sortSpec': {'sortMode': 'SORT_MODE_BY_RELEVANCE'},
        'groupSpec': {'groupMode': 'GROUP_MODE_FLAT', 'groupsOnPage': str(GROUPS), 'docsInGroup': '1'},
        'region': region,
        'l10n': 'LOCALIZATION_RU',
        'folderId': folder_id,
        'responseFormat': 'FORMAT_XML',
    }


def _text(element, limit):
    if element is None:
        return None
    value = CONTROL.sub('', ' '.join(''.join(element.itertext()).split()))[:limit]
    return value or None


def host_of(url):
    """Имя хоста без www и точки в конце, строчными; None, если адрес не http(s)."""
    try:
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname
    except ValueError:
        return None
    if parts.scheme not in ('http', 'https') or not host:
        return None
    host = host.rstrip('.').lower()
    return host[4:] if host.startswith('www.') else host


class _Dtd(Exception):
    pass


def _forbid(*_):
    raise _Dtd


def _no_dtd(data):
    """Предварительный проход тем же разборщиком expat: объявление DOCTYPE, сущности и внешние ссылки дают отказ в любой
    кодировке и в любом месте документа (как defusedxml), до построения дерева."""
    parser = expat.ParserCreate()
    parser.StartDoctypeDeclHandler = _forbid
    parser.EntityDeclHandler = _forbid
    parser.UnparsedEntityDeclHandler = _forbid
    parser.ExternalEntityRefHandler = _forbid
    try:
        parser.Parse(data, True)
    except _Dtd:
        raise SearchError('Выдача с DTD не принимается') from None
    except expat.ExpatError:
        raise SearchError('Выдача не XML') from None


def parse_xml(data):
    """Разбор XML выдачи: {'status', 'docs', 'error_code'}.

    status: 'complete' (20 документов, у всех есть адрес), 'empty' (Яндекс ответил «ничего не найдено»), 'short'
    (документов меньше 20), 'partial' (у части документов нет адреса: позиции после пропуска ненадежны), 'error'
    (ошибка в ответе). docs: по порядку, position с 1, url и host (None, если адреса нет), title (может быть None)."""
    if not isinstance(data, bytes) or len(data) > MAX_XML:
        raise SearchError('Выдача слишком большая или не байты')
    _no_dtd(data)
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        raise SearchError('Выдача не XML') from None
    response = root.find('response') if root.tag == 'yandexsearch' else None
    if response is None:
        raise SearchError('В выдаче нет response')
    error = response.find('error')
    if error is not None:
        code = error.get('code') or ''
        code = code if re.fullmatch(r'[0-9]{1,5}', code) else 'unknown'
        return {'status': 'empty' if code == NO_RESULTS else 'error', 'docs': [], 'error_code': code}
    docs = []
    for position, group in enumerate(response.findall('results/grouping/group'), start=1):
        doc = group.find('doc')
        url = _text(doc.find('url'), 2048) if doc is not None else None
        host = host_of(url) if url else None
        docs.append({'position': position, 'url': url if host else None, 'host': host,
                     'title': _text(doc.find('title'), 300) if doc is not None else None})
    if any(d['host'] is None for d in docs):
        status = 'partial'
    elif len(docs) < GROUPS:
        status = 'short'
    else:
        status = 'complete'
    return {'status': status, 'docs': docs, 'error_code': None}


def best_positions(docs):
    """Лучшая позиция каждого хоста: в плоской выдаче один сайт бывает несколько раз, считается первый."""
    best = {}
    for doc in docs:
        if doc['host'] and doc['host'] not in best:
            best[doc['host']] = doc['position']
    return best


def _ascii(host):
    """Имя .рф приходит и кириллицей, и в виде xn--: для сравнения один вид."""
    try:
        return host.encode('idna').decode()
    except UnicodeError:
        return host


def position_of(result, domain):
    """Позиция сайта клиента (хост равен домену или его поддомен): число, 'absent' (полная выдача без сайта) или
    None (неизвестно: выдача неполная, ошибка или пропуски)."""
    domain = domain.rstrip('.').lower()
    domain = _ascii(domain[4:] if domain.startswith('www.') else domain)
    for doc in result['docs']:
        host = _ascii(doc['host']) if doc['host'] else None
        if host and (host == domain or host.endswith('.' + domain)):
            return doc['position']
    return 'absent' if result['status'] in ('complete', 'empty') else None


class SearchClient:
    def __init__(self, ledger, folder_id, key_source, transport=_http, clock=None, *, authorize=None):
        if not isinstance(ledger, serp_guard.SqliteLedger):
            raise SearchError('Нужен постоянный журнал расходов')
        if not callable(key_source):
            raise SearchError('Не настроен ключ')
        self.ledger, self.folder_id, self.key_source, self.transport = ledger, folder_id, key_source, transport
        self.clock = clock or (lambda: serp_guard.dt.datetime.now(serp_guard.dt.timezone.utc))
        self.authorize = authorize

    def _require_access(self, client_id):
        if not isinstance(client_id, str) or not serp_guard.CLIENT_RE.fullmatch(client_id):
            raise SearchAccessDenied("Нужен client_id")
        # У отдельного процесса нет доступа к настройке кабинета и оплате. Значение по умолчанию
        # не может означать observe. Для настоящего проекта проверку передает вызывающий код.
        if self.authorize is None:
            allowed = os.getenv("ECHO_PAID_ACCESS", "").strip().lower() == "observe"
        else:
            try:
                allowed = self.authorize(client_id) is True
            except Exception:
                allowed = False
        if not allowed:
            raise SearchAccessDenied("Нет подтвержденного права на получение выдачи")

    def _key(self):
        try:
            key = self.key_source()
        except Exception:
            key = None
        if not isinstance(key, str) or not key:
            raise SearchError('Ключ недоступен')
        return key

    def submit(self, client_id, kind, query, region):
        """Отправить один отложенный запрос: номер операции. Право, параметры и ключ проверяются до резерва и сети.
        Отказ сервиса с кодом: SearchError (оплата учтена, исход 'rejected'); неясный исход: SearchUnknown."""
        self._require_access(client_id)
        body = request_body(query, region, self.folder_id)
        key = self._key()
        row = serp_guard.reserve(self.ledger, client_id, kind, self.clock())
        try:
            reply = self.transport('POST', SEARCH_URL, key, body)
        except SearchUnknown:
            self.ledger.mark(row, 'unknown')
            raise
        except SearchError:
            self.ledger.mark(row, 'rejected')
            raise
        except Exception:
            self.ledger.mark(row, 'unknown')
            raise SearchUnknown('Search API: сбой отправки') from None
        op = reply.get('id')
        if not isinstance(op, str) or not serp_guard.OP_RE.fullmatch(op):
            self.ledger.mark(row, 'unknown')
            raise SearchUnknown('Search API: нет номера операции')
        self.ledger.mark(row, 'accepted', op)
        return op

    def fetch(self, op):
        """Состояние операции (опрос не новая поисковая операция и не резервируется): {'state': 'pending'} |
        {'state': 'failed', 'error_code'} (ошибка операции или негодная выдача 'bad_response') | {'state': 'expired'} |
        {'state': 'done', ...parse_xml}. HTTP-сбой опроса: SearchError, обрыв: SearchUnknown (операция остается ждать)."""
        if not isinstance(op, str) or not serp_guard.OP_RE.fullmatch(op):
            raise SearchError('Недопустимый номер операции')
        try:
            reply = self.transport('GET', OPERATION_URL + op, self._key(), None)
        except SearchUnknown:
            raise
        except SearchError as error:
            if error.code == 404:
                return {'state': 'expired'}
            raise
        if not reply.get('done'):
            return {'state': 'pending'}
        if isinstance(reply.get('error'), dict):
            code = reply['error'].get('code')
            return {'state': 'failed', 'error_code': code if isinstance(code, int) else 'unknown'}
        response = reply.get('response')
        raw = response.get('rawData') if isinstance(response, dict) else None
        if not isinstance(raw, str) or len(raw) > MAX_REPLY:
            return {'state': 'failed', 'error_code': 'bad_response'}
        try:
            return dict(parse_xml(base64.b64decode(raw, validate=True)), state='done')
        except (binascii.Error, ValueError, SearchError):
            # готовая операция с негодной выдачей: повторный опрос даст то же, операция закрывается как сбой
            return {'state': 'failed', 'error_code': 'bad_response'}
