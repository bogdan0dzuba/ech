"""Общее для test_notify_*.py: поддельный Telegram (функция-транспорт), клиенты, чаты, статьи. Без сети."""
import hashlib
import json
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from email.parser import BytesParser
from email.policy import HTTP

from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from sqlalchemy import select

from echo_api import yandex_oauth as y
from echo_api.main import app
from echo_api.models import (
    AppUser,
    Article,
    ArticleVariant,
    Client,
    Membership,
    NotifyChat,
    NotifyMessage,
    Publication,
    PublisherGuard,
)
from echo_api.notify import bot as bot_mod
from echo_api.publishing import restore_guard

TOKEN = "123456789:" + "Ab_-" * 9  # не настоящий токен: формат Telegram, 36 знаков после двоеточия
BOT = "echo_notify_test_bot"
HEADERS = {"Origin": ORIGIN}
# 10:05 по Москве в четверг: слот 10:00 (daily1, daily2) наступил 5 минут назад
NOW = datetime(2026, 12, 10, 7, 5, tzinfo=UTC)
SLOT_10 = datetime(2026, 12, 10, 7, 0, tzinfo=UTC)


class FakeTelegram:
    """Поддельный Bot API. script[метод]: исходы вызовов по порядку (кортеж (HTTP-статус, словарь), (статус, bytes) или
    исключение); после списка метод отвечает по умолчанию."""

    def __init__(self):
        self.calls = []  # (метод, тело)
        self.script = {}
        self.message_id = 100
        self.lock = threading.Lock()
        self.gate = None  # функция, вызываемая внутри sendMessage (блокировка для проверки параллельных прогонов)

    def on(self, method, *outcomes):
        self.script.setdefault(method, []).extend(outcomes)

    def sent(self):
        """Все сообщения чатам: текстом и таблицей (отчет)."""
        return [body for method, body in self.calls if method in ("sendMessage", "sendRichMessage")]

    def files(self):
        """Отправленные файлы: поля запроса, имя, тип и байты."""
        return [body for method, body in self.calls if method == "sendDocument"]

    @staticmethod
    def _form(body, content_type):
        """Разбор multipart почтовым разборщиком, а не нашим кодом сборки."""
        parsed = BytesParser(policy=HTTP).parsebytes(b"Content-Type: " + content_type.encode() + b"\r\n\r\n" + body)
        fields = {}
        for part in parsed.iter_parts():
            name, data = part.get_param("name", header="content-disposition"), part.get_payload(decode=True)
            if part.get_filename():
                fields.update(file=data, filename=part.get_filename(), mime=part.get_content_type())
            else:
                fields[name] = data.decode()
        return fields

    def transport(self, path, body, content_type=None):
        assert path.startswith("/bot" + TOKEN + "/"), "токен бота должен быть только в пути запроса"
        method = path.rsplit("/", 1)[-1]
        payload = json.loads(body) if content_type is None else self._form(body, content_type)
        with self.lock:
            self.calls.append((method, payload))
            queue = self.script.get(method)
            outcome = queue.pop(0) if queue else None
        if method == "sendMessage" and self.gate:
            self.gate()
        if isinstance(outcome, BaseException):
            raise outcome
        if outcome is not None:
            status, data = outcome
            return status, data if isinstance(data, bytes) else json.dumps(data).encode()
        if method == "getMe":
            result = {"id": 123456789, "is_bot": True, "username": BOT}
        elif method == "getWebhookInfo":
            result = {"url": "https://api.echo-ai.tech/tg/notify", "pending_update_count": 2}
        elif method in ("sendMessage", "sendRichMessage", "sendDocument"):
            with self.lock:
                self.message_id += 1
                result = {"message_id": self.message_id}
        else:
            result = True
        return 200, json.dumps({"ok": True, "result": result}).encode()


def fail(status, description, **parameters):
    body = {"ok": False, "error_code": status, "description": description}
    if parameters:
        body["parameters"] = parameters
    return status, body


def make_user(db, login, role="client"):
    user = AppUser(yandex_uid="uid-" + login, yandex_login=login, display_name=login.title(), platform_role=role)
    db.add(user)
    db.flush()
    return user


def make_client(db, name="Кухни на заказ", owner="ivan"):
    """Клиент с владельцем без входа через Яндекс: для тестов сборки сводки и отправки."""
    client = Client(name=name, slug="c-" + uuid.uuid4().hex[:8])
    db.add(client)
    db.flush()
    user = make_user(db, owner + client.slug)
    db.add(Membership(user_id=user.id, client_id=client.id, role="owner"))
    db.commit()
    return client, user


def configure_bot(db, tg, origin="https://api.echo-ai.tech"):
    admin = make_user(db, "root" + uuid.uuid4().hex[:6], role="admin")
    db.commit()
    bot_mod.set_token(db, admin, TOKEN, origin, tg.transport)
    return admin


