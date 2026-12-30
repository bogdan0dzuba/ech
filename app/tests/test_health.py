import threading
import time

import pytest
from fastapi.testclient import TestClient

from echo_api import db_probe
from echo_api.db_probe import DbProbe
from echo_api.main import app


@pytest.fixture(autouse=True)
def fresh_probe(monkeypatch):
    """Ответ о базе хранится несколько секунд: у каждой проверки свой."""
    db_probe._engine.cache_clear()
    monkeypatch.setattr(db_probe, "probe", DbProbe())
    yield
    db_probe._engine.cache_clear()


def test_health_returns_release_version_and_live_database(monkeypatch):
    monkeypatch.setenv("ECHO_VERSION", "a" * 40)
    response = TestClient(app).get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": "a" * 40, "db": "ok"}


def test_health_has_development_default(monkeypatch):
    monkeypatch.delenv("ECHO_VERSION", raising=False)
    assert TestClient(app).get("/health").json()["version"] == "development"


def test_health_without_database_still_answers(monkeypatch):
    """Служба жива, база нет: код 200 и версия прежние (по ним судят откат и проверка снаружи), сбой назван отдельно."""
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://nobody:x@127.0.0.1:1/none")
    monkeypatch.setenv("ECHO_VERSION", "b" * 40)
    response = TestClient(app).get("/health")
    assert (response.status_code, response.json()) == (200, {"status": "ok", "version": "b" * 40, "db": "down"})


def test_answer_is_kept_then_asked_again(monkeypatch):
    asked = []
    probe = DbProbe(lambda: asked.append(1))
    assert [probe.state() for _ in range(20)] == ["ok"] * 20
    assert len(asked) == 1

    def broken():
        raise RuntimeError

    monkeypatch.setattr(db_probe, "KEEP", 0.0)
    probe._ask = broken
    assert probe.state() == "down"  # прежнее «ok» не держится дольше KEEP
    probe._ask = lambda: None
    assert probe.state() == "ok"


def test_silent_database_is_one_probe_and_bounded_wait(monkeypatch):
    """База приняла соединение и молчит: ответ не позже WAIT, сколько бы запросов ни пришло, проверка идет одна."""
    monkeypatch.setattr(db_probe, "WAIT", 0.3)
    monkeypatch.setattr(db_probe, "KEEP", 0.0)  # и без запаса по сроку новая проверка ждет конца прежней
    hang, asked, states = threading.Event(), [], []

    def silent():
        asked.append(1)
        hang.wait(10)

    probe = DbProbe(silent)
    began = time.monotonic()
    threads = [threading.Thread(target=lambda: states.append(probe.state())) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert states == ["down"] * 10
    assert time.monotonic() - began < 2
    began = time.monotonic()
    assert probe.state() == "down"
    assert time.monotonic() - began < 0.2  # срок этой проверки уже вышел: следующий запрос не ждет заново
    assert len(asked) == 1
    hang.set()
    probe._done.wait(5)
    assert probe.state() == "ok"  # база ответила: проверка не осталась висеть навсегда


def test_database_that_goes_silent_after_ok_is_down(monkeypatch):
    monkeypatch.setattr(db_probe, "WAIT", 0.2)
    monkeypatch.setattr(db_probe, "KEEP", 0.0)
    probe, hang = DbProbe(lambda: None), threading.Event()
    assert probe.state() == "ok"
    probe._ask = lambda: hang.wait(10)
    assert probe.state() == "down"  # прежнее «ok» не выдается за ответ зависшей базы
    hang.set()


def test_thread_that_did_not_start_is_not_forever(monkeypatch):
    monkeypatch.setattr(db_probe, "KEEP", 0.0)

    def refuse(self):
        raise RuntimeError("can't start new thread")

    probe = DbProbe(lambda: None)
    with monkeypatch.context() as patch:
        patch.setattr(threading.Thread, "start", refuse)
        assert probe.state() == "down"
    assert probe.state() == "ok"


def test_probe_has_its_own_short_connection():
    """Общий пул бывает занят работой: проверка идет мимо него и ждет соединения не дольше ответа."""
    engine = db_probe._engine()
    assert engine.pool.__class__.__name__ == "NullPool"
    with engine.connect() as conn:
        assert conn.connection.dbapi_connection.info.get_parameters()["connect_timeout"] == "2"
