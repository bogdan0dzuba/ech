"""Прогон отправки сводок: `python -m echo_api.notify run` (таймер echo-notify.timer, раз в 5 минут). Решение 51.

Инварианты (docs/TELEGRAM-NOTIFY.md):
1. без согласия ничего: условие active / не на паузе / есть согласие / есть kinds проверяется в том же UPDATE, который
   берет строку в отправку; иначе строка cancelled;
2. один слот = одно сообщение: UNIQUE (chat_id, slot_at), INSERT ... ON CONFLICT DO NOTHING; взятие pending ->
   sending одним UPDATE, который ставит send_started_at; запрос уходит только если этот UPDATE вернул строку;
3. неизвестный исход не повторяется: таймаут после отправки, 5xx, ответ не от Telegram, упавший процесс (sending
   старше 10 минут) дают unknown, автоповтора нет. Повтор только после 429 и при несостоявшемся соединении; у сводок
   не больше 3 взятий, затем failed (у недельного отчета предела взятий нет, см. п. 7);
4. 403 и «чат не найден»: чат blocked, сводки cancelled; migrate_to_chat_id: обновить id, строка остается pending;
5. один запуск за раз: pg_try_advisory_lock(97, 0);
6. пределы Telegram: по одному сообщению, не меньше 50 мс между ними, один слот на чат за прогон, не больше 1000
   сообщений за прогон, 429 останавливает прогон. У отчетов первый 429 прогона пропускает только свой чат (предел
   бывает у одного чата), второй, у другого чата, значит общий предел и останавливает прогон; строки после 429
   берутся последними, сначала те, которые брали реже.
7. отчеты за неделю и месяц и примеры (Issue #722, docs/WEEKLY-REPORT.md, раздел 7.2) идут второй очередью той же
   машины (таблица notify_report_message, ключ (chat_id, period, week_start)) после сводок: те же инварианты 1-6
   (предел 1000 сообщений общий на прогон; у отчета повтор после 429, 401 и несостоявшегося соединения без предела
   взятий: границей служит срок годности, потому что следующего выпуска той же недели нет), плюс окно отправки
   10:00-20:00 по Москве, срок годности строки (expires_at, 48 часов от сборки), условие в UPDATE: у чата выбран вид
   отчета этого периода (примеру вид не нужен).
   Сводки и отчет не делят таблицу, слоты и окно сводки; в один Telegram-чат за прогон уходит одно сообщение.
8. база восстановлена из копии (`restore_guard`, Issue #1635): до решения человека не уходит ничего. Что было в очереди
   и что пришло бы за это время, отменяется (`restore_hold`): сообщение могло уйти после копии, второй раз его не шлем,
   окно сводки не сдвигается и войдет в следующую. Запрет только из-за простоя (`run_gap`): очередь ждет, не отменяется.
В вывод, журнал и ошибки не попадают ни токен, ни тексты сводок, ни ответы Telegram: только счетчики и коды.
"""
import hashlib
import sys
import time
import uuid
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from importlib import import_module
from typing import Callable, Optional

from sqlalchemy import delete, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from echo_api import crypto, job_health, service_hold, site_health
from echo_api.models import NotifyChat, NotifyMessage, NotifyReportMessage, NotifyTgUpdate
from echo_api.notify import bot as bot_mod
from echo_api.notify import digest, link, report
from echo_api.notify.webhook import block, block_binding, migrate
from echo_api.publishing import restore_guard
from echo_api.telegram_publisher import OK, REJECTED, RETRY, UNKNOWN_REPLY, TelegramApi, TelegramConfig

RUN_LOCK = (97, 0)  # класс 97: 95 у клиентов публикатора, 96 у его запуска
STALE_AFTER = timedelta(minutes=10)
MAX_ATTEMPTS = 3
MAX_PER_RUN = 1000
MIN_GAP = 0.05  # секунд между сообщениями: до 20 в секунду при пределе Telegram около 30
RETRY_NO_CONNECTION = timedelta(minutes=1)
UPDATES_KEEP = timedelta(days=7)
PENDING_MAX_AGE = timedelta(hours=24)  # старая неотправленная сводка устарела; ее окно войдет в следующую


