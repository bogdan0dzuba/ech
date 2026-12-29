"""Общий проход сборщиков чисел по клиентам (Issue #1352): замок запуска, цикл по клиентам, ключ доступа клиента.

Новый сборщик берет их отсюда, а не заводит свою копию. Предел времени одного клиента: collect_budget.
"""
import time
from collections import Counter
from contextlib import contextmanager
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from echo_api import connections as conns
from echo_api import crypto, database
from echo_api import yandex_oauth as y
from echo_api.account_limit import SPENT, AccountLimits

DB_WAIT = 15 * 60  # секунд ждем базу посреди прохода: перезапуск идет секунды, обновление минуты
DB_POLL = 5
LIMIT_POLL = 30  # секунд сна за раз на паузе аккаунта: паузу может сдвинуть соседняя полоса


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
                try:
                    lock.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": key})
                    lock.commit()
                except DBAPIError:  # база перезапускалась: замок снят вместе с соединением, собранное не пропадает
                    lock.invalidate()


def day_turn(ids: list, day: int) -> list:
    """Очередь дня для сборщика, который не хранит время своей попытки. day: порядковый номер дня.

    Начало каждый день сдвигается на золотую долю длины списка: если срока хватает только на часть клиентов, за
    соседние дни эта часть ложится на разные места списка, и до каждого доходит за считаные дни. Сдвиг на одного
    оставлял бы хвост без сбора на недели."""
    start = int(day * 0.6180339887498949 % 1 * len(ids))
    return ids[start:] + ids[:start]


def wait_db(factory, stop_at: float) -> bool:
    """Дождаться базы. Истина: пришлось ждать. Не вернулась за DB_WAIT или до stop_at: ошибка базы, проход кончается,
    а нетронутые клиенты остаются первыми на завтра."""
    give_up, waited = min(stop_at, time.monotonic() + DB_WAIT), False
    while True:
        try:
            with factory.kw["bind"].connect() as conn:
                conn.execute(text("SELECT 1"))
            return waited
        except DBAPIError:
            if time.monotonic() + DB_POLL > give_up:
                raise
            waited = True
            time.sleep(DB_POLL)


def each_client(ids: list, stop_at: float, counts: Counter, collect, log, failed: str, no_key: str | None = None,
                yandex=None, *, factory=None, only_metrika: bool = False) -> None:
    """collect(client_id) по очереди; свои итоги collect складывает в counts сам.

    stop_at: после этого момента time.monotonic() новых клиентов не начинаем, остаток в not_collected. Сбой одного
    клиента не останавливает остальных (client_failed), недоступный ключ шифрования останавливает проход
    (key_unavailable).
    failed: строка журнала о сбое, в ней %(error)s и, если нужен, %(client)s; no_key: строка о недоступном ключе.
    yandex: пара (gateway, api); токены клиента в api забываются после каждого клиента.

    factory: проход переживает перезапуск базы. Перед каждым клиентом база проверяется (wait_db), а клиент, на котором
    она пропала, берется еще раз.

    Предел Метрики на аккаунт (api это account_limit.AccountApi, Issue #1777). Клиенты аккаунта на паузе ждут, очередь
    идет дальше по остальным; получивший отказ берется еще раз после паузы. Когда ждать нечего (аккаунт исчерпан или
    пауза дольше срока), only_metrika=True оставляет клиентов нетронутыми на завтра, иначе collect идет без запросов к
    Метрике: остальные источники клиента от нее не зависят. В итоге account_limit (сколько клиентов без чисел Метрики
    из-за предела) и account_wait_seconds. Повтор у клиента один на проход, исходы первой попытки он заменяет."""
    api: Any = yandex[1] if yandex is not None else None
    limits: AccountLimits | None = getattr(api, "limits", None)
    left = list(ids)
    first_try: dict[Any, Counter] = {}  # клиент -> исходы первой попытки, он взят повторно

    def hopeless(wait: float) -> bool:
        return wait == SPENT or time.monotonic() + wait > stop_at

    def turn() -> tuple[int | None, float]:
        """(место следующего клиента, 0) или (None, сколько ждать ближайшую паузу)."""
        if limits is None:
            return 0, 0.0
        waits = []
        for place, client_id in enumerate(left):
            wait = limits.left(client_id)
            if not wait or (not only_metrika and hopeless(wait)):
                return place, 0.0
            waits.append(wait)
        return None, min(waits)

    while left:
        if time.monotonic() > stop_at:
            counts["not_collected"] += len(left)
            break
        if factory is not None:
            wait_db(factory, stop_at)
        place, wait = turn()
        if place is None:
            if limits is not None and hopeless(wait):  # до срока никого не дождаться
                spent = sum(limits.left(c) == SPENT for c in left)
                counts.update({k: n for k, n in (("account_limit", spent), ("not_collected", len(left) - spent)) if n})
                break
            nap = min(wait, LIMIT_POLL)
            counts["account_wait_seconds"] += round(nap)
            time.sleep(nap)
            continue
        client_id = left.pop(place)
        repeated = client_id in first_try
        if repeated:
            counts -= first_try[client_id]
        before = counts.copy()
        database.lost_connection()  # потеря до этого клиента к нему не относится
        if limits is not None:
            api.begin(client_id)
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
            if api is not None:
                getattr(api, "forget_tokens", lambda: None)()
        again = factory is not None and database.lost_connection()
        if limits is not None and api.limited:
            again = again or not hopeless(limits.left(client_id))
            if repeated or not again:
                counts["account_limit"] += 1
        if again and not repeated:
            first_try[client_id] = counts - before
            left.insert(0, client_id)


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
