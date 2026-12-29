"""Приходы на счет компании: сообщение в Telegram (решения 1599 и 1680, Issue #1595, docs/TELEGRAM-NOTIFY.md).

Раз в 5 минут (echo-notify) читаем выписку Т-Банка токеном на просмотр (bank_api) и пишем о новых поступлениях в чат,
который суперадмин привязал кодом `bank-…`: личный или группу, в супергруппе можно выбрать тему. Чат один и отдельный от
оповещений команды: в группе суммы видят все ее участники, это выбор суперадмина.

Правила:
- в таблицах этого модуля нет сумм, плательщиков, назначений и полных номеров счетов: только хеши уже показанных
  операций, названия счетов и последние 4 цифры. В журнал идут только счетчики и коды. Операции для «Финансов» тем же
  токеном пишет finance.bank_sync;
- банк может сменить номер операции, проведенной ночью (22:00-03:00 по Москве), поэтому показанное узнаем и по
  содержанию (_plan);
- приходы, которые были до подключения чата (since_at), не шлем, только запоминаем;
- операция отмечается показанной после ответа Telegram «принято». При неясном исходе она уйдет еще раз: лишнее
  сообщение о деньгах лучше пропавшего;
- плательщик и назначение только при включенном show_payer, имена людей и контакты и тогда скрыты: Telegram
  зарубежный сервис;
- отказ банка виден на экране и один раз приходит в чат;
- у одного номера две суммы: не пишем ни одну, пока банк не оставит верную. Изменил сумму, о которой мы уже написали:
  присылаем уточнение;
- токен другой компании (ни одного прежнего счета): чат, код и показ плательщика сбрасываются, получателя подтверждают
  заново;
- чат отключили и подключили снова: приходы между этим в чат не шлем и прямо говорим, с какого времени (missed_since);
- тему удалили или закрыли: привязка остается, приходы ждут, пока тему не укажут заново.
"""
import hashlib
import hmac
import json
import re
import secrets
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Callable, Optional, cast

from sqlalchemy import delete, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from echo_api import crypto, labels, tg_format
from echo_api.bank_api import TOKEN_RE, Account, BankApi, BankError, Income
from echo_api.models import AppUser, BankFeed, BankIncomeSeen, PlatformAuditLog, now
from echo_api.publishing import restore_guard
from echo_api.telegram_publisher import OK, REJECTED, Reply, TelegramApi
from echo_api.tg_target import SUPERGROUP_MAX_ID, Target
from echo_api.tg_target import make as make_target

NAME = "bank"
PREFIX = "bank-"
CODE_TTL = timedelta(minutes=30)
AAD = ("platform", "tbank", "token")
RUN_LOCK = (97, 1595)
WINDOW = timedelta(days=3)  # операция может появиться в выписке позже своей даты
MAX_WINDOW = timedelta(days=30)
KEEP_SEEN = timedelta(days=60)  # больше MAX_WINDOW: показанная операция не вернется
QUIET = timedelta(hours=3)  # столько банк может не отвечать, прежде чем об этом скажем в чат
CHECK_DEADLINE = 40.0  # секунд на проверку токена при сохранении: человек ждет
DEADLINE = 90.0  # секунд на весь проход: сводки клиентам идут в том же запуске
MAX_MESSAGES = 20
MAX_SHAPE = 1500
MAX_FIXES = 5  # столько уточнений суммы одного прихода помним
ACCOUNT_ERRORS = ("refused", "bad_answer")  # беда одного счета: остальные читаем
MSK = timezone(timedelta(hours=3))

TEXT_OK = "Готово. Сюда будут приходить сообщения о поступлениях на счет. Отключить можно в админке: Telegram-бот."
TEXT_OK_GROUP = ("Готово. В эту группу будут приходить сообщения о поступлениях на счет, суммы увидят все участники. "
                 "Выбрать тему группы или отключить можно в админке: Telegram-бот.")
TEXT_OK_TOPIC = ("Готово. В эту тему будут приходить сообщения о поступлениях на счет, суммы увидят все участники "
                 "группы. Отключить можно в админке: Telegram-бот.")
TEXT_TOPIC = "Сообщения о поступлениях на счет будут приходить в эту тему."
TEXT_BAD = "Код не подошел или устарел. Получите новый в админке Echo AI: Telegram-бот, «Приходы на счет»."
TEXT_MOVED = ("Echo AI: сообщения о приходах на счет теперь уходят в другой чат. Если это были не вы: Админка, "
              "Команда, закройте сессии, затем отзовите токен в Т-Бизнесе.")
TEXT_TEST = "Echo AI: проверка. Сюда будут приходить сообщения о поступлениях на счет."
TEXT_REJECTED = ("Echo AI: банк не принял токен, сообщения о приходах остановлены. Выпустите новый токен в Т-Бизнесе и "
                 "вставьте его в админке: Telegram-бот, «Приходы на счет».")
TEXT_KEY = ("Echo AI: сохраненный токен банка не читается, сообщения о приходах остановлены. Вставьте токен заново в "
            "админке: Telegram-бот, «Приходы на счет». Выпускать новый не обязательно.")