@dataclass(frozen=True)
class Queue:
    """Очередь отправки: таблица и условие на виды чата. Строки двух очередей имеют одни и те же поля отправки
    (status, attempts, not_before, send_started_at, tg_message_id, error, text), отличается ключ строки."""
    model: type[NotifyMessage] | type[NotifyReportMessage]
    table: str
    kinds_sql: str  # условие на c.kinds: чат согласился на этот вид сообщений
    extra_sql: str = ""  # дополнительное условие взятия на строку m (срок годности)
    prefix: str = ""  # приставка счетчиков итога прогона
    # предел взятий строки при «точно не принято» (429, нет соединения, 401); None: границей служит срок годности строки
    # (expires_at): отчету недели следующего выпуска нет, а сбой связи на несколько прогонов его не отменяет
    max_attempts: Optional[int] = MAX_ATTEMPTS

    def exhausted(self, attempts: int) -> bool:
        return self.max_attempts is not None and attempts >= self.max_attempts


_DIGEST_KINDS = "ARRAY[%s]::varchar[]" % ", ".join("'%s'" % k for k in digest.KINDS)
DIGESTS = Queue(NotifyMessage, "notify_message", "c.kinds && " + _DIGEST_KINDS)
# отчет уходит в чат, где включен его вид; пример человек попросил сам
_REPORT_KINDS = "(m.period IN ('week_sample', 'month_sample') OR %s)" % " OR ".join(
    "(m.period = '%s' AND c.kinds @> ARRAY['%s']::varchar[])" % pair for pair in link.KIND_OF_PERIOD.items())
REPORTS = Queue(NotifyReportMessage, "notify_report_message", _REPORT_KINDS,
                "AND m.expires_at > :now", "rpt_", None)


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


def not_a_table(reply, chat_type: str) -> bool:
    """Telegram точно отказал самому оформленному сообщению, а не чату: чат, тема и переезд группы разбираются ниже."""
    return (reply.kind == REJECTED and reply.code in (400, 404) and reply.migrate_to_chat_id is None
            and not is_topic_closed(reply.description)
            # «rights» бывает и про саму таблицу: текст покажет, потерял ли бот право писать
            and blocked_reason(reply.code, reply.description, chat_type) in (None, "no_rights"))


