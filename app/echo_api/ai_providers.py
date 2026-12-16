"""Слой провайдеров замеров нейросетей (Issue #661, docs/AI-VISIBILITY.md, 3.2; docs/AI-PROBE-PROVIDERS.md).

Один интерфейс `Provider`, каждая система подключается адаптером. Здесь только интерфейс, реестр и поддельный адаптер
для тестов (`FakeProvider`): настоящих адаптеров и сетевых вызовов нет, они появятся в #662 после решения о ключах и
проверки цен. Адаптер `live` до запроса отказывает (`LiveDisabled`), выключенный выключатель (`off`) тоже.

Ответ внешней системы недоверенный: `normalize` приводит его к безопасному виду (нулевой знак, длина полей по
колонкам, числа в допустимых пределах) до записи в базу, иначе DataError откатил бы транзакцию замера.

Две ошибки адаптера различаются по смыслу для денег (docs/AI-VISIBILITY.md, 3.3):
- `NotSent`: соединение с системой не установлено, запрос не уходил; резерв снимается;
- любая другая ошибка, в том числе `SentNoAnswer` (таймаут чтения, обрыв после начала записи запроса): запрос мог
  дойти, система могла его посчитать; попытка считается потраченной по оценке `quote`.
"""
import re
from dataclasses import dataclass, field
from typing import Protocol

from echo_api import ai_probe_store as st

SYSTEM_RE = re.compile(r"[a-z][a-z0-9_]{0,31}")
CODE_RE = re.compile(r"[a-z][a-z0-9_]{0,31}")
INT_MAX = 2_000_000_000  # предел Integer в колонках токенов и сумм
SMALL_MAX = 32_000  # предел SmallInteger (число поисковых вызовов)
KINDS = ("search", "model")


class ProviderError(Exception):
    """Ошибка адаптера. code (латиницей, до 32 знаков) попадает в журнал и в `error` ответа; текста нет."""

    code = "provider_error"


class NotSent(ProviderError):
    """Соединение не установлено: запрос не отправлялся, деньги не потрачены."""

    code = "not_sent"


class SentNoAnswer(ProviderError):
    """Запрос отправлен (или его запись началась), ответа нет: система могла его посчитать."""

    code = "sent_no_answer"


class LiveDisabled(Exception):
    """Платный режим `live` выключен: настоящих адаптеров и решения о запуске нет, запрос не делается."""


def error_code(exc: BaseException) -> str:
    """Короткий код ошибки для журнала и `error` ответа: только из `code` адаптера и только латиницей, иначе
    `error` (текст исключения может содержать адрес, ключ или фрагмент ответа)."""
    code = getattr(exc, "code", None)
    return code if isinstance(code, str) and CODE_RE.fullmatch(code) else "error"


@dataclass(frozen=True)
class Question:
    """Вопрос замера. В `general` нет названия и домена клиента (проверяет панель); регион и язык панели."""

    key: str
    text: str
    kind: str  # general | branded
    locale: str | None = None
    region: str | None = None


@dataclass
class Answer:
    """Ответ адаптера. cost_kop: фактическая сумма в копейках, если система ее сообщает; None: сумму не сообщили,
    расход считается по оценке `quote` с пометкой. complete=False: ответ оборван."""

    text: str | None
    citations: list = field(default_factory=list)
    model: str | None = None
    model_version: str | None = None
    region_applied: str | None = None  # None: система не сообщает
    tokens_in: int | None = None
    tokens_out: int | None = None
    search_calls: int | None = None
    cost_kop: int | None = None
    complete: bool = True


class Provider(Protocol):
    """Адаптер системы. `system`: имя латиницей; `kind`: `search` (ответ с поиском по интернету и источниками) или
    `model` (знания модели); `route`: маршрут доступа (напрямую, шлюз); `live`: настоящий платный адаптер."""

    system: str
    kind: str
    route: str
    live: bool

    def quote(self, question: Question) -> int:
        """Оценка цены запроса в копейках до запроса."""

    def ask(self, question: Question) -> Answer:
        """Запрос к системе. NotSent: соединения не было; любая другая ошибка: запрос мог уйти."""


