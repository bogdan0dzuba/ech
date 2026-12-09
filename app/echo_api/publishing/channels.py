"""Прослойки площадок к единому контракту ChannelAdapter (решение 43). Сами адаптеры не меняются.

- WordPressChannel: адаптер #108 уже в нужной форме (исключения NotSent/Rejected/Unknown, сверка из unknown).
- TildaChannel: прототип #118 возвращает статусы, а не исключения, и сам оповещает; здесь статусы переводятся в
  исключения, оповещение адаптера выключено (оповещает публикатор, один раз на сбой). Сверка Тильды на живом проекте
  не проверена, поэтому unknown решает человек (auto_reconcile = False). Флаг остановки: ready() отдает причину,
  публикатор строки клиента не берет и браузер не запускает.
- BlogChannel: блог на поддомене (#105, решение 40) раздает Echo AI сам. «Опубликовать» значит включить согласованную
  версию в выгрузку блога (blog_export_map в publisher.py); запись файлов и проверку адреса делает доставка.
"""
from urllib.parse import urlsplit

from .base import (
    AMBIGUOUS,
    FOUND,
    NOT_FOUND,
    ArticlePayload,
    NotSent,
    Outgoing,
    Published,
    Reconciled,
    Rejected,
    Unknown,
)


class WordPressChannel:
    platform = "wordpress"
    channel = "site"
    auto_reconcile = True

    def __init__(self, adapter, site_url: str):
        """adapter: WordPressAdapter(creds, marker_secret=<ECHO_MARKER_SECRET>)."""
        self._adapter = adapter
        self._host = (urlsplit(site_url).hostname or "").lower()

    def target(self) -> str:
        return self._host

    def ready(self) -> str:
        return ""

    def publish(self, item: Outgoing) -> Published:
        return self._adapter.publish(ArticlePayload(key=item.key, slug=item.slug, title=item.title, html=item.body))

    def reconcile(self, item: Outgoing, *, attempt_started_at, now) -> Reconciled:
        return self._adapter.reconcile(item.key, item.slug, attempt_started_at=attempt_started_at, now=now)

    def close(self) -> None:
        self._adapter.close()


class TildaChannel:
    platform = "tilda"
    channel = "site"
    auto_reconcile = False

    def __init__(self, driver_factory, halt, project_id: str):
        from echo_api.publishers.tilda import TildaPublisher

        self._halt = halt
        self._project = str(project_id)
        # оповещает публикатор: адаптеру отдаем пустую функцию, иначе на один сбой придет два сообщения
        self._publisher = TildaPublisher(driver_factory, halt, lambda _message: None)

    def target(self) -> str:
        return "tilda:" + self._project

    def ready(self) -> str:
        return "tilda_halted" if self._halt.is_set() else ""

    @staticmethod
    def _article(item: Outgoing):
        from echo_api.publishers.base import Article

        return Article(key=item.key, slug=item.slug, title=item.title, html=item.body, published_on=item.published_on)

    def publish(self, item: Outgoing) -> Published:
        from echo_api.publishers.base import Status

        result = self._publisher.publish(self._article(item))
        reason = "tilda:" + (result.reason or result.status.value)
        if result.status is Status.PUBLISHED and result.url:
            return Published(external_id=result.external_id or "", url=result.url, remote_status="publish")
        if result.status is Status.RETRY or result.reason == "halted":  # флаг встал: браузер не запускался
            raise NotSent(reason)
        if result.status is Status.FAILED:
            raise Rejected(reason)
        raise Unknown(reason)  # UNKNOWN и опубликовано без адреса: пост мог выйти

    def reconcile(self, item: Outgoing, *, attempt_started_at, now) -> Reconciled:
        from echo_api.publishers.base import Match

        found = self._publisher.reconcile(self._article(item))  # подсказка для человека, состояние сам не меняет
        if found.match is Match.FOUND:
            return Reconciled(FOUND, Published(found.external_id or "", found.url or "", "publish"))
        if found.match is Match.ABSENT:
            return Reconciled(NOT_FOUND)
        return Reconciled(AMBIGUOUS, detail=", ".join(found.candidates[:5]))

    def close(self) -> None:
        pass


class BlogChannel:
    platform = "blog"
    channel = "site"
    auto_reconcile = True  # публикация это запись в базе: после обрыва повтор безопасен (путь файла = slug)

    def __init__(self, host: str):
        host = host.strip().lower()
        if not host or "/" in host or ":" in host:
            raise ValueError("host блога: имя без схемы и пути")
        self._host = host

    def target(self) -> str:
        return self._host

    def ready(self) -> str:
        return ""

    def publish(self, item: Outgoing) -> Published:
        return Published(external_id=item.slug, url="https://%s/%s/" % (self._host, item.slug),
                         remote_status="export")

    def reconcile(self, item: Outgoing, *, attempt_started_at, now) -> Reconciled:
        return Reconciled(NOT_FOUND)  # внешних записей нет: повтор только снова включит статью в выгрузку

    def close(self) -> None:
        pass
