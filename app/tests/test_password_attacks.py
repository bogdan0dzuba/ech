"""Атаки на вход по паролю (Issue #889): перебор, перечисление адресов, гонки, нагрузка расчетом хеша, режим
поддержки. Помощники из test_password_login."""
import threading
import time

import pytest
from fastapi.testclient import TestClient
from helpers import sign_in
from sqlalchemy import func, select, update
from test_password_login import PW, H, client, code_login, pw_login, set_pw
from test_password_login import box as box  # noqa: F401  фикстура

from echo_api import passwords
from echo_api import yandex_oauth as y
from echo_api.main import app
from echo_api.models import PasswordAttempt


def failures(db):
    return db.scalar(select(func.count()).select_from(PasswordAttempt))


@pytest.fixture
def anna(web, box, db):  # noqa: F811
    code_login(web, box)
    assert set_pw(web).status_code == 200
    return web


def test_email_limit_same_for_existing_and_unknown_address(anna, db):
    """Пять неверных паролей на адрес за 15 минут: дальше 429 даже с верным паролем. Адрес без аккаунта ведет себя
    так же: по пределу нельзя узнать, есть ли аккаунт."""
    seq = {}
    for email in ("anna@mail.ru", "ghost@mail.ru"):
        c = client()
        seq[email] = [pw_login(c, email, "неверный пароль %d" % i).status_code for i in range(6)]
        seq[email].append(pw_login(c, email, PW).status_code)
    assert seq["anna@mail.ru"] == seq["ghost@mail.ru"] == [400] * 5 + [429, 429]
    r = pw_login(client(), "anna@mail.ru")
    assert r.json()["error"] == "rate_limited" and 0 < r.json()["retry_after"] <= 15 * 60 + 1
    assert r.headers["Retry-After"] == str(r.json()["retry_after"])
    assert pw_login(client(), "boris@mail.ru", "неверный пароль 1").status_code == 400  # другой адрес не задет


def test_limit_window_moves(anna, db):
    for i in range(5):
        pw_login(client(), password="неверный пароль %d" % i)
    assert pw_login(client()).status_code == 429
    db.execute(update(PasswordAttempt).values(created_at=PasswordAttempt.created_at - passwords.EMAIL_LIMITS[0][0]))
    db.commit()
    assert pw_login(client()).status_code == 200
    assert failures(db) == 0  # удачный вход стер неверные попытки адреса


def test_trusted_browser_skips_email_limit_but_not_ip_limit(anna, db, monkeypatch):
    """Браузер, где уже входили по этому адресу, не упирается в предел адреса: чужой перебор не отключает человеку
    вход паролем. Предел IP действует и на него."""
    attacker = client()
    for i in range(6):
        pw_login(attacker, password="неверный пароль %d" % i)
    assert pw_login(attacker).status_code == 429
    assert pw_login(anna).status_code == 200  # cookie доверия выдано при входе по коду
    for i in range(6):  # перебор других адресов с того же IP
        assert pw_login(attacker, "user%d@mail.ru" % i, "неверный пароль 1").status_code == 400
    monkeypatch.setattr(passwords, "IP_LIMITS", ((passwords.IP_LIMITS[0][0], 6),))
    assert pw_login(anna).status_code == 429


def test_ip_limit_across_addresses(web, box, db, monkeypatch):  # noqa: F811
    monkeypatch.setattr(passwords, "IP_LIMITS", ((passwords.IP_LIMITS[0][0], 8),))
    codes = [pw_login(client(), "user%d@mail.ru" % i, "неверный пароль 1").status_code for i in range(10)]
    assert codes == [400] * 8 + [429, 429]


def test_one_hash_per_attempt_whatever_the_address(anna, box, db, monkeypatch):  # noqa: F811
    """Адрес без аккаунта, без пароля и неверный пароль: ровно один расчет argon2id (одинаковое время ответа)."""
    code_login(client(), box, "nopass@mail.ru")
    calls = []
    real = passwords._check
    monkeypatch.setattr(passwords, "_check", lambda pw, phc: calls.append(phc[:30]) or real(pw, phc))
    for email, password in (("ghost@mail.ru", PW), ("nopass@mail.ru", PW), ("anna@mail.ru", "неверный пароль 1"),
                            ("anna@mail.ru", 1)):
        calls.clear()
        r = TestClient(app).post("/auth/email/password", json={"email": email, "password": password,
                                                                "consent": True}, headers=H)
        assert r.status_code in (400, 422)
        assert len(calls) == (1 if r.status_code == 400 else 0), (email, password)
    for phc in calls:
        assert phc.startswith("$argon2id$v=19$m=19456,t=2,p=1")


