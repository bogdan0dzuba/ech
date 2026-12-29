"""Платный запрос текста или картинки к нейросети (RouterAI): цена из каталога, запрос, сумма (Issue #1131).

Ключ берется из «Ключей ИИ» (решение 48) по адресу шлюза и уходит только на этот адрес. Цену называет сам шлюз
(`GET /models`): до запроса считаем его наибольшую стоимость. Каталог молчит, модели нет или она дороже потолка:
Unavailable. Тексты и ключ в журнал и ошибки не попадают. Лимиты считает вызывающий (publishing/rewrite.py).
"""
import base64
import binascii
import json
import logging
import math
import re
import threading
import time
from dataclasses import dataclass
from functools import partial

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import ai_keys, crypto
from echo_api import site_probe as sp
from echo_api.ai_probe_live import _dict, _int, _list, post_json
from echo_api.ai_providers import AccessRefused, NotSent, ProviderError
from echo_api.models import PlatformSecret, now

log = logging.getLogger("echo_api.ai_gateway")
BASE_URL = "https://routerai.ru/api/v1"
HOST, PATH = "routerai.ru", "/api/v1/chat/completions"
MODELS = ("anthropic/claude-sonnet-5.6", "anthropic/claude-sonnet-5.5")  # берем первую, которая есть в каталоге
MAX_IN, MAX_OUT = 300.0, 1500.0  # потолок цены, рублей за миллион токенов: дороже запрос не идет
# картинки (publishing/pictures.py). Каталог называет цену токена картинки отдельно: без нее не рисуем
PICTURE_MODELS = ("google/gemini-3.1-flash-lite-image", "google/gemini-2.5-flash-image",
                  "google/gemini-3.1-flash-image")
MAX_PICTURE = 6000.0  # рублей за миллион токенов картинки: 2000 токенов это до 12 рублей
PICTURE_TOKENS = 2000
PICTURE_BODY = 12 * 1024 * 1024  # ответ с картинкой в base64
CHARS_PER_TOKEN = 1.5  # с запасом: у русского текста на токен приходится больше знаков
CATALOG_TTL = 3600
CATALOG_LIMIT = 8 * 1024 * 1024


class Unavailable(Exception):
    """Запроса не было и не будет: нет ключа, каталога, модели или цена выше потолка. Расхода нет."""


class Failed(Exception):
    """Ответа нет. cost: сколько копеек считать потраченным (0, если запрос точно не ушел)."""

    def __init__(self, code: str, cost: int):
        super().__init__(code)
        self.code, self.cost = code, cost


@dataclass(frozen=True)
class Price:
    """Модель и цена токена в рублях."""
    model: str
    tokens_in: float
    tokens_out: float

    def quote(self, chars: int, max_tokens: int) -> int:
        """Наибольшая стоимость запроса, копеек."""
        return math.ceil((chars / CHARS_PER_TOKEN * self.tokens_in + max_tokens * self.tokens_out) * 100)


@dataclass(frozen=True)
class Reply:
    text: str
    cost: int  # копеек


def key_row(db: Session) -> PlatformSecret | None:
    return db.scalars(select(PlatformSecret).where(
        PlatformSecret.kind == ai_keys.KIND, PlatformSecret.base_url == BASE_URL)
        .order_by(PlatformSecret.updated_at.desc(), PlatformSecret.id).limit(1)).first()


def has_key(db: Session) -> bool:
    row = key_row(db)
    return row is not None and row.check_error != "unauthorized"


def open_key(db: Session) -> str:
    row = key_row(db)
    if row is None or row.check_error == "unauthorized":
        raise Unavailable("no_key")
    try:
        return ai_keys.open_key(row)
    except crypto.CryptoError:
        raise Unavailable("no_key") from None


def reject_key(db: Session, used: str) -> None:
    """Шлюз не принял ключ: новых запросов с ним нет, пока его не заменят или не проверят заново."""
    row = key_row(db)
    try:
        if row is not None and ai_keys.open_key(row) == used:
            row.status, row.check_error, row.checked_at = "failed", "unauthorized", now()
            db.flush()
    except crypto.CryptoError:
        return


_lock = threading.Lock()
_catalog: tuple[float, dict] | None = None


def price(key: str, *, fetcher=None, clock=time.monotonic) -> Price:
    """Цена модели для текста из каталога шлюза, не старше часа."""
    return _choose(_prices(key, fetcher, clock), MODELS, "completion", MAX_OUT)


def picture_price(key: str, *, fetcher=None, clock=time.monotonic) -> Price:
    """Цена модели для картинки: tokens_out это токен картинки, он дороже токена текста."""
    return _choose(_prices(key, fetcher, clock), PICTURE_MODELS, "image_output", MAX_PICTURE)


def _prices(key: str, fetcher, clock) -> dict:
    global _catalog
    with _lock:
        if _catalog is not None and clock() - _catalog[0] < CATALOG_TTL:
            return _catalog[1]
    found = _fetch_prices(key, fetcher or sp.Fetcher(own_hosts=frozenset()))
    with _lock:
        _catalog = (clock(), found)
    return found


