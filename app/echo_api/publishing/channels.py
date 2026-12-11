"""Прослойки площадок к единому контракту ChannelAdapter (решение 47). Сами адаптеры не меняются.

- WordPressChannel: адаптер #108 уже в нужной форме (исключения NotSent/Rejected/Unknown, сверка из unknown).
- TildaChannel: прототип #118 возвращает статусы, а не исключения, и сам оповещает; здесь статусы переводятся в
  исключения, оповещение адаптера выключено (оповещает публикатор, один раз на сбой). Сверка Тильды на живом проекте
  не проверена, поэтому unknown решает человек (auto_reconcile = False). Флаг остановки: ready() отдает причину,
  публикатор строки клиента не берет и браузер не запускает.
- TelegramChannel: бот Echo AI админ канала (#109). Без состояния: строку, попытки и канал строки держит публикатор
  (таблица publication вместо PublicationStore), текст варианта с подставленной ссылкой собирает публикатор,
  прослойка проверяет пределы и ссылку статьи с токеном и шлет ровно этот текст. unknown решает человек.
- BlogChannel: блог на поддомене (#105, решение 43) раздает Echo AI сам. «Опубликовать» значит включить согласованную
  версию в выгрузку блога (blog_export_map в publisher.py); запись файлов и проверку адреса делает доставка.
"""
import re
import sys
from urllib.parse import urlsplit

from .base import (
    AMBIGUOUS,
    FOUND,
    NOT_FOUND,
    ArticlePayload,
    NotSent,
    NotSentFree,
    Outgoing,
    Published,
    Reconciled,
    ReconcileError,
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

    def __init__(self, driver_factory, halt, project_id: str, lock):
        """lock: вызов без аргументов, дающий блокировку учетки (tilda_session.AccountLock);
        занято: publish это NotSentFree (попытка строки не тратится)."""
        from echo_api.publishers.tilda import TildaPublisher

        self._halt = halt
        self._lock = lock
        self._project = str(project_id)
        # оповещает публикатор: адаптеру отдаем пустую функцию, иначе на один сбой придет два сообщения
        self._publisher = TildaPublisher(driver_factory, halt, lambda _message: None, lock)

    def target(self) -> str:
        return "tilda:" + self._project

    def ready(self) -> str:
        from echo_api.publishers.tilda_session import AccountBusy, SessionFileError

        if self._halt.is_set():
            return "tilda_halted"
        try:
            with self._lock():  # занята (человек входит в Тильду): строки не берем, попытки не тратим
                pass
        except AccountBusy:
            return "tilda_busy"
        except SessionFileError:  # небезопасная настройка: одна остановка вместо сгоревших по одной статей
            try:
                self._halt.set("lock_unsafe")
            except OSError:
                pass
            print("tilda: небезопасный каталог или файл блокировки учетки, публикация остановлена", file=sys.stderr)
            return "tilda_halted"
        return ""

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
        if result.status is Status.RETRY:  # учетка занята: браузер не запускался, попытку не тратим
            raise NotSentFree(reason)
        if result.reason == "halted":  # флаг встал: браузер не запускался
            raise NotSent(reason)
        if result.status is Status.FAILED:
            raise Rejected(reason)
        raise Unknown(reason)  # UNKNOWN и опубликовано без адреса: пост мог выйти

    def reconcile(self, item: Outgoing, *, attempt_started_at, now) -> Reconciled:
        from echo_api.publishers.base import Match
        from echo_api.publishers.tilda_session import AccountBusy, SessionFileError

        try:
            found = self._publisher.reconcile(self._article(item))  # подсказка для человека, состояние сам не меняет
        except AccountBusy:
            raise ReconcileError("tilda: учетка занята другим вызовом") from None
        except SessionFileError:
            raise ReconcileError("tilda: небезопасный каталог или файл блокировки учетки") from None
        if found.match is Match.FOUND:
            return Reconciled(FOUND, Published(found.external_id or "", found.url or "", "publish"))
        if found.match is Match.ABSENT:
            return Reconciled(NOT_FOUND)
        return Reconciled(AMBIGUOUS, detail=", ".join(found.candidates[:5]))

    def close(self) -> None:
        pass


class TelegramChannel:
    platform = "telegram"
    channel = "tg"
    auto_reconcile = False  # у Bot API нет поиска по каналу: unknown решает человек (ARCHITECTURE.md)

    def __init__(self, api, chat_id: str, secret: bytes):
        """api: telegram_publisher.TelegramApi; chat_id: -100... или @имя из подключения клиента (мастер #110)."""
        from echo_api import telegram_publisher as tp

        if not isinstance(secret, bytes):
            raise ValueError("секрет: bytes из ECHO_MARKER_SECRET (marker_secret_from_env)")
        self._tp, self._api, self._secret = tp, api, secret
        self._chat = tp.normalize_chat_id(chat_id)
        tp.idempotency_token("echo-0-0-tg", secret)  # секрет проверяется сразу, а не при первой публикации

    def target(self) -> str:
        return self._chat.lower()  # имена каналов без учета регистра

    def ready(self) -> str:
        return ""

    def publish(self, item: Outgoing) -> Published:
        tp = self._tp
        if item.channel != "tg" or not tp.KEY_RE.fullmatch(item.key) or item.key.startswith("echo-check-"):
            raise Rejected("telegram: неверный ключ канала")
        try:
            plain, entities = tp.prepare_text(item.body)
            preview = tp.article_link(item.article_url, tp.idempotency_token(item.key, self._secret))
        except tp.PostError as e:
            raise Rejected("telegram: пост не принят к отправке: %s" % e) from None
        # ссылка не вложена в чужой адрес: перед ней не символ адреса (эмодзи, «:», «→», скобка допустимы)
        boundary = r"(?<![0-9A-Za-z/._~%?&=:;,+!*$@#-])" + re.escape(preview) + r"(?![0-9A-Za-z])"
        if plain.count(preview) != 1 or len(re.findall(boundary, plain)) != 1:
            raise Rejected("telegram: в тексте нет ровно одной ссылки статьи с токеном")
        try:
            reply = self._api.send_message(self._chat, plain, entities, preview)
        except Exception as e:  # после возможной отправки: пост мог выйти
            raise Unknown("telegram: сбой после отправки: %s" % type(e).__name__) from None
        reason = "telegram: " + tp.redact(reply.reason or "")[:200]
        if reply.kind == tp.OK:
            mid = reply.result.get("message_id") if isinstance(reply.result, dict) else None
            if not isinstance(mid, int) or isinstance(mid, bool):
                raise Unknown("telegram: ответ ok без message_id")
            return Published(str(mid), self._post_url(mid), "publish")
        if reply.kind == tp.RETRY:  # 429 или соединение не установлено: пост точно не принят
            raise NotSent(reason, retry_after=reply.retry_after)
        if reply.kind == tp.REJECTED:
            raise Rejected(reason)
        raise Unknown(reason)

    def _post_url(self, message_id: int) -> str:
        if self._chat.startswith("@"):
            return "https://t.me/%s/%d" % (self._chat[1:], message_id)
        return "https://t.me/c/%s/%d" % (self._chat[4:], message_id)  # -100<id>: ссылка видна участникам канала

    def reconcile(self, item: Outgoing, *, attempt_started_at, now) -> Reconciled:
        raise ReconcileError("telegram: сверку делает человек")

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