def _count(value, high: int) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= high else None


@dataclass
class Normalized:
    """Ответ после `normalize`: поля безопасны для записи в базу."""

    text: str
    citations: list
    complete: bool
    model: str | None
    model_version: str | None
    region_applied: str | None
    tokens_in: int | None
    tokens_out: int | None
    search_calls: int | None
    cost_kop: int | None


def normalize(answer) -> Normalized:
    """Привести ответ внешней системы к безопасному виду. Не Answer или нечисловые значения: «нет данных» (None),
    а не ошибка записи; текст и источники чистит `ai_probe_store` (нулевой знак, длина, число источников)."""
    if not isinstance(answer, Answer):
        answer = Answer(text=None)
    return Normalized(
        text=st.clean_text(answer.text), citations=st.clean_citations(answer.citations),
        complete=answer.complete is not False, model=st.clean_label(answer.model),
        model_version=st.clean_label(answer.model_version), region_applied=st.clean_label(answer.region_applied),
        tokens_in=_count(answer.tokens_in, INT_MAX), tokens_out=_count(answer.tokens_out, INT_MAX),
        search_calls=_count(answer.search_calls, SMALL_MAX), cost_kop=_count(answer.cost_kop, INT_MAX))


def quote_kop(provider: Provider, question: Question) -> int:
    """Оценка цены запроса: целое неотрицательное число копеек; сбой адаптера или странное значение это ошибка
    адаптера (запрос не делается, деньги не резервируются)."""
    try:
        value = provider.quote(question)
    except Exception as exc:  # noqa: BLE001 - оценка не должна ронять службу; тип ошибки в журнал
        raise ProviderError("quote_failed") from exc
    if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= INT_MAX:
        raise ProviderError("bad_quote")
    return value


class Registry:
    """Реестр адаптеров по паре (система, вид). Набор систем клиента задается позже в админке из включенных
    адаптеров (#662); пока реестр пуст, и службе замеров нечего делать."""

    def __init__(self):
        self._items: dict[tuple[str, str], Provider] = {}

    def register(self, provider: Provider) -> None:
        if (not SYSTEM_RE.fullmatch(str(provider.system)) or provider.kind not in KINDS or not provider.route
                or len(provider.route) > st.NAME_MAX):
            raise ValueError("адаптер: имя системы латиницей, вид search или model, маршрут")
        self._items[(provider.system, provider.kind)] = provider

    def get(self, system: str, kind: str) -> Provider | None:
        return self._items.get((system, kind))

    def all(self, live: bool | None = None) -> list[Provider]:
        items = sorted(self._items.items())
        return [p for _, p in items if live is None or bool(p.live) is live]

    def clear(self) -> None:
        self._items.clear()


REGISTRY = Registry()


class FakeProvider:
    """Поддельный адаптер для тестов: настоящих запросов нет. script: список исходов по порядку вызовов `ask`
    (Answer, исключение, которое будет поднято, или функция Question -> Answer); пустой список: ответ без упоминаний.
    Запоминает только ключи вопросов (`calls`), без текстов."""

    live = False

    def __init__(self, system: str = "fake", kind: str = "search", route: str = "fake", price_kop: int = 100,
                 script=None, report_cost: bool = True):
        self.system, self.kind, self.route = system, kind, route
        self.price_kop, self.report_cost = price_kop, report_cost
        self.script = list(script or [])
        self.calls: list[str] = []

    def quote(self, question: Question) -> int:
        return self.price_kop

    def ask(self, question: Question) -> Answer:
        self.calls.append(question.key)
        step = self.script.pop(0) if self.script else None
        if isinstance(step, BaseException):
            raise step
        if callable(step):
            step = step(question)
        if step is None:
            step = Answer(text="Ответ про диваны без названий. Нужен хороший сервис.", model="fake-1",
                          model_version="fake-1.0")
        if self.report_cost and step.cost_kop is None:
            step.cost_kop = self.price_kop
        return step
