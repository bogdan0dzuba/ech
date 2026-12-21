"""TOTP для входа админов (Issue #64, docs/ADMIN.md, правило 5): подключение, код в каждой сессии, повторный ввод для
опасных действий, коды восстановления, блокировка перебора, сброс суперадмином, шифрование секрета.

Здесь подмена из conftest (mfa_passed) не действует: метка real_mfa."""
import uuid

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from sqlalchemy import select, text
from test_admin_ai_keys import _admin_routes, _call, client_user, staff_user

from echo_api import mfa, totp
from echo_api import yandex_oauth as y
from echo_api.main import app
from echo_api.models import PlatformAuditLog, UserSession, UserTotp
from echo_api.source_limit import sessions as known_sessions

pytestmark = pytest.mark.real_mfa
H = {"Origin": ORIGIN}


# ---- вычисление кодов: тестовые векторы RFC 6238 (SHA-1) ---------------------------------------------------------

RFC_SECRET = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"  # base32 от b"12345678901234567890"


@pytest.mark.parametrize("ts, code", [(59, "287082"), (1111111109, "081804"), (1111111111, "050471"),
                                      (1234567890, "005924"), (2000000000, "279037"), (20000000000, "353130")])
def test_rfc6238_vectors(ts, code):
    assert totp.code_at(RFC_SECRET, totp.step_at(ts)) == code


def test_match_window_and_replay():
    ts = 1234567890
    step = totp.step_at(ts)
    assert totp.match(RFC_SECRET, "005924", ts, None) == step
    assert totp.match(RFC_SECRET, "005924", ts + 30, None) == step  # соседний шаг: часы телефона отстают
    assert totp.match(RFC_SECRET, "005924", ts + 61, None) is None  # через два шага уже нет
    assert totp.match(RFC_SECRET, "005924", ts, step) is None  # тот же шаг второй раз не принимается
    assert totp.match(RFC_SECRET, "00592", ts, None) is None
    assert totp.match(RFC_SECRET, "abcdef", ts, None) is None


def test_secret_and_recovery_shape():
    s = totp.new_secret()
    assert len(s) == 32 and "=" not in s and s != totp.new_secret()
    codes = totp.new_recovery_codes()
    assert len(codes) == 10 == len(set(codes)) and all(totp.is_recovery_code(c) for c in codes)
    assert totp.normalize(totp.show_recovery(codes[0]).upper()) == codes[0]
    uri = totp.otpauth_uri(s, "админка")
    assert uri.startswith("otpauth://totp/Echo%20AI%3A") and "secret=" + s in uri and "period=30" in uri
    assert totp.qr_svg(uri).startswith("<svg ") and "<script" not in totp.qr_svg(uri)


# ---- помощники ---------------------------------------------------------------------------------------------------

def code_now(secret, shift=0):
    return totp.code_at(secret, totp.step_at(mfa._clock()) + shift)


def enroll(c):
    r = c.post("/api/account/totp/setup", headers=H)
    assert r.status_code == 200, r.text
    secret = r.json()["secret"]
    r = c.post("/api/account/totp/confirm", json={"code": code_now(secret)}, headers=H)
    assert r.status_code == 200, r.text
    return secret, r.json()["recovery_codes"]


def later(monkeypatch, seconds):
    """Сдвинуть часы сверки кода вперед: следующий шаг дает новый код (прежний шаг уже использован)."""
    base = mfa._clock
    monkeypatch.setattr(mfa, "_clock", lambda: base() + seconds)


def age(db, minutes, field="created_at", user_id=None):
    q = "UPDATE user_session SET %s = now() - make_interval(mins => :m)" % field
    if user_id:
        q += " WHERE user_id = :u"
    db.execute(text(q), {"m": minutes, "u": user_id})
    if field == "mfa_at":  # приложение подключено раньше ввода кода, иначе отметка кода считалась бы устаревшей
        db.execute(text("UPDATE user_totp SET confirmed_at = now() - make_interval(mins => :m + 60)"), {"m": minutes})
    db.commit()


def actions(db):
    return [a for (a,) in db.execute(select(PlatformAuditLog.action).order_by(PlatformAuditLog.created_at))]


FROZEN_CLOCK = 1_800_000_015.0  # середина шага TOTP (кратно 30, плюс 15 с): граница шага не пересекается


@pytest.fixture(autouse=True)
def frozen_totp_clock(monkeypatch):
    """Часы сверки кода стоят на месте: иначе тест, шедший через границу 30-секундного шага, давал 200 вместо 400."""
    monkeypatch.setattr(mfa, "_clock", lambda: FROZEN_CLOCK)


