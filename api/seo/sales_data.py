"""Платные данные Яндекса для отчета потенциальному клиенту (решение 1621): частоты Вордстата, места в выдаче, ответы
нейросети. Только стандартная библиотека. Запускает работа sales-data.yml на сервере: заказ приходит на stdin, результат
уходит в stdout, то есть в файл раннера, а не в публичный журнал. В stderr только фиксированные слова.

Деньги. Владелец согласовал ОДИН отчет до 100 руб. (24.12.2026), поэтому номер заказа записан в коде (APPROVED), а пределы
считаются за все время по журналам расходов: 30 фраз Вордстата по 2 коп., 19 запросов выдачи (дороже 49 коп. не бывает),
10 вопросов нейросети по 5,08 руб. Вместе не больше 61 руб. Новый отчет: PR с решением и согласие владельца на расход;
номер добавляется только вместе с заменой людей в ответах метками здесь, на сервере (решение 1950).

Повторный запуск продолжает с места остановки и второй раз не платит. Намерение (sent) пишется в файл до вызова: если
процесс оборвался, исход неясен, и такой запрос больше не отправляется. Сырая выдача не хранится: остаются места сайтов.
"""
import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from seo import gen_search, integrations_check as ic, serp_guard, spend_guard, wordstat, yandex_search  # noqa: E402

CLIENT = 'sales'  # метка в журналах расходов: не клиент кабинета, домен сюда не пишется
APPROVED = ('2026-12-24-1',)
MAX_SEEDS, MAX_SERP = 30, 19
UNPAID = gen_search.UNPAID  # отказ авторизации бесплатный: запрос можно повторить
TOP = 10  # сколько первых мест сохраняется по каждому запросу
KEEP = dt.timedelta(days=45)
REUSE = dt.timedelta(days=30)  # столько полученное считается свежим: второй раз за тот же сайт не платим; меньше KEEP
SERP_WAIT = 25 * 60
SERP_PAUSE = 20  # квота выдачи: один отложенный запрос в секунду, но 24.12.2026 второй запрос через 2 с получил 429
QUOTA_PAUSE = 60
MAX_INPUT = 50_000
ORDER_RE = re.compile(r'\d{4}-\d{2}-\d{2}-[1-9]\d?')
DOMAIN_RE = re.compile(r'(?=.{4,253}\Z)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9-]{2,63}')
REGION_RE = re.compile(r'[1-9]\d{0,5}')


def read_order(raw):
    """Заказ проверяется заново на сервере: каждая строка в нем это деньги."""
    def lines(value, limit, size):
        return isinstance(value, list) and len(value) <= limit and len({json.dumps(v) for v in value}) == len(value) \
            and all(isinstance(v, str) and v == v.strip() and 1 < len(v) <= size and not yandex_search.CONTROL.search(v) for v in value)

    try:
        o = json.loads(raw)
        ok = set(o) == {'schema', 'order', 'domain', 'regions', 'seeds', 'serp', 'questions'} and o['schema'] == 1 \
            and ORDER_RE.fullmatch(o['order']) and DOMAIN_RE.fullmatch(o['domain']) \
            and lines(o['seeds'], MAX_SEEDS, 80) and all(ic.KEYS_SEED.fullmatch(s) for s in o['seeds']) \
            and isinstance(o['regions'], list) and 0 < len(o['regions']) <= 3 and all(REGION_RE.fullmatch(r) for r in o['regions']) \
            and lines(o['questions'], gen_search.TOTAL_CAP, 400) \
            and isinstance(o['serp'], list) and all(set(q) == {'query', 'region'} and REGION_RE.fullmatch(q['region']) for q in o['serp']) \
            and lines([q['region'] + ' ' + q['query'] for q in o['serp']], MAX_SERP, 400)
    except (ValueError, KeyError, TypeError):
        ok = False
    if not ok:
        raise ic.CheckError('Заказ не по формату')
    if o['order'] not in APPROVED:
        raise ic.CheckError('Расход на этот отчет не согласован')
    return o


def not_twice(number, site, about):
    """Данные сайта меньше месяца назад получил другой заказ: отказ до платных запросов. Их отдает тот заказ, его фразы и
    вопросы можно дополнить. Проверяется и продолжение прежнего заказа: пока он молчал, данные мог оплатить новый.
    У файлов до этого правила есть только about."""
    for path in sorted(ic.state_dir('sales').glob('*.json')):
        if path.stem == number or time.time() - path.stat().st_mtime > REUSE.total_seconds():
            continue
        try:
            old = json.loads(path.read_text(encoding='utf-8'))
            paid = any(old[part] for part in ('wordstat', 'serp', 'gen'))
            same = site == old.get('site') or about == old['about']
        except (ValueError, KeyError, TypeError, AttributeError):
            raise ic.CheckError(f'Файл хода заказа {path.stem} поврежден, платных запросов не было') from None
        if paid and same:
            raise ic.CheckError(f'Данные этого сайта уже получены меньше месяца назад: заказ {path.stem}')