TEXT_REFUSED = ("Echo AI: банк не дает выписку, сообщения о приходах остановлены. Проверьте в Т-Бизнесе, что токену "
                "открыт просмотр выписки, или выпустите новый.")
TEXT_ACCOUNT = ("Echo AI: банк перестал давать выписку по одному из счетов, о приходах на него мы не узнаем. "
                "Какой счет: админка, Telegram-бот, «Приходы на счет». Если вы сами закрыли "
                "счет, укажите его последний день: «Финансы», «Еще», «Счета и статьи».")
TEXT_UNCLEAR = ("Echo AI: банк прислал операцию, которую мы не смогли разобрать: это может быть приход. "
                "Проверьте выписку в Т-Бизнесе. Об остальных приходах сообщаем как обычно.")
TEXT_STATUS = "Сюда приходят сообщения о поступлениях на счет. Остановить: /stop"
TEXT_STOPPED = ("Сообщения о поступлениях на счет остановлены. Включить снова можно в админке: Telegram-бот. Приходы, "
                "которые пройдут до этого, сюда уже не придут: смотрите их в Т-Бизнесе или в админке, «Финансы», "
                "«Операции».")
TEXT_MISSED = ("Пока сообщения были отключены, приходы могли пройти мимо этого чата: с %s по московскому времени до "
               "этой минуты. Проверьте их в Т-Бизнесе или в админке: «Финансы», «Операции».")
TEXT_SILENT = ("Echo AI: не получается прочитать выписку больше трех часов, сообщения о приходах могут опаздывать. "
               "Подробности в админке: Telegram-бот, «Приходы на счет».")


CHAT_TYPES = ("private", "group", "supergroup")


def target(db: Session) -> Optional[Target]:
    row = db.get(BankFeed, NAME)
    return make_target(row.tg_chat_id, row.tg_thread_id) if row is not None else None


def send(telegram: TelegramApi, to: Target, body: str) -> Reply:
    """Сообщение с таблицей; явный отказ Telegram: то же простым текстом. Неясный исход не повторяем здесь."""
    if isinstance(body, tg_format.Alert):
        reply = telegram.send_rich(to.chat, body.rich, thread=to.thread)
        if reply.kind != REJECTED:
            return reply
    return telegram.send_message(to.chat, str(body), thread=to.thread)


class FeedError(ValueError):
    """shape: вид непонятного ответа банка без значений (bank_api.shape_of)."""

    def __init__(self, code: str, shape: str = ""):
        super().__init__(code)
        self.code = code
        self.shape = shape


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


def _touch(row: BankFeed, actor) -> None:
    if row.updated_by != actor.id:  # код выдал прежний владелец: чужой ссылкой чат не подключить
        row.code_sha256, row.code_expires_at = None, None
    row.updated_by, row.updated_at = actor.id, now()


def _boss():
    return select(AppUser.id).where(AppUser.platform_role == "super_admin", AppUser.disabled_at.is_(None))


def view(db: Session) -> dict:
    from echo_api import blog
    from echo_api.finance import bank_sync

    row, server_ip = db.get(BankFeed, NAME), blog.server_ip()  # server_ip: его просит банк при выпуске токена
    if row is None:
        return {"server_ip": server_ip, "configured": False, "key_hint": "", "linked": False, "group": False,
                "topic": None, "code_pending": False, "show_payer": False, "error": None, "ok_at": None,
                "missed_since": None, "accounts": []}
    to, missed = make_target(row.tg_chat_id, row.tg_thread_id), missed_since(row)
    # счет получают, но о нем не пишут: проход приходов его не читает, а о скрытом молчит и «Обзор»
    refused = {key: code for key, code in bank_sync.refusals(db).items() if not is_picked(notified(row), key)}
    return {"server_ip": server_ip, "configured": True, "key_hint": "…" + row.token_hint,
            "linked": to is not None, "group": row.tg_chat_id is not None and row.tg_chat_id < 0,
            "topic": to.thread if to is not None else None,
            "code_pending": row.code_expires_at is not None and row.code_expires_at > now(),
            "show_payer": row.show_payer, "error": row.error,
            "ok_at": row.ok_at.isoformat() if row.ok_at else None,
            "missed_since": missed.isoformat() if missed else None,
            "accounts": [{"key": a["key"], "name": a["name"], "last4": a["last4"],
                          "error": a["error"] or refused.get(a["key"]),
                          "picked": is_picked(row.only, a["key"]), "shown": is_picked(shown(row), a["key"]),
                          "notify": is_picked(notified(row), a["key"])} for a in row.accounts]}


def missed_since(row: BankFeed) -> Optional[datetime]:
    """С какого времени приходы никуда не ушли: чат был и отключен. ok_at это последний удачный проход, но счет, который
    банк тогда не отдал или где мешала непонятная операция, прочитан только до своего read_at, а ни разу не читанный
    ждет с подключения чата. Берем самое раннее. None: чат подключен или его у этой компании еще не было."""
    if row.tg_chat_id is not None or row.since_at is None:
        return None
    since = row.since_at  # что было до подключения чата, не обещали
    read = [max(since, datetime.fromisoformat(a["read_at"])) if a.get("read_at") else since
            for a in row.accounts if is_picked(notified(row), a["key"])]
    return min([row.ok_at or since, *read])


