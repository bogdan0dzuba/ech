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
from dataclasses import dataclass, field
from typing import Protocol

# ключ идемпотентности echo-<client_id>-<article_id>: только безопасные символы (он попадает в HTML-комментарий)
KEY_RE = re.compile(r"^echo-[A-Za-z0-9_-]{1,100}$")
SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
MAX_SLUG = 150
# сверка из unknown не раньше чем через 10 минут после НАЧАЛА последней попытки: после обрыва PHP на сайте клиента
# может еще дописывать пост (max_execution_time, таймаут nginx/fastcgi), и немедленная сверка дала бы ложное «нет»
RECONCILE_MIN_DELAY = 600
TARGET_MAX = 255  # длина publication.target (models.py)
# назначения, у которых `awaiting` значит «ждем, когда откроется страница», а не слияния PR: запись в потоке Тильды
# (Issue #807) и статья, переданная в блог на поддомене (Issue #620)
PAGE_WAIT_PREFIXES = ("tilda:", "blog:")


def waits_page(target: str | None) -> bool:
    """`awaiting` строки с этим назначением ждет страницу (Тильда, блог на поддомене), а не слияния у владельца сайта."""
    return (target or "").startswith(PAGE_WAIT_PREFIXES)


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


class UnknownNeedsHuman(Unknown):
    """Запись создана, но читаем обратно она отличается от отправленной (статус, обложка, картинки). Сверка по метке нашла бы
    запись и поставила «вышла», хотя расхождение осталось: публикатор ставит unknown сразу с needs_human, решает человек
    (решение 823). external_id и url записи, если площадка их вернула, остаются в строке."""

    def __init__(self, message, external_id="", url=""):
        super().__init__(message)
        self.external_id = external_id
        self.url = url


class ReconcileError(PublishError):
    """Сверка не удалась (нет доступа, сеть, странный ответ). Состояние остается unknown: «ничего не найдено» отсюда не делать."""


class ReconcileTooEarly(ReconcileError):
    """Сверка вызвана раньше RECONCILE_MIN_DELAY после начала попытки: подождать и повторить. Состояние остается unknown."""


@dataclass(frozen=True)
class Image:
    """Картинка версии статьи для площадки (Issue #806, docs/ARTICLE-MEDIA.md). Файл проверен при импорте; байты не
    перекодируются: sha256 это хеш того, что лежит в main и что уйдет на площадку. role: inline (в тексте, `echo-media:<имя>`
    в html) или cover (обложка записи)."""
    name: str
    role: str
    mime: str
    width: int
    height: int
    sha256: str
    alt: str
    data: bytes = field(repr=False)


@dataclass(frozen=True)
class ArticlePayload:
    key: str          # echo-<client_id>-<article_id>, не меняется между попытками
    slug: str         # уникален в клиенте
    title: str
    html: str         # готовый HTML тела, одинаковый для читателя и робота
    excerpt: str = ""
    images: tuple = ()   # Image: картинки текста и обложка; в html ссылки `echo-media:<имя>`, адрес подставляет адаптер
    markdown: str = ""   # текст статьи после front matter (каналы, где тело уходит в markdown)
    section_id: int | None = None  # раздел (рубрика) сайта на WordPress; None: рубрика по умолчанию сайта
    call: str = ""  # подписи сайта и Дзена (page_call.py); feed: канал в Дзене есть, подпись сайта в него попасть не должна
    feed_call: str = ""
    feed: bool = False
    offer: bool = False  # страница под отрасль или услугу: в ленту Дзена не идет (page_call.off_feed)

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
    call_dropped: bool = False  # статья вышла без подписи клиента: плагин на сайте не умеет скрыть ее от Дзена


@dataclass(frozen=True)
class Reconciled:
    """found: пост с нашим ключом есть (записать id, вызов не повторять); not_found: нигде нет, повтор разрешен;
    ambiguous: есть посты со slug `<slug>` или `<slug>-N` без нашего ключа, или два поста с ключом: решает человек."""
    outcome: str
    post: Published | None = None
    detail: str = ""


FOUND, NOT_FOUND, AMBIGUOUS = "found", "not_found", "ambiguous"


