"""Ответ нейросети Яндекса по поиску: Yandex Search API v2, метод gen/search (решение 1621). Только стандартная библиотека.

Контракт по спецификации Yandex Cloud (github.com/yandex-cloud/cloudapi, yandex/cloud/searchapi/v2/gen_search_service.proto):
POST https://searchapi.api.cloud.yandex.net/v2/gen/search, тело {messages: [{content, role}], folderId, searchType}, ответ
потоком сообщений {message: {content, role}, sources: [{url, title, used}], isAnswerRejected, isBulletAnswer}.
Цена 5,08 руб. с НДС за вопрос (пример расчета в прайсе https://aistudio.yandex.ru/ru/docs/search-api/pricing, 24.12.2026).

Деньги. Владелец согласовал один отчет, поэтому предел не месячный, а за все время: TOTAL_CAP вопросов. Поднять его
можно только PR с решением. Строка журнала пишется до обращения к сервису под одной транзакцией с проверкой и считается
оплаченной при любом исходе, кроме отказа авторизации (401, 403): за него Яндекс денег не берет.
"""
import contextlib
import datetime as dt
import http.client
import json
import re
import sqlite3
import urllib.error
import urllib.request

from .yandex_search import CONTROL, SEARCH_TYPE, _NoRedirect, host_of

URL = 'https://searchapi.api.cloud.yandex.net/v2/gen/search'
TOTAL_CAP = 10  # вопросов за все время, согласие владельца 24.12.2026: один отчет до 100 руб.
MIN_INTERVAL = dt.timedelta(seconds=2)  # квота сервиса: один синхронный запрос в секунду
MAX_REPLY = 2_000_000
MAX_TEXT = 8000
MAX_SOURCES = 50
UNPAID = (401, 403)
OUTCOMES = ('done', 'unpaid', 'rejected', 'unknown')


class GenError(RuntimeError):
    """Отказ или сбой. unpaid: деньги не списаны, вопрос можно задать снова."""

    def __init__(self, message, unpaid=False):
        super().__init__(message)
        self.unpaid = unpaid


class Ledger:
    """Постоянный журнал вопросов. Текст вопроса не хранится."""

    def __init__(self, path):
        self.conn = sqlite3.connect(path, isolation_level=None, timeout=30)
        self.conn.execute('CREATE TABLE IF NOT EXISTS gen_ledger(id INTEGER PRIMARY KEY, at TEXT NOT NULL, '
                          'client_id TEXT NOT NULL, outcome TEXT)')

    def used(self):
        return self.conn.execute("SELECT count(*) FROM gen_ledger WHERE outcome IS NOT 'unpaid'").fetchone()[0]

    def reserve(self, client_id, now):
        """Номер строки или GenError без записи. Время в UTC."""
        self.conn.execute('BEGIN IMMEDIATE')
        try:
            if self.used() >= TOTAL_CAP:
                raise GenError('Исчерпан предел вопросов нейросети', unpaid=True)
            last = self.conn.execute('SELECT max(at) FROM gen_ledger').fetchone()[0]
            if last and now - dt.datetime.fromisoformat(last) < MIN_INTERVAL:
                raise GenError('Вопросы нейросети идут слишком часто', unpaid=True)
            row = self.conn.execute('INSERT INTO gen_ledger(at, client_id) VALUES (?, ?)',
                                    (now.isoformat(timespec='microseconds'), client_id)).lastrowid
            self.conn.execute('COMMIT')
            return row
        except BaseException:
            self.conn.execute('ROLLBACK')
            raise

    def mark(self, row, outcome):
        if outcome not in OUTCOMES:
            raise ValueError('Недопустимый исход')
        self.conn.execute('UPDATE gen_ledger SET outcome = ? WHERE id = ?', (outcome, row))