def shown(row) -> Optional[list]:
    """Счета, которые видны в «Финансах». Отдельно не выбирали: те же, чьи операции получаем."""
    return row.only if row.shown is None else row.shown


def notified(row) -> Optional[list]:
    """Счета, о приходах на которые бот пишет. Отдельно не выбирали: те же, чьи операции получаем."""
    return row.only if row.notify is None else row.notify


def _used(row) -> Optional[list]:
    """Счета, чью выписку читает хотя бы один из проходов."""
    told = notified(row)
    return None if row.only is None or told is None else sorted({*row.only, *told})


def is_picked(only: Optional[list], key: str) -> bool:
    return only is None or key in only


def account_key(account: Account) -> str:
    """Чем узнаем счет, не храня его номер. Тот же ключ у счета в «Финансах» (fin_account.bank_key)."""
    return _sha(account.number or "без номера " + account.name).hex()[:16]


def _brief(account: Account, error: Optional[str] = None, read_at: Optional[str] = None) -> dict:
    """read_at: когда выписка этого счета последний раз прочитана и все приходы из нее ушли."""
    from echo_api.notify.digest import clean

    return {"key": account_key(account), "name": clean(account.name, 60) or "Счет", "last4": account.number[-4:],
            "error": error, "read_at": read_at}


def _missing(accounts: dict) -> list[dict]:
    """Счета, которые читались, а теперь их нет в списке: на экране с ошибкой, пока не вышло окно чтения."""
    return [{**a, "error": "missing"} for a in accounts.values()
            if datetime.fromisoformat(a["read_at"]) > now() - MAX_WINDOW]


def _own(accounts: list[Account]) -> frozenset[str]:
    return frozenset(a.number for a in accounts if a.number)


def _readable(api: BankApi, accounts: list[Account],
              only: Optional[list]) -> tuple[list[tuple[Account, Optional[str]]], dict]:
    """Счета с отказом в выписке по каждому (невыбранные не читаем) и что видно за неделю: так ошибка чтения всплывет
    сразу, а не с первой оплатой. Ни одной выписки: BankError."""
    found: list[tuple[Account, Optional[str]]] = []
    seen = {"incomes": 0, "unclear": 0}
    last = BankError("refused")
    for account in accounts:
        if not is_picked(only, account_key(account)):
            found.append((account, None))
            continue
        try:
            incomes, unclear = api.incomes(account, now() - timedelta(days=7), _own(accounts))
        except BankError as e:
            if e.code not in ACCOUNT_ERRORS:
                raise
            last = last if last.shape else e
            found.append((account, e.code))
            continue
        seen["incomes"] += len(incomes)
        seen["unclear"] += len(unclear)
        found.append((account, None))
    if all(error for a, error in found if is_picked(only, account_key(a))):  # и когда счетов нет вовсе
        raise last
    return found, {**seen, "shape": (api.odd or last.shape)[:MAX_SHAPE]}


def set_token(db: Session, actor, raw: str, transport=None) -> dict:
    """Проверить токен списком счетов и записать зашифрованным. Замена токена привязку и начало отсчета не меняет, пока
    компания та же (_foreign)."""
    from echo_api.finance import bank_sync

    token = raw.strip()
    if not TOKEN_RE.fullmatch(token):
        raise FeedError("bad_token")
    try:
        api = BankApi(token, transport, time.monotonic() + CHECK_DEADLINE)
        accounts = api.accounts()
        prior = db.get(BankFeed, NAME, populate_existing=True)
        only = None if prior is None or _foreign(prior, accounts) else _used(prior)
        db.rollback()  # на время запросов к банку транзакцию не держим
        if accounts and not any(is_picked(only, account_key(a)) for a in accounts):
            raise FeedError("bank_not_picked")
        errors, checked = _readable(api, accounts, only)
    except BankError as e:
        raise FeedError("bank_" + e.code, e.shape[:MAX_SHAPE]) from None
    _lock(db)
    row = db.get(BankFeed, NAME, populate_existing=True)
    if row is None:
        row = BankFeed(name=NAME)
        db.add(row)
    row.token_enc, row.token_hint = crypto.encrypt(token, *AAD), token[-4:]
    foreign, dropped = _foreign(row, accounts), False  # выбор могли поменять, пока ждали банк: лишнего не стираем
    if foreign:  # прежний круг людей чужих сумм и плательщиков видеть не должен
        dropped = row.tg_chat_id is not None
        row.only = row.shown = row.notify = None
        row.show_payer, row.code_sha256, row.code_expires_at = False, None, None
        row.tg_chat_id = row.tg_thread_id = row.linked_at = row.linked_by = row.since_at = row.ok_at = None
        if dropped:
            _audit(db, actor, "bank_feed.unlinked", other_company=True)
        db.flush()
        bank_sync.detach(db, {account_key(a) for a in accounts})
    read = {a["key"]: a for a in row.accounts or []
            if not foreign and a.get("read_at") and is_picked(notified(row), a["key"])}
    briefs = [_brief(a, error, read.pop(account_key(a), {}).get("read_at")) for a, error in errors]
    row.accounts = briefs + _missing(read)  # счет забыли отметить при выпуске токена: проход скажет об этом в чат
    row.error, row.told = None, None
    row.ledger_at, row.ledger_error = None, None  # «Финансы» прочитают выписку на ближайшем проходе (Issue #1613)
    _touch(row, actor)
    _audit(db, actor, "bank_feed.token", accounts=len(errors))
    db.commit()
    return {**view(db), "checked": checked, "chat_dropped": dropped}


