"""Связь службы с базой для `/health` (Issue #2047).

Свое короткое соединение, а не общий пул: занятые запросами соединения не означают, что базы нет, а проверка не должна
ждать их очереди. `/health` спрашивают снаружи, поэтому ответ хранится KEEP секунд и проверка идет одна.
"""
import threading
import time
from functools import lru_cache

from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool

from echo_api.database import database_url

WAIT = 2.0  # секунд ждет запрос к /health; база молчит дольше: связи нет
KEEP = 5.0


@lru_cache(maxsize=1)
def _engine():
    return create_engine(database_url(), poolclass=NullPool, connect_args={"connect_timeout": int(WAIT)})


def _ask() -> None:
    with _engine().connect() as conn:
        conn.execute(text("SELECT 1"))


class DbProbe:
    def __init__(self, ask=_ask):
        self._ask = ask
        self._lock = threading.Lock()
        self._done: threading.Event | None = None  # проверка, которая идет или уже кончилась
        self._started = 0.0
        self._ended = 0.0
        self._state = "down"

    def _run(self, done: threading.Event) -> None:
        try:
            self._ask()
            state = "ok"
        except Exception:  # любая причина значит одно: служба с базой не работает; подробности дает сама работа с базой
            state = "down"
        self._state, self._ended = state, time.monotonic()
        done.set()

    def state(self) -> str:
        """«ok» или «down», не дольше WAIT."""
        with self._lock:
            now = time.monotonic()
            done = self._done
            if done is None or (done.is_set() and now - self._ended >= KEEP):
                done = self._done = threading.Event()
                self._started = now
                # daemon: зависшая проверка не держит остановку службы
                try:
                    threading.Thread(target=self._run, args=(done,), name="db-probe", daemon=True).start()
                except RuntimeError:  # нет ресурсов на поток: ответ «down», а не вечная проверка
                    self._state, self._ended = "down", now
                    done.set()
            left = self._started + WAIT - now
        return self._state if done.wait(max(0.0, left)) else "down"


probe = DbProbe()
