import datetime as dt
import socket
import ssl
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from echo_api import site_probe as sp

PUBLIC = '93.184.216.34'

WP_HOME = '''<html><head><meta name="generator" content="WordPress 6.4.2">
<script src="/wp-content/themes/x/app.js"></script></head><body>hi</body></html>'''
TILDA_HOME = '''<html><head><script src="https://static.tildacdn.com/js/tilda-fallback-1.0.min.js"></script></head>
<body><div id="allrecords" class="t-records" data-tilda-project-id="123"></div></body></html>'''
BITRIX_HOME = '''<html><head><script src="/bitrix/js/main/core/core.js"></script>
<link href="/bitrix/templates/main/styles.css" rel="stylesheet"></head><body></body></html>'''
YM_HOME = '''<html><head><script>(function(m,e,t,r,i,k,a){})(window,document,"script","https://mc.yandex.ru/metrika/tag.js","ym");
ym(114964106, "init", {clickmap:true});</script>
<noscript><div><img src="https://mc.yandex.ru/watch/114964106" /></div></noscript>
<script>ym(22334455,'init',{});</script></head><body></body></html>'''


class Site:
    """Поддельный сервер: маршруты по имени сайта (Host) и пути. Ответ: (код, заголовки, тело)."""

    def __init__(self):
        self.routes = {}
        self.requests = []
        site = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                host = self.headers.get('Host', '')
                site.requests.append((host, self.path, self.headers.get('User-Agent'),
                                      self.headers.get('Accept-Encoding')))
                route = site.routes.get((host, self.path)) or site.routes.get(('*', self.path))
                if callable(route):
                    route(self)
                    return
                status, headers, body = route or (404, {}, b'not found')
                if isinstance(body, str):
                    body = body.encode()
                self.send_response(status)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()

    def connector(self, ip, port, timeout):
        # соединение с «внешним» адресом уходит на поддельный сервер; порт 80 из адреса сохраняется в проверках
        return socket.create_connection(('127.0.0.1', self.port), timeout=timeout)

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def html(body, **headers):
    return 200, dict({'Content-Type': 'text/html; charset=utf-8'}, **headers), body


class ProbeCase(unittest.TestCase):
    def setUp(self):
        self.site = Site()
        self.addCleanup(self.site.close)
        self.resolved = []

    def resolver(self, host, port):
        self.resolved.append(host)
        return [PUBLIC]

    def run_probe(self, url='http://site.test/', **kw):
        kw.setdefault('resolver', self.resolver)
        kw.setdefault('connector', self.site.connector)
        return sp.probe(url, **kw)

    def home(self, response, host='site.test'):
        self.site.routes[(host, '/')] = response