def _http(body, key):
    """Тело ответа 200. Отказ с кодом: GenError; обрыв: GenError без пометки unpaid, повторять нельзя."""
    request = urllib.request.Request(URL, data=json.dumps(body).encode(), method='POST',
                                     headers={'Authorization': 'Api-Key ' + key, 'Content-Type': 'application/json'})
    try:
        with urllib.request.build_opener(_NoRedirect).open(request, timeout=180) as reply:
            raw = reply.read(MAX_REPLY + 1)
    except urllib.error.HTTPError as error:
        with contextlib.closing(error):
            raise GenError('Нейросеть Яндекса: HTTP %d' % error.code, unpaid=error.code in UNPAID) from None
    except (OSError, http.client.HTTPException):  # второе: ответ оборван посреди потока
        raise GenError('Нейросеть Яндекса: нет ответа') from None
    if len(raw) > MAX_REPLY:
        raise GenError('Нейросеть Яндекса: ответ слишком большой')
    return raw.decode('utf-8', 'replace')


def _objects(text):
    """Сообщения потока. Шлюз может отдать массив, объекты подряд или обертку {result: ...}: принимаются все три вида."""
    decoder, at, out = json.JSONDecoder(), 0, []
    while at < len(text):
        if text[at] in ' \t\r\n,':
            at += 1
            continue
        value, at = decoder.raw_decode(text, at)
        out += value if isinstance(value, list) else [value]
    return [v['result'] if isinstance(v, dict) and isinstance(v.get('result'), dict) else v for v in out]


def _either(value, camel):
    """Поле под именем REST (camelCase) или под именем из спецификации (snake_case)."""
    return value.get(camel, value.get(re.sub('[A-Z]', lambda m: '_' + m.group().lower(), camel)))


def parse(text):
    """{'text', 'sources': [[хост или None, учтен ли в ответе]], 'rejected', 'bullet'}. Порядок источников как в ответе:
    на них указывают сноски [N] в тексте. GenError, если ответа в сообщениях нет."""
    try:
        items = _objects(text)
    except ValueError:
        raise GenError('Нейросеть Яндекса: ответ не разобран') from None
    answer = {'text': '', 'sources': [], 'rejected': False, 'bullet': False}
    for item in items:
        if not isinstance(item, dict) or 'error' in item:
            raise GenError('Нейросеть Яндекса: ошибка в ответе')
        message = item.get('message')
        content = message.get('content') if isinstance(message, dict) else None
        if isinstance(content, str) and content.strip():
            clean = CONTROL.sub('', content).encode('utf-8', 'replace').decode()  # половина символа не должна сорвать запись
            answer['text'] = clean.strip()[:MAX_TEXT]
        sources = item.get('sources')
        if isinstance(sources, list) and sources:
            answer['sources'] = [[host_of(s['url']) if isinstance(s.get('url'), str) else None, s.get('used') is True]
                                 for s in sources[:MAX_SOURCES] if isinstance(s, dict)]
        answer['rejected'] = answer['rejected'] or _either(item, 'isAnswerRejected') is True
        answer['bullet'] = answer['bullet'] or _either(item, 'isBulletAnswer') is True
    if not answer['text'] and not answer['rejected']:
        raise GenError('Нейросеть Яндекса: в ответе нет текста')
    return answer


def ask(ledger, folder_id, key, client_id, question, keep, transport=_http, now=None):
    """Один платный вопрос. Повтора нет: неясный исход считается оплаченным. keep(тело ответа) вызывается до разбора:
    что бы ни случилось дальше, оплаченное уже на диске и исправленный код прочтет его без новой оплаты."""
    if not isinstance(question, str) or not question.strip() or len(question) > 400 or CONTROL.search(question):
        raise GenError('Недопустимый вопрос', unpaid=True)
    if not re.fullmatch(r'[A-Za-z0-9]{1,50}', folder_id or '') or not key:
        raise GenError('Не настроен каталог или ключ', unpaid=True)
    body = {'messages': [{'content': question.strip(), 'role': 'ROLE_USER'}], 'folderId': folder_id, 'searchType': SEARCH_TYPE}
    row = ledger.reserve(client_id, now or dt.datetime.now(dt.timezone.utc))
    ledger.mark(row, 'unknown')
    try:
        raw = transport(body, key)
        keep(raw)
        answer = parse(raw)
    except GenError as error:
        ledger.mark(row, 'unpaid' if error.unpaid else 'rejected' if 'HTTP' in str(error) else 'unknown')
        raise
    ledger.mark(row, 'done')
    return answer
