"""Платные адаптеры замера нейросетей (Issue #662, docs/AI-PROBE-PROVIDERS.md, раздел 9). Сами ничего не запускают:
замер идет только при режиме `live` на сервере, включенном суперадмином флаге и ненулевых лимитах
(`ai_probe_limits`), запуск описан в `ai_probe_runner`.

Три маршрута, цены на 18.12.2026 (исследование в #662):
- `alice` (search): Yandex Search API, ответ с источниками, 5,08 руб. за вызов;
- `perplexity` (search): Sonar через RouterAI, 108 руб. за миллион токенов и 0,544 руб. за поисковый вызов;
- `gigachat` (model): GigaChat через Cloud.ru, поиска нет, ответ только по знаниям модели.

Ключи берутся из «Ключей ИИ» (`platform_secret`, решение 48) по имени хоста. Адрес запроса задан здесь, а не в строке
ключа: сохраненный ключ уходит только на свой хост. Ключ, тексты вопросов и ответов в журнал и в ошибки не попадают.

Деньги. `NotSent` только пока соединение не установлено. `Retryable`: система ответила 429 или 5xx. 401 и 403 это
`AccessRefused`: остальные вопросы получат тот же отказ, замер прекращается. Остальное, в том числе таймаут, не
повторяется. Цена `quote` это оценка сверху; сумму из ответа принимаем, только если она не меньше нашего расчета по
токенам, иначе ошибка в единицах занизила бы расход и лимит не сработал бы вовремя."""
import http.client
import json
import logging
import math
import ssl
import time
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import ai_keys, crypto
from echo_api.ai_providers import (
    AccessRefused,
    Answer,
    NotSent,
    ProviderError,
    Question,
    Registry,
    Retryable,
    SentNoAnswer,
)
from echo_api.models import PlatformSecret, now

log = logging.getLogger("echo_api.ai_probe")
CONNECT_TIMEOUT = 10
READ_TIMEOUT = 90  # ответ с поиском обычно 15-30 с; действует на каждое ожидание данных
TOTAL_TIMEOUT = 120  # от отправки до конца тела: сервис может отдавать его по кускам сколько угодно долго
MAX_BODY = 2 * 1024 * 1024
MAX_TOKENS = 1500  # предел длины ответа
RETRY_AFTER_MAX = 30  # дольше внутри замера не ждем


@dataclass(frozen=True)
class Spec:
    """Система в списке выбора. quote_kop: оценка сверху одного вопроса. key_url, key_model: ввод в «Ключах ИИ»."""

    system: str
    kind: str
    title: str
    host: str
    path: str
    key_url: str
    key_model: str
    quote_kop: int


ALICE = Spec("alice", "search", "Алиса AI", "searchapi.api.cloud.yandex.net", "/v2/gen/search",
             "https://searchapi.api.cloud.yandex.net/v2", "идентификатор каталога Yandex Cloud", 508)
# 20 000 токенов на входе (найденные страницы), 1500 на выходе и три поиска: 2,32 + 1,63 руб.
PERPLEXITY = Spec("perplexity", "search", "Perplexity", "routerai.ru", "/api/v1/chat/completions",
                  "https://routerai.ru/api/v1", "perplexity/sonar", 396)
# 500 токенов на входе и 1500 на выходе по 73,03 и 176,39 руб. за миллион
GIGACHAT = Spec("gigachat", "model", "ГигаЧат", "foundation-models.api.cloud.ru", "/v1/chat/completions",
                "https://foundation-models.api.cloud.ru/v1", "GigaChat/GigaChat-3-Pro", 31)
CATALOG = {s.system: s for s in (ALICE, PERPLEXITY, GIGACHAT)}


# --- запрос -------------------------------------------------------------------------------------------------------

def _retry_after(value) -> float:
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return 0.0
    return min(max(seconds, 0.0), RETRY_AFTER_MAX) if not math.isnan(seconds) else 0.0


def _read(resp, sock, deadline: float, clock, most: int) -> bytes:
    """Тело ответа не длиннее most + 1 и не позже срока. Вышло время: TimeoutError, запрос уже отправлен."""
    parts, size = [], 0
    while size <= most and not resp.isclosed():  # тело прочитано целиком: сокет уже закрыт, срок ему не ставим
        left = deadline - clock()
        if left <= 0:
            raise TimeoutError
        sock.settimeout(min(READ_TIMEOUT, left))
        part = resp.read1(min(65_536, most + 1 - size))
        if not part:
            break
        parts.append(part)
        size += len(part)
    return b"".join(parts)