class EngineTests(ProbeCase):
    def test_wordpress_by_generator(self):
        self.home(html(WP_HOME))
        result = self.run_probe()
        self.assertEqual(result['engine']['value'], 'wordpress')
        self.assertIn('generator: WordPress 6.4.2', result['engine']['evidence'])

    def test_wordpress_by_wp_json(self):
        self.home(html('<html><body>plain</body></html>'))
        self.site.routes[('site.test', '/wp-json/')] = (
            200, {'Content-Type': 'application/json'}, '{"name":"x","namespaces":["oembed/1.0","wp/v2"]}')
        result = self.run_probe()
        self.assertEqual(result['engine']['value'], 'wordpress')
        self.assertTrue(any('wp-json' in e for e in result['engine']['evidence']))

    def test_wordpress_by_link_header_and_two_weak_signs(self):
        self.home(html('<body>x</body>', Link='<https://site.test/wp-json/>; rel="https://api.w.org/"'))
        self.assertEqual(self.run_probe()['engine']['value'], 'wordpress')
        self.home(html('<link href="/wp-content/a.css"><script src="/wp-includes/j.js"></script>'))
        self.assertEqual(self.run_probe()['engine']['value'], 'wordpress')

    def test_one_weak_sign_is_unknown(self):
        self.home(html('<img src="/wp-content/uploads/a.png">'))
        result = self.run_probe()
        self.assertEqual(result['engine'], {'value': 'unknown', 'evidence': []})

    def test_wp_json_that_is_not_wordpress_is_ignored(self):
        self.home(html('<body>x</body>'))
        self.site.routes[('site.test', '/wp-json/')] = html('<html>404 soft page</html>')
        self.assertEqual(self.run_probe()['engine']['value'], 'unknown')

    def test_tilda(self):
        self.home(html(TILDA_HOME))
        result = self.run_probe()
        self.assertEqual(result['engine']['value'], 'tilda')
        self.assertGreaterEqual(len(result['engine']['evidence']), 2)

    def test_bitrix_by_two_weak_signs(self):
        self.home(html(BITRIX_HOME))
        self.assertEqual(self.run_probe()['engine']['value'], 'bitrix')

    def test_bitrix_by_header_and_cookie(self):
        self.home(html('<body>x</body>', **{'X-Powered-CMS': 'Bitrix Site Manager'}))
        self.assertEqual(self.run_probe()['engine']['value'], 'bitrix')
        self.home(html('<body>x</body>', **{'Set-Cookie': 'BITRIX_SM_GUEST_ID=1; path=/'}))
        self.assertEqual(self.run_probe()['engine']['value'], 'bitrix')

    def test_unknown_for_unrecognised_site(self):
        self.home(html('<html><head><title>x</title></head></html>'))
        self.assertEqual(self.run_probe()['engine']['value'], 'unknown')

    def test_conflicting_strong_signs_give_unknown(self):
        self.home(html(WP_HOME + TILDA_HOME))
        result = self.run_probe()
        self.assertEqual(result['engine']['value'], 'unknown')
        self.assertIn('tilda', result['engine']['evidence'][0])

    def test_generator_text_is_cut(self):
        self.home(html('<meta name="generator" content="WordPress %s">' % ('A' * 500)))
        evidence = self.run_probe()['engine']['evidence'][0]
        self.assertLessEqual(len(evidence), 100)


