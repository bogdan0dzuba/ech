"""Разовое сравнение: ответы Alice AI LLM с поиском против дорогого gen/search на тех же вопросах (docs/CONTENT-REPO.md, раздел 6в).
Только стандартная библиотека. Запускает работа sales-data.yml (что собрать: compare): на stdin {order, key}, в stdout результат.

Контракт (документация Yandex AI Studio, Responses API и инструмент Web Search; живьем не сверен): POST
https://ai.api.cloud.yandex.net/v1/responses, модель gpt://<каталог>/<имя>, инструмент web_search, max_tool_calls.
Цены с НДС из https://aistudio.yandex.ru/ru/docs/ai-studio/pricing (через поиск, 25.12.2026): поиск 91,5 коп. за вызов, токены ниже.
Найденный текст считается «токенами инструментов»: это все некешированные токены истории в момент передачи результата.

Деньги. Владелец согласовал до 60 руб. один раз. CAP считается за все время по файлу хода; он и есть журнал расхода, его
не удаляют. До вызова в файл пишется резерв: самая высокая цена вопроса при полном окне модели. После ответа резерв
заменяет цена по числу токенов из ответа. Предел верен, пока сервис соблюдает max_tool_calls и окно модели: проверить это
можно только после ответа, и первый вопрос дороже резерва останавливает сравнение насовсем. Неясный исход держит весь резерв и не повторяется.
"""
import contextlib
import http.client
import json
import math
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from seo import integrations_check as ic, sales_data  # noqa: E402
from seo.yandex_search import CONTROL, _NoRedirect, host_of  # noqa: E402

URL = 'https://ai.api.cloud.yandex.net/v1/responses'
ORDER = '2026-12-24-1'  # на его вопросы дорогие ответы уже оплачены
CAP = 6000  # коп. за все время, согласие владельца 25.12.2026
SEARCH = 91.5  # коп. за один вызов поиска
MAX_SEARCHES = 1
MAX_OUTPUT = 2000
PAUSE = 20  # выдача 24.12.2026 отвечала 429 при паузе 2 с, а отказ держит резерв
SERVICE = 500  # служебные токены запроса сверх нашего текста, с запасом: по цене входа
# имя: коп. за 1000 токенов на вход, токенов инструментов, на выход; окно модели
MODELS = {'aliceai-llm-flash': (10, 2.5, 20, 65_536), 'aliceai-llm': (50, 13, 120, 131_072)}
FLASH, FULL = MODELS
MAX_REPLY = 2_000_000
MAX_TEXT = 8000
UNPAID = (401, 403)  # отказ авторизации: до модели запрос не дошел
KEY_RE = re.compile(r'[A-Za-z0-9_-]{20,200}')
FOLDER_RE = re.compile(r'[A-Za-z0-9]{1,50}')
OVER = 'Вопрос обошелся дороже резерва'
PROMPT = ('Ответь на вопрос пользователя по результатам поиска в интернете. Сначала обязательно выполни поиск. '
          'Если спрашивают, где купить или кого выбрать, назови конкретные компании и чем они подходят. '
          'Пиши только то, что есть в найденных страницах, ничего не додумывай. После каждого факта поставь ссылку на страницу, '
          'откуда он взят. Отвечай по-русски, кратко, списком.')


class Refused(RuntimeError):
    def __init__(self, code, body):
        super().__init__('Нейросеть Алисы: HTTP %d' % code)
        self.code, self.body = code, body


def price(model, question, tokens_in, tokens_out, searches):
    """Коп., вверх до целой. Свой текст идет по цене входа (не больше токена на знак), остальное это токены инструментов."""
    rate_in, rate_tool, rate_out, _ = MODELS[model]
    own = min(tokens_in, len(PROMPT) + len(question) + SERVICE)
    return math.ceil(searches * SEARCH + (own * rate_in + (tokens_in - own) * rate_tool + tokens_out * rate_out) / 1000)


