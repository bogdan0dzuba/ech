"""Выдача Яндекса (Issue #976): ограничитель serp_guard, клиент yandex_search, действия serp-* в integrations_check.

Синтетические проверки (а)-(е) из исследования T2 (#976 issuecomment-7854244529, раздел 6)."""
import base64
import contextlib
import datetime as dt
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from seo import integrations_check as c
from seo import serp_guard as g
from seo import yandex_search as y

MSK = g.MSK
NOON = dt.datetime(2026, 12, 19, 12, 0, tzinfo=MSK)
NIGHT = dt.datetime(2026, 12, 20, 1, 0, tzinfo=MSK)


def xml_doc(url, title='Заголовок'):
    parts = ['<doc>']
    if url is not None:
        parts.append(f'<url>{url}</url>')
    if title is not None:
        parts.append(f'<title>{title} <hlword>слово</hlword></title>')
    parts.append('</doc>')
    return '<group>' + ''.join(parts) + '</group>'


def serp(urls, titles=None):
    groups = ''.join(xml_doc(u, None if titles is not None and not titles[i] else 'Заголовок')
                     for i, u in enumerate(urls))
    return ('<?xml version="1.0" encoding="utf-8"?><yandexsearch version="1.0"><request/><response>'
            f'<results><grouping>{groups}</grouping></results></response></yandexsearch>').encode()


def operation(xml):
    return {'id': 'op1', 'done': True, 'response': {'rawData': base64.b64encode(xml).decode()}}


class Fake:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []

    def __call__(self, method, url, key, body):
        self.calls.append((method, url, body))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ledger = g.open_ledger(Path(tmp.name) / 'serp.sqlite')
        self.addCleanup(self.ledger.conn.close)

    def client(self, transport, at=NOON):
        return y.SearchClient(self.ledger, 'folder1', lambda: 'key', transport=transport, clock=lambda: at)

    def fill(self, n, client_id='c1', kind='night', at=NOON - dt.timedelta(hours=1)):
        with self.ledger.transaction():
            for _ in range(n):
                self.ledger.add(at, client_id, kind)


