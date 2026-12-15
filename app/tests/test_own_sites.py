"""Диагностика сайтов на нашем сервере (Issue #438, решение 102): echo-ai.tech и подтвержденные блоги проверяются,
внутренние имена и адреса нет. Атакующие тесты SSRF: имена api., app., любые другие в нашей зоне, чужое имя на нашем
адресе, переадресация на внутреннее имя, подмена DNS, другие записи нашего адреса, TLS без проверки сертификата.

Сеть поддельная: два локальных сервера (http и https с настоящим TLS и сертификатом от тестового центра), соединение
с «собственным адресом» уходит на них. Так проверяется весь путь Fetcher: разбор адреса, DNS, проверка адреса,
соединение на проверенный адрес, рукопожатие TLS с проверкой имени, Host.
"""
import datetime as dt
import pathlib
import re
import socket
import ssl
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from echo_api import audit_crawl
from echo_api import site_probe as sp

OWN = '159.194.252.11'
PUBLIC = '93.184.216.34'
BLOG = 'blog.client-shop.ru'
NAMES = ('echo-ai.tech', 'www.echo-ai.tech', 'api.echo-ai.tech', 'app.echo-ai.tech', 'grafana.echo-ai.tech',
         BLOG, 'blog.other-shop.ru', 'evil.test', 'shop.test')
CADDYFILE = pathlib.Path(__file__).resolve().parents[2] / 'ops' / 'Caddyfile'


def _certs(tmp):
    """Тестовый центр и сертификат сервера на все имена NAMES. Возвращает (cert.pem, key.pem, ca.pem)."""
    now = dt.datetime.now(dt.timezone.utc)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'test ca 438')])
    ca = (x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name).public_key(ca_key.public_key())
          .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(days=1))
          .not_valid_after(now + dt.timedelta(days=2))
          .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
          .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False, key_encipherment=False,
                                       data_encipherment=False, key_agreement=False, key_cert_sign=True,
                                       crl_sign=True, encipher_only=False, decipher_only=False), critical=True)
          .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
          .sign(ca_key, hashes.SHA256()))
    key = ec.generate_private_key(ec.SECP256R1())
    cert = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, NAMES[0])]))
            .issuer_name(ca_name).public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(days=1)).not_valid_after(now + dt.timedelta(days=2))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(n) for n in NAMES]), critical=False)
            .add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
            .sign(ca_key, hashes.SHA256()))
    paths = [pathlib.Path(tmp) / n for n in ('cert.pem', 'key.pem', 'ca.pem')]
    paths[0].write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    paths[1].write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    paths[2].write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    return [str(p) for p in paths]


class Server:
    """Поддельный наш сервер: маршруты по (Host, путь), журнал запросов. tls: настоящий TLS с сертификатом NAMES."""

    def __init__(self, tls=None):
        self.routes = {}
        self.requests = []
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                host = self.headers.get('Host', '')
                server.requests.append((host, self.path))
                status, headers, body = server.routes.get((host, self.path)) or (
                    404, {'Content-Type': 'text/html'}, '<html><title>404</title></html>')
                body = body.encode()
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        if tls:
            self.httpd.socket = tls.wrap_socket(self.httpd.socket, server_side=True)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def page(body='<html><head><title>Echo AI</title></head><body>ok</body></html>', **headers):
    return 200, dict({'Content-Type': 'text/html; charset=utf-8'}, **headers), body


class OwnSiteCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cert, key, ca = _certs(cls.tmp.name)
        server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server_ctx.load_cert_chain(cert, key)
        cls.https = Server(tls=server_ctx)
        cls.http = Server()
        cls.ca = ca

    @classmethod
    def tearDownClass(cls):
        cls.https.close()
        cls.http.close()
        cls.tmp.cleanup()

    def setUp(self):
        for server in (self.https, self.http):
            server.routes.clear()
            server.requests.clear()
        self.connected = []
        self.resolved = []
        self.dns = {}  # имя -> список адресов; по умолчанию наш адрес
        self.blogs = {BLOG}
        previous = sp.set_own_hosts_source(lambda: frozenset(self.blogs))
        self.addCleanup(sp.set_own_hosts_source, previous)

    def context(self):
        ctx = ssl.create_default_context(cafile=self.ca)  # проверка сертификата и имени, как в бою
        return ctx

    def resolver(self, host, port):
        self.resolved.append(host)
        return list(self.dns.get(host, [OWN]))

    def connector(self, ip, port, timeout):
        self.connected.append((ip, port))
        target = self.https if port == 443 else self.http
        return socket.create_connection(('127.0.0.1', target.port), timeout=timeout)

    def fetcher(self, **kw):
        kw.setdefault('context', self.context())
        return sp.Fetcher(self.resolver, self.connector, kw.pop('context'), **kw)

    def requests(self):
        return self.https.requests + self.http.requests

    def assert_blocked(self, url, code='blocked_address', **kw):
        with self.assertRaises(sp.ProbeError) as caught:
            self.fetcher(**kw).get(url, 4096)
        self.assertEqual(caught.exception.code, code, url)
        self.assertEqual(self.requests(), [], url)
        self.assertEqual(self.connected, [], url)


class AllowedTests(OwnSiteCase):
    def test_echo_ai_tech_https_reaches_our_server_by_name(self):
        self.https.routes[('echo-ai.tech', '/')] = page()
        response = self.fetcher().get('https://echo-ai.tech/', 4096)
        self.assertEqual(response.status, 200)
        self.assertEqual(self.connected, [(OWN, 443)])  # соединение на проверенный адрес, не на имя
        self.assertEqual(self.https.requests, [('echo-ai.tech', '/')])

    def test_www_redirect_and_http_to_https(self):
        self.http.routes[('echo-ai.tech', '/')] = (308, {'Location': 'https://echo-ai.tech/'}, '')
        self.https.routes[('www.echo-ai.tech', '/')] = (301, {'Location': 'https://echo-ai.tech/'}, '')
        self.https.routes[('echo-ai.tech', '/')] = page()
        self.assertEqual(self.fetcher().get('http://echo-ai.tech/', 4096).url, 'https://echo-ai.tech/')
        self.assertEqual(self.fetcher().get('https://www.echo-ai.tech/', 4096).url, 'https://echo-ai.tech/')
        self.assertEqual(set(self.connected), {(OWN, 80), (OWN, 443)})

    def test_verified_blog_on_our_server(self):
        self.https.routes[(BLOG, '/')] = page()
        self.assertEqual(self.fetcher().get('https://%s/' % BLOG, 4096).status, 200)

    def test_public_site_redirect_to_echo_ai_tech(self):
        self.dns['shop.test'] = [PUBLIC]
        self.http.routes[('shop.test', '/')] = (302, {'Location': 'https://echo-ai.tech/'}, '')
        self.https.routes[('echo-ai.tech', '/')] = page()
        self.assertEqual(self.fetcher().get('http://shop.test/', 4096).url, 'https://echo-ai.tech/')
        self.assertEqual(self.connected, [(PUBLIC, 80), (OWN, 443)])

    def test_full_probe_of_echo_ai_tech_like_any_site(self):
        self.https.routes[('echo-ai.tech', '/')] = page(
            '<html><head><title>Echo AI</title><script>ym(12345678,"init",{})</script></head><body></body></html>')
        self.https.routes[('echo-ai.tech', '/robots.txt')] = (
            200, {'Content-Type': 'text/plain'}, 'User-agent: *\nAllow: /\nSitemap: https://echo-ai.tech/sitemap.xml\n')
        self.https.routes[('echo-ai.tech', '/sitemap.xml')] = (
            200, {'Content-Type': 'application/xml'},
            '<?xml version="1.0"?><urlset><url><loc>https://echo-ai.tech/</loc></url></urlset>')
        self.http.routes[('echo-ai.tech', '/')] = (308, {'Location': 'https://echo-ai.tech/'}, '')
        result = sp.probe('https://echo-ai.tech', resolver=self.resolver, connector=self.connector,
                          context=self.context(), same_site_only=True)
        self.assertEqual(result['status'], 'ok', result.get('reason'))
        self.assertEqual(result['metrika']['ids'], ['12345678'])
        self.assertEqual(result['sitemap']['status'], 'ok')
        self.assertTrue(result['https']['http_redirects_to_https'])
        self.assertTrue(all(ip == OWN for ip, _ in self.connected))

    def test_audit_crawl_uses_the_same_check(self):
        # обход аудита и плана берет запросы из site_probe.Fetcher: та же проверка, без копии
        self.https.routes[('echo-ai.tech', '/about/')] = page()
        fetch = audit_crawl.default_fetch('echo-ai.tech', resolver=self.resolver, connector=self.connector,
                                          context=self.context())
        self.assertEqual(fetch('https://echo-ai.tech/about/', 4096).status, 200)
        self.https.requests.clear()
        self.dns['echo-ai.tech'] = [OWN, '10.0.0.7']
        with self.assertRaises(sp.ProbeError) as caught:
            fetch('https://echo-ai.tech/about/', 4096)
        self.assertEqual(caught.exception.code, 'blocked_address')
        self.assertEqual(self.https.requests, [])