def _foreign(row: BankFeed, accounts: list[Account]) -> bool:
    """Токен другой компании: ни одного прежнего счета в нем нет, прежний выбор к ней не относится."""
    known = {a["key"] for a in row.accounts or []}
    return not any(account_key(a) in known for a in accounts)


def _chosen(was: Optional[list], known: set[str], picked: list[str], every: bool) -> Optional[list]:
    """Новый список одной галочки. None: все. Операции получаем со всех счетов (every) и эта галочка стоит у всех: она
    действует и на новые счета, в каком бы порядке ее ни ставили. Иначе, если галочку не меняли, список остается прежним
    вместе со счетами, которых банк больше не называет: на экране их нет, и снять с них галочку человек не мог.
    Банк называет один счет, а выбирали поименно: выбор остается именным, иначе этот счет перестал бы быть единственным
    выбранным (view_routes.chosen_account) и вернуть его с экрана было бы нельзя."""
    whole = known == set(picked) and not (was and len(known) == 1)
    if every and whole:
        return None
    if {k for k in known if is_picked(was, k)} == set(picked):
        return was
    return None if whole else sorted(set(picked))


def set_accounts(db: Session, actor, keys: list[str], show: Optional[list[str]] = None,
                 notify: Optional[list[str]] = None) -> dict:
    """Три независимых выбора: операции каких счетов получать (keys), какие счета видны в «Финансах» (show) и о каких
    писать в Telegram (notify). Не назван: тот же, что keys. Операции выбор не меняет: скрывается и возвращается счет,
    и сразу, банк для этого не нужен."""
    from echo_api.finance import bank_sync

    show, notify = keys if show is None else show, keys if notify is None else notify
    _lock(db)
    row = _need(db)
    known = {a["key"] for a in row.accounts}
    if not keys or not show or not known.issuperset([*keys, *show, *notify]):
        raise FeedError("bad_accounts")
    every = known == set(keys)
    seen, told = _chosen(shown(row), known, show, every), _chosen(notified(row), known, notify, every)
    row.only = _chosen(row.only, known, keys, every)
    row.shown = None if seen == row.only else sorted(known | bank_sync.on_screen(db)) if seen is None else seen
    row.notify = None if told == row.only else sorted(known) if told is None else told
    row.accounts = [a if a["key"] in notify else {**a, "error": None, "read_at": None} for a in row.accounts]
    row.error, row.told = None, None
    row.ledger_at, row.ledger_error = None, None
    _touch(row, actor)
    _audit(db, actor, "bank_feed.accounts", picked=len(set(keys)), accounts=len(known), shown=len(set(show)),
           notify=len(set(notify)))
    db.flush()
    bank_sync.arrange(db, row, now())
    db.commit()
    return view(db)


def set_show_payer(db: Session, actor, value: bool) -> dict:
    _lock(db)
    row = _need(db)
    row.show_payer = value
    _touch(row, actor)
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


def redeem(db: Session, code: str, tg_chat_id: int, chat_type: str, thread: Optional[int] = None) -> Optional[str]:
    """Webhook: погасить код в личном чате или группе. Возвращает ответ чату, None: код не подошел. commit делает
    webhook."""
    if chat_type not in CHAT_TYPES:
        return None
    _lock(db)
    row, old = db.get(BankFeed, NAME, populate_existing=True), target(db)
    missed = missed_since(row) if row is not None else None
    moment, previous = now(), int(old.chat) if old is not None else None
    # чата не было: отсчет заново с этой минуты; перенос в другой чат отсчет продолжает
    fresh: dict[str, Any] = {"since_at": moment, "ok_at": None} if previous is None else {}
    if chat_type != "private" and previous != tg_chat_id:  # согласие на имена давали для другого круга людей
        fresh["show_payer"] = False
    done = _changed(db, update(BankFeed)
                    .where(BankFeed.name == NAME, BankFeed.code_sha256 == _sha(code),
                           BankFeed.code_expires_at > moment, BankFeed.updated_by.in_(_boss()))
                    .values(tg_chat_id=tg_chat_id, tg_thread_id=thread, linked_at=moment, linked_by=BankFeed.updated_by,
                            code_sha256=None, code_expires_at=None, error=None, told=None, updated_at=moment, **fresh))
    if not done:
        return None
    _audit(db, None, "bank_feed.linked", chat_type=chat_type, topic=thread is not None)
    if old is not None and previous != tg_chat_id:  # тихая подмена опасна, как у чата команды (решение 1228)
        from echo_api import alerts

        db.info.setdefault("after_commit", []).append(
            lambda: alerts.send_async_to(old.chat, TEXT_MOVED, old.thread))
    reply = TEXT_OK if chat_type == "private" else TEXT_OK_GROUP if thread is None else TEXT_OK_TOPIC
    return reply if missed is None else f"{reply}\n\n{TEXT_MISSED % missed.astimezone(MSK).strftime('%d.%m.%Y %H:%M')}"