class GuardTests(Base):
    def test_client_cap(self):
        self.fill(g.CLIENT_MONTH_CAP, 'c1')
        with self.assertRaisesRegex(g.BudgetExceeded, 'предел клиента'):
            g.reserve(self.ledger, 'c1', 'manual', NOON)
        g.reserve(self.ledger, 'c2', 'manual', NOON)  # другой клиент не задет

    def test_total_cap_across_clients(self):
        self.fill(g.TOTAL_MONTH_CAP // 2, 'c1')
        self.fill(g.TOTAL_MONTH_CAP - g.TOTAL_MONTH_CAP // 2, 'c2')
        with self.assertRaisesRegex(g.BudgetExceeded, 'общий потолок'):
            g.reserve(self.ledger, 'c3', 'manual', NOON)

    def test_manual_cap(self):
        self.fill(g.MANUAL_MONTH_CAP, 'c1', 'manual')
        with self.assertRaisesRegex(g.BudgetExceeded, 'ручных'):
            g.reserve(self.ledger, 'c2', 'manual', NOON)

    def test_night_disabled_and_window(self):
        self.assertFalse(g.NIGHT_ENABLED)
        with self.assertRaisesRegex(g.BudgetExceeded, 'юриста'):
            g.reserve(self.ledger, 'c1', 'night', NIGHT)
        with mock.patch.object(g, 'NIGHT_ENABLED', True):
            with self.assertRaisesRegex(g.BudgetExceeded, '00:00-06:00'):
                g.reserve(self.ledger, 'c1', 'night', NOON)
            with self.assertRaisesRegex(g.BudgetExceeded, '00:00-06:00'):
                g.reserve(self.ledger, 'c1', 'night', dt.datetime(2026, 12, 20, 6, 0, tzinfo=MSK))
            g.reserve(self.ledger, 'c1', 'night', NIGHT)

    def test_one_per_second(self):
        g.reserve(self.ledger, 'c1', 'manual', NOON)
        with self.assertRaisesRegex(g.BudgetExceeded, 'в секунду'):
            g.reserve(self.ledger, 'c2', 'manual', NOON + dt.timedelta(milliseconds=500))
        g.reserve(self.ledger, 'c2', 'manual', NOON + dt.timedelta(seconds=1))

    def test_month_by_moscow(self):
        # 30.11 22:30 UTC это уже 1.12 по Москве: декабрьский запрос не тратит ноябрьский предел и наоборот
        self.fill(g.CLIENT_MONTH_CAP, 'c1', at=dt.datetime(2026, 11, 30, 20, 0, tzinfo=dt.timezone.utc))
        g.reserve(self.ledger, 'c1', 'manual', dt.datetime(2026, 11, 30, 22, 30, tzinfo=dt.timezone.utc))
        with self.assertRaises(g.BudgetExceeded):
            g.reserve(self.ledger, 'c1', 'manual', dt.datetime(2026, 11, 30, 20, 30, tzinfo=dt.timezone.utc))

    def test_bad_client_and_kind(self):
        for client_id, kind in [('', 'manual'), ('C1', 'manual'), ('c1', 'sync'), (None, 'manual')]:
            with self.assertRaises(g.BudgetExceeded):
                g.reserve(self.ledger, client_id, kind, NOON)
        self.assertEqual(self.ledger.since(g.month_start(NOON)), [])

    def test_survives_reopen(self):
        g.reserve(self.ledger, 'c1', 'manual', NOON)
        path = self.ledger.conn.execute('PRAGMA database_list').fetchone()[2]
        again = g.open_ledger(path)
        self.addCleanup(again.conn.close)
        self.assertEqual(g.usage(again, NOON, 'c1'), {'night': 0, 'manual': 1})


class ClientTests(Base):
    def test_a_flat_serp_with_repeated_domain(self):
        urls = ['https://www.a.ru/1', 'https://b.ru/', 'https://a.ru/2'] + [f'https://s{i}.ru/' for i in range(17)]
        result = y.parse_xml(serp(urls))
        self.assertEqual(result['status'], 'complete')
        self.assertEqual([d['position'] for d in result['docs']], list(range(1, 21)))
        best = y.best_positions(result['docs'])
        self.assertEqual(best['a.ru'], 1)
        self.assertEqual(len(best), 19)
        self.assertEqual(y.position_of(result, 'b.ru'), 2)
        self.assertEqual(y.position_of(result, 'shop.b.ru'), 'absent')
        self.assertEqual(y.position_of(result, 'nobody.ru'), 'absent')
        self.assertEqual(result['docs'][0]['title'], 'Заголовок слово')

    def test_b_missing_fields(self):
        urls = [f'https://s{i}.ru/' for i in range(20)]
        urls[4] = None
        result = y.parse_xml(serp(urls, titles=[i != 2 for i in range(20)]))
        self.assertEqual(result['status'], 'partial')
        self.assertIsNone(result['docs'][2]['title'])
        self.assertIsNone(result['docs'][4]['host'])
        self.assertEqual(result['docs'][5]['position'], 6)
        self.assertIsNone(y.position_of(result, 'nobody.ru'))  # пропуск: «нет сайта» не утверждаем
        short = y.parse_xml(serp(['https://a.ru/', 'javascript:alert(1)']))
        self.assertEqual(short['status'], 'partial')
        short = y.parse_xml(serp(['https://a.ru/']))
        self.assertEqual(short['status'], 'short')
        self.assertIsNone(y.position_of(short, 'b.ru'))

    def test_empty_and_error_answers(self):
        empty = b'<yandexsearch><response><error code="15">nothing</error></response></yandexsearch>'
        self.assertEqual(y.parse_xml(empty), {'status': 'empty', 'docs': [], 'error_code': '15'})
        self.assertEqual(y.position_of(y.parse_xml(empty), 'a.ru'), 'absent')
        other = b'<yandexsearch><response><error code="31">x</error></response></yandexsearch>'
        self.assertEqual(y.parse_xml(other)['status'], 'error')
        self.assertIsNone(y.position_of(y.parse_xml(other), 'a.ru'))
        for bad in [b'<html/>', b'not xml', b'<!DOCTYPE x [<!ENTITY a "b">]><yandexsearch/>', 'str']:
            with self.assertRaises(y.SearchError):
                y.parse_xml(bad)

    def test_c_429_and_timeout_after_post_are_paid_and_not_retried(self):
        fake = Fake(y.SearchError('Search API HTTP 429', 429))
        with self.assertRaises(y.SearchError):
            self.client(fake).submit('c1', 'manual', 'фраза', '225')
        fake = Fake(y.SearchUnknown('нет ответа'))
        with self.assertRaises(y.SearchUnknown):
            self.client(fake, NOON + dt.timedelta(seconds=2)).submit('c1', 'manual', 'фраза', '225')
        self.assertEqual(len(fake.calls), 1)  # без повтора внутри клиента
        fake = Fake(RuntimeError('транспорт упал'))
        with self.assertRaises(y.SearchUnknown):
            self.client(fake, NOON + dt.timedelta(seconds=4)).submit('c1', 'manual', 'фраза', '225')
        fake = Fake({'done': False})  # нет номера операции
        with self.assertRaises(y.SearchUnknown):
            self.client(fake, NOON + dt.timedelta(seconds=6)).submit('c1', 'manual', 'фраза', '225')
        rows = self.ledger.rows(g.month_start(NOON))
        self.assertEqual([r[4] for r in rows], ['rejected', 'unknown', 'unknown', 'unknown'])
        self.assertEqual(g.usage(self.ledger, NOON, 'c1')['manual'], 4)  # все четыре учтены как оплаченные

    def test_d_operation_pending_then_ready_or_expired(self):
        xml = serp([f'https://s{i}.ru/' for i in range(20)])
        fake = Fake({'id': 'op1', 'done': False}, {'id': 'op1', 'done': False}, operation(xml),
                    y.SearchError('Search API HTTP 404', 404), {'id': 'op2', 'done': True, 'error': {'code': 8}})
        client = self.client(fake)
        op = client.submit('c1', 'manual', 'фраза', '225')
        self.assertEqual(op, 'op1')
        self.assertEqual(self.ledger.rows(g.month_start(NOON))[0][4:], ('accepted', 'op1'))
        self.assertEqual(client.fetch(op), {'state': 'pending'})
        done = client.fetch(op)
        self.assertEqual((done['state'], done['status'], len(done['docs'])), ('done', 'complete', 20))
        self.assertEqual(client.fetch('op1'), {'state': 'expired'})
        self.assertEqual(client.fetch('op2'), {'state': 'failed', 'error_code': 8})
        self.assertEqual(g.usage(self.ledger, NOON)['manual'], 1)  # опрос не резервируется
        self.assertEqual(fake.calls[1][0], 'GET')
        self.assertTrue(fake.calls[1][1].startswith(y.OPERATION_URL))
        for bad in ['../x', '', 'a' * 65]:
            with self.assertRaises(y.SearchError):
                client.fetch(bad)

    def test_e_region_and_type_checked_before_paid_call(self):
        fake = Fake()
        client = self.client(fake)
        for query, region in [('фраза', 'Москва'), ('фраза', '0'), ('фраза', ''), ('', '225'),
                              ('x' * 401, '225'), ('a\x00b', '225')]:
            with self.assertRaises(y.SearchError):
                client.submit('c1', 'manual', query, region)
        self.assertEqual(fake.calls, [])
        self.assertEqual(self.ledger.rows(g.month_start(NOON)), [])
        body = y.request_body('фраза', '213', 'folder1')
        self.assertEqual(body['query'], {'searchType': 'SEARCH_TYPE_RU', 'queryText': 'фраза', 'page': '0'})
        self.assertEqual(body['groupSpec'], {'groupMode': 'GROUP_MODE_FLAT', 'groupsOnPage': '20', 'docsInGroup': '1'})
        self.assertEqual((body['region'], body['responseFormat'], body['folderId']), ('213', 'FORMAT_XML', 'folder1'))

    def test_f_budget_reached_means_no_network(self):
        self.fill(g.CLIENT_MONTH_CAP, 'c1')
        fake = Fake()
        with self.assertRaises(g.BudgetExceeded):
            self.client(fake).submit('c1', 'manual', 'фраза', '225')
        self.assertEqual(fake.calls, [])

    def test_key_problems_stop_before_reserve(self):
        fake = Fake()
        for source in [lambda: '', lambda: None, lambda: 1 / 0]:
            client = y.SearchClient(self.ledger, 'folder1', source, transport=fake, clock=lambda: NOON)
            with self.assertRaisesRegex(y.SearchError, 'Ключ'):
                client.submit('c1', 'manual', 'фраза', '225')
        self.assertEqual(self.ledger.rows(g.month_start(NOON)), [])
        with self.assertRaises(y.SearchError):
            y.SearchClient(object(), 'folder1', lambda: 'k')


def run(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = c.main(list(argv))
    return code, out.getvalue()


class CommandTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for target, value in [('STATE', Path(tmp.name) / 'state'), ('SERP_POLL', 0)]:
            patcher = mock.patch.object(c, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_serp_limit_on_empty_and_used_ledger(self):
        code, out = run('serp-limit')
        self.assertEqual(code, 0, out)
        for line in ['контроль на пустом журнале: запрос пропущен', 'предел клиента: отказ до вызова',
                     'общий потолок: отказ до вызова', 'предел ручных: отказ до вызова', 'ночной сбор: отказ до вызова',
                     'сетевых вызовов при отказах: 0', 'ночной сбор включен: нет']:
            self.assertIn(line, out)
        ledger = c.serp_ledger()
        now = dt.datetime.now(dt.timezone.utc)
        with ledger.transaction():
            for _ in range(7):
                ledger.add(max(now - dt.timedelta(minutes=10), g.month_start(now)), 'echo-ai', 'manual')
        code, out = run('serp-limit')
        self.assertEqual(code, 0, out)
        self.assertIn('ручных 7', out)
        self.assertEqual(g.usage(ledger, now)['manual'], 7)  # настоящий журнал проверкой не тронут
        ledger.conn.close()

    def test_serp_limit_detects_broken_guard(self):
        with mock.patch.object(g, 'check', lambda *a: None):
            code, out = run('serp-limit')
        self.assertEqual(code, 1, out)
        self.assertIn('пропустил', out)

    def smoke(self, *replies, resource=(401, {})):
        fake = Fake(*replies)
        secrets = {'YANDEX_SEARCH_API_KEY': 'AQVNsecretkey', 'YANDEX_SEARCH_FOLDER_ID': 'b1folder'}
        real_client = y.SearchClient
        with mock.patch.object(c, 'secret', secrets.__getitem__), \
                mock.patch.object(c, 'fetch', return_value=resource) as probe, \
                mock.patch.object(c.yandex_search, 'SearchClient',
                                  lambda ledger, folder, source: real_client(ledger, folder, source, transport=fake)):
            code, out = run('serp-smoke')
        self.assertNotIn('AQVN', out)
        self.assertNotIn('b1folder', out)
        return code, out, fake, probe

    def test_serp_smoke_one_request_and_report_without_content(self):
        xml = serp(['https://echo-ai.tech/'] + [f'https://s{i}.ru/' for i in range(19)])
        code, out, fake, probe = self.smoke({'id': 'op1', 'done': False}, {'id': 'op1', 'done': False}, operation(xml))
        self.assertEqual(code, 0, out)
        self.assertEqual([m for m, *_ in fake.calls], ['POST', 'GET', 'GET'])
        self.assertIn('Resource Manager отказал, HTTP 401', out)
        self.assertIn('выдача complete | документов 20 | с адресом 20', out)
        self.assertIn('echo-ai.tech: 1', out)
        self.assertNotIn('s1.ru', out)
        self.assertNotIn('Заголовок', out)
        self.assertEqual(probe.call_args[0][1], {'Authorization': 'Api-Key AQVNsecretkey'})
        ledger = c.serp_ledger()
        self.assertEqual([r[4] for r in ledger.rows(g.month_start(dt.datetime.now(dt.timezone.utc)))], ['done'])
        ledger.conn.close()

    def test_serp_smoke_refuses_wide_key_before_paid_call(self):
        code, out, fake, _ = self.smoke(resource=(200, {'id': 'b1folder'}))
        self.assertEqual(code, 1, out)
        self.assertIn('область шире нужной', out)
        self.assertEqual(fake.calls, [])

    def test_serp_smoke_unknown_outcome_not_retried_and_pending_blocks_new(self):
        code, out, fake, _ = self.smoke(y.SearchUnknown('нет ответа'))
        self.assertEqual(code, 1, out)
        self.assertIn('Исход отправки неясен', out)
        self.assertEqual(len(fake.calls), 1)
        ledger = c.serp_ledger()
        with ledger.transaction():
            row = ledger.add(dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=1), 'echo-ai', 'manual')
            ledger.mark(row, 'accepted', 'op9')
        ledger.conn.close()
        code, out, fake, _ = self.smoke()
        self.assertEqual(code, 1, out)
        self.assertIn('сначала serp-poll', out)
        self.assertEqual(fake.calls, [])


if __name__ == '__main__':
    unittest.main()
