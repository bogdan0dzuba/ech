"""Интерфейс адаптера площадки и исходы вызова. Адаптер ничего не знает о базе и таблице publication.

Публикатор (Issue #95) держит состояние и вызывает адаптер так:
- `publish()` один раз на попытку; исключение определяет следующее состояние строки publication:
  NotSent -> pending (attempts + 1, не более 3), Rejected -> failed, Unknown -> unknown;
- `reconcile()` только из unknown, перед любым повтором и не раньше чем через RECONCILE_MIN_DELAY (10 минут) после начала
  последней попытки (адаптер отказывает сам: ReconcileTooEarly). Повторять `publish()` из unknown без сверки нельзя.
Адаптер сам повторов не делает и состояние не хранит.
"""
import hashlib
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
TARGET_MAX = 255  # длина publication.target (models.py)


def fit_target(raw: str) -> str:
    """Площадка в виде, который помещается в publication.target. Длинная не обрезается (обрезка склеила бы две разные
    площадки с одним началом, а сравнение с целой строкой адаптера всегда давало бы «сменили»): вместо нее
    sha256 от всей строки, `sha256:<64 hex>`. Публикатор сравнивает и пишет только такое значение."""
    if len(raw) <= TARGET_MAX:
        return raw
    return "sha256:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


class PublishError(RuntimeError):
    """База ошибок площадки. Текст без паролей, адресов клиента, тел ответов и содержимого статьи."""


class NotSent(PublishError):
    """Запрос точно не принят площадкой: соединение не установлено или ответ 429. Допустим автоповтор (не более 3)."""

    def __init__(self, message, retry_after=None):
        super().__init__(message)
        self.retry_after = retry_after  # секунд, если площадка назвала


class NotSentFree(NotSent):
    """Не ушло и не по вине статьи (учетка занята другим вызовом): повтор позже, попытка строки НЕ тратится."""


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
    revision: str = ""  # канал «репозиторий сайта»: blob SHA нашего файла статьи (решение 131), иначе пусто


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


# ---------- единый контракт канала для публикатора (Issue #95, решение 47) ----------
# Все площадки (WordPress, Тильда, блог на поддомене, Telegram и следующие) подключаются к публикатору одной прослойкой
# ChannelAdapter. Состояние (строка publication, попытки, пауза, предел, оповещения) держит только публикатор; адаптер
# состояние не хранит, сам не повторяет, строк не создает, условий публикации не проверяет и не оповещает.

CHANNEL_RE = re.compile(r"^(site|tg|max|vk|ok|dzen)$")


@dataclass(frozen=True)
class Outgoing:
    """То, что уходит на площадку в одной попытке. Публикатор собирает его из согласованной версии под блокировкой
    клиента; адаптер текст не меняет и не обрезает (вне пределов площадки: Rejected без вызова)."""
    key: str             # echo-<client_id>-<article_id> для сайта, echo-<client_id>-<article_id>-<канал> для каналов
    channel: str         # site, tg, max, vk, ok, dzen
    slug: str
    title: str
    body: str            # site: HTML статьи; канал: текст варианта с уже подставленной ссылкой на статью
    published_on: str    # ГГГГ-ММ-ДД (Тильде нужна дата записи)
    article_url: str = ""  # канал: адрес статьи на сайте без меток
    content_sha256: str = ""  # sha256 согласованного текста body (hex); Тильда сверяет его с sha256(html) перед входом в браузер
    description: str = ""  # описание статьи (meta_description): канал «репозиторий сайта» пишет его во frontmatter
    repo_round: int = 0  # раунд PR канала «репозиторий сайта» (решение 131): растет только по решению человека

    def __post_init__(self):
        if not KEY_RE.match(self.key) or not CHANNEL_RE.match(self.channel):
            raise ValueError("неверный ключ или канал")


class ChannelAdapter(Protocol):
    platform: str        # wordpress, tilda, blog, telegram
    channel: str         # какой канал обслуживает
    auto_reconcile: bool  # True: итог сверки меняет состояние сам; False: unknown решает человек (кнопки «вышло»/«не вышло»)

    def target(self) -> str:
        """Куда пишет адаптер: платформа и стабильный идентификатор места (WordPress `wordpress:хост/подкаталог`,
        Тильда `tilda:проект`, id канала). Пишется в строку при попытке; другая площадка у той же строки означает,
        что подключение сменили: публикатор не публикует (failed или unknown с needs_human, решает человек).
        Идентичность не обрезается: слишком длинное значение публикатор заменяет на sha256 (fit_target)."""

    def ready(self) -> str:
        """Пустая строка: можно брать строки. Иначе причина (флаг остановки Тильды): строки клиента не берутся."""

    def publish(self, item: Outgoing) -> Published:
        """Один вызов площадки не дольше 2 минут. NotSent -> pending, Rejected -> failed, Unknown -> unknown."""

    def reconcile(self, item: Outgoing, *, attempt_started_at, now) -> Reconciled:
        """Только из unknown и не раньше RECONCILE_MIN_DELAY после начала попытки. ReconcileError оставляет unknown."""

    def close(self) -> None: ...
