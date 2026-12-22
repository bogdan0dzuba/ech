"""Ручные проверки внешних интеграций на сервере (Refs #32, #34, #37, #38). Только стандартная библиотека.

Запуск: python3 -I api/seo/integrations_check.py <команда>. Запускает сценарий integrations.yml от echo-deploy.
Ключи читаются из ~/.config/echo-ai/secrets.env и не печатаются; тела ошибочных ответов не печатаются.
Платные запросы Вордстата идут только через общий журнал расходов (spend_guard), выдачи Яндекса через свой журнал
serp.sqlite (serp_guard, Issue #976).
"""
import base64
import contextlib
import datetime as dt
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from seo import serp_guard, set_secret, spend_guard, wordstat, yandex_search  # noqa: E402

CLIENT = 'echo-ai'
RUSSIA = '225'
PAUSE = 13  # секунд между платными запросами: предел ограничителя 5 в минуту
STATE = Path.home() / '.local/state/echo-ai'
COUNTER = '114964106'
SITE = 'https://echo-ai.tech/'
SEED = Path(__file__).with_name('ledger_seed.json')  # платные запросы 09.12.2026 с Mac mini до запуска на сервере


class CheckError(RuntimeError):
    pass


def secret(name):
    directory = os.open(Path.home() / '.config/echo-ai', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        value = set_secret.load(directory).get(name)
    finally:
        os.close(directory)
    if not value:
        raise CheckError('На сервере не задано: ' + name)
    return value


def state_dir(*parts):
    path = STATE.joinpath(*parts)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def open_ledger(path):
    connection = sqlite3.connect(path, isolation_level=None, timeout=30)
    os.chmod(path, 0o600)
    return spend_guard.SqliteLedger(connection)


def save(folder, name, payload):
    now = dt.datetime.now(dt.timezone.utc)
    path = state_dir(folder) / f'{now:%Y%m%dT%H%M%S%fZ}-{name}.json'
    part = path.with_suffix('.part')  # обрыв посреди записи не оставляет половину ответа под рабочим именем
    with open(part, 'x', encoding='utf-8') as stream:
        json.dump({'fetched_at': now.isoformat(), 'data': payload}, stream, ensure_ascii=False)
    os.chmod(part, 0o600)
    os.replace(part, path)


def check_limit():
    """Проверка ограничителя на этом сервере без сети: временная копия настоящего журнала добивается до 100 руб."""
    now = dt.datetime.now(dt.timezone.utc)
    real = open_ledger(state_dir() / 'wordstat.sqlite')
    month = real.since(spend_guard._month_start(now))
    spent = sum(spend_guard.PRICE_RUB_PER_1000[row[0]] for row in month)
    free = (spend_guard.RUB_CAP_MILLI - spent) // spend_guard.PRICE_RUB_PER_1000['GetTop']
    print(f'расход этого месяца по настоящему журналу, руб.: {spent / 1000:.3f} ({len(month)} запросов); '
          f'до 100 руб. еще {free} запросов GetTop')
    calls = []
    with tempfile.TemporaryDirectory() as tmp:
        ledger = open_ledger(Path(tmp) / 'test.sqlite')
        old = max(now - dt.timedelta(minutes=5), spend_guard._month_start(now))
        with ledger.transaction():
            for method, _, client_id in month:
                ledger.add(method, old, client_id)
            for _ in range(free):
                ledger.add('GetTop', old, 'other-client')
        client = wordstat.WordstatClient(ledger, 'test', lambda: 'test', transport=lambda *a: calls.append(a))
        try:
            client.call(CLIENT, 'GetTop', {'phrase': 'test'})
        except spend_guard.BudgetExceeded as error:
            print('отказ до вызова при 100 руб. с учетом уже потраченного:', error)
        else:
            raise CheckError('Ограничитель пропустил запрос сверх бюджета')
        ledger.conn.close()
    if calls:
        raise CheckError('Был сетевой вызов сверх бюджета')
    print('сетевых вызовов при отказе: 0')


def seed_ledger():
    """Перенести в серверный журнал уже оплаченные запросы. Повторный запуск ничего не добавляет."""
    ledger = open_ledger(state_dir() / 'wordstat.sqlite')
    added = 0
    with ledger.transaction():
        have = {(m, at.isoformat(), c) for m, at, c in ledger.since(dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc))}
        for row in json.loads(SEED.read_text(encoding='utf-8')):
            at = dt.datetime.fromisoformat(row['at'])
            if (row['method'], at.isoformat(), row['client_id']) not in have:
                ledger.add(row['method'], at, row['client_id'])
                added += 1
    now = dt.datetime.now(dt.timezone.utc)
    print(f'перенесено записей: {added}; расход этого месяца, руб.: {spend_guard.spent_rub(ledger, now):.3f}')


