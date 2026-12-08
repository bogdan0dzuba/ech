"""Ограниченный клиент управления целями Метрики без автоматических повторов."""
import json
import urllib.error
import urllib.request

ROOT = 'https://api-metrika.yandex.net/management/v1/counter/'
GOALS = frozenset(('lead_submit', 'brief_start', 'contact_click', 'case_open', 'signup_click', 'article_cta_click'))

class MetrikaError(RuntimeError):
    pass

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

def _send(method, url, token, body):
    payload = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=payload, method=method, headers={
        'Authorization': 'OAuth ' + token, 'Content-Type': 'application/json'})
    try:
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=30) as reply:
            raw = reply.read(1_000_001)
            if len(raw) > 1_000_000:
                raise MetrikaError('Ответ слишком большой')
            value = json.loads(raw)
            if not isinstance(value, dict):
                raise MetrikaError('Некорректный ответ')
            return value
    except urllib.error.HTTPError as error:
        code = error.code
        error.close()
        raise MetrikaError('Метрика HTTP %d' % code) from None
    except (OSError, ValueError):
        raise MetrikaError('Метрика недоступна') from None

class MetrikaClient:
    def __init__(self, token_source, transport=_send):
        self.token_source, self.transport = token_source, transport

    def _call(self, counter, method, suffix='', body=None):
        if isinstance(counter, bool) or not str(counter).isdigit() or int(counter) <= 0:
            raise MetrikaError('Некорректный счетчик')
        try:
            token = self.token_source()
            if not isinstance(token, str) or not token:
                raise ValueError
            return self.transport(method, ROOT + str(counter) + suffix, token, body)
        except MetrikaError:
            raise
        except Exception:
            raise MetrikaError('Метрика недоступна') from None

    def get_counter(self, counter):
        return self._call(counter, 'GET')

    def list_goals(self, counter):
        return self._call(counter, 'GET', '/goals')

    def create_goal(self, counter, name):
        if name not in GOALS:
            raise MetrikaError('Недопустимая цель')
        goal = {'name': name, 'type': 'action', 'conditions': [{'type': 'exact', 'url': name}]}
        return self._call(counter, 'POST', '/goals', {'goal': goal})