@pytest.fixture
def owner(web, gw, monkeypatch):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    return web


def new_session(gw, uid="1001", login="ivan", name="Иван"):
    gw.info = y.YandexUser(uid, login, name)
    c = TestClient(app, follow_redirects=False)
    sign_in(c)
    return c


# ---- админка закрыта без второго фактора ----------------------------------------------------------------------------

def test_every_admin_route_needs_totp(owner, db, gw):
    """Каждый маршрут /api/admin/*: без подключенного приложения второй фактор не спрашивается (решение 93), с
    приложением, но без кода в этой сессии 403 totp_required, у super_admin и у обычного admin. Клиент admin_only."""
    staff = staff_user(gw, db)
    other = client_user(gw)
    routes = _admin_routes()
    assert routes
    for c in (owner, staff):
        for route in routes:
            r = _call(c, route)
            assert "totp_" not in r.text, route  # ответ самого маршрута (200, 404, 409, 422 и т. п.), не гейт кода
    enroll(staff)
    staff_second = new_session(gw, "3003", "olga", "Ольга")
    for route in routes:
        r = _call(staff_second, route)
        assert (r.status_code, r.json()) == (403, {"error": "totp_required"}), route
    secret, _ = enroll(owner)
    second = new_session(gw)  # тот же владелец, новая сессия: кода в ней нет
    for route in routes:
        r = _call(second, route)
        assert (r.status_code, r.json()) == (403, {"error": "totp_required"}), route
        r = _call(other, route)
        assert (r.status_code, r.json()) == (403, {"error": "admin_only"}), route
    assert owner.get("/api/admin/ai-keys").status_code == 200  # в сессии подключения код уже введен


def test_me_reports_mfa_state(owner, gw):
    assert owner.get("/api/me").json()["admin_mfa"] == "off"
    enroll(owner)
    assert owner.get("/api/me").json()["admin_mfa"] == "ok"
    second = new_session(gw)
    assert second.get("/api/me").json()["admin_mfa"] == "verify"
    assert client_user(gw).get("/api/me").json()["admin_mfa"] is None
    # до ввода кода список проектов (названия и адреса сайтов) не отдается, после кода отдается (Issue #436)
    assert second.get("/api/me").json()["projects"] == []
    assert len(owner.get("/api/me").json()["projects"]) == 1


def test_client_and_anonymous_cannot_use_totp(web, gw, db):
    anon = TestClient(app, follow_redirects=False)
    assert anon.post("/api/account/totp/setup", headers=H).status_code == 401
    assert anon.get("/api/account/totp").status_code == 401
    other = client_user(gw)
    for path in ("/api/account/totp/setup", "/api/account/totp/verify", "/api/account/totp/confirm",
                 "/api/account/totp/recovery", "/api/account/totp/disable"):
        r = other.post(path, json={"code": "123456"}, headers=H)
        assert (r.status_code, r.json()) == (403, {"error": "admin_only"}), path
    assert db.scalar(select(UserTotp.user_id)) is None


def test_totp_routes_require_origin(owner):
    assert owner.post("/api/account/totp/setup").json() == {"error": "forbidden_origin"}
    assert owner.post("/api/account/totp/disable", json={"code": "123456"}).json() == {"error": "forbidden_origin"}


# ---- подключение ----------------------------------------------------------------------------------------------

def test_enroll_flow_and_secret_is_encrypted(owner, db):
    r = owner.post("/api/account/totp/setup", headers=H)
    body = r.json()
    secret = body["secret"]
    assert set(body) == {"secret", "otpauth_uri", "qr_svg", "expires_in"} and secret in body["otpauth_uri"]
    assert "ivan" not in body["otpauth_uri"]  # в метке приложения нет логина
    assert owner.get("/api/me").json()["admin_mfa"] == "off"  # до подтверждения ничего не включено
    r = owner.post("/api/account/totp/confirm", json={"code": "000000" if code_now(secret) != "000000" else "111111"},
                   headers=H)
    assert (r.status_code, r.json()) == (400, {"error": "bad_code", "attempts_left": 4})
    r = owner.post("/api/account/totp/confirm", json={"code": code_now(secret)[:3] + " " + code_now(secret)[3:]},
                   headers=H)
    assert r.status_code == 200, r.text
    codes = r.json()["recovery_codes"]
    assert len(codes) == 10
    row = db.scalar(select(UserTotp))
    db.refresh(row)
    assert row.confirmed_at is not None and row.pending_enc is None and row.failed_count == 0
    dump = " ".join(str(v) for v in db.execute(text("SELECT * FROM user_totp")).one())
    assert secret.encode() not in row.secret_enc and secret not in dump
    for c in codes:
        assert totp.normalize(c) not in dump
    assert "admin.totp_enroll" in actions(db)
    st = owner.get("/api/account/totp").json()
    assert st["enrolled"] and st["session_verified"] and st["recovery_left"] == 10 and st["fresh_until"]
    assert set(st) == {"enrolled", "session_verified", "fresh_until", "setup_allowed", "confirmed_at",
                       "recovery_left", "locked_until", "blocked"}


