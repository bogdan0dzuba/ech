"""Подбор ключей клиента на сервере (Issue #769): деньги, остановка, отдельное хранение. Сети нет."""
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
from seo import integrations_check as c, wordstat

ANSWER = {'totalCount': '900', 'results': [{'phrase': 'база компаний', 'count': '500'}, {'phrase': 'без числа'}],
          'associations': [{'phrase': 'список фирм', 'count': 40}]}


def body(*items):
    return {'schema': 1, 'items': [{'slug': s, 'region': '225', 'seeds': seeds} for s, seeds in items]}


class KeysTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.calls, self.params = [], []
        self.reply = lambda params: ANSWER
        now = [c.dt.datetime.now(c.dt.timezone.utc).replace(day=10, hour=1)]

        self.slept = []

        def transport(url, params, key):
            self.calls.append(params['phrase'])
            self.params.append(params)
            return self.reply(params)

        def client(ledger, folder, key_source):
            def clock():
                now[0] += c.dt.timedelta(seconds=13)
                return now[0]
            return wordstat_client(ledger, folder, key_source, transport=transport, clock=clock)

        wordstat_client = wordstat.WordstatClient
        for patcher in (mock.patch.object(c, 'STATE', Path(tmp.name) / 'state'), mock.patch.object(c.time, 'sleep', self.slept.append),
                        mock.patch.object(c, 'secret', return_value='fake'),
                        mock.patch.object(c.wordstat, 'WordstatClient', client)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_keys(self, request):
        out, err = io.StringIO(), io.StringIO()
        stdin = mock.Mock(buffer=io.BytesIO(json.dumps(request).encode()))
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), mock.patch.object(c.sys, 'stdin', stdin):
            code = c.main(['wordstat-keys'])
        return code, json.loads(out.getvalue()) if code == 0 else err.getvalue()

    def fail(self, status):
        error = wordstat.WordstatError('Wordstat HTTP %d' % status)
        error.status = status
        raise error

    def test_answer_and_second_run_is_free(self):
        code, data = self.run_keys(body(('client-a', ['база компаний'])))
        self.assertEqual((code, data['stop'], data['counts']['paid']), (0, None, 1))
        answer = data['items'][0]['answers'][0]
        self.assertEqual((answer['total'], answer['top'], answer['similar']),
                         (900, [['база компаний', 500]], [['список фирм', 40]]))
        _, again = self.run_keys(body(('client-a', ['база компаний'])))
        self.assertEqual((self.calls, again['counts']['cached'], again['items']), (['база компаний'], 1, data['items']))

    def test_same_phrase_of_two_clients_is_paid_once(self):
        _, data = self.run_keys(body(('client-a', ['раз']), ('client-b', ['раз'])))
        self.assertEqual((self.calls, data['counts']['paid'], data['counts']['cached'], len(data['items'])), (['раз'], 1, 1, 2))

    def test_client_answers_and_name_stay_out_of_public_export(self):
        self.run_keys(body(('client-a', ['база компаний'])))
        with contextlib.redirect_stdout(io.StringIO()) as out:
            c.main(['wordstat-export'])
        self.assertEqual(json.loads(out.getvalue()), {'ledger': [], 'responses': []})

    def test_stop_keeps_paid_and_next_run_continues(self):
        self.reply = lambda params: self.fail(429) if params['phrase'] == 'три' else ANSWER
        _, data = self.run_keys(body(('client-a', ['раз']), ('client-b', ['два', 'три', 'четыре'])))
        self.assertEqual(([i['slug'] for i in data['items']], data['stop']), (['client-a'], 'Wordstat HTTP 429'))
        self.assertEqual(self.calls, ['раз', 'два', 'три'])
        self.reply = lambda params: ANSWER
        _, data = self.run_keys(body(('client-a', ['раз']), ('client-b', ['два', 'три', 'четыре'])))
        self.assertEqual((len(data['items']), data['stop'], self.calls[3:]), (2, None, ['три', 'четыре']))

    def test_rejected_phrase_is_no_data_not_zero(self):
        self.reply = lambda params: self.fail(400) if params['phrase'] == 'два' else ANSWER
        _, data = self.run_keys(body(('client-a', ['раз', 'два', 'три'])))
        self.assertEqual([a['total'] for a in data['items'][0]['answers']], [900, None, 900])

    def test_rejection_is_not_remembered(self):
        self.reply = lambda params: self.fail(400) if params['phrase'] == 'два' else ANSWER
        self.run_keys(body(('client-a', ['раз', 'два', 'три'])))
        self.reply = lambda params: ANSWER
        _, data = self.run_keys(body(('client-a', ['раз', 'два', 'три'])))
        self.assertEqual((self.calls[3:], [a['total'] for a in data['items'][0]['answers']]), (['два'], [900] * 3))

    def test_series_of_rejections_stops_paying_only_for_this_client(self):
        """Оплаченное до отказов отдается, остальные фразы без чисел: клиент не занимает место в каждом запуске."""
        seeds = ['ноль', 'раз', 'два', 'три', 'четыре', 'пять']
        self.reply = lambda params: self.fail(400) if params['phrase'] in seeds[1:] else ANSWER
        _, data = self.run_keys(body(('client-a', seeds), ('client-b', ['шесть'])))
        self.assertEqual(self.calls, seeds[:1 + c.KEYS_MAX_REJECTED] + ['шесть'])
        self.assertEqual([[a['total'] for a in i['answers']] for i in data['items']], [[900] + [None] * 5, [900]])
        self.assertIn('замерены не все', data['stop'])

    def test_nothing_accepted_closes_no_orders(self):
        self.reply = lambda params: self.fail(400)
        for order in ((('client-a', ['раз', 'два', 'три', 'четыре']), ('client-b', ['пять'])),
                      (('client-a', ['раз', 'два']), ('client-b', ['три', 'четыре']))):  # до трех отказов подряд не дошло
            _, data = self.run_keys(body(*order))
            self.assertEqual((data['items'], data['stop']), ([], 'Яндекс не принял ни одной фразы, снимки не пишутся'))

    def test_real_stop_reason_is_not_hidden_by_rejections(self):
        self.reply = lambda params: ANSWER if params['phrase'] == 'ноль' else self.fail(429 if params['phrase'] == 'пять' else 400)
        _, data = self.run_keys(body(('client-a', ['ноль', 'раз', 'два', 'три']), ('client-b', ['пять'])))
        self.assertEqual(([i['slug'] for i in data['items']], data['stop']), (['client-a'], 'Wordstat HTTP 429'))

    def test_paid_answer_after_rejections_is_still_used(self):
        self.run_keys(body(('client-b', ['пять'])))
        self.reply = lambda params: self.fail(400)
        _, data = self.run_keys(body(('client-a', ['раз', 'два', 'три', 'пять', 'шесть'])))
        self.assertEqual(self.calls, ['пять', 'раз', 'два', 'три'])
        self.assertEqual([a['total'] for a in data['items'][0]['answers']], [None, None, None, 900, None])

    def test_broken_saved_file_does_not_stop_anyone(self):
        folder = c.state_dir(c.KEYS_FOLDER)
        (folder / '20261201T000000Z-GetTop.json').write_text('{"fetched_at": "20', encoding='utf-8')
        code, data = self.run_keys(body(('client-a', ['раз'])))
        self.assertEqual((code, data['counts']['paid']), (0, 1))

    def test_interrupted_write_leaves_no_answer_file(self):
        with mock.patch.object(c.json, 'dump', side_effect=OSError), self.assertRaises(OSError):
            c.save(c.KEYS_FOLDER, 'GetTop', {})
        self.assertEqual(list(c.saved_responses(c.KEYS_FOLDER)), [])
        with contextlib.redirect_stdout(io.StringIO()):
            c.main(['wordstat-forget'])
        self.assertEqual(list(c.state_dir(c.KEYS_FOLDER).iterdir()), [])

    def test_real_transport_names_http_status(self):
        """Отказ 400 должен дойти до client_keys кодом: иначе одна непринятая фраза остановит весь запуск."""
        opener = mock.Mock()
        opener.open.side_effect = urllib.error.HTTPError('https://x', 400, 'bad', {}, io.BytesIO())
        with mock.patch.object(wordstat.urllib.request, 'build_opener', return_value=opener), \
                self.assertRaises(wordstat.WordstatError) as caught:
            wordstat._post('https://x', {}, 'fake')
        self.assertEqual(caught.exception.status, 400)

    def test_scattered_rejections_do_not_skip(self):
        self.reply = lambda params: self.fail(400) if params['phrase'].startswith('не') else ANSWER
        _, data = self.run_keys(body(('client-a', ['не раз', 'не два', 'да', 'не три', 'не четыре'])))
        self.assertEqual((len(data['items']), data['stop'], data['counts']['rejected']), (1, None, 4))

    def test_call_params_and_pause(self):
        self.run_keys(body(('client-a', ['раз', 'два'])))
        self.assertEqual({k: self.params[0][k] for k in ('phrase', 'regions', 'numPhrases')},
                         {'phrase': 'раз', 'regions': ['225'], 'numPhrases': c.KEYS_PHRASES})
        self.assertEqual(self.slept, [c.PAUSE] * 2)

    def test_saved_answer_of_other_month_region_or_size_is_not_reused(self):
        self.run_keys(body(('client-a', ['раз'])))
        path = next(c.state_dir(c.KEYS_FOLDER).glob('*.json'))
        good = json.loads(path.read_text(encoding='utf-8'))
        for change in (lambda r: r.update(fetched_at='2020-01-05T00:00:00+00:00'),
                       lambda r: r['data']['request'].update(regions=['213']), lambda r: r['data']['request'].update(numPhrases='50')):
            for p in c.state_dir(c.KEYS_FOLDER).glob('*.json'):
                p.unlink()
            record = json.loads(json.dumps(good))
            change(record)
            path.write_text(json.dumps(record), encoding='utf-8')
            before = len(self.calls)
            self.run_keys(body(('client-a', ['раз'])))
            self.assertEqual(len(self.calls), before + 1)

    def test_month_budget_stops_before_call(self):
        with mock.patch.object(c.spend_guard, 'RUB_CAP_MILLI', 20):
            _, data = self.run_keys(body(('client-a', ['раз', 'два'])))
        self.assertEqual((self.calls, data['stop'], data['counts']['paid']), (['раз'], 'Исчерпан общий бюджет месяца', 1))

    def test_old_answers_are_deleted(self):
        self.run_keys(body(('client-a', ['раз'])))
        old = next(c.state_dir(c.KEYS_FOLDER).glob('*.json'))
        part = old.with_suffix('.part')  # недописанный ответ тоже несет фразы клиента
        part.write_text('{', encoding='utf-8')
        stale = c.time.time() - c.KEYS_KEEP.total_seconds() - 60
        for path in (old, part):
            c.os.utime(path, (stale, stale))
        self.run_keys(body(('client-a', ['два'])))
        self.assertEqual((old.exists(), part.exists()), (False, False))

    def test_forget_deletes_client_answers_only(self):
        self.run_keys(body(('client-a', ['раз']), ('client-b', ['два'])))
        c.save('wordstat', 'GetTop', {'own': 1})
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(c.main(['wordstat-forget']), 0)
        self.assertEqual(out.getvalue(), 'удалено сохраненных ответов: 2\n')
        self.assertEqual((list(c.saved_responses(c.KEYS_FOLDER)), len(list(c.saved_responses()))), ([], 1))

    def test_bad_request_is_refused_without_call(self):
        for bad in ({}, body(), body(('Client', ['раз'])), body(('client-a', [])), body(('client-a', ['раз', 'раз'])),
                    body(('client-a', ['раз']), ('client-a', ['два'])), body(('client-a', ['!раз'])),
                    body(('client-a', ['купить -бу'])), body(('client-a', ['купить +в'])),
                    body(('client-a', ['фраза %d' % i for i in range(c.KEYS_MAX_SEEDS + 1)]))):
            code, _ = self.run_keys(bad)
            self.assertEqual(code, 1)
        self.assertEqual(self.calls, [])


if __name__ == '__main__':
    unittest.main()
