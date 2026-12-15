"""Публикатор: согласованные статьи и варианты по каналам, без дублей, без пачек (Issue #95, решения 19, 33, 35, 42, 47).

Один запуск (`Publisher.run_once`, таймер раз в 5 минут) делает по порядку:
1. `publishing` без heartbeat дольше 10 минут -> `unknown` (процесс упал во время вызова), оповещение.
2. Сверка `unknown` у площадок с автоматической сверкой (WordPress, блог), не раньше 10 минут после начала попытки.
   found -> published; not_found -> pending, но не больше одного автоповтора на строку (второй раз решает человек);
   ambiguous -> решает человек. ReconcileTooEarly и ReconcileError оставляют unknown без оповещения.
   Площадки без автоматической сверки (Telegram, Тильда): unknown решает человек (`content.resolve_unknown`).
3. Захват: под `pg_advisory_xact_lock` клиента в одной транзакции проверяются согласование (approved = content),
   пауза клиента, дата календаря, суточный предел канала (скользящие 24 часа: publishing, unknown и published
   с началом попытки за сутки), для варианта канала еще вышедшая статья на сайте; затем условный UPDATE
   `pending -> publishing` с attempt_id, временем, heartbeat и хешем того, что уходит. Вызов площадки после commit.
4. Итог пишется только своей попытке (attempt_id): Published -> published; NotSent -> pending с паузой (3 попытки
   всего, затем failed); Rejected -> failed; Unknown и любое неожиданное исключение -> unknown.
5. Оповещение человеку при каждом переходе в unknown и failed: флаг alert_pending в строке снимается только после
   успешной отправки (сбой оповещения состояние публикации не меняет и не теряется).
0а. Выбор клиентов (A-SCALE-01, решение 89): одной выборкой с пределом берутся только клиенты, у которых сейчас есть что
   делать (согласованная статья наступила и клиент не на паузе; unknown к сверке; строка сверки окна после
   восстановления). Адаптеры открываются только для каналов с такой работой. Обход по кругу по курсору в базе
   (publisher_guard.client_cursor): несколько клиентов с нерасходуемой работой (предел суток) не задерживают остальных.
   Захват (шаг 3) по-прежнему перепроверяет все условия под блокировкой клиента: выборка только подсказка.
0. Перед всем: опознание базы (restore_guard.py, Issue #373, решение 86). База восстановлена из копии или перенесена:
   запрет отправки до решения человека, очередь помечается на сверку окна от копии до сбоя (restore_check); такие строки
   сверяются по ключу маркера (шаг 2а) и не захватываются до итога сверки.
Публикатор нейросеть не вызывает и опубликованное не меняет и не удаляет.
"""
import sys
import threading
import time
import uuid
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, case, distinct, func, or_, select, text, update
from sqlalchemy.orm import Session, aliased

from echo_api import site_baseline
from echo_api.models import Article, ArticleVariant, Client, Publication, PublisherGuard, Site

from . import restore_guard
from .base import (
    AMBIGUOUS,
    FOUND,
    NOT_FOUND,
    RECONCILE_MIN_DELAY,
    NotSent,
    NotSentFree,
    Outgoing,
    PublishError,
    ReconcileError,
    ReconcileTooEarly,
    Rejected,
    Unknown,
    fit_target,
)
from .channels import blog_target
from .content import audit, lock_client
from .marker import VariantError, render_variant, sha256_text

STALE_AFTER = timedelta(minutes=10)
RECONCILE_DELAY = timedelta(seconds=RECONCILE_MIN_DELAY)
RECONCILE_BACKOFF = timedelta(minutes=30)
PAGE_RETRY = timedelta(hours=1)
MAX_PAGE_CHECKS = 24  # проверок страницы статьи раз в час до failed с оповещением
WINDOW = timedelta(hours=24)
MAX_ATTEMPTS = 3          # попыток всего на строку до failed (первая и два повтора после NotSent)
MAX_AUTO_FROM_UNKNOWN = 1  # автоповторов после сверки not_found на строку; дальше решает человек
# в пределе считаются попытки за сутки, после которых пост вышел или мог выйти: failed тоже, если строка была в unknown
# (человек мог решить «ошибка», а пост вышел); NotSent и явный отказ площадки предел не тратят
COUNTED = ("publishing", "unknown", "published")  # плюс pending и failed с maybe_posted (см. _used)
ALERT_LOCK = (96, 1)  # pg_try_advisory_lock на рассылку оповещений: два запуска не шлют одно и то же (приемка PR 420, С1)
RUN_LOCK = (96, 0)  # pg_try_advisory_lock на время запуска: один публикатор за раз (класс 96, не 95 у клиентов)
HEARTBEAT_EVERY = 30.0  # секунд реального времени между отметками живости во время вызова площадки
HEARTBEAT_MAX = 300.0  # дольше отметку не обновляем: зависший вызов станет unknown с оповещением (вызов до 2 минут)
MAX_CLIENTS_PER_RUN = 100  # клиентов с работой за один запуск; остальных берет следующий запуск по курсору (A-SCALE-01)
MAX_ALERTS_PER_RUN = 20  # отправок оповещений за один запуск (остальные в следующем запуске)
MAX_ALERT_FAILS_IN_ROW = 3  # неудач подряд: дальше за этот запуск не пробуем (Telegram недоступен)
MAX_RECONCILE_ERRORS = 6  # сбоев сверки перед повтором подряд (раз в 30 минут) до failed с оповещением


def utcnow() -> datetime:
    return datetime.now(UTC)


def stderr_notifier(message: str) -> bool:
    """Только журнал службы. Это не доставка: возвращает False, флаг оповещения остается, число доставок не растет
    (A-INT-01, решение 95). Для боевого запуска служит `telegram_notifier`."""
    print("ALERT " + message, file=sys.stderr, flush=True)
    return False


def telegram_notifier(message: str) -> bool:
    """Оповещение нам в Telegram (alerts.send). True только если Telegram принял сообщение; нет токена, чата, сбой сети,
    отказ Telegram: False. Текст проходит redact (токены и ключи в Telegram не уходят)."""
    from echo_api import alerts
    from echo_api.telegram_publisher import redact

    return alerts.send(redact(message)) is True