class AttackTests(OwnSiteCase):
    def test_internal_names_of_our_zone_are_blocked(self):
        for url in ('https://api.echo-ai.tech/health', 'https://app.echo-ai.tech/', 'http://api.echo-ai.tech/',
                    'https://grafana.echo-ai.tech/', 'https://api.echo-ai.tech./admin'):
            self.assert_blocked(url)

    def test_our_zone_name_in_blog_list_is_still_blocked(self):
        # даже если внутреннее имя попадет в список блогов (ошибка в базе), правило зоны его не пускает
        self.blogs = {'api.echo-ai.tech', 'app.echo-ai.tech', 'grafana.echo-ai.tech'}
        for host in sorted(self.blogs):
            self.assert_blocked('https://%s/' % host)
        self.assert_blocked('https://app.echo-ai.tech/', own_hosts={'app.echo-ai.tech'})

    def test_foreign_name_pointed_at_our_address_is_blocked(self):
        # чужой домен с записью A на наш адрес: не сайт, который мы отдаем
        for url in ('https://evil.test/', 'http://evil.test/', 'https://blog.other-shop.ru/'):
            self.assert_blocked(url)

    def test_unverified_or_disabled_blog_is_blocked(self):
        self.blogs = set()
        self.assert_blocked('https://%s/' % BLOG)

    def test_ip_literal_of_our_server_rejected_before_network(self):
        for url in ('https://159.194.252.11/', 'http://159.194.252.11/', 'https://[::ffff:159.194.252.11]/',
                    'http://2680095755/', 'http://0x9fc2fc0b/'):
            with self.assertRaises(sp.ProbeError) as caught:
                self.fetcher().get(url, 4096)
            self.assertIn(caught.exception.code, ('bad_host', 'bad_url'), url)
        self.assertEqual(self.resolved, [])
        self.assertEqual(self.connected, [])

    def test_redirect_from_our_site_to_internal_name_is_blocked(self):
        for target in ('https://api.echo-ai.tech/api/me', 'https://app.echo-ai.tech/', 'https://evil.test/',
                       'http://127.0.0.1:8000/health', 'http://echo-ai.tech:8000/', 'http://localhost/'):
            self.https.routes[('echo-ai.tech', '/')] = (302, {'Location': target}, '')
            with self.assertRaises(sp.ProbeError) as caught:
                self.fetcher().get('https://echo-ai.tech/', 4096)
            self.assertIn(caught.exception.code, ('blocked_address', 'blocked_redirect'), target)
            self.assertEqual(self.requests(), [('echo-ai.tech', '/')], target)
            self.https.requests.clear()

    def test_redirect_from_public_site_to_internal_name_is_blocked(self):
        self.dns['shop.test'] = [PUBLIC]
        self.http.routes[('shop.test', '/')] = (302, {'Location': 'https://api.echo-ai.tech/'}, '')
        with self.assertRaises(sp.ProbeError) as caught:
            self.fetcher().get('http://shop.test/', 4096)
        self.assertEqual(caught.exception.code, 'blocked_address')
        self.assertEqual(self.connected, [(PUBLIC, 80)])

    def test_dns_rebinding_and_mixed_answers(self):
        # разрешенное имя с внутренним адресом рядом с нашим: отказ целиком
        for answer in ([OWN, '127.0.0.1'], ['127.0.0.1'], [OWN, '10.0.0.1'], [OWN, '::1'], [OWN, '169.254.169.254'],
                       ['::ffff:159.194.252.11'], ['2002:9fc2:fc0b::1'], ['::ffff:7f00:1'], [OWN, 'not-an-ip']):
            self.dns['echo-ai.tech'] = answer
            self.assert_blocked('https://echo-ai.tech/')

    def test_rebinding_between_check_and_connect_does_not_work(self):
        # имя разрешается один раз на запрос, соединение идет на проверенный адрес: второй ответ DNS не используется
        answers = [[OWN], ['127.0.0.1']]

        def resolver(host, port):
            return answers.pop(0) if answers else ['127.0.0.1']
        self.https.routes[('echo-ai.tech', '/')] = page()
        fetcher = sp.Fetcher(resolver, self.connector, self.context())
        self.assertEqual(fetcher.get('https://echo-ai.tech/', 4096).status, 200)
        self.assertEqual(self.connected, [(OWN, 443)])
        self.assertEqual(answers, [['127.0.0.1']])

    def test_our_address_needs_certificate_check(self):
        loose = ssl.create_default_context(cafile=self.ca)
        loose.check_hostname = False
        loose.verify_mode = ssl.CERT_NONE
        self.assert_blocked('https://echo-ai.tech/', context=loose)
        self.assert_blocked('http://echo-ai.tech/', context=loose)
        no_name = ssl.create_default_context(cafile=self.ca)
        no_name.check_hostname = False  # сертификат проверяется, имя нет: тоже отказ
        self.assert_blocked('https://echo-ai.tech/', context=no_name)

    def test_host_header_cannot_be_replaced(self):
        # Caddy выбирает сайт по Host: заголовок из request_headers не может увести запрос на api.
        for key in ('Host', 'host', 'HOST'):
            with self.assertRaises(ValueError):
                self.fetcher().get('https://echo-ai.tech/', 4096, follow=False,
                                   request_headers={key: 'api.echo-ai.tech'})
        self.assertEqual(self.requests(), [])

    def test_wrong_certificate_name_fails_tls(self):
        # сертификат не на это имя: рукопожатие не проходит, запроса нет
        self.blogs = {'blog.no-cert.ru'}
        with self.assertRaises(sp.ProbeError) as caught:
            self.fetcher().get('https://blog.no-cert.ru/', 4096)
        self.assertEqual(caught.exception.code, 'tls')
        self.assertEqual(self.requests(), [])

    def test_explicit_empty_list_closes_our_address(self):
        # проверка ключа ИИ (ai_keys) передает пустой список: на наш сервер ключ не уходит
        self.assert_blocked('https://echo-ai.tech/', own_hosts=frozenset())

    def test_failing_source_keeps_only_static_site(self):
        def broken():
            raise RuntimeError('база недоступна')
        sp.set_own_hosts_source(broken)
        self.assert_blocked('https://%s/' % BLOG)
        self.https.routes[('echo-ai.tech', '/')] = page()
        self.assertEqual(self.fetcher().get('https://echo-ai.tech/', 4096).status, 200)

    def test_list_is_read_only_when_dns_returns_our_address(self):
        calls = []
        sp.set_own_hosts_source(lambda: calls.append(1) or frozenset())
        self.dns['shop.test'] = [PUBLIC]
        self.http.routes[('shop.test', '/')] = page()
        self.fetcher().get('http://shop.test/', 4096)
        self.assertEqual(calls, [])

    def test_ai_keys_fetcher_closes_our_address(self):
        from echo_api import ai_keys
        seen = {}
        real = sp.Fetcher

        def spy(*args, **kw):
            seen.update(kw)
            return real(self.resolver, self.connector, self.context(), **kw)
        sp.Fetcher = spy
        self.addCleanup(setattr, sp, 'Fetcher', real)
        result = ai_keys.fetch_models('https://echo-ai.tech/v1', 'k' * 40)
        self.assertEqual(seen.get('own_hosts'), frozenset())
        self.assertEqual((result.status, result.error), ('failed', 'blocked_address'))
        self.assertEqual(self.requests(), [])

    def test_own_site_name_rules(self):
        allowed = sp.own_hosts()
        self.assertTrue(sp.own_site_name('echo-ai.tech', allowed))
        self.assertTrue(sp.own_site_name('www.echo-ai.tech', allowed))
        self.assertTrue(sp.own_site_name(BLOG, allowed))
        for host in ('api.echo-ai.tech', 'app.echo-ai.tech', 'x.www.echo-ai.tech'):
            self.assertFalse(sp.own_site_name(host, allowed | {host}), host)  # наша зона: даже из списка нет
        for host in ('echo-ai.tech.evil.test', 'evilecho-ai.tech', 'blog.other-shop.ru'):
            self.assertFalse(sp.own_site_name(host, allowed), host)  # чужое имя: только если подтвержденный блог
        self.assertTrue(sp.own_site_name('evilecho-ai.tech', allowed | {'evilecho-ai.tech'}))  # другой домен, не зона
        self.assertTrue(sp.is_own_ip(OWN))
        for ip in ('::ffff:159.194.252.11', '2002:9fc2:fc0b::1', PUBLIC):
            self.assertFalse(sp.is_own_ip(ip), ip)
        self.assertFalse(sp.is_public_ip(OWN))  # без имени наш адрес по-прежнему внутренний