def test_parallel_wrong_attempts_do_not_pass_the_limit(anna, db):
    """Двадцать одновременных неверных попыток одного адреса: блокировка адреса пропускает к сравнению только пять."""
    codes = []

    def attempt(i):
        codes.append(pw_login(client(), password="неверный пароль %d" % i).status_code)

    threads = [threading.Thread(target=attempt, args=(i,)) for i in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert codes.count(400) == 5 and codes.count(429) == 15
    assert failures(db) == 5


def test_hash_slots_busy_answers_503(anna, db, monkeypatch):
    monkeypatch.setattr(passwords, "SLOT_WAIT", 0.05)
    taken = [passwords._slots.acquire(timeout=1) for _ in range(passwords.HASH_SLOTS)]
    try:
        r = pw_login(client())
        assert r.status_code == 503 and r.json()["error"] == "busy"
    finally:
        for ok in taken:
            if ok:
                passwords._slots.release()
    assert pw_login(client()).status_code == 200


def test_long_password_is_cheap_and_rejected(anna, db):
    start = time.monotonic()
    r = pw_login(client(), password="я" * 20_000)  # больше предела тела анонимного запроса не дойдет (64 КиБ)
    assert r.status_code == 400 and r.json() == {"error": "bad_credentials"}
    assert time.monotonic() - start < 5
    r = set_pw(anna, "я" * 129)
    assert r.json()["error"] == "password_long"


def test_stolen_stale_session_cannot_set_first_password(web, box, db, gw):  # noqa: F811
    """Украденная старая сессия не превращается в постоянный вход: первый пароль только в свежей сессии, без
    текущего пароля."""
    code_login(web, box, "olga@mail.ru")
    from test_password_login import stale

    stale(db)
    assert set_pw(web).json() == {"error": "reauth_required"}
    assert set_pw(web, current="что угодно 123").json() == {"error": "reauth_required"}


def test_support_mode_cannot_touch_login_methods(web, box, db, gw, monkeypatch):  # noqa: F811
    code_login(web, box)
    cid = web.get("/api/me").json()["client"]["id"]
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    gw.info = y.YandexUser("1001", "ivan", "Иван")
    boss = client()
    sign_in(boss)
    r = boss.post("/api/support/start", json={"client_id": cid, "reason": "Проверка входа"}, headers=H)
    assert r.status_code == 200, r.text
    for method, path in (("GET", "/api/account/login-methods"), ("GET", "/api/account/sessions"),
                         ("POST", "/api/account/password")):
        r = boss.request(method, path, json={"password": PW} if method == "POST" else None, headers=H)
        assert r.status_code == 403 and "support_forbidden" in r.text, (path, r.text)


def test_old_password_login_during_change_gets_no_session(anna, db, monkeypatch):
    """Приемка PR 900 С1: вход старым паролем, пока владелец меняет пароль. Смена закрывает прочие сеансы; сеанс,
    выданный после ее commit по уже проверенному старому паролю, тоже не должен остаться."""
    from echo_api.models import UserSession

    original, fired = passwords._check, []

    def change_during_check(password, phc):
        result = original(password, phc)
        if not fired and password == PW:
            fired.append(set_pw(anna, "новый пароль 2027").status_code)  # владелец меняет пароль посреди проверки
        return result

    monkeypatch.setattr(passwords, "_check", change_during_check)
    attacker = client()
    r = pw_login(attacker)
    assert fired == [200]
    assert r.status_code == 400 and r.json() == {"error": "bad_credentials"}
    assert attacker.get("/api/me").status_code == 401
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(UserSession).where(UserSession.method == "password")) == 0
    assert anna.get("/api/me").status_code == 200  # сеанс владельца, который менял пароль, жив
    monkeypatch.setattr(passwords, "_check", original)
    assert pw_login(client(), password="новый пароль 2027").status_code == 200


def test_trust_cookie_from_before_password_change_does_not_lift_email_limit(anna, db):
    """Приемка PR 900 Н1: cookie доверия, выданная до установки или смены пароля, не снимает предел адреса; браузер,
    где пароль меняли, получает cookie заново."""
    from echo_api import email_auth as ea

    old = client()
    old.cookies.set("echo_email_trust", ea.trust_token("anna@mail.ru", int(time.time()) - 100), path="/auth/email")
    codes = [pw_login(old, password="неверный пароль %d" % i).status_code for i in range(6)]
    assert codes == [400] * 5 + [429]
    assert pw_login(anna).status_code == 200  # cookie выдана заново при установке пароля


def test_admin_password_needs_totp(web, box, db, monkeypatch):  # noqa: F811
    """Приемка PR 900 Н2: админ задает пароль и входит им только с подключенным приложением для кодов."""
    from sqlalchemy import text

    from echo_api import mfa

    code_login(web, box)
    db.execute(text("UPDATE app_user SET platform_role = 'admin'"))
    db.commit()
    assert set_pw(web).json() == {"error": "admin_needs_totp"}
    assert web.get("/api/account/login-methods").json()["password_needs_totp"] is True
    real = mfa.enrolled
    monkeypatch.setattr(mfa, "enrolled", lambda row: True)
    monkeypatch.setattr(mfa, "session_verified", lambda row, sess: True)  # код в этой сессии введен
    db.execute(text("UPDATE user_session SET mfa_at = now()"))
    db.commit()
    r = set_pw(web)
    assert r.status_code == 200, r.text
    assert web.get("/api/account/login-methods").json()["password_needs_totp"] is False
    assert pw_login(client()).status_code == 200
    monkeypatch.setattr(mfa, "enrolled", real)  # приложение отключили: пароль не дает входа
    r = pw_login(client())
    assert r.status_code == 403 and r.json() == {"error": "admin_needs_totp"}


def test_rehash_during_change_does_not_overwrite_new_password(anna, db, monkeypatch):
    """Вход по старому паролю с устаревшими параметрами хеша пересчитывает строку. Если пароль сменили за время
    проверки, пересчет не должен записать хеш старого пароля поверх нового."""
    monkeypatch.setattr(passwords, "ARGON", {"memory_cost": 8192, "iterations": 1, "lanes": 1})
    original, fired = passwords._check, []

    def change_during_check(password, phc):
        result = original(password, phc)
        if not fired and password == PW:
            fired.append(set_pw(anna, "новый пароль 2027").status_code)
        return result

    monkeypatch.setattr(passwords, "_check", change_during_check)
    assert pw_login(client()).json() == {"error": "bad_credentials"}
    assert fired == [200]
    monkeypatch.setattr(passwords, "_check", original)
    assert pw_login(client(), password="новый пароль 2027").status_code == 200
    assert pw_login(client()).json() == {"error": "bad_credentials"}