def raise_alert(attempt_id=None, *, now: datetime) -> dict:
    """Значения UPDATE для строки, у которой возникло событие оповещения (unknown, failed, итог сверки).
    Новое событие (флаг был снят) пишет попытку, время и счетчик с нуля. Событие, которое еще не подтверждено, сохраняет
    возраст и счетчик: возраст считается от первого неподтвержденного. attempt_id: попытка события; без нее берется
    попытка строки до этого UPDATE (у строки, сброшенной в pending, она уже обнулена)."""
    was = Publication.alert_pending.is_(True)
    return dict(
        alert_pending=True,
        alert_since=case((was, func.coalesce(Publication.alert_since, now)), else_=now),
        alert_tries=case((was, Publication.alert_tries), else_=0),
        # попытка первого неподтвержденного события, как и его возраст и счетчик (приемка PR 420, С4)
        alert_attempt_id=case((was, func.coalesce(Publication.alert_attempt_id, attempt_id)), else_=attempt_id)
        if attempt_id is not None else case((was, Publication.alert_attempt_id), else_=Publication.attempt_id),
    )


@dataclass(frozen=True)
class Claimed:
    publication_id: uuid.UUID
    client_id: uuid.UUID
    attempt_id: uuid.UUID
    attempt_started_at: datetime
    attempts: int
    page_checks: int
    channel: str
    item: Outgoing
    sha256: str
    reconcile_first: bool = False
    prev_attempt_started_at: datetime | None = None
    prev_attempt_sha256: str | None = None
    prev_reconcile_after: datetime | None = None
    reconcile_errors: int = 0


@dataclass
class RunReport:
    counts: Counter = field(default_factory=Counter)

    def add(self, name: str, n: int = 1) -> None:
        self.counts[name] += n


def _reason(exc: BaseException) -> str:
    """Текст только у ошибок площадки (адаптеры обещают в них ни паролей, ни текста статьи); у неожиданных только тип."""
    if not isinstance(exc, PublishError):
        return type(exc).__name__[:300]
    msg = str(exc).replace("\n", " ").strip()
    return ("%s: %s" % (type(exc).__name__, msg) if msg else type(exc).__name__)[:300]


def _run_lock_held(conn) -> bool:
    """Блокировка запуска (pg_try_advisory_lock) еще принадлежит этому соединению. Сбой проверки: считаем, что потеряна."""
    try:
        return bool(conn.execute(text(
            "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND classid = :a AND objid = :b "
            "AND objsubid = 2 AND pid = pg_backend_pid() AND granted)"), {"a": RUN_LOCK[0], "b": RUN_LOCK[1]}).scalar())
    except Exception:
        return False


