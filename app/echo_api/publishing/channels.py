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
  версию в выгрузку блога (blog_export_rows в publisher.py); запись файлов делает доставка (blog-deliver.yml), страницу
  собирает из html статьи в базе. Итог публикации `awaiting`, а не `published` (Issue #620, A12-02, решение 1229):
  «вышла» ставит только живая проверка адреса статьи публикатором (`Publisher._follow_blog`). Строка получает назначение
  `blog:хост` (blog_target), по нему выгрузка отличает блог от WordPress и ручных отметок (решение 120).
"""
import html
import sys
from dataclasses import replace
from urllib.parse import urlsplit

from echo_api.models import now

from . import covers, media, page_call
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
from .github_repo import AWAITING
from .marker import sha256_text

BLOG_AWAITING = "awaiting"  # то же слово, что github_repo.AWAITING: публикатор переводит строку в awaiting


def wordpress_target(site_url: str) -> str:
    """`wordpress:хост/подкаталог` по адресу установки (решения 91, 92): хост в нижнем регистре, путь как есть без
    завершающего слеша. Единственное место формулы: ее же применяет безопасная правка сайта (решение 109)."""
    parts = urlsplit(site_url)
    return "wordpress:" + (parts.hostname or "").lower() + parts.path.rstrip("/")


def blog_target(host: str) -> str:
    """`blog:хост` блога на поддомене (решение 120): платформа входит в идентичность, как у `wordpress:` (решение 92), поэтому
    голое имя хоста не совпадет ни с чьей другой площадкой. Единственное место формулы: ее же применяет выгрузка блога
    (`blog_export_map`), чтобы в карту попали только строки этого блога. Хост в нижнем регистре, без схемы и пути."""
    return "blog:" + host.strip().lower()


class WordPressChannel:
    platform = "wordpress"
    channel = "site"
    supports_media = True  # картинки статьи: загрузка в медиатеку, обложка (решение 812, docs/ARTICLE-MEDIA.md)

    def __init__(self, adapter, site_url: str, *, auto_reconcile: bool = True, section_id: int | None = None):
        """adapter: WordPressAdapter(creds, marker_secret=<ECHO_MARKER_SECRET>).
        auto_reconcile=False у пароля с правами «Автор» (нет edit_others_posts): адаптер сверку отклонит, поэтому спорный
        unknown решает человек (LiveSource берет флаг из сохраненного доступа клиента, решение 76).
        section_id: раздел сайта для статей, None: рубрика по умолчанию."""
        self._adapter = adapter
        self._section_id = section_id
        # хост и подкаталог установки: две установки WordPress на одном хосте (/blog и /news) разные площадки, иначе после
        # переподключения доступа сверка пошла бы в другую установку и дала дубль (приемка PR 312, С1)
        self._target = wordpress_target(site_url)  # путь с регистром: Apache и nginx различают
        self.auto_reconcile = bool(auto_reconcile)

    def target(self) -> str:
        """`wordpress:хост/подкаталог` (решения 91, 92): платформа, хост в нижнем регистре и путь установки как есть."""
        return self._target

    def ready(self) -> str:
        return ""

    def publish(self, item: Outgoing) -> Published:
        section_id = self._section_id
        if item.segment:  # страница под отрасль: в рубрику «Отрасли», если она есть на сайте, иначе туда же, куда статьи
            section_id = self._adapter.segment_section() or section_id
        # краткое описание в WordPress это HTML, а у нас обычный текст
        return self._adapter.publish(ArticlePayload(key=item.key, slug=item.slug, title=item.title, html=item.body,
                                                    excerpt=html.escape(item.description.strip(), quote=False),
                                                    images=item.images, markdown=item.markdown,
                                                    section_id=section_id, call=item.call, feed_call=item.feed_call,
                                                    feed=item.feed, offer=bool(item.segment) or item.service))

    def reconcile(self, item: Outgoing, *, attempt_started_at, now) -> Reconciled:
        return self._adapter.reconcile(item.key, item.slug, attempt_started_at=attempt_started_at, now=now)

    def close(self) -> None:
        self._adapter.close()


class TildaChannel:
    platform = "tilda"
    channel = "site"
    auto_reconcile = False

    def __init__(self, driver_factory, halt, project_id: str, lock, notify=None, public_base: str | None = None):
        """public_base: адрес раздела блога на сайте клиента (https://сайт/blog/, ответ клиента «В разделе моего сайта»).
        С ним запись в потоке это `awaiting` с публичным адресом `<public_base>/tpost/<id>-<slug>`: «вышла» ставит публикатор
        только после живой проверки этой страницы (заголовок и начало текста), как у канала «репозиторий сайта».
        Без него (прототип, CLI) итог остается прежним, `publish`.
        lock: вызов без аргументов, дающий блокировку учетки (tilda_session.AccountLock);
        занято: publish это NotSentFree (попытка строки не тратится).
        notify: оповещение владельцу для событий, которые публикатор не видит (ready(): небезопасная блокировка,
        учетка занята дольше 30 минут). Рабочая сборка передает его всегда (TildaChannelFactory)."""
        from echo_api.publishers.tilda import TildaPublisher

        self._halt = halt
        self._lock = lock
        self._notify = notify or (lambda _message: None)
        self._project = str(project_id)
        self._public_base = public_base.rstrip("/") if public_base else None
        # оповещает публикатор: адаптеру отдаем пустую функцию, иначе на один сбой придет два сообщения
        self._publisher = TildaPublisher(driver_factory, halt, lambda _message: None, lock)

    def target(self) -> str:
        return "tilda:" + self._project

    def ready(self) -> str:
        from echo_api.publishers.tilda_session import AccountBusy, SessionFileError, clear_busy_alert

        if self._halt.is_set():
            return "tilda_halted"
        lk = None
        try:
            lk = self._lock()
            with lk:  # занята (человек входит в Тильду): строки не берем, попытки не тратим
                pass
        except AccountBusy:
            self._busy_alert(lk)
            return "tilda_busy"
        except SessionFileError:  # небезопасная настройка: одна остановка вместо сгоревших по одной статей
            try:
                self._halt.set("lock_unsafe")
            except OSError:
                pass
            print("tilda: небезопасный каталог или файл блокировки учетки, публикация остановлена", file=sys.stderr)
            self._safe_notify("Тильда: публикация остановлена, небезопасный каталог или файл блокировки учетки "
                              "(владелец, ссылка или права). Исправьте и снимите флаг остановки.")
            return "tilda_halted"
        path = getattr(lk, "path", None)
        if path is not None:
            clear_busy_alert(path)  # учетка свободна: следующая долгая занятость оповестит снова
        return ""

    def _safe_notify(self, message: str) -> bool:
        try:
            return self._notify(message) is True  # доставка подтверждена только возвратом True (решение 95)
        except Exception:  # оповещение не должно ронять проверку готовности
            return False

    def _busy_alert(self, lk) -> None:
        """Учетка занята дольше 30 минут (зависший вход или вызов): одно оповещение на один период занятости."""
        from echo_api.publishers import tilda_session as ts

        path = getattr(lk, "path", None)
        if path is None:
            return
        try:
            due = ts.busy_alert_due(path)
            if due is None:
                return
            since, purpose = due
            if self._safe_notify("Тильда: учетка занята более %d минут (%s), публикации стоят. Проверьте окно входа "
                                 "или зависший процесс публикатора." % (ts.BUSY_ALERT_S // 60, purpose)):
                ts.mark_busy_alerted(path, since)
        except Exception:  # подсказка вторична: сбой чтения или записи отметки не меняет ответ «занято»
            pass

    @staticmethod
    def _article(item: Outgoing):
        from echo_api.publishers.base import Article

        body, sha = item.body, item.content_sha256
        if item.call and sha256_text(body) == sha:  # согласованный текст цел: Тильда сверяет уже текст с подписью
            body += "\n" + page_call.as_html(item.call)
            sha = sha256_text(body)
        return Article(key=item.key, slug=item.slug, title=item.title, html=body, published_on=item.published_on,
                       content_sha256=sha)

    def publish(self, item: Outgoing) -> Published:
        from echo_api.publishers.base import Status

        result = self._publisher.publish(self._article(item))
        reason = "tilda:" + (result.reason or result.status.value)
        if result.status is Status.PUBLISHED and result.url:
            if self._public_base is not None:
                return self._awaiting_page(item, result)
            return Published(external_id=result.external_id or "", url=result.url, remote_status="publish")
        if result.status is Status.RETRY:  # учетка занята: браузер не запускался, попытку не тратим
            raise NotSentFree(reason)
        if result.reason == "halted":  # флаг встал: браузер не запускался
            raise NotSent(reason)
        if result.status is Status.FAILED:
            raise Rejected(reason)
        raise Unknown(reason)  # UNKNOWN и опубликовано без адреса: пост мог выйти

    def _awaiting_page(self, item: Outgoing, result) -> Published:
        """Запись в потоке есть (после импорта список прочитан заново), а открывается ли публичная страница, мы не знаем:
        Тильда могла оставить запись черновиком или не показать ее в блоге. Итог `awaiting`; адрес собираем сами из адреса
        блога клиента и хвоста `<id>-<slug>` ссылки списка, а не берем ссылку админки как есть."""
        from echo_api.publishers.tilda import _TPOST

        m = _TPOST.search(result.url or "")
        if m is None or m.group(2) != item.slug:  # PUBLISHED без нашего slug не бывает; страхуем от чужого адреса
            raise Unknown("tilda: у записи неожиданный адрес")
        url = "%s/tpost/%s-%s" % (self._public_base, m.group(1), item.slug)
        return Published(external_id=result.external_id or m.group(1), url=url, remote_status=AWAITING)

    def reconcile(self, item: Outgoing, *, attempt_started_at, now) -> Reconciled:
        from echo_api.publishers.base import Match
        from echo_api.publishers.tilda import DriverError, Halted
        from echo_api.publishers.tilda_session import AccountBusy, SessionFileError

        try:
            found = self._publisher.reconcile(self._article(item))  # подсказка для человека, состояние сам не меняет
        except AccountBusy:
            raise ReconcileError("tilda: учетка занята другим вызовом") from None
        except SessionFileError:
            raise ReconcileError("tilda: небезопасный каталог или файл блокировки учетки") from None
        except Halted:
            raise ReconcileError("tilda: остановлено флагом") from None
        except DriverError as e:  # предел времени, смена интерфейса, сессия слетела: «нет записи» отсюда не делаем
            raise ReconcileError("tilda: сверка не удалась (%s)" % type(e).__name__) from None
        if found.match is Match.FOUND:
            return Reconciled(FOUND, Published(found.external_id or "", found.url or "", "publish"))
        if found.match is Match.ABSENT:
            return Reconciled(NOT_FOUND)
        return Reconciled(AMBIGUOUS, detail=", ".join(found.candidates[:5]))

    def close(self) -> None:
        pass


class TildaChannelFactory:
    """Рабочая сборка каналов Тильды (Issue 243, п. 2): одна учетка соавтора на всех клиентов.

    Все каналы фабрики используют один файл сессии, одну блокировку и один флаг остановки учетки (по построению), а настройка
    проверяется целиком: имя учетки, абсолютные пути, отдельный ключ сессии, адрес потока. Один project_id не получает двух разных
    адресов потока и двух клиентов. Любая неточность: TildaConfigError, публикатор не стартует. Живых подключений к публикатору пока нет."""

    def __init__(self, account, notify):
        from echo_api.publishers.tilda_config import check_accounts

        check_accounts([account])
        self._account = account
        self._notify = notify
        self._feeds: dict[str, str] = {}
        self._owners: dict[str, str] = {}

    @classmethod
    def from_env(cls, notify):
        from echo_api.publishers.tilda_config import load_account

        return cls(load_account(), notify)

    def channel(self, project_id: str, feed_url: str, client_id, public_base: str | None = None) -> TildaChannel:
        """client_id обязателен: один проект Тильды принадлежит одному клиенту (опечатка в подключении клиента Б не должна
        отправить его статьи в блог клиента А). public_base: адрес блога клиента на его сайте (см. TildaChannel)."""
        from echo_api.publishers.tilda import HaltFlag
        from echo_api.publishers.tilda_config import TildaConfigError, check_project

        project_id = str(project_id)
        check_project(project_id, feed_url)
        owner = str(client_id)
        if not owner or owner == "None":
            raise TildaConfigError("для канала Тильды нужен client_id")
        if self._owners.get(project_id, owner) != owner:
            raise TildaConfigError("проект Тильды уже подключен у другого клиента")
        if self._feeds.get(project_id, feed_url) != feed_url:
            raise TildaConfigError("project_id Тильды уже подключен с другим адресом потока")
        self._owners[project_id] = owner
        self._feeds[project_id] = feed_url
        acc = self._account

        def driver_factory():
            from echo_api.publishers.tilda_browser import PlaywrightTildaDriver

            return PlaywrightTildaDriver(feed_url, project_id, acc.session_path, executable_path=acc.chromium)

        return TildaChannel(driver_factory, HaltFlag(acc.halt_path), project_id, acc.lock, notify=self._notify,
                            public_base=public_base)


class TelegramChannel:
    platform = "telegram"
    channel = "tg"
    auto_reconcile = False  # у Bot API нет поиска по каналу: unknown решает человек (ARCHITECTURE.md)
    # обложка поста (Outgoing.cover, рисуется здесь) или обложка статьи (role cover, Issue #806): до 1024 знаков sendPhoto с
    # текстом подписью, длиннее оформленное сообщение с картинкой сверху. Картинки текста игнорируются (в анонсе их нет)
    supports_media = True
    MAX_PHOTO_BYTES = 10_000_000  # предел Bot API на фото при загрузке
    MAX_PHOTO_RATIO = 20  # sendPhoto: отношение сторон не больше 20, иначе 400

    def __init__(self, api, chat_id: str, secret: bytes, on_access_problem=None):
        """api: telegram_publisher.TelegramApi (общий бот); chat_id: числовой -100... из подключения клиента
        (tg_channel). on_access_problem(причина, когда начата отправка): Telegram отказал по доступу. Бот исключен или
        лишен права: публикатор отметит подключение needs_action, и до починки клиентом строки канала ждут.
        Отозван токен общего бота (token_invalid): клиент ни при чем, строка возвращается в очередь."""
        from echo_api import telegram_publisher as tp

        if not isinstance(secret, bytes):
            raise ValueError("секрет: bytes из ECHO_MARKER_SECRET (marker_secret_from_env)")
        self._tp, self._api, self._secret = tp, api, secret
        self._on_problem = on_access_problem
        self._blocked = False  # после отказа по доступу этот запуск больше не берет строки канала
        self._chat = tp.normalize_chat_id(chat_id)
        tp.idempotency_token("echo-0-0-tg", secret)  # секрет проверяется сразу, а не при первой публикации

    def target(self) -> str:
        return self._chat.lower()  # имена каналов без учета регистра

    def ready(self) -> str:
        # отказ по доступу в этом запуске: бот исключен или токен отозван, следующая строка получила бы тот же отказ
        return "tg_access" if self._blocked else ""

    def _cover(self, item):
        """(байты, имя, тип) обложки: своя у поста, иначе из `item.images` (контракт #806). None, когда ее нет или
        Telegram такую картинку не примет (тогда уходит текст с карточкой ссылки, а не `failed`)."""
        if item.cover:
            try:
                return covers.render(item.cover, item.slug), "cover.png", "image/png"
            except Exception as e:  # noqa: BLE001 - картинка не должна задержать пост
                print("telegram: обложка поста не нарисована: %s" % type(e).__name__, file=sys.stderr)
        cover = next((i for i in (getattr(item, "images", None) or ()) if getattr(i, "role", None) == "cover"), None)
        if cover is None:
            return None
        if getattr(cover, "mime", "") == "image/webp":  # обычный формат наших обложек, у Telegram для фото не описан
            jpeg = media.webp_to_jpeg(cover.data)
            if jpeg is None:
                return None
            cover = replace(cover, name=cover.name.rsplit(".", 1)[0] + ".jpg", mime="image/jpeg", data=jpeg)
        width, height, data = getattr(cover, "width", 0), getattr(cover, "height", 0), getattr(cover, "data", b"")
        mime = getattr(cover, "mime", "")
        signature_ok = (mime == "image/jpeg" and data.startswith(b"\xff\xd8\xff")) or (
            mime == "image/png" and data.startswith(b"\x89PNG\r\n\x1a\n"))
        if width <= 0 or height <= 0 or width + height > 10000 or not data or not signature_ok \
                or len(data) > self.MAX_PHOTO_BYTES or max(width, height) > self.MAX_PHOTO_RATIO * min(width, height):
            return None
        return cover.data, cover.name, cover.mime

    def _send(self, item, plain, entities, preview):
        """Один пост: с обложкой, а при отказе принять картинку (400, 404, 413: поста точно нет) тем же текстом без нее.
        Неясный исход второй отправки не дает: пост мог выйти."""
        tp = self._tp
        cover = self._cover(item)
        if cover is not None:
            if tp.tg_len(plain) <= tp.CAPTION_LIMIT:
                reply = self._api.send_photo(self._chat, *cover, plain, entities)
            else:  # подпись к фото короче, поэтому картинка внутри оформленного сообщения (Bot API 10.2)
                reply = self._api.send_rich(self._chat, tp.rich_post(plain, entities), photo=cover)
            if reply.kind != tp.REJECTED or reply.code not in (400, 404, 413):
                return reply
            print("telegram: пост уходит без обложки: %s" % tp.redact(reply.reason or "")[:200], file=sys.stderr)
        return self._api.send_message(self._chat, plain, entities, preview)

    def publish(self, item: Outgoing) -> Published:
        tp = self._tp
        if item.channel != "tg" or not tp.KEY_RE.fullmatch(item.key) or item.key.startswith("echo-check-"):
            raise Rejected("telegram: неверный ключ канала")
        try:
            plain, entities, preview = tp.article_post(
                item.body, tp.article_link(item.article_url, tp.idempotency_token(item.key, self._secret)))
        except tp.PostError as e:
            raise Rejected("telegram: пост не принят к отправке: %s" % e) from None
        sent_at = now()
        try:
            reply = self._send(item, plain, entities, preview)
        except tp.PostError as e:  # подпись или файл не прошли проверку до запроса: ничего не ушло
            raise Rejected("telegram: пост не принят к отправке: %s" % e) from None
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
            self._report_problem(reply, sent_at)
            if reply.code == 401:  # отказ всему боту: поста точно нет, и к этой статье он не относится
                raise NotSentFree(reason)
            raise Rejected(reason)
        raise Unknown(reason)

    def _report_problem(self, reply, sent_at) -> None:
        """Отказ по доступу, а не по тексту: повторно в этом запуске не стучимся, причину разбирает LiveSource."""
        description = (reply.description or "").lower()
        if reply.code == 401:
            problem = "token_invalid"
        elif reply.code == 403:
            problem = "bot_removed"  # бот исключен из канала или заблокирован
        elif reply.code == 400 and ("chat not found" in description or "not enough rights" in description
                                    or "have no rights" in description):
            problem = "channel_not_found" if "chat not found" in description else "no_post_right"
        else:
            return
        self._blocked = True
        if self._on_problem is None:
            return
        try:
            self._on_problem(problem, sent_at)
        except Exception:  # noqa: BLE001 - отметка доступа не должна подменять исход публикации
            pass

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
    confirms_by_page = True  # «вышла» только по живой проверке адреса (Issue #620): публикатор держит строку в awaiting

    def __init__(self, host: str):
        host = host.strip().lower()
        if not host or "/" in host or ":" in host:
            raise ValueError("host блога: имя без схемы и пути")
        self._host = host

    def target(self) -> str:
        """`blog:хост` (решение 120): смена имени блога у строки с попыткой дает `target_changed...`, а не молчаливую отправку."""
        return blog_target(self._host)

    def ready(self) -> str:
        return ""

    def publish(self, item: Outgoing) -> Published:
        # строка уходит в выгрузку блога (awaiting); страницы еще нет: «вышла» после живой проверки адреса (Issue #620)
        return Published(external_id=item.slug, url="https://%s/%s/" % (self._host, item.slug),
                         remote_status=BLOG_AWAITING)

    def reconcile(self, item: Outgoing, *, attempt_started_at, now) -> Reconciled:
        return Reconciled(NOT_FOUND)  # внешних записей нет: повтор только снова включит статью в выгрузку

    def close(self) -> None:
        pass