def test_first_setup_only_right_after_login(owner, db):
    """Украденная старая сессия не подключит свое приложение раньше владельца."""
    age(db, 11)
    r = owner.post("/api/account/totp/setup", headers=H)
    assert (r.status_code, r.json()) == (403, {"error": "reauth_required"})
    assert owner.get("/api/account/totp").json()["setup_allowed"] is False


def test_confirm_rechecks_login_window(owner, db):
    secret = owner.post("/api/account/totp/setup", headers=H).json()["secret"]
    age(db, 11)
    r = owner.post("/api/account/totp/confirm", json={"code": code_now(secret)}, headers=H)
    assert (r.status_code, r.json()) == (403, {"error": "reauth_required"})


def test_pending_setup_expires(owner, db):
    secret = owner.post("/api/account/totp/setup", headers=H).json()["secret"]
    db.execute(text("UPDATE user_totp SET pending_at = now() - interval '16 minutes'"))
    db.commit()
    r = owner.post("/api/account/totp/confirm", json={"code": code_now(secret)}, headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "setup_expired"})
    r = owner.post("/api/account/totp/confirm", json={"code": code_now(secret)}, headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "no_pending_setup"})


def test_without_token_key_answers_503(owner, monkeypatch):
    monkeypatch.delenv("TOKEN_ENC_KEY")
    r = owner.post("/api/account/totp/setup", headers=H)
    assert (r.status_code, r.json()) == (503, {"error": "totp_unavailable"})


# ---- код в каждой сессии, повтор, блокировка -----------------------------------------------------------------------

def test_new_session_needs_code_and_code_is_single_use(owner, gw, db, monkeypatch):
    secret, _ = enroll(owner)
    second = new_session(gw)
    used = code_now(secret)
    r = second.post("/api/account/totp/verify", json={"code": used}, headers=H)  # шаг уже принят при подключении
    assert r.status_code == 400 and r.json()["error"] == "bad_code"
    later(monkeypatch, 30)
    r = second.post("/api/account/totp/verify", json={"code": code_now(secret)}, headers=H)
    assert r.status_code == 200 and r.json()["method"] == "totp" and r.json()["fresh_until"]
    assert second.get("/api/admin/ai-keys").status_code == 200
    third = new_session(gw)
    r = third.post("/api/account/totp/verify", json={"code": code_now(secret)}, headers=H)  # тот же код снова
    assert r.json()["error"] == "bad_code"


def test_lockout_after_five_bad_codes(owner, gw, db, monkeypatch):
    secret, _ = enroll(owner)
    later(monkeypatch, 30)
    good = code_now(secret)
    bad = "000000" if good != "000000" else "111111"
    second = new_session(gw)
    for left in (4, 3, 2, 1):
        r = second.post("/api/account/totp/verify", json={"code": bad}, headers=H)
        assert r.json() == {"error": "bad_code", "attempts_left": left}
    r = second.post("/api/account/totp/verify", json={"code": bad}, headers=H)
    assert r.status_code == 429 and r.json()["error"] == "locked" and int(r.headers["Retry-After"]) > 800
    r = second.post("/api/account/totp/verify", json={"code": good}, headers=H)  # верный код тоже не принимается
    assert r.status_code == 429
    assert "admin.mfa_locked" in actions(db)
    assert second.get("/api/admin/ai-keys").json() == {"error": "totp_required"}
    db.execute(text("UPDATE user_totp SET locked_until = now() - interval '1 second'"))
    db.commit()
    assert second.post("/api/account/totp/verify", json={"code": good}, headers=H).status_code == 200
    assert db.scalar(select(UserTotp.failed_count)) == 0  # верный код обнуляет счетчик


def unlock(db):
    db.execute(text("UPDATE user_totp SET locked_until = now() - interval '1 second'"))
    db.commit()