def choose_topic(db: Session, actor, raw: str, transport=None) -> dict:
    """Тема группы по ссылке из Telegram; пустая строка возвращает в общий чат. Тему доказывает сообщение бота в нее
    (report_topic.prove), на время запросов к Telegram замков в базе нет."""
    from echo_api import report_topic
    from echo_api.site_report import SendError

    def current() -> Optional[Target]:
        row = _need(db)
        return make_target(row.tg_chat_id, row.tg_thread_id)

    try:
        was, thread = report_topic.prove(db, raw, current, TEXT_TOPIC, transport)
    except SendError as e:
        raise FeedError(e.code) from None
    _lock(db)
    if current() != was:  # чат сменили, пока Telegram отвечал
        raise FeedError("chat_moved")
    row = _need(db)
    row.tg_thread_id = thread
    if row.error in ("telegram", "topic"):
        row.error = None
    _touch(row, actor)
    _audit(db, actor, "bank_feed.topic", topic=thread is not None)
    db.commit()
    return view(db)


def migrate(db: Session, old_id: int, new_id: int) -> None:
    """Группа стала супергруппой (бывает и при включении тем): у нее новый id. Проверку id делает webhook.migrate."""
    if SUPERGROUP_MAX_ID < old_id < 0:
        _lock(db)
        db.execute(update(BankFeed).where(BankFeed.tg_chat_id == old_id).values(tg_chat_id=new_id, tg_thread_id=None))


def unlink(db: Session, tg_chat_id: Optional[int] = None, since: Optional[datetime] = None,
           thread: Optional[int] = None) -> bool:
    """Снять чат: сменился бот (без аргументов, гаснет и выданный код) или человек остановил бота (его чат, привязка не
    новее события). thread: /stop из темы не трогает приходы, которые идут в другую тему."""
    _lock(db)
    if tg_chat_id is None:
        db.execute(update(BankFeed).values(code_sha256=None, code_expires_at=None))
    query = update(BankFeed).where(BankFeed.tg_chat_id.is_not(None))
    if tg_chat_id is not None:
        query = query.where(BankFeed.tg_chat_id == tg_chat_id)
    if since is not None:
        query = query.where(BankFeed.linked_at < since + timedelta(seconds=1))
    if thread is not None:
        query = query.where(or_(BankFeed.tg_thread_id == thread, BankFeed.tg_thread_id.is_(None)))
    done = _changed(db, query.values(tg_chat_id=None, tg_thread_id=None, linked_at=None, linked_by=None, error=None,
                                     updated_at=now()))
    if done:
        _audit(db, None, "bank_feed.unlinked")
    return done


def chat_id(db: Session) -> Optional[int]:
    row = db.get(BankFeed, NAME)
    return row.tg_chat_id if row is not None else None


def money(amount: Decimal, currency: str) -> str:
    whole = f"{amount:,.2f}".replace(",", " ").replace(".", ",")
    return whole + (" ₽" if currency in ("643", "810", "RUB", "") else " (валюта %s)" % currency[:3])


# организация по форме в названии; ИП и человек сюда не подходят: их название это ФИО
_COMPANY = re.compile(
    r"(?i)(?<!\w)(?:[онпз]?ао|ооо|оао|ано|фгуп|гуп|муп|фгбу|гбу|мбу|фгку|тсж|снт|банк|"
    r"(?:общество\s+с\s+ограниченной|(?:публичное\s+|непубличное\s+|закрытое\s+|открытое\s+)?акционерное\s+общество)\w*)(?!\w)")
_PERSON = re.compile(r"(?i)(?<!\w)(?:ип|индивидуальн\w+\s+предпринимател\w+|самозанят\w+|кфх)(?!\w)")
_AFTER_BANK = re.compile(r"(?i)банк\w*[\s\"»)(.,]+(?!(?:ПАО|АО|ООО|НКО)\b)\w")
HIDDEN = "человек или ИП, имя в админке: «Финансы», «Операции»"


def payer_shown(name: str) -> str:
    """Кто заплатил, как это можно назвать в Telegram: организацию по названию, человека и ИП без имени (решение Кати
    29.12.2026: личные данные за границу не уходят). Сомнение решается в пользу «без имени»."""
    if not name:
        return ""
    # «АО Альфа-Банк Кулаков»: после банка в этом поле стоит его клиент
    person = _PERSON.search(name) or _AFTER_BANK.search(name) or labels.found(name, frozenset())
    return name if _COMPANY.search(name) and not person else HIDDEN


def purpose_shown(text: str) -> str:
    """Назначение платежа с метками вместо имен и контактов. Спрятать не вышло: не показываем вовсе."""
    try:
        return labels.Labels().hide(text, ask=True, keep=frozenset()) if text else ""
    except labels.Leak:
        return "есть личные данные, текст в админке: «Финансы», «Операции»"