class Store:
    """Ход одного заказа на диске. Каждая запись это {'state', ...}: sent (отправлен, исход неизвестен), wait (ждем
    операцию), done, failed, unparsed (оплаченный ответ не разобран). raw: ответ нейросети как пришел, с сервера не уходит."""

    def __init__(self, order):
        self.path = ic.state_dir('sales') / (order['order'] + '.json')
        # Полученное относится к этому сайту и регионам: под тем же номером их менять нельзя, фразы и вопросы можно.
        about = hashlib.sha256(json.dumps([order['domain'], order['regions']]).encode()).hexdigest()
        site = hashlib.sha256(order['domain'].removeprefix('www.').encode()).hexdigest()
        if not self.path.exists():
            not_twice(order['order'], site, about)
            self.data = {'about': about, 'site': site, 'wordstat': {}, 'serp': {}, 'gen': {}}
            return
        try:
            self.data = json.loads(self.path.read_text(encoding='utf-8'))
            same = self.data['about'] == about
        except (ValueError, KeyError, TypeError):
            raise ic.CheckError('Файл хода заказа поврежден, платных запросов не было') from None
        if not same:
            raise ic.CheckError('Сайт или регионы заказа изменились: нужен новый номер')
        not_twice(order['order'], site, about)

    def put(self, part, key, **entry):
        """entry без state убирает запись: запрос не был оплачен."""
        if entry:
            self.data[part][key] = dict({'at': f'{dt.datetime.now(dt.timezone.utc):%Y-%m-%d}'}, **entry)
        else:
            self.data[part].pop(key, None)
        tmp = self.path.with_suffix('.part')
        with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w', encoding='utf-8') as stream:
            json.dump(self.data, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, self.path)


@contextlib.contextmanager
def alone():
    """Один сбор на сервере: отмененная работа GitHub могла оставить прежний процесс живым, и вопросы оплатились бы дважды."""
    with open(ic.state_dir() / 'sales.lock', 'a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ic.CheckError('Прошлый сбор еще идет, повторите через час') from None
        yield


def drop_old(order):
    now = time.time()
    # gen-compare.*: ход разового сравнения (решение 1653, код убран), в нем тексты ответов
    for path in [*ic.state_dir('sales').iterdir(), *ic.state_dir().glob('gen-compare.*')]:
        if path.stem != order and now - path.stat().st_mtime > KEEP.total_seconds():
            path.unlink()


def demand(order, store):
    """Частоты фраз в регионах заказа. Возвращает причину остановки или None."""
    ledger = ic.open_ledger(ic.state_dir() / 'wordstat.sqlite')
    with contextlib.closing(ledger.conn):
        key = ic.secret('WORDSTAT_API_KEY')
        client = wordstat.WordstatClient(ledger, ic.secret('WORDSTAT_FOLDER_ID'), lambda: key)
        for seed in order['seeds']:
            if seed in store.data['wordstat']:
                continue
            if sum(1 for r in ledger.since(dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc)) if r[2] == CLIENT) >= MAX_SEEDS:
                return 'Исчерпан предел фраз для отчетов'
            time.sleep(ic.PAUSE)
            store.put('wordstat', seed, state='sent')
            try:
                reply = client.call(CLIENT, 'GetTop', {'phrase': seed, 'regions': order['regions'], 'devices': ['DEVICE_ALL'],
                                                       'numPhrases': '100'})
            except spend_guard.BudgetExceeded as error:
                store.put('wordstat', seed)
                return str(error)
            except wordstat.WordstatError as error:
                if error.status in UNPAID:
                    store.put('wordstat', seed)
                else:
                    store.put('wordstat', seed, state='failed')
                if error.status != 400:  # 400: не принята сама фраза, остальные спросить можно
                    return str(error)
                continue
            total = str(reply.get('totalCount', ''))
            store.put('wordstat', seed, state='done', total=int(total) if re.fullmatch(r'\d{1,12}', total) else None,
                      top=ic.keys_rows(reply.get('results')))
    return None


def serp_key(query):
    return query['region'] + ' ' + query['query']


def serp_send(order, store, client):
    crowded = False
    for query in order['serp']:
        key = serp_key(query)
        if key in store.data['serp']:
            continue
        used = client.ledger.conn.execute('SELECT count(*) FROM serp_ledger WHERE client_id = ?', (CLIENT,)).fetchone()[0]
        if used >= MAX_SERP:
            return 'Исчерпан предел запросов выдачи для отчетов'
        time.sleep(SERP_PAUSE)
        store.put('serp', key, state='sent')
        try:
            op = client.submit(CLIENT, 'manual', query['query'], query['region'])
        except serp_guard.BudgetExceeded as error:
            store.put('serp', key)
            return str(error)
        except yandex_search.SearchUnknown as error:
            return str(error)  # остается sent: повтор был бы второй оплатой
        except yandex_search.SearchError as error:
            if error.code == 429 and not crowded:  # отказ по частоте: строку спросит следующий запуск, предел ее учел
                crowded = True
                store.put('serp', key)
                time.sleep(QUOTA_PAUSE)
                continue
            if error.code in (*UNPAID, 429):
                store.put('serp', key)
            else:
                store.put('serp', key, state='failed')
            return str(error)
        store.put('serp', key, state='wait', op=op)
    return 'Часть выдачи не спрошена: сервис ограничил частоту, следующий запуск спросит, если предел не исчерпан' if crowded else None