def test_lock_grows_and_hard_block_needs_reset(owner, gw, db, monkeypatch):
    """Приемка PR 325: блокировка не обнуляет счетчик. 5 ошибок: 15 минут, 10: час, 15: 4 часа, 20: ввод закрыт до
    сброса, верный код и коды восстановления тоже не проходят. Сброс суперадмина только командой на сервере."""
    secret, codes = enroll(owner)
    later(monkeypatch, 30)
    good = code_now(secret)
    bad = "000000" if good != "000000" else "111111"
    attacker = new_session(gw)
    sent = []
    from echo_api import alerts
    monkeypatch.setattr(alerts, "send", lambda text: sent.append(text) or True)
    for expected in (15 * 60, 60 * 60, 4 * 60 * 60):
        for _ in range(4):
            assert attacker.post("/api/account/totp/verify", json={"code": bad}, headers=H).status_code == 400
        r = attacker.post("/api/account/totp/verify", json={"code": bad}, headers=H)
        assert r.status_code == 429 and r.json()["retry_after"] == expected
        unlock(db)
    for _ in range(4):
        attacker.post("/api/account/totp/verify", json={"code": bad}, headers=H)
    r = attacker.post("/api/account/totp/verify", json={"code": bad}, headers=H)
    assert (r.status_code, r.json()) == (423, {"error": "blocked"})
    assert db.scalar(select(UserTotp.failed_count)) == 20
    for code in (good, codes[0]):
        assert attacker.post("/api/account/totp/verify", json={"code": code}, headers=H).json() == {"error": "blocked"}
    assert owner.post("/api/account/totp/setup", headers=H).json()["error"] in ("blocked", "reauth_required")
    assert owner.get("/api/account/totp").json()["blocked"] is True
    assert "admin.mfa_blocked" in actions(db)
    assert len(sent) == 4 and all("Echo AI, безопасность" in t and "ivan" not in t for t in sent)
    from echo_api import totp_admin
    assert totp_admin.reset_super(db) == 0
    fresh = new_session(gw)
    assert fresh.get("/api/me").json()["admin_mfa"] == "off"


def test_enroll_alerts_owner(owner, monkeypatch):
    from echo_api import alerts
    sent = []
    monkeypatch.setattr(alerts, "send", lambda text: sent.append(text) or True)
    enroll(owner)
    assert sent == ["Echo AI, безопасность: подключено приложение для кодов (роль super_admin)"]


def test_own_cabinet_of_admin_needs_code(owner, gw):
    """Свой кабинет админа (у super_admin клиент «Echo AI») с подключенным приложением без кода закрыт, /api/me
    отвечает (решение 82). Без приложения кабинет открыт (решение 93)."""
    assert owner.get("/api/brief").status_code != 403
    assert owner.get("/api/me").status_code == 200
    secret, _ = enroll(owner)
    assert owner.get("/api/brief").status_code != 403
    second = new_session(gw)
    assert second.get("/api/brief").json() == {"error": "totp_required"}
    assert second.get("/api/me").json()["admin_mfa"] == "verify"
    assert client_user(gw).get("/api/brief").status_code != 403  # клиента это не касается


def test_statement_upload_needs_fresh_code(owner, db):
    enroll(owner)
    age(db, 11, "mfa_at")
    r = owner.post("/api/admin/finance/imports?account_id=%s" % uuid.uuid4(), content=b"x", headers=H)
    assert (r.status_code, r.json()) == (403, {"error": "reauth_required"})
    r = owner.post("/api/admin/finance/imports/%s/confirm" % uuid.uuid4(), headers=H)
    assert (r.status_code, r.json()) == (403, {"error": "reauth_required"})


def test_recovery_code_works_once(owner, gw, db):
    _, codes = enroll(owner)
    second = new_session(gw)
    r = second.post("/api/account/totp/verify", json={"code": codes[0].upper()}, headers=H)
    assert r.status_code == 200 and r.json()["method"] == "recovery" and r.json()["recovery_left"] == 9
    third = new_session(gw)
    r = third.post("/api/account/totp/verify", json={"code": codes[0]}, headers=H)
    assert r.json()["error"] == "bad_code"
    assert "admin.mfa_recovery_used" in actions(db)


