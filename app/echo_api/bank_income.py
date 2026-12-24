"""Приходы на счет компании: сообщение в личный Telegram (решение __PR__, Issue #1595, docs/TELEGRAM-NOTIFY.md).

Раз в 5 минут (echo-notify) читаем выписку Т-Банка токеном на просмотр (bank_api) и пишем о новых поступлениях в личный
чат, который суперадмин привязал кодом `bank-…`. Чат отдельный от оповещений команды: суммы видит только владелец.

Правила:
- в базе нет сумм, плательщиков, назначений и полных номеров счетов: только sha256 номеров уже показанных операций,
  названия счетов и последние 4 цифры. В журнал идут только счетчики и коды;
- первый проход ничего не шлет: операции, которые уже были в выписке, только запоминаются;
- операция отмечается показанной после ответа Telegram «принято». При неясном исходе она уйдет еще раз: лишнее
  сообщение о деньгах лучше пропавшего;
- имя плательщика и назначение (персональные данные, Telegram зарубежный) только при включенном show_payer;
- отказ банка виден на экране и один раз приходит в чат.
"""
import hashlib
import secrets
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Optional, cast

from sqlalchemy import delete, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from echo_api import crypto
from echo_api.bank_api import TOKEN_RE, Account, BankApi, BankError, Income
from echo_api.models import AppUser, BankFeed, BankIncomeSeen, PlatformAuditLog, now
from echo_api.telegram_publisher import OK, REJECTED, TelegramApi

NAME = "bank"
PREFIX = "bank-"
CODE_TTL = timedelta(minutes=30)
AAD = ("platform", "tbank", "token")
RUN_LOCK = (97, 1595)
WINDOW = timedelta(days=3)  # операция может появиться в выписке позже своей даты
MAX_WINDOW = timedelta(days=30)
KEEP_SEEN = timedelta(days=60)  # больше MAX_WINDOW: показанная операция не вернется
QUIET = timedelta(hours=3)  # столько банк может не отвечать, прежде чем об этом скажем в чат
DEADLINE = 90.0  # секунд на весь проход: сводки клиентам идут в том же запуске
MAX_MESSAGES = 20
MSK = timezone(timedelta(hours=3))

TEXT_OK = "Готово. Сюда будут приходить сообщения о поступлениях на счет. Отключить можно в админке: Telegram-бот."
TEXT_BAD = "Код не подошел или устарел. Получите новый в админке Echo AI: Telegram-бот, «Приходы на счет»."
TEXT_MOVED = ("Echo AI: сообщения о приходах на счет теперь уходят в другой чат. Если это были не вы: Админка, "
              "Команда, закройте сессии, затем отзовите токен в Т-Бизнесе.")
TEXT_TEST = "Echo AI: проверка. Сюда будут приходить сообщения о поступлениях на счет."
TEXT_REJECTED = ("Echo AI: банк не принял токен, сообщения о приходах остановлены. Выпустите новый токен в Т-Бизнесе и "
                 "вставьте его в админке: Telegram-бот, «Приходы на счет».")
TEXT_SILENT = ("Echo AI: не получается прочитать выписку больше трех часов, сообщения о приходах могут опаздывать. "
               "Подробности в админке: Telegram-бот, «Приходы на счет».")


class FeedError(ValueError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def is_code(code: str) -> bool:
    return code.startswith(PREFIX)


def _sha(value: str) -> bytes:
    return hashlib.sha256(value.encode("utf-8")).digest()


def _lock(db: Session) -> None:
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext('bank_feed'))"))


def _changed(db: Session, query) -> bool:
    return bool(cast(CursorResult, db.execute(query)).rowcount)


def _audit(db: Session, actor, action: str, **detail) -> None:
    """Без токена, кода, id чата и данных счета."""
    db.add(PlatformAuditLog(actor_user_id=getattr(actor, "id", None),
                            actor_role=getattr(actor, "platform_role", "system"), action=action, object_id=NAME,
                            detail=detail))


