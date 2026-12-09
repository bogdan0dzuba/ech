"""Решение 53: владелец из кода (хэш OWNER_YANDEX_LOGIN_SHA256), когда на сервере нет ECHO_SUPERADMIN_YANDEX_LOGIN.

Инварианты: переменная сервера важнее строки в коде; super_admin выдается только при входе Яндекс ID, только
если роли ни у кого нет, ровно одна запись в platform_audit_log; регистрацию строка в коде не открывает.
"""
import re

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, errors, sign_in
from sqlalchemy import func, select

from echo_api import config
from echo_api import yandex_oauth as y
from echo_api.main import app
from echo_api.models import AppUser, PlatformAuditLog

H = {"Origin": ORIGIN}
OWNER = y.YandexUser("7001", "Owner.Test", "Владелец")  # тестовый логин: настоящий в репозитории не храним


@pytest.fixture(autouse=True)
def no_server_owner(monkeypatch):
    monkeypatch.delenv("ECHO_SUPERADMIN_YANDEX_LOGIN", raising=False)
    monkeypatch.setattr(config, "OWNER_YANDEX_LOGIN_SHA256", config.login_sha256("owner-test"))


def grants(db):
    return db.execute(
        select(PlatformAuditLog.action, PlatformAuditLog.actor_role, PlatformAuditLog.detail)
    ).all()


def role(db, login):
    db.expire_all()
    return db.scalar(select(AppUser.platform_role).where(AppUser.yandex_login == login))


def test_code_constant_is_sha256_hex():
    assert re.fullmatch(r"[0-9a-f]{64}", config.OWNER_YANDEX_LOGIN_SHA256)


def test_code_login_is_used_only_without_server_variable(monkeypatch):
    s = config.get_settings()
    expected = ("", config.login_sha256("owner.test"), "code")
    assert (s.owner_login, s.owner_login_sha256, s.owner_login_source) == expected
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "   ")  # пустое значение считается незаданным
    assert config.get_settings().owner_login_source == "code"
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "Ivan.Petrov")
    s = config.get_settings()
    assert (s.owner_login, s.owner_login_sha256, s.owner_login_source) == ("ivan-petrov", "", "env")
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "-")
    s = config.get_settings()
    assert (s.owner_login, s.owner_login_sha256, s.owner_login_source) == ("", "", "off")


def test_owner_off_disables_code_login(web, db, gw, monkeypatch):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "-")
    gw.info = OWNER
    sign_in(web)
    assert role(db, "Owner.Test") == "client" and grants(db) == []
    assert web.get("/api/me").json()["client"]["slug"] != "echo-ai"


def test_owner_logged_in_before_gets_super_admin_on_next_login(web, db, gw, monkeypatch):
    """Как на проде: владелец уже входил обычным клиентом, логина владельца не было; после выката входит снова."""
    monkeypatch.setattr(config, "OWNER_YANDEX_LOGIN_SHA256", "")  # старый релиз: владельца не знает
    gw.info = OWNER
    sign_in(web)
    assert role(db, "Owner.Test") == "client" and grants(db) == []
    web.post("/auth/logout", headers=H)

    monkeypatch.setattr(config, "OWNER_YANDEX_LOGIN_SHA256", config.login_sha256("owner-test"))  # новый релиз
    sign_in(web)
    assert web.get("/api/me").json()["platform_role"] == "super_admin"
    assert grants(db) == [("role.grant_super_admin", "system",
                           {"reason": "owner_login", "source": "code", "previous": "client"})]

    web.post("/auth/logout", headers=H)
    sign_in(web)  # повторный вход: роль та же, журнал не растет
    assert role(db, "Owner.Test") == "super_admin"
    assert db.scalar(select(func.count()).select_from(PlatformAuditLog)) == 1


def test_server_variable_overrides_code_login(web, db, gw, monkeypatch):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "somebody-else")
    gw.info = OWNER
    sign_in(web)
    assert role(db, "Owner.Test") == "client" and grants(db) == []


def test_env_grant_is_audited_with_env_source(web, db, gw, monkeypatch):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)  # FakeGateway по умолчанию входит как ivan
    assert grants(db) == [("role.grant_super_admin", "system",
                           {"reason": "owner_login", "source": "env", "previous": "client"})]


def test_code_login_does_not_take_existing_super_admin(web, db, gw, monkeypatch):
    """Роль уже у другого человека: строка в коде ее не забирает и вторую не выдает."""
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    assert role(db, "ivan") == "super_admin"
    monkeypatch.delenv("ECHO_SUPERADMIN_YANDEX_LOGIN")

    gw.info = OWNER
    other = TestClient(app, follow_redirects=False)
    sign_in(other)
    assert role(db, "Owner.Test") == "client" and role(db, "ivan") == "super_admin"
    assert len(grants(db)) == 1


def test_other_users_stay_clients_without_server_variable(web, db, gw):
    sign_in(web)  # ivan
    assert role(db, "ivan") == "client" and grants(db) == []
    assert web.get("/api/me").json()["client"]["slug"] != "echo-ai"


def test_code_login_does_not_open_signup(web, db, gw, monkeypatch):
    monkeypatch.setenv("ECHO_SIGNUP", "allowlist")
    monkeypatch.setenv("ECHO_SIGNUP_ALLOWLIST", "ivan")
    gw.info = OWNER
    r = sign_in(web)
    assert errors(r) == ["signup_closed"]
    assert db.scalar(select(func.count()).select_from(AppUser)) == 0 and grants(db) == []


def test_lookalike_login_is_not_owner(web, db, gw):
    gw.info = y.YandexUser("7002", "owner.test2", "Не владелец")
    sign_in(web)
    assert role(db, "owner.test2") == "client" and grants(db) == []


def test_code_login_matches_dash_and_case_variants(web, db, gw):
    gw.info = y.YandexUser("7003", "OWNER-test", "Владелец")
    sign_in(web)
    assert role(db, "OWNER-test") == "super_admin"


def test_audit_records_real_previous_role(web, db, gw, monkeypatch):
    from sqlalchemy import text

    monkeypatch.setattr(config, "OWNER_YANDEX_LOGIN_SHA256", "")
    gw.info = OWNER
    sign_in(web)
    db.execute(text("UPDATE app_user SET platform_role = 'admin'"))
    db.commit()
    monkeypatch.setattr(config, "OWNER_YANDEX_LOGIN_SHA256", config.login_sha256("owner.test"))
    web.post("/auth/logout", headers=H)
    sign_in(web)
    assert role(db, "Owner.Test") == "super_admin"
    assert grants(db)[0][2]["previous"] == "admin"