def serp_take(order, store, client):
    """Один опрос всех ждущих операций; сколько еще ждет. Из выдачи остаются места: сайт заказа и первые TOP хостов."""
    left = 0
    rows = {op: row for row, op in client.ledger.conn.execute('SELECT id, op FROM serp_ledger WHERE client_id = ?', (CLIENT,)) if op}
    for key, entry in list(store.data['serp'].items()):
        if entry['state'] != 'wait':
            continue
        try:
            result = client.fetch(entry['op'])
        except yandex_search.SearchError:
            left += 1
            continue
        if result['state'] == 'pending':
            left += 1
            continue
        if entry['op'] in rows:
            client.ledger.mark(rows[entry['op']], result['state'])
        if result['state'] != 'done':
            store.put('serp', key, state='failed')
            continue
        store.put('serp', key, state='done', status=result['status'], own=yandex_search.position_of(result, order['domain']),
                  top=[[d['position'], d['host']] for d in result['docs'][:TOP]])
    return left


def positions(order, store):
    with contextlib.closing(ic.serp_ledger().conn) as conn:
        # Не клиент кабинета: тариф и оплату проверять не у кого, право дает согласие владельца на этот заказ.
        client, _ = ic.serp_client(serp_guard.SqliteLedger(conn), authorize=lambda slug: slug == CLIENT)
        stop = serp_send(order, store, client)
        deadline = time.monotonic() + SERP_WAIT
        while serp_take(order, store, client):
            if time.monotonic() > deadline:
                return '; '.join(filter(None, (stop, 'Часть выдачи еще не готова: запустите сбор снова в течение 12 часов')))
            time.sleep(ic.SERP_POLL)
        return stop


def answers(order, store):
    """Вопросы по одному. Первый же сбой останавливает остальные: метод дорогой, а нашим ключом раньше не вызывался.
    Старый неразобранный ответ новых вопросов не держит: деньги за него уже отданы."""
    old = None
    ledger = gen_search.Ledger(ic.state_dir() / 'gen.sqlite')
    os.chmod(ic.state_dir() / 'gen.sqlite', 0o600)
    with contextlib.closing(ledger.conn):
        folder, key = ic.secret('YANDEX_SEARCH_FOLDER_ID'), ic.secret('YANDEX_SEARCH_API_KEY')
        for question in order['questions']:
            entry = store.data['gen'].get(question)
            try:
                if entry and 'raw' in entry:  # деньги уже отданы: читаем сохраненное, вдруг разбор с тех пор исправлен
                    try:
                        answer = gen_search.parse(entry['raw'])
                    except Exception as error:  # сбой разбора старого ответа не держит остальные вопросы
                        old = str(error) if isinstance(error, gen_search.GenError) else reason_of(error)
                        continue
                elif entry:
                    continue
                else:
                    time.sleep(3)
                    store.put('gen', question, state='sent')
                    answer = gen_search.ask(ledger, folder, key, CLIENT, question,
                                            lambda raw: store.put('gen', question, state='unparsed', raw=raw))
            except gen_search.GenError as error:
                if error.unpaid:
                    store.put('gen', question)
                return str(error)
            store.put('gen', question, **dict(store.data['gen'][question], state='done', **answer))
    return old


def result(order, store, stop):
    def part(name, keys):
        out = []
        for key in keys:
            entry = store.data[name].get(key, {'state': 'missing'})
            out.append(dict({k: v for k, v in entry.items() if k not in ('op', 'raw')}, key=key))
        return out

    return {'schema': 1, 'order': order['order'], 'stop': stop, 'wordstat': part('wordstat', order['seeds']),
            'serp': part('serp', [serp_key(q) for q in order['serp']]), 'gen': part('gen', order['questions'])}


def reason_of(error):
    """Свои слова печатаем, у чужого исключения только имя: текст и трассировка ушли бы в публичный журнал."""
    return str(error) if isinstance(error, (ic.CheckError, ic.set_secret.SecretError)) else type(error).__name__


def collect():
    order = read_order(sys.stdin.buffer.read(MAX_INPUT))
    with alone():
        drop_old(order['order'])
        store = Store(order)
        stop = []
        for step in (demand, answers, positions):  # сбой одного источника не мешает остальным
            try:
                reason = step(order, store)
            except Exception as error:
                reason = reason_of(error)
            if reason:
                stop.append(reason)
        return result(order, store, stop)


def main():
    try:
        print(json.dumps(collect(), ensure_ascii=False))
    except Exception as error:
        print('ОШИБКА:', reason_of(error), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