def worst(model, question):
    own = len(PROMPT) + len(question) + SERVICE
    return price(model, question, own + MODELS[model][3], MAX_OUTPUT, MAX_SEARCHES)


def _http(body, key):
    request = urllib.request.Request(URL, data=json.dumps(body).encode(), method='POST',
                                     headers={'Authorization': 'Api-Key ' + key, 'Content-Type': 'application/json'})
    try:
        with urllib.request.build_opener(_NoRedirect).open(request, timeout=180) as reply:
            raw = reply.read(MAX_REPLY + 1)
    except urllib.error.HTTPError as error:
        with contextlib.closing(error):
            try:
                text = error.read(2000).decode('utf-8', 'replace')
            except (OSError, http.client.HTTPException):
                text = ''
            raise Refused(error.code, CONTROL.sub('', text)) from None
    except (OSError, http.client.HTTPException):
        raise ic.CheckError('Нейросеть Алисы: нет ответа') from None
    if len(raw) > MAX_REPLY:
        raise ic.CheckError('Нейросеть Алисы: ответ слишком большой')
    return raw.decode('utf-8', 'replace')


def _count(value):
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 10 ** 8


def parse(raw):
    """Текст, сайты-источники, число поисков и токенов. ValueError, если текста или числа токенов нет."""
    reply = json.loads(raw)
    items = reply.get('output') if isinstance(reply, dict) else None
    usage = reply.get('usage') if isinstance(reply, dict) else None
    if not isinstance(items, list) or not isinstance(usage, dict) or not all(_count(usage.get(k)) for k in ('input_tokens', 'output_tokens')):
        raise ValueError('вид ответа')
    text, hosts, searches = [], [], 0
    for item in items:
        if not isinstance(item, dict):
            raise ValueError('вид ответа')
        searches += item.get('type') == 'web_search_call'
        for part in (item.get('content') or []) if item.get('type') == 'message' else []:
            text.append(part['text'] if isinstance(part, dict) and isinstance(part.get('text'), str) else '')
            notes = part.get('annotations') if isinstance(part, dict) else None
            urls = [n['url'] for n in notes or [] if isinstance(n, dict) and isinstance(n.get('url'), str)]
            hosts += [host_of(u) for u in urls + re.findall(r'https?://[^\s)\]>",;]+', text[-1])]
    clean = CONTROL.sub('', '\n'.join(text)).encode('utf-8', 'replace').decode().strip()
    if not clean:
        raise ValueError('нет текста')
    return {'text': clean[:MAX_TEXT], 'sources': [h for h in dict.fromkeys(hosts) if h and h.isprintable()], 'searches': searches,
            'tokens': [usage['input_tokens'], usage['output_tokens']], 'status': str(reply.get('status'))[:20]}


class Progress(sales_data.Store):
    """Ход сравнения и журнал расхода в одном файле. Запись: {'state', 'cost', ...}; sent держит полный резерв."""

    def __init__(self):
        self.path = ic.state_dir() / 'gen-compare.json'
        self.data = {'ask': {}}
        if self.path.exists():
            try:
                self.data = json.loads(self.path.read_text(encoding='utf-8'))
                if not all(_count(n) for n in [e['cost'] for e in self.data['ask'].values()] + [self.data.get('refused', 0)]):
                    raise ValueError
            except (ValueError, KeyError, TypeError, AttributeError):
                raise ic.CheckError('Файл сравнения поврежден, платных запросов не было') from None

    def spent(self):
        return sum(e['cost'] for e in self.data['ask'].values()) + self.data.get('refused', 0)

    def refuse(self, name, cost):
        """Сервис отклонил запрос: спросить можно снова, но резерв остается в расходе, пока счет не сверен."""
        self.data['refused'] = self.data.get('refused', 0) + cost
        self.put('ask', name)