def _where(tg_chat_id: int, thread: Optional[int]) -> dict:
    return {"chat_id": tg_chat_id} | ({} if thread is None else {"message_thread_id": thread})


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
        self._queue = DIGESTS  # очередь, которую обрабатывает нынешний проход
        self._total = 0  # отправок за прогон по обеим очередям (предел max_per_run общий)

    def _count(self, key: str, n: int = 1) -> None:
        self.counts[self._queue.prefix + key] += n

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
        if held := self._restore_block():
            if held != "run_gap":
                self.create_slots()  # строка слота нужна и отмененная: после снятия запрета он не создастся снова
                self.cancel_restored()
            self.counts["restore_hold"] += 1
            return self.counts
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
        api = TelegramApi(TelegramConfig(token), self._transport)
        self._total = 0
        sent_chats: set = set()  # по tg_chat_id: одно сообщение в Telegram-чат за прогон (сводка, затем отчет)
        if self.send_pending(api, sent_chats):
            return self.counts  # 429 или нет соединения: отчету в этом прогоне тоже не шлем
        self._queue = REPORTS
        try:
            self.send_reports(api, sent_chats)
        finally:
            self._queue = DIGESTS
        return self.counts

    # ---------- 0. запрет после восстановления базы ----------
    def _restore_block(self) -> Optional[str]:
        with self._sessions() as db:
            return restore_guard.outbound_block(db)

    def cancel_restored(self) -> None:
        with self._sessions() as db, db.begin():
            for model in (NotifyMessage, NotifyReportMessage):
                self.counts["restore_cancelled"] += db.execute(update(model).where(model.status == "pending").values(
                    status="cancelled", error="restore_hold")).rowcount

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
        # отчет: зависшая отправка тоже unknown без повтора, непринятая за срок годности (48 часов) отменяется
        with self._sessions() as db, db.begin():
            n = db.execute(update(NotifyReportMessage)
                           .where(NotifyReportMessage.status == "sending",
                                  NotifyReportMessage.send_started_at < moment - STALE_AFTER)
                           .values(status="unknown", error="stale_sending")).rowcount
            self.counts["rpt_stale_to_unknown"] += n
            n = db.execute(update(NotifyReportMessage)
                           .where(NotifyReportMessage.status == "pending", NotifyReportMessage.expires_at <= moment)
                           .values(status="cancelled", error="expired")).rowcount
            self.counts["rpt_expired"] += n

    def cleanup(self) -> None:
        moment = self._clock()
        with self._sessions() as db, db.begin():
            n = db.execute(delete(NotifyTgUpdate).where(NotifyTgUpdate.received_at < moment - UPDATES_KEEP)).rowcount
        self.counts["updates_deleted"] += n
        # тексты отчета (числа сайта клиента) не хранятся дольше срока хранения отчетов
        with self._sessions() as db, db.begin():
            n = db.execute(delete(NotifyReportMessage).where(
                NotifyReportMessage.created_at < moment - timedelta(days=site_health.HISTORY_DAYS))).rowcount
        self.counts["rpt_deleted"] += n

    # ---------- 2. слоты ----------
    def create_slots(self) -> None:
        moment = self._clock()
        with self._sessions() as db:
            chats = list(db.scalars(select(NotifyChat).where(
                NotifyChat.status == "active", NotifyChat.paused_at.is_(None), NotifyChat.consent_at.is_not(None),
                text(link.person_allowed()),
                NotifyChat.kinds.overlap(list(digest.KINDS)),  # нет видов сводок (только отчет или пусто): не слать
                service_hold.not_held(NotifyChat.client_id, service_hold.FULL, moment))  # полная остановка (#627)
                .order_by(NotifyChat.linked_at, NotifyChat.id)))
            due = {f: digest.due_slots(f, moment) for f in {chat.frequency for chat in chats}}
            # служба ходит раз в 5 минут, а слот живет 3 часа: почти всегда он уже создан, чат тогда не трогаем
            made = {(chat_id, slot) for chat_id, slot in db.execute(
                select(NotifyMessage.chat_id, NotifyMessage.slot_at).where(
                NotifyMessage.slot_at.in_({slot for slots in due.values() for slot in slots}),
                NotifyMessage.chat_id.in_([chat.id for chat in chats])))}
        for chat in chats:
            try:
                for slot in due[chat.frequency]:
                    if (chat.id, slot) not in made:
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
                    or not set(chat.kinds or ()) & set(digest.KINDS)):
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
            said = digest.build(db, chat.client_id, chat.kinds, start, slot)
            empty = said is None
            body, rich = ("", None) if said is None else (str(said), said.rich)
            made = db.execute(
                pg_insert(NotifyMessage).values(
                    id=uuid.uuid4(), client_id=chat.client_id, chat_id=chat.id, slot_at=slot, window_from=start,
                    window_to=slot, text=body, rich=rich, text_sha256=hashlib.sha256(body.encode("utf-8")).hexdigest(),
                    status="skipped" if empty else "pending", attempts=0, created_at=self._clock())
                .on_conflict_do_nothing(constraint="uq_notify_message_slot")
                .returning(NotifyMessage.id)).first()
        if made is not None:
            self.counts["slot_skipped" if empty else "slot_created"] += 1

    # ---------- 3. отправка ----------
    def _pending(self, limit: int) -> list:
        moment = self._clock()
        model = self._queue.model
        # отчет с недавним 429 идет после остальных, среди таких сначала те, кого спрашивали реже: чат с собственным
        # пределом не держит очередь каждый прогон
        report = NotifyReportMessage
        order = ((report.error.is_not_distinct_from("rate_limited"), report.attempts, report.created_at)
                 if self._queue is REPORTS else (NotifyMessage.slot_at,))
        with self._sessions() as db:
            return list(db.execute(
                select(model.id, model.chat_id, NotifyChat.tg_chat_id)
                .join(NotifyChat, NotifyChat.id == model.chat_id)
                .where(model.status == "pending", (model.not_before.is_(None)) | (model.not_before <= moment))
                .order_by(*order, model.id).limit(limit)).all())

    def _claim(self, message_id):
        """pending -> sending одним UPDATE: условия инварианта 1 в нем же; send_started_at ставится здесь.
        Возвращает (текст, tg_chat_id, взятий, тип чата, тема, таблица) или None (не взята: чат не
        подходит или уже взята)."""
        moment = self._clock()
        q = self._queue
        allowed = ("c.status = 'active' AND c.paused_at IS NULL AND c.consent_at IS NOT NULL AND "
                   + link.person_allowed("c") + " AND " + q.kinds_sql)
        with self._sessions() as db, db.begin():
            row = db.execute(text(
                "UPDATE %s m SET status = 'sending', attempts = m.attempts + 1, "
                "send_started_at = :now, not_before = NULL "
                "FROM notify_chat c "
                "WHERE m.id = :id AND m.status = 'pending' AND (m.not_before IS NULL OR m.not_before <= :now) "
                "AND c.id = m.chat_id AND %s %s "
                "RETURNING m.text, c.tg_chat_id, m.attempts, c.chat_type, c.tg_thread_id, m.rich"
                % (q.table, allowed, q.extra_sql)),
                {"id": message_id, "now": moment}).first()
            if row is not None:
                return row.text, row.tg_chat_id, row.attempts, row.chat_type, row.tg_thread_id, row.rich
            # не взята: если это не пауза после 429 (время еще не пришло), условия не выполнены -> cancelled
            cancelled = db.execute(text(
                "UPDATE %s m SET status = 'cancelled', error = 'chat_not_allowed' "
                "WHERE m.id = :id AND m.status = 'pending' AND (m.not_before IS NULL OR m.not_before <= :now) "
                "AND NOT EXISTS (SELECT 1 FROM notify_chat c WHERE c.id = m.chat_id AND %s)" % (q.table, allowed)),
                {"id": message_id, "now": moment}).rowcount
        if cancelled:
            self._count("cancelled")
        return None

    def _cancel_if_held(self, message_id) -> bool:
        """Клиент остановлен полной ступенью (#627): готовая сводка не уходит, строка отменяется (`service_hold`), окно
        сводки не сдвигается (отмененные его не двигают) и после снятия остановки войдет в следующую. Отчет недели
        после снятия остановки не повторяется: у него срок годности."""
        moment = self._clock()
        model = self._queue.model
        with self._sessions() as db, db.begin():
            client_id = db.scalar(select(model.client_id).where(model.id == message_id, model.status == "pending"))
            if client_id is None or not service_hold.is_held(db, client_id, service_hold.FULL, moment):
                return False
            db.execute(update(model).where(model.id == message_id, model.status == "pending")
                       .values(status="cancelled", error="service_hold"))
        self._count("service_hold")
        return True

    def _take(self, message_id):
        """Все условия отправки прямо перед запросом: окно отчета, запрет после восстановления базы, остановка клиента,
        согласие чата (_claim)."""
        if self._queue is REPORTS and not report.in_window(self._clock()):
            self._count("outside_window")  # прогон перешел за 20:00: строка ждет следующего окна
            return None
        if self._restore_block():  # запрет включили посреди прогона: строку разберет следующий прогон
            self.counts["restore_hold"] += 1
            return None
        if self._cancel_if_held(message_id):
            return None
        return self._claim(message_id)

    def _requeue_as_text(self, message_id) -> bool:
        """Таблица точно не вышла: строка снова ждет отправки, уже без таблицы. Попытка та же самая."""
        model = self._queue.model
        with self._sessions() as db, db.begin():
            return bool(db.execute(update(model).where(model.id == message_id, model.status == "sending")
                                   .values(status="pending", rich=None, error="table_refused",
                                           attempts=model.attempts - 1)).rowcount)

    def _pace(self) -> None:
        """Не меньше 50 мс между запросами к Telegram."""
        if self._last_request is not None:
            wait = MIN_GAP - (self._mono() - self._last_request)
            if wait > 0:
                self._sleep(wait)

    def send_pending(self, api: TelegramApi, sent_chats: Optional[set] = None) -> bool:
        """Отправить готовые строки очереди. True: прогон надо остановить (429, нет соединения, отозван токен).
        sent_chats по tg_chat_id: один Telegram-чат могут привязать несколько клиентов."""
        sent_chats = set() if sent_chats is None else sent_chats
        limited = False  # в этом прогоне уже был 429 на отчете
        for message_id, chat_id, pending_tg_chat in self._pending(self._max):
            if self._total >= self._max:
                self._count("run_limit")
                break
            if pending_tg_chat in sent_chats:  # одно сообщение в Telegram-чат за прогон (предел 1 в секунду)
                self._count("deferred_same_chat")
                continue
            claimed = self._take(message_id)
            if claimed is None:
                continue
            body, tg_chat_id, attempts, chat_type, thread, rich = claimed
            sent_chats.add(pending_tg_chat)
            sent_chats.add(tg_chat_id)  # id мог смениться (миграция группы) между выборкой и взятием
            self._total += 1
            self._pace()
            reply = None
            if rich:
                reply = api.call("sendRichMessage", _where(tg_chat_id, thread) | {"rich_message": {"html": rich}})
            if reply is not None and not_a_table(reply, chat_type):  # таблица не вышла: тот же отчет текстом
                self._last_request = self._mono()
                self._count("table_refused")
                if not self._requeue_as_text(message_id):
                    self._count("settle_lost")
                    continue
                self._pace()
                # пока ждали ответа, отчет могли отключить, а окно отправки закончиться: берем строку заново
                claimed = self._take(message_id)
                if claimed is None:
                    continue
                body, tg_chat_id, attempts, chat_type, thread, _ = claimed
                sent_chats.add(tg_chat_id)
                reply = None
            if reply is None:
                reply = api.call("sendMessage", _where(tg_chat_id, thread)
                                 | {"text": body, "link_preview_options": {"is_disabled": True}})
            self._last_request = self._mono()
            if self._settle(message_id, chat_id, tg_chat_id, attempts, reply, chat_type, thread):
                if self._queue is REPORTS and reply.code == 429 and not limited:
                    limited = True  # возможно, предел только у этого чата: проверяем одним следующим
                    continue
                return True  # 429 или нет соединения: дальше в этом прогоне не шлем
        return False

    def send_reports(self, api: TelegramApi, sent_chats: Optional[set] = None) -> bool:
        """Отчеты и примеры: только в окне 10:00-20:00 по Москве (вне его строки ждут, срок годности 48 часов
        от сборки). Остальное как у сводок (send_pending)."""
        if not report.in_window(self._clock()):
            self.counts["rpt_outside_window"] += 1
            return False
        return self.send_pending(api, sent_chats)

    def _settle(self, message_id, chat_id, tg_chat_id, attempts: int, reply, chat_type: str,
                thread: Optional[int] = None) -> bool:
        """Записать исход. True: прогон надо остановить."""
        moment = self._clock()
        model = self._queue.model
        if reply.kind == OK:
            result = reply.result if isinstance(reply.result, dict) else {}
            mid = result.get("message_id")
            with self._sessions() as db, db.begin():
                # чат раньше сообщения, как у всех: кнопка «Отправить отчет» держит чат и ждет эту строку (Issue #1514)
                db.execute(select(NotifyChat.id).where(NotifyChat.id == chat_id).with_for_update(key_share=True))
                done = db.execute(update(model).where(model.id == message_id, model.status == "sending")
                                  .values(status="sent", error=None,
                                          tg_message_id=mid if isinstance(mid, int) and not isinstance(mid, bool)
                                          else None)).rowcount
                if done:  # строку успел забрать кто-то другой: отправку не записываем и в чат
                    db.execute(update(NotifyChat).where(NotifyChat.id == chat_id).values(last_sent_at=moment))
            self._count("sent" if done else "settle_lost")
            return False
        if reply.kind == RETRY:  # точно не принято: 429 или соединение не установлено
            pause = timedelta(seconds=reply.retry_after) if reply.retry_after else RETRY_NO_CONNECTION
            code = "rate_limited" if reply.code == 429 else "no_connection"
            if self._queue.exhausted(attempts):
                self._finish(message_id, "failed", code)
                self._count("failed")
            else:
                self._finish(message_id, "pending", code, not_before=moment + pause)
                self._count("retry_" + code)
            return True
        if reply.kind == UNKNOWN_REPLY:  # сообщение могло выйти: повтора нет
            self._finish(message_id, "unknown", "http_%d" % reply.code if reply.code else "no_reply")
            self._count("unknown")
            return False
        if reply.kind == REJECTED:
            return self._rejected(message_id, chat_id, tg_chat_id, attempts, reply, moment, chat_type, thread)
        self._finish(message_id, "unknown", "bad_outcome")
        self._count("unknown")
        return False

    def _rejected(self, message_id, chat_id, tg_chat_id, attempts, reply, moment, chat_type, thread=None) -> bool:
        if reply.code == 400 and is_topic_closed(reply.description):
            # тема закрыта: обратимо, привязку не блокируем; сводка не уходит, ее содержимое войдет в следующую,
            # когда тему откроют (окно сводки считается от последней отправленной); отчет недели не повторяется
            self._finish(message_id, "cancelled", "topic_closed")
            self._count("topic_closed")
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
            self._count("blocked")
            return False
        if reply.migrate_to_chat_id is not None:  # группа стала супергруппой: сообщение не считается отправленным
            with self._sessions() as db, db.begin():
                moved = migrate(db, tg_chat_id, reply.migrate_to_chat_id)
                if moved:
                    self._finish_in(db, message_id, "pending", "migrated")
                else:  # id не похож на супергруппу или чат не группа: не перенаправляем
                    self._finish_in(db, message_id, "failed", "migrate_refused")
            self._count("migrated" if moved else "failed")
            return False
        if reply.code == 401:  # токен отозван: ничего не уйдет, строку не теряем
            if self._queue.exhausted(attempts):
                self._finish(message_id, "failed", "unauthorized")
            else:
                self._finish(message_id, "pending", "unauthorized", not_before=moment + timedelta(minutes=30))
            self._count("unauthorized")
            return True
        self._finish(message_id, "failed", "rejected_%d" % (reply.code or 0))
        self._count("failed")
        return False

    def _finish(self, message_id, status: str, error: str, not_before: Optional[datetime] = None) -> bool:
        with self._sessions() as db, db.begin():
            return self._finish_in(db, message_id, status, error, not_before)

    def _finish_in(self, db, message_id, status: str, error: str, not_before: Optional[datetime] = None) -> bool:
        model = self._queue.model
        return bool(db.execute(update(model).where(model.id == message_id, model.status == "sending")
                               .values(status=status, error=error[:64], not_before=not_before)).rowcount)


