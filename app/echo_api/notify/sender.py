"""Прогон отправки сводок: `python -m echo_api.notify run` (таймер echo-notify.timer, раз в 5 минут). Решение 51.

Инварианты (docs/TELEGRAM-NOTIFY.md):
1. без согласия ничего: условие active / не на паузе / есть согласие / есть kinds проверяется в том же UPDATE, который
   берет строку в отправку; иначе строка cancelled;
2. один слот = одно сообщение: UNIQUE (chat_id, slot_at), INSERT ... ON CONFLICT DO NOTHING; взятие pending ->
   sending одним UPDATE, который ставит send_started_at; запрос уходит только если этот UPDATE вернул строку;
3. неизвестный исход не повторяется: таймаут после отправки, 5xx, ответ не от Telegram, упавший процесс (sending
   старше 10 минут) дают unknown, автоповтора нет. Повтор только после 429 и при несостоявшемся соединении, не больше
   3 взятий, затем failed;
4. 403 и «чат не найден»: чат blocked, сводки cancelled; migrate_to_chat_id: обновить id, строка остается pending;
5. один запуск за раз: pg_try_advisory_lock(97, 0);
6. пределы Telegram: по одному сообщению, не меньше 50 мс между ними, один слот на чат за прогон, не больше 1000
   сообщений за прогон, 429 останавливает прогон.
В вывод, журнал и ошибки не попадают ни токен, ни тексты сводок, ни ответы Telegram: только счетчики и коды.
"""
import hashlib
import sys
import time
import uuid
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Callable, Optional

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from echo_api import crypto, service_hold
from echo_api.models import NotifyChat, NotifyMessage, NotifyTgUpdate
from echo_api.notify import bot as bot_mod
from echo_api.notify import digest
from echo_api.notify.webhook import block, block_binding, migrate
from echo_api.telegram_publisher import OK, REJECTED, RETRY, UNKNOWN_REPLY, TelegramApi, TelegramConfig

RUN_LOCK = (97, 0)  # класс 97: 95 у клиентов публикатора, 96 у его запуска
STALE_AFTER = timedelta(minutes=10)
MAX_ATTEMPTS = 3
MAX_PER_RUN = 1000
MIN_GAP = 0.05  # секунд между сообщениями: до 20 в секунду при пределе Telegram около 30
RETRY_NO_CONNECTION = timedelta(minutes=1)
UPDATES_KEEP = timedelta(days=7)
PENDING_MAX_AGE = timedelta(hours=24)  # старая неотправленная сводка устарела; ее окно войдет в следующую


def utcnow() -> datetime:
    return datetime.now(UTC)


def is_topic_error(description: str) -> bool:
    """Тема группы пропала насовсем: «message thread not found», TOPIC_DELETED. TOPIC_CLOSED сюда не входит: тему
    можно открыть снова (is_topic_closed)."""
    low = (description or "").lower()
    return "thread not found" in low or "topic_deleted" in low


def is_topic_closed(description: str) -> bool:
    return "topic_closed" in (description or "").lower()


def blocked_reason(code: Optional[int], description: str, chat_type: str = "") -> Optional[str]:
    """403 и «чат не найден» -> причина блокировки чата; прочие отказы None."""
    low = (description or "").lower()
    if code in (400, 403) and ("rights" in low or "administrator" in low or "write_forbidden" in low):
        return "no_rights"  # бот потерял право писать (в канале это 400 «need administrator rights»)
    if code == 403:
        if "blocked" in low or "deactivated" in low:
            return "user_blocked"
        if "kicked" in low or "not a member" in low or "deleted" in low or "removed" in low:
            return "bot_removed"
        return "user_blocked" if chat_type == "private" else "bot_removed"
    if code == 400 and ("chat not found" in low or is_topic_error(description)):
        return "chat_not_found"  # тема удалена или закрыта: привязку надо сделать заново
    return None


