"""Интерфейс адаптера площадки и исходы вызова. Адаптер ничего не знает о базе и таблице publication.

Публикатор (Issue #95) держит состояние и вызывает адаптер так:
- `publish()` один раз на попытку; исключение определяет следующее состояние строки publication:
  NotSent -> pending (attempts + 1, не более 3), Rejected -> failed, Unknown -> unknown;
- `reconcile()` только из unknown, перед любым повтором и не раньше чем через RECONCILE_MIN_DELAY (10 минут) после начала
  последней попытки (адаптер отказывает сам: ReconcileTooEarly). Повторять `publish()` из unknown без сверки нельзя.
Адаптер сам повторов не делает и состояние не хранит.
"""
import re
from dataclasses import dataclass
from typing import Protocol

# ключ идемпотентности echo-<client_id>-<article_id>: только безопасные символы (он попадает в HTML-комментарий)
KEY_RE = re.compile(r"^echo-[A-Za-z0-9_-]{1,100}$")
SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
MAX_SLUG = 150
# сверка из unknown не раньше чем через 10 минут после НАЧАЛА последней попытки: после обрыва PHP на сайте клиента
# может еще дописывать пост (max_execution_time, таймаут nginx/fastcgi), и немедленная сверка дала бы ложное «нет»
RECONCILE_MIN_DELAY = 600


class PublishError(RuntimeError):
    """База ошибок площадки. Текст без паролей, адресов клиента, тел ответов и содержимого статьи."""


class NotSent(PublishError):
    """Запрос точно не принят площадкой: соединение не установлено или ответ 429. Допустим автоповтор (не более 3)."""

    def __init__(self, message, retry_after=None):
        super().__init__(message)
        self.retry_after = retry_after  # секунд, если площадка назвала


class Rejected(PublishError):
    """Площадка явно отказала (4xx, доступы, адрес): поста нет, состояние failed, повтор только вручную."""


class Unknown(PublishError):
    """Пост мог выйти (таймаут, обрыв, 5xx, неразобранный ответ): состояние unknown, только сверка."""


class ReconcileError(PublishError):
    """Сверка не удалась (нет доступа, сеть, странный ответ). Состояние остается unknown: «ничего не найдено» отсюда не делать."""


class ReconcileTooEarly(ReconcileError):
    """Сверка вызвана раньше RECONCILE_MIN_DELAY после начала попытки: подождать и повторить. Состояние остается unknown."""


@dataclass(frozen=True)
class ArticlePayload:
    key: str          # echo-<client_id>-<article_id>, не меняется между попытками
    slug: str         # уникален в клиенте
    title: str
    html: str         # готовый HTML тела, одинаковый для читателя и робота
    excerpt: str = ""

    def __post_init__(self):
        if not KEY_RE.match(self.key):
            raise ValueError("ключ идемпотентности: ожидается echo-<client_id>-<article_id>")
        if not SLUG_RE.match(self.slug) or len(self.slug) > MAX_SLUG:
            raise ValueError("slug: латиница в нижнем регистре, цифры и дефисы")
        if not self.title.strip() or not self.html.strip():
            raise ValueError("заголовок и текст обязательны")


@dataclass(frozen=True)
class Published:
    external_id: str
    url: str
    remote_status: str  # статус поста на площадке (publish, future, trash, ...)


@dataclass(frozen=True)
class Reconciled:
    """found: пост с нашим ключом есть (записать id, вызов не повторять); not_found: нигде нет, повтор разрешен;
    ambiguous: есть посты со slug `<slug>` или `<slug>-N` без нашего ключа, или два поста с ключом: решает человек."""
    outcome: str
    post: Published | None = None
    detail: str = ""


FOUND, NOT_FOUND, AMBIGUOUS = "found", "not_found", "ambiguous"


class SiteAdapter(Protocol):
    def publish(self, article: ArticlePayload) -> Published: ...

    def reconcile(self, key: str, slug: str, *, attempt_started_at, now=None) -> Reconciled: ...
