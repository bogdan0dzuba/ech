"""Общий интерфейс адаптера площадки. Статусы совпадают со спецификацией «Публикация без дублей».

Адаптер ничего не знает про базу: переходы `pending -> publishing -> ...` и запись attempt_id делает публикатор вокруг вызова.
Адаптер возвращает итог, а публикатор записывает его в строку publication.
"""
from dataclasses import dataclass
from enum import Enum
from typing import Callable, Protocol


class Status(str, Enum):
    PUBLISHED = "published"  # пост точно есть, url известен
    FAILED = "failed"  # до записи на площадке остановились, поста точно нет; повтор только вручную
    UNKNOWN = "unknown"  # запись могла пройти; автоповтора нет, только сверка или решение человека
    RETRY = "retry"  # запрос точно не ушел (нет соединения); публикатор может повторить, не более 3 раз


class Match(str, Enum):
    FOUND = "found"  # ровно один пост с нашим ключом
    ABSENT = "absent"  # постов с ключом нет, повтор разрешен
    AMBIGUOUS = "ambiguous"  # есть похожие (slug-2 и т.п.): решает человек


@dataclass(frozen=True)
class Article:
    key: str  # echo-<client_id>-<article_id>, стабилен между попытками
    slug: str  # уникален в клиенте; на Тильде это и есть ключ сверки
    title: str
    html: str  # тело статьи, один и тот же текст для людей и роботов
    published_on: str  # ГГГГ-ММ-ДД
    description: str = ""
    content_sha256: str = ""  # sha256 согласованного html (hex, 64 знака); publish() сверяет его с sha256(html) и без него отказывает


@dataclass(frozen=True)
class PublishResult:
    status: Status
    external_id: str | None = None
    url: str | None = None
    reason: str = ""  # короткий код причины без текста статьи и без доступов
    needs_human: bool = False


@dataclass(frozen=True)
class Reconciliation:
    match: Match
    external_id: str | None = None
    url: str | None = None
    candidates: tuple[str, ...] = ()


Notifier = Callable[[str], None]  # оповещение владельцу (Telegram); текст без секретов и без содержимого статьи


class Publisher(Protocol):
    name: str

    def publish(self, article: Article) -> PublishResult: ...

    def reconcile(self, article: Article) -> Reconciliation: ...
