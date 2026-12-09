import sys
import threading
import time
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from seo.metrika import MetrikaClient, MetrikaError

GOAL = {'name': 'lead_submit', 'type': 'action', 'conditions': [{'type': 'exact', 'url': 'lead_submit'}]}


class FakeMetrika:
    """Подмена сети: хранит цели счетчика, считает вызовы, умеет терять ответ на POST."""
    def __init__(self, goals=None, post_error=None, accept_before_error=True, delay=0):
        self.goals, self.calls = list(goals or []), []
        self.post_error, self.accept_before_error, self.delay = post_error, accept_before_error, delay
        self.lock = threading.Lock()

    def __call__(self, method, url, token, body):
        with self.lock:
            self.calls.append(method)
        if method == 'GET':
            return {'goals': list(self.goals)}
        time.sleep(self.delay)
        if self.post_error:
            if self.accept_before_error:
                self.goals.append(dict(body['goal'], id=len(self.goals) + 1))
            raise self.post_error
        goal = dict(body['goal'], id=len(self.goals) + 1)
        self.goals.append(goal)
        return {'goal': goal}


class MetrikaTests(unittest.TestCase):
    def test_goal_payload_and_counter_route(self):
        calls = []
        def transport(method, url, token, body):
            calls.append((method, url, body))
            return {'goal': {'id': 42}}
        client = MetrikaClient(lambda: 'fake-token', transport)
        client.create_goal(1234, 'lead_submit')
        self.assertEqual(calls[0], ('POST', 'https://api-metrika.yandex.net/management/v1/counter/1234/goals', {'goal': {'name':'lead_submit','type':'action','conditions':[{'type':'exact','url':'lead_submit'}]}}))

    def test_invalid_inputs_and_sanitized_error(self):
        def transport(*args):
            raise RuntimeError('fake-token')
        client = MetrikaClient(lambda: 'fake-token', transport)
        with self.assertRaises(MetrikaError):
            client.create_goal('1/secret', 'lead_submit')
        with self.assertRaises(MetrikaError):
            client.create_goal(1234, 'unapproved')
        with self.assertRaises(MetrikaError) as err:
            client.get_counter(1234)
        self.assertNotIn('fake-token', str(err.exception))

    def test_counter_validation_never_leaks_value_or_type_errors(self):
        client = MetrikaClient(lambda: 'fake-token', FakeMetrika())
        bad = ['\u00b2', '\u0663', '', ' 1', '1 ', '1/2', '-1', '0', 0, -5, True, False, None, 1.5, [], {}, b'12',
               '9' * 40, 10 ** 30]
        for value in bad:
            for call in (client.get_counter, client.list_goals,
                         lambda c: client.create_goal(c, 'lead_submit'), lambda c: client.ensure_goal(c, 'lead_submit')):
                with self.assertRaises(MetrikaError, msg=repr(value)):
                    call(value)
        self.assertEqual(client.get_counter('00123'), {'goals': []})

    def test_goal_name_must_be_an_approved_string(self):
        fake = FakeMetrika()
        client = MetrikaClient(lambda: 'fake-token', fake)
        for name in (['lead_submit'], {'a': 1}, None, 5, b'lead_submit', 'LEAD_SUBMIT', ''):
            for call in (client.create_goal, client.ensure_goal):
                with self.assertRaises(MetrikaError, msg=repr(name)):
                    call(1234, name)
        self.assertEqual(fake.calls, [])

    def test_ensure_goal_creates_once_and_is_idempotent(self):
        fake = FakeMetrika()
        client = MetrikaClient(lambda: 'fake-token', fake)
        goal, created = client.ensure_goal(1234, 'lead_submit')
        self.assertTrue(created)
        self.assertEqual(goal['name'], 'lead_submit')
        again, created = client.ensure_goal(1234, 'lead_submit')
        self.assertFalse(created)
        self.assertEqual(again['id'], goal['id'])
        self.assertEqual(fake.calls, ['GET', 'POST', 'GET'])
        self.assertEqual(len(fake.goals), 1)

    def test_ensure_goal_does_not_post_when_goal_exists(self):
        fake = FakeMetrika([dict(GOAL, id=7)])
        goal, created = MetrikaClient(lambda: 'fake-token', fake).ensure_goal(1234, 'lead_submit')
        self.assertEqual((goal['id'], created), (7, False))
        self.assertEqual(fake.calls, ['GET'])

    def test_ensure_goal_rejects_same_name_with_other_settings(self):
        fake = FakeMetrika([{'id': 3, 'name': 'lead_submit', 'type': 'url', 'conditions': []}])
        with self.assertRaises(MetrikaError):
            MetrikaClient(lambda: 'fake-token', fake).ensure_goal(1234, 'lead_submit')
        self.assertEqual(fake.calls, ['GET'])

    def test_ensure_goal_rejects_malformed_goal_list(self):
        client = MetrikaClient(lambda: 'fake-token', lambda *a: {'goals': 'x'})
        with self.assertRaises(MetrikaError):
            client.ensure_goal(1234, 'lead_submit')

    def test_parallel_ensure_goal_creates_single_goal(self):
        fake = FakeMetrika(delay=0.05)
        client = MetrikaClient(lambda: 'fake-token', fake)
        results, errors = [], []
        def run():
            try:
                results.append(client.ensure_goal(4321, 'lead_submit')[1])
            except Exception as error:  # pragma: no cover
                errors.append(error)
        threads = [threading.Thread(target=run) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual(fake.calls.count('POST'), 1)
        self.assertEqual(sorted(results), [False] * 5 + [True])

    def test_timeout_after_accepted_post_reconciles_without_second_post(self):
        fake = FakeMetrika(post_error=MetrikaError('Метрика недоступна'), accept_before_error=True)
        goal, created = MetrikaClient(lambda: 'fake-token', fake).ensure_goal(1234, 'lead_submit')
        self.assertFalse(created)
        self.assertEqual(goal['name'], 'lead_submit')
        self.assertEqual(fake.calls, ['GET', 'POST', 'GET'])
        self.assertEqual(len(fake.goals), 1)

    def test_failed_post_not_accepted_raises_without_retry(self):
        fake = FakeMetrika(post_error=MetrikaError('Метрика HTTP 500'), accept_before_error=False)
        with self.assertRaises(MetrikaError) as err:
            MetrikaClient(lambda: 'fake-token', fake).ensure_goal(1234, 'lead_submit')
        self.assertEqual(str(err.exception), 'Метрика HTTP 500')
        self.assertEqual(fake.calls.count('POST'), 1)

    def test_unknown_outcome_when_recheck_also_fails(self):
        state = {'n': 0}
        def transport(method, url, token, body):
            state['n'] += 1
            if state['n'] == 1:
                return {'goals': []}
            raise OSError('timeout')
        with self.assertRaises(MetrikaError) as err:
            MetrikaClient(lambda: 'fake-token', transport).ensure_goal(1234, 'lead_submit')
        self.assertIn('неизвестен', str(err.exception))
        self.assertEqual(state['n'], 3)

    def test_ensure_goal_error_does_not_leak_token(self):
        def transport(*args):
            raise RuntimeError('fake-token')
        with self.assertRaises(MetrikaError) as err:
            MetrikaClient(lambda: 'fake-token', transport).ensure_goal(1234, 'lead_submit')
        self.assertNotIn('fake-token', str(err.exception))

    def test_non_dict_transport_reply_is_metrika_error(self):
        for bad in (None, [], 'x'):
            with self.assertRaises(MetrikaError, msg=repr(bad)):
                MetrikaClient(lambda: 'fake-token', lambda *a: bad).ensure_goal(1234, 'lead_submit')