# ---------- единый контракт канала для публикатора (Issue #95, решение 47) ----------
# Все площадки (WordPress, Тильда, блог на поддомене, Telegram и следующие) подключаются к публикатору одной прослойкой
# ChannelAdapter. Состояние (строка publication, попытки, пауза, предел, оповещения) держит только публикатор; адаптер
# состояние не хранит, сам не повторяет, строк не создает, условий публикации не проверяет и не оповещает.

CHANNEL_RE = re.compile(r"^(site|tg|max|vk|ok|dzen|threads)$")


@dataclass(frozen=True)
class Outgoing:
    """То, что уходит на площадку в одной попытке. Публикатор собирает его из согласованной версии под блокировкой
    клиента; адаптер текст не меняет и не обрезает (вне пределов площадки: Rejected без вызова)."""
    key: str             # echo-<client_id>-<article_id> для сайта, echo-<client_id>-<article_id>-<канал> для каналов
    channel: str         # site, tg, max, vk, ok, dzen, threads
    slug: str
    title: str
    body: str            # site: HTML статьи; канал: текст варианта с уже подставленной ссылкой на статью
    published_on: str    # ГГГГ-ММ-ДД (Тильде нужна дата записи)
    article_url: str = ""  # канал: адрес статьи на сайте без меток
    content_sha256: str = ""  # sha256 согласованного текста body (hex); Тильда сверяет его с sha256(html) перед входом в браузер
    description: str = ""  # описание статьи (meta_description): «репозиторий сайта» пишет его во frontmatter, WordPress в краткое описание
    repo_round: int = 0  # раунд PR канала «репозиторий сайта» (решение 131): растет только по решению человека
    images: tuple = ()   # Image: картинки версии (site или обложка для tg); адаптер без `supports_media` их не получает, публикатор не вызывает
    cover: str = ""      # канал: обложка поста «предмет: слова», картинку рисует адаптер (covers.py); важнее обложки статьи
    markdown: str = ""   # текст статьи после front matter, как в файле (только канал site)
    segment: str = ""    # отрасль покупателя: страница под отрасль, у площадки для нее может быть свой раздел (только site)
    service: bool = False  # страница услуги (service_topics.py); как и страница под отрасль, в ленту Дзена не идет (только site)
    # markdown в базе не дает согласованный html (изменен мимо импорта): канал, которому нужен markdown, отказывает
    # (markdown_hash_mismatch), остальные идут по html, он сверен отдельно (html_hash_mismatch)
    markdown_mismatch: bool = False
    # подписи клиента, только site (page_call.py): в body их нет, их добавляет площадка. feed: у клиента есть канал в Дзене
    call: str = ""
    feed_call: str = ""
    feed: bool = False

    def __post_init__(self):
        if not KEY_RE.match(self.key) or not CHANNEL_RE.match(self.channel):
            raise ValueError("неверный ключ или канал")


class ChannelAdapter(Protocol):
    platform: str        # wordpress, tilda, blog, telegram
    channel: str         # какой канал обслуживает
    auto_reconcile: bool  # True: итог сверки меняет состояние сам; False: unknown решает человек (кнопки «вышло»/«не вышло»)
    supports_media: bool  # необязательный признак (по умолчанию False): адаптер сам загружает картинки статьи (Issue #806);
    # статья с картинками на адаптер без признака не уходит: строка failed `media_unsupported` до вызова площадки

    def target(self) -> str:
        """Куда пишет адаптер: платформа и стабильный идентификатор места (WordPress `wordpress:хост/подкаталог`,
        Тильда `tilda:проект`, id канала). Пишется в строку при попытке; другая площадка у той же строки означает,
        что подключение сменили: публикатор не публикует (failed или unknown с needs_human, решает человек).
        Идентичность не обрезается: слишком длинное значение публикатор заменяет на sha256 (fit_target)."""

    def ready(self) -> str:
        """Пустая строка: можно брать строки. Иначе причина (флаг остановки Тильды): строки клиента не берутся."""

    def publish(self, item: Outgoing) -> Published:
        """Попытка не дольше 3 минут, вместе с повтором без картинки. NotSent -> pending, Rejected -> failed, Unknown -> unknown."""

    def reconcile(self, item: Outgoing, *, attempt_started_at, now) -> Reconciled:
        """Только из unknown и не раньше RECONCILE_MIN_DELAY после начала попытки. ReconcileError оставляет unknown."""

    def close(self) -> None: ...