@dataclass(frozen=True)
class Work:
    """Одна работа прогона. call: «модуль:функция», получает фабрику сессий и отдает счетчики или код итога. broken:
    счетчики неудач; если они есть, а ни одного из fine нет, работа не получилась. idle: счетчики «делать было нечего»;
    hours: имя перечня часов в модуле, вне их пустой итог ничего не доказывает (`job_health`); later: после неудачи
    повтор не сразу, поэтому пустой проход ее не снимает. Имя счетчика покрывает и свои виды: failed_x, failed:x."""
    job: str
    prefix: str
    label: str
    call: str
    broken: tuple = ()
    fine: tuple = ()
    idle: tuple = ()
    hours: str = ""
    later: bool = False


HERE = "echo_api.notify.sender:"
DIGEST = Work("digest", "", "", HERE + "_digests",
              ("slot_error", "token_unreadable", "unauthorized", "retry", "unknown", "failed",
               "rpt_unauthorized", "rpt_retry", "rpt_unknown", "rpt_failed"), ("sent", "rpt_sent"), ("no_bot",),
              later=True)
WORKS = (
    # срок тарифа начинается с первой статьи на сайте: до отчетов, чтобы они видели настоящий срок
    Work("tariff", "tariff_", "начало срока тарифов", HERE + "_tariffs", ("error",), ("started",)),
    # Недельный отчет (Issue #719, docs/WEEKLY-REPORT.md, раздел 8): сборка первым шагом, до проверки бота и вне замка
    # сводок. Ненастроенный бот останавливает только отправку, сбой сборки (safe_run) сводки не останавливает.
    Work("weekly_report", "report_", "недельный отчет", "echo_api.weekly_report:safe_run", ("error",), ("built",)),
    Work("monthly_report", "month_", "месячный отчет", "echo_api.monthly_report:safe_run", ("error",), ("built",)),
    DIGEST,
    # застой в ходе работы клиентов (поручение 18.12, направление 6, решение 1257): раз в час, оповещение команде;
    # считается и при сбое сводок (их сбой не должен глушить застой, приемка PR 964, Н3), свой сбой не меняет код выхода
    Work("stall", "stall_", "застой клиентов", "echo_api.client_stall:run", ("failed",), ("clients",),
         ("skipped_recent",)),
    Work("queue", "queue_", "сводка очереди", "echo_api.client_stall:daily", idle=("skipped_rest",),
         hours="DIGEST_HOURS"),
    # формат статей клиента ждет команду (Issue #1020): одно сообщение на предложение
    Work("format_requests", "format_", "формат статей", "echo_api.format_requests:run",
         ("send_failed", "client_failed"), ("sent",), ("no_chat",)),
    # санкции Google смотрит человек (Issue #2037): раз в месяц просьба команде
    Work("google_check", "gcheck_", "проверка санкций Google", "echo_api.google_check:run", ("send_failed",), ("sent",),
         ("no_chat", "skipped_rest"), "DIGEST_HOURS", later=True),
    # письма клиентам без Telegram (Issue #626): после сводок, свой сбой им не мешает и код выхода не меняет
    Work("client_mail", "mail_", "письма клиентам", "echo_api.client_mail:run", ("down", "failed", "unknown"),
         ("sent",), ("mail_off",), "HOURS", later=True),
    # приходы на счет компании (Issue #1595): без токена и чата ничего не делает; об отказе и молчании банка сама пишет
    # в свой чат, поэтому здесь это не сбой (idle), а недоставка в чат сбой
    Work("bank_income", "bank_", "приходы на счет", "echo_api.bank_income:run", ("tg_rejected", "tg_retry"), ("sent",),
         ("failed",)),
    # отчеты сотрудникам: что не ушло сразу после проверки (отказ связи, перезапуск службы)
    Work("site_bot", "site_", "диагностика сайтов", "echo_api.notify.site_bot:deliver",
         ("failed", "retry"), ("sent",), later=True),
    # операции счетов в «Финансы» (Issue #1613): тем же токеном, раз в час
    Work("bank_ledger", "ledger_", "операции счетов", "echo_api.finance.bank_sync:run",
         ("failed", "refused"), ("read",), later=True),
    # описание и команды бота: отправляются, только когда сменился бот или текст
    Work("bot_profile", "profile_", "описание бота", "echo_api.notify.profile:sync", ("failed",), (), ("none",)),
)
# запасной канал оповещений команде на случай потери базы или ключа (Issue #628); свой сбой сводки не останавливает
CHANNEL = Work("alert_channel", "alert_channel_", "запасной канал оповещений", "echo_api.alert_channel:refresh",
               ("invalid",), (), ("no_bot", "no_chat"))
