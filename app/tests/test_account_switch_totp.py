"""Смена аккаунта и второй фактор (решения 82, 93, 954): код TOTP остается свойством сессии, смена его не переносит.
Тест приемки «сломай» PR 954."""
import pytest
from fastapi.testclient import TestClient
from test_account_switch import H, box, email_login, other_key, yandex_login  # noqa: F401
from test_admin_totp import enroll, frozen_totp_clock, owner  # noqa: F401

from echo_api.main import app

pytestmark = pytest.mark.real_mfa


def test_switch_to_admin_keeps_own_totp_state(owner, gw, box, db):  # noqa: F811 - фикстуры из импорта
    enroll(owner)  # суперадмин подключил приложение и ввел код в этой сессии
    email_login(owner, box, "client@mail.ru")
    assert owner.post("/auth/switch", json={"key": other_key(owner)}, headers=H).status_code == 200
    assert owner.get("/api/admin/ai-keys").status_code == 200  # код этой сессии уже введен
    other = TestClient(app, follow_redirects=False)  # другой браузер: новая сессия суперадмина без кода
    yandex_login(other, gw, "1001", "ivan", "Иван", "code-7")
    email_login(other, box, "second@mail.ru")
    assert other.post("/auth/switch", json={"key": other_key(other)}, headers=H).status_code == 200
    r = other.get("/api/admin/ai-keys")
    assert (r.status_code, r.json().get("error")) == (403, "totp_required")