def forget_price() -> None:
    global _catalog
    with _lock:
        _catalog = None


def _fetch_prices(key: str, fetcher) -> dict:
    try:
        got = fetcher.get(BASE_URL + "/models", CATALOG_LIMIT, follow=False, request_headers={
            "Authorization": "Bearer " + key, "Accept": "application/json"})
        data = json.loads(got.body.decode("utf-8")) if got.status == 200 and not got.truncated else None
    except (sp.ProbeError, UnicodeDecodeError, ValueError, RecursionError):
        data = None
    rows = {row.get("id"): _dict(row.get("pricing")) for row in map(_dict, _list(_dict(data).get("data")))}
    found = {model: rows[model] for model in (*MODELS, *PICTURE_MODELS) if model in rows}
    if not rows:
        raise Unavailable("no_catalog")
    return found


def _choose(rows: dict, models: tuple[str, ...], out: str, most: float) -> Price:
    for model in models:
        if model in rows:
            cost_in, cost_out = _rub(rows[model].get("prompt")), _rub(rows[model].get(out))
            # каталог сменил единицу цены или модель подорожала: в обоих случаях решает человек
            if not (0 < cost_in * 1e6 <= MAX_IN and 0 < cost_out * 1e6 <= most):
                raise Unavailable("price")
            return Price(model, cost_in, cost_out)
    raise Unavailable("no_model")


def _rub(value) -> float:
    try:
        number = float(value) if not isinstance(value, bool) else 0.0
    except (TypeError, ValueError):
        return 0.0
    return number if math.isfinite(number) else 0.0


def chat(key: str, at: Price, messages: list[dict], max_tokens: int, post=post_json) -> Reply:
    """Один запрос. Ответа нет, но запрос мог уйти: считаем потраченной наибольшую стоимость."""
    choice, cost = _ask(key, at, messages, max_tokens, {}, post)
    text = _dict(choice.get("message")).get("content")
    if not isinstance(text, str) or not text.strip() or choice.get("finish_reason") != "stop":
        raise Failed("bad_answer", cost)
    return Reply(text, cost)


def picture(key: str, at: Price, prompt: str, post=post_json) -> tuple[bytes, int]:
    """Одна картинка: (байты как пришли, копеек). Проверяет и перекодирует ее вызывающий."""
    choice, cost = _ask(key, at, [{"role": "user", "content": prompt}], PICTURE_TOKENS, {
        "modalities": ["image", "text"], "image_config": {"aspect_ratio": "16:9", "image_size": "1K"}},
        partial(post, max_body=PICTURE_BODY))
    images = _list(_dict(choice.get("message")).get("images"))
    url = _dict(_dict((images or [None])[0]).get("image_url")).get("url")
    if not isinstance(url, str) or not re.match(r"data:image/(?:png|jpeg|webp);base64,", url):
        raise Failed("bad_answer", cost)
    try:
        return base64.b64decode(url.partition(",")[2], validate=True), cost
    except (binascii.Error, ValueError):
        raise Failed("bad_answer", cost) from None


def _ask(key: str, at: Price, messages: list[dict], max_tokens: int, extra: dict, post) -> tuple[dict, int]:
    most = at.quote(sum(len(m["content"]) for m in messages), max_tokens)
    try:
        data = _dict(post(HOST, PATH, {"Authorization": "Bearer " + key}, {
            "model": at.model, "messages": messages, "max_tokens": max_tokens, "stream": False, **extra},
            sleep=lambda seconds: None))
    except NotSent:
        raise Failed("not_sent", 0) from None
    except AccessRefused as e:
        # 403 шлюз дает и на содержание одного запроса: из-за него ключ у всех не выключаем
        raise Failed("refused" if str(e) == "http_403" else "access", 0) from None
    except ProviderError as e:
        # шлюз отклонил запрос до модели (400, 402 «нет денег», 404, 413, 422): расхода нет
        if getattr(e, "status", None) == 429:  # очередь шлюза, до модели запрос не дошел
            raise Failed("queue", 0) from None
        if re.fullmatch(r"http_4\d\d", e.code):
            log.warning("шлюз отклонил запрос: %s", e.code)
            raise Failed("refused", 0) from None
        raise Failed("no_answer", most) from None
    choice, usage = _dict((_list(data.get("choices")) or [None])[0]), _dict(data.get("usage"))
    return choice, _cost(usage, at, most)


def _cost(usage: dict, at: Price, most: int) -> int:
    """Больше из двух: сумма шлюза (рубли) и расчет по токенам. Нет токенов: наибольшая стоимость."""
    tokens_in, tokens_out = _int(usage.get("prompt_tokens")), _int(usage.get("completion_tokens"))
    if tokens_in is None or tokens_out is None:
        return most
    said = usage.get("cost")
    said = float(said) if isinstance(said, (int, float)) and not isinstance(said, bool) and math.isfinite(said) else 0.0
    return min(math.ceil(max(tokens_in * at.tokens_in + tokens_out * at.tokens_out, said) * 100), 2_000_000)
