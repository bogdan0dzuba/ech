"""Общий проход сборщиков чисел по клиентам (Issue #1352): замок запуска, цикл по клиентам, ключ доступа клиента.

Новый сборщик берет их отсюда, а не заводит свою копию. Предел времени одного клиента: collect_budget.
"""
import math
import time
from collections import Counter
from contextlib import contextmanager

from sqlalchemy import text

from echo_api import connections as conns
from echo_api import crypto
from echo_api import yandex_oauth as y


@contextmanager
def run_lock(factory, key: int):
    """Один запуск сборщика за раз: истина, если замок взят. Сессионный, на своем соединении, транзакцию не держит."""
    with factory.kw["bind"].connect() as lock:
        got = bool(lock.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": key}))
        lock.commit()
        try:
            yield got
        finally:
            if got:
                lock.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": key})
                lock.commit()


def day_turn(ids: list, day: int) -> list:
    """Очередь дня для сборщика, который не хранит время своей попытки. day: порядковый номер дня.

    Начало сдвигается на 0,618 длины списка: если срока хватает только на часть клиентов, за соседние дни эта часть
    ложится на разные места списка, и до каждого доходит за считаные дни. Сдвиг на одного оставлял бы хвост без сбора
    на месяцы. Шаг взаимно прост с длиной, поэтому первым по разу бывает каждый."""
    if not ids:
        return []
    step = round(len(ids) * 0.618) or 1
    while math.gcd(step, len(ids)) != 1:
        step += 1
    start = day * step % len(ids)
    return ids[start:] + ids[:start]


def each_client(ids: list, stop_at: float, counts: Counter, collect, log, failed: str, no_key: str | None = None,
                yandex=None) -> None:
    """collect(client_id) по очереди; свои итоги collect складывает в counts сам.

    stop_at: после этого момента time.monotonic() новых клиентов не начинаем, остаток в not_collected. Сбой одного
    клиента не останавливает остальных (client_failed), недоступный ключ шифрования останавливает проход
    (key_unavailable).
    failed: строка журнала о сбое, в ней %(error)s и, если нужен, %(client)s; no_key: строка о недоступном ключе.
    yandex: пара (gateway, api); токены клиента в api забываются после каждого клиента."""
    for n, client_id in enumerate(ids):
        if time.monotonic() > stop_at:
            counts["not_collected"] = len(ids) - n
            break
        try:
            collect(client_id)
        except crypto.KeyUnavailable:
            counts["key_unavailable"] += 1
            if no_key:
                log.error(no_key)
            break
        except Exception as e:  # noqa: BLE001 - один клиент не останавливает остальных
            counts["client_failed"] += 1
            log.error(failed, {"client": client_id, "error": type(e).__name__})
        finally:
            if yandex is not None:
                getattr(yandex[1], "forget_tokens", lambda: None)()


def client_token(factory, client_id, provider: str, gateway, tokens: dict, budget, fresh: bool = False) -> str:
    """Ключ доступа клиента у сервиса. tokens: взятое за этот проход, {provider: (ключ, его шифртекст)}, у Google еще
    google_domain. fresh: сервис ключ не принял, обновить его, если его уже не сменил другой процесс."""
    if provider in tokens and not fresh:
        return tokens[provider][0]
    budget.check()  # обновление токена это тоже вызов наружу
    with factory() as db:
        conn = conns.get(db, client_id, provider=provider)
        if conn is None or conn.status != "active":
            raise y.OAuthError("подключение не активно")
        if provider == conns.GOOGLE:
            tokens["google_domain"] = conn.delegated_domain
        try:
            if fresh:
                rejected = tokens[provider][1]
                tokens[provider] = conns.refresh(db, conn, gateway, lambda c: c.access_token_enc == rejected)
            else:
                tokens[provider] = conns.access(db, conn, gateway)
        finally:
            db.rollback()
    return tokens[provider][0]