class CaddyfileGuardTests(unittest.TestCase):
    """Исключение держится на том, что Caddy по разрешенному имени отдает только файлы. Если в ops/Caddyfile у такого
    имени (или у общего блока блогов) появится прокси на службу, тест падает: список в site_probe надо пересмотреть."""

    PROXY = re.compile(r'^\s*(reverse_proxy|php_fastcgi|forward_auth|fastcgi)\b'
                       r'|\b(remote_ip|client_ip|private_ranges|remote_host)\b'
                       r'|\{(remote|http\.request\.remote)[}.]', re.M)  # правила по адресу клиента: проба идет с нашего

    def blocks(self):
        text = CADDYFILE.read_text(encoding='utf-8')
        found = {}
        depth, name, body = 0, None, []
        for line in text.splitlines():
            stripped = line.split('#', 1)[0].strip()
            # import файла вне блоков подключает сайты, которых сторож не видит
            self.assertFalse(depth == 0 and stripped.startswith('import'), 'import вне блока: ' + stripped)
            if depth == 0 and stripped.endswith('{'):
                name, body = stripped[:-1].strip(), []
            elif depth >= 1:
                body.append(line)
            depth += stripped.count('{') - stripped.count('}')
            if depth == 0 and name is not None:
                found[name] = '\n'.join(body)
                name = None
        return found

    def expanded(self, blocks, body, seen=()):
        """Тело блока с подставленными сниппетами: `import имя` вставляет текст (имя) как есть (Caddy так и делает)."""
        def sub(match):
            name = match.group(1)
            self.assertNotIn(name, seen, 'цикл import')
            self.assertIn('(%s)' % name, blocks, 'import не сниппета: ' + name)
            return self.expanded(blocks, blocks['(%s)' % name], seen + (name,))
        return re.sub(r'^\s*import\s+(\S+).*$', sub, body, flags=re.M)

    def test_static_names_are_files_only(self):
        blocks = self.blocks()
        blocks = {n: (b if n.startswith('(') else self.expanded(blocks, b)) for n, b in blocks.items()}
        for host in sp.OWN_STATIC_SITES:
            self.assertIn(host, blocks, host)
            self.assertIsNone(self.PROXY.search(blocks[host]), host)
        self.assertIsNone(self.PROXY.search(blocks['https://']), 'общий блок блогов')
        self.assertIn('on_demand', blocks['https://'])

    def test_every_proxy_site_is_closed_for_probe(self):
        blocks = self.blocks()
        blocks = {n: (b if n.startswith('(') else self.expanded(blocks, b)) for n, b in blocks.items()}
        proxied = [n for n, b in blocks.items() if n and n[0] not in '({' and self.PROXY.search(b)]
        self.assertIn('api.echo-ai.tech', proxied)
        for site in proxied:
            for host in site.replace(',', ' ').split():
                host = host.split('://')[-1].split(':')[0]
                self.assertFalse(sp.own_site_name(host, sp.own_hosts() | {host}), host)

    def test_plain_http_sites_only_on_loopback(self):
        # на порту 80 публичного адреса Caddy отвечает только автоматическими переадресациями на https
        for name, body in self.blocks().items():
            if name.startswith('http://'):
                self.assertTrue(name.startswith('http://127.0.0.1:'), name)
                self.assertIn('bind 127.0.0.1', body, name)


