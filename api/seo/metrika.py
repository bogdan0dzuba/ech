"""Ограниченный клиент управления целями Метрики без автоматических повторов."""
import json
import threading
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

def _counter_id(counter):
    """Положительный int или строка из ASCII-цифр; иначе MetrikaError (без ValueError/TypeError)."""
    if isinstance(counter, int) and not isinstance(counter, bool):
        value = counter
    elif isinstance(counter, str) and counter.isascii() and counter.isdigit() and len(counter) <= 18:
        value = int(counter)
    else:
        raise MetrikaError('Некорректный счетчик')
    if value <= 0 or value >= 10 ** 18:
        raise MetrikaError('Некорректный счетчик')
    return value


def _goal_name(name):
    if not isinstance(name, str) or name not in GOALS:
        raise MetrikaError('Недопустимая цель')
    return name


def _matches(goal, name):
    """Цель из списка Метрики с этим именем настроена так же, как создаем мы."""
    if goal.get('type', 'action') != 'action':
        return False
    conditions = goal.get('conditions')
    if conditions is None:  # ответ списка может не содержать условий: не считаем это расхождением
        return True
    return isinstance(conditions, list) and any(
        isinstance(c, dict) and c.get('type') == 'exact' and c.get('url') == name for c in conditions)


class MetrikaClient:
    # Блокировки по счетчику живут в процессе: защищают от параллельных вызовов ensure_goal
    # в одном процессе. Между процессами защиты нет, ее даст вызывающий код (блокировка в БД).
    _locks = {}
    _locks_guard = threading.Lock()

    def __init__(self, token_source, transport=_send):
        self.token_source, self.transport = token_source, transport

    @classmethod
    def _lock_for(cls, counter):
        with cls._locks_guard:
            return cls._locks.setdefault(counter, threading.Lock())

    def _call(self, counter, method, suffix='', body=None):
        counter = _counter_id(counter)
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
        """Низкоуровневый POST без проверки наличия. Для рабочего кода использовать ensure_goal."""
        _goal_name(name)
        goal = {'name': name, 'type': 'action', 'conditions': [{'type': 'exact', 'url': name}]}
        return self._call(counter, 'POST', '/goals', {'goal': goal})

    def _find_goal(self, counter, name):
        reply = self.list_goals(counter)
        goals = reply.get('goals') if isinstance(reply, dict) else None
        if not isinstance(goals, list):
            raise MetrikaError('Некорректный ответ')
        found = [g for g in goals if isinstance(g, dict) and g.get('name') == name]
        if not found:
            return None
        if not any(_matches(g, name) for g in found):
            raise MetrikaError('Цель с таким именем настроена иначе')
        return next(g for g in found if _matches(g, name))

    def ensure_goal(self, counter, name):
        """Гарантирует цель: возвращает (goal, created); created=False и когда цель найдена после неясного исхода POST. POST вслепую не повторяется.

        Сначала читается список целей; создаем только отсутствующую. Вызовы по одному
        счетчику идут по очереди (в одном процессе). Если POST завершился ошибкой или
        тайм-аутом, исход неизвестен: список читается заново, и цель, принятая Метрикой,
        признается существующей; если ее нет, ошибка наружу без второго POST.
        """
        counter = _counter_id(counter)
        _goal_name(name)
        with self._lock_for(counter):
            goal = self._find_goal(counter, name)
            if goal is not None:
                return goal, False
            try:
                reply = self.create_goal(counter, name)
            except MetrikaError:
                try:
                    goal = self._find_goal(counter, name)
                except MetrikaError:
                    raise MetrikaError('Исход создания цели неизвестен, проверьте список целей') from None
                if goal is None:
                    raise
                return goal, False  # цель есть, но создали ли ее мы, неизвестно
            created = reply.get('goal') if isinstance(reply, dict) else None
            return (created if isinstance(created, dict) else {'name': name}), True
