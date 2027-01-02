"""Живость подключений Яндекса и Google (Issue #111, #334): `python -m echo_api.token_health`, раз в сутки таймером
systemd (один вход для обоих сервисов: таймер и unit-файл не менялись).

Для каждого неотозванного подключения Яндекса:
1. «нужно действие»: в Яндекс не ходим, только сообщаем нам (один раз на один сбой);
2. активное: плановое обновление токена, если до конца срока меньше 30 дней или Яндекс не выдавал токены 90 дней
   (Яндекс советует обновлять долгоживущие токены раз в три месяца, срок refresh-токена равен сроку OAuth-токена,
   https://yandex.ru/dev/id/doc/ru/tokens/refresh-client);
3. проверка токена самыми дешевыми запросами к Метрике и Вебмастеру. Отказ (401, 403): сначала одно обновление
   токена и повторная проверка, только потом «нужно действие» (причина api_rejected). Отказ при обновлении
   (invalid_grant): «нужно действие» (refresh_rejected). Сбой сети, 5xx, отказ нашему приложению: статус не меняется.

Google (Issue #334) идет за Яндексом тем же кодом (Service ниже), отличия:
- access-токен Google живет час, поэтому плановое обновление ежесуточное (GOOGLE_REFRESH_EVERY) и настоящее: отказ
  в обновлении (invalid_grant: клиент отозвал доступ, в режиме Testing refresh-токен живет 7 дней) это «нужно
  действие» (refresh_rejected) сразу и без предохранителя массового отказа (в режиме Testing каждый
  refresh-токен живет 7 дней от своей выдачи, много отказов сразу бывает, это не сбой у нас); если таких за
  прогон много, нам идет одна поясняющая строка;
  «истекает» и «обновление отклонено, токен пока работает» у Google не бывают;
- refresh-токен Google при обновлении обычно не меняется: ответ без refresh_token прежний не затирает;
- проверка токена: дешевый запрос чтения только по ФАКТИЧЕСКИ выданным правам (connection.scopes): список сайтов
  Search Console (webmasters.readonly) и accountSummaries pageSize=1 (analytics.readonly); невыданный сервис
  (not_granted) не проверяется и не ошибка;
- 403 «API выключен в нашем проекте» (SERVICE_DISABLED, accessNotConfigured) это сбой у нас (app_unavailable), клиент
  не меняется; invalid_client при обновлении это тоже сбой у нас (app_rejected);
- нет GOOGLE_CLIENT_ID и GOOGLE_CLIENT_SECRET (выключатель): проверка Google пропускается без ошибок;
- Яндекс и Google проверяются по очереди, у каждого свое сообщение нам, свой предохранитель массового отказа.

Клиент видит «нужно действие» плашкой в кабинете (GET /api/me), писем клиентам не шлем. Нам уходит одно сообщение
в Telegram за прогон со всеми новыми сбоями и восстановлениями (alerts.py); пока Telegram не принял сообщение,
сбой считается несообщенным и попадет в следующий прогон.

Инварианты (тесты tests/test_token_health.py):
- отозванное подключение («Отключить») не меняется проверкой и не оживает, даже если отзыв пришел посреди проверки;
- «нужно действие» ставится только активной строке и только если в ней все еще отвергнутый токен: свежий токен
  после повторного подключения или параллельного обновления не помечается мертвым;
- обновление refresh-токена идет под блокировкой строки, второй процесс берет уже обновленный токен;
- два прогона одновременно не идут (pg_try_advisory_lock).
"""
import contextlib
import importlib
import logging
import pkgutil
import signal
import sys
import threading
import time
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

import echo_api
from echo_api import alert_sites, alerts, crypto, service_hold
from echo_api import connections as conns
from echo_api import google_oauth as g
from echo_api import yandex_oauth as y
from echo_api.account_limit import AccountApi, AccountLimits
from echo_api.collect_budget import CLIENT_LIMIT
from echo_api.collect_run import DB_WAIT, wait_db
from echo_api.models import Connection, now

REFRESH_AHEAD = 30 * 86400  # секунд до конца срока: плановое обновление и оповещение нам, если не продлилось
REFRESH_EVERY = 90 * 86400  # обновлять, если Яндекс не выдавал токены столько времени
GOOGLE_REFRESH_EVERY = 20 * 3600  # Google: access-токен живет час, обновляем в каждом суточном прогоне
FAILS_TO_ALERT = 3  # прогонов подряд с недоступным сервисом до оповещения
RUN_DEADLINE = 40 * 60  # секунд на проверку токенов: остальное в следующий прогон, сообщение уходит
GOOGLE_MIN_BUDGET = 10 * 60  # секунд на Google, даже если Яндекс выбрал свой срок
# секунд от начала запуска: позже сборщики чисел новых клиентов не берут (Issue #633). Срок с запасом: на стенде
# (scripts/load) обычная ночь 500 клиентов занимает около трети, 50 клиентов обходятся за 10 минут
METRICS_DEADLINE = 8 * 3600
# секунд от начала запуска: жесткий срок сборщиков чисел (решение 124, Issue #523). Клиент, начатый до METRICS_DEADLINE,
# не делает новых вызовов после него (collect_budget): худший конец службы HARD_STOP плюс один вызов (до 25 с) и
# оповещения, раньше TimeoutStartSec в ops/systemd/echo-token-health.service (8 ч 30 мин)
HARD_STOP = METRICS_DEADLINE + 5 * 60
MASS_MIN = 3  # предохранитель: от стольких отказов API за прогон и больше половины проверенных статусы не меняем
LOCK_KEY = 111_000_111  # pg_advisory_lock: один прогон за раз (один на оба сервиса)
MAX_LINES = 40

log = logging.getLogger("echo_api.token_health")

REASON_TEXT = {
    "scopes_missing": "выданы не все права",
    "refresh_rejected": "Яндекс отказал в обновлении токена: доступ отозван или истек",
    "no_refresh_token": "нет refresh-токена",
    "api_rejected": "Метрика или Вебмастер отклоняют токен",
    None: "причина неизвестна",
}


@dataclass(frozen=True)
class Service:
    """Что отличает сервис в проверке: тексты нам и правила (provider, имя в сообщениях, причины, подсказки)."""

    provider: str
    genitive: str  # «подключения Яндекса»
    nominative: str  # «Яндекс недоступен»
    reasons: dict
    banner: str  # что видит клиент при «нужно действие»
    mass_what: str  # кто массово отказывает: «Метрика или Вебмастер отклоняют токены»
    mass_hint: str  # что проверить при массовом отказе
    app_hint: str  # что проверить при отказе нашему приложению (invalid_client)
    refresh_mass: str = ""  # пояснение, если много отказов в обновлении сразу (только Google: режим Testing)


YANDEX = Service(
    provider=conns.PROVIDER, genitive="Яндекса", nominative="Яндекс", reasons=REASON_TEXT,
    banner="Клиент видит плашку «Подключить заново»", mass_what="Метрика или Вебмастер отклоняют токены",
    mass_hint="Проверьте приложение на oauth.yandex.ru.",
    app_hint="проверьте YANDEX_CLIENT_SECRET и приложение на oauth.yandex.ru.")