def message(account: Account, income: Income, show_payer: bool, fixed: bool = False) -> str:
    """fixed: о приходе уже писали, но банк изменил сумму."""
    from echo_api.notify.digest import clean

    brief = _brief(account)
    head = "Уточнение: банк исправил сумму прихода, о котором мы писали. Верная сумма: " if fixed else "Приход: "
    amount, where = money(income.amount, account.currency), "%s, …%s" % (brief["name"], brief["last4"])
    lines, rows = [head + amount, "Счет: " + where], [["Счет", where]]
    if income.at is not None:
        local = income.at.astimezone(MSK)
        when = local.strftime("%d.%m.%Y %H:%M") if income.has_time else income.at.strftime("%d.%m.%Y")
        lines.append(when)
        rows.append(["Когда", when])
    if show_payer:
        # пределы 200 и 400 знаков считаем после проверки: в половине имени, номера или почты личное уже не узнать
        if payer := payer_shown(clean(income.payer, 4000))[:200]:
            lines.append("От: " + payer)
            rows.append(["От кого", payer])
        if purpose := purpose_shown(clean(income.purpose, 4000))[:400]:
            lines.append("Назначение: " + purpose)
            rows.append(["Назначение", purpose])
    # сумма в заголовке: ее видно и в уведомлении на телефоне
    title = ("Сумма прихода исправлена: " if fixed else "Приход ") + amount
    return tg_format.card("\n".join(lines), title, rows)


def run(factory, transport=None, telegram: Optional[TelegramApi] = None) -> Counter:
    """Один проход. Второй одновременный выходит сразу. Наружу только счетчики."""
    return exclusive(factory, RUN_LOCK, lambda db: _run(db, transport, telegram))


def exclusive(factory, key: tuple[int, int], work: Callable[[Session], Counter]) -> Counter:
    with factory() as lock_db:
        conn = lock_db.connection(execution_options={"isolation_level": "AUTOCOMMIT"})
        args = {"a": key[0], "b": key[1]}
        if not conn.execute(text("SELECT pg_try_advisory_lock(:a, :b)"), args).scalar():
            return Counter(busy=1)
        try:
            with factory() as db:
                return work(db)
        finally:
            conn.execute(text("SELECT pg_advisory_unlock(:a, :b)"), args)


def _telegram(db: Session) -> Optional[TelegramApi]:
    from echo_api.notify import bot

    row = bot.get_row(db)
    return bot.api_for(row) if row is not None else None


def _since(moment: datetime, last_read: datetime) -> datetime:
    return max(min(moment - WINDOW, last_read - timedelta(days=1)), moment - MAX_WINDOW)


def _before(at: Optional[datetime], has_time: bool, since_at: datetime) -> bool:
    """Приход был до подключения чата. Время неизвестно: сравниваем дни, сегодняшний лучше показать, чем потерять."""
    if at is None:
        return False
    if has_time:
        return at < since_at - timedelta(minutes=1)  # часы банка и наши расходятся
    return at.astimezone(MSK).date() < since_at.astimezone(MSK).date()