def saved_responses(folder='wordstat'):
    for path in sorted(state_dir(folder).glob('*.json')):
        try:
            record = json.loads(path.read_text(encoding='utf-8'))
        except ValueError:
            print('поврежденный файл ответа пропущен', file=sys.stderr)  # один файл не останавливает замеры всех
            continue
        yield record


def export():
    """Сохраненные ответы Вордстата и журнал расходов (копия вне сервера) одним JSON, без ключей и folderId.
    Итог уходит в артефакт публичного репозитория, поэтому только Echo AI: имен других клиентов и их ответов здесь нет."""
    ledger = open_ledger(state_dir() / 'wordstat.sqlite')
    rows = [{'method': m, 'at': at.isoformat(), 'client_id': c}
            for m, at, c in ledger.since(dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc)) if c == CLIENT]
    print(json.dumps({'ledger': rows, 'responses': list(saved_responses())}, ensure_ascii=False, indent=1))


def month_shift(day, months):
    index = day.year * 12 + day.month - 1 + months
    return dt.date(index // 12, index % 12 + 1, 1)


def cached(method, params):
    """Ответ на тот же запрос, полученный в этом календарном месяце: за него второй раз не платим."""
    month = f'{dt.datetime.now(dt.timezone.utc):%Y-%m}'
    for record in saved_responses():
        if record['fetched_at'].startswith(month) and record['data']['request'] == params \
                and ('period' in params) == (method == 'GetDynamics'):
            return record['data']['response']
    return None


def wordstat_call(client, method, phrase):
    params = {'phrase': phrase, 'regions': [RUSSIA], 'devices': ['DEVICE_ALL']}
    today = dt.datetime.now(dt.timezone.utc).date()
    if method == 'GetDynamics':
        end = month_shift(today, 0) - dt.timedelta(days=1)
        params.update(period='PERIOD_MONTHLY', fromDate=f'{month_shift(today, -12)}T00:00:00Z',
                      toDate=f'{end}T00:00:00Z')
    else:
        params['numPhrases'] = '200'  # цена за запрос, а не за число фраз в ответе
    payload = cached(method, params)
    if payload is None:
        time.sleep(PAUSE)
        payload = client.call(CLIENT, method, params)  # при ошибке исключение: без повторов
        save('wordstat', method, {'request': params, 'response': payload})
    if method == 'GetDynamics':
        points = payload.get('results') or []
        last = points[-1] if points else {}
        print(f'GetDynamics | {phrase} | точек {len(points)} | последняя {str(last.get("date", "нет данных"))[:10]} '
              f'{last.get("count", "нет данных")} | {wordstat.data_freshness(payload, today)}')
    else:
        print(f'GetTop | {phrase} | за 30 дней: {payload.get("totalCount", "нет данных")}')


def plan_phrases():
    text = (Path(__file__).resolve().parents[2] / 'docs/CONTENT-PLAN-echo-ai.md').read_text(encoding='utf-8')
    return [m.group(1).strip() for m in re.finditer(r'^\| \d+ \| \d \| ([^|]+?) \|', text, re.M)]


def pilot():
    phrases = plan_phrases()
    if len(phrases) != 30:  # пустой или разросшийся план не должен молча менять число платных запросов
        raise CheckError(f'В плане ожидалось 30 фраз, найдено {len(phrases)}')
    run_wordstat(phrases)


BATCH2 = 'docs/research/wordstat-2026-12-09/batch2-phrases.txt'


def batch2():
    path = Path(__file__).resolve().parents[2] / BATCH2
    try:
        lines = path.read_text(encoding='utf-8').splitlines()
    except (OSError, UnicodeDecodeError):
        raise CheckError('Нет списка фраз') from None
    phrases = [line.strip() for line in lines if line.strip()]
    if len(phrases) != 62 or len(set(phrases)) != 62:  # число платных запросов не должно меняться молча
        raise CheckError(f'В списке ожидалось 62 разные фразы, найдено {len(phrases)}')
    run_wordstat(phrases)


def run_wordstat(phrases):
    key = secret('WORDSTAT_API_KEY')
    ledger = open_ledger(state_dir() / 'wordstat.sqlite')
    client = wordstat.WordstatClient(ledger, secret('WORDSTAT_FOLDER_ID'), lambda: key)
    for phrase in phrases:
        for method in ('GetDynamics', 'GetTop'):
            wordstat_call(client, method, phrase)
    now = dt.datetime.now(dt.timezone.utc)
    print(f'расход этого месяца, руб.: {spend_guard.spent_rub(ledger, now):.3f} из 100')


KEYS_FOLDER = 'wordstat-clients'  # отдельно от ответов Echo AI: wordstat-export этот каталог не читает
KEYS_KEEP = dt.timedelta(days=45)  # дольше ответы клиентов на сервере не лежат, рабочая копия в закрытом репозитории
KEYS_MAX_SEEDS = 60  # на запуск: 60 запросов по 13 секунд это 13 минут и меньше часовой квоты
KEYS_PHRASES = '300'
KEYS_MAX_REJECTED = 3  # отказов подряд у одного клиента: дальше за него не платим
KEYS_MAX_INPUT = 200_000
KEYS_SLUG = re.compile(r'[a-z0-9][a-z0-9-]{0,63}')
KEYS_SEED = re.compile(r'(?=.{2,80}\Z)[а-яa-z0-9][а-яa-z0-9.+-]*(?: [а-яa-z0-9][а-яa-z0-9.+-]*)*')  # как SEED_RE в scripts/wordstat_keys.py


def forget_keys():
    """Удалить сохраненные ответы по фразам клиентов сразу, не дожидаясь 45 дней: заявка на удаление данных. Имени клиента в
    ответах нет, поэтому удаляются все; следующий замер того же месяца заплатит за свои фразы заново."""
    paths = list(state_dir(KEYS_FOLDER).iterdir())
    for path in paths:
        path.unlink()
    print(f'удалено сохраненных ответов: {len(paths)}')


def keys_request(raw):
    """Запрос с раннера (scripts/wordstat_keys.py request): проверяется заново, каждая фраза это деньги."""
    try:
        body = json.loads(raw)
        items = body['items']
        ok = body['schema'] == 1 and isinstance(items, list) and items and all(
            set(i) == {'slug', 'region', 'seeds'} and KEYS_SLUG.fullmatch(i['slug'])
            and re.fullmatch(r'\d{1,6}', i['region']) and isinstance(i['seeds'], list) and i['seeds']
            and all(KEYS_SEED.fullmatch(s) for s in i['seeds']) and len(set(i['seeds'])) == len(i['seeds'])
            for i in items) and len({i['slug'] for i in items}) == len(items)
    except (ValueError, KeyError, TypeError):
        ok = False
    if not ok:
        raise CheckError('Запрос ключей не по формату')
    if sum(len(i['seeds']) for i in items) > KEYS_MAX_SEEDS:
        raise CheckError(f'Фраз больше предела запуска ({KEYS_MAX_SEEDS})')
    return items


def keys_rows(rows):
    """[[фраза, число]] из ответа. Строка без числа это «нет данных», а не ноль: пропускается."""
    out = []
    for row in rows if isinstance(rows, list) else []:
        phrase, count = (row.get('phrase'), row.get('count')) if isinstance(row, dict) else (None, None)
        if isinstance(phrase, str) and re.fullmatch(r'\d{1,12}', str(count)):
            out.append([phrase, int(count)])
    return out


def client_keys():
    """Подбор ключей клиента (Issue #769): GetTop на каждую фразу, ответ JSON в stdout. Запускает wordstat-keys.yml, stdout
    уходит в файл раннера, а не в журнал. Оплаченный в этом месяце ответ берется из файла. При сбое Яндекса или пределе
    запуск останавливается без повтора: полученное сохранено, следующий запуск продолжит с места остановки. Отказ принять
    саму фразу (400) не сохраняется; после нескольких подряд за остальные фразы этого клиента не платим, они идут без чисел."""
    items = keys_request(sys.stdin.buffer.read(KEYS_MAX_INPUT))
    now = dt.datetime.now(dt.timezone.utc)
    for path in state_dir(KEYS_FOLDER).iterdir():
        if now.timestamp() - path.stat().st_mtime > KEYS_KEEP.total_seconds():
            path.unlink()
    paid_before = {(r['data']['request']['phrase'], r['data']['request']['regions'][0]): r
                   for r in saved_responses(KEYS_FOLDER)
                   if r['fetched_at'].startswith(f'{now:%Y-%m}') and r['data']['request'].get('numPhrases') == KEYS_PHRASES}
    key = secret('WORDSTAT_API_KEY')
    ledger = open_ledger(state_dir() / 'wordstat.sqlite')
    client = wordstat.WordstatClient(ledger, secret('WORDSTAT_FOLDER_ID'), lambda: key)
    counts = {'paid': 0, 'cached': 0, 'rejected': 0}
    done, stop, cut, accepted = [], None, False, False
    for item in items:
        answers, refused = [], 0
        for seed in item['seeds']:
            record = paid_before.get((seed, item['region']))
            if record:
                counts['cached'] += 1
                accepted = True
            elif refused >= KEYS_MAX_REJECTED:
                record = {'fetched_at': now.isoformat(), 'data': {'response': {}}}
            else:
                params = {'phrase': seed, 'regions': [item['region']], 'devices': ['DEVICE_ALL'], 'numPhrases': KEYS_PHRASES}
                time.sleep(PAUSE)
                try:
                    counts['paid'] += 1
                    response = client.call(item['slug'], 'GetTop', params)
                except spend_guard.BudgetExceeded as error:
                    counts['paid'] -= 1  # отказ до вызова
                    stop = str(error)
                    break
                except wordstat.WordstatError as error:
                    if error.status != 400:
                        stop = str(error)
                        break
                    counts['rejected'] += 1
                    refused += 1
                    response = None
                record = {'fetched_at': dt.datetime.now(dt.timezone.utc).isoformat(),
                          'data': {'request': params, 'response': response or {}}}
                if response is not None:
                    refused, accepted = 0, True
                    save(KEYS_FOLDER, 'GetTop', record['data'])
                    paid_before[(seed, item['region'])] = record
            response = record['data']['response']
            total = str(response.get('totalCount', ''))
            answers.append({'seed': seed, 'date': record['fetched_at'][:10],
                            'total': int(total) if re.fullmatch(r'\d{1,12}', total) else None,
                            'top': keys_rows(response.get('results')), 'similar': keys_rows(response.get('associations'))})
        if stop:
            break
        cut = cut or refused >= KEYS_MAX_REJECTED
        done.append({'slug': item['slug'], 'region': item['region'], 'answers': answers})
    counts['spent_kopecks'] = round(spend_guard.spent_rub(ledger, dt.datetime.now(dt.timezone.utc)) * 100)
    if counts['rejected'] and not accepted:
        # Не принято ничего: похоже на сбой настроек, а не фраз. Пустые снимки закрыли бы заказы всех клиентов.
        done, stop = [], stop or 'Яндекс не принял ни одной фразы, снимки не пишутся'
    if cut and not stop:
        stop = 'Яндекс отклонил несколько фраз подряд, у клиента замерены не все'
    print(json.dumps({'schema': 1, 'items': done, 'counts': counts, 'stop': stop}))


def fetch(url, headers, data=None):
    """Код ответа и разобранный JSON. Переадресации выключены, чтобы заголовок с ключом не ушел дальше."""
    request = urllib.request.Request(url, headers=headers, data=data)
    try:
        with urllib.request.build_opener(wordstat._NoRedirect).open(request, timeout=120) as reply:
            return reply.status, json.loads(reply.read(20_000_000))
    except urllib.error.HTTPError as error:
        with contextlib.closing(error):
            try:
                body = json.loads(error.read(100_000))
            except ValueError:
                body = {}
        return error.code, body if isinstance(body, dict) else {}
    except (OSError, ValueError):
        raise CheckError('Сервис недоступен или ответ не JSON') from None


def machine_codes(body):
    """Только машинные коды ошибки Google (вида API_KEY_IP_ADDRESS_BLOCKED), без текстов."""
    error = body.get('error') if isinstance(body.get('error'), dict) else {}
    found = [error.get('status')] + [d.get('reason') for d in error.get('details', []) if isinstance(d, dict)]
    return [c for c in found if isinstance(c, str) and re.fullmatch(r'[A-Z_]{3,60}', c)]


def psi():
    original = socket.getaddrinfo  # ключ ограничен IPv4 сервера, поэтому ходим только по IPv4
    socket.getaddrinfo = lambda host, port, family=0, *rest: original(host, port, socket.AF_INET, *rest)
    query = urllib.parse.urlencode({'url': SITE, 'strategy': 'mobile', 'category': 'performance'})
    code, body = fetch('https://pagespeedonline.googleapis.com/pagespeedonline/v5/runPagespeed?' + query,
                       {'X-Goog-Api-Key': secret('PSI_API_KEY')})
    if code != 200:
        raise CheckError(f'PageSpeed HTTP {code} {machine_codes(body)}')
    save('pagespeed', 'mobile', body)
    result = body.get('lighthouseResult', {})
    score = result.get('categories', {}).get('performance', {}).get('score')
    print(f'PageSpeed HTTP 200 | {SITE} mobile | performance: '
          f'{"нет данных" if score is None else round(score * 100)} | {result.get("fetchTime", "нет данных")}')


def token_request(code):
    basic = base64.b64encode(f'{secret("YANDEX_CLIENT_ID")}:{secret("YANDEX_CLIENT_SECRET")}'.encode()).decode()
    return fetch('https://oauth.yandex.ru/token', {'Authorization': 'Basic ' + basic},
                 urllib.parse.urlencode({'grant_type': 'authorization_code', 'code': code}).encode())


def yandex_app():
    """Пара ClientID и Secret: на заведомо неверный код Яндекс отвечает invalid_grant, если пара верна."""
    code, body = token_request('0000000')
    error = body.get('error')
    print(f'oauth.yandex.ru/token HTTP {code}, error={error if error in KNOWN_ERRORS else "другое"}')
    if error not in ('invalid_grant', 'bad_verification_code'):
        raise CheckError('Пара ClientID и Secret не подтверждена')
    print('ClientID и Secret приняты Яндексом (токен не выдавался)')


KNOWN_ERRORS = ('invalid_grant', 'bad_verification_code', 'invalid_client', 'invalid_request', 'unauthorized_client')


def yandex_live():
    """Одноразовый код из stdin: токен только в памяти, чтение счетчика и Вебмастера, затем токен забывается."""
    code = sys.stdin.read(100).strip()
    if not re.fullmatch(r'[A-Za-z0-9]{6,32}', code):
        raise CheckError('Нет кода подтверждения')
    status, body = token_request(code)
    token = body.get('access_token')
    if status != 200 or not token:
        raise CheckError(f'Токен не получен, HTTP {status}')
    print('токен получен, права:', body.get('scope', 'нет данных'))
    auth = {'Authorization': 'OAuth ' + token}
    status, data = fetch(f'https://api-metrika.yandex.net/management/v1/counter/{COUNTER}', auth)
    print(f'Метрика, счетчик {COUNTER}: HTTP {status}, сайт {data.get("counter", {}).get("site", "нет данных")}')
    failed = status != 200
    status, data = fetch(f'https://api-metrika.yandex.net/management/v1/counter/{COUNTER}/goals', auth)
    print(f'Метрика, цели: HTTP {status}, число {len(data["goals"]) if "goals" in data else "нет данных"}')
    failed = failed or status != 200
    status, data = fetch('https://api.webmaster.yandex.net/v4/user', auth)
    user = data.get('user_id')
    print(f'Вебмастер, пользователь: HTTP {status}')
    failed = failed or status != 200 or not user
    if user:
        status, data = fetch(f'https://api.webmaster.yandex.net/v4/user/{int(user)}/hosts', auth)
        # Печатается только наш сайт: остальные сайты аккаунта в журнал не попадают.
        ours = [h for h in data.get('hosts', []) if 'echo-ai.tech' in h.get('ascii_host_url', '')]
        print(f'Вебмастер, сайты: HTTP {status}, echo-ai.tech: '
              + (', '.join(f'подтвержден={h.get("verified")}' for h in ours) or 'не найден'))
        failed = failed or status != 200
    if failed:
        raise CheckError('Не все запросы прошли')


SERP_QUERY = 'продвижение сайта в нейросетях'  # нейтральная фраза проверки: без клиентов и их адресов
SERP_REGION = '225'  # Россия
SERP_CLIENT = 'echo-ai'
SERP_POLL = 60  # секунд между опросами операции
SERP_WAIT = 25 * 60  # сколько ждать результат в одном запуске; дальше serp-poll
SERP_KEEP = dt.timedelta(hours=12)  # столько Яндекс хранит результат операции


def serp_ledger(path=None):
    path = path or state_dir() / 'serp.sqlite'
    ledger = serp_guard.open_ledger(path)
    os.chmod(path, 0o600)
    return ledger


def check_serp_limit():
    """Ограничитель выдачи на этом сервере без сети. Сначала справка: что ответил бы ограничитель сейчас по копии
    настоящего журнала (без вызова). Затем каждый предел на временном журнале, добитом ровно до предела: отказ должен
    случиться до вызова и по нужной причине; контрольный запрос на пустом журнале проходит (вызов подделан)."""
    now = dt.datetime.now(dt.timezone.utc)
    with contextlib.closing(serp_ledger().conn) as conn:
        real = serp_guard.SqliteLedger(conn)
        month = real.since(serp_guard.month_start(now))
        used = serp_guard.usage(real, now)
    print(f'выдача Яндекса, запросов этого месяца по журналу: ночных {used["night"]}, ручных {used["manual"]}; '
          f'пределы: клиент {serp_guard.CLIENT_MONTH_CAP}, всего {serp_guard.TOTAL_MONTH_CAP}, '
          f'ручных {serp_guard.MANUAL_MONTH_CAP}; ночной сбор включен: {"да" if serp_guard.NIGHT_ENABLED else "нет"}')
    old = max(now - dt.timedelta(minutes=5), serp_guard.month_start(now))
    calls = []

    def fake(method, url, key, body):
        calls.append(method)
        return {'id': 'check0limit0' + str(len(calls))}

    def attempt(case, extra, kind, expect):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = serp_ledger(Path(tmp) / 'check.sqlite')
            with ledger.transaction():
                for client_id, row_kind, count in extra(ledger):
                    for _ in range(max(count, 0)):
                        ledger.add(old, client_id, row_kind)
            client = yandex_search.SearchClient(ledger, 'checkfolder', lambda: 'check', transport=fake,
                                                clock=lambda: now, authorize=lambda slug: slug == SERP_CLIENT)
            before = len(calls)
            try:
                client.submit(SERP_CLIENT, kind, 'проверка ограничителя', SERP_REGION)
            except serp_guard.BudgetExceeded as error:
                if expect is None or str(error) != expect or len(calls) != before:
                    raise CheckError(f'{case}: отказ не тот или был вызов ({error})')
                print(f'{case}: отказ до вызова ({error}), вызовов 0')
            else:
                if expect is not None:
                    raise CheckError(f'{case}: ограничитель пропустил запрос')
                print(f'{case}: запрос пропущен, вызов один (подделанный)')
            finally:
                ledger.conn.close()

    with tempfile.TemporaryDirectory() as tmp:
        with contextlib.closing(serp_ledger(Path(tmp) / 'now.sqlite').conn) as conn:
            copy = serp_guard.SqliteLedger(conn)
            with copy.transaction():
                for _, client_id, row_kind in month:
                    copy.add(old, client_id, row_kind)
                reason = serp_guard.check(copy, SERP_CLIENT, 'manual', now)
    print(f'сейчас ручной запрос {SERP_CLIENT}: {reason or "был бы пропущен"} (справка, вызова нет)')
    attempt('контроль на пустом журнале', lambda ledger: [], 'manual', None)
    attempt('предел клиента', lambda ledger: [(SERP_CLIENT, 'night', serp_guard.CLIENT_MONTH_CAP)], 'manual',
            'Исчерпан предел клиента на месяц')
    attempt('общий потолок', lambda ledger: [('other-client', 'night', serp_guard.TOTAL_MONTH_CAP)], 'manual',
            'Исчерпан общий потолок месяца')
    attempt('предел ручных', lambda ledger: [('other-client', 'manual', serp_guard.MANUAL_MONTH_CAP)], 'manual',
            'Исчерпан предел ручных запросов месяца')
    attempt('ночной сбор', lambda ledger: [], 'night', 'Ночной сбор выключен до ответа юриста (#976)')
    if len(calls) != 1:
        raise CheckError(f'Подделанных вызовов {len(calls)}, ожидался один')
    print('сетевых вызовов при отказах: 0')


def scope_probe(key, folder):
    """Ключ не должен открывать ничего, кроме Search API: чтение каталога в Resource Manager обязано получить отказ.
    Печатается только код ответа."""
    try:
        code, _ = fetch('https://resource-manager.api.cloud.yandex.net/resource-manager/v1/folders/'
                        + urllib.parse.quote(folder, safe=''), {'Authorization': 'Api-Key ' + key})
    except CheckError:
        print('проверка области ключа: Resource Manager не ответил, вывод не сделан')
        return
    if 200 <= code < 300:
        raise CheckError(f'Ключ читает каталог в Resource Manager (HTTP {code}): область шире нужной, платный запрос не отправлен')
    print(f'проверка области ключа: Resource Manager отказал, HTTP {code} (ожидаемо для ключа только Search API)')


def serp_report(client, ops):
    """Опрос операций; печатаются только состояние и счетчики, без адресов и заголовков чужих сайтов."""
    left = []
    for row_id, op in ops:
        try:
            result = client.fetch(op)
        except yandex_search.SearchError as error:
            print(f'операция {row_id}: опрос не удался ({error})')
            left.append((row_id, op))
            continue
        state = result['state']
        if state == 'pending':
            left.append((row_id, op))
            continue
        client.ledger.mark(row_id, {'done': 'done', 'failed': 'failed', 'expired': 'expired'}[state])
        if state != 'done':
            print(f'операция {row_id}: {state} {result.get("error_code", "")}'.rstrip())
            continue
        docs = result['docs']
        ours = yandex_search.position_of(result, 'echo-ai.tech')
        ours = {None: 'неизвестно', 'absent': 'нет в первых 20'}.get(ours, ours)
        print(f'операция {row_id}: готово | выдача {result["status"]} | документов {len(docs)} | с адресом '
              f'{sum(1 for d in docs if d["host"])} | с заголовком {sum(1 for d in docs if d["title"])} | '
              f'разных сайтов {len(yandex_search.best_positions(docs))} | echo-ai.tech: {ours}')
    return left


def serp_open_ops(ledger):
    now = dt.datetime.now(dt.timezone.utc)
    return [(row_id, op) for row_id, _, _, _, outcome, op in ledger.rows(now - SERP_KEEP) if outcome == 'accepted' and op]


def serp_client(ledger, *, authorize=None):
    key = secret('YANDEX_SEARCH_API_KEY')
    return yandex_search.SearchClient(ledger, secret('YANDEX_SEARCH_FOLDER_ID'), lambda: key, authorize=authorize), key


def serp_smoke():
    with contextlib.closing(serp_ledger().conn) as conn:
        _serp_smoke(serp_guard.SqliteLedger(conn))


def _serp_smoke(ledger):
    """Один ручной отложенный запрос нейтральной фразы, затем опрос до 25 минут. Подтвержденная цена только у ночного
    окна (00:00-07:59 МСК), поэтому запускать лучше ночью. Отказ без запроса, если за 12 часов есть ожидающая операция,
    строка с неясным исходом или строка без исхода (процесс оборвался между резервом и отправкой): сначала разбор.
    Неясный исход не повторяется. Сырая выдача не сохраняется (хранение ждет юриста, #976)."""
    # Внутренний служебный запрос: клиент и нейтральная фраза заданы здесь, входных данных клиента нет.
    client, key = serp_client(ledger, authorize=lambda slug: slug == SERP_CLIENT)
    scope_probe(key, client.folder_id)
    pending = serp_open_ops(ledger)
    if pending:
        raise CheckError(f'Уже есть ожидающие операции ({len(pending)}): сначала serp-poll, новый запрос не отправлен')
    unclear = [row for row in ledger.rows(dt.datetime.now(dt.timezone.utc) - SERP_KEEP) if row[4] in (None, 'unknown')]
    if unclear:
        raise CheckError(f'За 12 часов есть запросы с неясным исходом ({len(unclear)}): повтор только после разбора, '
                         'новый запрос не отправлен')
    try:
        client.submit(SERP_CLIENT, 'manual', SERP_QUERY, SERP_REGION)
    except yandex_search.SearchUnknown:
        raise CheckError('Исход отправки неясен: запрос учтен как оплаченный, повтор вручную только после разбора') from None
    except yandex_search.SearchAccessDenied:
        raise CheckError('Запрос отклонен до обращения к выдаче') from None
    except yandex_search.SearchError as error:
        raise CheckError(f'Запрос отклонен ({error}); учтен как оплаченный') from None
    print('запрос принят (отложенный, ручной), номер операции записан в журнал; ждем до 25 минут')
    ops = serp_open_ops(ledger)
    deadline = time.monotonic() + SERP_WAIT
    while ops and time.monotonic() < deadline:
        time.sleep(SERP_POLL)
        ops = serp_report(client, ops)
    if ops:
        print('результат еще не готов: операция у Яндекса до 12 часов, забрать позже действием serp-poll')


def serp_poll():
    with contextlib.closing(serp_ledger().conn) as conn:
        ledger = serp_guard.SqliteLedger(conn)
        client, _ = serp_client(ledger)
        ops = serp_open_ops(ledger)
        print(f'ожидающих операций за 12 часов: {len(ops)}')
        left = serp_report(client, ops)
        if left:
            print(f'еще не готовы: {len(left)}')


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    commands = {
        'limit': check_limit,
        'seed-ledger': seed_ledger,
        'wordstat-export': export,
        'wordstat-smoke': lambda: run_wordstat(['SEO для малого бизнеса']),
        'wordstat-pilot': pilot,
        'wordstat-batch2': batch2,
        'wordstat-keys': client_keys,
        'wordstat-forget': forget_keys,
        'psi': psi,
        'yandex-app': yandex_app,
        'yandex-live': yandex_live,
        'serp-limit': check_serp_limit,
        'serp-smoke': serp_smoke,
        'serp-poll': serp_poll,
    }
    if len(argv) != 1 or argv[0] not in commands:
        print('Команды: ' + ', '.join(commands), file=sys.stderr)
        return 2
    try:
        commands[argv[0]]()
    except (CheckError, wordstat.WordstatError, spend_guard.BudgetExceeded, serp_guard.BudgetExceeded,
            yandex_search.SearchError, set_secret.SecretError, OSError) as error:
        print('ОШИБКА:', type(error).__name__ if isinstance(error, OSError) else error, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
