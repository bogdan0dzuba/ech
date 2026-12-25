"""Разовое сравнение ответов нейросети (docs/CONTENT-REPO.md, раздел 6в): предел 60 руб., повтор без второй оплаты, разбор. Сети нет."""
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
from seo import gen_compare as g

KEY = 'AQVN' + 'x' * 36
ORDER = {'schema': 1, 'order': g.ORDER, 'domain': 'shop-a.example', 'regions': ['39'], 'seeds': [], 'serp': [],
         'questions': ['Где купить стол?', 'Кто делает столы?']}
FLASH, FULL = g.MODELS


def reply(tokens_in=10_000, tokens_out=800, searches=1, text='Shop B https://www.shop-b.example/a, советуем'):
    note = {'type': 'url_citation', 'url': 'https://shop-c.example/x'}
    return json.dumps({'status': 'completed', 'usage': {'input_tokens': tokens_in, 'output_tokens': tokens_out},
                       'output': [{'type': 'web_search_call'}] * searches + [
                           {'type': 'message', 'content': [{'type': 'output_text', 'text': text, 'annotations': [note]}]}]})


class CompareTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / 'state'
        self.sent = []
        self.answer = lambda body: reply()

        def http(body, key):
            self.sent.append((body['model'].rsplit('/', 1)[1], body['input']))
            self.assertEqual(key, KEY)
            on_disk = json.loads((self.state / 'gen-compare.json').read_text(encoding='utf-8'))['ask'][' '.join(self.sent[-1])]
            self.assertEqual((on_disk['state'], on_disk['cost']), ('sent', g.worst(*self.sent[-1])))  # резерв раньше сети
            self.body = body
            return self.answer(body)

        for patcher in (mock.patch.object(g.ic, 'STATE', self.state), mock.patch.object(g.ic, 'secret', return_value='b1folder'),
                        mock.patch.object(g.time, 'sleep'), mock.patch.object(g.compare, '__defaults__', (http,))):
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_main(self, key=KEY, **change):
        out, err = io.StringIO(), io.StringIO()
        raw = json.dumps({'order': dict(ORDER, **change), 'key': key}).encode()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch.object(g.sys, 'stdin', mock.Mock(buffer=io.BytesIO(raw))):
            code = g.main()
        return json.loads(out.getvalue()) if code == 0 else err.getvalue()

    def test_full_run_and_second_run_is_free(self):
        data = self.run_main()
        self.assertEqual((data['stop'], len(self.sent)), ([], 4))
        self.assertEqual(self.sent[:2], [(FLASH, 'Где купить стол?'), (FULL, 'Где купить стол?')])
        self.assertEqual(self.sent[2:], [(FULL, 'Кто делает столы?'), (FLASH, 'Кто делает столы?')])
        self.assertEqual((self.body['max_tool_calls'], self.body['tools'], self.body['store'], self.body['max_output_tokens']),
                         (1, [{'type': 'web_search'}], False, 2000))
        row = data['compare'][0]
        self.assertEqual((row['key'], row['model'], row['sources'], row['searches'], row['tokens']),
                         ('Где купить стол?', FLASH, ['shop-c.example', 'shop-b.example'], 1, [10_000, 800]))
        self.assertNotIn('raw', row)
        self.assertEqual(data['spent'], sum(r['cost'] for r in data['compare']))
        self.assertEqual(self.run_main(), data)
        self.assertEqual(len(self.sent), 4)

    def test_price_by_the_published_rates(self):
        self.assertEqual((g.CAP, g.PAUSE), (6000, 20))
        own = len(g.PROMPT) + 5 + g.SERVICE
        self.assertEqual(g.price(FLASH, 'x' * 5, own + 10_000, 1000, 1), g.math.ceil(91.5 + own / 100 + 25 + 20))
        self.assertEqual(g.price(FULL, 'x' * 5, own + 10_000, 1000, 2), g.math.ceil(183 + own / 20 + 130 + 120))
        self.assertEqual(g.price(FULL, 'x' * 5, 100, 0, 0), 5)
        self.assertEqual(g.worst(FULL, 'x' * 5), g.math.ceil(91.5 + own / 20 + 131.072 * 13 + 240))

    def test_cap_is_never_exceeded_even_at_the_worst_price(self):
        questions = [f'Вопрос {i}?' for i in range(10)]
        self.answer = lambda body: reply(130_000 if body['model'].endswith(FULL) else 65_000, 2000)
        data = self.run_main(questions=questions)
        self.assertLessEqual(data['spent'], 6000)
        self.assertEqual(data['stop'], ['Предел 60 руб.: часть вопросов не задана'])
        self.assertEqual(sum(m == FULL for m, _ in self.sent), 2)  # третий резерв основной модели уже не помещается
        asked = len(self.sent)
        self.run_main(questions=questions)
        self.assertEqual(len(self.sent), asked)

    def test_lost_reply_keeps_the_reserve_and_is_not_repeated(self):
        def lost(body):
            raise g.ic.CheckError('Нейросеть Алисы: нет ответа')
        self.answer = lost
        data = self.run_main()
        self.assertEqual((data['stop'], data['compare'][0]['state'], data['spent']),
                         (['Нейросеть Алисы: нет ответа'], 'sent', g.worst(FLASH, 'Где купить стол?')))
        self.assertEqual(len(self.sent), 1)
        self.answer = lambda body: reply()
        self.run_main()
        self.assertEqual(self.sent.count((FLASH, 'Где купить стол?')), 1)

    def test_refusal_can_be_repeated(self):
        reserve = g.worst(FLASH, 'Где купить стол?')
        for code, spent in ((403, 0), (400, reserve), (429, 2 * reserve)):
            def refuse(body):
                raise g.Refused(code, 'причина ' + KEY)
            self.answer = refuse
            data = self.run_main()
            self.assertEqual((data['stop'], data['spent'], data['error'], data['compare'][0]['state']),
                             ([f'Нейросеть Алисы: HTTP {code}'], spent, 'причина ***', 'missing'))
        self.assertEqual(len(self.sent), 3)

    def test_server_error_is_not_repeated(self):
        def fail(body):
            raise g.Refused(500, 'сбой')
        self.answer = fail
        data = self.run_main()
        self.assertEqual((data['compare'][0]['state'], data['error']), ('sent', 'сбой'))
        self.answer = lambda body: reply()
        self.assertEqual(self.run_main()['error'], '')
        self.assertEqual(self.sent.count((FLASH, 'Где купить стол?')), 1)

    def test_unparsed_reply_is_read_again_for_free(self):
        self.answer = lambda body: reply(text='')
        data = self.run_main()
        self.assertEqual((data['stop'], data['compare'][0]['state']), (['Ответ нейросети не разобран'], 'unparsed'))
        self.assertEqual(len(self.sent), 1)
        self.answer = lambda body: reply()
        again = self.run_main()  # остальные вопросы заданы, оплаченный ответ ждет исправленного разбора
        self.assertEqual((again['stop'], [r['state'] for r in again['compare']]), (data['stop'], ['unparsed', 'done', 'done', 'done']))
        fixed = {'text': 'ок', 'sources': [], 'searches': 1, 'tokens': [1, 1], 'status': 'completed'}
        with mock.patch.object(g, 'parse', return_value=fixed):
            self.assertEqual(self.run_main()['compare'][0]['text'], 'ок')
        self.assertEqual(self.sent.count((FLASH, 'Где купить стол?')), 1)

    def test_ordinary_answers_fit_for_both_models(self):
        questions = [f'Вопрос {i}?' for i in range(10)]
        self.answer = lambda body: reply(15_000)
        data = self.run_main(questions=questions)
        self.assertEqual((data['stop'], len(self.sent)), ([], 20))

    def test_question_above_the_reserve_stops_for_good(self):
        self.answer = lambda body: reply(searches=9)
        for _ in range(2):
            self.assertEqual(self.run_main()['stop'], ['Вопрос обошелся дороже резерва'])
        self.assertEqual(len(self.sent), 1)

    def test_last_question_above_the_reserve_is_named_at_once(self):
        self.answer = lambda body: reply(searches=9 if len(self.sent) == 4 else 1)
        self.assertEqual(self.run_main()['stop'], ['Вопрос обошелся дороже резерва'])
        self.assertEqual(len(self.sent), 4)

    def test_key_does_not_follow_redirects(self):
        handler = g._NoRedirect()
        self.assertIsNone(handler.redirect_request(None, None, 302, '', {}, 'https://other.example/'))
        with mock.patch.object(g.urllib.request, 'build_opener') as build:
            build.return_value.open.side_effect = OSError()
            with self.assertRaises(g.ic.CheckError):
                g._http({}, KEY)
        build.assert_called_once_with(g._NoRedirect)

    def test_bad_requests_and_damaged_file_are_refused(self):
        for change in ({'order': '2026-12-25-1'}, {'questions': ['х' * 401]}, {'key': 'bad key'}, {'key': None}):
            with self.subTest(change=change):
                self.assertIn('ОШИБКА', self.run_main(**change))
        with mock.patch.object(g.sales_data, 'APPROVED', (g.ORDER, '2026-12-25-1')):  # новый отчет согласован, сравнение нет
            self.assertIn('не по формату', self.run_main(order='2026-12-25-1'))
        g.ic.state_dir()
        for text in ('{', '[]', '{"ask": {"x": {}}}', '{"ask": {"x": {"cost": NaN}}}', '{"ask": {}, "refused": -5}'):
            (self.state / 'gen-compare.json').write_text(text, encoding='utf-8')
            self.assertIn('Файл сравнения поврежден', self.run_main())
        self.assertEqual(self.sent, [])

    def test_odd_characters_do_not_break_delivery(self):
        raw = reply(text='Мастер https://xn--e1aybc.xn--p1ai/a, https://столы.рф и https://a\ud800b.example \ud800')
        answer = g.parse(raw)
        json.dumps(answer, ensure_ascii=False).encode()
        self.assertEqual(len(answer['sources']), 3)

    def test_two_runs_at_once(self):
        with mock.patch.object(g.ic, 'STATE', self.state), g.sales_data.alone():
            self.assertIn('Прошлый сбор еще идет', self.run_main())
        self.assertEqual(self.sent, [])

    def test_bad_replies_are_not_parsed(self):
        for raw in ('', '[]', '{}', '{"output": [], "usage": {"input_tokens": 1, "output_tokens": 1}}',
                    '{"output": [1], "usage": {"input_tokens": 1, "output_tokens": 1}}',
                    '{"output": [], "usage": {"input_tokens": -1, "output_tokens": true}}'):
            with self.subTest(raw=raw), self.assertRaises((ValueError, TypeError)):
                g.parse(raw)

    def test_http_layer(self):
        error = urllib.error.HTTPError(g.URL, 400, 'x', {}, io.BytesIO('нет\x00 поля'.encode()))
        opener = mock.Mock()
        with mock.patch.object(g.urllib.request, 'build_opener', return_value=opener):
            opener.open.side_effect = error
            with self.assertRaises(g.Refused) as caught:
                g._http({}, KEY)
            self.assertEqual((caught.exception.code, caught.exception.body), (400, 'нет поля'))
            for lost in (OSError(), g.http.client.IncompleteRead(b'')):
                opener.open.side_effect = lost
                with self.assertRaises(g.ic.CheckError):
                    g._http({}, KEY)
            opener.open.side_effect = None
            opener.open.return_value = io.BytesIO(b'x' * (g.MAX_REPLY + 1))
            with self.assertRaises(g.ic.CheckError):
                g._http({}, KEY)
            request = opener.open.call_args[0][0]
            self.assertEqual((request.full_url, request.get_header('Authorization')), (g.URL, 'Api-Key ' + KEY))


if __name__ == '__main__':
    unittest.main()