def test_regenerate_recovery_needs_fresh_code(owner, db):
    _, old = enroll(owner)
    r = owner.post("/api/account/totp/recovery", headers=H)
    assert r.status_code == 200
    new = r.json()["recovery_codes"]
    assert len(new) == 10 and not set(new) & set(old)
    age(db, 11, "mfa_at")
    r = owner.post("/api/account/totp/recovery", headers=H)
    assert (r.status_code, r.json()) == (403, {"error": "reauth_required"})


# ---- повторный ввод для опасных действий ----------------------------------------------------------------------------

def test_dangerous_actions_need_code_within_ten_minutes(owner, db, monkeypatch):
    """Свежесть считается от ввода кода, а не от входа: свежий вход без кода не дает окна, а повторный ввод
    кода через час его открывает."""
    secret, _ = enroll(owner)
    assert owner.put("/api/admin/signup", json={"mode": "allowlist"}, headers=H).status_code == 200
    age(db, 11, "mfa_at")
    r = owner.post("/api/admin/ai-keys", headers=H, json={  # ключи ИИ остаются на окне 10 минут
        "name": "Роутер", "base_url": "https://routerai.ru/api/v1", "model": "m", "key": "k" * 40, "is_primary": True})
    assert (r.status_code, r.json()) == (403, {"error": "reauth_required"})
    r = owner.put("/api/admin/signup", json={"mode": "open"}, headers=H)  # «открыта всем» тоже (решение 112)
    assert (r.status_code, r.json()) == (403, {"error": "reauth_required"})
    assert owner.get("/api/admin/signup").json()["strict_fresh_until"] is None
    assert owner.get("/api/admin/signup").json()["fresh_until"] is not None  # обычные изменения «Команды»: 12 часов
    age(db, 12 * 60 + 5, "mfa_at")
    r = owner.put("/api/admin/signup", json={"mode": "closed"}, headers=H)
    assert (r.status_code, r.json()) == (403, {"error": "reauth_required"})
    assert owner.get("/api/admin/signup").json()["fresh_until"] is None
    later(monkeypatch, 30)
    assert owner.post("/api/account/totp/verify", json={"code": code_now(secret)}, headers=H).status_code == 200
    assert owner.put("/api/admin/signup", json={"mode": "open"}, headers=H).status_code == 200


def test_fresh_login_without_code_opens_nothing(owner, gw):
    enroll(owner)
    second = new_session(gw)  # вход только что, но код не введен
    r = second.post("/api/account/email/start", json={"email": "x@example.com"}, headers=H)
    assert r.json().get("error") in ("totp_required", "email_login_disabled")  # кабинет админа без кода закрыт
    assert second.post("/api/support/start", json={"client_id": str(uuid.uuid4()), "reason": "проверка"},
                       headers=H).json() == {"error": "totp_required"}


def test_email_link_needs_code_for_enrolled_admin(owner, gw, monkeypatch):
    from echo_api import email_routes

    monkeypatch.setattr(email_routes, "email_enabled", lambda settings: True)
    enroll(owner)
    second = new_session(gw)
    r = second.post("/api/account/email/start", json={"email": "x@example.com"}, headers=H)
    assert (r.status_code, r.json()) == (403, {"error": "totp_required"})  # без кода кабинет админа закрыт целиком
    assert second.post("/api/account/totp/verify", json={"code": "000000"}, headers=H).status_code in (200, 400)


def test_deletion_request_needs_fresh_code(owner, db, monkeypatch):
    """Заявка на удаление аккаунта (решение 79): у владельца с подключенным приложением свежесть считается от
    ввода кода, свежий вход без кода ее не дает."""
    secret, _ = enroll(owner)
    age(db, 11, "mfa_at")
    tab = {**H, "X-Echo-Project": owner.get("/api/me").json()["client"]["id"]}  # админ пишет с проектом вкладки (#623)
    r = owner.post("/api/me/deletion-request", json={"confirm": "удалить"}, headers=tab)
    assert (r.status_code, r.json()) == (403, {"error": "reauth_required"})
    later(monkeypatch, 30)
    assert owner.post("/api/account/totp/verify", json={"code": code_now(secret)}, headers=H).status_code == 200
    r = owner.post("/api/me/deletion-request", json={"confirm": "удалить"}, headers=tab)
    assert r.status_code == 201, r.text


# ---- смена приложения, сброс суперадмином, снятие роли -------------------------------------------------------------

