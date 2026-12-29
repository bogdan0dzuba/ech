import base64
import datetime as dt
import socket
import ssl
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from test_domain_info import FakeDns, ns_records

from echo_api import blog_dns as d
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

    def test_article_about_an_engine_does_not_change_the_engine(self):
        """Отчет #1206: движок узнаем по тегам и выполняемым скриптам, а не по тексту и примерам кода на странице."""
        quoted = ('<article>Обзор tildamode и tildacdn. для начинающих, /wp-content/, /wp-includes/, /bitrix/js/</article>'
                  '<pre>&lt;div id="allrecords" data-tilda-project-id="123"&gt;</pre>'
                  '<!-- <div data-tilda-page-id="1"></div> --><textarea><div data-tilda-page-id="1"></div></textarea>'
                  '<template><div id="allrecords" data-tilda-project-id="1"></div></template>'
                  '<script type="application/ld+json">{"articleBody": "var tildamode"}</script>')
        for page, engine in (('<html><head></head><body>%s</body></html>' % quoted, 'unknown'),
                             (WP_HOME + quoted, 'wordpress'), (BITRIX_HOME + quoted, 'bitrix'),
                             (TILDA_HOME + quoted, 'tilda'),
                             ('<script>var tildamode = "published";</script>', 'tilda'),
                             ('<template></template><div data-tilda-page-id="7"></div>', 'tilda')):
            self.home(html(page))
            self.assertEqual(self.run_probe()['engine']['value'], engine, page)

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

    def test_static_astro_by_asset_path(self):
        self.home(html('<link rel="stylesheet" href="/_astro/index.abc.css"><body>x</body>'))
        result = self.run_probe()
        self.assertEqual(result['engine']['value'], 'static')
        self.assertEqual(result['engine']['generator'], 'astro')

    def test_static_hugo_by_generator(self):
        self.home(html('<meta name="generator" content="Hugo 0.121.0"><body>x</body>'))
        result = self.run_probe()
        self.assertEqual(result['engine']['value'], 'static')
        self.assertEqual(result['engine']['generator'], 'hugo')

    def test_next_single_weak_sign_is_unknown(self):
        self.home(html('<script src="/_next/static/chunks/main.js"></script>'))
        result = self.run_probe()
        self.assertEqual(result['engine'], {'value': 'unknown', 'evidence': []})

    def test_next_with_generator_is_static(self):
        self.home(html('<meta name="generator" content="Next.js"><script src="/_next/static/chunks/main.js"></script>'))
        result = self.run_probe()
        self.assertEqual(result['engine']['value'], 'static')
        self.assertEqual(result['engine']['generator'], 'next')

    def test_generator_only_with_static(self):
        self.home(html(WP_HOME))
        self.assertNotIn('generator', self.run_probe()['engine'])

    def test_wordpress_wins_over_weak_static_but_strong_conflict_is_unknown(self):
        self.home(html(WP_HOME.replace('</head>', '<script src="/_next/static/a.js"></script></head>')))
        self.assertEqual(self.run_probe()['engine']['value'], 'wordpress')
        self.home(html(WP_HOME.replace('</head>', '<link href="/_astro/a.css"></head>')))
        self.assertEqual(self.run_probe()['engine']['value'], 'unknown')


    # приемка «сломай» PR 849, З1: /_astro/ и следы Gatsby сильны только в своих тегах; /wp-json/ спрашиваем и у static
    def test_foreign_astro_image_does_not_turn_wordpress_into_static(self):
        wp_weak = '<link rel=stylesheet href="/wp-content/themes/x/style.css"><script src="/wp-includes/js/jquery.js"></script>'
        img = '<img src="https://cdn.other.dev/_astro/hero.webp">'
        self.home(html(wp_weak + img))
        self.assertEqual(self.run_probe()['engine']['value'], 'wordpress')
        self.home(html(WP_HOME.replace('</head>', img + '</head>')))
        self.assertEqual(self.run_probe()['engine']['value'], 'wordpress')

    def test_gatsby_word_in_article_is_not_a_sign(self):
        self.home(html(WP_HOME.replace('<body>hi', '<body><p>id ___gatsby в разметке</p>')))
        self.assertEqual(self.run_probe()['engine']['value'], 'wordpress')
        self.home(html('<html><body><div id="___gatsby"><p>x</p></div></body></html>'))
        result = self.run_probe()
        self.assertEqual((result['engine']['value'], result['engine']['generator']), ('static', 'gatsby'))

    def test_bitrix_with_foreign_astro_stays_bitrix(self):
        self.home(html('<meta name="generator" content="Bitrix"><img src="//x.example/_astro/y.png">'))
        self.assertEqual(self.run_probe()['engine']['value'], 'bitrix')

    def test_own_absolute_astro_asset_is_strong_foreign_is_not(self):
        self.home(html('<script type="module" src="https://www.site.test/_astro/page.js"></script>'))
        self.assertEqual(self.run_probe()['engine']['value'], 'static')
        self.home(html('<script type="module" src="https://other.test/_astro/page.js"></script>'))
        self.assertEqual(self.run_probe()['engine']['value'], 'unknown')

    def test_two_generators_hugo_and_wordpress_conflict(self):
        for a, b in (('Hugo 0.1', 'WordPress 6.5'), ('WordPress 6.5', 'Hugo 0.1')):
            self.home(html('<meta name="generator" content="%s"><meta name="generator" content="%s">' % (a, b)))
            self.assertEqual(self.run_probe()['engine']['value'], 'unknown')

    def test_static_still_asks_wp_json_and_wordpress_api_wins_conflict(self):
        self.home(html('<link rel="stylesheet" href="/_astro/a.css"><link href="/wp-content/a.css">'))
        self.site.routes[('site.test', '/wp-json/')] = (
            200, {'Content-Type': 'application/json'}, '{"name":"x","namespaces":["oembed/1.0","wp/v2"]}')
        result = self.run_probe()
        self.assertEqual(result['engine']['value'], 'unknown')  # оба сильные: спор, мастер спросит, в GitHub не ведем


    def test_cms_sign_with_only_weak_static_is_a_conflict(self):
        """#870 Н1: один признак CMS и одни слабые признаки static = спор, а не «сайт из файлов»."""
        nxt = '<meta name="generator" content="Next.js"><script src="/_next/static/a.js"></script>'
        for cms in ('<img src="/wp-content/uploads/a.png">', '<script src="/bitrix/js/main/core.js"></script>'):
            self.home(html(nxt + cms))
            engine = self.run_probe()['engine']
            self.assertEqual(engine['value'], 'unknown')
            self.assertIn('нескольких движков', engine['evidence'][0])
        self.home(html('<img src="/wp-content/a.png"><p>/_astro/ и ___gatsby</p>'))
        self.assertEqual(self.run_probe()['engine'], {'value': 'unknown', 'evidence': []})
        self.home(html(WP_HOME.replace('</head>', nxt + '</head>')))
        self.assertEqual(self.run_probe()['engine']['value'], 'wordpress')  # сильный WordPress над слабым static

    def test_generator_name_comes_from_deciding_signs(self):
        """Решение 874: имя генератора от сильного признака или от пары слабых одного генератора, а не первое по порядку."""
        nxt = '<meta name="generator" content="Next.js"><script src="/_next/static/a.js"></script>'
        self.home(html(nxt + '<p>как устроен /_astro/</p>'))
        engine = self.run_probe()['engine']
        self.assertEqual((engine['value'], engine['generator']), ('static', 'next'))
        self.home(html('<div id="___gatsby"></div><p>/_astro/</p>'))
        self.assertEqual(self.run_probe()['engine']['generator'], 'gatsby')
        self.home(html('<meta name="generator" content="Next.js"><p>/_astro/</p>'))
        self.assertEqual(self.run_probe()['engine'], {'value': 'unknown', 'evidence': []})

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


# Отчет #1206: код в HTML-комментарии браузер не выполняет. Три вида сайта, вставка выключена, работает и смешанно.
_LIVE = '<script>ym(12345678,"init",{})</script>'
_OFF = '<!-- <script>ym(87654321,"init",{})</script> -->'
_SITES = {'tilda': TILDA_HOME, 'wordpress': WP_HOME, 'unknown': '<html><head></head><body>Свой сайт</body></html>'}