class MetrikaTests(ProbeCase):
    def test_several_counters_found(self):
        self.home(html(YM_HOME))
        metrika = self.run_probe()['metrika']
        self.assertEqual(metrika['status'], 'found')
        self.assertEqual(metrika['ids'], ['114964106', '22334455'])

    def test_old_ya_metrika_and_yacounter(self):
        for body, expected in (
                ('<script>new Ya.Metrika({id:1234567, webvisor:true});</script>', '1234567'),
                ('<script>new Ya.Metrika2({ id: "7654321" });</script>', '7654321'),
                ('<script>window.yaCounter55566677 = 1;</script>', '55566677'),
                ('<script src="https://mc.yandex.ru/metrika/tag.js?id=99887766"></script>', '99887766')):
            self.home(html(body))
            self.assertEqual(self.run_probe()['metrika']['ids'], [expected], body)

    def test_tag_manager_is_not_determined_not_absent(self):
        self.home(html('<script src="https://www.googletagmanager.com/gtm.js?id=GTM-ABC"></script>'))
        metrika = self.run_probe()['metrika']
        self.assertEqual(metrika['status'], 'not_determined')
        self.assertEqual(metrika['tag_managers'], ['Google Tag Manager'])

    def test_not_found_is_worded_carefully(self):
        self.home(html('<html><body>nothing</body></html>'))
        metrika = self.run_probe()['metrika']
        self.assertEqual(metrika['status'], 'not_found_in_html')
        self.assertEqual(metrika['ids'], [])
        self.assertIn('внешних скриптов', metrika['reason'])

    def test_truncated_page_is_not_determined(self):
        self.home(html('<p>x</p>' * (sp.LIMIT_PAGE // 8 + 100)))
        result = self.run_probe()
        self.assertTrue(result['response']['truncated'])
        self.assertEqual(result['metrika']['status'], 'not_determined')

    def test_short_numbers_are_not_counters(self):
        self.home(html('<script>ym(123, "init")</script>'))
        self.assertEqual(self.run_probe()['metrika']['ids'], [])


class GoogleTests(ProbeCase):
    """GA4 и метатеги подтверждения прав (Issue #338)."""

    def test_ga4_ids_found_in_gtag(self):
        self.home(html('<script async src="https://www.googletagmanager.com/gtag/js?id=G-ABC1234"></script>'
                       "<script>gtag('config', 'G-ABC1234'); gtag(\"config\", \"G-XYZ9876\");"
                       "gtag('config', 'UA-1234-1');</script>"))
        ga4 = self.run_probe()['ga4']
        self.assertEqual(ga4, {'status': 'found', 'ids': ['G-ABC1234', 'G-XYZ9876']})

    def test_ga4_behind_tag_manager_is_not_determined(self):
        self.home(html('<script src="https://www.googletagmanager.com/gtm.js?id=GTM-ABC"></script>'))
        self.assertEqual(self.run_probe()['ga4']['status'], 'not_determined')

    def test_ga4_absent_is_worded_carefully(self):
        self.home(html('<p>G-ABC1234 в тексте не поток</p>'))
        ga4 = self.run_probe()['ga4']
        self.assertEqual(ga4['status'], 'not_found_in_html')
        self.assertIn('внешних скриптов', ga4['reason'])

    def test_google_tag_without_g_id_is_not_determined(self):
        for body in ('<script src="https://www.googletagmanager.com/gtag/js?id=GT-ABCD123"></script>',
                     "<script>gtag('config', 'AW-123456');</script>",
                     '<noscript><iframe src="https://www.googletagmanager.com/ns.html?id=GTM-ABC"></iframe></noscript>'):
            self.home(html(body))
            self.assertEqual(self.run_probe()['ga4']['status'], 'not_determined', body)

    def test_ga4_url_case_and_escaped_equals(self):
        self.home(html('<script src="https://www.GoogleTagManager.com/gtag/js?id&#61;G-ABC1234"></script>'))
        self.assertEqual(self.run_probe()['ga4']['ids'], ['G-ABC1234'])

    def test_truncated_page_verification_is_no_data(self):
        self.home(html('<p>x</p>' * (sp.LIMIT_PAGE // 8 + 100)))
        self.assertIsNone(self.run_probe()['verification'])

    def test_truncated_page_missing_tag_is_unknown(self):
        self.home(html('<meta name="google-site-verification" content="abc"><p>x</p>' + '<p>x</p>' * (sp.LIMIT_PAGE // 8 + 100)))
        self.assertEqual(self.run_probe()['verification'], {'google': True, 'yandex': None})

    def test_verification_meta_presence_only(self):
        self.home(html('<meta name="google-site-verification" content="abcDEF123">'))
        result = self.run_probe()
        self.assertEqual(result['verification'], {'google': True, 'yandex': False})
        self.assertNotIn('abcDEF123', str(result))


class PageChecksTests(ProbeCase):
    def test_result_has_date_and_page_facts(self):
        self.home(html(WP_HOME))
        now = dt.datetime(2026, 12, 9, 12, 0, tzinfo=dt.timezone.utc)
        result = self.run_probe(now=now)
        self.assertEqual(result['checked_at'], '2026-12-09T12:00:00Z')
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['response']['status'], 200)
        self.assertIn('text/html', result['response']['content_type'])

    def test_own_user_agent_and_no_compression(self):
        self.home(html(WP_HOME))
        self.run_probe()
        agents = {r[2] for r in self.site.requests}
        self.assertEqual(agents, {sp.USER_AGENT})
        self.assertEqual({r[3] for r in self.site.requests}, {'identity'})

    def test_noindex_in_meta_and_header(self):
        self.home(html('<meta name="robots" content="noindex, nofollow">'))
        noindex = self.run_probe()['noindex']
        self.assertTrue(noindex['noindex'])
        self.home(html('<body>x</body>', **{'X-Robots-Tag': 'noindex'}))
        self.assertTrue(self.run_probe()['noindex']['noindex'])
        self.home(html('<meta name="yandex" content="noindex">'))
        self.assertTrue(self.run_probe()['noindex']['noindex'])
        self.home(html('<meta name="robots" content="index, follow">'))
        self.assertFalse(self.run_probe()['noindex']['noindex'])

    def test_https_flags_for_plain_http_site(self):
        self.home(html(WP_HOME))
        result = self.run_probe()
        self.assertFalse(result['https']['final_https'])
        self.assertFalse(result['https']['http_redirects_to_https'])

    def test_redirect_chain_is_recorded(self):
        self.site.routes[('site.test', '/')] = (301, {'Location': 'http://www.site.test/'}, '')
        self.home(html(WP_HOME), host='www.site.test')
        result = self.run_probe()
        self.assertEqual(result['final_url'], 'http://www.site.test/')
        self.assertEqual(result['response']['redirects'], [{'status': 301, 'url': 'http://site.test/'}])
        self.assertEqual(result['engine']['value'], 'wordpress')

    def test_redirect_does_not_resend_response_headers(self):
        """Заголовки ответа редиректа не уходят заголовками следующего запроса (замечание /code-review к #48)."""
        seen = {}

        def target(handler):
            seen.update({k.lower(): v for k, v in handler.headers.items()})
            body = WP_HOME.encode()
            handler.send_response(200)
            handler.send_header('Content-Type', 'text/html; charset=utf-8')
            handler.send_header('Content-Length', str(len(body)))
            handler.end_headers()
            handler.wfile.write(body)

        self.site.routes[('site.test', '/')] = (301, {'Location': 'http://www.site.test/', 'Set-Cookie': 'a=b'},
                                                'moved here')
        self.site.routes[('www.site.test', '/')] = target
        result = self.run_probe()
        self.assertEqual(result['engine']['value'], 'wordpress')
        self.assertFalse({'location', 'set-cookie', 'content-length'} & set(seen))

    def test_robots_and_sitemap_from_robots(self):
        self.home(html(WP_HOME))
        self.site.routes[('site.test', '/robots.txt')] = (
            200, {'Content-Type': 'text/plain'},
            'User-agent: *\nDisallow: /admin\n\nUser-agent: Yandex\nDisallow: /\nSitemap: http://site.test/map.xml\n')
        self.site.routes[('site.test', '/map.xml')] = (
            200, {'Content-Type': 'application/xml'},
            '<?xml version="1.0"?><urlset><url><loc>http://site.test/a</loc></url>'
            '<url><loc>http://site.test/b</loc></url></urlset>')
        result = self.run_probe()
        self.assertTrue(result['robots']['exists'])
        self.assertFalse(result['robots']['blocks_all'])
        self.assertTrue(result['robots']['blocks_yandex'])
        self.assertEqual(result['sitemap'], {
            'status': 'ok', 'exists': True, 'url': 'http://site.test/map.xml', 'kind': 'urlset',
            'entries': 2, 'truncated': False, 'from_robots': True})

    def test_robots_blocks_all(self):
        self.assertTrue(sp.parse_robots('User-agent: *\nDisallow: /\n')['blocks_all'])
        self.assertFalse(sp.parse_robots('User-agent: *\nDisallow:\n')['blocks_all'])
        self.assertFalse(sp.parse_robots('User-agent: *\nDisallow: /\nUser-agent: Yandex\nDisallow:\n'
                                         )['blocks_yandex'])

    def test_robots_with_bom_allow_and_wildcard(self):
        self.assertTrue(sp.parse_robots('\ufeffUser-agent: *\nDisallow: /\n')['blocks_all'])
        self.assertFalse(sp.parse_robots('User-agent: *\nDisallow: /\nAllow: /\n')['blocks_all'])
        self.assertTrue(sp.parse_robots('User-agent: *\nDisallow: /*\n')['blocks_all'])

    def test_relative_sitemap_in_robots_and_fallback(self):
        self.home(html(WP_HOME))
        self.site.routes[('site.test', '/robots.txt')] = (200, {'Content-Type': 'text/plain'},
                                                          'User-agent: *\nSitemap: /map.xml\nSitemap: sitemap2.xml\n')
        self.site.routes[('site.test', '/sitemap.xml')] = (
            200, {}, '<urlset xmlns:x="u"><url><x:loc>http://site.test/a</x:loc></url></urlset>')
        sitemap = self.run_probe()['sitemap']
        self.assertEqual((sitemap['exists'], sitemap['url'], sitemap['entries']),
                         (True, 'http://site.test/sitemap.xml', 1))
        self.assertEqual({r[0] for r in self.site.requests}, {'site.test'})

    def test_gzip_or_unreadable_sitemap_is_no_data_not_missing(self):
        self.home(html(WP_HOME))
        self.site.routes[('site.test', '/sitemap.xml')] = (200, {}, b'\x1f\x8b\x08\x00binary')
        sitemap = self.run_probe()['sitemap']
        self.assertEqual(sitemap['status'], 'no_data')
        self.site.routes[('site.test', '/sitemap.xml')] = (200, {}, '<html>not a sitemap</html>')
        self.assertEqual(self.run_probe()['sitemap']['status'], 'no_data')

    def test_hostile_wp_json_does_not_crash(self):
        self.home(html('<body>x</body>'))
        self.site.routes[('site.test', '/wp-json/')] = (200, {}, '[' * 200000)
        self.assertEqual(self.run_probe()['engine']['value'], 'unknown')

    def test_missing_robots_and_sitemap(self):
        self.home(html(WP_HOME))
        result = self.run_probe()
        self.assertEqual(result['robots']['exists'], False)
        self.assertEqual(result['sitemap']['exists'], False)

    def test_default_sitemap_index(self):
        self.home(html(WP_HOME))
        self.site.routes[('site.test', '/sitemap.xml')] = (
            200, {}, '<sitemapindex><sitemap><loc>http://site.test/s1.xml</loc></sitemap></sitemapindex>')
        sitemap = self.run_probe()['sitemap']
        self.assertEqual((sitemap['kind'], sitemap['entries'], sitemap['from_robots']), ('index', 1, False))

    def test_sitemap_xml_bomb_is_not_parsed(self):
        self.home(html(WP_HOME))
        bomb = ('<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;&a;">]>'
                '<urlset><url><loc>&b;</loc></url></urlset>')
        self.site.routes[('site.test', '/sitemap.xml')] = (200, {}, bomb)
        self.assertEqual(self.run_probe()['sitemap']['entries'], 1)

    def test_error_page_gives_no_data_not_no_counter(self):
        self.site.routes[('site.test', '/')] = (503, {'Content-Type': 'text/html'}, 'maintenance')
        result = self.run_probe()
        self.assertEqual(result['status'], 'bad_response')
        for section in ('engine', 'metrika', 'noindex'):
            self.assertEqual(result[section]['status'], 'no_data', section)
        self.assertIsNone(result['engine']['value'])

    def test_unreachable_site_is_no_data(self):
        def refuse(ip, port, timeout):
            raise ConnectionRefusedError()
        result = self.run_probe(connector=refuse)
        self.assertEqual(result['status'], 'unavailable')
        self.assertEqual(result['reason_code'], 'connection')
        for section in ('engine', 'metrika', 'https', 'robots', 'sitemap', 'noindex'):
            self.assertEqual(result[section]['status'], 'no_data', section)
        self.assertNotIn('ids', result['metrika'])

    def test_dns_failure_is_no_data(self):
        def broken(host, port):
            raise OSError('nxdomain')
        result = self.run_probe(resolver=broken)
        self.assertEqual((result['status'], result['reason_code']), ('unavailable', 'dns'))

    def test_tls_error_is_reported(self):
        def bad_tls(ip, port, timeout):
            raise ssl.SSLCertVerificationError('bad cert')
        result = self.run_probe('https://site.test/', connector=bad_tls)
        self.assertEqual(result['reason_code'], 'tls')

    def test_timeout_total(self):
        ticks = iter([0.0, 0.0, 0.0] + [100.0] * 50)
        result = self.run_probe(clock=lambda: next(ticks))
        self.assertEqual(result['reason_code'], 'timeout')

    def test_slow_server_times_out(self):
        def slow(handler):
            time.sleep(1.0)
        self.site.routes[('site.test', '/')] = slow
        original = sp.CONNECT_TIMEOUT
        sp.CONNECT_TIMEOUT = 0.2
        self.addCleanup(setattr, sp, 'CONNECT_TIMEOUT', original)
        self.assertEqual(self.run_probe()['reason_code'], 'timeout')

    def test_body_limit(self):
        self.home(html('x' * (sp.LIMIT_PAGE * 2)))
        result = self.run_probe()
        self.assertTrue(result['response']['truncated'])


class DeadlineTests(ProbeCase):
    """Общий срок пробы жесткий: медленный сервер не держит ее дольше срока (B1 независимой проверки)."""

    def setUp(self):
        super().setUp()
        for name, value in (('TOTAL_TIMEOUT', 1.5), ('CONNECT_TIMEOUT', 1.0)):
            original = getattr(sp, name)
            setattr(sp, name, value)
            self.addCleanup(setattr, sp, name, original)

    def timed(self, **kw):
        started = time.monotonic()
        result = self.run_probe(**kw)
        return result, time.monotonic() - started

    def test_body_one_byte_at_a_time(self):
        def drip(handler):
            handler.send_response(200)
            handler.send_header('Content-Type', 'text/html')
            handler.send_header('Content-Length', '1000')
            handler.end_headers()
            try:
                for _ in range(1000):
                    handler.wfile.write(b'x')
                    handler.wfile.flush()
                    time.sleep(0.3)
            except OSError:
                pass
        self.site.routes[('site.test', '/')] = drip
        result, spent = self.timed()
        self.assertLess(spent, sp.TOTAL_TIMEOUT + 2.0)
        self.assertEqual(result['status'], 'unavailable')
        self.assertEqual(result['reason_code'], 'timeout')

    def test_headers_one_byte_at_a_time(self):
        def drip(handler):
            try:
                for byte in b'HTTP/1.1 200 OK\r\nX-A: ' + b'a' * 500:
                    handler.wfile.write(bytes([byte]))
                    handler.wfile.flush()
                    time.sleep(0.3)
            except OSError:
                pass
        self.site.routes[('site.test', '/')] = drip
        result, spent = self.timed()
        self.assertLess(spent, sp.TOTAL_TIMEOUT + 2.0)
        self.assertEqual(result['reason_code'], 'timeout')

    def test_many_silent_addresses(self):
        calls = []

        def silent(ip, port, timeout):
            calls.append(ip)
            time.sleep(min(timeout, 0.5))
            raise TimeoutError()
        ips = ['93.184.216.%d' % n for n in range(1, 13)]
        result, spent = self.timed(resolver=lambda h, p: ips, connector=silent)
        self.assertLessEqual(len(calls), sp.MAX_ADDRESSES)
        self.assertLess(spent, sp.TOTAL_TIMEOUT + 2.0)
        self.assertEqual(result['status'], 'unavailable')

    def test_default_resolver_gets_deadline(self):
        seen = []
        original = sp.resolve

        def spy(host, port, timeout=None):
            seen.append(timeout)
            return [PUBLIC]
        sp.resolve = spy
        self.addCleanup(setattr, sp, 'resolve', original)
        self.home(html(WP_HOME))
        fetcher = sp.Fetcher(resolver=spy, connector=self.site.connector)
        fetcher.resolver = sp.resolve  # как в боевом вызове: по умолчанию подставляется resolve
        fetcher.get('http://site.test/', 4096)
        self.assertTrue(seen and seen[0] is not None and seen[0] <= sp.TOTAL_TIMEOUT)


class RobustnessTests(ProbeCase):
    def test_cyrillic_path_and_redirect_do_not_raise(self):
        self.site.routes[('site.test', '/%D0%BA%D0%B0%D1%82%D0%B0%D0%BB%D0%BE%D0%B3')] = html(WP_HOME)
        result = self.run_probe('http://site.test/каталог')
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['engine']['value'], 'wordpress')

    def test_raw_utf8_location(self):
        def redirect(handler):
            handler.wfile.write(b'HTTP/1.1 301 Moved\r\nContent-Length: 0\r\nConnection: close\r\n'
                                b'Location: /' + 'каталог'.encode('utf-8') + b'\r\n\r\n')
        self.site.routes[('site.test', '/')] = redirect
        self.site.routes[('site.test', '/%D0%BA%D0%B0%D1%82%D0%B0%D0%BB%D0%BE%D0%B3')] = html(WP_HOME)
        result = self.run_probe()
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['engine']['value'], 'wordpress')

    def test_space_in_location_is_encoded(self):
        self.site.routes[('site.test', '/')] = (302, {'Location': '/a b'}, '')
        self.site.routes[('site.test', '/a%20b')] = html(WP_HOME)
        self.assertEqual(self.run_probe()['status'], 'ok')

    def test_unexpected_error_becomes_no_data(self):
        def boom(host, port):
            raise RuntimeError('unexpected')
        result = self.run_probe(resolver=boom)
        self.assertEqual((result['status'], result['reason_code']), ('unavailable', 'internal'))
        self.assertEqual(result['engine']['status'], 'no_data')

    def test_rejected_url_is_cut(self):
        result = self.run_probe('ftp://' + 'a' * 5000)
        self.assertEqual(result['status'], 'rejected')
        self.assertLessEqual(len(result['url']), sp.MAX_URL)

    def test_noindex_none_token_and_yandexbot_group(self):
        self.home(html('<meta name="robots" content="none">'))
        self.assertTrue(self.run_probe()['noindex']['noindex'])
        self.home(html('<body>x</body>', **{'X-Robots-Tag': 'none'}))
        self.assertTrue(self.run_probe()['noindex']['noindex'])
        self.home(html('<meta name="robots" content="index, follow, max-snippet:-1">'))
        self.assertFalse(self.run_probe()['noindex']['noindex'])
        self.assertTrue(sp.parse_robots('User-agent: YandexBot\nDisallow: /\n')['blocks_yandex'])
        self.assertFalse(sp.parse_robots('User-agent: YandexMetrika\nDisallow: /\n')['blocks_yandex'])

    def test_tilda_main_metrika_id(self):
        self.home(html(TILDA_HOME + "<script>window.mainMetrikaId = '88776655';</script>"))
        metrika = self.run_probe()['metrika']
        self.assertEqual(metrika['ids'], ['88776655'])
        self.assertIn('не сверен', metrika['notes'][0])

    def test_bot_check_page_is_no_data(self):
        for body in ('<html><head><title>Just a moment...</title></head><body>checking</body></html>',
                     '<html><body>Protected by DDoS-Guard</body></html>'):
            self.home(html(body))
            result = self.run_probe()
            self.assertEqual(result['status'], 'bot_check', body)
            self.assertEqual(result['engine']['status'], 'no_data')
            self.assertEqual(result['metrika']['status'], 'no_data')

    def test_bot_word_in_footer_of_normal_page_is_not_a_wall(self):
        self.home(html('<html><body>' + 'text ' * 1500 + 'Protected by DDoS-Guard</body></html>'))
        self.assertEqual(self.run_probe()['status'], 'ok')

    def test_bot_word_on_real_site_with_counter_is_still_read(self):
        self.home(html(YM_HOME + '<!-- qrator -->'))
        self.assertEqual(self.run_probe()['metrika']['status'], 'found')


class SsrfTests(ProbeCase):
    def assert_rejected(self, url, code):
        result = self.run_probe(url)
        self.assertEqual(result['status'], 'rejected', url)
        self.assertEqual(result['reason_code'], code, url)
        self.assertEqual(self.site.requests, [], url)
        self.assertEqual(self.resolved, [], url)

    def test_only_http_and_https(self):
        for url in ('file:///etc/passwd', 'ftp://site.test/', 'gopher://site.test/'):
            self.assert_rejected(url, 'bad_scheme')
        self.assertEqual(self.run_probe('javascript:alert(1)')['status'], 'rejected')

    def test_ip_literals_localhost_and_local_names_rejected_before_network(self):
        for url in ('http://127.0.0.1/', 'http://169.254.169.254/latest/meta-data/', 'http://[::1]/',
                    'http://localhost/', 'http://2130706433/', 'http://0x7f000001/', 'http://017700000001/',
                    'http://10.0.0.1/', 'http://127.1/', 'http://intranet/', 'http://[::ffff:127.0.0.1]/',
                    'http://foo.localhost/'):
            result = self.run_probe(url)
            self.assertEqual(result['status'], 'rejected', url)
        self.assertEqual(self.site.requests, [])
        self.assertEqual(self.resolved, [])

    def test_ports_and_userinfo_rejected(self):
        self.assert_rejected('http://site.test:8080/', 'bad_port')
        self.assert_rejected('https://site.test:22/', 'bad_port')
        self.assert_rejected('http://user:pass@site.test/', 'bad_url')
        self.assert_rejected('http://site.test@127.0.0.1/', 'bad_url')
        self.assert_rejected('', 'bad_url')
        self.assert_rejected('http://' + 'a' * 300 + '.test/', 'bad_url')

    def test_name_resolving_to_internal_address_is_blocked(self):
        for ip in ('127.0.0.1', '10.1.2.3', '172.16.0.5', '192.168.1.1', '169.254.169.254', '100.64.0.1',
                   '0.0.0.0', '::1', 'fe80::1', 'fc00::1', '::ffff:127.0.0.1', '::ffff:10.0.0.1',
                   '64:ff9b::7f00:1', '2002:7f00:1::1', '224.0.0.1', '192.0.0.8', '::7f00:1',
                   '::ffff:0:7f00:1', 'fec0::1', '159.194.252.11'):
            result = self.run_probe(resolver=lambda host, port, ip=ip: [ip])
            self.assertEqual(result['reason_code'], 'blocked_address', ip)
        self.assertEqual(self.site.requests, [])

    def test_one_internal_address_among_public_blocks_all(self):
        result = self.run_probe(resolver=lambda h, p: [PUBLIC, '127.0.0.1'])
        self.assertEqual(result['reason_code'], 'blocked_address')
        self.assertEqual(self.site.requests, [])

    def test_public_addresses_allowed(self):
        for ip in ('93.184.216.34', '2606:2800:220:1:248:1893:25c8:1946', '::ffff:93.184.216.34'):
            self.assertTrue(sp.is_public_ip(ip), ip)

    def test_unparseable_address_from_resolver_is_blocked(self):
        result = self.run_probe(resolver=lambda h, p: ['not-an-ip'])
        self.assertEqual(result['reason_code'], 'blocked_address')

    def test_redirect_to_internal_address_is_blocked(self):
        # имя second.test «разрешается» во внутренний адрес: проверка идет на каждом переходе
        def resolver(host, port):
            return ['169.254.169.254'] if host == 'second.test' else [PUBLIC]
        self.site.routes[('site.test', '/')] = (302, {'Location': 'http://second.test/'}, '')
        result = self.run_probe(resolver=resolver)
        self.assertEqual(result['reason_code'], 'blocked_address')
        self.assertIn('Редирект', result['reason'])
        self.assertEqual([r[0] for r in self.site.requests], ['site.test'])

    def test_redirect_to_bad_targets_is_blocked(self):
        for location in ('file:///etc/passwd', 'http://127.0.0.1/admin', 'http://site.test:6379/',
                         'gopher://site.test/', 'http://[::1]/'):
            self.site.routes[('site.test', '/')] = (302, {'Location': location}, '')
            self.assertEqual(self.run_probe()['reason_code'], 'blocked_redirect', location)
            self.assertEqual([r[0] for r in self.site.requests], ['site.test'] * 1)
            self.site.requests.clear()

    def test_redirect_loop_and_limit(self):
        self.site.routes[('site.test', '/')] = (302, {'Location': '/'}, '')
        self.assertEqual(self.run_probe()['reason_code'], 'too_many_redirects')
        self.assertEqual(len(self.site.requests), sp.MAX_REDIRECTS + 1)

    def test_redirect_without_location(self):
        self.site.routes[('site.test', '/')] = (302, {}, '')
        self.assertEqual(self.run_probe()['reason_code'], 'bad_redirect')

    def test_connection_goes_to_checked_ip_not_name(self):
        seen = []

        def connector(ip, port, timeout):
            seen.append((ip, port))
            return self.site.connector(ip, port, timeout)
        self.home(html(WP_HOME))
        self.run_probe(connector=connector)
        self.assertEqual({s for s in seen}, {(PUBLIC, 80)})

    def test_dns_rebinding_resolver_called_once_per_request(self):
        # адрес берется один раз на запрос: между проверкой и соединением второго разрешения нет
        calls = []

        def resolver(host, port):
            calls.append(host)
            return [PUBLIC]
        self.home(html(WP_HOME))
        self.run_probe(resolver=resolver)
        self.assertEqual(len(calls), len(self.site.requests))

    def test_secrets_not_in_result(self):
        self.home(html(WP_HOME, **{'Set-Cookie': 'sid=SECRET123'}))
        self.assertNotIn('SECRET123', repr(self.run_probe()))

    def test_scheme_less_address_gets_https(self):
        self.assertEqual(sp.parse_url('site.test')[:3], ('https', 'site.test', 443))
        self.assertEqual(sp.parse_url('Сайт.рф/путь?x=1')[1], 'xn--80aswg.xn--p1ai')

    def test_idn_host_resolved_as_punycode(self):
        self.run_probe('http://сайт.рф/')
        self.assertEqual(self.resolved[0], 'xn--80aswg.xn--p1ai')


if __name__ == '__main__':
    unittest.main()