def post_json(host: str, path: str, headers: dict, body: dict, *, connection=http.client.HTTPSConnection,
              sleep=time.sleep, clock=time.monotonic, max_body: int = MAX_BODY):
    """POST на постоянный адрес, без перенаправлений. Возвращает разобранный JSON или список объектов из потока."""
    payload = json.dumps(body, ensure_ascii=False).encode()
    conn = connection(host, 443, timeout=CONNECT_TIMEOUT, context=ssl.create_default_context())
    try:
        try:
            conn.connect()
        except (OSError, http.client.HTTPException):
            raise NotSent() from None
        try:
            sock = conn.sock  # после ответа с Connection: close соединение свой сокет забывает
            sock.settimeout(READ_TIMEOUT)
            deadline = clock() + TOTAL_TIMEOUT
            conn.request("POST", path, body=payload, headers={**headers, "Content-Type": "application/json",
                                                              "Accept": "application/json"})
            resp = conn.getresponse()
            status, raw, wait = resp.status, _read(resp, sock, deadline, clock, max_body), resp.getheader("Retry-After")
        except (OSError, http.client.HTTPException):
            raise SentNoAnswer() from None
    finally:
        conn.close()
    if status in (401, 403):
        raise AccessRefused("http_%d" % status)
    if status == 429 or status >= 500:
        sleep(_retry_after(wait))
        refused = Retryable()
        refused.status = status
        raise refused
    if status != 200 or len(raw) > max_body:
        raise _bad("http_%d" % status if status != 200 else "too_long")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise _bad("bad_response") from None
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        pass
    try:  # потоковый метод может отдать по объекту на строку
        return [json.loads(line) for line in text.splitlines() if line.strip()]
    except (ValueError, RecursionError):
        raise _bad("bad_response") from None


def _bad(code: str) -> ProviderError:
    exc = ProviderError(code)
    exc.code = code
    return exc


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _list(value) -> list:
    return value if isinstance(value, list) else []