if __name__ == '__main__':
    unittest.main()


# ---------------------------------------------------------------- список блогов из базы (нужна тестовая база)

def test_blog_hosts_from_database_only_verified_and_enabled(db):
    import uuid

    from echo_api import own_sites
    from echo_api.models import Client, ClientBlog, now

    rows = (('blog.ok-shop.ru', True, True), ('blog.unverified.ru', False, True), ('blog.disabled.ru', True, False))
    for i, (host, verified, enabled) in enumerate(rows):
        client = Client(id=uuid.uuid4(), name='c%d' % i, slug='own-c%d' % i)
        db.add(client)
        db.flush()
        db.add(ClientBlog(client_id=client.id, host=host, verify_token='a' * 32, enabled=enabled,
                          verified_at=now() if verified else None))
    db.commit()
    own_sites.reset_cache()
    try:
        assert own_sites.blog_hosts() == frozenset({'blog.ok-shop.ru'})
        allowed = sp.own_hosts() if sp._own_hosts_source is own_sites.blog_hosts else None
        assert allowed is not None, 'приложение подключает список блогов к site_probe (main.py)'
        assert sp.own_site_name('blog.ok-shop.ru', allowed)
        assert not sp.own_site_name('blog.unverified.ru', allowed)
        assert not sp.own_site_name('blog.disabled.ru', allowed)
    finally:
        own_sites.reset_cache()


