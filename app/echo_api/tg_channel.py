"""Telegram-канал клиента и бот клиента (Issue #109, docs/TELEGRAM.md, раздел «Канал клиента»).

Клиент создает своего бота у @BotFather, добавляет его администратором своего канала с правом публиковать сообщения и
вводит в кабинете токен бота и канал. Бот на клиента, а не общий бот уведомлений: токен дает право писать только в
канал этого клиента, и клиент не может указать чужой канал (у общего бота, администратора многих каналов, это было бы
возможно). У бота клиента нет webhook, чужих обновлений он не получает.

Правила, как у доступа WordPress и репозитория сайта (решения 76, 131):
- сохраняется только доступ, проверка которого прошла (токен принят Telegram, канал найден и это канал, бот в нем
  администратор с правом публикации), иначе в базе ничего не меняется; сохраняет только владелец клиента с согласием;
- токен шифруется TOKEN_ENC_KEY (crypto.py), в AAD клиент, провайдер и числовой id канала: шифртекст не читается в
  чужой строке, подмена канала в базе не отправит токен в другой канал; перешифровка `rewrap_all`, проверка копии
  `backup_check` (вид `tg_token`);
- числовой id канала берется из ответа getChat, не из ввода: публичное имя канала может перейти другому владельцу;
- отключение стирает токен, имя бота и канал у нас; отозвать токен у Telegram может только клиент (@BotFather,
  /revoke), код этого не умеет, экран подключения обязан сказать об этом клиенту (B4.9, экрана пока нет);
- обращения к Telegram из кабинета не чаще раза в CHECK_INTERVAL секунд на клиента и не больше MAX_PARALLEL на процесс;
- токен не попадает в журналы, ответы API, журнал действий и исключения (redact).
"""
import re
import threading
from dataclasses import dataclass
from urllib.parse import urlsplit

from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from echo_api import crypto
from echo_api.models import AuditLog, Site, TgChannel, now
from echo_api.publishing.content import lock_client
from echo_api.telegram_publisher import OK, REJECTED, TOKEN_RE, TelegramApi, TelegramConfig

PROVIDER = "telegram"
# версия текста согласия из сборки кабинета (web/src/tgChannel.ts, появится с экраном подключения, B4.9): меняется
# вместе с текстом; сохранение с другой версией отклоняется (кабинет открыт со старым текстом), версия пишется в
# журнал. Экран берет версию из своей сборки, не из GET
CONSENT_VERSION = "2026-12-17.1"
CHECK_INTERVAL = 10
MAX_PARALLEL = 4
_SLOTS = threading.BoundedSemaphore(MAX_PARALLEL)
# проблемы, после которых доступ не годится до действия клиента (статус needs_action)
PERMANENT = frozenset({"token_invalid", "channel_not_found", "not_channel", "bot_not_admin", "no_post_right",
                       "bot_removed"})
_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]{4,31}$")
_NUMERIC = re.compile(r"^-100\d{6,15}$")


