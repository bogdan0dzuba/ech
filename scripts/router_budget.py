"""Контроль бюджета и повторов RouterAI для одного запуска."""
import json
import re
import time
import http.client
import urllib.error
from dataclasses import dataclass
from generate_articles import (Router as BaseRouter, GenError, PaidBodyError,
                               REQUESTS_PER_ARTICLE, find_price, usage_of)
from decimal import Decimal, InvalidOperation


# Разрешенные поля запроса. Остальные (n, models, tools, max_completion_tokens, plugins, stream и новые поля роутера)
# меняют цену мимо резерва, поэтому отклоняются до захвата, а не перечисляются запретом.
PAYLOAD_KEYS = frozenset(("model", "messages", "max_tokens", "temperature", "reasoning"))
# Рассуждение модели входит в max_tokens и оплачивается как ответ. Разрешено только сократить его.
LOW_REASONING = {"effort": "low"}
ROLES = ("system", "user", "assistant")
# Автор Gemini Flash, независимый редактор Claude Haiku. Конкретную версию и цену согласует владелец (author.json).
MODELS = re.compile(r"(?:google/gemini-[0-9]+(?:[.][0-9]+)*-flash|anthropic/claude-haiku-[0-9]+(?:[.][0-9]+)*)")


class BudgetError(ValueError):
    """План не допускает платный запрос."""


def same_model(answered, approved):
    """Роутер вправе вернуть согласованную модель без имени поставщика или с номером сборки (-001, -20261110). Другое
    имя или суффикс (-pro, -lite, -thinking) это другая модель и цена."""
    if not isinstance(answered, str):
        return False
    vendor, _, name = approved.partition("/")
    head, slash, tail = answered.rpartition("/")
    return (not slash or head == vendor) and re.fullmatch(re.escape(name) + r"(?:-[0-9]{3,8})?", tail) is not None


def amount(value, name):
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise BudgetError(f"некорректное значение {name}") from None
    if not result.is_finite() or result <= 0:
        raise BudgetError(f"{name} должно быть положительным конечным числом")
    return result


class Budget:
    """Резервирует полную стоимость каждой попытки без возврата резерва."""
    def __init__(self, *, model, approved_model, input_price, output_price, unit,
                 input_limit, output_limit, request_limit, approved_budget):
        if not isinstance(model, str) or not MODELS.fullmatch(model) or model != approved_model:
            raise BudgetError("нужен явно согласованный id модели")
        if unit not in ("per_token", "per_1m"):
            raise BudgetError("нужна явная единица цены")
        for name, value in (("входной лимит", input_limit), ("выходной лимит", output_limit),
                            ("лимит запросов", request_limit)):
            if type(value) is not int or value < 1:
                raise BudgetError(f"некорректный {name}")
        self.model = model
        self.input_limit = input_limit
        self.output_limit = output_limit
        self.request_limit = request_limit
        self.limit = amount(approved_budget, "бюджета")
        scale = Decimal(1 if unit == "per_token" else 1000000)
        self.prices = (amount(input_price, "входной цены") / scale, amount(output_price, "выходной цены") / scale)
        self.cost = (input_limit * amount(input_price, "входной цены")
                     + output_limit * amount(output_price, "выходной цены")) / scale
        self.reserved = Decimal(0)
        self.requests = 0
        self.topics = set()

    def check_plan(self, topics, attempts):
        if len(topics) != len(set(topics)):
            raise BudgetError("повтор темы в плане")
        if type(attempts) is not int or attempts < 1:
            raise BudgetError("некорректный лимит попыток")
        count = len(topics) * attempts
        if count > self.request_limit or self.cost * count > self.limit:
            raise BudgetError("план с повторами превышает лимит запросов или бюджет")
        return self.cost * count

    def begin_topic(self, topic):
        if topic in self.topics:
            raise BudgetError("тема уже запускалась")
        self.topics.add(topic)

    def check_payload(self, payload):
        """Запрос стоит не больше self.cost: только известные поля, один текстовый ответ в согласованных пределах."""
        if not isinstance(payload, dict) or set(payload) - PAYLOAD_KEYS:
            raise BudgetError("в запросе есть поля вне разрешенного списка")
        if payload.get("model") != self.model:
            raise BudgetError("модель отличается от согласованной")
        if type(payload.get("max_tokens")) is not int or payload["max_tokens"] != self.output_limit:
            raise BudgetError("лимит ответа отличается от согласованного")
        temperature = payload.get("temperature", 0)
        if type(temperature) not in (int, float) or not 0 <= temperature <= 2:
            raise BudgetError("некорректная temperature")
        if payload.get("reasoning", LOW_REASONING) != LOW_REASONING:
            raise BudgetError("рассуждение модели можно только сократить")
        messages = payload.get("messages")
        # Только текст: ссылка на картинку или файл коротка в байтах, но дорога в токенах.
        if type(messages) is not list or not messages or any(
                type(m) is not dict or set(m) != {"role", "content"} or m["role"] not in ROLES
                or not isinstance(m["content"], str) for m in messages):
            raise BudgetError("сообщения должны быть списком из роли и текста")
        # Размер в байтах дает консервативную оценку текста. Запас учитывает оформление сообщений.
        size = len(json.dumps(messages, ensure_ascii=False).encode("utf-8")) + 256
        if size > self.input_limit:
            raise BudgetError("сообщения превышают согласованный входной лимит")

    def reserve(self, payload):
        self.check_payload(payload)
        if self.requests >= self.request_limit or self.reserved + self.cost > self.limit:
            raise BudgetError("исчерпан лимит запросов или бюджет")
        self.requests += 1
        self.reserved += self.cost

    def verify_catalog(self, entries, unit):
        matches = [m for m in entries if m.get("id") == self.model]
        if len(matches) != 1 or unit not in ("per_token", "per_1m"):
            raise BudgetError("нет однозначной модели или единицы цены")
        price = find_price(matches[0])
        scale = Decimal(1 if unit == "per_token" else 1000000)
        actual = tuple(amount(price[k], "цены каталога") / scale for k in ("in", "out"))
        if actual != self.prices:
            raise BudgetError("цена каталога отличается от согласованной")


