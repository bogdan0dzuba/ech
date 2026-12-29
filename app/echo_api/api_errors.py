"""Необработанные ошибки API (ответ 500, обрыв запроса базой 503): счетчик и оповещение команде (Issue #628, A11-06).

Первая ошибка сообщается сразу, дальше не чаще раза в WINDOW с числом накопленных. В сообщении только метод, шаблон
маршрута и тип исключения: без адреса запроса, параметров и текста ошибки (там бывают данные людей и токены).
"""
import threading
import time
from typing import Optional

from echo_api import alerts, tg_format

WINDOW = 15 * 60


class ErrorMeter:
    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self.total = 0
        self._unsent = 0
        self._sent_at: Optional[float] = None

    def note(self, method: str, route: str, kind: str) -> None:
        with self._lock:
            self.total += 1
            self._unsent += 1
            moment = self._clock()
            if self._sent_at is not None and moment - self._sent_at < WINDOW:
                return
            count, total, self._unsent, self._sent_at = self._unsent, self.total, 0, moment
        plain = ("Echo AI: внутренняя ошибка API %s на %s %s. Ошибок с прошлого сообщения: %d, с запуска: %d. "
                 "Подробности в журнале echo-api." % (kind, method, route, count, total))
        rows = [["Ошибка", kind], ["Где", "%s %s" % (method, route)], ["С прошлого сообщения", count],
                ["С запуска", total]]
        alerts.send_async(tg_format.card(plain, "Ошибка API", rows))
