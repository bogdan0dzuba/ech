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

    def test_plan_has_thirty_phrases(self):
        self.assertEqual(len(c.plan_phrases()), 30)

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