class Publisher:
    def __init__(self, sessions, source, notifier=stderr_notifier, *, secret: bytes, clock=utcnow, page_ok=None,
                 max_claims_per_client: int = 10, single_run: bool = True, heartbeat_every: float = HEARTBEAT_EVERY,
                 max_clients_per_run: int = MAX_CLIENTS_PER_RUN):
        """sessions: фабрика Session; source.get(db, client_id, channel) -> ChannelAdapter | None;
        page_ok(url) -> bool: страница статьи отвечает 200 (раздел 14.6) до публикации варианта в канал;
        без проверки варианты каналов не публикуются."""
        if not isinstance(secret, bytes) or len(secret) < 32:
            raise ValueError("ECHO_MARKER_SECRET: не короче 32 байт")
        self._sessions = sessions
        self._source = source
        self._notify = notifier
        self._secret = secret
        self._clock = clock
        self._page_ok = page_ok
        self._max_claims = max_claims_per_client
        self._single_run = single_run
        self._heartbeat_every = heartbeat_every
        if max_clients_per_run < 1:
            raise ValueError("max_clients_per_run: не меньше 1")
        self._max_clients = max_clients_per_run
        self._lock_lost = False
        self._lock_held = None  # проверка «блокировка запуска еще за нами», ставится в run_once

    # ---------- запуск ----------
    def run_once(self) -> RunReport:
        """Один запуск. Второй одновременный запуск выходит сразу (блокировка сессии PostgreSQL)."""
        report = RunReport()
        self._lock_lost = False
        if not self._single_run:
            return self._run(report)
        with self._sessions() as lock_db:
            # отдельное соединение в autocommit: блокировка сессии живет, пока оно открыто (упал процесс: снята)
            conn = lock_db.connection(execution_options={"isolation_level": "AUTOCOMMIT"})
            args = {"a": RUN_LOCK[0], "b": RUN_LOCK[1]}
            if not conn.execute(text("SELECT pg_try_advisory_lock(:a, :b)"), args).scalar():
                # другой запуск идет: только зависшие и оповещения (без сверки и захвата, иначе дубль); если тот
                # запуск завис на вызове, его строка без отметки живости станет unknown и человек узнает
                report.add("busy")
                self.recover_stale(report)
                self.send_alerts(report)
                return report
            self._lock_held = lambda: _run_lock_held(conn)
            try:
                return self._run(report)
            finally:
                self._lock_held = None
                try:
                    conn.execute(text("SELECT pg_advisory_unlock(:a, :b)"), args)
                except Exception as e:  # соединение оборвалось: блокировка снята вместе с ним, исходную ошибку не прячем
                    print("run lock unlock: %s" % type(e).__name__, file=sys.stderr, flush=True)

    def _run(self, report: RunReport) -> RunReport:
        held = self.guard_check(report)
        self.recover_stale(report)
        work = self._clients_with_work(held, report)
        for client_id, channels in work:
            if not self._lock_ok(report):  # блокировка потеряна: весь проход по клиентам кончается (оповещения ниже уходят)
                break
            adapters = {}
            try:
                adapters = self._adapters(client_id, channels, report)
                if adapters and self._lock_ok(report):
                    self.reconcile_restored(client_id, adapters, report)
                    self.reconcile_client(client_id, adapters, report)
                    if held:  # запрет после восстановления: только сверка, ни одной отправки
                        continue
                    for _ in range(self._max_claims):
                        if not self._lock_ok(report):
                            break
                        ready = {ch: a for ch, a in adapters.items() if not a.ready()}  # флаг мог встать в запуске
                        claimed = self.claim(client_id, ready, report) if ready else None
                        if claimed is None:
                            break
                        self.publish_claimed(claimed, ready[claimed.channel], report)
            except Exception as e:  # сбой одного клиента не останавливает остальных и оповещения
                # в журнал службы, не в Telegram: иначе сломанное подключение слало бы сообщение каждые 5 минут
                report.add("client_error:" + type(e).__name__)
                print("client %s: %s" % (client_id, type(e).__name__), file=sys.stderr, flush=True)
            finally:
                self._close_all(adapters)
        self.send_alerts(report)
        return report

    def _lock_ok(self, report: RunReport) -> bool:
        """Блокировка запуска еще за нами. Нет (соединение оборвалось, ее мог взять второй запуск): запросов на площадки
        этот запуск больше не делает ни для сверки, ни для публикации; счетчик run_lock_lost растет один раз за запуск."""
        if self._lock_held is None or self._lock_held():
            return True
        if not self._lock_lost:
            self._lock_lost = True
            report.add("run_lock_lost")
        return False

    @staticmethod
    def _close_all(adapters) -> None:
        for adapter in adapters.values():
            try:
                adapter.close()
            except Exception:  # закрытие не должно терять итог
                pass

    def _work_filter(self, now: datetime, held: bool):
        """Условие «у строки сейчас есть работа публикатору» (подсказка для выбора клиентов; захват перепроверяет сам).
        Три вида работы: сверка unknown (не ждет человека, срок пришел; идет и при паузе клиента), сверка окна после
        восстановления (restore_check; то же), захват согласованной наступившей статьи (клиент не на паузе, запрета нет)."""
        due = or_(Publication.reconcile_after.is_(None), Publication.reconcile_after <= now)
        reconcile = and_(Publication.status == "unknown", Publication.needs_human.is_(False), due)
        restored = and_(Publication.status == "pending", Publication.restore_check.is_(True), due)
        if held:  # запрет после восстановления: захватов нет, только сверка
            return or_(reconcile, restored)
        site_pub = aliased(Publication)  # строка сайта той же статьи: вариант канала ждет ее выхода (шаг 3, _build)
        variant_ready = and_(
            ArticleVariant.approved_sha256.is_not(None), ArticleVariant.approved_sha256 == ArticleVariant.content_sha256,
            select(site_pub.id).where(site_pub.article_id == Publication.article_id, site_pub.channel == "site",
                                      site_pub.status.in_(("pending", "publishing", "published"))).exists())
        claimable = and_(
            Publication.status == "pending", Publication.restore_check.is_(False), Client.publishing_paused_at.is_(None),
            or_(Publication.not_before.is_(None), Publication.not_before <= now),
            Article.status == "approved", Article.approved_sha256 == Article.content_sha256,
            Article.withdrawn_at.is_(None), or_(Article.publish_after.is_(None), Article.publish_after <= now),
            or_(Publication.channel == "site", variant_ready))  # анонс без согласования варианта работой не считается
        return or_(reconcile, restored, claimable)

    def _clients_with_work(self, held: bool, report: RunReport) -> list[tuple[uuid.UUID, tuple[str, ...]]]:
        """Не больше max_clients_per_run клиентов с работой и каналы этой работы, по кругу по client_id.

        Короткие выборки (курсор и сама работа, не больше трех) независимо от числа клиентов в базе; клиент без готовой работы
        (в том числе с pending у несогласованной статьи) в выборку не попадает и адаптер для него не открывается.
        Курсор сохраняется сразу, до обработки: клиент, на котором запуск упал, не может остановить круг."""
        now = self._clock()
        with self._sessions() as db, db.begin():
            cursor = db.scalar(select(PublisherGuard.client_cursor).where(PublisherGuard.id == 1))
            q = (select(Publication.client_id, func.array_agg(distinct(Publication.channel)))
                 .join(Article, Article.id == Publication.article_id)
                 .join(Client, Client.id == Publication.client_id)
                 .outerjoin(ArticleVariant, ArticleVariant.id == Publication.variant_id)
                 .where(Publication.status.in_(("pending", "unknown")), Publication.mode == "auto",
                        self._work_filter(now, held))
                 .group_by(Publication.client_id).order_by(Publication.client_id).limit(self._max_clients))
            if cursor is None:
                rows = db.execute(q).all()
            else:  # после курсора, а если до конца круга не хватило до предела, с начала круга до курсора
                rows = db.execute(q.where(Publication.client_id > cursor)).all()
                if len(rows) < self._max_clients:
                    rows += db.execute(q.where(Publication.client_id <= cursor)
                                       .limit(self._max_clients - len(rows))).all()
            if len(rows) < self._max_clients:  # все, у кого есть работа, взяты: следующий запуск начнет сначала
                nxt = None
            else:
                nxt = rows[-1][0]
                report.add("clients_batch_full")
            if nxt != cursor:
                db.execute(update(PublisherGuard).where(PublisherGuard.id == 1).values(client_cursor=nxt))
        report.add("clients_selected", len(rows))
        return [(cid, tuple(sorted(chs))) for cid, chs in rows]

    def _adapters(self, client_id, channels, report) -> dict:
        adapters = {}
        try:
            with self._sessions() as db:
                for channel in channels:
                    adapter = self._source.get(db, client_id, channel)
                    if adapter is None:
                        report.add("no_adapter")
                        continue
                    adapters[channel] = adapter
                    not_ready = adapter.ready()
                    if not_ready:
                        report.add("not_ready:" + not_ready[:40])
                        adapters.pop(channel).close()
            return adapters
        except Exception:
            self._close_all(adapters)
            raise

    # ---------- 0. опознание базы ----------
    def guard_check(self, report: RunReport) -> bool:
        """True: действует запрет отправки после восстановления (включен сейчас или раньше и не снят человеком)."""
        with self._sessions() as db, db.begin():
            st = restore_guard.check(db, self._clock())
        if st.held:
            report.add("restore_hold")
        return st.held

    # ---------- 1. зависшие попытки ----------
    def recover_stale(self, report: RunReport) -> int:
        now = self._clock()
        with self._sessions() as db, db.begin():
            rows = db.execute(
                update(Publication)
                .where(Publication.status == "publishing", Publication.heartbeat_at < now - STALE_AFTER)
                .values(status="unknown", last_reason="stale_publishing", updated_at=now, **raise_alert(now=now),
                        maybe_posted=True, reconcile_after=now + RECONCILE_DELAY)  # отсчет от обнаружения: сайт мог дописывать
                .returning(Publication.id, Publication.client_id)
            ).all()
            for pub_id, client_id in rows:
                audit(db, client_id, "publication_unknown", role="system", object_id=pub_id, now=now,
                      reason="stale_publishing")
        report.add("stale_to_unknown", len(rows))
        return len(rows)

    # ---------- 2. сверка unknown ----------
    def reconcile_client(self, client_id, adapters: dict, report: RunReport) -> None:
        now = self._clock()
        with self._sessions() as db:
            rows = db.execute(
                select(Publication, Article.slug, Article.title)
                .join(Article, Article.id == Publication.article_id)
                .where(Publication.client_id == client_id, Publication.status == "unknown",
                       Publication.needs_human.is_(False), Publication.channel.in_(list(adapters)),
                       or_(Publication.reconcile_after.is_(None), Publication.reconcile_after <= now))
            ).all()
        for pub, slug, title in rows:
            adapter = adapters[pub.channel]
            if not self._lock_ok(report):  # блокировка пропала посреди сверки: к сайту больше ни одного запроса
                return
            if not adapter.auto_reconcile:  # unknown решает человек; оповещение уже ушло при переходе в unknown
                if self._set(pub, now, needs_human=True):  # иначе выборка решения 89 брала бы клиента каждый запуск
                    report.add("unknown_to_human")
                continue
            if pub.attempt_started_at is None or now < pub.attempt_started_at + RECONCILE_DELAY:
                self._set(pub, now, reconcile_after=(pub.attempt_started_at or now) + RECONCILE_DELAY)
                report.add("reconcile_wait")
                continue
            if pub.target and pub.target != fit_target(adapter.target()):
                self._unknown_needs_human(pub, now, "target_changed_since_attempt", report)
                continue
            item = Outgoing(key=pub.idempotency_key, channel=pub.channel, slug=slug, title=title, body=" ",
                            published_on=now.date().isoformat())
            try:
                result = adapter.reconcile(item, attempt_started_at=pub.attempt_started_at, now=now)
            except ReconcileTooEarly:
                self._set(pub, now, reconcile_after=pub.attempt_started_at + RECONCILE_DELAY + timedelta(minutes=1))
                report.add("reconcile_too_early")
                continue
            except Exception as e:  # ReconcileError и все неожиданное: состояние не меняем, «не найдено» не делаем
                errors = (pub.reconcile_errors or 0) + 1
                if errors >= MAX_RECONCILE_ERRORS:  # сверка не выходит (права упали, сайт закрыт): человек, а не вечный опрос
                    self._set(pub, now, reconcile_errors=errors, needs_human=True, **raise_alert(pub.attempt_id, now=now),
                              last_reason=("reconcile_failing: " + _reason(e))[:300])
                    report.add("needs_human")
                else:
                    self._set(pub, now, reconcile_after=now + RECONCILE_BACKOFF, reconcile_errors=errors,
                              last_reason=_reason(e))
                report.add("reconcile_error" if isinstance(e, ReconcileError) else "reconcile_crash")
                continue
            self._apply_reconcile(pub, result, now, report)

    # ---------- 2а. сверка окна после восстановления ----------
    def reconcile_restored(self, client_id, adapters: dict, report: RunReport) -> None:
        """Строки restore_check (могли выйти между копией базы и аварией): сверка по ключу маркера. found -> published
        без повтора; not_found -> пометка снимается, строка обычная pending; площадка без автоматической сверки,
        неоднозначный ответ, смена площадки, долгий сбой сверки -> unknown, решает человек."""
        now = self._clock()
        with self._sessions() as db:
            window = db.scalar(select(PublisherGuard.window_from).where(PublisherGuard.id == 1))
            rows = db.execute(
                select(Publication, Article.slug, Article.title)
                .join(Article, Article.id == Publication.article_id)
                .where(Publication.client_id == client_id, Publication.status == "pending",
                       Publication.restore_check.is_(True), Publication.mode == "auto",
                       Publication.channel.in_(list(adapters)),
                       or_(Publication.reconcile_after.is_(None), Publication.reconcile_after <= now))
            ).all()
        since = window or now - restore_guard.FALLBACK_WINDOW
        for pub, slug, title in rows:
            if not self._lock_ok(report):  # блокировка пропала: к сайту больше ни одного запроса (как в reconcile_client)
                return
            adapter = adapters[pub.channel]
            if not adapter.auto_reconcile:
                self._restore_to_human(pub, now, since, "restore_window: сверку делает человек", report)
                continue
            if pub.target and pub.target != fit_target(adapter.target()):
                self._restore_to_human(pub, now, since, "restore_window: target_changed_since_attempt", report)
                continue
            item = Outgoing(key=pub.idempotency_key, channel=pub.channel, slug=slug, title=title, body=" ",
                            published_on=now.date().isoformat())
            try:
                result = adapter.reconcile(item, attempt_started_at=since, now=now)
            except ReconcileTooEarly:
                self._restore_set(pub, now, reconcile_after=since + RECONCILE_DELAY + timedelta(minutes=1))
                report.add("restore_reconcile_too_early")
                continue
            except Exception as e:  # «не найдено» из сбоя не делаем; долго не выходит: человек
                errors = (pub.reconcile_errors or 0) + 1
                if errors >= MAX_RECONCILE_ERRORS:
                    self._restore_to_human(pub, now, since, "restore_window: reconcile_failing: " + _reason(e), report)
                else:
                    self._restore_set(pub, now, reconcile_after=now + RECONCILE_BACKOFF, reconcile_errors=errors,
                                      last_reason=("restore_reconcile: " + _reason(e))[:300])
                    report.add("restore_reconcile_error")
                continue
            if result.outcome == FOUND and result.post is not None:
                attempt = uuid.uuid4()
                ok = self._restore_set(pub, now, status="published", external_id=str(result.post.external_id)[:255],
                                       url=result.post.url[:1000], published_sha256=Publication.attempt_sha256,
                                       published_at=now, attempt_id=attempt, attempt_started_at=since,
                                       restore_check=False, needs_human=False,
                                       reconcile_errors=0, last_reason="restore_found", **raise_alert(attempt, now=now))
                report.add("restore_found" if ok else "reconcile_stale_row")
                if ok:
                    self._audit(pub.client_id, "publication_published", pub.id, now, via="restore_reconcile")
            elif result.outcome == NOT_FOUND:
                ok = self._restore_set(pub, now, restore_check=False, reconcile_errors=0,
                                       last_reason="restore_not_found")
                report.add("restore_not_found" if ok else "reconcile_stale_row")
            else:
                self._restore_to_human(pub, now, since, ("restore_window: " + (result.detail or result.outcome))[:300],
                                       report)

    def _restore_set(self, pub, now, **values) -> bool:
        with self._sessions() as db, db.begin():
            return bool(db.execute(
                update(Publication).where(Publication.id == pub.id, Publication.status == "pending",
                                          Publication.restore_check.is_(True))
                .values(updated_at=now, **values)).rowcount)

    def _restore_to_human(self, pub, now, since, reason, report) -> None:
        """Надежной сверки нет: строка становится unknown (пост мог выйти), решает человек (content.resolve_unknown)."""
        attempt = uuid.uuid4()
        ok = self._restore_set(pub, now, status="unknown", attempt_id=attempt, attempt_started_at=since,
                               maybe_posted=True, needs_human=True, restore_check=False,
                               reconcile_after=None, last_reason=reason[:300], **raise_alert(attempt, now=now))
        report.add("restore_needs_human" if ok else "reconcile_stale_row")
        if ok:
            self._audit(pub.client_id, "publication_unknown", pub.id, now, reason=reason[:300])

    def _set(self, pub, now, **values) -> bool:
        with self._sessions() as db, db.begin():
            return bool(db.execute(
                update(Publication).where(Publication.id == pub.id, Publication.attempt_id == pub.attempt_id,
                                          Publication.status == "unknown")
                .values(updated_at=now, **values)).rowcount)

    def _unknown_needs_human(self, pub, now, reason, report) -> None:
        if self._set(pub, now, needs_human=True, last_reason=reason[:300], **raise_alert(pub.attempt_id, now=now)):
            report.add("needs_human")

    def _apply_reconcile(self, pub, result, now, report) -> None:
        if result.outcome == FOUND and result.post is not None:
            ok = self._set(pub, now, reconcile_errors=0, status="published", external_id=result.post.external_id[:255],
                           url=result.post.url[:1000], published_sha256=pub.attempt_sha256, published_at=now,
                           needs_human=False, last_reason="reconciled_found")  # оповещение об unknown не снимаем
            report.add("reconciled_found" if ok else "reconcile_stale_row")
            if ok:
                self._audit(pub.client_id, "publication_published", pub.id, now, via="reconcile")
        elif result.outcome == NOT_FOUND:
            if pub.auto_retries_from_unknown >= MAX_AUTO_FROM_UNKNOWN:
                self._unknown_needs_human(pub, now, "not_found_again_after_auto_retry", report)
                return
            ok = self._set(pub, now, reconcile_errors=0, status="pending", attempt_id=None, attempts=0, not_before=None,
                           auto_retries_from_unknown=Publication.auto_retries_from_unknown + 1,
                           maybe_posted=False, last_reason="reconciled_not_found",
                           **raise_alert(pub.attempt_id, now=now))  # человек узнает об автоповторе
            report.add("reconciled_not_found" if ok else "reconcile_stale_row")
        elif result.outcome == AMBIGUOUS:
            self._unknown_needs_human(pub, now, ("ambiguous: " + result.detail)[:300], report)
        else:
            self._unknown_needs_human(pub, now, "reconcile_bad_outcome", report)

    def _audit(self, client_id, action, pub_id, now, **detail) -> None:
        with self._sessions() as db, db.begin():
            audit(db, client_id, action, role="system", object_id=pub_id, now=now, **detail)

    # ---------- 3. захват ----------
    def claim(self, client_id, adapters: dict, report: RunReport) -> Claimed | None:
        now = self._clock()
        with self._sessions() as db, db.begin():
            lock_client(db, client_id)
            client = db.get(Client, client_id, populate_existing=True)
            if client is None or client.publishing_paused_at is not None:
                report.add("paused" if client is not None else "no_client")
                return None
            if restore_guard.is_held(db):  # запрет включили во время запуска (вручную): новых захватов нет
                report.add("restore_hold_claim")
                return None
            rows = db.execute(
                select(Publication, Article, ArticleVariant)
                .join(Article, Article.id == Publication.article_id)
                .outerjoin(ArticleVariant, ArticleVariant.id == Publication.variant_id)
                .where(Publication.client_id == client_id, Publication.status == "pending",
                       Publication.mode == "auto", Publication.channel.in_(list(adapters)),
                       Publication.restore_check.is_(False),
                       or_(Publication.not_before.is_(None), Publication.not_before <= now),
                       Article.client_id == client_id, Article.status == "approved",
                       Article.approved_sha256 == Article.content_sha256, Article.withdrawn_at.is_(None),
                       or_(Article.publish_after.is_(None), Article.publish_after <= now))
                .order_by(func.coalesce(Article.publish_after, Article.approved_at), Article.created_at,
                          Publication.channel)
                .execution_options(populate_existing=True)
            ).all()
            used: dict[str, int] = {}
            for pub, art, var in rows:
                limit = client.site_daily_limit if pub.channel == "site" else client.channel_daily_limit
                if pub.channel not in used:
                    used[pub.channel] = self._used(db, client_id, pub.channel, now)
                # своя прошлая попытка, которая могла дойти, место не занимает: повтор после сверки дает не больше 1 поста
                own = 1 if pub.maybe_posted and pub.attempt_started_at and pub.attempt_started_at > now - WINDOW else 0
                if used[pub.channel] - own >= limit:
                    report.add("limit")
                    continue
                if pub.channel == "site" and site_baseline.publish_gate(db, client_id) is not None:
                    report.add("baseline_missing")  # первая публикация на сайт без исходного среза не идет (#377)
                    continue
                adapter = adapters[pub.channel]
                target = fit_target(adapter.target())  # без обрезки: длинная площадка идет хешем (A-WP-01)
                if pub.target and pub.target != target:
                    self._fail_in_claim(db, pub, now, "target_changed: подключение сменили, повтор вручную", report)
                    continue
                built = self._build(db, client_id, pub, art, var, now)
                if built is None:
                    report.add("variant_waits_for_site")
                    continue
                if isinstance(built, str):
                    self._fail_in_claim(db, pub, now, built, report)
                    continue
                item, sha = built
                attempt_id = uuid.uuid4()
                prev = (pub.attempt_started_at, pub.attempt_sha256, pub.reconcile_after)
                done = db.execute(
                    update(Publication).where(Publication.id == pub.id, Publication.status == "pending")
                    .values(status="publishing", attempt_id=attempt_id, attempt_started_at=now, heartbeat_at=now,
                            attempt_sha256=sha, target=target, reconcile_after=None, needs_human=False,
                            updated_at=now)
                ).rowcount
                if done != 1:
                    continue
                report.add("claimed")
                return Claimed(pub.id, client_id, attempt_id, now, pub.attempts, pub.page_checks, pub.channel, item,
                               sha, pub.reconcile_first, prev[0], prev[1], prev[2], pub.reconcile_errors)
            return None

    @staticmethod
    def _used(db: Session, client_id, channel: str, now: datetime) -> int:
        return db.scalar(select(func.count()).select_from(Publication).where(
            Publication.client_id == client_id, Publication.channel == channel,
            or_(Publication.status.in_(COUNTED), Publication.maybe_posted),
            Publication.attempt_started_at > now - WINDOW))

    def _build(self, db, client_id, pub, art, var, now):
        """(Outgoing, sha256) или None (вариант ждет статью на сайте) или строка причины failed."""
        published_on = now.date().isoformat()
        if pub.channel == "site":
            if sha256_text(art.html) != art.html_sha256:  # текст в базе изменен мимо импорта: это не согласованная версия
                return "html_hash_mismatch"
            return Outgoing(key=pub.idempotency_key, channel="site", slug=art.slug, title=art.title, body=art.html,
                            published_on=published_on, content_sha256=art.html_sha256), art.html_sha256
        if var is None or var.article_id != art.id or var.approved_sha256 is None \
                or var.approved_sha256 != var.content_sha256:
            return None
        site_pub = db.scalar(select(Publication).where(Publication.article_id == art.id, Publication.channel == "site"))
        if site_pub is None or site_pub.status != "published" or not site_pub.url:
            return None
        site_url = db.scalar(select(Site.url).where(Site.client_id == client_id)) or ""
        if sha256_text(var.body) != var.body_sha256:
            return "variant_hash_mismatch"
        try:
            rendered = render_variant(var.body, article_url=site_pub.url, site_url=site_url,
                                      key=pub.idempotency_key, channel=pub.channel, secret=self._secret)
            item = Outgoing(key=pub.idempotency_key, channel=pub.channel, slug=art.slug, title=art.title,
                            body=rendered, published_on=published_on, article_url=site_pub.url)
        except (VariantError, ValueError) as e:
            return "variant: " + str(e)[:200]
        return item, sha256_text(rendered)

    def _fail_in_claim(self, db, pub, now, reason, report) -> None:
        db.execute(update(Publication).where(Publication.id == pub.id, Publication.status == "pending")
                   .values(status="failed", needs_human=True, last_reason=reason[:300], updated_at=now,
                           **raise_alert(now=now)))
        audit(db, pub.client_id, "publication_failed", role="system", object_id=pub.id, now=now, reason=reason[:300])
        report.add("failed_before_call")

    # ---------- 4. вызов и итог ----------
    @contextmanager
    def _heartbeat(self, c: Claimed):
        """Отметка живости, пока идут проверка страницы и вызов площадки: зависшей считается только строка умершего
        процесса, а не долгий вызов (иначе второй запуск увел бы ее в unknown и после сверки выпустил дубль)."""
        stop = threading.Event()
        deadline = time.monotonic() + HEARTBEAT_MAX

        def beat():
            while not stop.wait(self._heartbeat_every) and time.monotonic() < deadline:
                try:
                    with self._sessions() as db, db.begin():
                        db.execute(update(Publication).where(Publication.id == c.publication_id,
                                                             Publication.attempt_id == c.attempt_id,
                                                             Publication.status == "publishing")
                                   .values(heartbeat_at=self._clock()))
                except Exception:  # база недоступна: строка станет unknown, это безопасная сторона
                    pass

        thread = threading.Thread(target=beat, name="publication-heartbeat", daemon=True)
        thread.start()
        try:
            yield
        finally:
            stop.set()
            thread.join(5)

    def publish_claimed(self, c: Claimed, adapter, report: RunReport) -> str:
        with self._heartbeat(c):
            return self._publish_claimed(c, adapter, report)

    def _reconcile_before_retry(self, c: Claimed, adapter, report: RunReport) -> str | None:
        """Человек сказал «не вышло» или повторил вручную после unknown: на площадке с автосверкой сначала сверка.
        Не раньше 10 минут от начала прошлой попытки и от обнаружения обрыва (сайт мог дописывать пост)."""
        started = c.prev_attempt_started_at or c.attempt_started_at
        earliest = max(started + RECONCILE_DELAY, c.prev_reconcile_after or started)
        now = self._clock()
        if now < earliest:
            self._finish(c, status="pending", where_status=("publishing",), attempt_id=None, not_before=earliest,
                         attempt_started_at=c.prev_attempt_started_at, last_reason="reconcile_first_wait")
            report.add("reconcile_first_wait")
            return "pending"
        try:
            result = adapter.reconcile(c.item, attempt_started_at=started, now=now)
        except Exception as e:  # сбой сверки: ничего не отправляли, вернем в очередь; долго не выходит: человек
            if c.reconcile_errors + 1 >= MAX_RECONCILE_ERRORS:
                return self._outcome(c, "failed", report, last_reason="reconcile_first_failing: " + _reason(e),
                                     reconcile_errors=c.reconcile_errors + 1, attempt_started_at=c.prev_attempt_started_at,
                                     needs_human=True)
            self._finish(c, status="pending", where_status=("publishing",), attempt_id=None,
                         not_before=now + RECONCILE_BACKOFF, reconcile_errors=c.reconcile_errors + 1,
                         attempt_started_at=c.prev_attempt_started_at, last_reason="reconcile_first: " + _reason(e))
            report.add("reconcile_first_error")
            return "pending"
        if result.outcome == FOUND and result.post is not None:
            return self._outcome(c, "published", report, external_id=str(result.post.external_id)[:255],
                                 url=result.post.url[:1000], published_sha256=c.prev_attempt_sha256 or c.sha256,
                                 published_at=now, last_reason="reconciled_found", reconcile_first=False,
                                 attempt_started_at=c.prev_attempt_started_at)
        if result.outcome != NOT_FOUND:
            return self._outcome(c, "unknown", report, last_reason=("reconcile_first: " + result.detail)[:300],
                                 needs_human=True, attempt_started_at=c.prev_attempt_started_at)
        self._finish(c, status="publishing", where_status=("publishing",), maybe_posted=False, reconcile_first=False,
                     reconcile_errors=0)
        return None  # не найдено: можно публиковать

    def _publish_claimed(self, c: Claimed, adapter, report: RunReport) -> str:
        if c.reconcile_first and adapter.auto_reconcile:
            stop = self._reconcile_before_retry(c, adapter, report)
            if stop is not None:
                return stop
        if c.channel != "site":
            try:
                page_ok = bool(self._page_ok and self._page_ok(c.item.article_url))
            except Exception:
                page_ok = False
            if not page_ok:  # запрос не уходил: обратно в очередь без траты попытки; сутки без ответа 200: failed
                if c.page_checks + 1 >= MAX_PAGE_CHECKS:
                    return self._outcome(c, "failed", report, last_reason="article_page_not_ok_24h",
                                         page_checks=c.page_checks + 1)
                self._finish(c, status="pending", where_status=("publishing",), attempt_id=None,
                             page_checks=c.page_checks + 1, not_before=self._clock() + PAGE_RETRY,
                             last_reason="article_page_not_ok")
                report.add("page_not_ok")
                return "pending"
        try:
            post = adapter.publish(c.item)
        except NotSent as e:
            now = self._clock()
            if isinstance(e, NotSentFree):  # занятая учетка не тратит попытки: иначе вход человека в Тильду сжигает статью
                return self._outcome(c, "pending", report, last_reason=_reason(e), attempt_id=None,
                                     not_before=now + timedelta(seconds=120))
            if c.attempts + 1 >= MAX_ATTEMPTS:
                return self._outcome(c, "failed", report, last_reason=_reason(e), attempts=c.attempts + 1)
            pause = max(60 * 2 ** c.attempts, int(getattr(e, "retry_after", None) or 0))
            return self._outcome(c, "pending", report, last_reason=_reason(e), attempts=c.attempts + 1,
                                 attempt_id=None, not_before=now + timedelta(seconds=min(pause, 3600)))
        except Rejected as e:
            return self._outcome(c, "failed", report, last_reason=_reason(e))
        except Unknown as e:
            return self._outcome(c, "unknown", report, last_reason=_reason(e))
        except Exception as e:  # ошибка в коде адаптера после возможной отправки: считаем, что пост мог выйти
            return self._outcome(c, "unknown", report, last_reason=_reason(e))
        if not getattr(post, "url", ""):
            return self._outcome(c, "unknown", report, last_reason="published_without_url")
        return self._outcome(c, "published", report, external_id=str(post.external_id)[:255], url=post.url[:1000],
                             published_sha256=c.sha256, published_at=self._clock(), last_reason="published",
                             reconcile_first=False)

    def _outcome(self, c: Claimed, status: str, report: RunReport, **values) -> str:
        alert = status in ("failed", "unknown")
        where = ("publishing", "unknown") if status == "published" else ("publishing",)
        if status == "unknown":
            values["reconcile_after"] = self._clock() + RECONCILE_DELAY  # от обрыва, не от начала: сайт мог дописывать
            values["maybe_posted"] = True
        if alert:
            # published не снимает неотправленное оповещение об unknown этой попытки
            values.update(raise_alert(c.attempt_id, now=self._clock()))
        values.setdefault("needs_human", False)
        ok = self._finish(c, status=status, where_status=where, **values)
        if not ok:
            report.add("late_result_" + status)
            if status == "published":  # итог своей попытки не записался: человек должен знать про пост
                self._safe_notify("Публикация %s: пост вышел (%s), но строку уже изменили; проверьте вручную"
                                  % (c.item.key, values.get("url", "")))
            return "late"
        report.add(status)
        if status in ("published", "failed", "unknown"):
            self._audit(c.client_id, "publication_" + status, c.publication_id, self._clock(),
                        reason=values.get("last_reason", ""))
        return status

    def _finish(self, c: Claimed, *, status: str, where_status, **values) -> bool:
        now = self._clock()
        with self._sessions() as db, db.begin():
            return db.execute(
                update(Publication).where(Publication.id == c.publication_id, Publication.attempt_id == c.attempt_id,
                                          Publication.status.in_(where_status))
                .values(status=status, updated_at=now, **values)).rowcount == 1

    # ---------- 5. оповещения ----------
    def _safe_notify(self, message: str) -> bool:
        """True только если транспорт подтвердил доставку (вернул True). Возврат False или None (stderr, неизвестный
        транспорт) и любое исключение это неудача: флаг события не снимается (A-INT-01, решение 95)."""
        try:
            return self._notify(message) is True
        except Exception:
            return False

    def send_alerts(self, report: RunReport) -> None:
        """Отправляет оповещения строк с alert_pending. Флаг снимается только после подтвержденной доставки; в одном запуске
        не больше MAX_ALERTS_PER_RUN отправок и остановка после MAX_ALERT_FAILS_IN_ROW сбоев подряд (Telegram недоступен:
        не держим блокировку запуска на таймаутах). Каждая неудача считается в строке (alert_tries) и идет в журнал службы
        отдельной строкой ALERT_UNDELIVERED с попыткой, числом неудач и возрастом. Рассылку ведет один запуск за раз
        (блокировка ALERT_LOCK): запуск, не получивший блокировку запуска (busy), и запуск после ее потери не шлют
        то же сообщение вторым."""
        with self._sessions() as lock_db:
            conn = lock_db.connection(execution_options={"isolation_level": "AUTOCOMMIT"})
            args = {"a": ALERT_LOCK[0], "b": ALERT_LOCK[1]}
            if not conn.execute(text("SELECT pg_try_advisory_lock(:a, :b)"), args).scalar():
                report.add("alert_busy")  # рассылку ведет другой запуск, неотправленное уйдет в следующем
                return
            try:
                self._send_alerts_locked(report)
            finally:
                try:
                    conn.execute(text("SELECT pg_advisory_unlock(:a, :b)"), args)
                except Exception as e:  # соединение оборвалось: блокировка снята вместе с ним
                    print("alert lock unlock: %s" % type(e).__name__, file=sys.stderr, flush=True)

    def _send_alerts_locked(self, report: RunReport) -> None:
        self._send_guard_alert(report)
        with self._sessions() as db:
            rows = db.execute(
                select(Publication.id, Publication.client_id, Publication.status, Publication.last_reason,
                       Publication.channel, Client.slug, Article.slug, Publication.auto_retries_from_unknown,
                       Publication.alert_attempt_id, Publication.alert_since, Publication.alert_tries)
                .join(Client, Client.id == Publication.client_id).join(Article, Article.id == Publication.article_id)
                .where(Publication.alert_pending.is_(True)).order_by(Publication.alert_since.nulls_first(),
                                                                     Publication.updated_at)
                .limit(MAX_ALERTS_PER_RUN)
            ).all()
        fails_in_row = 0
        for (pub_id, client_id, status, reason, channel, client_slug, article_slug, auto_retries, attempt_id, since,
             tries) in rows:
            if status == "unknown":
                what = "результат неизвестен, пост мог выйти; повтор только после сверки или решения человека"
            elif status == "failed":
                what = "не опубликовано, повтор только вручную"
            elif reason == "restore_found":
                what = ("база восстановлена из копии, сверка нашла пост, вышедший до аварии; повтора не было, "
                        "проверьте, что он один")
            elif reason == "reconciled_found":
                what = "был сбой (unknown), сверка нашла пост, повтора не было"
            elif reason == "reconciled_not_found" or status == "pending":
                what = "был сбой (unknown), сверка поста не нашла, публикация будет повторена автоматически один раз"
            elif status == "published" and auto_retries:
                what = "был сбой (unknown), сверка поста не нашла, автоповтор опубликовал пост; проверьте, что он один"
            elif status == "published":
                what = "был сбой (unknown), затем пришел итог попытки: пост опубликован; проверьте, что он один"
            else:
                what = status
            message = "Публикация %s/%s [%s]: %s. Причина: %s" % (client_slug, article_slug, channel, what,
                                                                   reason or "нет данных")
            now = self._clock()
            if not self._safe_notify(message):
                fails_in_row += 1
                report.add("alert_failed")
                self._alert_failed(pub_id, status, reason, attempt_id, since, tries, now)
                if fails_in_row >= MAX_ALERT_FAILS_IN_ROW:
                    break
                continue
            fails_in_row = 0
            age = max(0, int((now - since).total_seconds())) if since is not None else None
            with self._sessions() as db, db.begin():
                done = db.execute(update(Publication).where(Publication.id == pub_id, Publication.status == status,
                                                            Publication.last_reason == reason,
                                                            Publication.alert_pending.is_(True))
                                  .values(alert_pending=False)).rowcount
                if done:
                    audit(db, client_id, "publication_alert_sent", role="system", object_id=pub_id, now=now,
                          attempt_id=str(attempt_id) if attempt_id else None, tries=(tries or 0) + 1,
                          age_seconds=age, status=status)
            report.add("alert_sent")
            if age is not None:
                report.counts["alert_max_age_s"] = max(report.counts["alert_max_age_s"], age)

    def _alert_failed(self, pub_id, status, reason, attempt_id, since, tries, now) -> None:
        """Отправка не подтверждена: строка помнит число неудач, журнал службы получает отдельную строку (не доставка)."""
        try:
            with self._sessions() as db, db.begin():
                db.execute(update(Publication).where(Publication.id == pub_id, Publication.status == status,
                                                     Publication.last_reason == reason,
                                                     Publication.alert_pending.is_(True))
                           .values(alert_tries=func.least(Publication.alert_tries + 1, 32000)))
        except Exception:  # счетчик вторичен: сбой его записи не меняет, что оповещение не доставлено
            pass
        age = max(0, int((now - since).total_seconds())) if since is not None else -1
        print("ALERT_UNDELIVERED publication=%s attempt=%s tries=%d age_s=%d" % (pub_id, attempt_id, (tries or 0) + 1, age),
              file=sys.stderr, flush=True)

    def _send_guard_alert(self, report: RunReport) -> None:
        with self._sessions() as db:
            g = db.scalar(select(PublisherGuard).where(PublisherGuard.id == 1, PublisherGuard.alert_pending.is_(True),
                                                       PublisherGuard.hold_since.is_not(None)))
        if g is None:
            return
        message = ("Публикатор: отправка запрещена (%s). Окно, в котором пост мог выйти без следа в базе: с %s. "
                   "Очередь сверяется с площадками; снять запрет может только человек после проверки по docs/BACKUP.md "
                   "(раздел «Публикатор после восстановления»)."
                   % (g.hold_reason, g.window_from.isoformat() if g.window_from else "нет данных"))
        if not self._safe_notify(message):
            report.add("alert_failed")
            print("ALERT_UNDELIVERED publisher_guard hold_since=%s" % g.hold_since.isoformat(), file=sys.stderr, flush=True)
            return
        with self._sessions() as db, db.begin():
            db.execute(update(PublisherGuard).where(PublisherGuard.id == 1, PublisherGuard.hold_since == g.hold_since)
                       .values(alert_pending=False))
        report.add("alert_sent")