def test_replace_app_needs_fresh_code_and_logs_out_codes_elsewhere(owner, gw, db, monkeypatch):
    secret, _ = enroll(owner)
    later(monkeypatch, 30)
    second = new_session(gw)
    assert second.post("/api/account/totp/verify", json={"code": code_now(secret)}, headers=H).status_code == 200
    age(db, 11, "mfa_at")
    assert owner.post("/api/account/totp/setup", headers=H).json() == {"error": "reauth_required"}
    later(monkeypatch, 60)
    assert owner.post("/api/account/totp/verify", json={"code": code_now(secret)}, headers=H).status_code == 200
    new_secret = owner.post("/api/account/totp/setup", headers=H).json()["secret"]
    later(monkeypatch, 90)
    assert owner.post("/api/account/totp/verify", json={"code": code_now(secret)}, headers=H).status_code == 200
    r = owner.post("/api/account/totp/confirm", json={"code": code_now(new_secret)}, headers=H)
    assert r.status_code == 200
    assert owner.get("/api/admin/ai-keys").status_code == 200
    # вторая сессия вводила код от прежнего приложения: теперь снова нужен код
    assert second.get("/api/admin/ai-keys").json() == {"error": "totp_required"}
    later(monkeypatch, 120)
    assert second.post("/api/account/totp/verify", json={"code": code_now(secret)}, headers=H).json()["error"] \
        == "bad_code"


def test_super_admin_resets_admin_totp(owner, gw, db):
    enroll(owner)
    staff = staff_user(gw, db)
    staff_id = db.scalar(text("SELECT id FROM app_user WHERE yandex_login = 'olga'"))
    staff_secret, _ = enroll(staff)
    assert staff.get("/api/admin/ai-keys").status_code == 200
    items = {i["login"]: i for i in owner.get("/api/admin/admins").json()["items"]}
    assert items["olga"]["totp"] is True and items["ivan"]["totp"] is True
    cookie = staff.cookies.get("echo_session")
    assert known_sessions.kind(cookie)
    r = owner.post("/api/admin/admins/%s/totp/reset" % staff_id, headers=H)
    assert r.status_code == 200 and r.json()["totp"] is False
    assert known_sessions.kind(cookie) is None  # приоритет снят сразу, до запроса самого человека
    assert staff.get("/api/admin/ai-keys").status_code == 401  # сессии закрыты
    assert db.scalar(select(UserTotp).where(UserTotp.user_id == staff_id)) is None
    assert db.scalar(select(UserSession.id).where(UserSession.user_id == staff_id)) is None
    assert "admin.totp_reset" in actions(db)
    r = owner.post("/api/admin/admins/%s/totp/reset" % staff_id, headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "totp_not_enrolled"})
    me = db.scalar(text("SELECT id FROM app_user WHERE yandex_login = 'ivan'"))
    r = owner.post("/api/admin/admins/%s/totp/reset" % me, headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "cannot_change_self"})
    age(db, 11, "mfa_at")
    r = owner.post("/api/admin/admins/%s/totp/reset" % staff_id, headers=H)
    assert (r.status_code, r.json()) == (403, {"error": "reauth_required"})


def test_admin_cannot_reset_anyone(owner, gw, db):
    enroll(owner)
    staff = staff_user(gw, db)
    enroll(staff)
    me = db.scalar(text("SELECT id FROM app_user WHERE yandex_login = 'ivan'"))
    r = staff.post("/api/admin/admins/%s/totp/reset" % me, headers=H)
    assert (r.status_code, r.json()) == (403, {"error": "super_admin_only"})


def test_revoke_removes_totp(owner, gw, db):
    enroll(owner)
    staff = staff_user(gw, db)
    enroll(staff)
    staff_id = db.scalar(text("SELECT id FROM app_user WHERE yandex_login = 'olga'"))
    assert owner.delete("/api/admin/admins/%s" % staff_id, headers=H).status_code == 204
    assert db.scalar(select(UserTotp).where(UserTotp.user_id == staff_id)) is None


def test_rewrap_keeps_secret_readable(owner, db, monkeypatch):
    secret, _ = enroll(owner)
    row = db.scalar(select(UserTotp))
    monkeypatch.setenv("TOKEN_ENC_KEY_PREV", "A" * 43)
    monkeypatch.setenv("TOKEN_ENC_KEY", "B" * 43)
    assert mfa.rewrap_all(db) == (1, 0)
    db.refresh(row)
    assert mfa._open(row.user_id, row.secret_enc) == secret


