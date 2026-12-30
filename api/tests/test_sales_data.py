"""Платные данные отчета продаж (решение 1621): деньги, повтор после обрыва, разбор ответа нейросети. Сети нет."""
import base64
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
import urllib.error
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from seo import gen_search as g, sales_data as s, spend_guard, wordstat, yandex_search as y

ORDER = {'schema': 1, 'order': s.APPROVED[0], 'domain': 'shop-a.example', 'regions': ['39', '35'],
         'seeds': ['купить стол', 'стол на заказ'], 'serp': [{'query': 'купить стол', 'region': '39'}, {'query': 'купить стол', 'region': '35'}],
         'questions': ['Где купить стол?', 'Кто делает столы?']}
ANSWER = [{'message': {'content': 'Советуем Shop B [1]', 'role': 'ROLE_ASSISTANT'}, 'isAnswerRejected': False,
           'sources': [{'url': 'https://www.shop-b.example/a', 'title': 'Б', 'used': True}, {'url': 'https://shop-a.example/', 'used': False}]}]


def xml(*hosts):
    groups = ''.join(f'<group><doc><url>https://{h}/</url><title>т</title></doc></group>' for h in hosts)
    body = f'<yandexsearch><response><results><grouping>{groups}</grouping></results></response></yandexsearch>'
    return {'done': True, 'response': {'rawData': base64.b64encode(body.encode()).decode()}}


FULL = xml('shop-b.example', 'www.shop-a.example', *(f's{i}.example' for i in range(18)))


class SalesTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / 'state'
        self.asked, self.sent, self.phrases = [], [], []
        self.gen = lambda question: json.dumps(ANSWER)
        self.submit = lambda body: {'id': f'op{len(self.sent)}'}
        self.fetch = lambda op: FULL
        self.top = lambda params: {'totalCount': '900', 'results': [{'phrase': 'купить стол дешево', 'count': '50'}]}
        self.clock = [0.0]
        now = [s.dt.datetime(2026, 12, 24, 1, tzinfo=s.dt.timezone.utc)]

        def tick():
            now[0] += s.dt.timedelta(seconds=13)
            return now[0]

        def gen_http(body, key):
            self.asked.append(body)
            return self.gen(body['messages'][0]['content'])

        def serp_http(method, url, key, body=None):
            if method == 'GET':
                return self.fetch(url.rsplit('/', 1)[1])
            self.sent.append((body['query']['queryText'], body['region']))
            return self.submit(body)

        def post(url, params, key):
            self.phrases.append((params['phrase'], params['regions']))
            return self.top(params)

        ask, search, words = g.ask, y.SearchClient, wordstat.WordstatClient

        def sleep(seconds):
            self.clock[0] += seconds

        for patcher in (
                mock.patch.object(s.ic, 'STATE', self.state), mock.patch.object(s.ic, 'secret', return_value='fake'),
                mock.patch.object(s.time, 'sleep', sleep), mock.patch.object(s.time, 'monotonic', lambda: self.clock[0]),
                mock.patch.object(s.gen_search, 'ask', lambda *a: ask(*a, transport=gen_http, now=tick())),
                mock.patch.object(s.ic.yandex_search, 'SearchClient',
                                  lambda *a, **k: search(*a, transport=serp_http, clock=tick, **k)),
                mock.patch.object(s.wordstat, 'WordstatClient', lambda *a: words(*a, transport=post, clock=tick))):
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_order(self, **change):
        out, err = io.StringIO(), io.StringIO()
        stdin = mock.Mock(buffer=io.BytesIO(json.dumps(dict(ORDER, **change)).encode()))
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), mock.patch.object(s.sys, 'stdin', stdin):
            code = s.main()
        return json.loads(out.getvalue()) if code == 0 else err.getvalue()

    def calls(self):
        return len(self.asked), len(self.sent), len(self.phrases)

    def test_full_run_and_second_run_is_free(self):
        data = self.run_order()
        self.assertEqual(data['stop'], [])
        self.assertEqual(self.phrases, [('купить стол', ['39', '35']), ('стол на заказ', ['39', '35'])])
        self.assertEqual((data['wordstat'][0]['total'], data['wordstat'][0]['top']), (900, [['купить стол дешево', 50]]))
        self.assertEqual(self.sent, [('купить стол', '39'), ('купить стол', '35')])
        first = data['serp'][0]
        self.assertEqual((first['key'], first['own'], first['status'], len(first['top']), first['top'][0]),
                         ('39 купить стол', 2, 'complete', 10, [1, 'shop-b.example']))
        self.assertEqual((data['gen'][0]['text'], data['gen'][0]['sources']),
                         ('Советуем Shop B [1]', [['shop-b.example', True], ['shop-a.example', False]]))
        self.assertEqual(self.asked[0], {'messages': [{'content': 'Где купить стол?', 'role': 'ROLE_USER'}], 'folderId': 'fake',
                                         'searchType': 'SEARCH_TYPE_RU'})
        self.assertEqual(self.run_order(), data)
        self.assertEqual(self.calls(), (2, 2, 2))

    def test_second_order_for_the_same_site_is_refused_for_a_month(self):
        folder = s.ic.state_dir('sales')
        path = folder / (ORDER['order'] + '.json')

        def age(days):
            moment = s.time.time() - days * 86400
            s.os.utime(path, (moment, moment))

        self.run_order()
        paid = self.calls()
        with mock.patch.object(s, 'APPROVED', (ORDER['order'], '2026-12-25-1')):
            again = {'order': '2026-12-25-1'}
            for change in (again, dict(again, regions=['213']), dict(again, domain='www.shop-a.example', regions=['213'])):
                self.assertIn('заказ ' + ORDER['order'], self.run_order(**change))
            data = json.loads(path.read_text())
            path.write_text(json.dumps({k: v for k, v in data.items() if k != 'site'}))  # файл до этого правила
            self.assertIn('заказ ' + ORDER['order'], self.run_order(**again))
            path.write_text('{')
            self.assertIn('поврежден', self.run_order(**again))
            path.write_text(json.dumps(data))
            age(29)
            self.assertIn('уже получены', self.run_order(**again))
            self.assertEqual(self.calls(), paid)
            self.assertEqual(self.run_order()['stop'], [])  # прежний заказ отдает свое бесплатно
            self.assertEqual(self.calls(), paid)
            other = self.run_order(**again, domain='shop-c.example', seeds=[], serp=[], questions=['Где купить шкаф?'])
            self.assertEqual(other['gen'][0]['state'], 'done')
            (folder / '2026-12-25-1.json').unlink()
            age(31)
            self.assertIsInstance(self.run_order(**again), dict)
        self.assertLess(s.REUSE, s.KEEP)

    def test_old_files_are_removed_and_ledgers_stay(self):
        old, fresh = s.ic.state_dir('sales') / '2026-12-01-1.json', s.ic.state_dir('sales') / '2026-12-02-1.json'
        compare, ledger = s.ic.state_dir() / 'gen-compare.json', s.ic.state_dir() / 'other.json'
        for days, left in ((44, True), (46, False)):
            for path in (old, fresh, compare, ledger):
                path.write_text('{}')
                moment = s.time.time() - (0 if path == fresh else days) * 86400
                s.os.utime(path, (moment, moment))
            s.drop_old(ORDER['order'])
            self.assertEqual([p.exists() for p in (old, compare, fresh, ledger)], [left, left, True, True])

    def test_old_order_is_not_continued_when_a_new_one_has_paid(self):
        path = s.ic.state_dir('sales') / (ORDER['order'] + '.json')
        self.run_order()
        moment = s.time.time() - 31 * 86400
        s.os.utime(path, (moment, moment))
        with mock.patch.object(s, 'APPROVED', (ORDER['order'], '2026-12-25-1')):
            self.run_order(order='2026-12-25-1', serp=[], questions=['Новый вопрос?'])
            paid = self.calls()
            self.assertIn('заказ 2026-12-25-1', self.run_order(questions=['Новый вопрос?']))
            self.assertIsInstance(self.run_order(order='2026-12-25-1', serp=[], questions=['Новый вопрос?']), dict)
        self.assertEqual(self.calls(), paid)

    def test_order_that_paid_nothing_does_not_hold_the_site(self):
        s.Store(ORDER).put('gen', 'x')
        with mock.patch.object(s, 'APPROVED', ('2026-12-25-1',)):
            self.assertIsInstance(self.run_order(order='2026-12-25-1'), dict)

    def test_bad_or_unapproved_order_asks_nothing(self):
        for change in ({'order': '2026-12-24-2'}, {'order': '../x'}, {'schema': 2}, {'extra': 1}, {'domain': 'shop a'}, {'regions': []},
                       {'regions': ['0']}, {'seeds': ['a' * 81]}, {'seeds': ['"стол"']}, {'seeds': ['стол', 'стол']},
                       {'seeds': [f'стол {i}' for i in range(31)]}, {'questions': [f'Вопрос {i}?' for i in range(11)]},
                       {'questions': ['a\x00b']}, {'serp': [{'query': f'стол {i}', 'region': '39'} for i in range(20)]},
                       {'serp': [{'query': 'стол'}]}, {'serp': [{'query': 'стол', 'region': 'x'}]}, {'questions': 'стол'}):
            with self.subTest(change=change):
                self.assertIn('ОШИБКА', self.run_order(**change))
        self.assertEqual(self.calls(), (0, 0, 0))

    def test_broken_connection_is_paid_and_never_repeated(self):
        def drop(*_):
            raise g.GenError('Нейросеть Яндекса: нет ответа')

        def cut(*_):
            raise y.SearchUnknown('Search API: нет ответа')

        self.gen, self.submit = drop, cut
        data = self.run_order()
        self.assertEqual(self.calls(), (1, 1, 2))
        self.assertEqual([e['state'] for e in data['gen'] + data['serp']], ['sent', 'missing', 'sent', 'missing'])
        self.assertEqual(len(data['stop']), 2)
        self.gen, self.submit = (lambda q: json.dumps(ANSWER)), (lambda body: {'id': 'op9'})
        data = self.run_order()
        self.assertEqual([e['state'] for e in data['gen'] + data['serp']], ['sent', 'done', 'sent', 'done'])
        self.assertEqual(self.calls(), (2, 2, 2))

    def test_crash_after_intent_is_not_paid_twice(self):
        def die(*_):
            raise KeyboardInterrupt

        self.gen = die
        with self.assertRaises(KeyboardInterrupt):
            self.run_order()
        self.gen = lambda q: json.dumps(ANSWER)
        self.assertEqual([e['state'] for e in self.run_order()['gen']], ['sent', 'done'])
        self.assertEqual([b['messages'][0]['content'] for b in self.asked], ORDER['questions'])

    def test_unparsed_answer_is_kept_and_read_later_for_free(self):
        self.gen = lambda q: '<html>'
        data = self.run_order()
        self.assertEqual(([e['state'] for e in data['gen']], len(self.asked)), (['unparsed', 'missing'], 1))
        self.assertNotIn('html', json.dumps(data))  # сырой ответ остается на сервере
        self.gen = lambda q: json.dumps(ANSWER)
        with mock.patch.object(s.gen_search, 'parse', side_effect=lambda t: {'text': t, 'sources': [], 'rejected': False, 'bullet': False}):
            data = self.run_order()
        self.assertEqual((data['gen'][0]['text'], len(self.asked)), ('<html>', 2))

    def test_answer_is_on_disk_before_parsing(self):
        with mock.patch.object(s.gen_search, 'parse', side_effect=RecursionError):
            self.assertIn('RecursionError', self.run_order()['stop'])
        with mock.patch.object(s.gen_search, 'parse', side_effect=[RecursionError, g.parse(json.dumps(ANSWER))]):
            data = self.run_order()
        self.assertEqual(([e['state'] for e in data['gen']], data['stop']), (['unparsed', 'done'], ['RecursionError']))
        data = self.run_order()
        self.assertEqual(([e['text'] for e in data['gen']], len(self.asked)), (['Советуем Shop B [1]'] * 2, 2))

    def test_good_answer_is_read_again_by_fixed_parser(self):
        data = self.run_order()
        self.assertNotIn('raw', data['gen'][0])
        fixed = {'text': 'полный', 'sources': [], 'rejected': False, 'bullet': False}
        with mock.patch.object(s.gen_search, 'parse', return_value=fixed), mock.patch.object(s.dt, 'datetime', wraps=s.dt.datetime) as clock:
            clock.now.return_value = s.dt.datetime(2027, 1, 5, tzinfo=s.dt.timezone.utc)
            again = self.run_order()
        self.assertEqual(([e['text'] for e in again['gen']], again['gen'][0]['at'], len(self.asked)),
                         (['полный'] * 2, data['gen'][0]['at'], 2))

    def test_cyrillic_domain_is_found_in_both_forms(self):
        for host in ('пример.рф', 'www.xn--e1afmkfd.xn--p1ai'):
            docs = {'status': 'complete', 'docs': [{'position': 4, 'host': host.removeprefix('www.')}]}
            for domain in ('xn--e1afmkfd.xn--p1ai', 'пример.рф'):
                self.assertEqual(y.position_of(docs, domain), 4)
        self.assertEqual(y.position_of({'status': 'complete', 'docs': [{'position': 1, 'host': 'я' * 70 + '.рф'}]}, 'a.ru'), 'absent')

    def test_broken_answer_does_not_hold_other_questions(self):
        self.gen = lambda q: '[{' if q == ORDER['questions'][0] else json.dumps(ANSWER)
        self.run_order()
        data = self.run_order()
        self.assertEqual(([e['state'] for e in data['gen']], len(self.asked)), (['unparsed', 'done'], 2))
        self.assertEqual(data['stop'], ['Нейросеть Яндекса: ответ не разобран'])

    def test_second_process_is_refused(self):
        with s.alone():
            self.assertIn('Прошлый сбор еще идет', self.run_order())
        self.assertEqual(self.calls(), (0, 0, 0))
        self.assertEqual(self.run_order()['stop'], [])

    def test_order_keeps_its_site(self):
        self.run_order()
        for change in ({'domain': 'shop-b.example'}, {'regions': ['39']}):
            self.assertIn('нужен новый номер', self.run_order(**change))
        more = self.run_order(questions=['Где купить стол?', 'Новый вопрос?'])
        self.assertEqual(([e['state'] for e in more['gen']], self.calls()), (['done', 'done'], (3, 2, 2)))

    def test_broken_progress_file_pays_nothing(self):
        s.ic.state_dir('sales').joinpath(ORDER['order'] + '.json').write_text('{"gen"')
        self.assertIn('Файл хода заказа поврежден', self.run_order())
        self.assertEqual(self.calls(), (0, 0, 0))

    def test_foreign_error_shows_only_its_name(self):
        s.ic.state_dir().joinpath('gen.sqlite').write_text('не база' * 200)
        data = self.run_order()
        self.assertIn('DatabaseError', data['stop'])
        self.assertEqual([e['state'] for e in data['serp']], ['done', 'done'])
        with mock.patch.object(s, 'read_order', side_effect=RuntimeError('купить стол')):
            self.assertEqual(self.run_order(), 'ОШИБКА: RuntimeError\n')

    def test_lost_search_ledger_still_gives_result(self):
        self.fetch = lambda op: {'done': False}
        self.run_order()
        (self.state / 'serp.sqlite').unlink()
        self.fetch = lambda op: FULL
        data = self.run_order()
        self.assertEqual((data['stop'], [e['state'] for e in data['serp']]), ([], ['done', 'done']))

    def test_denied_phrase_and_search_may_be_retried(self):
        def deny_phrase(params):
            error = wordstat.WordstatError('Wordstat HTTP 403')
            error.status = 403
            raise error

        def deny_search(body):
            raise y.SearchError('Search API HTTP 403', 403)

        self.top, self.submit = deny_phrase, deny_search
        data = self.run_order()
        self.assertEqual({e['state'] for e in data['wordstat'] + data['serp']}, {'missing'})
        self.top, self.submit = (lambda params: {}), (lambda body: {'id': f'op{len(self.sent)}'})
        self.assertEqual({e['state'] for e in self.run_order()['serp']}, {'done'})

    def test_rate_limit_skips_the_line_and_second_one_stops(self):
        refuse = [1]

        def submit(body):
            if len(self.sent) in refuse:
                raise y.SearchError('Search API HTTP 429', 429)
            return {'id': f'op{len(self.sent)}'}

        self.submit = submit
        with mock.patch.object(s.time, 'sleep', wraps=s.time.sleep) as sleep:
            data = self.run_order()
        self.assertIn(mock.call(60), sleep.mock_calls)
        self.assertEqual([e['state'] for e in data['serp']], ['missing', 'done'])
        self.assertIn('ограничил частоту', data['stop'][0])
        self.assertEqual([e['state'] for e in self.run_order()['serp']], ['done', 'done'])
        self.assertEqual(len(self.sent), 3)

    def test_two_rate_limits_stop_the_run(self):
        def submit(body):
            raise y.SearchError('Search API HTTP 429', 429)

        self.submit = submit
        data = self.run_order(serp=[{'query': q, 'region': '39'} for q in ('а б', 'в г', 'д е')])
        self.assertEqual((data['stop'], len(self.sent), {e['state'] for e in data['serp']}), (['Search API HTTP 429'], 2, {'missing'}))

    def test_searches_keep_a_pause(self):
        sleeps = []
        with mock.patch.object(s.time, 'sleep', sleeps.append):
            self.run_order()
        self.assertEqual(sleeps.count(s.SERP_PAUSE), 2)
        self.assertGreaterEqual(s.SERP_PAUSE, 20)

    def test_denied_key_is_not_paid_and_may_be_retried(self):
        def deny(*_):
            raise g.GenError('Нейросеть Яндекса: HTTP 403', unpaid=True)

        self.gen = deny
        data = self.run_order()
        self.assertEqual(([e['state'] for e in data['gen']], data['stop']), (['missing', 'missing'], ['Нейросеть Яндекса: HTTP 403']))
        self.assertEqual(g.Ledger(self.state / 'gen.sqlite').used(), 0)
        self.gen = lambda q: json.dumps(ANSWER)
        self.assertEqual([e['state'] for e in self.run_order()['gen']], ['done', 'done'])

    def test_lifetime_caps_hold_across_orders(self):
        many = {'questions': [f'Вопрос {i}?' for i in range(10)], 'serp': [{'query': f'стол {i}', 'region': '39'} for i in range(19)],
                'seeds': [f'стол {i}' for i in range(30)]}
        self.assertEqual(self.run_order(**many)['stop'], [])
        self.assertEqual(self.calls(), (10, 19, 30))
        for path in (self.state / 'sales').iterdir():
            path.unlink()  # даже без файла заказа журналы не дают платить снова
        self.assertEqual(self.run_order()['stop'], ['Исчерпан предел фраз для отчетов', 'Исчерпан предел вопросов нейросети',
                                                    'Исчерпан предел запросов выдачи для отчетов'])
        self.assertEqual(self.calls(), (10, 19, 30))

    def test_unclear_and_rejected_questions_count_as_paid(self):
        ledger = g.Ledger(self._path())
        start = s.dt.datetime(2026, 12, 24, tzinfo=s.dt.timezone.utc)
        for n, outcome in enumerate(['done', 'unknown', 'rejected', None, 'unpaid']):
            row = ledger.reserve('sales', start + s.dt.timedelta(seconds=10 * n))
            if outcome:
                ledger.mark(row, outcome)
        self.assertEqual(ledger.used(), 4)
        with self.assertRaises(g.GenError) as caught:
            ledger.reserve('sales', start + s.dt.timedelta(seconds=41))
        self.assertTrue(caught.exception.unpaid)
        self.assertEqual(ledger.used(), 4)
        ledger.conn.close()

    def _path(self):
        return s.ic.state_dir() / 'gen.sqlite'

    def test_unclear_phrase_is_not_paid_twice(self):
        def die(*_):
            raise KeyboardInterrupt

        self.top = die
        with self.assertRaises(KeyboardInterrupt):
            self.run_order()
        self.top = lambda params: {}
        self.assertEqual([e['state'] for e in self.run_order()['wordstat']], ['sent', 'done'])
        self.assertEqual(len(self.phrases), 2)

    def test_search_outcome_is_written_to_ledger(self):
        self.fetch = lambda op: FULL if op == 'op1' else {'done': True, 'error': {'code': 3}}
        self.assertEqual([e['state'] for e in self.run_order()['serp']], ['done', 'failed'])
        with contextlib.closing(s.ic.serp_ledger().conn) as conn:
            self.assertEqual([r[0] for r in conn.execute('SELECT outcome FROM serp_ledger ORDER BY id')], ['done', 'failed'])

    def test_shared_budgets_still_apply(self):
        with mock.patch.object(s.serp_guard, 'MANUAL_MONTH_CAP', 1), mock.patch.object(spend_guard, 'RUB_CAP_MILLI', 20):
            data = self.run_order()
        self.assertEqual(data['stop'], ['Исчерпан общий бюджет месяца', 'Исчерпан предел ручных запросов месяца'])
        self.assertEqual(self.calls(), (2, 1, 1))
        self.assertEqual([e['state'] for e in data['wordstat'] + data['serp']], ['done', 'missing', 'done', 'missing'])

    def test_slow_search_is_taken_by_next_run(self):
        self.fetch = lambda op: {'done': False}
        data = self.run_order()
        self.assertEqual([e['state'] for e in data['serp']], ['wait', 'wait'])
        self.assertIn('12 часов', data['stop'][0])
        self.assertNotIn('op1', json.dumps(data))
        self.fetch = lambda op: FULL
        self.assertEqual([e['state'] for e in self.run_order()['serp']], ['done', 'done'])
        self.assertEqual(self.calls(), (2, 2, 2))

    def test_rate_limit_does_not_hide_waiting_search(self):
        def submit(body):
            if len(self.sent) == 1:
                raise y.SearchError('Search API HTTP 429', 429)
            return {'id': 'op2'}

        self.submit, self.fetch = submit, lambda op: {'done': False}
        stop = self.run_order()['stop'][0]
        self.assertTrue('ограничил частоту' in stop and '12 часов' in stop, stop)

    def test_missing_site_differs_from_unknown_place(self):
        self.fetch = lambda op: xml(*(f's{i}.example' for i in range(20 if op == 'op1' else 7)))
        data = self.run_order()
        self.assertEqual([(e['own'], e['status']) for e in data['serp']], [('absent', 'complete'), (None, 'short')])

    def test_rejected_phrase_does_not_stop_others(self):
        def reply(params):
            if params['phrase'] == 'купить стол':
                error = wordstat.WordstatError('Wordstat HTTP 400')
                error.status = 400
                raise error
            return {}

        self.top = reply
        data = self.run_order()
        self.assertEqual([(e['state'], e.get('total', 0)) for e in data['wordstat']], [('failed', 0), ('done', None)])
        self.assertEqual(data['stop'], [])

    def test_no_secret_stops_before_payment(self):
        with mock.patch.object(s.ic, 'secret', side_effect=s.ic.CheckError('На сервере не задано: X')):
            self.assertEqual(self.run_order()['stop'], ['На сервере не задано: X'] * 3)
        self.assertEqual(self.calls(), (0, 0, 0))

    def test_files_are_private_and_old_ones_go(self):
        self.run_order()
        paths = [self.state / 'gen.sqlite', self.state / 'serp.sqlite', self.state / 'wordstat.sqlite',
                 self.state / 'sales' / (ORDER['order'] + '.json')]
        self.assertEqual({p.stat().st_mode & 0o777 for p in paths}, {0o600})
        old = self.state / 'sales' / '2026-01-01-1.json'
        old.write_text('{}')
        s.os.utime(old, (0, 0))
        s.os.utime(paths[-1], (0, 0))
        self.run_order()
        self.assertFalse(old.exists())
        self.assertEqual(self.calls(), (2, 2, 2))  # свой старый заказ не забыт и не оплачен снова