class InputError(ValueError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class Busy(Exception):
    """Слоты проверок заняты: 503 busy, к Telegram не обращались."""


class ConnectError(Exception):
    def __init__(self, code: str, status: int = 422):
        super().__init__(code)
        self.code, self.status = code, status


def normalize_token(raw) -> str:
    value = raw.strip() if isinstance(raw, str) else ""
    if not TOKEN_RE.fullmatch(value):
        raise InputError("bad_token")
    return value


def normalize_channel(raw) -> str:
    """`@имя`, `имя`, `https://t.me/имя` или числовой `-100...` (закрытый канал без имени). Ссылки-приглашения
    (`t.me/+...`, `joinchat`) и все остальное: InputError("channel"): по приглашению бот канал не найдет."""
    value = (raw or "").strip() if isinstance(raw, str) else ""
    if _NUMERIC.fullmatch(value):
        return value
    if value.lower().startswith(("https://", "http://", "t.me/", "telegram.me/")):
        if "://" not in value:
            value = "https://" + value
        parts = urlsplit(value)
        if parts.scheme != "https" or (parts.hostname or "").lower() not in ("t.me", "telegram.me", "www.t.me") \
                or parts.username or parts.password or parts.port or parts.query or parts.fragment:
            raise InputError("channel")
        segments = [s for s in parts.path.split("/") if s]
        if len(segments) != 1:
            raise InputError("channel")
        value = segments[0]
    value = value.lstrip("@")
    if not _NAME.fullmatch(value):
        raise InputError("channel")
    return "@" + value.lower()


def _aad_field(chat_id: str) -> str:
    return "token|%s" % chat_id


def _encrypt(client_id, chat_id: str, token: str) -> bytes:
    return crypto.encrypt(token, client_id, PROVIDER, _aad_field(chat_id))


def _decrypt(row: TgChannel) -> str:
    return crypto.decrypt(row.token_enc, row.client_id, PROVIDER, _aad_field(row.chat_id))


def get(db: Session, client_id, lock: bool = False) -> TgChannel | None:
    query = select(TgChannel).where(TgChannel.client_id == client_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return db.scalar(query)


def _audit(db: Session, client_id, user_id, action: str, role: str = "client", **detail) -> None:
    """Журнал клиента: без токена и его частей."""
    db.add(AuditLog(client_id=client_id, actor_user_id=user_id, actor_role=role, action=action, detail=detail))


def allow_call(db: Session, client_id) -> bool:
    """Одно обращение к Telegram из кабинета в CHECK_INTERVAL секунд на клиента.
    Строки нет: создается пустая (revoked)."""
    if get(db, client_id) is None:
        try:
            with db.begin_nested():
                db.add(TgChannel(client_id=client_id, status="revoked"))
        except IntegrityError:
            pass
    result = db.execute(
        update(TgChannel)
        .where(TgChannel.client_id == client_id,
               (TgChannel.last_check_at.is_(None))
               | (TgChannel.last_check_at < func.now() - text("interval '%d seconds'" % CHECK_INTERVAL)))
        .values(last_check_at=func.now()))
    db.commit()
    return result.rowcount == 1


@dataclass(frozen=True)
class Report:
    """Итог проверки: problem (код из TG_REASONS или None) и найденное. Токена здесь нет."""

    problem: str | None
    bot_username: str | None = None
    chat_id: str | None = None
    chat_username: str | None = None
    chat_title: str | None = None


def _clean(value) -> str | None:
    """Строка из ответа Telegram для записи в базу: без NUL (PostgreSQL его не хранит) и без управляющих знаков."""
    if not isinstance(value, str):
        return None
    return "".join(ch for ch in value if ch >= " " and ch != "\x7f")[:256] or None


def _fail(reply) -> str:
    """Причина по неуспешному ответу: отказ 401 это токен, остальные отказы разбирает вызывающий; сеть и неясное это
    временный сбой (статус не меняется)."""
    if reply.kind == REJECTED and reply.code == 401:
        return "token_invalid"
    return "network" if reply.kind != REJECTED else "unexpected"


class Checker:
    """Проверка запросами к Bot API. Тесты подменяют transport (поддельный Telegram)."""

    def __init__(self, transport=None):
        self._transport = transport

    def check(self, token: str, channel: str) -> Report:
        if not _SLOTS.acquire(blocking=False):
            raise Busy()
        try:
            api = TelegramApi(TelegramConfig(token), self._transport)
            me = api.call("getMe", {})
            if me.kind != OK or not isinstance(me.result, dict) or not isinstance(me.result.get("id"), int):
                return Report(_fail(me) if me.kind != OK else "unexpected")
            bot_id, bot_name = me.result["id"], me.result.get("username")
            if not me.result.get("is_bot") or not isinstance(bot_name, str):
                return Report("unexpected")
            chat = api.call("getChat", {"chat_id": channel})
            if chat.kind != OK:
                problem = _fail(chat)
                # 400 «chat not found», 403: бот канал не видит (не добавлен, исключен) или такого канала нет
                return Report("channel_not_found" if problem == "unexpected" else problem, bot_username=bot_name)
            info = chat.result if isinstance(chat.result, dict) else {}
            chat_id = info.get("id")
            if not isinstance(chat_id, int) or isinstance(chat_id, bool):
                return Report("unexpected", bot_username=bot_name)
            if info.get("type") != "channel":  # группа, супергруппа или личный чат: публикуем только в канал
                return Report("not_channel", bot_username=bot_name)
            if not _NUMERIC.fullmatch(str(chat_id)):
                return Report("unexpected", bot_username=bot_name)
            username = _clean(info.get("username"))
            title = _clean(info.get("title"))
            found = dict(bot_username=_clean(bot_name), chat_id=str(chat_id), chat_username=username,
                         chat_title=title)
            member = api.call("getChatMember", {"chat_id": chat_id, "user_id": bot_id})
            if member.kind != OK:
                problem = _fail(member)
                return Report("bot_not_admin" if problem == "unexpected" else problem, **found)
            data = member.result if isinstance(member.result, dict) else {}
            if data.get("status") != "administrator":
                return Report("bot_not_admin", **found)
            if data.get("can_post_messages") is not True:
                return Report("no_post_right", **found)
            return Report(None, **found)
        finally:
            _SLOTS.release()


def get_checker() -> Checker:
    return Checker()


def connect(db: Session, checker: Checker, client_id, user_id, token_raw, channel_raw, *, consent: bool,
            consent_version: str | None = None, limit: bool = True) -> TgChannel:
    """Проверить бота и канал и сохранить токен зашифрованным. Непроверенное не сохраняется. ConnectError при отказе.
    Канал занят другим клиентом: `channel_taken` (один канал у одного клиента, иначе два клиента делили бы канал)."""
    if not consent:
        raise ConnectError("consent_required")
    if consent_version is not None and consent_version != CONSENT_VERSION:
        raise ConnectError("consent_outdated", 409)  # клиент согласился с другим текстом: кабинет перезагрузить
    try:
        token, channel = normalize_token(token_raw), normalize_channel(channel_raw)
    except InputError as e:
        raise ConnectError(e.code) from None
    if limit and not allow_call(db, client_id):
        raise ConnectError("rate_limited", 429)
    try:
        report = checker.check(token, channel)
    except Busy:
        raise ConnectError("busy", 503) from None
    if report.problem is not None:
        raise ConnectError(report.problem)
    lock_client(db, client_id)
    _release_stale(db, client_id, report.chat_id)
    taken = db.scalar(select(func.count()).select_from(TgChannel).where(
        TgChannel.chat_id == report.chat_id, TgChannel.client_id != client_id, TgChannel.status != "revoked"))
    if taken:
        db.rollback()
        raise ConnectError("channel_taken", 409)
    row = get(db, client_id, lock=True)
    if row is None:
        row = TgChannel(client_id=client_id, status="revoked")
        db.add(row)
    replaced = row.status != "revoked"
    same_channel = row.chat_id == report.chat_id
    row.token_enc = _encrypt(client_id, report.chat_id, token)
    row.token_last4 = token[-4:]
    row.bot_username, row.chat_id = report.bot_username, report.chat_id
    row.chat_username, row.chat_title = report.chat_username, report.chat_title
    row.status, row.reason = "active", None
    row.created_by = user_id
    row.created_at = row.updated_at = row.checked_at = now()
    row.revoked_at = None
    row.autopost_since = None
    row.autopost_site_url = None
    _audit(db, client_id, user_id, "tg.connect", replaced=replaced, same_channel=same_channel,
           consent_version=consent_version)
    try:
        db.commit()
    except IntegrityError:  # два клиента одновременно заняли один канал: последний рубеж, уникальный индекс chat_id
        db.rollback()
        raise ConnectError("channel_taken", 409) from None
    return row


def _release_stale(db: Session, client_id, chat_id: str) -> None:
    """Канал держит чужая строка в needs_action (бот того клиента исключен или лишен права, токен отозван): публиковать
    туда тот клиент не может, а новый законный владелец не должен вечно получать channel_taken. Новый клиент прошел
    проверку: его бот администратор этого канала. Чужая строка стирается как отключенная (reason channel_released), ее
    клиент подключит канал заново, если он снова его. Активные строки не трогаем: там бот администратор, спорит два
    живых подключения. Без commit: вместе с сохранением нового доступа."""
    others = db.scalars(select(TgChannel).where(
        TgChannel.chat_id == chat_id, TgChannel.client_id != client_id, TgChannel.status == "needs_action")
        .with_for_update()).all()
    for other in others:
        db.execute(update(TgChannel).where(TgChannel.id == other.id).values(
            status="revoked", reason="channel_released", token_enc=None, token_last4=None, bot_username=None,
            chat_id=None, chat_username=None, chat_title=None, autopost_since=None, autopost_site_url=None,
            revoked_at=now(), updated_at=now()))
        _audit(db, other.client_id, None, "tg.disconnect", role="system", reason="channel_released")


def recheck(db: Session, checker: Checker, client_id, user_id) -> tuple[TgChannel, str | None]:
    """Повторная проверка сохраненного доступа (кнопка «Проверить»). Возвращает (строка, временный сбой): сбой сети
    (`network`, `unexpected`) статус не меняет и возвращается отдельно. Негодный доступ (токен отозван, бот исключен
    или лишен права) переводит строку в needs_action с причиной, годный возвращает active. Итог пишется условным
    UPDATE, только если в строке все тот же токен. ConnectError: not_connected 409, rate_limited 429, reconnect_needed
    409 (токен не читается), busy 503; KeyUnavailable идет наружу."""
    row = get(db, client_id)
    if row is None or row.status == "revoked":
        raise ConnectError("not_connected", 409)
    if not allow_call(db, client_id):
        raise ConnectError("rate_limited", 429)
    row = get(db, client_id, lock=True)
    if row is None or row.status == "revoked":
        db.rollback()
        raise ConnectError("not_connected", 409)
    used, chat_id = row.token_enc, row.chat_id
    try:
        token = _decrypt(row)
    except crypto.KeyUnavailable:
        db.rollback()
        raise
    except crypto.CryptoError:
        db.rollback()
        raise ConnectError("reconnect_needed", 409) from None
    db.rollback()  # блокировку строки не держим на время обращения к Telegram
    try:
        report = checker.check(token, chat_id)
    except Busy:
        raise ConnectError("busy", 503) from None
    values = {"checked_at": now()}
    transient = None
    if report.problem is None:
        values.update(status="active", reason=None, bot_username=report.bot_username,
                      chat_username=report.chat_username, chat_title=report.chat_title, updated_at=now())
    elif report.problem in PERMANENT:
        values.update(status="needs_action", reason=report.problem, updated_at=now())
    else:
        transient = report.problem
    db.execute(update(TgChannel).where(TgChannel.id == row.id, TgChannel.status != "revoked",
                                       TgChannel.token_enc == used).values(**values))
    _audit(db, client_id, user_id, "tg.check", problem=report.problem)
    db.commit()
    db.refresh(row)
    return row, transient


def mark_problem(db: Session, client_id, chat_id: str, reason: str) -> bool:
    """Публикатор получил отказ Telegram (токен отозван, бот исключен или лишен права): needs_action, если в строке тот
    же канал. Строки публикаций при этом не трогаются: публикатор ждет, пока клиент не починит доступ."""
    if reason not in PERMANENT:
        return False
    done = db.execute(update(TgChannel).where(TgChannel.client_id == client_id, TgChannel.status == "active",
                                              TgChannel.chat_id == chat_id)
                      .values(status="needs_action", reason=reason, updated_at=now())).rowcount
    if done:
        _audit(db, client_id, None, "tg.needs_action", role="system", reason=reason)
    db.commit()
    return bool(done)


def revoke(db: Session, client_id, user_id, reason: str = "client") -> bool:
    """Стереть доступ у нас. True, если он был. Под блокировкой строки: два отключения подряд дают одно «был»."""
    lock_client(db, client_id)
    row = get(db, client_id, lock=True)
    if row is None or row.status == "revoked":
        db.rollback()
        return False
    db.execute(update(TgChannel).where(TgChannel.id == row.id).values(
        status="revoked", reason=reason, token_enc=None, token_last4=None, bot_username=None, chat_id=None,
        chat_username=None, chat_title=None, autopost_since=None, autopost_site_url=None,
        revoked_at=now(), updated_at=now()))
    _audit(db, client_id, user_id, "tg.disconnect", reason=reason)
    db.commit()
    return True


@dataclass(frozen=True)
class Loaded:
    token: str
    chat_id: str


def state(db: Session, client_id) -> str:
    """none (нет доступа), active, needs_action."""
    row = get(db, client_id)
    if row is None or row.status == "revoked":
        return "none"
    return "active" if row.status == "active" else "needs_action"


def load(db: Session, client_id) -> Loaded | None:
    """Для публикатора: действующий доступ, иначе None. CryptoError и KeyUnavailable идут наружу (сбой ключа не
    выдается за «нет доступа»)."""
    row = get(db, client_id)
    if row is None or row.status != "active":
        return None
    return Loaded(_decrypt(row), row.chat_id)


def rewrap_all(db: Session) -> tuple[int, int]:
    """После смены TOKEN_ENC_KEY: перешифровать токены новым ключом."""
    done = unreadable = 0
    for row in db.scalars(select(TgChannel).where(TgChannel.token_enc.is_not(None)).with_for_update()):
        field = _aad_field(row.chat_id)
        try:
            if crypto.needs_rewrap(row.token_enc, row.client_id, PROVIDER, field):
                row.token_enc = crypto.encrypt(_decrypt(row), row.client_id, PROVIDER, field)
                done += 1
        except crypto.KeyUnavailable:
            db.rollback()
            raise
        except crypto.CryptoError:
            unreadable += 1
    db.commit()
    return done, unreadable


def _iso(value):
    return value.isoformat() if value is not None else None


def on_site_changed(db: Session, client_id, user_id) -> None:
    """Смена сайта не должна переносить разрешение даже при последующем возврате адреса."""
    row = get(db, client_id, lock=True)
    if row and row.autopost_since is not None:
        row.autopost_since = row.autopost_site_url = None
        row.updated_at = now()
        _audit(db, client_id, user_id, "tg.autopost", enabled=False, reason="site_changed")


def connection_version(row: TgChannel) -> str:
    return f"{row.id}:{row.created_at.isoformat()}:{row.updated_at.isoformat()}"


def set_autopost(db: Session, client_id, user_id, enabled: bool, version: str) -> TgChannel:
    lock_client(db, client_id)
    site_url = (db.scalar(select(Site.url).where(Site.client_id == client_id).with_for_update(read=True))
                if enabled else None)
    row = get(db, client_id, lock=True)
    if row is None or row.status == "revoked" or (enabled and row.status != "active"):
        db.rollback()
        raise ConnectError("not_connected", 409)
    if connection_version(row) != version:
        db.rollback()
        raise ConnectError("connection_changed", 409)
    from echo_api import service_hold

    if enabled and service_hold.is_held(db, client_id, service_hold.FULL):
        db.rollback()
        raise ConnectError("service_hold", 409)
    if enabled and not site_url:
        db.rollback()
        raise ConnectError("site_missing", 409)
    if enabled and row.autopost_since is not None and row.autopost_site_url != site_url:
        db.rollback()
        raise ConnectError("site_changed", 409)
    if (row.autopost_since is not None) != enabled:
        stamp = now()
        row.autopost_since = stamp if enabled else None
        row.autopost_site_url = site_url
        row.updated_at = stamp
        _audit(db, client_id, user_id, "tg.autopost", enabled=enabled)
    db.commit()
    return row


def view(row: TgChannel | None) -> dict:
    """Для кабинета: без токена, только маска. Числового id канала тоже нет: клиенту он не нужен."""
    if row is None or row.status == "revoked":
        return {"status": "none", "reason": row.reason if row is not None else None,
                "consent_version": CONSENT_VERSION}
    return {"status": row.status, "reason": row.reason, "bot": row.bot_username,
            "token_mask": "…" + (row.token_last4 or ""), "channel": row.chat_username,
            "channel_title": row.chat_title, "checked_at": _iso(row.checked_at), "consent_version": CONSENT_VERSION,
            "autopost_enabled": row.status == "active" and row.autopost_since is not None,
            "connection_version": connection_version(row)}
