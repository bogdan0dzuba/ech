"""Telegram-канал клиента через общего бота Echo AI (Issue #109, #817, docs/TELEGRAM.md, раздел «Канал клиента»).

Один бот на всех (бот уведомлений, platform_secret, notify/bot.py). Клиент добавляет его администратором своего канала с
правом публиковать сообщения и публикует в канале одноразовый код из кабинета. Токенов клиент не вводит.

Общий бот администратор многих каналов, поэтому главное правило здесь одно: канал получает только тот клиент, чей код в
этом канале опубликовали.
- код 128 бит, в базе только sha256, срок 30 минут, гасится один раз условным UPDATE; приходит он обновлением
  `channel_post` в webhook (notify/webhook.py), id канала берется оттуда, ввести его руками нельзя;
- код виден подписчикам, и его мог успеть опубликовать у себя посторонний. Поэтому найденный канал не подключается сам:
  владелец клиента видит его имя и подтверждает (`confirm`), сервер проверяет getChat и getChatMember;
- бота убрали из канала: доступ needs_action, и кнопкой «Проверить» он не возвращается, нужен новый код. Канал мог
  сменить владельца, а бота туда мог вернуть уже другой клиент (RESTORABLE);
- один канал у одного клиента (`channel_taken`); чужая строка в needs_action уступает канал тому, кто доказал владение;
- бота платформы заменили или удалили: все каналы needs_action (`bot_changed`), прежний бот в них был, нового нет;
- обращения к Telegram из кабинета не чаще раза в CHECK_INTERVAL секунд на клиента и не больше MAX_PARALLEL на процесс;
- ни код, ни токен бота не попадают в журналы и журнал действий; токена нет и в ответах API.
"""
import hashlib
import re
import secrets
import threading
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from echo_api import auth_service as svc
from echo_api import shown_version
from echo_api.models import AppUser, AuditLog, BankFeed, Client, NotifyChat, Site, TgChannel, now
from echo_api.notify import bot as platform_bot
from echo_api.publishing import crosspost
from echo_api.publishing.content import lock_clients
from echo_api.telegram_publisher import OK, REJECTED, TelegramApi, TelegramConfig

# версия текста согласия из сборки кабинета (web/src/tgChannel.ts): меняется вместе с текстом; подтверждение с другой
# версией отклоняется (кабинет открыт со старым текстом), версия пишется в журнал. Экран берет ее из своей сборки
CONSENT_VERSION = "2026-12-21.1"
CODE_PREFIX = "kanal-"
CODE_TTL = timedelta(minutes=30)
CODE_INTERVAL = timedelta(seconds=5)  # новый код не чаще: журнал клиента не растет от частых нажатий
CHECK_INTERVAL = 10
MAX_PARALLEL = 4
_SLOTS = threading.BoundedSemaphore(MAX_PARALLEL)
# проблемы, после которых доступ не годится до действия клиента (статус needs_action). Отказ токену (token_invalid) сюда
# не входит: бот общий, клиент тут ни при чем
PERMANENT = frozenset({"channel_not_found", "not_channel", "bot_not_admin", "no_post_right", "bot_removed"})
# после чего годная проверка возвращает active: бот из канала не уходил, право выдал тот же канал
RESTORABLE = frozenset({"no_post_right"})
_CODE = re.compile(re.escape(CODE_PREFIX) + r"[A-Za-z0-9_-]{22}")
_NUMERIC = re.compile(r"^-100\d{6,15}$")


class Busy(Exception):
    """Слоты проверок заняты: 503 busy, к Telegram не обращались."""


class ConnectError(Exception):
    def __init__(self, code: str, status: int = 422):
        super().__init__(code)
        self.code, self.status = code, status


def _hash(code: str) -> bytes:
    return hashlib.sha256(code.encode("utf-8")).digest()


