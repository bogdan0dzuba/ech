import contextlib
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from seo import integrations_check as c


def run(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = c.main(list(argv))
    return code, out.getvalue()


class IntegrationsCheckTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = mock.patch.object(c, 'STATE', Path(tmp.name) / 'state')
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_limit_refuses_before_network(self):
        code, out = run('limit')
        self.assertEqual(code, 0, out)
        self.assertIn('сетевых вызовов при отказе: 0', out)
        self.assertIn('0.000', out)

    def test_seed_is_idempotent_and_counted_by_limit(self):
        now = c.dt.datetime(2026, 12, 9, tzinfo=c.dt.timezone.utc)
        with mock.patch.object(c.dt, 'datetime', wraps=c.dt.datetime) as clock:
            clock.now.return_value = now
            self.assertIn('перенесено записей: 5; расход этого месяца, руб.: 0.100', run('seed-ledger')[1])
            self.assertIn('перенесено записей: 0; расход этого месяца, руб.: 0.100', run('seed-ledger')[1])
            code, out = run('limit')
        self.assertEqual(code, 0, out)
        self.assertIn('0.100 (5 запросов); до 100 руб. еще 4995', out)

    def test_same_request_is_not_paid_twice(self):
        calls = []

        class Client:
            def call(self, client_id, method, params):
                calls.append(method)
                return {'totalCount': '1'}

        with mock.patch.object(c.time, 'sleep'), contextlib.redirect_stdout(io.StringIO()):
            for _ in range(2):
                c.wordstat_call(Client(), 'GetTop', 'example')
        self.assertEqual(calls, ['GetTop'])
        exported = __import__('json').loads(run('wordstat-export')[1])
        self.assertEqual((len(exported['responses']), exported['ledger']), (1, []))

    def test_plan_has_thirty_phrases(self):
        self.assertEqual(len(c.plan_phrases()), 30)

    def test_batch2_file_has_62_distinct_phrases(self):
        lines = (Path(c.__file__).resolve().parents[2] / c.BATCH2).read_text(encoding='utf-8').splitlines()
        phrases = [x.strip() for x in lines if x.strip()]
        self.assertEqual((len(phrases), len(set(phrases))), (62, 62))

    def test_psi_error_prints_only_machine_codes(self):
        body = {'error': {'status': 'PERMISSION_DENIED', 'message': 'fake-private',
                          'details': [{'reason': 'API_KEY_IP_ADDRESS_BLOCKED'}]}}
        with mock.patch.object(c, 'secret', return_value='fake-private'), \
                mock.patch.object(c, 'fetch', return_value=(403, body)), \
                mock.patch.object(c.socket, 'getaddrinfo', c.socket.getaddrinfo):
            code, out = run('psi')
        self.assertEqual(code, 1)
        self.assertIn('API_KEY_IP_ADDRESS_BLOCKED', out)
        self.assertNotIn('fake-private', out)

    def test_yandex_app_distinguishes_wrong_secret(self):
        for error, expected in [('invalid_grant', 0), ('invalid_client', 1)]:
            with mock.patch.object(c, 'token_request', return_value=(400, {'error': error})):
                self.assertEqual(run('yandex-app')[0], expected)


if __name__ == '__main__':
    unittest.main()