def settle(progress, name, model, question):
    """Разбор сохраненного ответа: цена по токенам вместо резерва. Причина остановки или None."""
    entry = progress.data['ask'][name]
    try:
        answer = parse(entry['raw'])
    except (ValueError, KeyError, TypeError, AttributeError):
        return 'Ответ нейросети не разобран'
    cost = price(model, question, *answer['tokens'], max(answer['searches'], 1))
    progress.put('ask', name, state='done', cost=cost, raw=entry['raw'], over=cost > worst(model, question), **answer)
    return None


def over(progress):
    """Расчету цены верить нельзя, предел тоже под вопросом: сравнение остановлено насовсем."""
    return any(e.get('over') for e in progress.data['ask'].values())


def compare(questions, folder, key, progress, transport=_http):
    """Причина остановки или None. Первый сбой останавливает запуск: контракт живьем не сверен. Старый неразобранный ответ
    следующий запуск не держит: деньги за него уже учтены."""
    held = old = None
    # Первый вопрос дешевой модели проверяет контракт. Дальше основная: ее большой резерв к концу предела не поместился бы.
    for model, asked in ((FLASH, questions[:1]), (FULL, questions), (FLASH, questions[1:])):
        for question in asked:
            name = model + ' ' + question
            entry = progress.data['ask'].get(name)
            if entry and 'raw' in entry and entry['state'] != 'done':
                old = settle(progress, name, model, question) or old
            if over(progress):
                return OVER
            if entry:
                continue
            reserve = worst(model, question)
            if progress.spent() + reserve > CAP:
                held = 'Предел 60 руб.: часть вопросов не задана'
                continue
            time.sleep(PAUSE)
            progress.put('ask', name, state='sent', cost=reserve)
            body = {'model': f'gpt://{folder}/{model}', 'instructions': PROMPT, 'input': question, 'temperature': 0.3,
                    'max_output_tokens': MAX_OUTPUT, 'max_tool_calls': MAX_SEARCHES, 'store': False, 'tools': [{'type': 'web_search'}]}
            try:
                raw = transport(body, key)
            except Refused as error:
                progress.data['error'] = error.body.replace(key, '***')
                if 400 <= error.code < 500:
                    progress.refuse(name, 0 if error.code in UNPAID else reserve)
                else:
                    progress.put('ask', name, **progress.data['ask'][name])
                return str(error)
            progress.data.pop('error', None)
            progress.put('ask', name, state='unparsed', cost=reserve, raw=raw)
            if reason := settle(progress, name, model, question):
                return reason
    return OVER if over(progress) else held or old


def run(raw):
    try:
        given = json.loads(raw)
        order, key = sales_data.read_order(json.dumps(given['order'])), given['key']
        ok = order['order'] == ORDER and set(given) == {'order', 'key'} and KEY_RE.fullmatch(key)
    except (ValueError, KeyError, TypeError):
        ok = False
    if not ok:
        raise ic.CheckError('Запрос на сравнение не по формату')
    with sales_data.alone():
        folder = ic.secret('YANDEX_SEARCH_FOLDER_ID')
        if not FOLDER_RE.fullmatch(folder):
            raise ic.CheckError('Не настроен каталог')
        progress = Progress()
        try:
            stop = compare(order['questions'], folder, key, progress)
        except ic.CheckError as error:
            stop = str(error)
        rows = [dict({k: v for k, v in progress.data['ask'].get(f'{m} {q}', {'state': 'missing'}).items() if k != 'raw'}, key=q, model=m)
                for q in order['questions'] for m in MODELS]
        return {'schema': 1, 'order': ORDER, 'stop': [stop] if stop else [], 'compare': rows, 'spent': progress.spent(),
                'error': progress.data.get('error', '')}


def main():
    try:
        print(json.dumps(run(sys.stdin.buffer.read(sales_data.MAX_INPUT)), ensure_ascii=False))
    except Exception as error:
        print('ОШИБКА:', sales_data.reason_of(error), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