def test_server_command_resets_super_admin(owner, gw, db, capsys):
    from echo_api import totp_admin

    secret, _ = enroll(owner)
    assert totp_admin.main(["oops"]) == 2
    assert totp_admin.reset_super(db) == 0
    assert db.scalar(select(UserTotp)) is None
    assert owner.get("/api/me").status_code == 401  # все сессии суперадмина закрыты
    assert "admin.totp_reset" in actions(db)
    assert secret not in capsys.readouterr().out
    fresh = new_session(gw)
    assert fresh.get("/api/me").json()["admin_mfa"] == "off"


def test_reset_super_command_matches_service_unit():
    """Команда аварийного сброса в docs/ADMIN.md (раздел 2в) берет пользователя, каталог, файл базы и интерпретатор
    так же, как служба echo-api: иначе у владельца в нужный момент она не сработает."""
    import pathlib
    import re as _re

    root = pathlib.Path(__file__).resolve().parents[2]
    doc = (root / "docs" / "ADMIN.md").read_text(encoding="utf-8")
    unit = (root / "ops" / "echo-api.service").read_text(encoding="utf-8")
    cmd = next(line for line in doc.splitlines() if line.strip().startswith("systemd-run ") and "reset-super" in line)
    for key in ("User", "WorkingDirectory"):
        value = _re.search(r"^%s=(\S+)$" % key, unit, _re.M).group(1)
        assert "-p %s=%s " % (key, value) in cmd, key
    assert "EnvironmentFile=/etc/echo/database.env" in unit and "-p EnvironmentFile=/etc/echo/database.env " in cmd
    assert "PYTHONPATH=/opt/echo/current/api" in unit and "-p Environment=PYTHONPATH=/opt/echo/current/api " in cmd
    venv = "/opt/echo/venvs/$(sha256sum /opt/echo/current/api/requirements.lock | cut -c1-40)/bin/python"
    assert venv in unit and venv + " -m echo_api.totp_admin reset-super'" in cmd


# ---- добровольный второй фактор (решение 93) ---------------------------------------------------------------------

def test_admin_without_app_enters_without_code(owner, gw, db):
    """Админ и суперадмин без подключенного приложения входят обычным способом: без экрана подключения и без кода,
    админка, свой кабинет и режим поддержки открыты. Свежесть опасных действий считается от входа (решение 48)."""
    petr = client_user(gw, "4004", "petr")
    cid = petr.get("/api/me").json()["client"]["id"]
    staff = staff_user(gw, db)  # до смены режима регистрации ниже
    me = owner.get("/api/me").json()
    assert me["admin_mfa"] == "off" and me["platform_role"] == "super_admin"
    assert owner.get("/api/admin/ai-keys").status_code == 200
    assert owner.get("/api/brief").status_code != 403
    assert owner.put("/api/admin/signup", json={"mode": "allowlist"}, headers=H).status_code == 200
    r = owner.post("/api/support/start", json={"client_id": cid, "reason": "Проверка"}, headers=H)
    assert r.status_code == 200, r.text
    assert owner.get("/api/me").json()["client"]["id"] == cid
    assert owner.post("/api/support/end", headers=H).status_code in (200, 204)
    assert staff.get("/api/me").json()["admin_mfa"] == "off"
    assert staff.get("/api/admin/ai-keys").status_code == 200
    state = owner.get("/api/account/totp").json()
    assert state["enrolled"] is False and state["setup_allowed"] is True and state["fresh_until"] is not None
    # подтверждение критических действий сохраняется: через 10 минут после входа нужен новый вход
    age(db, 11)
    r = owner.put("/api/admin/signup", json={"mode": "open"}, headers=H)
    assert (r.status_code, r.json()) == (403, {"error": "reauth_required"})
    assert owner.get("/api/account/totp").json()["setup_allowed"] is False  # подключить можно только после входа
    assert not db.scalar(select(UserTotp.user_id))  # чужие настройки и секреты не создаются


def test_enrolled_admin_cannot_skip_code(owner, gw, db):
    """Обход для подключившего приложение закрыт: новая сессия без кода не открывает админку, свой кабинет, режим
    поддержки, настройки приложения и не снимает его."""
    petr = client_user(gw, "4004", "petr")
    cid = petr.get("/api/me").json()["client"]["id"]
    secret, codes = enroll(owner)
    second = new_session(gw)
    assert second.get("/api/me").json()["admin_mfa"] == "verify"
    assert second.get("/api/admin/ai-keys").json() == {"error": "totp_required"}
    assert second.get("/api/brief").json() == {"error": "totp_required"}
    assert second.post("/api/support/start", json={"client_id": cid, "reason": "x"},
                       headers=H).json() == {"error": "totp_required"}
    assert second.post("/api/account/totp/setup", headers=H).json() == {"error": "reauth_required"}
    assert second.post("/api/account/totp/recovery", headers=H).json() == {"error": "reauth_required"}
    for bad in ("", "abc", "000000" if code_now(secret) != "000000" else "111111"):
        r = second.post("/api/account/totp/disable", json={"code": bad}, headers=H)
        assert r.json()["error"] == "bad_code", bad
    assert db.scalar(select(UserTotp.failed_count)) == 3  # попытки снять приложение считаются в общий счетчик
    assert db.scalar(select(UserTotp.confirmed_at)) is not None
    assert second.get("/api/admin/ai-keys").json() == {"error": "totp_required"}