class ParseTests(unittest.TestCase):
    def test_all_stream_shapes(self):
        one = ANSWER[0]
        snake = {'message': one['message'], 'sources': one['sources'], 'is_bullet_answer': True}
        for text in (json.dumps(ANSWER), json.dumps(one), json.dumps({'result': one}), '\n'.join([json.dumps({'message': {}}), json.dumps(one)]),
                     json.dumps(snake)):
            with self.subTest(text=text[:30]):
                self.assertEqual(g.parse(text)['sources'], [['shop-b.example', True], ['shop-a.example', False]])
        self.assertTrue(g.parse(json.dumps(snake))['bullet'])

    def test_refusal_is_an_answer(self):
        self.assertTrue(g.parse('[{"isAnswerRejected": true}]')['rejected'])

    def test_bad_answers(self):
        for text in ('', '[]', 'нет', '{"message": {"content": " "}}', '[1]', '{"error": {"code": 3}}', json.dumps([ANSWER[0], {'error': {'code': 3}}]), '[{"message": "x"}]'):
            with self.subTest(text=text), self.assertRaises(g.GenError):
                g.parse(text)

    def test_half_symbol_does_not_break_saving(self):
        self.assertEqual(g.parse('[{"message": {"content": "да \\ud83d"}}]')['text'], 'да ?')

    def test_cut_stream(self):
        reply = mock.MagicMock()
        reply.__enter__.return_value.read.side_effect = g.http.client.IncompleteRead(b'[')
        opener = mock.Mock()
        opener.open.return_value = reply
        with mock.patch.object(g.urllib.request, 'build_opener', return_value=opener):
            with self.assertRaises(g.GenError) as caught:
                g._http({}, 'key')
            self.assertFalse(caught.exception.unpaid)
            with self.assertRaises(y.SearchUnknown):
                y._http('GET', y.OPERATION_URL + 'x', 'key')

    def test_http_errors(self):
        for code, unpaid in ((401, True), (403, True), (429, False), (500, False)):
            opener = mock.Mock()
            opener.open.side_effect = urllib.error.HTTPError(g.URL, code, 'x', {}, io.BytesIO(b'body'))
            with mock.patch.object(g.urllib.request, 'build_opener', return_value=opener), self.assertRaises(g.GenError) as caught:
                g._http({}, 'key')
            self.assertEqual((str(caught.exception), caught.exception.unpaid), (f'Нейросеть Яндекса: HTTP {code}', unpaid))


if __name__ == '__main__':
    unittest.main()