def _int(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


# --- адаптеры -----------------------------------------------------------------------------------------------------

class _Live:
    """Общее: ключ, ограничение частоты (не чаще запроса в `gap` секунд), сверка модели."""

    live = True
    gap = 0.0

    def __init__(self, spec: Spec, key: str | None, post=post_json, clock=time.monotonic, sleep=time.sleep):
        self.spec, self.system, self.kind, self.route = spec, spec.system, spec.kind, spec.host[:32]
        self._key, self._post, self._clock, self._sleep = key, post, clock, sleep
        self._last: float | None = None

    def quote(self, question: Question) -> int:
        return self.spec.quote_kop

    def check_model(self) -> bool | None:
        """Ключа нет: исключение, замер ждет, как при недоступном списке моделей."""
        if self._key is None:
            raise _bad("no_key")
        return self._listed()

    def _listed(self) -> bool | None:
        return None

    def ask(self, question: Question) -> Answer:
        if self._key is None:
            raise NotSent()
        if self._last is not None and self.gap:
            self._sleep(max(0.0, self.gap - (self._clock() - self._last)))
        try:
            return self._ask(question)
        finally:
            self._last = self._clock()

    def _ask(self, question: Question) -> Answer:
        raise NotImplementedError


class Alice(_Live):
    """Yandex Search API, `GenSearchService.Search` (yandex-cloud/cloudapi, searchapi/v2). Города в запросе нет,
    регион только в тексте вопроса. Источником считаем то, что сервис отметил как использованное."""

    gap = 1.1  # предел сервиса: один запрос в секунду

    def __init__(self, key: str | None, folder: str = "", **kw):
        super().__init__(ALICE, key if folder else None, **kw)
        self._folder = folder

    def _ask(self, question: Question) -> Answer:
        data = self._post(ALICE.host, ALICE.path, {"Authorization": "Api-Key " + str(self._key)}, {
            "messages": [{"content": question.text, "role": "ROLE_USER"}], "folderId": self._folder,
            "searchType": "SEARCH_TYPE_RU"})
        parts = [_dict(p) for p in (data if isinstance(data, list) else [data])]
        last = parts[-1] if parts else {}
        body = _dict(last.get("result")) or last
        message = _dict(body.get("message"))
        text = message.get("content")
        if body.get("isAnswerRejected") is True or not isinstance(text, str) or not text.strip():
            return Answer(text=None, search_calls=1)  # отказ отвечать это нет данных, а не «не упомянули»
        used = [s.get("url") for s in map(_dict, _list(body.get("sources"))) if s.get("used") is True]
        return Answer(text=text, citations=used, model="Yandex Search API", search_calls=1)


class _Chat(_Live):
    """OpenAI-совместимый шлюз: модель и адрес постоянные, другую модель сервис подставить не должен."""

    in_kop = out_kop = search_kop = 0.0  # копеек за токен и за поиск

    def _listed(self) -> bool | None:
        found = ai_keys.fetch_models(self.spec.key_url, str(self._key))
        if found.models_count is None:
            raise _bad("models_unavailable")
        return self.spec.key_model in found.models

    def _ask(self, question: Question) -> Answer:
        data = _dict(self._post(self.spec.host, self.spec.path, {"Authorization": "Bearer " + str(self._key)}, {
            "model": self.spec.key_model, "messages": [{"role": "user", "content": question.text}],
            "max_tokens": MAX_TOKENS, "stream": False}))
        choice = _dict((_list(data.get("choices")) or [None])[0])
        message, usage = _dict(choice.get("message")), _dict(data.get("usage"))
        text = message.get("content")
        links = _links(data, message)
        tokens_in, tokens_out = _int(usage.get("prompt_tokens")), _int(usage.get("completion_tokens"))
        complete = choice.get("finish_reason") == "stop" and (self.kind == "model" or bool(links))
        return Answer(text=text if isinstance(text, str) else None, citations=links, complete=complete,
                      model=self.spec.key_model, model_version=data.get("model"), tokens_in=tokens_in,
                      tokens_out=tokens_out, search_calls=1 if self.kind == "search" else 0,
                      cost_kop=self._cost(usage.get("cost"), tokens_in, tokens_out))

    def _cost(self, reported, tokens_in: int | None, tokens_out: int | None) -> int | None:
        """Сумма из ответа (рубли), но не меньше расчета по токенам. Известно только одно из двух: берем его, если
        оно больше оценки `quote`, иначе None, расход по оценке."""
        known: list[float] = []
        if tokens_in is not None and tokens_out is not None:
            known.append(tokens_in * self.in_kop + tokens_out * self.out_kop + self.search_kop)
        if isinstance(reported, (int, float)) and not isinstance(reported, bool) and math.isfinite(reported) \
                and reported >= 0:
            known.append(reported * 100)
        best = max(known, default=0)
        return math.ceil(best) if len(known) == 2 or best > self.spec.quote_kop else None


def _links(data: dict, message: dict) -> list:
    """Источники: `annotations[].url_citation.url`, иначе `search_results[].url`, иначе `citations`."""
    notes = [_dict(_dict(a).get("url_citation")).get("url") for a in _list(message.get("annotations"))]
    found = [_dict(s).get("url") for s in _list(data.get("search_results"))]
    for urls in (notes, found, _list(data.get("citations"))):
        good = list(dict.fromkeys(u for u in urls if isinstance(u, str) and u))
        if good:
            return good
    return []


class Perplexity(_Chat):
    in_kop = out_kop = 0.0108
    search_kop = 54.4

    def __init__(self, key: str | None, **kw):
        super().__init__(PERPLEXITY, key, **kw)


class GigaChat(_Chat):
    in_kop, out_kop = 0.0073, 0.01764

    def __init__(self, key: str | None, **kw):
        super().__init__(GIGACHAT, key, **kw)


# --- ключи --------------------------------------------------------------------------------------------------------

def key_row(db: Session, spec: Spec) -> PlatformSecret | None:
    """Ключ системы: самый свежий ключ шлюза с нашим адресом. Для Алисы нужен и каталог (поле «Модель»)."""
    rows = db.scalars(select(PlatformSecret).where(
        PlatformSecret.kind == ai_keys.KIND, PlatformSecret.base_url == spec.key_url)
        .order_by(PlatformSecret.updated_at.desc(), PlatformSecret.id)).all()
    return next((r for r in rows if spec is not ALICE or r.model), None)


def key_state(db: Session, spec: Spec) -> str:
    """`ok`: ключ введен; `failed`: последняя проверка или сам замер его отвергли; `missing`: ключа нет."""
    row = key_row(db, spec)
    if row is None:
        return "missing"
    return "failed" if row.status == "failed" else "ok"


def _open_key(row: PlatformSecret) -> str | None:
    try:
        return ai_keys.open_key(row)
    except crypto.CryptoError:
        log.error("ai_probe: ключ %s не расшифрован", row.base_url)
        return None


def reject_key(db: Session, system: str, used: str | None) -> None:
    """Нейросеть не приняла ключ: отмечаем его негодным, как это делает «Проверить» в «Ключах ИИ». Новых запросов с
    ним нет, пока ключ не заменят или не проверят заново. used: ключ, с которым ходили; если его за время замера уже
    заменили, новый не трогаем. Изменение до COMMIT вызывающего."""
    spec = CATALOG.get(system)
    row = key_row(db, spec) if spec else None
    if row is not None and _open_key(row) == used:
        row.status, row.check_error, row.checked_at = "failed", "unauthorized", now()
        db.flush()


def registry(db: Session, systems) -> Registry:
    """Адаптеры выбранных систем. Ключа нет, он отвергнут или не расшифрован: адаптер без ключа, его замеры ждут."""
    out = Registry()
    for name in systems:
        spec = CATALOG.get(name)
        if spec is None:
            continue
        row, key = key_row(db, spec), None
        if row is not None and row.check_error != "unauthorized":
            key = _open_key(row)
        if spec is ALICE:
            out.register(Alice(key, row.model if row else ""))
        else:
            out.register(Perplexity(key) if spec is PERPLEXITY else GigaChat(key))
    return out
