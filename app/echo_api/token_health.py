"""Живость подключений Яндекса (Issue #111): `python -m echo_api.token_health`, раз в сутки таймером systemd.

Для каждого неотозванного подключения:
1. «нужно действие»: в Яндекс не ходим, только сообщаем нам (один раз на один сбой);
2. активное: плановое обновление токена, если до конца срока меньше 30 дней или Яндекс не выдавал токены 90 дней
   (Яндекс советует обновлять долгоживущие токены раз в три месяца, срок refresh-токена равен сроку OAuth-токена,
   https://yandex.ru/dev/id/doc/ru/tokens/refresh-client);
3. проверка токена самыми дешевыми запросами к Метрике и Вебмастеру. Отказ (401, 403): сначала одно обновление
   токена и повторная проверка, только потом «нужно действие» (причина api_rejected). Отказ при обновлении
   (invalid_grant): «нужно действие» (refresh_rejected). Сбой сети, 5xx, отказ нашему приложению: статус не меняется.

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
import logging
import sys
import time
from collections import Counter
from dataclasses import dataclass

from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from echo_api import alerts, crypto
from echo_api import connections as conns
from echo_api import yandex_oauth as y
from echo_api.models import Client, Connection, now

REFRESH_AHEAD = 30 * 86400  # секунд до конца срока: плановое обновление и оповещение нам, если не продлилось
REFRESH_EVERY = 90 * 86400  # обновлять, если Яндекс не выдавал токены столько времени
FAILS_TO_ALERT = 3  # прогонов подряд с недоступным Яндексом до оповещения
RUN_DEADLINE = 20 * 60  # секунд на прогон (TimeoutStartSec 30 мин): остальное в следующий прогон, сообщение уходит
MASS_MIN = 3  # предохранитель: от стольких отказов API за прогон и больше половины проверенных статусы не меняем
LOCK_KEY = 111_000_111  # pg_advisory_lock: один прогон за раз
MAX_LINES = 40

log = logging.getLogger("echo_api.token_health")

REASON_TEXT = {
    "scopes_missing": "выданы не все права",
    "refresh_rejected": "Яндекс отказал в обновлении токена: доступ отозван или истек",
    "no_refresh_token": "нет refresh-токена",
    "api_rejected": "Метрика или Вебмастер отклоняют токен",
    None: "причина неизвестна",
}


@dataclass
class Result:
    """kind: ok, expiring, needs_action, api_rejected (отказ API после обновления, статус ставит прогон),
    refresh_lost (плановое обновление отклонено, а токен еще работает), unavailable, app_rejected, unreadable,
    error, revoked, skipped. used: шифртекст отвергнутого токена."""

    kind: str
    days_left: int | None = None
    used: bytes | None = None


def _since(conn: Connection) -> float:
    value = conn.refreshed_at or conn.created_at
    return conns._aware(value).timestamp() if value else 0.0


def _due(conn: Connection) -> bool:
    """Плановое обновление. Без refresh-токена его не делаем: работающий токен не должен уходить в «нужно действие»
    раньше срока; если срок подходит, нам приходит «истекает» (ниже), клиента переводит только настоящий отказ."""
    if conn.refresh_token_enc is None:
        return False
    return conns._expiring(conn, REFRESH_AHEAD) or time.time() - _since(conn) >= REFRESH_EVERY


def _status_now(db: Session, conn_id) -> str | None:
    return db.scalar(select(Connection.status).where(Connection.id == conn_id))


def check_one(db: Session, conn_id, gateway, api) -> Result:
    """Проверить одно подключение. Блокировка строки только на время обновления токена (не на запросы к API)."""
    conn = db.get(Connection, conn_id, populate_existing=True)
    if conn is None or conn.status == "revoked":
        return Result("revoked")
    if conn.status == "needs_action":
        db.rollback()
        return Result("needs_action")
    try:
        if _due(conn):
            planned = not conns._expiring(conn)  # токен еще действует: отказ в обновлении сначала проверяем
            try:
                token, used = conns.refresh(db, conn, gateway, _due, mark_rejected=not planned)
            except y.OAuthRejected:
                if not planned:
                    raise
                return _refresh_lost(db, conn_id, api)
        else:
            token, used = conns.access(db, conn, gateway)
        db.rollback()  # между запросами к Яндексу строка не держится (объект после этого перечитывается из базы)
        state = api.check(token)
        if state == "token_rejected":
            # один раз обновить: если другой процесс уже сменил токен, refresh не тратится, берется его токен
            token, used = conns.refresh(db, conn, gateway, lambda c, rejected=used: c.access_token_enc == rejected)
            db.rollback()
            state = api.check(token)
            if state == "token_rejected":  # статус ставит прогон: при массовом отказе это сбой у нас (_settle)
                return Result("api_rejected", used=used)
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
        status = _status_now(db, conn_id)
        return Result({"revoked": "revoked", "needs_action": "needs_action"}.get(status, "skipped"))
    finally:
        db.rollback()
    if state != "ok":
        return Result("unavailable")
    db.refresh(conn)
    if conn.status != "active":
        return Result("revoked" if conn.status == "revoked" else "needs_action")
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
    if result.kind in ("ok", "expiring"):
        failures = 0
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
        select(Connection.status, Connection.reason, Connection.check_failures, Connection.alert_kind, Client.slug,
               Connection.checked_at)
        .join(Client, Client.id == Connection.client_id)
        .where(Connection.id == conn_id)
    ).one_or_none()
    if row is None:
        return None, None, None, None
    status, reason, failures, old, slug, gen = row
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
    else:  # app_rejected, api_rejected (массовый), skipped: о сбое у нас общее сообщение, по клиенту ничего не меняем
        new = old
    if new == old:
        return None, old, new, gen
    if status == "revoked":  # клиент сам отключил: сообщать не о чем, только снять отметку
        return "", old, new, gen
    line = {
        None: "снова в порядке",
        "needs_action": "нужно действие: %s. Клиент видит плашку «Подключить заново»" % REASON_TEXT.get(reason, reason),
        "expiring": "токен истекает (%s), продлить не удалось: нет refresh-токена или Яндекс не продлил срок"
        % ("срок: нет данных" if result.days_left is None else "через %d дн." % result.days_left),
        "refresh_lost": "Яндекс отклонил плановое обновление, но токен пока работает (%s): статус не меняли, "
        "до конца срока клиенту нужно подключиться заново"
        % ("срок: нет данных" if result.days_left is None else "осталось %d дн." % result.days_left),
        "unreadable": "токен не расшифровывается (ключ шифрования?), статус не меняли",
        "error": "ошибка в нашем коде проверки, смотрите журнал echo-token-health; статус не меняли",
        "unavailable": "проверка не проходит %d раз подряд (Яндекс недоступен или непонятный ответ), статус не меняли"
        % failures,
    }[new]
    return "- %s: %s" % (slug, line), old, new, gen


def _settle(db: Session, conn_id, result: Result) -> Result:
    """Отказ API подтвержден и не массовый: «нужно действие», если в строке все еще отвергнутый токен."""
    conn = db.get(Connection, conn_id, populate_existing=True)
    if conn is not None and conns.mark_needs_action(db, conn, "api_rejected", used=result.used):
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
        items.append((line, (conn_id, old, new, gen)))


def run(factory, gateway, api, notify=alerts.send) -> Counter:
    """Один прогон. factory: sessionmaker. Возвращает счетчики итогов (без данных клиентов)."""
    engine = factory.kw["bind"]
    with engine.connect() as lock:
        if not lock.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": LOCK_KEY}):
            lock.commit()
            return Counter(busy=1)
        lock.commit()  # блокировка сессионная: держится на этом соединении до unlock
        try:
            return _run(factory, gateway, api, notify)
        finally:
            lock.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": LOCK_KEY})
            lock.commit()


def _run(factory, gateway, api, notify) -> Counter:
    counts = Counter()
    with factory() as db:
        # давно не проверенные первыми: если прогон упрется в срок, остальные будут первыми в следующий раз
        # только Яндекс: проверка Google (свой API и свои отказы) отдельной задачей (Issue #332, docs/oauth-google.md)
        query = (select(Connection.id).where(Connection.status != "revoked", Connection.provider == conns.PROVIDER)
                 .order_by(Connection.checked_at.asc().nulls_first(), Connection.created_at))
        ids = db.scalars(query).all()
    items = []  # (строка или "" для тихой отметки, (id, прежний, новый))
    pending = []  # отказы API: статус ставится после прогона, если отказ не массовый
    started = time.monotonic()
    for n, conn_id in enumerate(ids):
        if time.monotonic() - started > RUN_DEADLINE:
            counts["not_checked"] = len(ids) - n
            break
        with factory() as db:
            try:
                result = check_one(db, conn_id, gateway, api)
            except crypto.KeyUnavailable:
                counts["key_unavailable"] += 1
                notify("Echo AI, проверка подключений Яндекса остановлена: ключ шифрования токенов недоступен "
                       "(TOKEN_ENC_KEY). Статусы клиентов не меняли.")
                return counts
            except Exception as e:  # ошибка в нашем коде не должна останавливать проверку остальных клиентов
                db.rollback()
                log.error("Проверка подключения %s: ошибка %s", conn_id, type(e).__name__)
                result = Result("error")
            if result.kind == "api_rejected":
                pending.append((conn_id, result))
                continue
            counts[result.kind] += 1
            _note(db, conn_id, result, items)
    checked = sum(counts[k] for k in ("ok", "expiring", "unavailable", "app_rejected", "unreadable", "error"))
    mass = len(pending) >= MASS_MIN and len(pending) * 2 > checked + len(pending)
    for conn_id, result in pending:
        with factory() as db:
            if mass:  # Метрика или Вебмастер отказали большинству сразу: похоже на сбой у нас, клиентов не трогаем
                counts["api_rejected_held"] += 1
            else:
                result = _settle(db, conn_id, result)
                counts[result.kind] += 1
            _note(db, conn_id, result, items)
    head = ["Echo AI, подключения Яндекса:"]
    if counts["not_checked"]:
        head.append("- прогон остановлен по сроку (%d мин.), не проверено %d подключений: Яндекс отвечает медленно? "
                    "Они первые в следующем прогоне." % (RUN_DEADLINE // 60, counts["not_checked"]))
    if mass:
        head.append("- Метрика или Вебмастер отклоняют токены у %d из %d проверенных подключений: похоже на сбой у нас "
                    "или у Яндекса, статусы клиентов не меняли. Проверьте приложение на oauth.yandex.ru."
                    % (len(pending), checked + len(pending)))
    if counts["app_rejected"]:
        head.append("- Яндекс отклоняет наше приложение у %d подключений (invalid_client или unauthorized_client): "
                    "проверьте YANDEX_CLIENT_SECRET и приложение на oauth.yandex.ru. Статусы клиентов не меняли."
                    % counts["app_rejected"])
    body, marks, left = list(head), [], 0  # строки сбоев у нас повторяются каждый прогон, пока сбой есть (решение 45)
    for line, mark in items:
        if not line:
            marks.append(mark)  # отметка без сообщения (клиент сам отключил)
        elif left == 0 and len(body) - len(head) < MAX_LINES and len("\n".join(body + [line])) <= alerts.MAX_TEXT - 40:
            body.append(line)
            marks.append(mark)
        else:
            left += 1  # не вошло в сообщение: не отмечаем, попадет в следующий прогон
    if left:
        body.append("- и еще %d, придут в следующий прогон" % left)
    sent = True
    if len(body) > 1:
        sent = notify("\n".join(body))
        counts["alerts"] = len(body) - 1
    if sent:  # не принято Telegram: отметки не ставим, сбои попадут в следующий прогон
        with factory() as db:
            for mark in marks:
                _set_alert(db, *mark)
    else:
        counts["alert_failed"] = 1
    return counts


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    from echo_api.database import session_factory
    from echo_api.gateway import YandexGateway
    from echo_api.yandex_api import YandexApi

    try:
        counts = run(session_factory(), YandexGateway(), YandexApi())
    except Exception as e:  # база недоступна и т. п.: без этого прогон падал бы молча
        log.error("Проверка подключений упала: %s", type(e).__name__)
        alerts.send("Echo AI, проверка подключений Яндекса упала (%s): смотрите журнал echo-token-health. "
                    "Статусы клиентов не меняли." % type(e).__name__)
        return 1
    print("итог: " + (", ".join("%s=%d" % kv for kv in sorted(counts.items())) or "подключений нет"))
    # busy (идет другой прогон) не ошибка
    return 1 if counts["key_unavailable"] or counts["error"] or counts["alert_failed"] or counts["not_checked"] else 0


if __name__ == "__main__":
    sys.exit(main())
