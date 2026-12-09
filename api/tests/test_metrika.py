import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from seo.metrika import MetrikaClient, MetrikaError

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