class Runner:
    def __init__(self, sessions, transport=None, clock: Optional[Callable[[], datetime]] = None,
                 sleep: Callable[[float], None] = time.sleep, monotonic: Callable[[], float] = time.monotonic,
                 max_per_run: int = MAX_PER_RUN):
        self._sessions = sessions
        self._transport = transport
        self._clock = clock or utcnow
        self._sleep = sleep
        self._mono = monotonic
        self._max = max_per_run
        self._last_request: Optional[float] = None
        self.counts: Counter = Counter()

    # ---------- запуск ----------
    def run_once(self) -> Counter:
        """Один прогон. Второй одновременный запуск выходит сразу (блокировка сессии PostgreSQL)."""
        with self._sessions() as lock_db:
            conn = lock_db.connection(execution_options={"isolation_level": "AUTOCOMMIT"})
            args = {"a": RUN_LOCK[0], "b": RUN_LOCK[1]}
            if not conn.execute(text("SELECT pg_try_advisory_lock(:a, :b)"), args).scalar():
                self.counts["busy"] += 1
                return self.counts
            try:
                return self._run()
            finally:
                try:
                    conn.execute(text("SELECT pg_advisory_unlock(:a, :b)"), args)
                except Exception as e:  # соединение оборвалось: блокировка снята вместе с ним
                    print("run lock unlock: %s" % type(e).__name__, file=sys.stderr, flush=True)

    def _run(self) -> Counter:
        self.recover_stale()
        self.cleanup()
        with self._sessions() as db:
            row = bot_mod.get_row(db)
            try:
                token = bot_mod.open_token(row) if row is not None else None
            except crypto.KeyUnavailable:
                raise
            except crypto.CryptoError:  # строка не расшифровывается (смена ключа без rewrap): как «бот не настроен»
                self.counts["token_unreadable"] += 1
                return self.counts
        if token is None:
            self.counts["no_bot"] += 1  # бот не настроен: сводки стоят
            return self.counts
        self.create_slots()
        self.send_pending(TelegramApi(TelegramConfig(token), self._transport))
        return self.counts

    # ---------- 1. зависшие и старые ----------
    def recover_stale(self) -> None:
        """sending старше 10 минут: процесс упал во время вызова, запрос мог уйти -> unknown, без автоповтора."""
        moment = self._clock()
        with self._sessions() as db, db.begin():
            n = db.execute(update(NotifyMessage)
                           .where(NotifyMessage.status == "sending",
                                  NotifyMessage.send_started_at < moment - STALE_AFTER)
                           .values(status="unknown", error="stale_sending")).rowcount
        self.counts["stale_to_unknown"] += n
        with self._sessions() as db, db.begin():
            n = db.execute(update(NotifyMessage)
                           .where(NotifyMessage.status == "pending",
                                  NotifyMessage.slot_at < moment - PENDING_MAX_AGE)
                           .values(status="cancelled", error="expired")).rowcount
        self.counts["expired"] += n

    def cleanup(self) -> None:
        moment = self._clock()
        with self._sessions() as db, db.begin():
            n = db.execute(delete(NotifyTgUpdate).where(NotifyTgUpdate.received_at < moment - UPDATES_KEEP)).rowcount
        self.counts["updates_deleted"] += n

    # ---------- 2. слоты ----------
    def create_slots(self) -> None:
        moment = self._clock()
        with self._sessions() as db:
            chats = list(db.scalars(select(NotifyChat).where(
                NotifyChat.status == "active", NotifyChat.paused_at.is_(None), NotifyChat.consent_at.is_not(None),
                func.cardinality(NotifyChat.kinds) > 0,  # пустые kinds: ничего не слать
                service_hold.not_held(NotifyChat.client_id, service_hold.FULL, moment))  # полная остановка (#627)
                .order_by(NotifyChat.linked_at, NotifyChat.id)))
        for chat in chats:
            try:
                for slot in digest.due_slots(chat.frequency, moment):
                    self._create_slot(chat.id, slot)
            except crypto.KeyUnavailable:
                raise
            except Exception as e:  # сбой одного чата не останавливает остальных
                self.counts["slot_error:" + type(e).__name__] += 1

    def _create_slot(self, chat_id, slot: datetime) -> None:
        with self._sessions() as db, db.begin():
            # условия инварианта 1 перечитываются под блокировкой строки чата: пауза не пройдет мимо
            chat = db.scalar(select(NotifyChat).where(NotifyChat.id == chat_id).with_for_update())
            if (chat is None or chat.status != "active" or chat.paused_at is not None or chat.consent_at is None
                    or not chat.kinds):
                return
            if service_hold.is_held(db, chat.client_id, service_hold.FULL, self._clock()):
                self.counts["service_hold"] += 1  # слот не создается: после снятия остановки окно покроет пропуск
                return
            if db.scalar(select(NotifyMessage.id).where(NotifyMessage.chat_id == chat.id,
                                                        NotifyMessage.slot_at == slot)) is not None:
                return  # слот уже есть: повтор прогона второе сообщение не создает
            start = digest.window_start(db, chat, slot)
            if start is None:
                return
            body = digest.build(db, chat.client_id, chat.kinds, start, slot)
            empty = body is None
            body = body or ""
            made = db.execute(
                pg_insert(NotifyMessage).values(
                    id=uuid.uuid4(), client_id=chat.client_id, chat_id=chat.id, slot_at=slot, window_from=start,
                    window_to=slot, text=body, text_sha256=hashlib.sha256(body.encode("utf-8")).hexdigest(),
                    status="skipped" if empty else "pending", attempts=0, created_at=self._clock())
                .on_conflict_do_nothing(constraint="uq_notify_message_slot")
                .returning(NotifyMessage.id)).first()
        if made is not None:
            self.counts["slot_skipped" if empty else "slot_created"] += 1

    # ---------- 3. отправка ----------
    def _pending(self, limit: int) -> list:
        moment = self._clock()
        with self._sessions() as db:
            return list(db.execute(
                select(NotifyMessage.id, NotifyMessage.chat_id, NotifyChat.tg_chat_id)
                .join(NotifyChat, NotifyChat.id == NotifyMessage.chat_id)
                .where(NotifyMessage.status == "pending",
                       (NotifyMessage.not_before.is_(None)) | (NotifyMessage.not_before <= moment))
                .order_by(NotifyMessage.slot_at, NotifyMessage.id).limit(limit)).all())

    def _claim(self, message_id):
        """pending -> sending одним UPDATE: условия инварианта 1 в нем же; send_started_at ставится здесь.
        Возвращает (текст, tg_chat_id, взятий, тип чата, тема) или None (не взята: чат не подходит или уже взята)."""
        moment = self._clock()
        with self._sessions() as db, db.begin():
            row = db.execute(text(
                "UPDATE notify_message m SET status = 'sending', attempts = m.attempts + 1, "
                "send_started_at = :now, not_before = NULL "
                "FROM notify_chat c "
                "WHERE m.id = :id AND m.status = 'pending' AND (m.not_before IS NULL OR m.not_before <= :now) "
                "AND c.id = m.chat_id AND c.status = 'active' AND c.paused_at IS NULL AND c.consent_at IS NOT NULL "
                "AND cardinality(c.kinds) > 0 "
                "RETURNING m.text, c.tg_chat_id, m.attempts, c.chat_type, c.tg_thread_id"),
                {"id": message_id, "now": moment}).first()
            if row is not None:
                return row.text, row.tg_chat_id, row.attempts, row.chat_type, row.tg_thread_id
            # не взята: если это не пауза после 429 (время еще не пришло), условия не выполнены -> cancelled
            cancelled = db.execute(text(
                "UPDATE notify_message m SET status = 'cancelled', error = 'chat_not_allowed' "
                "WHERE m.id = :id AND m.status = 'pending' AND (m.not_before IS NULL OR m.not_before <= :now) "
                "AND NOT EXISTS (SELECT 1 FROM notify_chat c WHERE c.id = m.chat_id AND c.status = 'active' "
                "AND c.paused_at IS NULL AND c.consent_at IS NOT NULL AND cardinality(c.kinds) > 0)"),
                {"id": message_id, "now": moment}).rowcount
        if cancelled:
            self.counts["cancelled"] += 1
        return None

    def _cancel_if_held(self, message_id) -> bool:
        """Клиент остановлен полной ступенью (#627): готовая сводка не уходит, строка отменяется (`service_hold`), окно
        сводки не сдвигается (отмененные его не двигают) и после снятия остановки войдет в следующую."""
        moment = self._clock()
        with self._sessions() as db, db.begin():
            client_id = db.scalar(select(NotifyMessage.client_id).where(NotifyMessage.id == message_id,
                                                                        NotifyMessage.status == "pending"))
            if client_id is None or not service_hold.is_held(db, client_id, service_hold.FULL, moment):
                return False
            db.execute(update(NotifyMessage).where(NotifyMessage.id == message_id, NotifyMessage.status == "pending")
                       .values(status="cancelled", error="service_hold"))
        self.counts["service_hold"] += 1
        return True

    def _pace(self) -> None:
        """Не меньше 50 мс между запросами к Telegram."""
        if self._last_request is not None:
            wait = MIN_GAP - (self._mono() - self._last_request)
            if wait > 0:
                self._sleep(wait)

    def send_pending(self, api: TelegramApi) -> None:
        sent_chats: set = set()  # по tg_chat_id: один Telegram-чат могут привязать несколько клиентов
        total = 0
        for message_id, chat_id, pending_tg_chat in self._pending(self._max):
            if total >= self._max:
                self.counts["run_limit"] += 1
                break
            if pending_tg_chat in sent_chats:  # одно сообщение в Telegram-чат за прогон (предел 1 в секунду)
                self.counts["deferred_same_chat"] += 1
                continue
            if self._cancel_if_held(message_id):
                continue
            claimed = self._claim(message_id)
            if claimed is None:
                continue
            body, tg_chat_id, attempts, chat_type, thread = claimed
            sent_chats.add(pending_tg_chat)
            sent_chats.add(tg_chat_id)  # id мог смениться (миграция группы) между выборкой и взятием
            total += 1
            self._pace()
            payload = {"chat_id": tg_chat_id, "text": body, "link_preview_options": {"is_disabled": True}}
            if thread is not None:
                payload["message_thread_id"] = thread
            reply = api.call("sendMessage", payload)
            self._last_request = self._mono()
            if self._settle(message_id, chat_id, tg_chat_id, attempts, reply, chat_type, thread):
                break  # 429 или нет соединения: дальше в этом прогоне не шлем

    def _settle(self, message_id, chat_id, tg_chat_id, attempts: int, reply, chat_type: str,
                thread: Optional[int] = None) -> bool:
        """Записать исход. True: прогон надо остановить."""
        moment = self._clock()
        if reply.kind == OK:
            result = reply.result if isinstance(reply.result, dict) else {}
            mid = result.get("message_id")
            with self._sessions() as db, db.begin():
                done = db.execute(update(NotifyMessage).where(NotifyMessage.id == message_id,
                                                              NotifyMessage.status == "sending")
                                  .values(status="sent", error=None,
                                          tg_message_id=mid if isinstance(mid, int) and not isinstance(mid, bool)
                                          else None)).rowcount
                if done:  # строку успел забрать кто-то другой: отправку не записываем и в чат
                    db.execute(update(NotifyChat).where(NotifyChat.id == chat_id).values(last_sent_at=moment))
            self.counts["sent" if done else "settle_lost"] += 1
            return False
        if reply.kind == RETRY:  # точно не принято: 429 или соединение не установлено
            pause = timedelta(seconds=reply.retry_after) if reply.retry_after else RETRY_NO_CONNECTION
            code = "rate_limited" if reply.code == 429 else "no_connection"
            if attempts >= MAX_ATTEMPTS:
                self._finish(message_id, "failed", code)
                self.counts["failed"] += 1
            else:
                self._finish(message_id, "pending", code, not_before=moment + pause)
                self.counts["retry_" + code] += 1
            return True
        if reply.kind == UNKNOWN_REPLY:  # сообщение могло выйти: повтора нет
            self._finish(message_id, "unknown", "http_%d" % reply.code if reply.code else "no_reply")
            self.counts["unknown"] += 1
            return False
        if reply.kind == REJECTED:
            return self._rejected(message_id, chat_id, tg_chat_id, attempts, reply, moment, chat_type, thread)
        self._finish(message_id, "unknown", "bad_outcome")
        self.counts["unknown"] += 1
        return False

    def _rejected(self, message_id, chat_id, tg_chat_id, attempts, reply, moment, chat_type, thread=None) -> bool:
        if reply.code == 400 and is_topic_closed(reply.description):
            # тема закрыта: обратимо, привязку не блокируем; сводка не уходит, ее содержимое войдет в следующую,
            # когда тему откроют (окно сводки считается от последней отправленной)
            self._finish(message_id, "cancelled", "topic_closed")
            self.counts["topic_closed"] += 1
            return False
        reason = blocked_reason(reply.code, reply.description, chat_type)
        if reason is not None:
            with self._sessions() as db, db.begin():
                if is_topic_error(reply.description):
                    # пропала только тема: другие привязки чата не трогаем, а привязку, которую успели перенести
                    # в другую тему, не блокируем (сравниваем тему из запроса)
                    block_binding(db, chat_id, reason, thread)
                else:
                    block(db, tg_chat_id, reason)  # чат blocked, его сводки cancelled; это сообщение еще sending
                self._finish_in(db, message_id, "cancelled", reason)
            self.counts["blocked"] += 1
            return False
        if reply.migrate_to_chat_id is not None:  # группа стала супергруппой: сообщение не считается отправленным
            with self._sessions() as db, db.begin():
                moved = migrate(db, tg_chat_id, reply.migrate_to_chat_id)
                if moved:
                    self._finish_in(db, message_id, "pending", "migrated")
                else:  # id не похож на супергруппу или чат не группа: не перенаправляем
                    self._finish_in(db, message_id, "failed", "migrate_refused")
            self.counts["migrated" if moved else "failed"] += 1
            return False
        if reply.code == 401:  # токен отозван: ничего не уйдет, строку не теряем
            if attempts >= MAX_ATTEMPTS:
                self._finish(message_id, "failed", "unauthorized")
            else:
                self._finish(message_id, "pending", "unauthorized", not_before=moment + timedelta(minutes=30))
            self.counts["unauthorized"] += 1
            return True
        self._finish(message_id, "failed", "rejected_%d" % (reply.code or 0))
        self.counts["failed"] += 1
        return False

    def _finish(self, message_id, status: str, error: str, not_before: Optional[datetime] = None) -> bool:
        with self._sessions() as db, db.begin():
            return self._finish_in(db, message_id, status, error, not_before)

    @staticmethod
    def _finish_in(db, message_id, status: str, error: str, not_before: Optional[datetime] = None) -> bool:
        return bool(db.execute(update(NotifyMessage).where(NotifyMessage.id == message_id,
                                                           NotifyMessage.status == "sending")
                               .values(status=status, error=error[:64], not_before=not_before)).rowcount)


def main() -> int:
    from echo_api import weekly_report
    from echo_api.database import session_factory

    # Недельный отчет (Issue #719, docs/WEEKLY-REPORT.md, раздел 8): сборка первым шагом, до проверки бота и вне замка
    # сводок. Ненастроенный бот останавливает только отправку, сбой сборки (safe_run) сводки не останавливает.
    try:
        factory = session_factory()
        report = weekly_report.safe_run(factory)
    except Exception:  # noqa: BLE001 - база недоступна: сводки скажут об этом сами
        factory, report = None, Counter({"error": 1})
    try:
        counts = Runner(factory or session_factory()).run_once()
    except crypto.KeyUnavailable:
        print("ошибка: ключ шифрования недоступен", file=sys.stderr)
        return 1
    except Exception as e:  # база недоступна и т. п.: только тип, без текста ошибки
        print("ошибка: %s" % type(e).__name__, file=sys.stderr)
        return 1
    counts.update({"report_" + k: v for k, v in report.items()})
    print("итог: " + (", ".join("%s=%d" % kv for kv in sorted(counts.items())) or "ничего не сделано"))
    return 0
