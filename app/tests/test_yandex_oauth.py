import os
import unittest
import urllib.parse

from echo_api import yandex_oauth as y

KEY = b'k' * 32
import http.client
import urllib.error
from unittest import mock


class T(unittest.TestCase):
    def setUp(self):
        # patch.dict возвращает os.environ к прежнему виду после теста, в том числе pop и записи OAUTH_STATE_KEY внутри тестов (Issue 1002)
        patcher = mock.patch.dict(os.environ, {'YANDEX_CLIENT_ID': 'cid', 'YANDEX_CLIENT_SECRET': 'SECRET-VALUE'})
        patcher.start()
        self.addCleanup(patcher.stop)

    def started(self, now=1000, store=None, session='sess-1'):
        self.store = store or y.MemoryNonceStore()
        url, nonce = y.start(KEY, 'client-7', session, self.store, now)
        return urllib.parse.parse_qs(urllib.parse.urlparse(url).query), nonce

    def cb(self, q, nonce, post=None, session='sess-1', client='client-7', now=1100):
        return y.handle_callback({'code': 'c1', 'state': q['state'][0]}, nonce, session, client, KEY, self.store, post, now)

    def test_url(self):
        q, _ = self.started()
        self.assertEqual(q['redirect_uri'], [y.REDIRECT_URI])
        self.assertEqual(q['scope'], ['login:info metrika:read webmaster:hostinfo webmaster:verify'])
        self.assertEqual(q['response_type'], ['code'])
        self.assertNotIn('client_secret', q)

    def test_state_ok_and_wrong_cookie(self):
        q, nonce = self.started()
        self.assertEqual(y.check_state(KEY, q['state'][0], nonce, 'sess-1', self.store, 1100), 'client-7')
        for bad in ('x', None, ''):
            with self.assertRaises(y.OAuthError):
                y.check_state(KEY, q['state'][0], bad, 'sess-1', self.store, 1100)

    def test_state_expired_and_tampered(self):
        q, nonce = self.started()
        with self.assertRaises(y.OAuthError):
            y.check_state(KEY, q['state'][0], nonce, 'sess-1', self.store, 1000 + y.STATE_TTL + 1)
        with self.assertRaises(y.OAuthError):
            y.check_state(b'z' * 32, q['state'][0], nonce, 'sess-1', self.store, 1100)
        body, sig = q['state'][0].split('.')
        with self.assertRaises(y.OAuthError):
            y.check_state(KEY, body + 'A.' + sig, nonce, 'sess-1', self.store, 1100)

    def test_callback_exchange_hides_secret(self):
        q, nonce = self.started()
        seen = {}

        def post(url, data, headers):
            seen.update(url=url, data=data, headers=headers)
            return {'access_token': 'AT', 'refresh_token': 'RT', 'expires_in': 3600, 'token_type': 'bearer'}
        ref, tok = self.cb(q, nonce, post)
        self.assertEqual((ref, tok.access_token, tok.refresh_token, tok.expires_at), ('client-7', 'AT', 'RT', 4700))
        self.assertEqual(seen['url'], y.TOKEN_URL)
        self.assertNotIn('client_secret', seen['data'])
        self.assertNotIn('AT', repr(tok))
        self.assertNotIn('RT', repr(tok))

    def test_user_denied_and_missing_code(self):
        q, nonce = self.started()
        with self.assertRaises(y.OAuthError):
            y.handle_callback({'error': 'access_denied', 'state': q['state'][0]}, nonce, 'sess-1', 'client-7', KEY, self.store, None, 1100)
        with self.assertRaises(y.OAuthError):
            y.handle_callback({'state': q['state'][0]}, nonce, 'sess-1', 'client-7', KEY, self.store, None, 1100)

    def test_fewer_scopes_rejected(self):
        post = lambda u, d, h: {'access_token': 'a', 'expires_in': 1, 'scope': 'metrika:read'}
        with self.assertRaises(y.OAuthError):
            y.exchange_code('c', post, 0)

    def test_errors_have_no_secrets(self):
        def post(u, d, h):
            raise y.OAuthError('Яндекс OAuth HTTP 400')
        with self.assertRaises(y.OAuthError) as e:
            y.exchange_code('c', post, 0)
        self.assertNotIn('SECRET-VALUE', str(e.exception))
        os.environ.pop('YANDEX_CLIENT_SECRET')
        with self.assertRaises(y.OAuthError) as e:
            y.exchange_code('c', post, 0)
        self.assertNotIn('SECRET', str(e.exception).replace('YANDEX_CLIENT_SECRET', ''))

    def test_refresh(self):
        seen = {}

        def post(u, d, h):
            seen.update(d)
            return {'access_token': 'new', 'refresh_token': 'r2', 'expires_in': 10}
        self.assertEqual(y.refresh('old', post, 5).expires_at, 15)
        self.assertEqual(seen['grant_type'], 'refresh_token')

    def test_key_helper_and_str_key(self):
        with self.assertRaises(y.OAuthError):
            y.start('str-key-' * 8, 'c', 's', y.MemoryNonceStore(), 1)
        with self.assertRaises(y.OAuthError):
            y.start(b'', 'c', 's', y.MemoryNonceStore(), 1)
        os.environ['OAUTH_STATE_KEY'] = 'x' * 40
        self.assertEqual(y.state_key(), b'x' * 40)
        os.environ['OAUTH_STATE_KEY'] = 'short'
        with self.assertRaises(y.OAuthError):
            y.state_key()

    def test_refresh_keeps_old_refresh_token(self):
        post = lambda u, d, h: {'access_token': 'n', 'expires_in': 1}
        self.assertEqual(y.refresh('OLD', post, 0).refresh_token, 'OLD')

    def test_real_http_errors_are_masked(self):
        body = urllib.error.HTTPError('u', 400, 'x', {}, None)
        for exc, text in [(body, 'HTTP 400'), (http.client.IncompleteRead(b''), 'недоступен'), (urllib.error.URLError('SECRET-VALUE'), 'недоступен')]:
            with mock.patch('urllib.request.urlopen', side_effect=exc):
                with self.assertRaises(y.OAuthError) as e:
                    y._http_post(y.TOKEN_URL, {'client_secret': 'SECRET-VALUE'}, {})
            self.assertIn(text, str(e.exception))
            self.assertNotIn('SECRET-VALUE', str(e.exception))

    def test_state_is_single_use(self):
        q, nonce = self.started()
        ok = lambda u, d, h: {'access_token': 'a', 'expires_in': 1}
        self.cb(q, nonce, ok)
        with self.assertRaises(y.OAuthError):
            self.cb(q, nonce, ok)

    def test_other_session_or_client_rejected(self):
        q, nonce = self.started()
        ok = lambda u, d, h: {'access_token': 'a', 'expires_in': 1}
        with self.assertRaises(y.OAuthError):
            self.cb(q, nonce, ok, session='sess-2')
        q, nonce = self.started()
        with self.assertRaises(y.OAuthError):
            self.cb(q, nonce, ok, client='client-8')

    def test_unknown_nonce_rejected_even_if_signed(self):
        q, nonce = self.started()
        self.store.live = {}
        with self.assertRaises(y.OAuthError):
            self.cb(q, nonce, lambda u, d, h: {})

    def test_redact_url(self):
        out = y.redact_url('https://api.echo-ai.tech/auth/yandex/callback?code=SECRETCODE&state=ST.SIG&x=1')
        self.assertNotIn('SECRETCODE', out)
        self.assertNotIn('ST.SIG', out)
        self.assertIn('x=1', out)

    def test_empty_client_or_session_rejected(self):
        with self.assertRaises(y.OAuthError):
            y.start(KEY, None, 's', y.MemoryNonceStore(), 1)
        with self.assertRaises(y.OAuthError):
            y.start(KEY, 'c', '', y.MemoryNonceStore(), 1)
        q, nonce = self.started()
        with self.assertRaises(y.OAuthError):
            self.cb(q, nonce, lambda u, d, h: {}, client=None)

    def test_store_enforces_expiry(self):
        st = y.MemoryNonceStore()
        st.add('n', 100)
        self.assertFalse(st.consume('n', 101))

    def test_redact_case_and_fragment(self):
        out = y.redact_url('https://h/p?Code=AAA&STATE=BBB#access_token=CCC')
        for secret in ('AAA', 'BBB', 'CCC'):
            self.assertNotIn(secret, out)

    def test_user_info(self):
        seen = {}

        def get(url, headers):
            seen.update(url=url, auth=headers['Authorization'])
            return {'id': 123, 'login': 'ivan', 'display_name': 'Иван', 'default_email': 'x@y.z'}

        u = y.fetch_user_info('tok', get)
        self.assertEqual((u.uid, u.login, u.display_name), ('123', 'ivan', 'Иван'))
        self.assertEqual(seen['auth'], 'OAuth tok')
        self.assertNotIn('ivan', repr(u))

    def test_user_info_bad_reply(self):
        for reply in ({}, {'id': '', 'login': 'a'}, {'id': 'x' * 65, 'login': 'a'}, []):
            with self.assertRaises(y.OAuthError):
                y.fetch_user_info('tok', lambda u, h, r=reply: r)

    def test_login_only_requires_login_scope(self):
        post = lambda u, d, h: {'access_token': 'a', 'expires_in': 1, 'scope': 'login:info'}
        tokens = y.exchange_code('c', post, 1000, required=y.LOGIN_SCOPES)
        self.assertEqual(tokens.scope, 'login:info')
        with self.assertRaises(y.OAuthError):
            y.exchange_code('c', post, 1000)  # для подключения аналитики нужны все права

    def test_start_with_login_scopes(self):
        url, _ = y.start(KEY, 'login|v1', 'flow', y.MemoryNonceStore(), 1000, scopes=y.LOGIN_SCOPES)
        self.assertEqual(urllib.parse.parse_qs(urllib.parse.urlparse(url).query)['scope'], ['login:info'])