@dataclass
class GuardedRouter(BaseRouter):
    budget: Budget | None = None

    def chat(self, payload: dict, topic: str) -> dict:
        if self.budget is None:
            raise GenError("платный запрос без согласованного бюджета запрещен")
        try:
            self.budget.begin_topic(topic)
        except BudgetError as e:
            raise GenError(str(e)) from None
        send = self.transport or self._http
        for attempt in range(REQUESTS_PER_ARTICLE):
            if self.requests >= self.max_requests:
                raise GenError(f"потолок запросов {self.max_requests} за запуск исчерпан")
            self._timeout()  # срок проверяется до вызова: начатый вызов оплачивается
            try:
                self.budget.reserve(payload)
            except BudgetError as e:
                raise GenError(str(e)) from None
            self.requests += 1
            t0 = time.time()
            try:
                resp = send("POST", "/chat/completions", payload)
                self._log(payload, topic, "ok", resp, t0)
                usage = usage_of(resp)
                if (not usage or usage["prompt_tokens"] > self.budget.input_limit
                        or usage["completion_tokens"] > self.budget.output_limit
                        or not same_model(resp.get("model", self.budget.model), self.budget.model)):
                    raise GenError("требуется сверка стоимости и модели")
                self.attempts[-1]["cost_rub"] = str(
                    usage["prompt_tokens"] * self.budget.prices[0]
                    + usage["completion_tokens"] * self.budget.prices[1])
                return resp
            except urllib.error.HTTPError as e:
                self._log(payload, topic, f"http_{e.code}", None, t0)
                if e.code == 429 and attempt + 1 < REQUESTS_PER_ARTICLE:
                    (self.sleep or time.sleep)(5)
                    continue
                raise GenError(f"HTTP {e.code} от роутера") from None
            except (ValueError, PaidBodyError, http.client.IncompleteRead):  # ответ 200 пришел, но не JSON или тело оборвано (IncompleteRead): он оплачен, повтор оплатил бы второй (З3)
                self._log(payload, topic, "bad_json", None, t0)
                raise GenError("ответ роутера не JSON") from None
            except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as e:
                self._log(payload, topic, type(e).__name__, None, t0)
                # Исход сетевого вызова неизвестен. Повтор может привести к двойной оплате.
                raise GenError(f"исход вызова роутера неизвестен: {type(e).__name__}") from None
        raise GenError("вызов роутера не удался")
