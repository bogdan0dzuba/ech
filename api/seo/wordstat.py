"""Ручной клиент Wordstat Search API; каждый вызов резервирует общий бюджет."""
import datetime as dt
import json
import urllib.error
import urllib.request
from .spend_guard import MemoryLedger, reserve, freshness

BASE = 'https://searchapi.api.cloud.yandex.net/v2/wordstat/'
METHODS = {'GetTop': 'topRequests', 'GetDynamics': 'dynamics', 'GetRegionsDistribution': 'regions'}

class WordstatError(RuntimeError):
    status = None  # код HTTP, если Яндекс ответил отказом

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

def _post(url, body, key):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={
        'Authorization': 'Api-Key ' + key, 'Content-Type': 'application/json'}, method='POST')
    try:
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=30) as reply:
            data = reply.read(2_000_001)
            if len(data) > 2_000_000:
                raise WordstatError('Ответ слишком большой')
            value = json.loads(data)
            if not isinstance(value, dict):
                raise WordstatError('Некорректный ответ')
            return value
    except urllib.error.HTTPError as error:
        code = error.code
        error.close()
        failure = WordstatError('Wordstat HTTP %d' % code)
        failure.status = code
        raise failure from None
    except (OSError, ValueError):
        raise WordstatError('Wordstat недоступен') from None

class WordstatClient:
    def __init__(self, ledger, folder_id, key_source, transport=_post, clock=None):
        if isinstance(ledger, MemoryLedger):
            raise WordstatError('Нужен постоянный журнал расходов')
        if not folder_id or not callable(key_source):
            raise WordstatError('Не настроен каталог или ключ')
        self.ledger, self.folder_id, self.key_source = ledger, folder_id, key_source
        self.transport = transport
        self.clock = clock or (lambda: dt.datetime.now(dt.timezone.utc))

    def call(self, client_id, method, params):
        if method not in METHODS or not isinstance(params, dict) or not params.get('phrase') or 'folderId' in params:
            raise WordstatError('Недопустимый запрос')
        try:
            key = self.key_source()
            if not isinstance(key, str) or not key:
                raise ValueError
        except Exception:
            raise WordstatError('Ключ недоступен') from None
        reserve(self.ledger, method, client_id, self.clock())
        try:
            return self.transport(BASE + METHODS[method], dict(params, folderId=self.folder_id), key)
        except WordstatError:
            raise
        except Exception:
            raise WordstatError('Wordstat недоступен') from None

def data_freshness(payload, today):
    try:
        dates = [dt.date.fromisoformat(x['date'][:10]) for x in payload['results'] if 'count' in x]  # дата без числа это не данные
    except (KeyError, TypeError, ValueError):
        return 'нет данных'
    if not dates or max(dates) > today:
        return 'нет данных'
    return freshness(max(dates), today)