GOOGLE = Service(
    provider=conns.GOOGLE, genitive="Google", nominative="Google",
    reasons={**REASON_TEXT,
             "refresh_rejected": "Google отказал в обновлении токена: клиент отозвал доступ или токен истек "
                                 "(в режиме Testing refresh-токен живет 7 дней)",
             "api_rejected": "Search Console или Analytics отклоняют токен"},
    banner="Клиенту в сводке Telegram: «подключите Google заново в кабинете»",
    mass_what="Google отклоняет токены при проверке (Search Console, Analytics)",
    mass_hint="Проверьте приложение в Google Cloud (экран согласия, ключи, режим Testing или In production).",
    app_hint="проверьте GOOGLE_CLIENT_SECRET и приложение в Google Cloud.",
    refresh_mass="режим Testing (refresh-токен живет 7 дней); клиентам поставлено «нужно "
                 "действие», проверьте приложение в Google Cloud.")


@dataclass
class Result:
    """kind: ok, expiring, needs_action, api_rejected (отказ API после обновления, статус ставит прогон),
    refresh_lost (плановое обновление отклонено, а токен еще работает), unavailable, app_rejected (отказ нашему
    приложению при обновлении), app_unavailable (Google: API выключен в нашем проекте), unreadable, error, revoked,
    skipped. used: шифртекст отвергнутого токена; reason: причина «нужно действие»: для api_rejected ее ставит прогон
    (api_rejected, у Google еще scopes_missing), для needs_action это уже поставленная причина."""

    kind: str
    days_left: int | None = None
    used: bytes | None = None
    reason: str | None = None  # причина «нужно действие»: для api_rejected ее ставит прогон (_settle), иначе уже стоит


def _since(conn: Connection) -> float:
    value = conn.refreshed_at or conn.created_at
    return conns._aware(value).timestamp() if value else 0.0


def _due(conn: Connection) -> bool:
    """Плановое обновление. Без refresh-токена его не делаем: работающий токен не должен уходить в «нужно действие»
    раньше срока; если срок подходит, нам приходит «истекает» (ниже), клиента переводит только настоящий отказ.
    Google: access-токен живет час, поэтому обновляем раз в сутки (и просроченный), refresh-токен при этом остается
    в силе (Google гасит refresh-токен, которым полгода не пользовались)."""
    if conn.refresh_token_enc is None:
        return False
    if conn.provider == conns.GOOGLE:
        return conns._expiring(conn) or time.time() - _since(conn) >= GOOGLE_REFRESH_EVERY
    return conns._expiring(conn, REFRESH_AHEAD) or time.time() - _since(conn) >= REFRESH_EVERY


def _status_now(db: Session, conn_id) -> str | None:
    return db.scalar(select(Connection.status).where(Connection.id == conn_id))


REJECTED = ("token_rejected", "scope_missing")  # ответы проверки: сервис отверг токен (у Google еще нет прав)


def _probe(api, provider: str, token: str, scopes: str | None) -> str:
    """Дешевая проверка токена: "ok", "token_rejected", "unavailable" (Google еще "scope_missing", "app_unavailable").
    Google проверяет только выданные права (connection.scopes): невыданный сервис это не ошибка."""
    if provider == conns.GOOGLE:
        return api.check(token, scopes)
    return api.check(token)


