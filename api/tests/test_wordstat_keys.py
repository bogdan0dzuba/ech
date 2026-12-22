"""Подбор ключей клиента на сервере (Issue #769): деньги, остановка, отдельное хранение. Сети нет."""
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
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
        self.calls = []
        self.reply = lambda params: ANSWER
        now = [c.dt.datetime.now(c.dt.timezone.utc).replace(day=10, hour=1)]

        def transport(url, params, key):
            self.calls.append(params['phrase'])
            return self.reply(params)

        def client(ledger, folder, key_source):
            def clock():
                now[0] += c.dt.timedelta(seconds=13)
                return now[0]
            return wordstat_client(ledger, folder, key_source, transport=transport, clock=clock)

        wordstat_client = wordstat.WordstatClient
        for patcher in (mock.patch.object(c, 'STATE', Path(tmp.name) / 'state'), mock.patch.object(c.time, 'sleep'),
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

    def test_series_of_rejections_stops_paying(self):
        self.reply = lambda params: self.fail(400)
        _, data = self.run_keys(body(('client-a', ['раз', 'два', 'три', 'четыре', 'пять'])))
        self.assertEqual((len(self.calls), data['items']), (c.KEYS_MAX_REJECTED, []))

    def test_month_budget_stops_before_call(self):
        with mock.patch.object(c.spend_guard, 'RUB_CAP_MILLI', 20):
            _, data = self.run_keys(body(('client-a', ['раз', 'два'])))
        self.assertEqual((self.calls, data['stop'], data['counts']['paid']), (['раз'], 'Исчерпан общий бюджет месяца', 1))

    def test_old_answers_are_deleted(self):
        self.run_keys(body(('client-a', ['раз'])))
        old = next(c.state_dir(c.KEYS_FOLDER).glob('*.json'))
        stale = c.time.time() - c.KEYS_KEEP.total_seconds() - 60
        c.os.utime(old, (stale, stale))
        self.run_keys(body(('client-a', ['два'])))
        self.assertFalse(old.exists())

    def test_bad_request_is_refused_without_call(self):
        for bad in ({}, body(), body(('Client', ['раз'])), body(('client-a', [])), body(('client-a', ['раз', 'раз'])),
                    body(('client-a', ['раз']), ('client-a', ['два'])), body(('client-a', ['!раз'])),
                    body(('client-a', ['фраза %d' % i for i in range(c.KEYS_MAX_SEEDS + 1)]))):
            code, _ = self.run_keys(bad)
            self.assertEqual(code, 1)
        self.assertEqual(self.calls, [])


if __name__ == '__main__':
    unittest.main()
