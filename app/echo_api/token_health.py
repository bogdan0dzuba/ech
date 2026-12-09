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
    """kind: ok, expiring, needs_action, unavailable, app_rejected, unreadable, error, revoked, skipped."""

    kind: str
    days_left: int | None = None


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
            token, used = conns.refresh(db, conn, gateway, _due)
        else:
            token, used = conns.access(db, conn, gateway)
        db.rollback()  # между запросами к Яндексу строка не держится (объект после этого перечитывается из базы)
        state = api.check(token)
        if state == "token_rejected":
            # один раз обновить: если другой процесс уже сменил токен, refresh не тратится, берется его токен
            token, used = conns.refresh(db, conn, gateway, lambda c, rejected=used: c.access_token_enc == rejected)
            db.rollback()
            state = api.check(token)
            if state == "token_rejected" and not conns.mark_needs_action(db, conn, "api_rejected", used=used):
                status = _status_now(db, conn_id)
                return Result("revoked" if status == "revoked" else "skipped")  # отозвано или подключено заново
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
    if state == "token_rejected":
        return Result("needs_action")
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
    """Что сообщить нам по этому подключению: (строка или None, прежний alert_kind, новый alert_kind)."""
    row = db.execute(
        select(Connection.status, Connection.reason, Connection.check_failures, Connection.alert_kind, Client.slug)
        .join(Client, Client.id == Connection.client_id)
        .where(Connection.id == conn_id)
    ).one_or_none()
    if row is None:
        return None, None, None
    status, reason, failures, old, slug = row
    if status == "revoked":
        new = None
    elif status == "needs_action":
        new = "needs_action"
    elif result.kind in ("expiring", "unreadable", "error"):
        new = result.kind
    elif result.kind == "unavailable":
        new = "unavailable" if failures >= FAILS_TO_ALERT else old
    elif result.kind == "ok":
        new = None
    else:  # app_rejected, skipped: о сбое у нас общее сообщение, по клиенту ничего не меняем
        new = old
    if new == old:
        return None, old, new
    if status == "revoked":  # клиент сам отключил: сообщать не о чем, только снять отметку
        return "", old, new
    line = {
        None: "снова в порядке",
        "needs_action": "нужно действие: %s. Клиент видит плашку «Подключить заново»" % REASON_TEXT.get(reason, reason),
        "expiring": "токен истекает (%s), продлить не удалось: нет refresh-токена или Яндекс не продлил срок"
        % ("срок: нет данных" if result.days_left is None else "через %d дн." % result.days_left),
        "unreadable": "токен не расшифровывается (ключ шифрования?), статус не меняли",
        "error": "ошибка в нашем коде проверки, смотрите журнал echo-token-health; статус не меняли",
        "unavailable": "проверка не проходит %d раз подряд (Яндекс недоступен или непонятный ответ), статус не меняли"
        % failures,
    }[new]
    return "- %s: %s" % (slug, line), old, new


def _set_alert(db: Session, conn_id, old, new):
    db.execute(
        update(Connection)
        .where(Connection.id == conn_id, Connection.alert_kind.is_not_distinct_from(old))
        .values(alert_kind=new)
    )
    db.commit()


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
        query = select(Connection.id).where(Connection.status != "revoked").order_by(Connection.created_at)
        ids = db.scalars(query).all()
    items = []  # (строка или "" для тихой отметки, (id, прежний, новый))
    for conn_id in ids:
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
            counts[result.kind] += 1
            record(db, conn_id, result)
            line, old, new = decide(db, conn_id, result)
            if line is not None:
                items.append((line, (conn_id, old, new)))
    head = ["Echo AI, подключения Яндекса:"]
    if counts["app_rejected"]:
        head.append("- Яндекс отклоняет наше приложение у %d подключений (invalid_client или unauthorized_client): "
                    "проверьте YANDEX_CLIENT_SECRET и приложение на oauth.yandex.ru. Статусы клиентов не меняли."
                    % counts["app_rejected"])
    body, marks, left = list(head), [], 0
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
            for conn_id, old, new in marks:
                _set_alert(db, conn_id, old, new)
    else:
        counts["alert_failed"] = 1
    return counts


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    from echo_api.database import session_factory
    from echo_api.gateway import YandexGateway
    from echo_api.yandex_api import YandexApi

    counts = run(session_factory(), YandexGateway(), YandexApi())
    print("итог: " + (", ".join("%s=%d" % kv for kv in sorted(counts.items())) or "подключений нет"))
    # busy (идет другой прогон) не ошибка
    return 1 if counts["key_unavailable"] or counts["error"] or counts["alert_failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
