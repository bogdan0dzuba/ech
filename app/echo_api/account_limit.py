"""Предел запросов Метрики на аккаунт в суточном запуске (Issue #1777).

Метрика считает запросы на пользователя: отчетов 200 за 5 минут, всех запросов 5000 в сутки
(docs/research/integrations-registry-2026-12.md). Агентство подключает много клиентов одним аккаунтом Яндекса, поэтому
отказ 429 одному клиенту это отказ всем клиентам того же аккаунта. AccountLimits помнит паузы аккаунтов: один объект на
запуск, общий для всех полос. AccountApi это YandexApi сборщика: на паузе он отвечает rate_limited сам, без запроса.
Очередь клиентов по этим паузам ведет collect_run.each_client.

Какой из двух пределов кончился, ответ Метрики надежно не говорит (формат на живом аккаунте не проверен), поэтому
решает время: пауза, повтор, и если отчетов нет все GIVE_UP секунд подряд, аккаунт исчерпан до конца запуска."""
import threading
import time

from sqlalchemy import select

from echo_api import connections as conns
from echo_api.models import Connection
from echo_api.yandex_api import METRIKA_STAT, ApiError, YandexApi

PAUSE = 5 * 60  # секунд паузы, если Метрика не назвала срок: окно предела отчетов
MIN_PAUSE = 60  # и не меньше, даже если назвала
GIVE_UP = 30 * 60  # столько подряд без единого отчета (или такой срок назвала Метрика): до конца запуска не ходим
SPENT = float("inf")


class AccountLimits:
    """Паузы аккаунтов. accounts: {client_id: номер аккаунта Яндекса}; клиент без номера сам себе аккаунт."""

    def __init__(self, accounts: dict | None = None):
        self._accounts, self._lock = accounts or {}, threading.Lock()
        self._until: dict = {}  # аккаунт -> момент time.monotonic(), раньше которого в Метрику не ходим
        self._since: dict = {}  # аккаунт -> первый отказ после последнего удачного отчета

    @classmethod
    def load(cls, factory) -> "AccountLimits":
        with factory() as db:
            rows = db.execute(select(Connection.client_id, Connection.provider_uid).where(
                Connection.provider == conns.PROVIDER, Connection.status == "active")).all()
        return cls(dict(rows))

    def _of(self, client_id):
        return self._accounts.get(client_id) or client_id

    def left(self, client_id) -> float:
        """Секунд до конца паузы аккаунта клиента: 0 можно спрашивать, SPENT до конца запуска нельзя."""
        with self._lock:
            return max(0.0, self._until.get(self._of(client_id), 0.0) - time.monotonic())

    def refused(self, client_id, retry_after: float | None) -> None:
        """Метрика ответила 429."""
        account, at = self._of(client_id), time.monotonic()
        wait = PAUSE if retry_after is None else max(MIN_PAUSE, retry_after)
        with self._lock:
            since = self._since.setdefault(account, at)
            until = SPENT if wait > GIVE_UP or at - since >= GIVE_UP else at + wait
            self._until[account] = max(until, self._until.get(account, 0.0))

    def answered(self, client_id) -> None:
        """Метрика отдала отчет. Ответ на запрос, начатый до паузы, ее не снимает."""
        account, at = self._of(client_id), time.monotonic()
        with self._lock:
            if self._until.get(account, 0.0) <= at:
                self._since.pop(account, None)

    def spent(self) -> tuple[int, int]:
        """(сколько аккаунтов исчерпано, сколько клиентов на них)."""
        with self._lock:
            gone = {account for account, until in self._until.items() if until == SPENT}
        known = [account for account in self._accounts.values() if account in gone]
        return len(gone), len(known) + len(gone - set(known))


class AccountApi(YandexApi):
    """YandexApi одного сборщика. begin(client_id) перед каждым клиентом; limited: клиент получил отказ по пределу.
    keep(): клиент будет взят еще раз, и полученные ответы Метрики повтор получит отсюда. Так повтор тратит предел
    только на недостающее, а новый отказ не портит то, что уже записано."""

    def __init__(self, limits: AccountLimits, **kwargs):
        super().__init__(**kwargs)
        self.limits, self.client_id, self.limited = limits, None, False
        self._got: dict = {}  # адрес -> ответ, у нынешнего клиента
        self._kept: dict = {}  # клиент -> его ответы до повтора

    def begin(self, client_id) -> None:
        self.client_id, self.limited, self._got = client_id, False, self._kept.pop(client_id, {})

    def keep(self) -> None:
        self._kept[self.client_id] = self._got

    def _write_call(self, method, url, token, body=None):
        """После записи прежний ответ о счетчике или его целях уже неверен: следующее чтение пойдет в Метрику."""
        try:
            return super()._write_call(method, url, token, body)
        finally:
            if method != "GET":
                self._got = {u: data for u, data in self._got.items() if not u.startswith(url)}

    def _metrika_read(self, token, url):
        if url in self._got:
            return self._got[url]
        left = self.limits.left(self.client_id)
        if left:
            self.limited = True
            raise ApiError("rate_limited", None if left == SPENT else max(1, int(left)))
        try:
            data = super()._metrika_read(token, url)
        except ApiError as e:
            if e.code == "rate_limited":
                self.limited = True
                self.limits.refused(self.client_id, e.retry_after)
            raise
        if url.startswith(METRIKA_STAT):  # у счетчика и целей свой предел: их ответ не значит, что отчеты снова идут
            self.limits.answered(self.client_id)
        self._got[url] = data
        return data