def check_one(db: Session, conn_id, gateway, api) -> Result:
    """Проверить одно подключение. Блокировка строки только на время обновления токена (не на запросы к API)."""
    conn = db.get(Connection, conn_id, populate_existing=True)
    if conn is None or conn.status == "revoked":
        return Result("revoked")
    if conn.status == "needs_action":
        db.rollback()
        return Result("needs_action")
    try:
        before = conn.access_token_enc
        if _due(conn):
            # токен еще действует: отказ в обновлении сначала проверяем; у Google отказ (invalid_grant) окончателен
            planned = conn.provider != conns.GOOGLE and not conns._expiring(conn)
            try:
                token, used = conns.refresh(db, conn, gateway, _due, mark_rejected=not planned)
            except y.OAuthRejected:
                if not planned:
                    raise
                return _refresh_lost(db, conn_id, api)
        else:
            token, used = conns.access(db, conn, gateway)
        if conn.status != "active":  # обновление урезало права: «нужно действие» уже поставлено, токен не проверяем
            return Result("needs_action" if conn.status == "needs_action" else "revoked")
        scopes = conn.scopes  # права и провайдер читаются до rollback: после него объект перечитывается из базы
        provider = conn.provider
        db.rollback()  # между запросами к сервису строка не держится (объект после этого перечитывается из базы)
        state = _probe(api, provider, token, scopes)
        if state in REJECTED:
            if provider == conns.GOOGLE and used != before:
                pass  # токен выдан в этом прогоне (кем угодно): обновлять еще раз не нужно, повторим запрос
            else:
                # один раз обновить: если другой процесс уже сменил токен, refresh не тратится, берется его токен
                token, used = conns.refresh(db, conn, gateway, lambda c, rejected=used: c.access_token_enc == rejected)
                if conn.status != "active":  # обновление урезало права: «нужно действие» уже поставлено
                    return Result("needs_action" if conn.status == "needs_action" else "revoked")
                scopes = conn.scopes  # после обновления Google мог урезать права
                db.rollback()
            state = _probe(api, provider, token, scopes)
            if state in REJECTED:  # статус ставит прогон: при массовом отказе это сбой у нас (_settle)
                return Result("api_rejected", used=used,
                              reason="scopes_missing" if state == "scope_missing" else "api_rejected")
    except conns.TemporaryError as e:
        return Result("app_rejected" if e.app else "unavailable")
    except crypto.KeyUnavailable:
        db.rollback()
        raise
    except crypto.CryptoError:
        db.rollback()
        return Result("unreadable")
    except y.OAuthError:  # отказ по существу (статус уже выставлен) или «Отключить» посреди проверки
        db.rollback()
        row = db.execute(select(Connection.status, Connection.reason).where(Connection.id == conn_id)).one_or_none()
        status = row[0] if row else None
        result = Result({"revoked": "revoked", "needs_action": "needs_action"}.get(status, "skipped"))
        if result.kind == "needs_action":
            result.reason = row[1]  # причина, которую поставило обновление (refresh_rejected и др.): для сводки прогона
        return result
    finally:
        db.rollback()
    db.refresh(conn)
    if conn.status != "active":  # в том числе обновление урезало права: «нужно действие» уже поставлено
        return Result("revoked" if conn.status == "revoked" else "needs_action")
    if state == "app_unavailable":  # Google: API выключен в нашем проекте, это не клиент
        return Result("app_unavailable")
    if state != "ok":
        return Result("unavailable")
    if conn.provider == conns.GOOGLE:
        return Result("ok")  # access-токен Google живет час и «истекает» всегда; refresh-токен проверило обновление
    if conns._expiring(conn, REFRESH_AHEAD):  # обновили, а срок не продлился, или обновить нечем
        if conn.expires_at is None:
            return Result("expiring")  # срок неизвестен: «нет данных», не ноль
        left = conns._aware(conn.expires_at).timestamp() - time.time()
        return Result("expiring", max(0, int(left // 86400)))
    return Result("ok")


def _refresh_lost(db: Session, conn_id, api) -> Result:
    """Плановое обновление отклонено, а срок токена не вышел (прошлый ответ Яндекса мог потеряться после того, как
    Яндекс сменил refresh-токен). Текущий access-токен работает: статус не меняем, сообщаем нам. Не работает:
    «нужно действие» (refresh_rejected), если в строке все еще этот токен."""
    db.rollback()
    conn = db.get(Connection, conn_id, populate_existing=True)
    if conn is None or conn.status != "active" or conn.access_token_enc is None:
        return Result("revoked" if conn is None or conn.status == "revoked" else "needs_action")
    used = conn.access_token_enc
    token = crypto.decrypt(used, conn.client_id, conns.PROVIDER, "access")
    db.rollback()
    state = api.check(token)
    if state == "ok":
        left = conns._aware(conn.expires_at).timestamp() - time.time() if conn.expires_at else None
        return Result("refresh_lost", None if left is None else max(0, int(left // 86400)))
    if state == "token_rejected":
        if conns.mark_needs_action(db, conn, "refresh_rejected", used=used):
            return Result("needs_action")
        return Result("revoked" if _status_now(db, conn_id) == "revoked" else "skipped")
    return Result("unavailable")


def record(db: Session, conn_id, result: Result):
    """Записать итог проверки. Только служебные поля и только у неотозванной строки: статус и токены не трогаются."""
    if result.kind in ("revoked", "skipped"):
        return
    if result.kind in ("ok", "expiring", "app_unavailable"):
        failures = 0  # ответ получен: серия «недоступен подряд» прервана (отказ API проекта идет нам отдельной строкой)
    elif result.kind == "unavailable":
        failures = Connection.check_failures + 1
    else:  # app_rejected и error это сбой у нас, needs_action и unreadable сообщаются сразу
        failures = Connection.check_failures
    db.execute(
        update(Connection)
        .where(Connection.id == conn_id, Connection.status != "revoked")
        .values(checked_at=now(), check_result=result.kind, check_failures=failures)
    )
    db.commit()


def decide(db: Session, conn_id, result: Result):
    """Что сообщить нам: (строка или None, прежний alert_kind, новый alert_kind, checked_at как поколение строки)."""
    row = db.execute(
        select(Connection.status, Connection.reason, Connection.check_failures, Connection.alert_kind,
               Connection.checked_at, Connection.provider)
        .where(Connection.id == conn_id)
    ).one_or_none()
    if row is None:
        return None, None, None, None
    status, reason, failures, old, gen, provider = row
    svc = GOOGLE if provider == conns.GOOGLE else YANDEX
    if status == "revoked":
        new = None
    elif status == "needs_action":
        new = "needs_action"
    elif result.kind in ("expiring", "unreadable", "error", "refresh_lost"):
        new = result.kind
    elif result.kind == "unavailable":
        new = "unavailable" if failures >= FAILS_TO_ALERT else old
    elif result.kind == "ok":
        new = None
    else:  # app_rejected, app_unavailable, api_rejected (массовый), skipped: сбой у нас, клиент не меняется
        new = old
    if new == old:
        return None, old, new, gen
    if status == "revoked":  # клиент сам отключил: сообщать не о чем, только снять отметку
        return "", old, new, gen
    line = {
        None: "снова в порядке",
        "needs_action": "нужно действие: %s. %s" % (svc.reasons.get(reason, reason), svc.banner),
        "expiring": "токен истекает (%s), продлить не удалось: нет refresh-токена или %s не продлил срок"
        % ("срок: нет данных" if result.days_left is None else "через %d дн." % result.days_left, svc.nominative),
        "refresh_lost": "%s отклонил плановое обновление, но токен пока работает (%s): статус не меняли, "
        "до конца срока клиенту нужно подключиться заново"
        % (svc.nominative, "срок: нет данных" if result.days_left is None else "осталось %d дн." % result.days_left),
        "unreadable": "токен не расшифровывается (ключ шифрования?), статус не меняли",
        "error": "ошибка в нашем коде проверки, смотрите журнал echo-token-health; статус не меняли",
        "unavailable": "проверка не проходит %d раз подряд (%s недоступен или непонятный ответ), статус не меняли"
        % (failures, svc.nominative),
    }[new]
    return line, old, new, gen


def _settle(db: Session, conn_id, result: Result) -> Result:
    """Отказ API подтвержден и не массовый: «нужно действие», если в строке все еще отвергнутый токен."""
    conn = db.get(Connection, conn_id, populate_existing=True)
    if conn is not None and conns.mark_needs_action(db, conn, result.reason or "api_rejected", used=result.used):
        return Result("needs_action")
    status = _status_now(db, conn_id)
    return Result("revoked" if status == "revoked" else "skipped")  # отозвано или подключено заново


def _set_alert(db: Session, conn_id, old, new, gen):
    """Отметка ставится только той же «версии» строки, что видел decide(): повторное подключение обнуляет checked_at
    (save_tokens), и отметка старого сбоя не ляжет на новое подключение, скрыв его следующий сбой. На отозванную
    строку ставится только снятие отметки."""
    cond = [Connection.id == conn_id, Connection.alert_kind.is_not_distinct_from(old),
            Connection.checked_at.is_not_distinct_from(gen)]
    if new is not None:
        cond.append(Connection.status != "revoked")
    db.execute(update(Connection).where(*cond).values(alert_kind=new))
    db.commit()


def _note(db: Session, conn_id, result: Result, items: list):
    record(db, conn_id, result)
    line, old, new, gen = decide(db, conn_id, result)
    if line is not None:
        card = None
        if line:
            client_id = db.execute(select(Connection.client_id).where(Connection.id == conn_id)).scalar_one()
            card = alert_sites.Card(client_id, alert_sites.site_names(db, [client_id])[client_id], [(line,)])
        items.append((card, (conn_id, old, new, gen)))


def run(factory, gateway, api, notify=alerts.send, google=None) -> Counter:
    """Один прогон. factory: sessionmaker. Возвращает счетчики итогов (без данных клиентов).

    google: (шлюз Google, api Google) или None (тогда только Яндекс). Google идет вторым, со своим сообщением нам;
    без GOOGLE_CLIENT_ID и GOOGLE_CLIENT_SECRET (выключатель) он пропускается без ошибок. Счетчики Google с
    префиксом google_."""
    engine = factory.kw["bind"]
    with engine.connect() as lock:
        if not lock.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": LOCK_KEY}):
            lock.commit()
            return Counter(busy=1)
        lock.commit()  # блокировка сессионная: держится на этом соединении до unlock
        try:
            started = time.monotonic()
            counts = _run(factory, YANDEX, gateway, api, notify, started + RUN_DEADLINE)
            if google is not None and not counts["key_unavailable"]:  # без ключа шифрования нечего расшифровывать
                if not g.configured():
                    counts["google_not_configured"] = 1
                    left = _active_count(factory, conns.GOOGLE)
                    if left:  # не ошибка (выключатель), но мертвые токены Google не видны: в журнал и в итог
                        counts["google_skipped_connections"] = left
                        log.warning("Ключи приложения Google не заданы: %d подключений Google не проверены", left)
                else:
                    # у Google свой запас времени, даже если Яндекс отвечал медленно (GOOGLE_MIN_BUDGET)
                    deadline = max(started + RUN_DEADLINE, time.monotonic() + GOOGLE_MIN_BUDGET)
                    try:
                        google_counts = _run(factory, GOOGLE, google[0], google[1], notify, deadline)
                    except Exception as e:  # сбой Google не отменяет итог и сообщения Яндекса, уже отправленные
                        log.error("Проверка подключений Google упала: %s", type(e).__name__)
                        notify("Echo AI, проверка подключений Google упала (%s): смотрите журнал echo-token-health. "
                               "Статусы клиентов не меняли." % type(e).__name__)
                        google_counts = Counter(error=1)
                    for key, value in google_counts.items():
                        counts["google_" + key] = value
            return counts
        finally:
            lock.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": LOCK_KEY})
            lock.commit()


def _active_count(factory, provider) -> int:
    with factory() as db:
        return db.scalar(select(func.count()).select_from(Connection).where(
            Connection.provider == provider, Connection.status != "revoked")) or 0


def _run(factory, svc: Service, gateway, api, notify, deadline) -> Counter:
    counts = Counter()
    with factory() as db:
        # давно не проверенные первыми: если прогон упрется в срок, остальные будут первыми в следующий раз
        query = (select(Connection.id).where(Connection.status != "revoked", Connection.provider == svc.provider)
                 .order_by(Connection.checked_at.asc().nulls_first(), Connection.created_at))
        # полная ступень остановки (#627: заявка одобрена или просрочена, клиент закрыт или удален): токены не
        # проверяются и не обновляются; число таких подключений идет в итог, имен нет
        stopped = db.scalar(select(func.count()).select_from(Connection).where(
            Connection.status != "revoked", Connection.provider == svc.provider,
            Connection.client_id.in_(service_hold.held_ids(service_hold.FULL)))) or 0
        if stopped:
            counts["service_hold"] = stopped
        ids = db.scalars(query.where(service_hold.not_held(Connection.client_id, service_hold.FULL))).all()
    items = []  # (карточка клиента или None для тихой отметки, (id, прежний, новый))
    pending = []  # отказы API: статус ставится после прогона, если отказ не массовый
    for n, conn_id in enumerate(ids):
        if time.monotonic() > deadline:
            counts["not_checked"] = len(ids) - n
            break
        wait_db(factory, deadline)
        with factory() as db:
            try:
                result = check_one(db, conn_id, gateway, api)
            except crypto.KeyUnavailable:
                counts["key_unavailable"] += 1
                notify("Echo AI, проверка подключений %s остановлена: ключ шифрования токенов недоступен "
                       "(TOKEN_ENC_KEY). Статусы клиентов не меняли." % svc.genitive)
                return counts
            except Exception as e:  # ошибка в нашем коде не должна останавливать проверку остальных клиентов
                db.rollback()
                log.error("Проверка подключения %s: ошибка %s", conn_id, type(e).__name__)
                result = Result("error")
            if result.kind == "api_rejected":
                pending.append((conn_id, result))
                continue
            counts[result.kind] += 1
            if result.kind == "needs_action" and result.reason == "refresh_rejected":
                counts["refresh_rejected"] += 1  # поставлено в этом прогоне (для пояснения о массовом отказе)
            _note(db, conn_id, result, items)
    checked = sum(counts[k] for k in ("ok", "expiring", "unavailable", "app_rejected", "app_unavailable",
                                      "unreadable", "error"))
    mass = len(pending) >= MASS_MIN and len(pending) * 2 > checked + len(pending)
    for conn_id, result in pending:
        with factory() as db:
            if mass:  # сервис отказал большинству сразу: похоже на сбой у нас, клиентов не трогаем
                counts["api_rejected_held"] += 1
            else:
                result = _settle(db, conn_id, result)
                counts[result.kind] += 1
            _note(db, conn_id, result, items)
    head = ["Echo AI, подключения %s:" % svc.genitive]
    if counts["not_checked"]:
        head.append("- прогон остановлен по сроку, не проверено %d подключений: %s отвечает медленно? "
                    "Они первые в следующем прогоне." % (counts["not_checked"], svc.nominative))
    if mass:
        head.append("- %s у %d из %d проверенных подключений: похоже на сбой у нас или у %s, "
                    "статусы клиентов не меняли. %s"
                    % (svc.mass_what, len(pending), checked + len(pending), svc.genitive, svc.mass_hint))
    refused = counts["refresh_rejected"]
    if svc.refresh_mass and refused >= MASS_MIN and refused * 2 > checked + refused + len(pending):
        head.append("- %s отклонил обновление токена сразу у %d из %d проверенных подключений: %s"
                    % (svc.nominative, refused, checked + refused + len(pending), svc.refresh_mass))
    if counts["app_rejected"]:
        head.append("- %s отклоняет наше приложение у %d подключений (invalid_client или unauthorized_client): "
                    "%s Статусы клиентов не меняли." % (svc.nominative, counts["app_rejected"], svc.app_hint))
    if counts["app_unavailable"]:
        head.append("- Google отказывает нашему проекту у %d подключений (API выключен: SERVICE_DISABLED или "
                    "accessNotConfigured): включите Search Console API и Google Analytics Admin API в проекте "
                    "Google Cloud. Статусы клиентов не меняли." % counts["app_unavailable"])
    intro = tuple(line.removeprefix("- ") for line in head[1:])  # сбои у нас повторяются, пока есть (решение 45)

    def build(cards: list, foot: str = ""):
        return alert_sites.compose(head[0], ("Что случилось",), cards, intro=intro, foot=foot,
                                   line=lambda row: "- " + row[0])

    cards: list[alert_sites.Card] = []
    marks, left = [], 0
    for card, mark in items:
        if card is None:
            marks.append(mark)  # отметка без сообщения (клиент сам отключил)
        elif left == 0 and len(cards) < MAX_LINES and len(build(cards + [card])) <= alerts.MAX_TEXT - 60:
            cards.append(card)
            marks.append(mark)
        else:
            left += 1  # не вошло в сообщение: не отмечаем, попадет в следующий прогон
    sent = True
    if intro or cards or left:
        sent = notify(build(cards, "И еще %d, придут в следующий прогон" % left if left else ""))
        counts["alerts"] = len(intro) + len(cards) + bool(left)
    if sent:  # не принято Telegram: отметки не ставим, сбои попадут в следующий прогон
        with factory() as db:
            for mark in marks:
                _set_alert(db, *mark)
    else:
        counts["alert_failed"] = 1
    return counts


class Terminated(BaseException):
    """Служба получила SIGTERM: systemd по TimeoutStartSec или остановка службы. BaseException, чтобы
    ни один `except Exception` в сборщиках не проглотил сигнал и не продолжил работу."""


_stopping = threading.Event()  # служба остановлена сигналом: полосы сборщиков (_lane) новых шагов не начинают


def _on_term(signum, frame):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)  # второй сигнал не прерывает оповещение; потом systemd добьет SIGKILL
    _stopping.set()
    raise Terminated()


def main() -> int:
    """Вход службы. SIGTERM (systemd завершает службу по сроку) раньше обрывал ее молча: теперь о прерывании узнаем
    (Issue #523, решение 124). Сообщение уходит из самой службы, пока systemd ждет TimeoutStopSec до SIGKILL."""
    _stopping.clear()
    if threading.current_thread() is not threading.main_thread():
        return _main()
    begun = time.monotonic()
    previous = signal.signal(signal.SIGTERM, _on_term)
    try:
        try:
            return _main()
        except Terminated:
            minutes = int((time.monotonic() - begun) // 60)
            log.error("Служба echo-token-health прервана сигналом SIGTERM через %d мин", minutes)
            alerts.send("Echo AI, служба echo-token-health прервана сигналом через %d мин (вышел срок службы или "
                        "остановка): незавершенные клиенты пойдут в следующем запуске, прежние числа клиентам "
                        "остаются с их датой, смотрите журнал echo-token-health." % minutes)
            return 143
    finally:
        signal.signal(signal.SIGTERM, previous)


def _preload() -> None:
    """Загрузить весь код релиза до начала сбора: сбор идет часами, а выкат за это время может убрать каталог релиза
    (хранятся пять последних), и отложенный импорт внутри сборщика упал бы посреди ночи."""
    for module in pkgutil.walk_packages(echo_api.__path__, "echo_api."):
        if module.name.endswith((".main", ".__main__")):
            continue
        try:
            importlib.import_module(module.name)
        except Exception as e:  # noqa: BLE001 - чужой модуль не должен останавливать проверку токенов
            log.error("Модуль %s не загружен заранее: %s", module.name, type(e).__name__)


def _main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    _preload()
    from echo_api.database import session_factory
    from echo_api.gateway import YandexGateway
    from echo_api.google_api import GoogleApi
    from echo_api.yandex_api import YandexApi

    started = time.monotonic()
    _weekly_report(session_factory)  # запасная точка сборки недельного отчета (Issue #719), первым шагом
    _monthly_report(session_factory)  # и месячного (Issue #1315)
    try:
        counts = run(session_factory(), YandexGateway(), YandexApi(), google=(g.GoogleGateway(), GoogleApi()))
    except Exception as e:  # база недоступна и т. п.: без этого прогон падал бы молча
        log.error("Проверка подключений упала: %s", type(e).__name__)
        alerts.send("Echo AI, проверка подключений Яндекса и Google упала (%s): смотрите журнал echo-token-health. "
                    "Статусы клиентов не меняли." % type(e).__name__)
        return 1
    _line("итог: " + (", ".join("%s=%d" % kv for kv in sorted(counts.items())) or "подключений нет"))
    # busy (идет другой прогон) и google_not_configured (выключатель) не ошибки
    bad = ("key_unavailable", "error", "alert_failed", "not_checked")
    failed = any(counts[k] or counts["google_" + k] for k in bad)
    repo_failed = _repo_health(session_factory, started)
    repo_failed = _threads_health(session_factory) or repo_failed
    numbers_failed = _collect_numbers(session_factory, started, counts)
    gate_failed = _index_gate(session_factory)
    return 1 if numbers_failed or gate_failed or repo_failed or failed else 0


def _repo_health(session_factory, started: float) -> bool:
    """Суточная проверка доступов к репозиторию сайта, сверка установок приложения GitHub (Issue #824, решение 895
    (1)) и проверка «дойдет ли правка до сайта» (Issue #1584), echo_api/repo_health.py, до сборщиков чисел: до 37
    минут из их общего срока в 8 часов, а последний взятый клиент может добавить до 3. После METRICS_DEADLINE
    путь правок не проверяем: служба не выходит за TimeoutStartSec. True = сбой."""
    from echo_api import repo_health

    try:
        rcounts = repo_health.run(session_factory(), reach_until=started + METRICS_DEADLINE)
    except Exception as e:  # noqa: BLE001 - проверка не должна ронять сборщиков
        log.error("Проверка доступов к репозиторию упала: %s", type(e).__name__)
        return True
    _line("итог сверки репозиториев: " + (", ".join("%s=%d" % kv for kv in sorted(rcounts.items()))
                                          or "доступов нет"))
    return repo_health.failed(rcounts)


def _threads_health(session_factory) -> bool:
    """Профили Threads (Issue #1133): действует ли токен, и его продление раз в неделю (threads_access.daily).
    True = сбой у нас; недоступность Threads и отозванный токен не сбой."""
    from echo_api import threads_access
    from echo_api.threads_api import ThreadsApi

    try:
        counts = threads_access.daily(session_factory(), ThreadsApi())
    except Exception as e:  # noqa: BLE001 - проверка не должна ронять сборщиков
        log.error("Проверка профилей Threads упала: %s", type(e).__name__)
        return True
    _line("итог Threads: " + (", ".join("%s=%d" % kv for kv in sorted(counts.items())) or "профилей нет"))
    if counts["expiring"]:
        alerts.send("Echo AI: Threads не продлевает доступ, до конца срока меньше 14 дней. Профилей: %d. "
                    "Смотрите журнал echo-token-health." % counts["expiring"])
    return bool(counts["error"] or counts["key_unavailable"] or counts["expiring"])


WEEKLY_REPORT_LIMIT = 60  # секунд на запасную сборку недельного отчета: только чтение базы


def _weekly_report(session_factory) -> None:
    """Недельный отчет (Issue #719, docs/WEEKLY-REPORT.md, раздел 8): запасная точка на случай выключенного
    echo-notify.timer (откат сводок по runbook), тогда отчет собирается на следующее утро. Первым шагом, а не последним:
    последний шаг под общим пределом сборщиков (METRICS_DEADLINE, решение 124) мог бы не успеть. Идемпотентно: неделю,
    собранную из notify run, второй раз не собирает. Сбой не меняет итог проверки подключений; об ошибке сборки
    оповещает сам запуск (alert_errors, раз в сутки, с сайтом и кодом)."""
    from echo_api import weekly_report

    try:
        counts = weekly_report.safe_run(session_factory(), alerts.send, alert_errors=True,
                                        deadline=time.monotonic() + WEEKLY_REPORT_LIMIT)
    except Exception as e:  # noqa: BLE001 - база недоступна: проверка подключений скажет об этом сама
        log.error("Недельный отчет: запуск не удался (%s)", type(e).__name__)
        return
    _line("итог недельного отчета: " + (", ".join("%s=%d" % kv for kv in sorted(counts.items())) or "нечего собирать"))


def _monthly_report(session_factory) -> None:
    """Месячный отчет (Issue #1315): та же запасная точка и то же оповещение о сбое, что у недельного."""
    from echo_api import monthly_report

    try:
        counts = monthly_report.safe_run(session_factory(), alerts.send, alert_errors=True,
                                         deadline=time.monotonic() + WEEKLY_REPORT_LIMIT)
    except Exception as e:  # noqa: BLE001 - база недоступна: проверка подключений скажет об этом сама
        log.error("Месячный отчет: запуск не удался (%s)", type(e).__name__)
        return
    _line("итог месячного отчета: " + (", ".join("%s=%d" % kv for kv in sorted(counts.items())) or "нечего собирать"))


def _index_gate(session_factory) -> bool:
    """Калитка выпуска по индексации (Issue #609, решение 147) после сборщиков: те же данные Вебмастера, без
    вызовов Яндекса. Считает всех с работающим Яндексом, кому калитку не выключил человек (решение 1792).
    True = сбой."""
    from echo_api import index_gate

    try:
        gcounts = index_gate.run(session_factory())
    except Exception as e:  # noqa: BLE001 - расчет не должен ронять проверку подключений и сборщики
        log.error("Калитка индексации упала: %s", type(e).__name__)
        alerts.send("Echo AI, расчет калитки индексации упал (%s): смотрите журнал echo-token-health. Выпуск статей "
                    "калитка не останавливает." % type(e).__name__)
        return True
    _line("итог калитки индексации: " + (", ".join("%s=%d" % kv for kv in sorted(gcounts.items()))
                                         or "нет клиентов"))
    return index_gate.failed(gcounts)


def _collect_posts(session_factory, started: float, counts: Counter, deadline: float | None = None) -> bool:
    """Задание post_results (Issue #1131). True = сбой. Площадка или Метрика не ответила: не сбой, спросим завтра."""
    from echo_api import post_results
    from echo_api.gateway import YandexGateway

    yandex = None if counts["key_unavailable"] else (YandexGateway(), _metrika_api())
    try:
        pcounts = post_results.run(session_factory(), yandex, deadline=_until(started, deadline),
                                   hard_stop=started + HARD_STOP)
    except Exception as e:  # noqa: BLE001 - задание не должно ронять проверку и сборщики
        log.error("Отклик постов упал: %s", type(e).__name__)
        alerts.send("Echo AI, отклик на посты в соцсетях упал (%s): смотрите журнал echo-token-health."
                    % type(e).__name__)
        return True
    _line("итог отклика постов: " + (", ".join("%s=%d" % kv for kv in sorted(pcounts.items())) or "клиентов нет"))
    if post_results.failed(pcounts):
        alerts.send("Echo AI, отклик на посты в соцсетях: %s, смотрите журнал echo-token-health."
                    % _numbers_problem(pcounts))
        return True
    return False


def _day() -> int:
    """Номер дня для порядка сборщиков (подменяется в тестах)."""
    return datetime.now(UTC).date().toordinal()


_limits = AccountLimits()  # паузы аккаунтов Метрики этого запуска, общие для полос (Issue #1777)


def _metrika_api() -> AccountApi:
    """Свой на каждый сборщик: он помнит текущего клиента."""
    return AccountApi(_limits)


def _load_limits(session_factory) -> None:
    global _limits
    try:
        wait_db(session_factory(), time.monotonic() + DB_WAIT)
        _limits = AccountLimits.load(session_factory())
    except Exception as e:  # noqa: BLE001 - без номеров аккаунтов пауза остается у каждого клиента своя
        log.error("Аккаунты Метрики не прочитаны: %s", type(e).__name__)
        _limits = AccountLimits()


def _tell_spent() -> None:
    accounts, clients = _limits.spent()
    _line("итог аккаунтов Метрики: " + ("spent=%d, clients=%d" % (accounts, clients) if accounts
                                       else "исчерпанных нет"))
    if accounts:
        alerts.send("Echo AI, исчерпан предел Метрики: аккаунтов %d, клиентов %d. Остальное соберем завтра."
                    % (accounts, clients))


def _collect_numbers(session_factory, started: float, counts: Counter) -> bool:
    """Сборщики чисел после проверки подключений. True = сбой хотя бы одного.

    Идут четырьмя полосами одновременно (Issue #633), внутри полосы по очереди. Полосы делятся по внешним сервисам:
    Метрику спрашивают только две из них (ее предел три запроса сразу на аккаунт), а долгая первая догрузка вклада
    статей и сотни вопросов проверки страниц не отнимают время у чисел сайта. Каждый сборщик под своим try. Без ключа
    шифрования токены не читаются: Google не запускается при нехватке ключа проверки Google, Яндекс при нехватке ключа
    Яндекса."""
    yandex = not counts["key_unavailable"]
    google = yandex and not counts["google_key_unavailable"]
    end = started + METRICS_DEADLINE
    _load_limits(session_factory)
    lanes = [
        # скорость сайта (PageSpeed, решение 1016): замер ждет чужой сервис по 10-40 секунд (Issue #1099). Своя
        # проверка страниц (Issue #1768) в той же полосе: обе открывают сайт клиента, вместе они бы его нагрузили
        [lambda until: _collect_speed(session_factory, started, until),
         lambda until: _check_pages(session_factory, started, until)],
        [*([lambda until: _collect_google_site_numbers(session_factory, started, until),
            lambda until: _collect_article_results(session_factory, started, until)] if google else []),
         lambda until: _collect_pages(session_factory, started, counts, until)],
        [lambda until: _collect_yandex("metrika", "Метрики", session_factory, started, until),
         lambda until: _collect_yandex("webmaster", "Вебмастера", session_factory, started, until)] if yandex else [],
        # вклад статей (Issue #604), чтение статей (Issue #858), отклик на посты в соцсетях (Issue #1131)
        [lambda until: _collect_contribution(session_factory, started, counts, until),
         lambda until: _collect_reading(session_factory, started, counts, until),
         lambda until: _collect_posts(session_factory, started, counts, until)],
    ]
    # числа дня с догрузкой (Issue #643) и оперативные числа (решение 937) спрашивают те же Метрику и Вебмастер и идут
    # всегда после них: недельный отчет собирается, как только есть числа дня, и читает собранное Вебмастером
    after = [[], [], [lambda until: _collect_days(session_factory, started, counts, until),
                      lambda until: _collect_fresh(session_factory, started, counts, until)], []]
    waits = [_alongside(lambda steps=steps, last=last: _lane(steps, last, end, session_factory))
             for steps, last in zip(lanes, after, strict=True)]
    bad = any([wait() for wait in waits])
    _tell_spent()
    # новые причины поиска последними: по только что собранному Google, Вебмастером и проверкой страниц
    return _search_problems(session_factory, started) or bad


def _lane(steps: list, last: list, end: float, session_factory=None) -> bool:
    """Полоса сборщиков: шаги по очереди до общего срока end. True = сбой хотя бы одного.

    Остаток срока делится поровну на оставшиеся шаги, а порядок steps сдвигается каждый день (решение 124): долгий шаг
    не оставляет следующий без времени, а сэкономленное достается следующим. last: шаги после них, всегда в конце.
    session_factory: перед шагом дождаться базы, если она перезапускается."""
    shift, bad = _day() % max(1, len(steps)), False
    steps = steps[shift:] + steps[:shift] + last
    for n, step in enumerate(steps):
        if _stopping.is_set():
            return True
        if session_factory is not None:
            with contextlib.suppress(Exception):  # не дождались: шаг сам скажет об этом
                wait_db(session_factory(), end)
        at = time.monotonic()
        bad = step(at + max(0.0, end - at) / (len(steps) - n)) or bad
    return bad


def _until(started: float, deadline: float | None) -> float:
    """Срок сборщика: доля от полосы (_lane), без нее общий срок запуска."""
    return started + METRICS_DEADLINE if deadline is None else deadline


def _line(text: str) -> None:
    """Строка итога одной записью: print пишет перевод строки отдельно, и строки двух потоков могли бы склеиться, а
    echo-ctl такую не покажет."""
    sys.stdout.write(text + "\n")


def _alongside(step):
    """Запускает step в своем потоке. Возвращает функцию: дождаться и получить итог (True = сбой, как и падение).
    daemon: при остановке службы (SIGTERM) процесс не ждет чужого ответа."""
    result = [True]

    def work():
        result[0] = step()

    thread = threading.Thread(target=work, name="alongside", daemon=True)
    thread.start()

    def wait() -> bool:
        thread.join()
        return result[0]

    return wait


def _collect_pages(session_factory, started: float, counts: Counter, deadline: float | None = None) -> bool:
    """Задание page_watch (решение 1344) у всех проектов с подключенным Google. True = сбой (ключ шифрования, наша
    ошибка). Отказ Google и нехватка времени не сбой: причина видна в кабинете, адреса дойдут в следующий запуск."""
    from echo_api import page_watch
    from echo_api.google_api import GoogleApi

    if counts["key_unavailable"] or counts["google_key_unavailable"]:
        return False
    try:
        pcounts = page_watch.run(session_factory(), g.GoogleGateway(), GoogleApi(),
                                 deadline=_until(started, deadline), hard_stop=started + HARD_STOP)
    except Exception as e:  # noqa: BLE001 - задание не должно ронять проверку и сборщики
        log.error("Проверка страниц упала: %s", type(e).__name__)
        alerts.send("Echo AI, проверка страниц в поиске упала (%s): смотрите журнал echo-token-health." %
                    type(e).__name__)
        return True
    _line("итог проверки страниц: " + (", ".join("%s=%d" % kv for kv in sorted(pcounts.items())) or "нет проектов"))
    if page_watch.failed(pcounts):
        alerts.send("Echo AI, проверка страниц в поиске: %s, смотрите журнал echo-token-health."
                    % _numbers_problem(pcounts))
        return True
    return False


def _check_pages(session_factory, started: float, deadline: float | None = None) -> bool:
    """Своя проверка страниц карты сайта (page_check, Issue #1768). True = сбой у нас. Молчащий сайт, отказ и нехватка
    времени не сбой: причина в server-verify, остальные сайты первыми в следующий запуск."""
    from echo_api import page_check

    try:
        pcounts = page_check.run(session_factory(), deadline=_until(started, deadline), hard_stop=started + HARD_STOP)
    except Exception as e:  # noqa: BLE001 - задание не должно ронять проверку и сборщики
        log.error("Своя проверка страниц упала: %s", type(e).__name__)
        alerts.send("Echo AI, своя проверка страниц сайтов упала (%s): смотрите журнал echo-token-health."
                    % type(e).__name__)
        return True
    _line("итог своей проверки страниц: " + (", ".join("%s=%d" % kv for kv in sorted(pcounts.items()))
                                             or "нет проектов"))
    if page_check.failed(pcounts):
        alerts.send("Echo AI, своя проверка страниц сайтов: %s, смотрите журнал echo-token-health."
                    % _numbers_problem(pcounts))
        return True
    return False


def _search_problems(session_factory, started: float) -> bool:
    """Новые причины, по которым страниц нет в поиске: сообщение команде (search_problems). True = сбой."""
    from echo_api import search_problems

    try:
        pcounts = search_problems.run(session_factory(), stop_at=started + HARD_STOP)
    except Exception as e:  # noqa: BLE001 - сообщение не должно ронять проверку и сборщики
        log.error("Причины поиска упали: %s", type(e).__name__)
        alerts.send("Echo AI, проверка новых причин в поиске упала (%s): смотрите журнал echo-token-health."
                    % type(e).__name__)
        return True
    _line("итог причин поиска: " + (", ".join("%s=%d" % kv for kv in sorted(pcounts.items())) or "нет проектов"))
    if search_problems.failed(pcounts):
        alerts.send("Echo AI, проверка новых причин в поиске: сбой у части клиентов (%d), смотрите журнал "
                    "echo-token-health." % pcounts["client_failed"])
        return True
    return False


def _collect_fresh(session_factory, started: float, counts: Counter, deadline: float | None = None) -> bool:
    """Задание fresh_numbers (решение 937). True = сбой (ключ шифрования, наша ошибка). Отказы сервисов не сбой:
    числа обновятся при открытии кабинета. Выключено ECHO_FRESH_NUMBERS=off: шага нет. Новых клиентов после своей
    доли срока (_until) не берет, предел клиента не позже started + HARD_STOP (решение 124)."""
    from echo_api import fresh_numbers
    from echo_api.gateway import YandexGateway
    from echo_api.google_api import GoogleApi

    if not fresh_numbers.enabled():
        return False
    yandex = None if counts["key_unavailable"] else (YandexGateway(), _metrika_api())
    google = None if (counts["key_unavailable"] or counts["google_key_unavailable"]) else (g.GoogleGateway(),
                                                                                          GoogleApi())
    if yandex is None and google is None:
        return False
    try:
        fcounts = fresh_numbers.run(session_factory(), yandex, google, deadline=_until(started, deadline),
                                    hard_stop=started + HARD_STOP)
    except Exception as e:  # noqa: BLE001 - задание не должно ронять проверку и сборщики
        log.error("Оперативные числа упали: %s", type(e).__name__)
        return True
    _line("итог оперативных чисел: " + (", ".join("%s=%d" % kv for kv in sorted(fcounts.items())) or "клиентов нет"))
    if fresh_numbers.failed(fcounts):
        alerts.send("Echo AI, оперативные числа: %s, смотрите журнал echo-token-health." % _numbers_problem(fcounts))
        return True
    return False


def _collect_days(session_factory, started: float, counts: Counter, deadline: float | None = None) -> bool:
    """Задание metric_days. True = сбой (ключ шифрования, наша ошибка). Отказы сервисов и лимит не сбой: дни
    перечитаются завтра. Без ключа Яндекса или Google соответствующий сервис не трогается."""
    from echo_api import metric_days
    from echo_api.gateway import YandexGateway
    from echo_api.google_api import GoogleApi

    yandex = None if counts["key_unavailable"] else (YandexGateway(), _metrika_api())
    google = None if (counts["key_unavailable"] or counts["google_key_unavailable"]) else (g.GoogleGateway(),
                                                                                          GoogleApi())
    if yandex is None and google is None:
        return False
    try:
        dcounts = metric_days.run(session_factory(), yandex, google, deadline=_until(started, deadline),
                                  hard_stop=started + HARD_STOP)
    except Exception as e:  # noqa: BLE001 - задание не должно ронять проверку и сборщики
        log.error("Числа дня упали: %s", type(e).__name__)
        alerts.send("Echo AI, догрузка чисел по дням упала (%s): смотрите журнал echo-token-health. Числа «Здоровья "
                    "сайта» не затронуты." % type(e).__name__)
        return True
    _line("итог чисел дня: " + (", ".join("%s=%d" % kv for kv in sorted(dcounts.items())) or "клиентов нет"))
    if metric_days.failed(dcounts):
        alerts.send("Echo AI, догрузка чисел по дням: %s, смотрите журнал echo-token-health."
                    % _numbers_problem(dcounts))
        return True
    return False


def _collect_contribution(session_factory, started: float, counts: Counter, deadline: float | None = None) -> bool:
    """Задание article_contribution (Issue #604). True = сбой (ключ шифрования, наша ошибка). Отказы сервисов и лимит
    не сбой: снимки перечитаются завтра, прежние остаются со своими датами."""
    from echo_api import article_contribution
    from echo_api.gateway import YandexGateway
    from echo_api.google_api import GoogleApi

    yandex = None if counts["key_unavailable"] else (YandexGateway(), _metrika_api())
    google = None if (counts["key_unavailable"] or counts["google_key_unavailable"]) else (g.GoogleGateway(),
                                                                                          GoogleApi())
    if yandex is None and google is None:
        return False
    try:
        acounts = article_contribution.run(session_factory(), yandex, google, deadline=_until(started, deadline),
                                           hard_stop=started + HARD_STOP)
    except Exception as e:  # noqa: BLE001 - задание не должно ронять проверку и сборщики
        log.error("Вклад статей упал: %s", type(e).__name__)
        alerts.send("Echo AI, вклад статей упал (%s): смотрите журнал echo-token-health. Числа «Здоровья сайта» не "
                    "затронуты." % type(e).__name__)
        return True
    _line("итог вклада статей: " + (", ".join("%s=%d" % kv for kv in sorted(acounts.items())) or "клиентов нет"))
    if article_contribution.failed(acounts):
        alerts.send("Echo AI, вклад статей: %s, смотрите журнал echo-token-health." % _numbers_problem(acounts))
        return True
    return False


def _collect_reading(session_factory, started: float, counts: Counter, deadline: float | None = None) -> bool:
    """Задание article_reading (Issue #858). True = сбой (ключ шифрования, наша ошибка). Разовый отказ и лимит не сбой:
    недели перечитаются завтра, прежние остаются со своими датами."""
    from echo_api import article_reading
    from echo_api.gateway import YandexGateway

    if counts["key_unavailable"]:
        return False
    try:
        rcounts = article_reading.run(session_factory(), (YandexGateway(), _metrika_api()),
                                      deadline=_until(started, deadline), hard_stop=started + HARD_STOP)
    except Exception as e:  # noqa: BLE001 - задание не должно ронять проверку и сборщики
        log.error("Чтение статей упало: %s", type(e).__name__)
        alerts.send("Echo AI, чтение статей упало (%s): смотрите журнал echo-token-health. Числа «Здоровья сайта» не "
                    "затронуты." % type(e).__name__)
        return True
    _line("итог чтения статей: " + (", ".join("%s=%d" % kv for kv in sorted(rcounts.items())) or "клиентов нет"))
    if article_reading.failed(rcounts):
        alerts.send("Echo AI, чтение статей: %s, смотрите журнал echo-token-health." % _numbers_problem(rcounts))
        return True
    return False


def _numbers_problem(c: Counter) -> str:
    """Что случилось со сбором чисел, только числом: без имен и адресов клиентов (оповещение уходит в Telegram)."""
    parts = []
    if c["client_timeout"]:
        parts.append("не уложились в предел %d мин на клиента: %d (остальное в следующем запуске, прежние числа "
                     "остаются с датой)" % (CLIENT_LIMIT // 60, c["client_timeout"]))
    left = c["not_checked"] + c["not_collected"]
    if left:
        parts.append("прогон не дошел до клиентов из-за общего срока: %d" % left)
    if c["key_unavailable"]:
        parts.append("ключ шифрования недоступен")
    if c["stopped_forbidden"]:
        parts.append("ключ PageSpeed отвергнут Google (проверьте ключ, ограничение по IP и включение API)")
    other = sum(c[k] for k in ("error", "client_failed", "unreadable", "bad_counter", "bad_metric", "bad_period",
                               "bad_filter"))
    if other:  # исходы Метрики, Вебмастера и Google, которые поднимают код выхода 1 (кроме предела и общего срока)
        parts.append("сбой у клиентов: %d" % other)
    if c["reading_rejected"]:
        parts.append("Три дня подряд отчет Метрики не прошел проверку. Проверьте имена показателей. "
                     "Клиентов: %d"
                     % c["reading_rejected"])
    if c["details_store_error"]:  # снимок подробностей Вебмастера не записался (Issue #973, решение 1043)
        parts.append("подробности Вебмастера не записались в базу: %d" % c["details_store_error"])
    return "; ".join(parts) or "сбой у клиентов"


def _collect_yandex(name: str, title: str, session_factory, started: float, deadline: float) -> bool:
    """Сбор чисел Метрики или Вебмастера. True = сбой сбора (код возврата 1)."""
    from echo_api import metrika_collect, webmaster_collect
    from echo_api.gateway import YandexGateway
    from echo_api.yandex_api import YandexApi

    module = {"metrika": metrika_collect, "webmaster": webmaster_collect}[name]
    try:
        mcounts = module.run(session_factory(), YandexGateway(), _metrika_api() if name == "metrika" else YandexApi(),
                             deadline=deadline, hard_stop=started + HARD_STOP)
    except Exception as e:  # noqa: BLE001 - сбор одного сервиса не должен ронять проверку и другой сбор
        log.error("Сбор чисел %s упал: %s", title, type(e).__name__)
        alerts.send("Echo AI, сбор чисел %s для «Здоровья сайта» упал (%s): смотрите журнал echo-token-health. "
                    "Прежние числа клиентам остаются с их датой." % (title, type(e).__name__))
        return True
    _line("итог %s (числа): " % name + (", ".join("%s=%d" % kv for kv in sorted(mcounts.items()))
                                        or "клиентов нет"))
    if name == "webmaster":
        _watch_final(session_factory)
    if module.failed(mcounts):
        alerts.send("Echo AI, сбор чисел %s для «Здоровья сайта»: %s, смотрите журнал echo-token-health."
                    % (title, _numbers_problem(mcounts)))
        return True
    return False


def _watch_final(session_factory) -> None:
    """Не пропал ли после сбора общий порог окончательности дня Яндекса (Issue #2147). Сбой сверки сбор не роняет."""
    from echo_api import article_results

    try:
        article_results.watch_final(session_factory())
    except Exception as e:  # noqa: BLE001 - числа уже записаны, порог сверит следующий запуск
        log.error("Порог дней Яндекса не сверен: %s", type(e).__name__)


def _collect_speed(session_factory, started: float, deadline: float | None = None) -> bool:
    """Сбор скорости сайтов клиентов (pagespeed_collect, Issue #38): раз в неделю на клиента, остальные дни запуск
    ничего не измеряет. True = сбой (отказ ключа, сбой клиента, предел времени, не дошли до клиентов). Без ключа
    PSI_API_KEY сбор не идет и сбоем не считается: в итоге строка no_key."""
    from echo_api import pagespeed_collect

    try:
        scounts = pagespeed_collect.run(session_factory(), deadline=_until(started, deadline),
                                        hard_stop=started + HARD_STOP)
    except Exception as e:  # noqa: BLE001 - сбор скорости не должен ронять проверку подключений и другие сборщики
        log.error("Сбор скорости PageSpeed упал: %s", type(e).__name__)
        alerts.send("Echo AI, сбор скорости сайтов (PageSpeed) упал (%s): смотрите журнал echo-token-health. Прежние "
                    "числа клиентам остаются с их датой." % type(e).__name__)
        return True
    _line("итог PageSpeed (скорость): " + (", ".join("%s=%d" % kv for kv in sorted(scounts.items())) or "клиентов нет"))
    if pagespeed_collect.failed(scounts):
        alerts.send("Echo AI, сбор скорости сайтов (PageSpeed): %s, смотрите журнал echo-token-health."
                    % _numbers_problem(scounts))
        return True
    return False


def _collect_google_site_numbers(session_factory, started: float, deadline: float | None = None) -> bool:
    """Сбор суммарных чисел Google по сайту (google_metrics). True = сбой сбора."""
    from echo_api import google_metrics
    from echo_api.google_api import GoogleApi

    try:
        mcounts = google_metrics.run(session_factory(), g.GoogleGateway(), GoogleApi(),
                                     deadline=_until(started, deadline),
                                     hard_stop=started + HARD_STOP)
    except Exception as e:  # noqa: BLE001 - сбор чисел не должен ронять проверку подключений
        log.error("Сбор чисел Google упал: %s", type(e).__name__)
        alerts.send("Echo AI, сбор чисел Google для «Здоровья сайта» упал (%s): смотрите журнал echo-token-health. "
                    "Прежние числа клиентам остаются с их датой." % type(e).__name__)
        return True
    _line("итог Google (числа): " + (", ".join("%s=%d" % kv for kv in sorted(mcounts.items())) or "подключений нет"))
    if mcounts["key_unavailable"] or mcounts["client_failed"] or mcounts["client_timeout"] or mcounts["not_collected"]:
        alerts.send("Echo AI, сбор чисел Google для «Здоровья сайта»: %s, смотрите журнал echo-token-health."
                    % _numbers_problem(mcounts))
        return True
    return False


def _collect_article_results(session_factory, started: float, deadline: float | None = None) -> bool:
    """Числа Search Console по страницам вышедших статей (Issue #453). True = сбой (ключ шифрования, сбой у клиентов).
    Предел на клиента и общий жесткий срок службы те же, что у чисел сайта (решение 124); не уложились или не дошли до
    клиентов: оповещение и код 1, остальное в следующем запуске."""
    from echo_api import article_results
    from echo_api.google_api import GoogleApi

    try:
        mcounts = article_results.run(session_factory(), g.GoogleGateway(), GoogleApi(),
                                      deadline=_until(started, deadline),
                                      hard_stop=started + HARD_STOP)
    except Exception as e:  # noqa: BLE001 - сбор не должен ронять проверку подключений и другие сборщики
        log.error("Сбор результатов статей упал: %s", type(e).__name__)
        alerts.send("Echo AI, сбор результатов по вышедшим статьям упал (%s): смотрите журнал echo-token-health. "
                    "Прежние числа клиентам остаются с их датой." % type(e).__name__)
        return True
    _line("итог результатов статей: " + (", ".join("%s=%d" % kv for kv in sorted(mcounts.items())) or "нет работы"))
    if article_results.failed(mcounts):
        alerts.send("Echo AI, сбор результатов по вышедшим статьям: %s, смотрите журнал echo-token-health."
                    % _numbers_problem(mcounts))
        return True
    return False


if __name__ == "__main__":
    sys.exit(main())