def test_disable_needs_code_in_request(owner, gw, db, monkeypatch):
    """Отключить приложение может только сам человек верным кодом в этом же запросе. Сессия, где код уже введен, без
    кода приложение не снимает. После отключения код не нужен ни в одной сессии, журнал и оповещение есть."""
    from echo_api import alerts

    sent = []
    monkeypatch.setattr(alerts, "send", lambda text: sent.append(text) or True)
    secret, _ = enroll(owner)
    second = new_session(gw)
    assert owner.post("/api/account/totp/disable", json={"code": ""}, headers=H).json()["error"] == "bad_code"
    assert owner.post("/api/account/totp/disable", headers=H).status_code == 422
    later(monkeypatch, 30)
    r = owner.post("/api/account/totp/disable", json={"code": code_now(secret)}, headers=H)
    assert (r.status_code, r.json()) == (200, {"ok": True}), r.text
    assert db.scalar(select(UserTotp.user_id)) is None
    assert db.scalar(select(UserSession.id).where(UserSession.mfa_at.is_not(None))) is None
    assert second.get("/api/me").json()["admin_mfa"] == "off"
    assert second.get("/api/admin/ai-keys").status_code == 200
    assert "admin.totp_disable" in actions(db)
    assert sent[-1] == "Echo AI, безопасность: отключено приложение для кодов (роль super_admin)"
    assert all("ivan" not in t for t in sent)
    r = owner.post("/api/account/totp/disable", json={"code": code_now(secret)}, headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "totp_not_enrolled"})


def test_disable_with_recovery_code_and_lock(owner, gw, db, monkeypatch):
    """Код восстановления тоже отключает приложение; при блокировке после 5 ошибок верный код не принимается."""
    secret, codes = enroll(owner)
    bad = "000000" if code_now(secret) != "000000" else "111111"
    for _ in range(4):
        owner.post("/api/account/totp/disable", json={"code": bad}, headers=H)
    r = owner.post("/api/account/totp/disable", json={"code": bad}, headers=H)
    assert r.status_code == 429
    later(monkeypatch, 30)
    r = owner.post("/api/account/totp/disable", json={"code": code_now(secret)}, headers=H)
    assert r.status_code == 429 and db.scalar(select(UserTotp.user_id)) is not None
    unlock(db)
    r = owner.post("/api/account/totp/disable", json={"code": codes[2]}, headers=H)
    assert r.status_code == 200, r.text
    assert db.scalar(select(UserTotp.user_id)) is None


def test_disable_then_enable_again_asks_code_elsewhere(owner, gw, db, monkeypatch):
    """После отключения и нового подключения прежние сессии снова вводят код: старые отметки не действуют."""
    secret, _ = enroll(owner)
    second = new_session(gw)
    later(monkeypatch, 30)
    assert second.post("/api/account/totp/verify", json={"code": code_now(secret)}, headers=H).status_code == 200
    later(monkeypatch, 60)
    assert owner.post("/api/account/totp/disable", json={"code": code_now(secret)}, headers=H).status_code == 200
    third = new_session(gw)
    enroll(third)
    assert third.get("/api/admin/ai-keys").status_code == 200
    for c in (owner, second):
        assert c.get("/api/admin/ai-keys").json() == {"error": "totp_required"}


def test_disable_rejects_replayed_code(owner, gw, db):
    """Код, уже принятый в verify или confirm, повторно в disable не проходит (last_step): подсмотренный код не
    снимает приложение (приемка «сломай» PR 424)."""
    secret, _ = enroll(owner)  # шаг FROZEN_CLOCK занят подтверждением
    r = owner.post("/api/account/totp/disable", json={"code": code_now(secret)}, headers=H)
    assert r.json()["error"] == "bad_code"
    assert db.scalar(select(UserTotp.confirmed_at)) is not None