ALWAYS_IDLE = ("restore_hold", "busy", "skipped_busy")


def _tariffs(factory) -> Counter:
    from echo_api import work_access

    with factory() as db:
        return work_access.start_waiting(db)


def _digests(factory) -> Counter:
    return Runner(factory).run_once()


def perform(work: Work, counts: Counter) -> bool:
    """Выполнить работу, записать итог в счетчики и `job_health`. False: исключение; наружу только его тип."""
    from echo_api.database import session_factory

    try:
        module, _, name = work.call.partition(":")
        home = import_module(module)
        result = getattr(home, name)(session_factory())
        found = Counter({result: 1} if isinstance(result, str) else result)
        resting = bool(work.hours) and not +found and datetime.now(digest.MSK).hour not in getattr(home, work.hours)
    except Exception as e:  # noqa: BLE001 - сбой одной работы не останавливает остальные
        what = "ключ шифрования недоступен" if isinstance(e, crypto.KeyUnavailable) else type(e).__name__
        print("%s: ошибка %s" % (work.label, what) if work.label else "ошибка: " + what, file=sys.stderr)
        if work.prefix:
            counts[work.prefix + "error"] += 1
        job_health.failed(work.job, type(e).__name__)
        return False
    counts.update({work.prefix + k: v for k, v in found.items()})

    def seen(names) -> list[str]:
        return sorted(k for k in +found if any(k == n or k.startswith((n + "_", n + ":")) for n in names))

    if (bad := seen(work.broken)) and not seen(work.fine):
        job_health.failed(work.job, job_health.ALL + bad[0])
    elif resting or seen(work.idle + ALWAYS_IDLE):
        job_health.idle(work.job)
    elif work.later and not +found:
        job_health.empty(work.job)
    else:
        job_health.ok(work.job)
    return True


def main() -> int:
    from echo_api.database import session_factory

    counts = Counter[str]()
    done = {work.job: perform(work, counts) for work in WORKS}
    rc = 0 if done["digest"] else 1  # свой сбой меняет код выхода только у сводок: тогда срабатывает OnFailure службы
    if not rc:
        perform(CHANNEL, counts)
    try:  # одно сообщение команде о работах, которые не удаются дольше своего срока (Issue #1635)
        counts["jobs_failing"] += job_health.report(session_factory())
    except Exception as e:  # noqa: BLE001 - только тип, без текста
        print("сбой фоновых работ: сообщение не собрано (%s)" % type(e).__name__, file=sys.stderr)
    if rc:
        return rc
    print("итог: " + (", ".join("%s=%d" % kv for kv in sorted(counts.items())) or "ничего не сделано"))
    # мертвый бот: запуск должен считаться сбоем (раньше код 0, аудит A8-03), тогда срабатывает OnFailure службы
    if any(counts[k] for k in ("unauthorized", "rpt_unauthorized", "token_unreadable")):
        print("ошибка: бот не принят Telegram или токен не читается", file=sys.stderr)
        return 1
    return 0