def view(db: Session) -> dict:
    row = db.get(BankFeed, NAME)
    if row is None:
        return {"configured": False, "key_hint": "", "linked": False, "code_pending": False, "show_payer": False,
                "started": False, "error": None, "ok_at": None, "accounts": []}
    return {"configured": True, "key_hint": "…" + row.token_hint, "linked": row.tg_chat_id is not None,
            "code_pending": row.code_expires_at is not None and row.code_expires_at > now(),
            "show_payer": row.show_payer, "started": row.started_at is not None, "error": row.error,
            "ok_at": row.ok_at.isoformat() if row.ok_at else None, "accounts": row.accounts}


def _brief(account: Account, error: Optional[str] = None) -> dict:
    from echo_api.notify.digest import clean

    return {"name": clean(account.name, 60) or "Счет", "last4": account.number[-4:], "error": error}


def set_token(db: Session, actor, raw: str, transport=None) -> dict:
    """Проверить токен списком счетов и записать зашифрованным. Замена токена привязку и начало отсчета не меняет."""
    token = raw.strip()
    if not TOKEN_RE.fullmatch(token):
        raise FeedError("bad_token")
    try:
        accounts = BankApi(token, transport).accounts()
    except BankError as e:
        raise FeedError("bank_" + e.code) from None
    _lock(db)
    row = db.get(BankFeed, NAME, populate_existing=True)
    if row is None:
        row = BankFeed(name=NAME)
        db.add(row)
    row.token_enc, row.token_hint = crypto.encrypt(token, *AAD), token[-4:]
    row.accounts = [_brief(a) for a in accounts]
    row.error, row.alerted = None, False
    row.updated_by, row.updated_at = actor.id, now()
    _audit(db, actor, "bank_feed.token", accounts=len(accounts))
    db.commit()
    return view(db)


def set_show_payer(db: Session, actor, value: bool) -> dict:
    _lock(db)
    row = _need(db)
    row.show_payer, row.updated_by, row.updated_at = value, actor.id, now()
    _audit(db, actor, "bank_feed.show_payer", on=value)
    db.commit()
    return view(db)


def remove(db: Session, actor) -> None:
    """Стереть токен, привязку и отметки показанных операций."""
    _lock(db)
    row = db.get(BankFeed, NAME, populate_existing=True)
    if row is not None:
        db.delete(row)
        db.execute(delete(BankIncomeSeen))
        _audit(db, actor, "bank_feed.remove")
    db.commit()


def _need(db: Session) -> BankFeed:
    row = db.get(BankFeed, NAME, populate_existing=True)
    if row is None:
        raise FeedError("bank_not_configured")
    return row


def issue(db: Session, actor) -> tuple[str, datetime]:
    _lock(db)
    row = _need(db)
    code = PREFIX + secrets.token_urlsafe(16)
    row.code_sha256, row.code_expires_at = _sha(code), now() + CODE_TTL
    row.updated_by, row.updated_at = actor.id, now()
    _audit(db, actor, "bank_feed.code")
    expires = row.code_expires_at
    db.commit()
    return code, expires


def redeem(db: Session, code: str, tg_chat_id: int, chat_type: str) -> bool:
    """Webhook: погасить код. Только личный чат: в группе суммы увидели бы посторонние. commit делает webhook."""
    if chat_type != "private":
        return False
    _lock(db)
    moment, previous = now(), chat_id(db)
    issuer = select(AppUser.id).where(AppUser.platform_role == "super_admin").scalar_subquery()
    done = _changed(db, update(BankFeed)
                    .where(BankFeed.name == NAME, BankFeed.code_sha256 == _sha(code),
                           BankFeed.code_expires_at > moment, BankFeed.updated_by.in_(issuer))
                    .values(tg_chat_id=tg_chat_id, linked_at=moment, code_sha256=None, code_expires_at=None,
                            updated_at=moment))
    if done:
        _audit(db, None, "bank_feed.linked")
        if previous is not None and previous != tg_chat_id:  # тихая подмена опасна, как у чата команды (решение 1228)
            from echo_api import alerts

            db.info.setdefault("after_commit", []).append(lambda: alerts.send_async_to(str(previous), TEXT_MOVED))
    return done