def get(db: Session, client_id, lock: bool = False) -> TgChannel | None:
    query = select(TgChannel).where(TgChannel.client_id == client_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return db.scalar(query)


def _audit(db: Session, client_id, user_id, action: str, role: str = "client", **detail) -> None:
    """Журнал клиента: без кода, токена и id канала."""
    db.add(AuditLog(client_id=client_id, actor_user_id=user_id, actor_role=role, action=action, detail=detail))


def _ensure(db: Session, client_id) -> None:
    """Строка клиента есть всегда, когда с ней работаем: пустая (revoked), если канала еще не было."""
    if get(db, client_id) is None:
        try:
            with db.begin_nested():
                db.add(TgChannel(client_id=client_id, status="revoked"))
        except IntegrityError:
            pass


def allow_call(db: Session, client_id) -> bool:
    """Одно обращение к Telegram из кабинета в CHECK_INTERVAL секунд на клиента."""
    _ensure(db, client_id)
    result = db.execute(
        update(TgChannel)
        .where(TgChannel.client_id == client_id,
               (TgChannel.last_check_at.is_(None))
               | (TgChannel.last_check_at < func.now() - text("interval '%d seconds'" % CHECK_INTERVAL)))
        .values(last_check_at=func.now()))
    db.commit()
    return result.rowcount == 1


# ---------- проверка канала запросами к Bot API ----------


@dataclass(frozen=True)
class Report:
    """Итог проверки: problem (код из TG_REASONS или None) и найденное."""

    problem: str | None
    chat_id: str | None = None
    chat_username: str | None = None
    chat_title: str | None = None


def _clean(value, limit: int = 256) -> str | None:
    """Строка от Telegram для записи в базу и показа владельцу: без NUL и суррогатов (PostgreSQL их не хранит), без
    управляющих и невидимых знаков (смена направления, нулевая ширина): по названию отличают свой канал от чужого."""
    if not isinstance(value, str):
        return None
    shown = "".join(ch for ch in value if unicodedata.category(ch) not in ("Cc", "Cf", "Cs", "Co", "Zl", "Zp"))
    return shown[:limit].strip() or None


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

    def check(self, token: str, chat_id: str) -> Report:
        if not _SLOTS.acquire(blocking=False):
            raise Busy()
        try:
            api = TelegramApi(TelegramConfig(token), self._transport)
            chat = api.call("getChat", {"chat_id": chat_id})
            if chat.kind != OK:
                problem = _fail(chat)
                # 400 «chat not found», 403: бот канал не видит (не добавлен, исключен) или такого канала нет
                return Report("channel_not_found" if problem == "unexpected" else problem)
            info = chat.result if isinstance(chat.result, dict) else {}
            if str(info.get("id")) != chat_id:
                return Report("unexpected")
            if info.get("type") != "channel":  # группа, супергруппа или личный чат: публикуем только в канал
                return Report("not_channel")
            found = dict(chat_id=chat_id, chat_username=_clean(info.get("username"), 64),
                         chat_title=_clean(info.get("title")))
            # id бота это часть токена до двоеточия (формат проверен при сохранении, TOKEN_RE)
            member = api.call("getChatMember", {"chat_id": chat_id, "user_id": int(token.split(":", 1)[0])})
            if member.kind != OK:
                problem = _fail(member)
                return Report("bot_not_admin" if problem == "unexpected" else problem, **found)
            data = member.result if isinstance(member.result, dict) else {}
            return Report(_member_problem(data), **found)
        finally:
            _SLOTS.release()


def _member_problem(member: dict) -> str | None:
    """Чего боту не хватает в канале (объект ChatMember), None: публиковать может."""
    if member.get("status") != "administrator":
        return "bot_not_admin"
    return None if member.get("can_post_messages") is True else "no_post_right"


def get_checker() -> Checker:
    return Checker()


# ---------- подключение: код, пост в канале, подтверждение ----------


def _ready_bot(db: Session):
    """Бот платформы, который принимает обновления (webhook установлен), иначе None: код некому было бы принять."""
    row = platform_bot.get_row(db)
    return row if row is not None and row.model and row.status == "ok" else None


def _platform_token(db: Session) -> str | None:
    """Токен общего бота или None (бот не настроен). Не печатать. CryptoError и KeyUnavailable идут наружу."""
    row = platform_bot.get_row(db)
    return platform_bot.open_token(row) if row is not None else None


def _still_owner(db: Session, client_id, user_id, link_valid=None) -> None:
    """Проект передали другому сотруднику, пока запрос ждал Telegram или блокировку (решение 1263): прежнему ни кода, ни
    подключения. Вызывать до блокировки строк tg_channel: передача берет их последними. link_valid: канал подключает
    клиент по ссылке этого сотрудника (access_telegram), ссылка тоже должна действовать."""
    if not svc.lock_owner(db, user_id, client_id):
        db.rollback()
        raise ConnectError("owner_only", 403)
    if link_valid is not None and not link_valid(db):
        db.rollback()
        raise ConnectError("invalid_link", 410)


def _lock_parents(db: Session, client_ids, user_id=None) -> None:
    """Строки, на которые сошлется журнал: человек, затем клиенты. Вызывать до блокировки строк tg_channel. Смена адреса
    сайта (put_site) держит их и ждет строку канала (drop_code): в другом порядке мы ждали бы друг друга (#1433).
    Блокировка та же, что берет внешний ключ, поэтому чужие записи о клиенте ее не ждут."""
    if user_id is not None:
        db.execute(select(AppUser.id).where(AppUser.id == user_id).with_for_update(read=True, key_share=True))
    db.execute(select(Client.id).where(Client.id.in_(client_ids)).order_by(Client.id)
               .with_for_update(read=True, key_share=True))


def _keep_active(db: Session, row: TgChannel, link_valid) -> None:
    """По ссылке работающий канал не меняют: он мог ожить, пока отвечал Telegram. row под блокировкой."""
    if link_valid is not None and row.status == "active":
        db.rollback()
        raise ConnectError("already_connected", 409)


def drop_code(db: Session, client_id) -> None:
    """Проект передали или сменили адрес сайта: выданный код и найденный, но не подтвержденный канал гаснут,
    подключенный остается. Фиксирует вызывающий."""
    db.execute(update(TgChannel).where(TgChannel.client_id == client_id, TgChannel.code_expires_at.is_not(None))
               .values(**_NO_CODE))


def issue_code(db: Session, client_id, user_id, link_valid=None) -> str:
    """Новый одноразовый код. Прежний код и найденный по нему канал гаснут, действующее подключение остается.
    link_valid: код просит клиент по ссылке сотрудника user_id, в журнале автора нет, есть отметка by_link."""
    if _ready_bot(db) is None:
        raise ConnectError("bot_unavailable", 409)
    _still_owner(db, client_id, user_id, link_valid)
    _ensure(db, client_id)
    row = get(db, client_id, lock=True)
    _keep_active(db, row, link_valid)
    moment = now()
    if row.code_expires_at is not None and row.code_sha256 is not None \
            and row.code_expires_at > moment + CODE_TTL - CODE_INTERVAL:
        db.rollback()
        raise ConnectError("rate_limited", 429)
    code = CODE_PREFIX + secrets.token_urlsafe(16)
    row.code_sha256, row.code_expires_at = _hash(code), moment + CODE_TTL
    row.found_chat_id = row.found_username = row.found_title = row.found_at = None
    by_link = link_valid is not None
    _audit(db, client_id, None if by_link else user_id, "tg.code", by_link=by_link)
    db.commit()
    return code


def code_in(text_value) -> str | None:
    """Код подключения канала в посте: пост целиком это код (с `/start ` перед ним тоже)."""
    value = text_value.strip() if isinstance(text_value, str) else ""
    value = value.removeprefix("/start ").strip()
    return value if _CODE.fullmatch(value) else None


def redeem(db: Session, code: str, tg_chat_id: int, title, username) -> bool:
    """Webhook: код опубликован в канале. Запоминаем канал и ждем подтверждения владельца. Фиксирует вызывающий."""
    chat_id = str(tg_chat_id)
    if not _NUMERIC.fullmatch(chat_id):
        return False
    _lock_parents(db, select(TgChannel.client_id).where(TgChannel.code_sha256 == _hash(code)))
    moment = now()
    client_id = db.scalar(update(TgChannel)
                          .where(TgChannel.code_sha256 == _hash(code), TgChannel.code_expires_at > moment)
                          .values(code_sha256=None, code_expires_at=moment + CODE_TTL, found_chat_id=chat_id,
                                  found_title=_clean(title), found_username=_clean(username, 64), found_at=moment)
                          .returning(TgChannel.client_id))
    if client_id is None:
        return False
    _audit(db, client_id, None, "tg.found", role="system")
    return True


def _found(row: TgChannel | None, found_at: str) -> str | None:
    """id найденного канала, если владелец подтверждает именно то, что видел: другой код мог найти другой канал."""
    if row is None or row.found_chat_id is None or row.code_expires_at <= now() or _iso(row.found_at) != found_at:
        return None
    return row.found_chat_id


def confirm(db: Session, checker: Checker, client_id, user_id, found_at: str, *, consent: bool,
            consent_version: str, link_valid=None) -> TgChannel:
    """Владелец подтвердил найденный канал: проверить права бота и подключить. Без прав ничего не сохраняется, найденный
    канал остается до срока кода: клиент выдаст право и подтвердит снова. link_valid: как у issue_code."""
    if not consent:
        raise ConnectError("consent_required")
    if consent_version != CONSENT_VERSION:
        raise ConnectError("consent_outdated", 409)  # клиент согласился с другим текстом: кабинет перезагрузить
    chat_id = _found(get(db, client_id), found_at)
    if chat_id is None:
        raise ConnectError("code_expired", 409)
    bot = _ready_bot(db)
    if bot is None:
        raise ConnectError("bot_unavailable", 409)
    bot_name, token = bot.model.lstrip("@"), platform_bot.open_token(bot)
    if not allow_call(db, client_id):
        raise ConnectError("rate_limited", 429)
    asked_at = now()
    try:
        report = checker.check(token, chat_id)
    except Busy:
        raise ConnectError("busy", 503) from None
    if report.problem is not None:
        raise _refusal(report.problem)
    # канал может перейти от прежнего держателя (_release_stale): его замок и строка нужны тоже
    holders = db.scalars(select(TgChannel.client_id).where(TgChannel.chat_id == chat_id)).all()
    crosspost.lock_change(db, [client_id, *holders], user_id)
    _still_owner(db, client_id, user_id, link_valid)
    by_link = link_valid is not None
    if by_link:
        user_id = None  # разрешение дал клиент по ссылке, а не сотрудник, который ее выпустил
    _lock_parents(db, holders)
    # свою строку и строку, которая держит этот канал, берем одним запросом в порядке id: два клиента, которые меняются
    # каналами одновременно, иначе ждали бы друг друга (взаимная блокировка)
    db.execute(select(TgChannel.id).where((TgChannel.client_id == client_id) | (TgChannel.chat_id == chat_id))
               .order_by(TgChannel.id).with_for_update())
    _release_stale(db, client_id, chat_id)
    taken = db.scalar(select(func.count()).select_from(TgChannel).where(
        TgChannel.chat_id == chat_id, TgChannel.client_id != client_id))
    if taken:
        db.rollback()
        raise ConnectError("channel_taken", 409)
    row = get(db, client_id, lock=True)
    _keep_active(db, row, link_valid)
    if row is None or _found(row, found_at) != chat_id:  # тем временем новый код или другая вкладка
        db.rollback()
        raise ConnectError("code_expired", 409)
    if row.chat_id == chat_id and row.status == "needs_action" and row.reason and row.updated_at >= asked_at:
        db.rollback()  # пока Telegram отвечал, пришла весть о потере доступа: найденный канал ждет, подтвердят снова
        raise ConnectError(row.reason)
    replaced, same_channel = row.status != "revoked", row.chat_id == chat_id
    row.bot_username, row.chat_id = bot_name, chat_id
    row.chat_username, row.chat_title = report.chat_username, report.chat_title
    row.status, row.reason = "active", None
    row.created_by = user_id
    row.created_at = row.updated_at = now()
    row.checked_at = asked_at
    row.revoked_at = None
    for name, value in {**_NO_CODE, **_NO_TOKEN}.items():
        setattr(row, name, value)
    _audit(db, client_id, user_id, "tg.connect", replaced=replaced, same_channel=same_channel,
           consent_version=consent_version, by_link=by_link)
    try:  # запись строки канала уходит в базу уже на первом запросе grant, поэтому и он под защитой
        crosspost.grant(db, client_id, "tg", chat_id, user_id=user_id, now=now())  # подтверждение и есть разрешение
        db.commit()
    except IntegrityError:  # два клиента одновременно заняли один канал: последний рубеж, уникальный индекс chat_id
        db.rollback()
        raise ConnectError("channel_taken", 409) from None
    return row


_NO_CODE = {"code_sha256": None, "code_expires_at": None, "found_chat_id": None, "found_username": None,
            "found_title": None, "found_at": None}
_NO_TOKEN = {"token_enc": None, "token_last4": None}  # остаток решения 810: свой бот клиента больше не нужен
_ERASED = {**_NO_TOKEN, "bot_username": None, "chat_id": None, "chat_username": None, "chat_title": None}


def _refusal(problem: str) -> ConnectError:
    """Отказ токену общего бота это сбой у нас: клиенту нечего исправлять."""
    return ConnectError("bot_unavailable", 409) if problem == "token_invalid" else ConnectError(problem)


def _release_stale(db: Session, client_id, chat_id: str) -> None:
    """Канал держит чужая строка в needs_action (бота оттуда убирали или лишали права): публиковать туда тот клиент не
    может, а владелец, чей код только что опубликован в канале, не должен вечно получать channel_taken. Чужая строка
    стирается как отключенная (reason channel_released). Активные строки не трогаем: чтобы забрать канал у действующего
    подключения, владелец убирает бота из канала и добавляет заново. Без commit: вместе с новым доступом."""
    others = db.scalars(select(TgChannel).where(
        TgChannel.chat_id == chat_id, TgChannel.client_id != client_id, TgChannel.status == "needs_action")
        .with_for_update()).all()
    if others:
        lock_clients(db, [client_id, *(o.client_id for o in others)])
    for other in others:
        db.execute(update(TgChannel).where(TgChannel.id == other.id).values(
            status="revoked", reason="channel_released", revoked_at=now(), updated_at=now(), **_ERASED))
        _audit(db, other.client_id, None, "tg.disconnect", role="system", reason="channel_released")
        crosspost.revoke(db, other.client_id, "tg", user_id=None, now=now(), role="system")


# ---------- действующее подключение ----------


def recheck(db: Session, checker: Checker, client_id, user_id) -> tuple[TgChannel, str | None]:
    """Кнопка «Проверить». Возвращает (строка, временный сбой): сбой сети статус не меняет и возвращается отдельно.
    needs_action возвращается в active только из RESTORABLE, иначе `reconnect_needed`: нужен новый код."""
    row = get(db, client_id)
    if row is None or row.status == "revoked":
        raise ConnectError("not_connected", 409)
    if row.status == "needs_action" and row.reason not in RESTORABLE:
        raise ConnectError("reconnect_needed", 409)
    row_id, used, connected_at, seen = row.id, row.chat_id, row.created_at, row.updated_at
    token = _platform_token(db)
    if token is None:
        raise ConnectError("bot_unavailable", 409)
    if not allow_call(db, client_id):
        raise ConnectError("rate_limited", 429)
    for _ in range(2):
        asked_at = now()
        try:
            report = checker.check(token, used)
        except Busy:
            raise ConnectError("busy", 503) from None
        if report.problem == "token_invalid":
            raise _refusal(report.problem)
        if report.problem is not None and report.problem not in PERMANENT:
            break  # временный сбой: о правах ничего не узнали, дата последней проверки прежняя
        values = {"checked_at": asked_at, "updated_at": now(), "status": "needs_action", "reason": report.problem}
        if report.problem is None:
            values.update(status="active", chat_username=report.chat_username, chat_title=report.chat_title)
        _lock_parents(db, [client_id], user_id)
        # пока шла проверка, канал могли переподключить, отключить или webhook узнал, что бота убрали: их итог сильнее
        if db.scalar(update(TgChannel).where(TgChannel.id == row_id, TgChannel.chat_id == used,
                                             TgChannel.created_at == connected_at, TgChannel.updated_at == seen)
                     .values(**values).returning(TgChannel.id)) is not None:
            break
        db.rollback()
        fresh = get(db, client_id)
        if fresh is None:  # клиента удалили, пока шла проверка
            raise ConnectError("not_connected", 409)
        row = fresh
        # пришла весть о праве публиковать или другая проверка успела раньше: чей ответ новее, неизвестно, спрашиваем
        # Telegram еще раз. Подключение уже другое или снять его причину проверка не может: наш ответ не о нем
        if row.created_at != connected_at or not (row.status == "active" or row.reason in RESTORABLE):
            break
        seen = row.updated_at
        db.rollback()
    _audit(db, client_id, user_id, "tg.check", problem=report.problem)
    db.commit()
    db.refresh(row)
    return row, report.problem if report.problem not in PERMANENT else None


def _proved_at(reason: str):
    """С какого момента известно обратное причине отказа. Право публиковать подтверждает любая удачная проверка. Бота
    убирали: подтверждает только новый код, проверка его возвращения в канал не доказывает (RESTORABLE); отсчет от
    ответа Telegram при подключении, а не от записи строки. LEAST пустое значение пропускает."""
    return (func.coalesce(TgChannel.checked_at, TgChannel.created_at) if reason in RESTORABLE
            else func.least(TgChannel.created_at, TgChannel.checked_at))


def mark_problem(db: Session, client_id, chat_id: str, reason: str, sent_at: datetime) -> bool:
    """Публикатор получил отказ Telegram (бот исключен или лишен права): needs_action, если в строке тот же канал.
    sent_at: когда начата отправка. Канал с тех пор подключили заново или право проверили: отказ уже не о нем.
    Строки публикаций при этом не трогаются: публикатор ждет, пока клиент не починит доступ."""
    if reason not in PERMANENT:
        return False
    _lock_parents(db, [client_id])
    done = db.execute(update(TgChannel).where(TgChannel.client_id == client_id, TgChannel.status == "active",
                                              TgChannel.chat_id == chat_id, _proved_at(reason) <= sent_at)
                      .values(status="needs_action", reason=reason, updated_at=now())).rowcount
    if done:
        _audit(db, client_id, None, "tg.needs_action", role="system", reason=reason)
    db.commit()
    return bool(done)


def on_bot_member(db: Session, tg_chat_id: int, member: dict, since: datetime) -> None:
    """Webhook: у бота изменились права в канале. Запоздавшее событие не гасит подключение, сделанное позже него, а
    «нет права публиковать» и право, которое позже него подтвердила проверка (`_proved_at`).
    Обе причины записываются и поверх «нет права публиковать»: после «бота убрали» нужен новый код, а повторное «нет
    права» двигает updated_at, и проверка, которая сейчас идет, спросит еще раз. Фиксирует вызывающий."""
    problem = _member_problem(member)
    if problem is None:
        return  # право вернули: подключение оживит проверка из кабинета
    reason = "no_post_right" if problem == "no_post_right" else "bot_removed"
    _lock_parents(db, select(TgChannel.client_id).where(TgChannel.chat_id == str(tg_chat_id)))
    stands = (TgChannel.status == "active") | TgChannel.reason.in_(RESTORABLE)
    client_id = db.scalar(update(TgChannel).where(TgChannel.chat_id == str(tg_chat_id), stands,
                                                  _proved_at(reason) < since + timedelta(seconds=1))
                          .values(status="needs_action", reason=reason, updated_at=now())
                          .returning(TgChannel.client_id))
    if client_id is not None:
        _audit(db, client_id, None, "tg.needs_action", role="system", reason=reason)


def bot_changed(db: Session, user_id=None) -> int:
    """Бота платформы заменили другим или удалили: каналы ждут, пока клиенты не добавят нового. Коды, выданные для
    прежнего бота, гаснут. user_id: кто меняет бота, вызывающий еще сошлется на него. Возвращает число каналов.
    Фиксирует вызывающий."""
    _lock_parents(db, select(TgChannel.client_id), user_id)
    db.execute(update(TgChannel).where(TgChannel.code_expires_at.is_not(None)).values(**_NO_CODE))
    clients = db.scalars(update(TgChannel).where(TgChannel.status != "revoked")
                         .values(status="needs_action", reason="bot_changed", updated_at=now())
                         .returning(TgChannel.client_id)).all()
    for client_id in clients:
        _audit(db, client_id, None, "tg.needs_action", role="system", reason="bot_changed")
    return len(clients)


def revoke(db: Session, client_id, user_id, reason: str = "client", expected: str | None = None) -> bool:
    """Стереть подключение у нас. True, если оно было. Бот остается в канале, пока его не уберет клиент.
    expected: версия с экрана (shown_version); доступ уже другой: Changed, ничего не стерто.
    user_id None: удаление данных клиента (deletion_revoke), владелец не нужен."""
    crosspost.lock_change(db, [client_id], user_id)
    if user_id is not None:
        _still_owner(db, client_id, user_id)
    _lock_parents(db, [client_id])
    row = get(db, client_id, lock=True)
    shown_version.check(db, row, expected)
    had = row is not None and row.status != "revoked"
    if row is not None:
        values = dict(_NO_CODE)
        if had:
            values.update(status="revoked", reason=reason, revoked_at=now(), updated_at=now(), **_ERASED)
            _audit(db, client_id, user_id, "tg.disconnect", reason=reason)
            crosspost.revoke(db, client_id, "tg", user_id=user_id, now=now())
        db.execute(update(TgChannel).where(TgChannel.id == row.id).values(**values))
    db.commit()
    return had


def autopost_version(db: Session, row: TgChannel) -> str:
    """Что показывает переключатель анонсов: подключение канала, адрес сайта и само разрешение, одной строкой."""
    allowed = crosspost.get(db, row.client_id, "tg")
    shown = (_iso(row.created_at), _site_url(db, row.client_id), _iso(allowed.updated_at) if allowed else None)
    return hashlib.sha256(repr(shown).encode("utf-8")).hexdigest()[:32]


def set_autopost(db: Session, client_id, user_id, on: bool, expected: str | None = None) -> TgChannel:
    """Переключатель «Публиковать автоматически». Включить можно только у подключенного канала.
    expected: autopost_version с экрана. Канал, сайт или разрешение с тех пор другие: ничего не меняем. Без нее
    (вкладка прежней сборки) можно только выключить."""
    crosspost.lock_change(db, [client_id], user_id)
    _still_owner(db, client_id, user_id)
    row = get(db, client_id, lock=True)
    if row is None or row.status == "revoked":
        db.rollback()
        raise ConnectError("not_connected", 409)
    # адрес сайта до конца транзакции не сменится: put_site ждет строку клиента, которую держит _still_owner
    if expected is not None and expected != autopost_version(db, row):
        db.rollback()
        raise ConnectError("autopost_changed", 409)
    if on and expected is None:
        db.rollback()
        raise ConnectError("consent_outdated", 409)
    if on:
        crosspost.grant(db, client_id, "tg", row.chat_id, user_id=user_id, now=now())
    else:
        crosspost.revoke(db, client_id, "tg", user_id=user_id, now=now())
    db.commit()
    return row


def chats(db: Session, client_id) -> list[str]:
    """Каналы, где бот стоит ради этого клиента: подключенный и найденный по коду, но не подтвержденный."""
    row = get(db, client_id)
    return list(dict.fromkeys(c for c in (row.chat_id, row.found_chat_id) if c)) if row is not None else []


def used_by_others(db: Session, client_id, chat_id) -> bool:
    """Бот в этом чате нужен еще кому-то: туда идут анонсы или сводки другого клиента либо
    приходы на счет компании (bank_income). Выйти из чата значит отключить
    и его (удаление данных клиента, deletion_revoke)."""
    channel = select(TgChannel.id).where(
        TgChannel.client_id != client_id,
        (TgChannel.chat_id == str(chat_id))
        | ((TgChannel.found_chat_id == str(chat_id)) & (TgChannel.code_expires_at > now())))
    digest = select(NotifyChat.id).where(NotifyChat.client_id != client_id, NotifyChat.tg_chat_id == int(chat_id),
                                         NotifyChat.status != "unlinked")
    income = select(BankFeed.name).where(BankFeed.tg_chat_id == int(chat_id))
    return any(db.scalar(q.limit(1)) is not None for q in (channel, digest, income))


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
    """Для публикатора: канал клиента и токен общего бота, иначе None (строки ждут). CryptoError и KeyUnavailable идут
    наружу: сбой ключа не выдается за «нет доступа»."""
    row = get(db, client_id)
    if row is None or row.status != "active":
        return None
    token = _platform_token(db)
    return Loaded(token, row.chat_id) if token is not None else None


# ---------- ответ кабинету ----------


def _iso(value):
    """Всегда UTC: из базы время приходит в поясе ее сеанса, а строка идет и в сверку (found_at, autopost_version)."""
    return value.astimezone(UTC).isoformat() if value is not None else None


def _site_url(db: Session, client_id) -> str | None:
    return db.scalar(select(Site.url).where(Site.client_id == client_id))


def _pending(db: Session, row: TgChannel | None) -> dict | None:
    if row is None or row.code_expires_at is None or row.code_expires_at <= now():
        return None
    if row.found_chat_id is None:
        return {"state": "waiting", "expires_at": _iso(row.code_expires_at)}
    return {"state": "found", "expires_at": _iso(row.code_expires_at), "found_at": _iso(row.found_at),
            "channel": row.found_username, "channel_title": row.found_title,
            # о каком сайте анонсы: смена адреса гасит найденный канал (drop_code), поэтому подтвердят именно его
            "site": _site_url(db, row.client_id)}


def view(db: Session, row: TgChannel | None) -> dict:
    """Для кабинета: без кода и без числового id канала. bot пуст, пока общий бот не настроен: подключить нельзя."""
    ready = _ready_bot(db)
    bot = ready.model.lstrip("@") if ready is not None else None
    out = {"status": "none", "reason": row.reason if row is not None else None, "bot": bot,
           # ссылка открывает в Telegram выбор канала и сразу просит только право публиковать сообщения
           "add_url": "https://t.me/%s?startchannel&admin=post_messages" % bot if bot else None,
           "pending": _pending(db, row), "consent_version": CONSENT_VERSION}
    if row is not None and row.status != "revoked":
        out.update(status=row.status, version=shown_version.of(row), channel=row.chat_username,
                   channel_title=row.chat_title, checked_at=_iso(row.checked_at),
                   autopost=crosspost.enabled(db, row.client_id, "tg"),
                   autopost_version=autopost_version(db, row), site=_site_url(db, row.client_id))
    return out