def _run(db: Session, transport, telegram: Optional[TelegramApi]) -> Counter:
    counts: Counter = Counter()
    row = db.get(BankFeed, NAME)
    if row is None or row.tg_chat_id is None or row.since_at is None:
        return counts
    if restore_guard.outbound_block(db) is not None:  # база из копии: о чем уже сообщили, мы не помним
        return Counter(restore_hold=1)
    if db.scalar(_boss().where(AppUser.id == row.linked_by)) is None:  # чат подключал тот, кто больше не суперадмин
        unlink(db, row.tg_chat_id)
        db.commit()
        counts["owner_changed"] = 1
        return counts
    telegram = telegram or _telegram(db)
    if telegram is None:
        return counts
    chat = cast(Target, make_target(row.tg_chat_id, row.tg_thread_id))
    sealed, since_at, moment = bytes(row.token_enc), row.since_at, now()
    only = notified(row)
    before = {a["key"]: a for a in row.accounts if a.get("read_at") and is_picked(only, a["key"])}
    deadline = time.monotonic() + DEADLINE
    try:
        api = BankApi(crypto.decrypt(sealed, *AAD), transport, deadline)
    except crypto.KeyUnavailable:
        raise
    except crypto.CryptoError:
        return _failed(db, telegram, chat, sealed, "key_unreadable", counts)
    db.commit()  # на время запросов к банку транзакцию не держим
    try:
        accounts = api.accounts()
        own, failed = _own(accounts), BankError("refused")
        briefs: list[dict] = []
        incomes: list[tuple[Account, Income]] = []
        picked = [a for a in accounts if is_picked(only, account_key(a))]
        briefs += [_brief(a) for a in accounts if a not in picked]
        for account in picked:
            last = before.pop(account_key(account), {}).get("read_at")
            since = _since(moment, datetime.fromisoformat(last) if last else since_at)
            try:
                found, unclear = api.incomes(account, since, own)
                incomes += [(account, x) for x in found]
                unclear = [x for x in unclear if not _before(*x, since_at)]
                counts["unclear"] += len(unclear)
                # непонятная операция держит окно: научимся ее читать, придет и она
                held = last or (since + timedelta(days=1)).isoformat()  # _since вычтет этот день обратно
                briefs.append(_brief(account, read_at=held if unclear else moment.isoformat()))
            except BankError as e:
                if e.code not in ACCOUNT_ERRORS:
                    raise
                failed = e
                briefs.append(_brief(account, e.code, last))  # окно чтения этого счета не сдвигается
                counts["account_refused"] += 1
        if not accounts or picked and counts["account_refused"] == len(picked):
            raise failed
    except BankError as e:
        return _failed(db, telegram, chat, sealed, e.code, counts)

    briefs += _missing(before)
    fresh, repeated, fixes = _plan(db, incomes)
    _remember(db, repeated, moment)
    old = [x for x in fresh + fixes if _before(x[1][1].at, x[1][1].has_time, since_at)]
    _remember(db, [mark for marks, _ in old for mark in marks], moment)
    counts["baseline"] += sum(x in fresh for x in old)
    queue = [(marks, pair, False) for marks, pair in fresh if (marks, pair) not in old]
    queue += [(marks, pair, True) for marks, pair in fixes if (marks, pair) not in old]
    db.execute(delete(BankIncomeSeen).where(BankIncomeSeen.seen_at < moment - KEEP_SEEN))
    db.commit()
    complete, error = True, None
    for marks, (account, income), fixed in queue:
        if counts["sent"] >= MAX_MESSAGES or time.monotonic() > deadline or not _current(db, sealed, chat):
            complete = False
            break
        choice = db.execute(select(BankFeed.show_payer, BankFeed.only, BankFeed.notify)).first()  # могли поменять
        db.commit()
        if choice is None or notified(choice) != only:  # счета выбрали заново: следующий проход прочитает только их
            complete = False
            break
        show_payer = choice.show_payer
        reply = send(telegram, chat, message(account, income, show_payer, fixed))
        if reply.kind == REJECTED and reply.code == 400 and show_payer:  # дело может быть в чужом тексте
            reply = send(telegram, chat, message(account, income, False, fixed))
        if reply.kind != OK:
            counts["tg_rejected" if reply.kind == REJECTED else "tg_retry"] += 1
            follow(db, chat, reply)
            refused = _refused(reply)
            if refused == "gone":  # человек заблокировал бота или бота удалили из группы
                unlink(db, int(chat.chat), moment)  # бота могли вернуть и подключить, пока шел проход
                db.commit()
                return counts
            complete, error = False, refused or "telegram"
            break
        _remember(db, marks, moment)
        db.commit()
        counts["sent"] += 1
    lost = sorted(b["key"] for b in briefs if b["error"] and b["read_at"])  # раньше читался, теперь отказ или пропал
    if lost or counts["unclear"]:
        error = error or ("bad_answer" if not lost else "account_unclear" if counts["unclear"] else "account_refused")
        kind = _sha(json.dumps([lost, counts["unclear"] > 0])).hex()[:16]
        _tell(db, telegram, chat, sealed, kind, "\n\n".join([TEXT_ACCOUNT] * bool(lost)
                                                            + [TEXT_UNCLEAR] * bool(counts["unclear"])))
    # чат или тему сменили посреди прохода: отказ прежних к новым не относится
    values: dict[str, Any] = {"error": error} if _current(db, sealed, chat) else {}
    if error is None:
        values["told"] = None
    if complete:  # недосланное должно остаться в окне следующего прохода
        values |= {"ok_at": moment, "accounts": briefs}
    if values:
        _save(db, sealed, values)
    return counts


def follow(db: Session, chat: Target, reply: Reply) -> None:
    """Telegram назвал новый id группы (она стала супергруппой), а весть об этом через webhook не дошла."""
    if reply.migrate_to_chat_id is not None:
        from echo_api.notify import webhook

        webhook.migrate(db, int(chat.chat), reply.migrate_to_chat_id)
        db.commit()


def _mark(account: Account, income: Income) -> bytes:
    return _sha(account.number + "|" + income.operation_id)


def _alike(account: Account, income: Income) -> Optional[str]:
    """Содержание операции. None: времени нет, и такой же платеж через неделю приняли бы за показанный."""
    if income.at is None:
        return None
    return json.dumps([account.number, str(income.amount.normalize()), income.at.astimezone(timezone.utc).isoformat(),
                       income.payer, income.purpose])