def test_blog_hosts_cache_and_failure(monkeypatch):
    from echo_api import own_sites

    own_sites.reset_cache()
    calls = []

    def broken():
        calls.append(1)
        raise RuntimeError('нет базы')
    monkeypatch.setattr(own_sites, 'session_factory', lambda: broken)
    clock = [100.0]
    try:
        assert own_sites.blog_hosts(clock=lambda: clock[0]) == frozenset()  # сбой = пустой список, не «все»
        assert own_sites.blog_hosts(clock=lambda: clock[0]) == frozenset()
        assert calls == [1]  # повтор в пределах CACHE_SECONDS базу не трогает
        clock[0] += own_sites.CACHE_SECONDS + 1
        own_sites.blog_hosts(clock=lambda: clock[0])
        assert calls == [1, 1]
    finally:
        own_sites.reset_cache()


def test_caddy_guard_sees_imported_snippets():
    # приемка «сломай» PR 444, B1: прокси в сниппете, подключенном через import, тоже ловится
    guard = CaddyfileGuardTests()
    blocks = {'(security)': '\thandle /api/* {\n\t\treverse_proxy 127.0.0.1:8000\n\t}',
              '(ip)': '\t@me remote_ip 159.194.252.11', 'echo-ai.tech': '\timport security\n\tfile_server',
              'blog': '\timport ip'}
    for name in ('echo-ai.tech', 'blog'):
        assert guard.PROXY.search(guard.expanded(blocks, blocks[name])), name