def unlink(db: Session, tg_chat_id: Optional[int] = None, since: Optional[datetime] = None) -> None:
    """Снять чат: сменился бот (без аргументов) или человек заблокировал бота (его чат, привязка не новее события)."""
    _lock(db)
    query = update(BankFeed).where(BankFeed.tg_chat_id.is_not(None))
    if tg_chat_id is not None:
        query = query.where(BankFeed.tg_chat_id == tg_chat_id)
    if since is not None:
        query = query.where(BankFeed.linked_at < since + timedelta(seconds=1))
    if _changed(db, query.values(tg_chat_id=None, linked_at=None, updated_at=now())):
        _audit(db, None, "bank_feed.unlinked")


def chat_id(db: Session) -> Optional[int]:
    row = db.get(BankFeed, NAME)
    return row.tg_chat_id if row is not None else None


def money(amount: Decimal, currency: str) -> str:
    whole = f"{amount:,.2f}".replace(",", " ").replace(".", ",")
    return whole + (" ₽" if currency in ("643", "810", "RUB", "") else " (валюта %s)" % currency[:3])


def message(account: Account, income: Income, show_payer: bool) -> str:
    from echo_api.notify.digest import clean

    brief = _brief(account)
    lines = ["Приход: " + money(income.amount, account.currency), "Счет: %s, …%s" % (brief["name"], brief["last4"])]
    if income.at is not None:
        local = income.at.astimezone(MSK)
        lines.append(local.strftime("%d.%m.%Y %H:%M") if income.has_time else income.at.strftime("%d.%m.%Y"))
    if show_payer:
        if payer := clean(income.payer, 200):
            lines.append("От: " + payer)
        if purpose := clean(income.purpose, 400):
            lines.append("Назначение: " + purpose)
    return "\n".join(lines)


def run(factory, transport=None, telegram: Optional[TelegramApi] = None) -> Counter:
    """Один проход. Второй одновременный выходит сразу. Наружу только счетчики."""
    with factory() as lock_db:
        conn = lock_db.connection(execution_options={"isolation_level": "AUTOCOMMIT"})
        args = {"a": RUN_LOCK[0], "b": RUN_LOCK[1]}
        if not conn.execute(text("SELECT pg_try_advisory_lock(:a, :b)"), args).scalar():
            return Counter(busy=1)
        try:
            with factory() as db:
                return _run(db, transport, telegram)
        finally:
            conn.execute(text("SELECT pg_advisory_unlock(:a, :b)"), args)


def _telegram(db: Session) -> Optional[TelegramApi]:
    from echo_api.notify import bot

    row = bot.get_row(db)
    return bot.api_for(row) if row is not None else None