def blog_export_map(db: Session, client_id, host: str) -> dict[str, str]:
    """Карта slug -> sha256 файла для генератора блога на поддомене (#105): только вышедшие через публикатор статьи.
    Генератор публикует статью, только если sha256 файла совпал (правка после согласования не уходит). Импорт не меняет
    хеш вышедшей статьи, поэтому content_sha256 здесь и есть вышедшая версия.

    `host` обязателен (решение 119): в карту попадают только строки, которые публикатор записал в ЭТОТ блог клиента
    (`target` равен `fit_target(blog_target(host))`, режим `auto`). Статьи, вышедшие через WordPress (`wordpress:...`), отмеченные
    человеком вручную (режим `manual`, назначения нет), записанные в блог под другим именем (смена имени) и чужие клиенты
    в карту не попадают: дублей страниц на поддомене нет. Нет данных о хосте: пустая карта."""
    if not host or not host.strip():
        return {}
    rows = db.execute(
        select(Article.slug, Article.content_sha256)
        .join(Publication, Publication.article_id == Article.id)
        .where(Article.client_id == client_id, Publication.client_id == client_id, Publication.channel == "site",
               Publication.mode == "auto", Publication.target == fit_target(blog_target(host)),
               Publication.status == "published", Article.approved_sha256 == Article.content_sha256,
               Article.withdrawn_at.is_(None))  # снятая статья (решение 84) из карты уходит: страница блога снимется
    ).all()
    return {slug: sha for slug, sha in rows}