class CommentedCodeTests(ProbeCase):
    def metrika(self, home, code):
        self.home(html(home.replace('</head>', code + '</head>')))
        return self.run_probe()

    def test_commented_counter_is_not_installed(self):
        for engine, home in _SITES.items():
            for code, ids in ((_OFF, []), (_LIVE, ['12345678']), (_OFF + _LIVE + _OFF, ['12345678'])):
                result = self.metrika(home, code)
                self.assertEqual((result['engine']['value'], result['metrika']['ids']), (engine, ids), code)
                self.assertEqual(result['metrika']['status'], 'found' if ids else 'not_found_in_html', code)

    def test_commented_tag_manager_and_ga4_are_absent_too(self):
        code = ('<!-- <script src="https://www.googletagmanager.com/gtm.js?id=GTM-ABC"></script>'
                '<script>gtag("config","G-ABCD1234")</script> -->')
        result = self.metrika(_SITES['unknown'], code)
        self.assertEqual(result['metrika']['status'], 'not_found_in_html')
        self.assertEqual(result['ga4']['status'], 'not_found_in_html')

    def test_working_code_next_to_comment_marks_stays_found(self):
        for code in ('<script>\n<!--\n' + 'ym(12345678,"init",{})' + '\n//-->\n</script>',
                     '<script>var mark = "<!--";</script>' + _LIVE,
                     '<div data-a="<!--"></div>' + _LIVE + '<!-- конец -->',
                     '<!--[if !IE]><!-->' + _LIVE + '<!--<![endif]-->',
                     '<!-->' + _LIVE, '<!--->' + _LIVE, '<!-- a --!>' + _LIVE,
                     '<noscript><div><img src="https://mc.yandex.ru/watch/12345678"></div></noscript>',
                     '<a href=/s?q="x>l</a><script>var a=">", m="<!--";ym(12345678,"init",{})</script>',
                     '<noscript><!--</noscript>' + _LIVE):
            self.assertEqual(sp.find_counters(code)['ids'], ['12345678'], code)

    def test_working_code_in_old_wrapper_survives_broken_svg_and_noscript(self):
        wrapped = '<script><!--\nym(12345678,"init",{})\n//--></script>'
        for before in ('<div><svg><path d=""></div><p>x</p>', '<noscript><svg></noscript>',
                       '<svg></svg><noscript><!--</noscript>', '<svg/><noscript><!--</noscript>',
                       '<noscript><!--</noscript>'):
            self.assertEqual(sp.find_counters(before + wrapped + '<!-- конец -->')['ids'], ['12345678'], before)

    def test_script_that_does_not_run_is_detected_but_not_confirmed(self):
        call = 'ym(12345678,"init",{})'
        for engine, home in _SITES.items():
            for code in ('<script type="text/plain">%s</script>' % call,
                         "<script data-cookieconsent='statistics' type=text/plain>%s</script>" % call,
                         '<script type="rocketlazyloadscript">%s</script>' % call,
                         '<script nomodule>%s</script>' % call,
                         '<template><script>%s</script></template>' % call,
                         '<script type="text/plain">%s</script><noscript><img src="https://mc.yandex.ru/watch/12345678">'
                         '</noscript>' % call):
                found = self.metrika(home, code)
                self.assertEqual((found['engine']['value'], found['metrika']['ids'], found['metrika'].get('inactive')),
                                 (engine, ['12345678'], ['12345678']), code)
                both = self.metrika(home, code + _LIVE)['metrika']
                self.assertEqual((both['ids'], both.get('inactive')), (['12345678'], None), code)

    def test_running_types_are_confirmed(self):
        for attrs in ('', ' type=""', ' type="text/javascript"', ' TYPE=" Application/JavaScript "', ' type=module',
                      ' type="text&#47;javascript"', ' data-type="text/plain"', ' data-x=\'type="text/plain"\'',
                      ' type="text/javascript" type="text/plain"',
                      ' type="8f3a1c2b9d4e5f60-text/javascript"'):
            found = sp.find_counters('<script%s>ym(12345678,"init",{})</script>' % attrs)
            self.assertEqual((found['ids'], found.get('inactive')), (['12345678'], None), attrs)

    def check(self, code, ids, inactive=None, unsure=None, **kw):
        found = sp.find_counters(code, **kw)
        self.assertEqual((found['ids'], found.get('inactive'), found.get('unsure')), (ids, inactive, unsure), code)
        return found

    def test_examples_in_text_and_links_say_nothing_about_the_site(self):
        call = 'ym(12345678,"init",{})'
        for code in ('<pre><code>%s</code></pre>' % call, '<p>new Ya.Metrika({id:12345678})</p>',
                     '<title>%s</title>' % call, '<xmp><script>%s</script></xmp>' % call,
                     '<style>/* mc.yandex.ru/watch/12345678 */</style>',
                     '<a href="https://mc.yandex.ru/watch/12345678">x</a>', "<p title='%s'>x</p>" % call,
                     '<meta name="description" content="yaCounter12345678">',
                     '<p>googletagmanager.com/gtm.js и mc.yandex.ru/metrika/tag.js</p>'):
            self.assertEqual(self.check(code, [])['status'], 'not_found_in_html', code)
            self.check(code + _LIVE, ['12345678'])
        self.assertEqual(sp.find_ga4('<pre>gtag("config","G-ABCD1234")</pre>')['status'], 'not_found_in_html')

    def test_text_example_does_not_hide_a_switched_off_script(self):
        self.check('<script type="text/plain">ym(12345678,"init")</script><pre>ym(12345678,"init")</pre>',
                   ['12345678'], ['12345678'])

    def test_sleeping_code_is_noticed_but_not_confirmed(self):
        call = 'ym(12345678,"init")'
        for code in ('<textarea><script>%s</script></textarea>', '<script src="/a.js">%s</script>',
                     '<script language="vbscript">%s</script>', '<script type=" ">%s</script>',
                     '<script type=" module ">%s</script>', "<div data-code='%s'></div>", "<body onload='%s'>",
                     "<iframe srcdoc='<script>%s</script>'></iframe>", '<script>// %s\n</script>',
                     '<script>/* %s */</script>', '<script type="application/json">%s</script>'):
            self.check(code % call, ['12345678'], ['12345678'])
        self.check('<script>self.x.push([1,"ym(12345678,\\"init\\",{})"])</script>', ['12345678'], ['12345678'])
        self.check('<img data-src="https:&#47;&#47;mc.yandex.ru/watch/12345678">', ['12345678'], ['12345678'])

    def test_running_code_in_every_form_is_confirmed(self):
        for call in ('ym(12345678,"init")', "window.ym('12345678', 'init')", 'window["ym"](12345678,"init")',
                     'ym?.(12345678,`init`)', 'new Ya.Metrika({id:12345678})', 'new Ya.Metrika({"id":12345678,a:true})',
                     "new Ya.Metrika2({'id':12345678})", 'new Ya.Metrika({params:{a:1},id:12345678})',
                     'new Ya["Metrika2"]({params:{id:7,b:"}"},\n id : "12345678"})',
                     'var u="https://a/b", r=/["\'`\\/]/g; ym(12345678,"init") // счетчик',
                     '`// ${a}`; ym(12345678,"init")', "var s='/*'; ym(12345678,\"init\"); s='*/'"):
            for page in ('<script>%s</script>', '<script type="module" nomodule>%s</script>',
                         '<div><template shadowrootmode="open"><script>%s</script></template></div>',
                         '<svg><template><title><script>%s</script></title></template></svg>',
                         '<noscript><template></noscript><script>%s</script>'):
                self.check(page.replace('%s', call), ['12345678'])
        self.check('<img src="//mc.yandex.ru/watch/12345678">', ['12345678'])
        self.check('<script src="https://mc.yandex.ru/metrika/tag.js?id=12345678"></script>', ['12345678'])

    def test_number_in_a_variable(self):
        self.check('<script>const counterId=12345678; ym(counterId,"init",{})</script>', ['12345678'], None, 'number')
        self.check('<script>cfg.ym = "12345678"; new Ya.Metrika2({id: cfg.ym})</script>', ['12345678'], None, 'number')
        self.check('<script type="text/plain">var n=12345678;ym(n,"init")</script>', ['12345678'], ['12345678'], 'number')
        for code in ('ym(window.settings.id,"init",{})', 'ym(Number(n),"init")', 'var n=1111111;n=2222222;ym(n,"init")',
                     'new Ya.Metrika(options)', 'new Ya.Metrika({params:{id:12345678}})', 'new Ya.Metrika({id:n})'):
            self.assertEqual(self.check('<script>%s</script>' % code, [], None, 'number')['status'], 'not_determined')
        self.check('<script src="https://mc.yandex.ru/metrika/tag.js"></script><script src="/init.js"></script>',
                   [], None, 'number')
        self.check('<script>ym(n,"init")</script>' + _LIVE, ['12345678'], None, 'number')
        self.check('<script>new Ya.Metrika({params:{a:1,id:12345678}})</script>', [], None, 'number')
        self.check('<script>%s</script>' % ('new Ya.Metrika({id:12345678});' * (sp.MAX_CONSTRUCTORS + 1)), ['12345678'],
                   None, 'number')
        # работающий загрузчик рядом со спящим номером: какой счетчик он включает, не видно
        self.check('<script src="https://mc.yandex.ru/metrika/tag.js"></script>'
                   '<script type="text/plain">ym(12345678,"init")</script>', ['12345678'], ['12345678'], 'number')

    def test_call_through_another_name(self):
        """Отчет #1206: init выполняется, хотя ym( рядом с номером нет."""
        for call in ('window.ym.call(window,12345678,"init",{})', 'ym.apply(window,[12345678,"init",{}])',
                     'window["ym"].apply(null, ["12345678", "init"])', 'ym?.call(null,12345678,`init`)'):
            self.check('<script>%s</script>' % call, ['12345678'])
        # короткое имя: Метрика ли это, не доказано, но номер на сайте есть
        for call in ('const track=window.ym;track(12345678,"init",{})', 'q.push([12345678,"init",{}])'):
            self.check('<script>%s</script>' % call, ['12345678'], ['12345678'])
        self.check('<script>ym.call(window,cfg.id,"init",{})</script>', [], None, 'number')

    def test_call_inside_a_string_or_an_unused_function_is_not_running(self):
        call = 'ym(12345678, "init", {})'
        for code in ("const example = 'ym(12345678, \"init\", {})'", "dataLayer.push({sample: `%s`})" % call,
                     'function afterConsent(){ if (a) { %s } }' % call, 'const later = () => { %s };' % call,
                     'var later = async function(x){ %s }' % call, 'function later(){ var f = function(){ %s } }' % call,
                     'function later(){ %s; var f = function(){ g() } }' % call):
            self.check('<script>%s</script>' % code, ['12345678'], ['12345678'])
        for code in ('function start(){ %s } start()' % call, 'const go = () => { %s }; addEventListener("load", go)' % call,
                     'window.onload = function(){ %s }' % call, 'onload = function(){ %s }' % call,
                     'var a = function(){ %s }()' % call, '(function boot(){ %s })()' % call,
                     'document.addEventListener("DOMContentLoaded", function(){ %s })' % call,
                     'var s = "}"; function f(){ return "{" } %s' % call, 'init("a(b"); %s' % call):
            self.check('<script>%s</script>' % code, ['12345678'])
        for code in ('addEventListener("load",function boot(){ %s })', 'setTimeout( async function boot(){ %s }, 9)',
                     '$(function boot(){ %s })', '(function boot(){ %s }).call(this)', 'export default function boot(){ %s }',
                     'window.a=b=function(){ %s };a()', 'on("x",\n  function boot(){ %s })'):
            self.check('<script>%s</script>' % code % call, ['12345678'])
        for code in ('a = 1\nfunction later(){ %s }', 'function other(){} function later(){ %s }', 'a();async function later(){ %s }', 'let later = x => { %s }',
                     'const go=async()=>{%s}', 'var a=1,go=async()=>{%s}', 'export const go=async()=>{%s}'):
            self.check('<script>%s</script>' % code % call, ['12345678'], ['12345678'])
        self.check('<body onload="start()"><script>function start(){ %s }</script>' % call, ['12345678'])

    def test_marks_inside_regular_expressions_and_nested_templates(self):
        """Приемка 1395, п. 5: «//» внутри выражения после условия и во вложенной шаблонной строке не комментарий."""
        call = 'ym(12345678,"init",{})'
        for code in (r'if(a)/\/\//.test(b);%s', r'while ((a)) /[/*]/.test(b);%s', r'x=>/["\']\/\//.test(x);%s', r'return/`/;%s',
                     'var s=`a${b?`//${c}`:""}`;%s', 'var s=`${`x${{a:1}.a}//`}`;%s', 'var s=`${"`"}//`;%s', '`${run(()=>{%s})}`',
                     'var s=`\\${a}//`;%s', '$`//`;%s'):
            self.check('<script>%s</script>' % code.replace('%s', call), ['12345678'])
        for code in ('w=(a)/2;// %s', 'w=a.if(b)/2// %s', 'a++/b// %s /', 'w=`${a}`/2;// %s', '`${a/* %s */}`', 'x[1]/2 // %s /',
                     '`<script>%s</`+`script>${a}`', '`${a}%s`', '`%s', '`%s${a',
                     r'var f=()=>{r=/["{]/;%s}', r'r=/%s/'):
            self.check('<script>%s</script>' % code.replace('%s', call), ['12345678'], ['12345678'])

    def test_exported_and_listed_functions_nobody_calls(self):
        """Приемка 1395: встроенный модуль никто не импортирует, а запятая в перечислении это не параметр вызова."""
        call = 'ym(12345678,"init",{})'
        for code in ('export function consent(){%s}', 'export async function consent(){%s}', 'let a;export function consent(){%s}',
                     'var z=1,consent=function(){%s};', 'let z=[1,2],\n  consent=(a)=>{%s};', 'run(function(){var z=f(1),consent=function(){%s}});',
                     'function consent(){%s}\n(function(){})()'):
            self.check('<script type="module">%s</script>' % code.replace('%s', call), ['12345678'], ['12345678'])
        for code in ('export default function(){%s}', 'export function go(){%s} go()', 'run(1,cb=function(){%s})', 'run([1,cb=function(){%s}])',
                     'var z=1,cb=function(){%s};cb()', 'var z=1,cb=function(){%s}()', 'my.export=function(){%s}',
                     'run(function(){},cb=function(){%s})', 'run(function(){return 1,function cb(){%s}})'):
            self.check('<script type="module">%s</script>' % code.replace('%s', call), ['12345678'])

    def test_short_functions_and_methods_nobody_calls(self):
        """Issue #1206, раунд 10: тело без скобок и метод, которые никто не вызывает, это не установленный счетчик."""
        call = 'ym(12345678,"init",{})'
        for code in ('const later=()=>%s;', 'let later=async x=>%s', 'const later=()=>%s\nrun()', 'const later=()=>\n  %s\n',
                     'var a=1,later=(x)=>x&&%s,b=run(2)', '(function(){const later=()=>%s})()', 'const later=()=>()=>%s;run()',
                     'const later=function boot(){%s}', 'function* later(){%s}', 'function init(){%s}', 'const init=()=>%s',
                     'window.later=()=>%s', 'window.later=function(){%s}', 'self.app={later(){%s}}',
                     'const app={later(){%s}}', 'const app={a:1,async later(){%s},b(){}};app.b()', 'const app={later:function(){%s}}',
                     'const app={later:()=>%s,a:1};run(app.a)', 'const app={"later":()=>{%s}}', 'const app={get later(){return %s}}',
                     'const app={part:{later(){%s}}}', 'const app={init(){%s}}', 'const app={};app.later=function(){%s}',
                     'const app={};app.later=()=>%s;app.b=1', 'class App{later(){%s}}', 'class App{static later(){%s}}',
                     'class App{b(){} later(){%s}};new App().b()', 'class App{#later(){%s}}', 'class App{later=()=>%s}',
                     'class App{constructor(){%s}}', 'const App=class{later(){%s}}', 'class App extends Base{later(){%s}}',
                     'const later=()=>run\n  .a(%s)', 'const later=()=>({a:1,b:%s})', 'const later=()=>run()+\n%s', 'const later=()=>run()\n\n  !=%s',
                     'const app={part:{later(){%s},a(){}}};app.part.a()',
                     # раунд 11: имя в строке, ключ и одноименный метод другого объекта не вызов
                     "const later=()=>%s;console.log('later')", 'const later=()=>%s;const cfg={later:true}',
                     'const app={init(){%s}};const box={init(){}};box.init()', 'function init(){} init();const app={init(){%s}}',
                     'function later(){%s} const box={async later(){}};box.later()', '// later()\nfunction later(){%s}',
                     'function a(){later()} function later(){%s}', 'class App{tracking=%s}', 'class App{static B=class{tracking=%s}};new App', 'class App{a=1;tracking=%s\nb(){}}',
                     'function* track(){%s};track()', 'function* track(){%s}\ntrack()\n',
                     'function App(){} App.prototype.later=function(){%s};new App()'):
            with self.subTest(code):
                self.check('<script>%s</script>' % code.replace('%s', call), ['12345678'], ['12345678'])

    def test_short_functions_and_methods_somebody_calls(self):
        call = 'ym(12345678,"init",{})'
        for code in ('const later=()=>%s;later()', 'const later=()=>run();%s', 'const later=()=>run()\n%s', 'const later=()=>run(),b=%s',
                     'const later=()=>%s;addEventListener("load",later)', 'addEventListener("load",()=>%s)', 'run(later=()=>%s)',
                     'window.later=()=>%s;later()', 'window.onload=()=>%s', 'window.app={later(){%s}};run(app)', 'onload=()=>%s', 'const init=()=>%s;init()', 'const app={a:%s}', 'const app={a:{b:%s}}',
                     'const app={later(){%s}};app.later()', 'const app={later(){%s}};run(app)', 'const app={later:()=>%s};app["later"]()',
                     'const app={later(){%s}};for(const k in app)app[k]()', 'new Vue({mounted(){%s}})', 'run({later:()=>%s})',
                     'const app={later:function(){%s}()}', 'const app={};app.later=()=>%s;app.later()', 'const s=run();s.later=()=>%s',
                     'const app={};run(app);app.later=()=>%s', 'class App{later(){%s}};new App().later()', 'class App{constructor(){%s}};new App',
                     'class App{static{%s}}', 'class App{static a=%s}', 'class App{handleEvent(){%s}};addEventListener("load",new App)',
                     'class App extends HTMLElement{connectedCallback(){%s}};customElements.define("x-app",App)',
                     'class App extends Base{later(){%s}};new App', 'export default {mounted(){%s}}', 'switch(a){case b:{%s}}', 'if(a){%s}',
                     'class App{static B=class extends Base{later(){%s}}};new App.B()', 'class App{a=run(1,\n  cb=()=>{%s})};new App',
                     'for(;cb=()=>run(),a;)%s', 'const app={a:function(){%s}(),b:1}',
                     'const later=()=>%s;setTimeout("later()")', 'const later=()=>%s;window["later"]()', 'const later=()=>%s;run({later})',
                     'const later=()=>%s;run({cb:later})', 'const later=()=>%s;run(...later)',
                     'const app={init(){%s}};const box={init(){}};app.init()',
                     'function a(){later()} function later(){%s} a()', 'class App{tracking=%s} new App', 'class App{static tracking=%s}',
                     'class App{static make(){return new this} tracking=%s} App.make()', 'class App{#a(){%s} b(){this.#a()}} new App().b()',
                     'function* track(){%s};track().next()', 'function* track(){%s};[...track()]', 'function* track(){%s};for(a of track());',
                     'function* track(){%s};const a=track();a.next()',
                     'var app={init(){%s}}.init()', 'window.app={init:function(){%s}}["init"]()', 'var app={later(){%s}}?.later()',
                     'class App{static later(){%s} static{this.later()}}', 'class App{static later(){%s} static a=this.later()}',
                     'class App{constructor(){%s} static a=new this}', 'const app={a:{later(){%s}}};run(app.a)',
                     'const inc=()=>i++\n%s', 'const dec=()=>i--\n%s', 'const re=()=>/x/\n%s', 'const f=()=>run()\n++i+%s'):
            with self.subTest(code):
                self.check('<script>%s</script>' % code.replace('%s', call), ['12345678'])
        for first in ('const later=()=>0', 'const later=()=>run()'):  # раунд 11: следующий script выражение не продолжает
            for code in ('(function(){%s})()', '[1].forEach(()=>%s)', '+function(){%s}()'):
                self.check('<script>%s</script><script>%s</script>' % (first, code.replace('%s', call)), ['12345678'])
        self.check('<script>function later(){%s}</script><script>later()</script>' % call, ['12345678'])
        self.check('<body onload="later()" id="x"><script>function later(){%s}</script>' % call, ['12345678'])
        self.check('<div id="later" class="later"><script>function later(){%s}</script>' % call, ['12345678'], ['12345678'])
        self.check('<script>const later=()=>run()%s\n%s</script>' % (' ' * 200, call), ['12345678'])
        for code in ('const app={later(){%s}}', 'const app={};app.later=()=>%s'):
            self.check('<a onclick="run(this,\'later\')">x</a><script>%s</script>' % code.replace('%s', call), ['12345678'])

    def test_counter_started_by_another_file(self):
        """Приемка 1395: счетчик включает внешний файл, на странице только его следы."""
        app = '<script src="/app.js"></script>'
        for rel in ('preload', 'prefetch', 'ModulePreload', 'x preload'):
            link = '<link rel="%s" as="script" href="https://mc.yandex.ru/metrika/tag.js%s">' + app
            self.check(link % (rel, '?id=12345678'), ['12345678'], ['12345678'])
            self.check(link % (rel, ''), [], None, 'number')
        self.check('<link rel="nopreload" href="https://mc.yandex.ru/metrika/tag.js?id=12345678">', [])
        self.check('<script src="https://cdn.jsdelivr.net/npm/yandex-metrica-watch/tag.js"></script>', [], None, 'number')
        for call in ('ym(12345678,"reachGoal","buy")', 'ym(12345678, "hit")'):
            self.check('<script>%s</script>' % call, ['12345678'], ['12345678'])
            self.check('<a onclick=\'%s\'>x</a>' % call, ['12345678'], ['12345678'])

    def test_many_functions_next_to_long_sleeping_code_are_read_fast(self):
        """Приемка 1395: имя каждой функции искали по всему спящему коду, страница 643 КБ занимала сервер на 87 с."""
        page = '<div data-x="%s"></div><script>init;%s</script>' % ('b ' * 250_000, ''.join('function a%d(){}' % i for i in range(8000)))
        nested = '<script>init;%s</script>' % ('function a(){' * 60_000)
        for text in (page, nested):
            began = time.process_time()
            self.check(text, [])
            self.assertLess(time.process_time() - began, 5)

    def test_unclosed_script_does_not_run(self):
        self.check('<script>ym(12345678,"init",{})', ['12345678'], ['12345678'])

    def test_code_kept_in_a_data_address(self):
        code = base64.b64encode(b'ym(12345678,"init",{}) // ym(7654321,"init")').decode()
        page = '<script src="data:text/javascript;base64,%s" defer></script>'
        self.check(page % code, ['12345678', '7654321'], ['7654321'])
        self.check(page.replace('defer', 'type="text/plain"') % code, [])
        self.check('<script src="data:text/javascript,ym(12345678%2C%22init%22)"></script>', ['12345678'])
        self.check(page % '!!!', [])

    def test_unread_part_is_reported_next_to_a_found_number(self):
        gtm = '<script src="https://www.googletagmanager.com/gtm.js?id=GTM-A"></script>'
        self.check(gtm + _LIVE, ['12345678'], None, 'manager')
        self.check(_LIVE, ['12345678'], None, 'truncated', truncated=True)
        self.assertEqual(self.check('', [], None, 'truncated', truncated=True)['status'], 'not_determined')

    def test_switched_off_ga4_is_not_confirmed(self):
        found = sp.find_ga4('<script type="text/plain">gtag("config","G-ABCD1234")</script>')
        self.assertEqual((found['ids'], found['inactive']), (['G-ABCD1234'], ['G-ABCD1234']))

    def test_hostile_page_is_read_quickly(self):
        size = 300_000
        for piece in ('\\', '/*', '(/[', 'ym(', 'ym(a,"init")', 'Ya.Metrika({id:a})', '"\\', '`', 'init function a(', 'init a=(', 'init a=a=>{', 'init {',
                      'init function a(){}', 'ym.call(', '1234567,', '`${', '=/[', 'if(a)/', '((', '))', 'init{', 'init z=1,f=a=>{},',
                      'init export function a(){}', 'init a=()=>', 'init a=()=>b\n', 'init a={', 'init a={b(){},', 'init class a{b(){}',
                      'init a:{', 'init a.b=()=>', 'init,a={b:()=>c,', 'init function*a(){}', 'init a();', 'init{a:', 'init class a{b=', 'init["a"', 'init function a(){b()}', 'async ', 'new ', 'a.', '*', 'init class a extends '):
            started = time.monotonic()
            sp.find_counters('<script>' + piece * (size // len(piece)) + '</script>')
            self.assertLess(time.monotonic() - started, 5, piece)
        for piece in ('<svg>', '<svg><desc>', '<template>', '<noscript><!--', '<a x="', '<script>'):
            started = time.monotonic()
            sp.find_counters(piece * (size // len(piece)))
            self.assertLess(time.monotonic() - started, 5, piece)

    def test_blank_lines_inside_a_short_function_are_read_quickly(self):
        """Приемка 1414: перед продолжением на следующей строке каждый перенос проходил весь пробел заново."""
        for blank in ('\n', '\n ', ' \n', '//\n'):
            began = time.process_time()
            self.check('<script>ym(12345678,"init",{});a=()=>b%s.c</script>' % (blank * (900_000 // len(blank))), ['12345678'])
            self.assertLess(time.process_time() - began, 5, repr(blank))

    def test_many_objects_with_the_same_method_are_read_quickly(self):
        """Приемка 1415: у каждого объекта заново складывали всех владельцев метода с этим именем."""
        body = ''.join('var o%d={m(){}};o%d.m();' % (i, i) for i in range(20_000))
        began = time.process_time()
        self.check('<script>%svar z={m(){ym(12345678,"init",{})}}</script>' % body, ['12345678'], ['12345678'])
        self.assertLess(time.process_time() - began, 5)

    def test_long_type_is_read_quickly(self):
        page = '<script type="%s">ym(12345678,"init",{})</script>' % ('a' * 500_000)
        started = time.monotonic()
        self.assertEqual(sp.find_counters(page).get('inactive'), ['12345678'])
        self.assertLess(time.monotonic() - started, 2)

    def test_commented_in_other_forms_is_not_found(self):
        for code in ('<!--' + _LIVE, '<!--[if IE]>' + _LIVE + '<![endif]-->', '<a title=">"><!--' + _LIVE + '-->',
                     '<noscript><!-- <img src="https://mc.yandex.ru/watch/12345678"> --></noscript>',
                     '<a href=/s?q="x>l</a><!-- ' + _LIVE + ' -->', '<svg><title/></svg><!-- ' + _LIVE + ' -->',
                     '<svg><style></style><style/></svg><!-- ' + _LIVE + ' -->'):
            self.assertEqual(sp.find_counters(code)['ids'], [], code)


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
        self.assertNotIn('yandex_tag_empty', result)

    def test_empty_or_inert_verification_tag_is_not_a_tag(self):
        real = '<meta name="yandex-verification" content="1234567890abcdef">'
        for page, found, empty in (('<meta name="yandex-verification" content="">', False, True),
                                   ('<meta name="yandex-verification" content=" ">' + real, True, True),
                                   ('<meta name="Yandex-Verification">', False, True),
                                   ('<template>%s</template>' % real, False, False),
                                   ('<template><template></template>%s</template>' % real, False, False),
                                   ('</template><template></template>' + real, True, False),
                                   ('<!-- %s -->' % real, False, False)):
            self.home(html(page))
            result = self.run_probe()
            self.assertEqual((result['verification']['yandex'], result.get('yandex_tag_empty', False)), (found, empty), page)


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

    def test_temporary_resolver_failure_is_not_a_missing_site(self):
        for failure, code in ((socket.gaierror(socket.EAI_AGAIN, "x"), "timeout"), (OSError(24, "x"), "timeout"),
                              (socket.gaierror(socket.EAI_FAIL, "x"), "timeout"),
                              (socket.gaierror(socket.EAI_NONAME, "x"), "dns")):
            with mock.patch.object(socket, "getaddrinfo", side_effect=failure):
                with self.assertRaises(sp.ProbeError) as caught:
                    sp.resolve("example.test", 443)
            self.assertEqual(caught.exception.code, code)
            self.assertEqual(str(caught.exception) == sp.DNS_MISSING, code == "dns")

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

    def test_redirect_to_a_dead_name_is_not_a_missing_site(self):
        # введенный адрес живой: по DNS_MISSING клиента просят проверить адрес, здесь так нельзя
        def resolver(host, port):
            if host == 'second.test':
                raise OSError('no such name')
            return [PUBLIC]
        self.site.routes[('site.test', '/')] = (302, {'Location': 'http://second.test/'}, '')
        result = self.run_probe(resolver=resolver)
        self.assertEqual((result['reason_code'], result['reason']), ('dns', 'Редирект на ненайденный адрес'))

    def test_only_the_dead_name_of_the_site_itself_is_missing(self):
        def missing(host, port):
            raise OSError('no such name')
        self.assertEqual(self.run_probe(resolver=missing)['reason'], sp.DNS_MISSING)

        def silent(host, port):
            if host == 'second.test':
                raise sp.ProbeError('timeout', 'Имя сайта не разрешилось вовремя')
            return [PUBLIC]
        self.site.routes[('site.test', '/')] = (302, {'Location': 'http://second.test/'}, '')
        result = self.run_probe(resolver=silent)
        self.assertEqual((result['reason_code'], result['reason']), ('timeout', 'Имя сайта не разрешилось вовремя'))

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


PLAIN = '<html><head><title>Сайт</title></head><body>Главная</body></html>'
SITEMAP_URLSET = '<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">%s</urlset>'
POSTS_JSON = (200, {'Content-Type': 'application/json'}, '[{"id":1,"title":{"rendered":"Привет"}}]')


class BlogTests(ProbeCase):
    """Блог и домен в пробе кабинета (Issue #496): подмененные ответы сайта и DNS, живых запросов нет."""

    def setUp(self):
        super().setUp()
        self.dns = FakeDns({('site.test', 'NS'): ns_records('ns1.beget.com', 'ns2.beget.com')})

    def discover(self, **kw):
        kw.setdefault('discover', True)
        kw.setdefault('dns_resolver', self.dns)
        return self.run_probe(**kw)

    def paths(self):
        return [path for _host, path, *_ in self.site.requests]

    def wp_posts_requests(self):
        return [p for p in self.paths() if p.startswith('/wp-json/wp/v2/posts')]

    def test_off_by_default_and_in_public_mode(self):
        self.home(html(WP_HOME))
        result = self.run_probe()
        self.assertNotIn('domain', result)
        self.assertNotIn('blog', result)
        self.assertEqual(self.dns.calls, [])
        self.assertEqual(self.wp_posts_requests(), [])
        result = self.discover(same_site_only=True)  # открытая проба с лендинга: DNS и блог не трогаем
        self.assertNotIn('domain', result)
        self.assertNotIn('blog', result)
        self.assertEqual(self.dns.calls, [])
        self.assertEqual(self.wp_posts_requests(), [])

    def test_domain_in_result(self):
        self.home(html(PLAIN))
        domain = self.discover()['domain']
        self.assertEqual((domain['provider'], domain['zone']), ('beget', 'site.test'))
        self.assertEqual(domain['ns'], ['ns1.beget.com', 'ns2.beget.com'])
        self.assertEqual(domain['domain_connect']['status'], 'not_found')

    def test_domain_survives_unavailable_site(self):
        def resolver(host, port):
            raise OSError('нет имени')
        result = self.discover(resolver=resolver)
        self.assertEqual(result['status'], 'unavailable')
        self.assertEqual(result['domain']['provider'], 'beget')
        self.assertNotIn('blog', result)

    def test_dns_down_is_no_data_site_still_checked(self):
        self.home(html(PLAIN))
        result = self.discover(dns_resolver=FakeDns({('site.test', 'NS'): 'timeout'}))
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['domain']['provider'], 'no_data')
        self.assertEqual(result['blog']['status'], 'no_data')  # поддомен проверить не удалось: не «нет блога»

    def broken_https(self, error=ConnectionRefusedError, **kw):
        def connector(ip, port, timeout):
            self.ports.append(port)
            if port == 443 and error:
                raise error()
            return self.site.connector(ip, port, timeout)
        self.ports = []
        return self.discover(url='https://site.test/', connector=connector, **kw)

    def test_site_without_https_is_named(self):
        self.home(html('<html><body>hi</body></html>'))
        for error in (ConnectionRefusedError, TimeoutError, None):  # None: порт открыт, но отвечает не TLS
            result = self.broken_https(error)
            self.assertEqual((result['status'], result['reason_code'], result['reason']),
                             ('unavailable', 'no_https', sp.NO_HTTPS), error)
            self.assertEqual(result['engine']['reason'], sp.NO_HTTPS)
            self.assertEqual(self.ports, [443, 80])
        self.home((301, {'Location': 'http://www.site.test/'}, b''))  # переход внутри сайта, без https
        self.home(html('hi'), host='www.site.test')
        self.assertEqual(self.broken_https()['reason_code'], 'no_https')

    def test_http_that_does_not_open_the_site_is_not_named_so(self):
        for answer in ((301, {'Location': 'https://site.test/'}, b''), (301, {'Location': 'http://other.test/'}, b''),
                       (503, {}, b'x'), (404, {}, b'x')):
            self.home(answer)
            self.home(html('hi'), host='other.test')
            result = self.broken_https()
            self.assertEqual((result['status'], result['reason_code']), ('unavailable', 'connection'), answer)
        self.assertNotIn('other.test', [host for host, *_ in self.site.requests])

    def test_broken_target_of_a_redirect_is_not_the_site_without_https(self):
        class Plain:  # рукопожатие удается только у самого сайта, адрес перехода отвечает не TLS
            verify_mode, check_hostname = ssl.CERT_REQUIRED, True

            def wrap_socket(self, sock, server_hostname=None, **kw):
                if server_hostname != 'site.test':
                    raise ssl.SSLError('bad')
                return Quiet(sock)

        class Quiet:
            def __init__(self, sock):
                self.sock = sock

            def do_handshake(self):
                pass

            def __getattr__(self, name):
                return getattr(self.sock, name)

        answers = [(301, {'Location': 'https://www.site.test/'}, b''), html('hi')]
        def flip(handler):
            status, headers, body = answers.pop(0)
            handler.send_response(status)
            for key, value in headers.items():
                handler.send_header(key, value)
            handler.end_headers()
        self.site.routes[('site.test', '/')] = flip
        self.assertEqual(self.broken_https(None, context=Plain())['reason_code'], 'tls')
        self.assertEqual(self.ports, [443, 443])

    def test_https_that_came_back_is_not_called_missing(self):
        class Plain:
            verify_mode, check_hostname = ssl.CERT_REQUIRED, True

            def wrap_socket(self, sock, **kw):
                return mock.Mock(wraps=sock, do_handshake=lambda: None)

        failed = []

        def once(ip, port, timeout):  # первый вход на 443 сорвался, следующий прошел
            if port == 443 and not failed:
                failed.append(port)
                raise ConnectionRefusedError()
            return self.site.connector(ip, port, timeout)
        answers = [(301, {'Location': 'https://site.test/'}, b''), html('hi')]

        def flip(handler):
            status, headers, body = answers.pop(0)
            handler.send_response(status)
            for key, value in headers.items():
                handler.send_header(key, value)
            handler.end_headers()
            handler.wfile.write(body if isinstance(body, bytes) else body.encode())
        self.site.routes[('site.test', '/')] = flip
        result = self.discover(url='https://site.test/', connector=once, context=Plain())
        self.assertEqual((result['reason_code'], answers), ('connection', []))

    def test_broken_http_answer_does_not_raise(self):
        for target in ('http://[', '//[x', 'http://[abc]/'):
            self.home((301, {'Location': target}, b''))
            result = self.broken_https()
            self.assertEqual((result['reason_code'], result['domain']['provider']), ('connection', 'beget'))

    def test_second_request_keeps_the_same_deadline(self):
        self.home(html('hi'))
        now = [0.0]

        def slow(ip, port, timeout):
            self.ports.append(port)
            now[0] += sp.TOTAL_TIMEOUT + 1
            raise ConnectionRefusedError()
        self.ports = []
        self.discover(url='https://site.test/', connector=slow, clock=lambda: now[0])
        self.assertEqual(self.ports, [443])

    def test_http_is_not_tried_without_need(self):
        self.home(html('hi'))
        self.assertEqual(self.broken_https(discover=False)['reason_code'], 'connection')  # аудит решает сам
        self.assertEqual(self.ports, [443])
        self.assertEqual(self.broken_https(resolver=lambda host, port: ['127.0.0.1'])['reason_code'], 'blocked_address')
        self.assertEqual(self.ports, [])
        answers = [[PUBLIC], ['127.0.0.1']]  # имя успели перевести на внутренний адрес: http туда не идет
        self.assertEqual(self.broken_https(resolver=lambda host, port: answers.pop(0))['reason_code'], 'connection')
        self.assertEqual(self.ports, [443])

    def test_https_that_answered_is_not_called_missing(self):
        class Plain:  # рукопожатие удалось, а дальше сайт молчит
            verify_mode, check_hostname = ssl.CERT_REQUIRED, True

            def wrap_socket(self, sock, **kw):
                sock.do_handshake = lambda: None
                return sock

        class Quiet(socket.socket):
            pass

        calls = []

        def hang(handler):
            calls.append(1)
            if len(calls) == 1:
                handler.close_connection = True
                return
            handler.send_response(200)
            handler.end_headers()

        def connector(ip, port, timeout):
            raw = self.site.connector(ip, port, timeout)
            return Quiet(raw.family, raw.type, raw.proto, raw.detach())

        self.site.routes[('site.test', '/')] = hang
        result = self.discover(url='https://site.test/', connector=connector, context=Plain())
        self.assertEqual(result['reason_code'], 'connection')
        self.assertEqual(len(calls), 1)

    def test_broken_dns_client_does_not_break_probe(self):
        class Broken:
            def lookup(self, name, rtype):
                raise RuntimeError('boom')
        self.home(html(PLAIN))
        result = self.discover(dns_resolver=Broken())
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['domain']['provider'], 'no_data')

    def test_blog_by_link_path_without_new_requests(self):
        self.home(html('<body><a href="/o-nas/">О нас</a><a href="/blog/">Статьи</a></body>'))
        result = self.discover()
        self.assertEqual(result['blog'], {'status': 'found', 'url': 'http://site.test/blog/', 'via': 'link'})
        self.assertEqual(self.wp_posts_requests(), [])

    def test_tilda_ws_address_is_tilda_without_signs(self):
        """Новая страница на tilda.ws без единого блока: движок известен по адресу (отчет TERO, Issue #1206)."""
        for host, want in (('tero.tilda.ws', 'tilda'), ('tilda.ws.evil.test', 'unknown'), ('nottilda.ws', 'unknown')):
            self.home(html('<body>пусто</body>'), host=host)
            self.assertEqual(self.run_probe('http://%s/' % host)['engine']['value'], want, host)

    def test_engine_from_blog_section_when_home_has_no_signs(self):
        """Лида: лендинг без признаков, блог /blog/ из Astro: движок static по странице раздела (одним запросом)."""
        self.home(html('<body><a href="/blog/">Блог</a></body>'))
        self.site.routes[('site.test', '/blog/')] = html('<link rel="stylesheet" href="/_astro/blog.css"><body>x</body>')
        engine = self.discover()['engine']
        self.assertEqual((engine['value'], engine['generator']), ('static', 'astro'))
        self.assertTrue(all(e.startswith('раздел блога: ') for e in engine['evidence']))
        self.assertEqual(self.paths().count('/blog/'), 1)

    def test_engine_from_blog_only_static_and_only_without_home_signs(self):
        self.home(html('<body><a href="/blog/">Блог</a></body>'))
        self.site.routes[('site.test', '/blog/')] = html('<meta name="generator" content="WordPress 6.5"><body>x</body>')
        self.assertEqual(self.discover()['engine']['value'], 'unknown')  # WordPress по разделу не выводим
        self.home(html(WP_HOME + TILDA_HOME.replace('<body>', '<body><a href="/blog/">Блог</a>')))
        self.site.routes[('site.test', '/blog/')] = html('<link href="/_astro/a.css">')
        engine = self.discover()['engine']
        self.assertEqual(engine['value'], 'unknown')  # спор на главной не перекрываем разделом
        self.assertIn('нескольких движков', engine['evidence'][0])

    def test_own_static_site_is_static_without_signs_but_not_over_found_signs(self):
        """Issue #898: echo-ai.tech (наш сервер, свой сборщик без генератора) это static, а не «не определен»; чужой
        сайт без признаков остается unknown, найденный движок и спор признаков имя сайта не перекрывает."""
        self.home(html('<body><a href="/blog/">Блог</a></body>'), host='echo-ai.tech')
        engine = self.run_probe('http://echo-ai.tech/')['engine']
        self.assertEqual((engine['value'], engine['generator']), ('static', None))
        self.assertEqual(engine['evidence'], ['сайт отдается нашим сервером как набор файлов'])
        self.home(html('<body><a href="/blog/">Блог</a></body>'), host='www.echo-ai.tech')
        self.assertEqual(self.run_probe('http://www.echo-ai.tech/')['engine']['value'], 'static')
        self.home(html('<body>x</body>'), host='other.test')
        self.assertEqual(self.run_probe('http://other.test/')['engine'], {'value': 'unknown', 'evidence': []})
        # чужой сайт переадресует на echo-ai.tech: пометка «наш сервер» ему не ставится (приемка «сломай» Б1)
        self.site.routes[('other.test', '/')] = (301, {'Location': 'http://echo-ai.tech/'}, '')
        self.home(html('<body>x</body>'), host='echo-ai.tech')
        redirected = self.run_probe('http://other.test/')
        self.assertEqual(redirected['final_url'], 'http://echo-ai.tech/')
        self.assertEqual(redirected['engine'], {'value': 'unknown', 'evidence': []})
        self.site.routes[('www.echo-ai.tech', '/')] = (301, {'Location': 'http://echo-ai.tech/'}, '')
        self.assertEqual(self.run_probe('http://www.echo-ai.tech/')['engine']['value'], 'static')  # оба имени наши
        self.home(html(WP_HOME), host='echo-ai.tech')
        self.assertEqual(self.run_probe('http://echo-ai.tech/')['engine']['value'], 'wordpress')
        self.home(html(WP_HOME + TILDA_HOME), host='echo-ai.tech')
        self.assertEqual(self.run_probe('http://echo-ai.tech/')['engine']['value'], 'unknown')  # спор остается спором

    def test_engine_from_blog_section_failure_keeps_unknown(self):
        self.home(html('<body><a href="/blog/">Блог</a></body>'))
        self.site.routes[('site.test', '/blog/')] = (500, {'Content-Type': 'text/html'}, '<link href="/_astro/a.css">')
        self.assertEqual(self.discover()['engine'], {'value': 'unknown', 'evidence': []})

    def test_engine_from_blog_weak_signs_of_two_generators_do_not_add_up(self):
        """#870 Н1: слова и чужие адреса /_astro/ и ___gatsby (два разных генератора) не дают static."""
        self.home(html('<body><a href="/blog/">Блог</a></body>'))
        self.site.routes[('site.test', '/blog/')] = html('<link href="https://cdn.other.test/_astro/a.css"><p>/_astro/ ___gatsby</p>')
        self.assertEqual(self.discover()['engine']['value'], 'unknown')

    def test_engine_from_blog_failure_inside_keeps_probe(self):
        """#870 Н2: исключение при проверке раздела не роняет пробу, движок прежний unknown."""
        self.home(html('<body><a href="/blog/">Блог</a></body>'))
        self.site.routes[('site.test', '/blog/')] = html('<link href="/_astro/a.css">')
        with mock.patch.object(sp, '_blog_engine', side_effect=RuntimeError('boom')):
            result = self.discover()
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['engine'], {'value': 'unknown', 'evidence': []})

    def test_blog_link_other_paths_and_segments(self):
        for href, expected in (('/news/2026/x', 'http://site.test/news/'), ('http://site.test/stati/', 'http://site.test/stati/'),
                               ('https://www.site.test/articles', 'https://www.site.test/articles/'),
                               ('//blog.site.test/blog/', 'http://blog.site.test/blog/')):
            self.home(html('<a href="%s">x</a>' % href))
            self.assertEqual(self.discover()['blog']['url'], expected, href)

    def test_blog_link_by_text_needs_blog_like_path_or_subdomain(self):
        self.home(html('<a href="/journal/2026/x">Блог</a>'))
        self.assertEqual(self.discover()['blog']['url'], 'http://site.test/journal/')
        self.home(html('<a href="/novosti/">Blog</a>'))
        self.assertEqual(self.discover()['blog']['url'], 'http://site.test/novosti/')
        self.home(html('<a href="https://blog.site.test/">Блог</a>'))
        self.assertEqual(self.discover()['blog']['url'], 'https://blog.site.test/')
        self.home(html('<a href="https://blog.site.test/archive/2">Блог</a>'))
        self.assertEqual(self.discover()['blog']['url'], 'https://blog.site.test/archive/2')

    def test_blog_link_by_text_to_other_path_is_weak_not_found(self):
        for body in ('<a href="/careers">Блог</a>', '<a href="/company/b">Блог</a>', '<a href="/">Blog</a><a href="/x">Каталог</a>',
                     '<a href="https://site.test/">Блог</a>', '<a href="https://www.site.test/">Блог</a>'):
            self.home(html(body))
            self.assertEqual(self.discover()['blog']['status'], 'none', body)

    def test_blog_link_to_other_domain_is_ignored(self):
        self.home(html('<a href="https://evil.example/blog/">Блог</a><a href="https://site.test.evil.example/blog/">x</a>'
                       '<a href="https://evilsite.test/news/">x</a><a href="javascript:alert(1)">Блог</a>'
                       '<a href="mailto:a@site.test">Блог</a>'))
        result = self.discover()
        self.assertNotEqual(result['blog']['status'], 'found')
        self.assertEqual({h for h, *_ in self.site.requests}, {'site.test'})  # по чужим адресам не ходили

    def test_blog_link_to_internal_address_is_not_opened(self):
        """Ссылка на внутренний адрес со страницы сайта: не записывается и не открывается (защита от SSRF)."""
        self.home(html('<a href="http://127.0.0.1/blog/">Блог</a><a href="http://169.254.169.254/news/">Новости</a>'
                       '<a href="http://[::1]/blog/">x</a><a href="http://localhost/blog/">Блог</a>'
                       '<a href="http://site.test:8080/blog/">x</a><a href="http://user:pw@site.test/blog/">x</a>'
                       '<a href="http://intra.site.test/blog/">x</a>'))
        resolved = []

        def resolver(host, port):
            resolved.append(host)
            return ['10.0.0.5'] if host == 'intra.site.test' else [PUBLIC]
        result = self.discover(resolver=resolver)
        self.assertEqual(result['blog']['url'], 'http://intra.site.test/blog/')  # домен тот же: адрес записан как текст
        self.assertNotIn('intra.site.test', resolved)  # но имя не разрешалось и сайт не запрашивался
        for blocked in ('127.0.0.1', '169.254.169.254', '[::1]', 'localhost'):
            self.assertNotIn(blocked, resolved)
        self.assertEqual({h for h, *_ in self.site.requests}, {'site.test'})
        self.assertEqual(result['blog']['via'], 'link')

    def test_blog_sitemap_address_to_other_host_or_ip_is_ignored(self):
        self.home(html(PLAIN))
        locs = ''.join('<url><loc>%s</loc></url>' % u for u in (
            'http://127.0.0.1/blog/a', 'http://169.254.169.254/news/', 'https://evil.example/blog/', 'ftp://site.test/blog/'))
        self.site.routes[('site.test', '/sitemap.xml')] = (200, {'Content-Type': 'application/xml'}, SITEMAP_URLSET % locs)
        result = self.discover()
        self.assertNotEqual(result['blog']['status'], 'found')
        self.assertEqual({h for h, *_ in self.site.requests}, {'site.test'})

    def test_blog_by_sitemap(self):
        self.home(html(PLAIN))
        locs = '<url><loc>https://site.test/</loc></url><url><loc>https://site.test/blog/post-1</loc></url>'
        self.site.routes[('site.test', '/sitemap.xml')] = (200, {'Content-Type': 'application/xml'}, SITEMAP_URLSET % locs)
        result = self.discover()
        self.assertEqual(result['blog'], {'status': 'found', 'url': 'https://site.test/blog/', 'via': 'sitemap'})

    def test_blog_by_sitemap_cdata_and_prefixed_loc(self):
        self.home(html(PLAIN))
        body = '<urlset><url><ns:loc><![CDATA[https://site.test/news/a]]></ns:loc></url></urlset>'
        self.site.routes[('site.test', '/sitemap.xml')] = (200, {'Content-Type': 'application/xml'}, body)
        self.assertEqual(self.discover()['blog']['url'], 'https://site.test/news/')

    def test_blog_by_wordpress_rest(self):
        self.home(html(WP_HOME))
        self.site.routes[('site.test', '/wp-json/wp/v2/posts?per_page=1')] = POSTS_JSON
        result = self.discover()
        self.assertEqual(result['blog'], {'status': 'found', 'url': None, 'via': 'wp_json'})
        self.assertEqual(self.wp_posts_requests(), ['/wp-json/wp/v2/posts?per_page=1'])

    def test_wordpress_empty_list_is_not_evidence(self):
        """Интерфейс записей есть у любого WordPress: пустой список блога не доказывает, решают другие признаки."""
        self.home(html(WP_HOME))
        for body in ('[]', ' [ ] ', '[\n]'):
            self.site.routes[('site.test', '/wp-json/wp/v2/posts?per_page=1')] = (200, {'Content-Type': 'application/json'}, body)
            self.assertEqual(self.discover()['blog']['status'], 'none', body)
        self.home(html(WP_HOME + '<a href="/blog/">Блог</a>'))
        self.assertEqual(self.discover()['blog'], {'status': 'found', 'url': 'http://site.test/blog/', 'via': 'link'})

    def test_wordpress_truncated_empty_looking_list_is_not_evidence(self):
        self.home(html(WP_HOME))
        self.site.routes[('site.test', '/wp-json/wp/v2/posts?per_page=1')] = (
            200, {'Content-Type': 'application/json'}, '[' + ' ' * (sp.LIMIT_JSON + 10) + ']')
        self.assertEqual(self.discover()['blog']['status'], 'no_data')  # обрезанный ответ без записи: ничего не доказано

    def test_wordpress_rest_not_a_list_is_not_blog(self):
        self.home(html(WP_HOME))
        for response in ((404, {}, 'not found'), (410, {}, 'gone'),
                         (200, {'Content-Type': 'application/json'}, '[]')):
            self.site.routes[('site.test', '/wp-json/wp/v2/posts?per_page=1')] = response
            self.assertEqual(self.discover()['blog']['status'], 'none', response)

    def test_wordpress_rest_200_json_not_a_list_is_no_data(self):
        """Плагин закрыл интерфейс и отвечает 200 с объектом ошибки: про записи ничего не известно, это не «нет»."""
        self.home(html(WP_HOME))
        for body in ('{"code":"rest_disabled","data":{"status":200}}', '{"code":"rest_no_route"}', 'null', '"off"', '0', 'true'):
            self.site.routes[('site.test', '/wp-json/wp/v2/posts?per_page=1')] = (
                200, {'Content-Type': 'application/json'}, body)
            self.assertEqual(self.discover()['blog']['status'], 'no_data', body)

    def test_wordpress_rest_200_not_json_is_no_data_not_none(self):
        """Интерфейс закрыт плагином и отвечает страницей сайта: про блог ничего не известно."""
        self.home(html(WP_HOME))
        for response in ((200, {'Content-Type': 'text/html'}, '<html>главная</html>'),
                         (200, {'Content-Type': 'text/html'}, ''), (200, {'Content-Type': 'application/json'}, '{oops')):
            self.site.routes[('site.test', '/wp-json/wp/v2/posts?per_page=1')] = response
            self.assertEqual(self.discover()['blog']['status'], 'no_data', response)

    def test_wordpress_rest_redirects_are_never_followed(self):
        """Редирект интерфейса (в том числе на внутренний адрес) не открывается: запрос к wp-json ровно один, чужие
        имена не разрешаются. Без follow=False здесь был бы переход (и до 6 запросов)."""
        self.home(html(WP_HOME))
        resolved = []

        def resolver(host, port):
            resolved.append(host)
            return ['10.0.0.5'] if host == 'intra.site.test' else [PUBLIC]
        for code in (301, 302, 303, 307, 308):
            for target in ('http://127.0.0.1/', 'http://169.254.169.254/latest/meta-data/', 'http://[::1]/',
                           'http://intra.site.test/', '/', '/wp-json/wp/v2/posts?per_page=1&x=1', 'file:///etc/passwd',
                           'gopher://site.test:70/'):
                self.site.routes[('site.test', '/wp-json/wp/v2/posts?per_page=1')] = (code, {'Location': target}, '')
                self.site.routes[('site.test', '/wp-json/wp/v2/posts?per_page=1&x=1')] = POSTS_JSON
                self.site.requests.clear()
                resolved.clear()
                result = self.discover(resolver=resolver)
                self.assertEqual(result['blog']['status'], 'no_data', (code, target))
                self.assertEqual([p for p in self.paths() if p.startswith('/wp-json/wp/v2/')],
                                 ['/wp-json/wp/v2/posts?per_page=1'], (code, target))
                self.assertEqual({h for h, *_ in self.site.requests}, {'site.test'}, (code, target))
                self.assertNotIn('intra.site.test', resolved)

    def test_wordpress_rest_redirect_is_not_followed(self):
        self.home(html(WP_HOME))
        self.site.routes[('site.test', '/wp-json/wp/v2/posts?per_page=1')] = (302, {'Location': 'http://site.test/'}, '')
        self.assertEqual(self.discover()['blog']['status'], 'no_data')
        self.assertEqual(self.wp_posts_requests(), ['/wp-json/wp/v2/posts?per_page=1'])  # один запрос, без перехода

    def test_wordpress_rest_closed_or_failing_is_no_data_not_none(self):
        self.home(html(WP_HOME))
        for response in ((401, {}, '{"code":"rest_forbidden"}'), (403, {}, 'forbidden'), (503, {}, 'busy')):
            self.site.routes[('site.test', '/wp-json/wp/v2/posts?per_page=1')] = response
            self.assertEqual(self.discover()['blog']['status'], 'no_data', response)

    def test_wordpress_rest_redirect_to_internal_address_is_blocked(self):
        self.home(html(WP_HOME))
        self.site.routes[('site.test', '/wp-json/wp/v2/posts?per_page=1')] = (
            302, {'Location': 'http://169.254.169.254/latest/meta-data/'}, '')
        resolved = []

        def resolver(host, port):
            resolved.append(host)
            return [PUBLIC]
        result = self.discover(resolver=resolver)
        self.assertEqual(result['blog']['status'], 'no_data')
        self.assertNotIn('169.254.169.254', resolved)
        self.assertEqual({h for h, *_ in self.site.requests}, {'site.test'})

    def test_wordpress_rest_redirect_to_hostname_with_internal_address_is_blocked(self):
        self.home(html(WP_HOME))
        self.site.routes[('site.test', '/wp-json/wp/v2/posts?per_page=1')] = (
            302, {'Location': 'http://intra.example/wp-json/wp/v2/posts'}, '')

        def resolver(host, port):
            return ['10.1.2.3'] if host == 'intra.example' else [PUBLIC]
        self.assertEqual(self.discover(resolver=resolver)['blog']['status'], 'no_data')
        self.assertEqual({h for h, *_ in self.site.requests}, {'site.test'})

    def test_wordpress_truncated_list_is_a_list(self):
        self.home(html(WP_HOME))
        self.site.routes[('site.test', '/wp-json/wp/v2/posts?per_page=1')] = (
            200, {'Content-Type': 'application/json'}, '[{"content":"' + 'a' * (sp.LIMIT_JSON + 10) + '"}]')
        self.assertEqual(self.discover()['blog']['status'], 'found')

    def test_other_engines_do_not_get_wordpress_request(self):
        self.home(html(TILDA_HOME))
        result = self.discover()
        self.assertEqual(result['engine']['value'], 'tilda')
        self.assertEqual(self.wp_posts_requests(), [])

    def test_at_most_one_new_request(self):
        self.home(html(WP_HOME))
        self.run_probe()
        baseline = len(self.site.requests)
        self.site.requests.clear()
        self.discover()
        self.assertEqual(len(self.site.requests) - baseline, 1)  # только /wp-json/wp/v2/posts

    def test_subdomain_found_by_dns(self):
        self.home(html(PLAIN))
        self.dns.table[('blog.site.test', 'A')] = [d.Record('A', PUBLIC)]
        result = self.discover()
        self.assertEqual(result['blog'], {'status': 'subdomain_found', 'url': 'https://blog.site.test/', 'via': 'subdomain'})
        self.assertNotIn('blog.site.test', [h for h, *_ in self.site.requests])  # сайт поддомена не открывали

    def test_subdomain_wildcard_proves_nothing(self):
        class Wild(FakeDns):
            def lookup(self, name, rtype):
                if rtype == 'A' and name.endswith('.site.test'):
                    return {s: d.Answer(0, (d.Record('A', PUBLIC),)) for s in self.servers}
                return super().lookup(name, rtype)
        self.home(html(PLAIN))
        result = self.discover(dns_resolver=Wild(self.dns.table))
        self.assertEqual(result['blog']['status'], 'no_data')

    def test_none_when_everything_checked_and_nothing_found(self):
        self.home(html(PLAIN))
        self.assertEqual(self.discover()['blog'], {'status': 'none', 'url': None, 'via': None})

    def test_none_with_readable_sitemap_without_blog(self):
        self.home(html(PLAIN))
        self.site.routes[('site.test', '/sitemap.xml')] = (
            200, {'Content-Type': 'application/xml'}, SITEMAP_URLSET % '<url><loc>https://site.test/contacts</loc></url>')
        self.assertEqual(self.discover()['blog']['status'], 'none')

    def test_unreadable_sitemap_or_page_is_no_data_not_none(self):
        self.home(html(PLAIN))
        self.site.routes[('site.test', '/sitemap.xml')] = (500, {}, 'oops')
        self.assertEqual(self.discover()['blog']['status'], 'no_data')
        self.site.routes[('site.test', '/sitemap.xml')] = (
            200, {'Content-Type': 'application/xml'}, '<sitemapindex><sitemap><loc>https://site.test/s1.xml</loc></sitemap></sitemapindex>')
        self.assertEqual(self.discover()['blog']['status'], 'no_data')  # индекс: адреса страниц не видели
        self.site.routes.pop(('site.test', '/sitemap.xml'))
        self.home(html('<p>x</p>' * (sp.LIMIT_PAGE // 8 + 100)))
        self.assertEqual(self.discover()['blog']['status'], 'no_data')  # главная прочитана не полностью

    def test_link_limit_makes_check_incomplete(self):
        """Ссылок на главной больше предела: непросмотренную часть нельзя выдать за «блога нет»."""
        links = ''.join('<a href="/p%d">Страница</a>' % i for i in range(30))
        with mock.patch.object(sp, 'MAX_LINKS', 20):
            self.home(html(links))
            self.assertEqual(self.discover()['blog']['status'], 'no_data')
            self.home(html(links[:len('<a href="/p0">Страница</a>') * 10]))  # в пределе: полная проверка
            self.assertEqual(self.discover()['blog']['status'], 'none')
            self.home(html('<a href="/blog/">x</a>' + links))  # найденное до предела остается найденным
            self.assertEqual(self.discover()['blog']['status'], 'found')
            self.home(html(links + '<a href="/blog/">x</a>'))  # за пределом не видно: no_data, не none
            self.assertEqual(self.discover()['blog']['status'], 'no_data')

    def test_sitemap_limit_makes_check_incomplete(self):
        self.home(html(PLAIN))
        route = ('site.test', '/sitemap.xml')
        pages = ''.join('<url><loc>https://site.test/p%d</loc></url>' % i for i in range(30))
        with mock.patch.object(sp, 'MAX_LINKS', 20):
            self.site.routes[route] = (200, {'Content-Type': 'application/xml'}, SITEMAP_URLSET % pages)
            self.assertEqual(self.discover()['blog']['status'], 'no_data')
            self.site.routes[route] = (200, {'Content-Type': 'application/xml'}, SITEMAP_URLSET % pages[:len(pages) // 3])
            self.assertEqual(self.discover()['blog']['status'], 'none')
            blog = '<url><loc>https://site.test/blog/a</loc></url>'
            self.site.routes[route] = (200, {'Content-Type': 'application/xml'}, SITEMAP_URLSET % (blog + pages))
            self.assertEqual(self.discover()['blog']['url'], 'https://site.test/blog/')

    def test_total_time_with_slow_site_and_silent_resolvers_stays_inside_running_window(self):
        """Подмененные часы: каждое разрешение имени сайта занимает 3 с, резолверы DNS молчат. Вся проба с discover=True
        (HTTP до TOTAL_TIMEOUT, DNS не больше DNS_BUDGET) короче окна «проба идет» в site_check.claim."""
        from echo_api import domain_info, site_check
        now = [0.0]
        dns_spent = []
        ns = {s: d.Answer(0, tuple(ns_records('ns1.beget.com', 'ns2.beget.com'))) for s in ('1.1.1.1', '8.8.8.8')}

        class SilentDns:
            timeout = 2.0
            servers = ('1.1.1.1', '8.8.8.8')

            def __init__(self):
                self.calls = []

            def lookup(self, name, rtype):
                self.calls.append((name, rtype))
                cost = 0.5 if rtype == 'NS' else self.timeout * 4  # зона быстро, остальное в пустоту, все 4 обмена
                now[0] += cost
                dns_spent.append(cost)
                return ns if rtype == 'NS' else {s: d.DnsError('network') for s in self.servers}

        def slow_resolver(host, port):
            now[0] += 3.0
            return [PUBLIC]
        dns = SilentDns()
        self.home(html(PLAIN))
        result = self.discover(resolver=slow_resolver, dns_resolver=dns, clock=lambda: now[0])
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['domain']['provider'], 'beget')
        self.assertEqual(result['domain']['domain_connect']['status'], 'no_data')
        self.assertEqual(result['blog']['status'], 'no_data')
        self.assertIn(('blog.site.test', 'A'), dns.calls)  # поддомену блога бюджета хватило
        self.assertLessEqual(sum(dns_spent), domain_info.DNS_BUDGET + 1e-9)  # зона, _domainconnect и поддомен вместе
        self.assertLessEqual(now[0], sp.TOTAL_TIMEOUT + domain_info.DNS_BUDGET + 3.0)  # + один шаг разрешения имени
        self.assertLess(now[0], site_check.RUNNING_WINDOW)

    def test_malformed_link_does_not_break_the_probe(self):
        """urljoin бросает ValueError на скобках в адресе: ссылка пропускается, остальные поля пробы целы."""
        bad = ('http://[object Object]/', 'http://[::1', '//[', 'https://[2001:db8::1/blog/', 'http://[::1]:99999/blog/')
        for href in bad:
            self.home(html(YM_HOME + '<a href="%s">Блог</a><a href="/blog/">x</a>' % href))
            result = self.discover()
            self.assertEqual(result['status'], 'ok', href)
            self.assertEqual(result['metrika']['status'], 'found', href)
            self.assertEqual(result['blog'], {'status': 'found', 'url': 'http://site.test/blog/', 'via': 'link'}, href)
            self.assertNotIn('reason_code', result)

    def test_malformed_link_only_is_skipped_not_fatal_without_other_blog(self):
        self.home(html(YM_HOME + '<a href="http://[object Object]/">Блог</a>'))
        result = self.discover()
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['metrika']['status'], 'found')
        self.assertEqual(result['blog']['status'], 'none')
        self.assertEqual(result['sitemap']['status'], 'ok')

    def test_malformed_sitemap_locs_do_not_break_the_probe(self):
        self.home(html(YM_HOME))
        locs = ''.join('<url><loc>%s</loc></url>' % u for u in (
            'http://[::1]/blog/', 'http://[object Object]/', 'http://[2001:db8::1]/x', 'http://[::1',
            '<![CDATA[http://[bad]]>', 'https://site.test/news/a'))
        self.site.routes[('site.test', '/sitemap.xml')] = (200, {'Content-Type': 'application/xml'}, SITEMAP_URLSET % locs)
        result = self.discover()
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['metrika']['status'], 'found')
        self.assertEqual(result['blog'], {'status': 'found', 'url': 'https://site.test/news/', 'via': 'sitemap'})
        self.assertEqual({h for h, *_ in self.site.requests}, {'site.test'})

    def test_blog_step_failure_gives_no_data_and_keeps_other_fields(self):
        self.home(html(YM_HOME))
        with mock.patch.object(sp, '_blog', side_effect=RuntimeError('boom')):
            result = self.discover()
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['metrika']['status'], 'found')
        self.assertEqual(result['blog']['status'], 'no_data')
        self.assertEqual(result['domain']['provider'], 'beget')

    def test_site_on_platform_subdomain_is_not_shown_the_platform_blog(self):
        self.home(html(PLAIN), host='client.tilda.test')
        dns = FakeDns({('tilda.test', 'NS'): ns_records('ns1.platform.example'),
                       ('blog.tilda.test', 'A'): [d.Record('A', PUBLIC)]})
        result = self.discover(url='http://client.tilda.test/', dns_resolver=dns)
        self.assertEqual(result['domain']['zone'], 'tilda.test')
        self.assertNotEqual(result['blog']['status'], 'subdomain_found')
        self.assertNotIn(('blog.tilda.test', 'A'), dns.calls)
        self.assertIn(('blog.client.tilda.test', 'A'), dns.calls)

    def test_blog_found_in_truncated_page_is_still_found(self):
        self.home(html('<a href="/blog/">Блог</a>' + '<p>x</p>' * (sp.LIMIT_PAGE // 8 + 100)))
        self.assertEqual(self.discover()['blog']['status'], 'found')

    def test_site_error_page_gives_blog_no_data(self):
        self.site.routes[('site.test', '/')] = (503, {}, 'down')
        result = self.discover()
        self.assertEqual(result['status'], 'bad_response')
        self.assertEqual(result['blog']['status'], 'no_data')
        self.assertEqual(result['domain']['provider'], 'beget')
        self.assertEqual(self.wp_posts_requests(), [])

    def test_www_input_asks_dns_about_site_domain(self):
        self.home(html(PLAIN), host='www.site.test')
        self.discover(url='http://www.site.test/')
        self.assertEqual(self.dns.calls[0], ('site.test', 'NS'))

    def test_blog_link_text_is_cut_and_result_has_no_page_text(self):
        self.home(html('<a href="/blog/">' + 'Секрет ' * 100 + '</a>'))
        self.assertNotIn('Секрет', repr(self.discover()))


class HostLengthTests(unittest.TestCase):
    """parse_url: длинные метки отбрасываются до кодирования idna (оно квадратично по числу разных символов)."""

    def test_huge_unicode_label_is_rejected_fast(self):
        label = ''.join(chr(0x4e00 + i) for i in range(2000))
        for url in ('http://%s.site.test/' % label, 'http://site.test.%s/' % label, 'http://%s/' % ('a' * 64 + '.test')):
            started = time.perf_counter()
            with self.assertRaises(sp.ProbeError) as raised:
                sp.parse_url(url)
            self.assertEqual(raised.exception.code, 'bad_url', url[:40])
            self.assertLess(time.perf_counter() - started, 0.05, url[:40])

    def test_label_that_expands_in_nameprep_is_rejected_fast(self):
        """«ﷺ» (U+FDFA) nameprep разворачивает в 18 знаков: метка из 63 таких стоит как метка в 1134 знака (приемка 9749d21)."""
        for url in ('http://%s.site.test/' % ('\ufdfa' * 63), 'http://site.test.%s/' % ('\ufdfa' * 63),
                    'http://%s/' % ('a' * 60 + '\uff0e' + 'b' * 60 + '\u3002test')):
            started = time.perf_counter()
            with self.assertRaises(sp.ProbeError) as raised:
                sp.parse_url(url)
            self.assertEqual(raised.exception.code, 'bad_url', url[:40])
            self.assertLess(time.perf_counter() - started, 0.05, url[:40])

    def test_normal_and_longest_valid_hosts_still_parse(self):
        self.assertEqual(sp.parse_url('http://окна.рф/')[1], 'xn--80atjc.xn--p1ai')
        label = 'a' * 63
        self.assertEqual(sp.parse_url('http://%s.test/' % label)[1], label + '.test')

    def test_blog_links_with_huge_labels_do_not_cost_time(self):
        label = ''.join(chr(0x4e00 + i) for i in range(2000))
        body = ''.join('<a href="http://%s.site.test/blog%d/">x</a>' % (label, i) for i in range(30))
        started = time.perf_counter()
        sp.find_blog_link(body, 'http://site.test/', {'site.test'})
        self.assertLess(time.perf_counter() - started, 1.0)


class SitemapParserTests(unittest.TestCase):
    """find_blog_in_sitemap: линейный разбор без регулярных выражений (Issue #496). Времена с запасом (< 1 с на 2 МБ):
    регулярка с вложенными квантификаторами на таких входах держала бы поток и GIL минутами и часами."""

    def run_find(self, text):
        return sp.find_blog_in_sitemap(text, 'http://site.test/', {'site.test'})

    def test_cdata_and_tag_variants(self):
        cases = [
            ('<loc><![CDATA[http://site.test/blog/post-1]]></loc>', 'http://site.test/blog/'),
            ('<loc><![CDATA[ http://site.test/news/x ]]></loc>', 'http://site.test/news/'),
            ('<LOC>\n  <![CDATA[http://site.test/Blog/]]>\n</LOC>', 'http://site.test/blog/'),
            ('<image:loc><![CDATA[http://site.test/blog/i.png]]></image:loc>', 'http://site.test/blog/'),
            ('<loc><![CDATA[http://evil.test/blog/]]></loc>', None),
            ('<loc><![CDATA[http://[::1]/blog/]]></loc>', None),
            ('<loc><![CDATA[http://site.test/blog/]]]]><![CDATA[>]]></loc>', 'http://site.test/blog/'),
            ('<loc><![CDATA[javascript:alert(1)//site.test/blog/]]></loc>', None),
            ('<loc><![CDATA[http://site.test/blog]]></loc>', 'http://site.test/blog/'),
            ('<loc>  http://site.test/stati/a  </loc>', 'http://site.test/stati/'),
            ('<loc>http://site.test/articles</loc>', 'http://site.test/articles/'),
            ('<url><loc>http://site.test/</loc></url><url><loc>http://site.test/news/1</loc></url>', 'http://site.test/news/'),
        ]
        for loc, expected in cases:
            got, seen = self.run_find(SITEMAP_URLSET % ('<url>%s</url>' % loc))
            self.assertEqual(got, expected, loc)
            self.assertTrue(seen, loc)

    def test_cdata_closing_marks_are_not_part_of_the_address(self):
        """Хвост ]]> не должен попасть в адрес: адрес-страница блога без слэша и с хвостом дает один и тот же раздел."""
        got, _ = self.run_find('<urlset><url><loc><![CDATA[http://site.test/blog]]></loc></url></urlset>')
        self.assertEqual(got, 'http://site.test/blog/')
        got, _ = self.run_find('<urlset><url><loc><![CDATA[http://site.test/x/blog]]></loc></url></urlset>')
        self.assertIsNone(got)

    def test_rare_open_tag_forms_are_read_not_missed(self):
        """Допустимый XML: пробелы и атрибуты в открывающем теге, длинный префикс. Раньше такие записи читала регулярка;
        линейный разбор их терял и отвечал «блога нет» (приемка 7bfddd6, находка 1)."""
        for tag in ('<loc >', '<loc\n>', '<loc\t>', '<loc xml:lang="ru">', '<' + 'a' * 60 + ':loc>', '<a.b-c_d:loc >'):
            closing = '</loc>' if ':' not in tag else '</x:loc>'
            got, seen = self.run_find('<urlset><url>%shttp://site.test/blog/p%s</url></urlset>' % (tag, closing))
            self.assertEqual((got, seen), ('http://site.test/blog/', True), tag)

    def test_long_address_is_read_up_to_the_limit(self):
        encoded = 'http://site.test/blog/' + '%d0%b0' * 300  # кириллический адрес в процентной кодировке, длиннее 64 знаков
        got, seen = self.run_find('<loc>%s</loc>' % encoded)
        self.assertEqual((got, seen), ('http://site.test/blog/', True))

    def test_unreadable_loc_is_no_data_not_no_blog(self):
        """Запись, которую не удалось прочитать, не позволяет сказать «блога нет»: просмотрено все = False."""
        too_long = 'http://site.test/' + 'a' * sp.MAX_LOC
        cases = ['<loc ' + 'x' * sp.MAX_LOC_TAG, '<loc>' + ' ' * sp.MAX_LOC + 'http://site.test/blog/', '<loc>%s</loc>' % too_long,
                 '<loc>http://site.test/page', '<loc><![CDATA[http://site.test/page']
        for text in cases:
            self.assertEqual(self.run_find('<urlset><url>%s' % text), (None, False), text[:40])
        # прочитанные записи после непрочитанной все равно ищутся, а найденный блог важнее
        got, seen = self.run_find('<loc>%s</loc><loc>http://site.test/blog/</loc>' % too_long)
        self.assertEqual((got, seen), ('http://site.test/blog/', True))

    def test_unclosed_open_tag_does_not_swallow_the_next_entry(self):
        got, seen = self.run_find('<loc a <loc>http://site.test/blog/</loc>')
        self.assertEqual((got, seen), ('http://site.test/blog/', True))

    def test_value_limit_boundary(self):
        """Значение до MAX_LOC - 1 знаков читается (адрес длиннее MAX_URL потом отбрасывает parse_url), длиннее дает None."""
        fits, too_long = 'a' * (sp.MAX_LOC - 1), 'a' * sp.MAX_LOC
        self.assertEqual(list(sp._loc_values('<loc>%s</loc>' % fits)), [fits])
        self.assertEqual(list(sp._loc_values('<loc>%s</loc>' % too_long)), [None])

    def test_long_scans_are_bounded_on_cdata_and_wide_text(self):
        size = 2 * 1024 * 1024
        cases = {'CDATA подряд без закрытия': '<loc><![CDATA[' * (size // 14),
                 'широкие символы': '<loc>\U0001f600' * (size // 6), 'i с точкой': '<loc>\u0130' * (size // 6)}
        for name, text in cases.items():
            started = time.perf_counter()
            self.run_find(text)
            self.assertLess(time.perf_counter() - started, 1.0, name)

    def test_closing_tags_and_foreign_text_are_not_values(self):
        for text in ('</loc>http://site.test/blog/', 'loc>http://site.test/blog/', '<xloc>http://site.test/blog/</xloc>',
                     '<a b:loc>http://site.test/blog/</loc>', '<' + 'a' * 70 + ':loc>http://site.test/blog/</loc>', '<locx>http://site.test/blog/</locx>',
                     '<location>http://site.test/blog/</location>'):
            self.assertEqual(self.run_find(text), (None, True), text)

    def test_hostile_inputs_are_parsed_fast(self):
        size = 2 * 1024 * 1024
        cases = {
            'пробелы после loc': '<urlset><url><loc>' + ' ' * size + '</loc></url></urlset>',
            'loc без >': '<urlset>' + '<loc' * (size // 4),
            'loc> подряд': '<loc>' * (size // 5),
            'loc> и пробелы': ('<loc>' + ' ' * 50) * (size // 55),
            'длинное значение': '<loc>http://site.test/' + 'a' * size + '</loc>',
            'закрывающие теги': '</loc>' * (size // 6),
            'префиксы с двоеточиями': '<a:' * (size // 3) + 'loc>',
            'CDATA не закрыт': '<loc><![CDATA[' + 'x' * size,
            'только <': '<' * size,
            'пробелы 4000 и значение': ('<loc>' + ' ' * 4000 + 'http://site.test/blog/') * 200,
        }
        for name, text in cases.items():
            started = time.perf_counter()
            self.run_find(text)
            self.assertLess(time.perf_counter() - started, 1.0, name)

    def test_loc_limit_is_incomplete_and_bounds_work(self):
        with mock.patch.object(sp, 'MAX_LINKS', 50):
            self.assertEqual(self.run_find('<loc></loc>' * 60), (None, False))  # пустые теги тоже считаются
            self.assertEqual(self.run_find('<loc>http://site.test/p</loc>' * 49), (None, True))

    def test_probe_with_2mb_of_spaces_in_sitemap_is_not_frozen(self):
        site = Site()
        self.addCleanup(site.close)
        site.routes[('site.test', '/')] = html(PLAIN)
        body = '<urlset><url><loc>' + ' ' * (sp.LIMIT_SITEMAP - 100) + '</loc></url></urlset>'
        site.routes[('site.test', '/sitemap.xml')] = (200, {'Content-Type': 'application/xml'}, body)
        started = time.perf_counter()
        result = sp.probe('http://site.test/', resolver=lambda h, p: [PUBLIC], connector=site.connector,
                          discover=True, dns_resolver=FakeDns({('site.test', 'NS'): ns_records('ns1.beget.com')}))
        self.assertLess(time.perf_counter() - started, 5.0)
        self.assertEqual(result['status'], 'ok')
        self.assertIn(result['blog']['status'], ('none', 'no_data'))


if __name__ == '__main__':
    unittest.main()
