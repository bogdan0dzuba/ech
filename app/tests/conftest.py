import os

import pytest
from sqlalchemy import text

TABLES = "consent, membership, user_session, oauth_nonce, app_user, client"


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("OAUTH_STATE_KEY", "k" * 40)
    monkeypatch.setenv("YANDEX_CLIENT_ID", "test-client-id")
    monkeypatch.setenv("YANDEX_CLIENT_SECRET", "test-secret-value")
    monkeypatch.setenv("ECHO_COOKIE_SECURE", "0")  # TestClient ходит по http
    monkeypatch.setenv("ECHO_SIGNUP", "open")  # по умолчанию в коде регистрация закрыта
    monkeypatch.delenv("ECHO_SIGNUP_ALLOWLIST", raising=False)
    monkeypatch.delenv("ECHO_CONSENT_VERSION", raising=False)


@pytest.fixture
def db(env):
    """Сессия отдельной тестовой базы. Очистка таблиц только при явном разрешении (CI): иначе тест пропускается."""
    if not os.getenv("DATABASE_URL") or os.getenv("ECHO_TESTS_ALLOW_TRUNCATE") != "1":
        pytest.skip("нужны DATABASE_URL тестовой базы и ECHO_TESTS_ALLOW_TRUNCATE=1")
    from echo_api.database import session_factory

    with session_factory()() as s:
        s.execute(text("TRUNCATE %s CASCADE" % TABLES))
        s.commit()
        yield s
        s.rollback()
        s.execute(text("TRUNCATE %s CASCADE" % TABLES))
        s.commit()