def _plan(db: Session, incomes: list) -> tuple[list[tuple[list, tuple]], list, list[tuple[list, tuple]]]:
    """Что прислать, вместе с отметками, отметки уже показанного, которых не хватает, и уточнения сумм.

    Одинаковые по содержанию операции считаем: показали k, в выписке n, значит новых n - k. Поэтому смена номера не дает
    второго сообщения, а два настоящих одинаковых платежа дают два. Отметка содержания это HMAC: сумму и имя из sha256
    можно подобрать. Сменился ключ шифрования: отметки содержания пишутся заново по номерам операций.

    Сумму показанной операции помним отдельно, по версиям: «версия n была» и «версия n с такой суммой». Последняя
    известная версия с другой суммой: банк ее исправил, пишем уточнение. Версий нет (прежний выпуск, новый ключ,
    сменился номер): запоминаем нынешнюю молча."""
    pairs = {_mark(a, x): (a, x) for a, x in incomes}
    groups: dict[str, list] = {}
    for mark, (account, income) in pairs.items():
        groups.setdefault(_alike(account, income) or mark.hex(), []).append(mark)
    key = crypto.derive("bank-income")
    places = {alike: [hmac.new(key, f"{alike}|{i}".encode(), hashlib.sha256).digest() for i in range(len(marks))]
              for alike, marks in groups.items()}
    def version(mark: bytes, n: int, amount: str = "") -> bytes:
        return hmac.new(key, f"сумма|{mark.hex()}|{n}|{amount}".encode(), hashlib.sha256).digest()

    sums = {m: [(version(m, n), version(m, n, str(x.amount.normalize()))) for n in range(MAX_FIXES)]
            for m, (_, x) in pairs.items()}
    wanted = [*pairs, *(p for found in places.values() for p in found),
              *(v for found in sums.values() for both in found for v in both)]
    known = set(db.scalars(select(BankIncomeSeen.op_sha256).where(BankIncomeSeen.op_sha256.in_(wanted))))
    show: dict[bytes, list] = {}
    repeated: list[bytes] = []
    for alike, marks in groups.items():
        new = [m for m in marks if m not in known]
        old = len(marks) - len(new)
        shown = max(old, sum(p in known for p in places[alike]))
        renamed = shown - old
        repeated += [m for m in new[:renamed] + places[alike][:shown] if m not in known]
        show |= {m: [m, places[alike][shown + i]] for i, m in enumerate(new[renamed:])}
    fixes: list[tuple[list, tuple]] = []
    for mark, found in sums.items():
        last = max((n for n, (was, _) in enumerate(found) if was in known), default=-1)
        if last < 0:
            (show[mark] if mark in show else repeated).extend(found[0])
        elif found[last][1] not in known and last + 1 < MAX_FIXES:
            fixes.append(([*found[last + 1]], pairs[mark]))
    return [(show[m], pair) for m, pair in pairs.items() if m in show], repeated, fixes


def _remember(db: Session, marks: list, moment: datetime) -> None:
    if marks:
        db.execute(pg_insert(BankIncomeSeen).values([{"op_sha256": m, "seen_at": moment} for m in marks])
                   .on_conflict_do_nothing())


def _refused(reply: Reply) -> Optional[str]:
    """Отказ Telegram: чата для бота больше нет (gone), тему удалили или закрыли (topic), прочее None."""
    from echo_api.notify import sender

    if reply.kind != REJECTED:
        return None
    if sender.is_topic_error(reply.description) or sender.is_topic_closed(reply.description):
        return "topic"
    # запрет писать в группе снимают, привязку и отсчет приходов из-за него не теряем
    return "gone" if reply.code == 403 and sender.blocked_reason(403, reply.description) != "no_rights" else None


def _current(db: Session, sealed: bytes, chat: Target) -> bool:
    """Пока шел проход, владелец мог отключить сообщения, сменить чат или токен: дальше по старым данным не шлем."""
    found = db.execute(select(BankFeed.token_enc, BankFeed.tg_chat_id, BankFeed.tg_thread_id)
                       .where(BankFeed.name == NAME)).first()
    db.commit()
    return (found is not None and bytes(found.token_enc) == sealed
            and make_target(found.tg_chat_id, found.tg_thread_id) == chat)


def _save(db: Session, sealed: bytes, values: dict) -> None:
    db.execute(update(BankFeed).where(BankFeed.name == NAME, BankFeed.token_enc == sealed).values(**values))
    db.commit()


def _tell(db: Session, telegram, chat: Target, sealed: bytes, kind: str, body: str) -> None:
    """Одно сообщение на причину: о том же второй раз не пишем, пока все не заработает."""
    told = db.scalar(select(BankFeed.told).where(BankFeed.name == NAME))
    db.commit()
    if told != kind and _current(db, sealed, chat):
        reply = send(telegram, chat, body)
        if reply.kind == OK:
            _save(db, sealed, {"told": kind})
        else:
            follow(db, chat, reply)  # уйдет следующим проходом


def _failed(db: Session, telegram, chat: Target, sealed: bytes, code: str, counts: Counter) -> Counter:
    """Записать причину и сказать в чат: об отказе сразу, о молчании банка после трех часов."""
    counts["failed_" + code] += 1
    _save(db, sealed, {"error": code})
    row = db.get(BankFeed, NAME, populate_existing=True)
    quiet_since = (row.ok_at or row.since_at) if row is not None else None
    db.commit()
    if code == "key_unreadable":
        _tell(db, telegram, chat, sealed, "key", TEXT_KEY)
    elif code == "rejected":
        _tell(db, telegram, chat, sealed, "token", TEXT_REJECTED)
    elif code == "refused":
        _tell(db, telegram, chat, sealed, "refused", TEXT_REFUSED)
    elif quiet_since is not None and now() - quiet_since > QUIET:
        _tell(db, telegram, chat, sealed, "silent", TEXT_SILENT)
    return counts


def rewrap_all(db: Session) -> tuple[int, int]:
    """После смены TOKEN_ENC_KEY: перешифровать токен банка (BankFeed.token_enc)."""
    return crypto.rewrap_rows(db, select(BankFeed), lambda row: [("token_enc", *AAD)])