def _run(db: Session, transport, telegram: Optional[TelegramApi]) -> Counter:
    counts: Counter = Counter()
    row = db.get(BankFeed, NAME)
    if row is None or row.tg_chat_id is None:
        return counts
    telegram = telegram or _telegram(db)
    if telegram is None:
        return counts
    chat, show_payer, sealed = str(row.tg_chat_id), row.show_payer, bytes(row.token_enc)
    started, moment = row.started_at is not None, now()
    since = max(min(moment - WINDOW, (row.ok_at or moment) - timedelta(days=1)), moment - MAX_WINDOW)
    try:
        api = BankApi(crypto.decrypt(sealed, *AAD), transport, time.monotonic() + DEADLINE)
    except crypto.KeyUnavailable:
        raise
    except crypto.CryptoError:
        return _failed(db, telegram, chat, sealed, "key_unreadable", counts)
    db.commit()  # на время запросов к банку транзакцию не держим
    try:
        accounts = api.accounts()
        own = frozenset(a.number for a in accounts)
        briefs, incomes = [], []
        for account in accounts:
            try:
                incomes += [(account, x) for x in api.incomes(account, since, own)]
                briefs.append(_brief(account))
            except BankError as e:
                if e.code != "refused":  # refused: выписки по этому счету банк не дает, остальные счета читаем
                    raise
                briefs.append(_brief(account, e.code))
                counts["account_refused"] += 1
    except BankError as e:
        return _failed(db, telegram, chat, sealed, e.code, counts)

    marks = {_mark(a, x): (a, x) for a, x in incomes}
    known = set(db.scalars(select(BankIncomeSeen.op_sha256).where(BankIncomeSeen.op_sha256.in_(list(marks)))))
    fresh = [(mark, pair) for mark, pair in marks.items() if mark not in known]
    if not started:  # первый проход: то, что уже было в выписке, не присылаем
        _remember(db, [mark for mark, _ in fresh], moment)
        counts["baseline"] = len(fresh)
        fresh = []
    db.execute(delete(BankIncomeSeen).where(BankIncomeSeen.seen_at < moment - KEEP_SEEN))
    db.commit()
    complete = True
    for mark, (account, income) in fresh:
        if counts["sent"] >= MAX_MESSAGES or not _current(db, sealed, chat):
            complete = False
            break
        reply = telegram.send_message(chat, message(account, income, show_payer))
        if reply.kind != OK:
            counts["tg_rejected" if reply.kind == REJECTED else "tg_retry"] += 1
            if reply.kind == REJECTED and reply.code == 403:  # человек заблокировал бота
                unlink(db, int(chat))
                db.commit()
            complete = False
            break
        _remember(db, [mark], moment)
        db.commit()
        counts["sent"] += 1
    values: dict[str, Any] = {"accounts": briefs, "error": None, "alerted": False, "started_at": BankFeed.started_at}
    if not started:
        values["started_at"] = moment
    if complete:  # недосланное должно остаться в окне следующего прохода
        values["ok_at"] = moment
    _save(db, sealed, values)
    return counts


def _mark(account: Account, income: Income) -> bytes:
    return _sha(account.number + "|" + income.operation_id)


def _remember(db: Session, marks: list, moment: datetime) -> None:
    if marks:
        db.execute(pg_insert(BankIncomeSeen).values([{"op_sha256": m, "seen_at": moment} for m in marks])
                   .on_conflict_do_nothing())


def _current(db: Session, sealed: bytes, chat: str) -> bool:
    """Пока шел проход, владелец мог отключить сообщения, сменить чат или токен: дальше по старым данным не шлем."""
    found = db.execute(select(BankFeed.token_enc, BankFeed.tg_chat_id).where(BankFeed.name == NAME)).first()
    db.commit()
    return found is not None and bytes(found.token_enc) == sealed and str(found.tg_chat_id) == chat


def _save(db: Session, sealed: bytes, values: dict) -> None:
    db.execute(update(BankFeed).where(BankFeed.name == NAME, BankFeed.token_enc == sealed).values(**values))
    db.commit()


def _failed(db: Session, telegram, chat: str, sealed: bytes, code: str, counts: Counter) -> Counter:
    """Записать причину и один раз сказать в чат: об отказе токена сразу, об остальном после трех часов тишины."""
    counts["failed_" + code] += 1
    row = db.get(BankFeed, NAME, populate_existing=True)
    if row is None or bytes(row.token_enc) != sealed:
        db.rollback()
        return counts
    final = code in ("rejected", "key_unreadable")
    tell = not row.alerted and (final or now() - (row.ok_at or row.updated_at) > QUIET)
    db.commit()
    alerted = tell and telegram.send_message(chat, TEXT_REJECTED if final else TEXT_SILENT).kind == OK
    _save(db, sealed, {"error": code, **({"alerted": True} if alerted else {})})
    return counts


def rewrap_all(db: Session) -> tuple[int, int]:
    """После смены TOKEN_ENC_KEY: перешифровать токен банка (BankFeed.token_enc)."""
    return crypto.rewrap_rows(db, select(BankFeed), lambda row: [("token_enc", *AAD)])