def make_chat(db, client, tg_chat_id=1001, *, chat_type="private", kinds=("published",), frequency="daily1",
              consent=True, status="active", paused=False, consent_at=None, **extra):
    chat = NotifyChat(client_id=client.id, tg_chat_id=tg_chat_id, chat_type=chat_type, frequency=frequency,
                      kinds=list(kinds), status=status, linked_at=NOW - timedelta(days=3), **extra)
    if consent:
        chat.consent_at = consent_at or NOW - timedelta(days=2)
    if paused:
        chat.paused_at = NOW - timedelta(hours=1)
    db.add(chat)
    db.commit()
    return chat


def make_article(db, client, title="Как выбрать кухню", status="in_review", approved=False, slug=None):
    sha = hashlib.sha256(title.encode()).hexdigest()
    article = Article(client_id=client.id, slug=slug or "a-" + uuid.uuid4().hex[:8], title=title, html="<p>x</p>",
                      html_sha256=sha, content_sha256=sha, approved_sha256=sha if approved else None, status=status,
                      merge_sha="a" * 40)
    db.add(article)
    db.commit()
    return article


def make_published(db, client, title, at, url="https://example.ru/kuhni", channel="site"):
    article = make_article(db, client, title, status="approved", approved=True)
    variant_id = None
    if channel != "site":  # вариант под канал обязателен (ck_publication_variant)
        sha = hashlib.sha256(title.encode()).hexdigest()
        variant = ArticleVariant(client_id=client.id, article_id=article.id, channel=channel, body="x {{article_url}}",
                                 body_sha256=sha, content_sha256=sha)
        db.add(variant)
        db.flush()
        variant_id = variant.id
    db.add(Publication(client_id=client.id, article_id=article.id, variant_id=variant_id, channel=channel,
                       status="published", idempotency_key="echo-%s-%s-%s" % (client.id, article.id, channel),
                       published_at=at, url=url))
    db.commit()
    return article


def messages(db, chat=None):
    db.expire_all()
    query = select(NotifyMessage).order_by(NotifyMessage.slot_at)
    if chat is not None:
        query = query.where(NotifyMessage.chat_id == chat.id)
    return list(db.scalars(query))


def reload(db, obj):
    db.expire_all()
    return db.get(type(obj), obj.id)


def web_user(gw, uid, login, name=None):
    """Отдельный клиент браузера со своим входом (и своим клиентом-кабинетом)."""
    gw.info = y.YandexUser(uid, login, name or login.title())
    c = TestClient(app, follow_redirects=False)
    sign_in(c)
    return c


def client_of(db, login):
    db.expire_all()
    return db.scalar(select(Client).join(Membership, Membership.client_id == Client.id)
                     .join(AppUser, AppUser.id == Membership.user_id).where(AppUser.yandex_login == login))


def update(uid, **parts):
    return dict(update_id=uid, **parts)


def tg_now():
    """Поле date обновления Telegram: секунды Unix по настоящим часам (привязка пишет linked_at = now())."""
    return int(time.time())


def private_msg(uid, text, chat_id=555, mid=1, date=None):
    return update(uid, message={"message_id": mid, "chat": {"id": chat_id, "type": "private"}, "text": text,
                                "date": date or tg_now(),
                                "from": {"id": chat_id, "first_name": "Имя", "username": "login"}})


def group_msg(uid, text, chat_id=-777, title="Наша группа", kind="group", date=None, sender=None, thread=None):
    message = {"message_id": 1, "chat": {"id": chat_id, "type": kind, "title": title}, "text": text,
               "date": date or tg_now()}
    if sender is not None:
        message["from"] = {"id": sender, "first_name": "Имя"}
    if thread is not None:
        message.update(message_thread_id=thread, is_topic_message=True)
    return update(uid, message=message)


def channel_post(uid, text, chat_id=-1001234567890, title="Канал", date=None):
    return update(uid, channel_post={"message_id": 1, "chat": {"id": chat_id, "type": "channel", "title": title},
                                     "text": text, "date": date or tg_now()})


def member_update(uid, chat_id, status, chat_type="private", date=None):
    return update(uid, my_chat_member={"chat": {"id": chat_id, "type": chat_type}, "date": date or tg_now(),
                                       "new_chat_member": {"status": status}})


def post_update(web, data, secret=None, raw=None):
    """POST /tg/notify с верным секретом (по умолчанию из токена бота)."""
    headers = {"X-Telegram-Bot-Api-Secret-Token": bot_mod.webhook_secret(TOKEN) if secret is None else secret}
    if raw is not None:
        return web.post("/tg/notify", content=raw, headers=dict(headers, **{"Content-Type": "application/json"}))
    return web.post("/tg/notify", json=data, headers=headers)


def restore_hold(db, reason="db_identity_changed"):
    """Запрет публикатора: база восстановлена из копии (reason="run_gap": простой). reason=None: запрета нет."""
    guard = db.get(PublisherGuard, 1)
    if guard is None:
        guard = PublisherGuard(id=1, db_identity=restore_guard.db_identity(db))
        db.add(guard)
    guard.hold_since, guard.hold_reason = (None, "") if reason is None else (datetime.now(UTC), reason)
    db.commit()
