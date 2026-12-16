import os

import pytest
from fastapi.testclient import TestClient
from helpers import FakeGateway
from sqlalchemy import text

from echo_api.gateway import get_gateway
from echo_api.main import app
from echo_api.publishing.restore_guard import IDENTITY_SQL

TABLES = (
    "audit_hit, audit_report, notify_tg_update, notify_message, notify_link_code, notify_chat, "
    "publisher_guard, "
    "email_challenge, admin_access, access_grant, platform_setting, platform_audit_log, platform_secret, "
    "wp_credential, repo_access, publication, article_variant, article, audit_log, deletion_request, brief_export, "
    "consent, membership, "
    "user_totp, user_session, oauth_nonce, connection, client_blog, indexnow_submission, "
    "strategy_topic_veto, strategy, strategy_topic_set, "
    "site_edit_event, site_edit, site_edit_setting, article_result, "
    "site, site_probe, site_plan, site_metric, wm_sync, site_baseline_item, site_baseline, brief, app_user, client"
)


GUARD_ROW = ("INSERT INTO publisher_guard (id, db_identity, hold_reason, alert_pending, release_note, updated_at) "
             "SELECT 1, %s, '', false, '', now()" % IDENTITY_SQL)


def pytest_configure(config):
    config.addinivalue_line("markers", "real_mfa: тест проверяет настоящую проверку кода TOTP админа (Issue #64)")


@pytest.fixture(autouse=True)
def mfa_passed(request, monkeypatch):
    """Тесты, написанные до Issue #64, проверяют роли, разделы и свежесть входа, а не второй фактор: для них код
    TOTP считается введенным. Сама проверка кода (и то, что каждый маршрут админки ее требует) проверяется в
    test_admin_totp.py с меткой real_mfa, где эта подмена не действует. Подменяется только функция в тестах:
    код приложения не знает о ней ничего."""
    if request.node.get_closest_marker("real_mfa"):
        return
    from echo_api import mfa

    monkeypatch.setattr(mfa, "check_session", lambda db, user, sess: None)
    monkeypatch.setattr(mfa, "session_ok", lambda db, user, sess: True)


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("OAUTH_STATE_KEY", "k" * 40)
    monkeypatch.setenv("YANDEX_CLIENT_ID", "test-client-id")
    monkeypatch.setenv("YANDEX_CLIENT_SECRET", "test-secret-value")
    monkeypatch.setenv("ECHO_COOKIE_SECURE", "0")  # TestClient ходит по http
    monkeypatch.setenv("ECHO_SIGNUP", "open")  # по умолчанию в коде регистрация закрыта
    monkeypatch.setenv("TOKEN_ENC_KEY", "A" * 43)  # 32 нулевых байта в base64url: только для тестов
    monkeypatch.setenv("ECHO_SITE_AUTO_PLAN", "off")  # автозапуск диагностики (Issue #439) включают только его тесты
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
        s.execute(text(GUARD_ROW))  # опознание базы как после миграции 0033: без строки публикатор держит запрет
        s.commit()
        yield s
        s.rollback()
        s.execute(text("TRUNCATE %s CASCADE" % TABLES))
        s.commit()


@pytest.fixture
def gw():
    g = FakeGateway()
    app.dependency_overrides[get_gateway] = lambda: g
    yield g
    app.dependency_overrides.clear()


@pytest.fixture
def web(db, gw):
    return TestClient(app, follow_redirects=False)


@pytest.fixture
def tg():
    """Поддельный Telegram для тестов бота уведомлений: настоящих запросов нет."""
    from notify_support import FakeTelegram

    return FakeTelegram()


@pytest.fixture
def bot(db, tg):
    """Бот уведомлений настроен (токен в базе зашифрован, webhook установлен поддельным Telegram)."""
    from notify_support import configure_bot

    return configure_bot(db, tg)
