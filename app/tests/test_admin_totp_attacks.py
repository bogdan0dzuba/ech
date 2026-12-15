"""Регрессия: атаки независимой приемки PR 325 (Issue #64, решение 82), роль «сломай», SHA 0960b69, не автор.
Перенесены в репозиторий автором PR после исправлений.

Зеленый тест = защита устояла. Красный тест = находка (желаемое свойство нарушено).
Запуск: положить в app/tests/, из app/ с DATABASE_URL и ECHO_TESTS_ALLOW_TRUNCATE=1 (как в ci.yml):
    pytest -q tests/test_admin_totp_attacks.py
"""
import logging
import threading

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from sqlalchemy import select, text
from test_admin_ai_keys import client_user, staff_user
from test_admin_totp import age, code_now, enroll, later, new_session

from echo_api import mfa, totp
from echo_api import yandex_oauth as y
from echo_api.main import app
from echo_api.models import PlatformAuditLog, UserTotp

pytestmark = pytest.mark.real_mfa
H = {"Origin": ORIGIN}


@pytest.fixture
def owner(web, gw, monkeypatch):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    return web


def bad_for(secret):
    """Код, не совпадающий ни с одним шагом окна."""
    window = {code_now(secret, s) for s in (-1, 0, 1)}
    for c in ("000000", "111111", "222222", "333333"):
        if c not in window:
            return c


def parallel(fns):
    """Запустить функции одновременно (барьер), вернуть результаты по порядку."""
    out = [None] * len(fns)
    gate = threading.Barrier(len(fns))

    def run(i, fn):
        gate.wait()
        out[i] = fn()

    ts = [threading.Thread(target=run, args=(i, f)) for i, f in enumerate(fns)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(60)
    return out


def petr_client(gw):
    gw.info = y.YandexUser("4004", "petr", "Петр")
    petr = TestClient(app, follow_redirects=False)
    sign_in(petr, "code-3")
    return petr, petr.get("/api/me").json()["client"]["id"]


# ---- А1. Обход check_session: режим поддержки и /api ------------------------------------------------------------

def test_a1_support_cookie_in_unverified_session_shows_own_cabinet(owner, gw, db):
    """Cookie поддержки из проверенной сессии, подложенная в сессию без кода того же админа: чужого кабинета нет."""
    petr, cid = petr_client(gw)
    enroll(owner)
    r = owner.post("/api/support/start", json={"client_id": cid, "reason": "Проверка"}, headers=H)
    assert r.status_code == 200, r.text
    support_cookie = owner.cookies.get("echo_support")
    assert support_cookie
    assert owner.get("/api/me").json()["client"]["id"] == cid  # в проверенной сессии режим работает
    second = new_session(gw)  # тот же человек, код в этой сессии не вводился
    second.cookies.set("echo_support", support_cookie)
    me = second.get("/api/me").json()
    assert me["client"]["id"] != cid and me["support"] is None and me["admin_mfa"] == "verify"


def test_a1_support_mode_dies_after_app_replaced_elsewhere(owner, gw, db, monkeypatch):
    """Сессия в режиме поддержки, затем владелец меняет приложение в другой сессии: режим поддержки гаснет."""
    petr, cid = petr_client(gw)
    secret, _ = enroll(owner)
    assert owner.post("/api/support/start", json={"client_id": cid, "reason": "x"}, headers=H).status_code == 200
    other = new_session(gw)
    later(monkeypatch, 30)
    assert other.post("/api/account/totp/verify", json={"code": code_now(secret)}, headers=H).status_code == 200
    new_secret = other.post("/api/account/totp/setup", headers=H).json()["secret"]
    assert other.post("/api/account/totp/confirm", json={"code": code_now(new_secret)}, headers=H).status_code == 200
    me = owner.get("/api/me").json()
    assert me["client"]["id"] != cid and me["admin_mfa"] == "verify"


def test_a1_support_start_needs_code(owner, gw, db):
    petr, cid = petr_client(gw)
    enroll(owner)
    second = new_session(gw)
    r = second.post("/api/support/start", json={"client_id": cid, "reason": "x"}, headers=H)
    assert (r.status_code, r.json()) == (403, {"error": "totp_required"})
    r = second.post("/api/support/end", headers=H)
    assert r.status_code == 403


def test_a1_admin_own_cabinet_without_code_is_closed(owner, gw, db):
    """НАХОДКА (желательно): у super_admin свой клиент «Echo AI» (сайт компании, подключения Яндекса, бриф).
    Сессия без кода (украден только первый фактор) открывает этот кабинет целиком: /api/* через current()
    второй фактор у админа не проверяет. Желаемое: админ без кода видит только /api/me и экран ввода кода."""
    enroll(owner)
    second = new_session(gw)
    me = second.get("/api/me").json()
    assert me["admin_mfa"] == "verify"
    r = second.get("/api/brief")
    assert r.status_code == 403, "кабинет клиента %s открыт без кода: %s" % (me["client"]["slug"], r.status_code)


def test_a1_link_login_methods_need_code(owner, gw, db):
    enroll(owner)
    second = new_session(gw)
    r = second.post("/api/account/yandex/link", headers=H)
    assert r.status_code in (403, 409)
    if r.status_code == 403:  # после решения 82 кабинет админа без кода закрыт целиком: totp_required
        assert r.json()["error"] in ("reauth_required", "totp_required")


def test_a1_old_session_cannot_enroll_before_owner(owner, gw, db):
    """Старая украденная сессия не подключает свое приложение, пока владелец не подключил свое."""
    age(db, 11)
    r = owner.post("/api/account/totp/setup", headers=H)
    assert (r.status_code, r.json()) == (403, {"error": "reauth_required"})
    assert owner.post("/api/account/totp/confirm", json={"code": "123456"}, headers=H).json()["error"] \
        == "no_pending_setup"


def test_a1_pending_of_fresh_session_not_confirmable_from_old(owner, gw, db):
    """Владелец начал подключение в свежей сессии; старая сессия того же человека код подтвердить не может."""
    old = owner
    age(db, 11)
    fresh = new_session(gw)
    secret = fresh.post("/api/account/totp/setup", headers=H).json()["secret"]
    r = old.post("/api/account/totp/confirm", json={"code": code_now(secret)}, headers=H)
    assert (r.status_code, r.json()) == (403, {"error": "reauth_required"})


def test_a1_role_granted_to_old_session_cannot_enroll(owner, gw, db):
    """Клиенту с давней сессией выдали admin: подключить приложение из этой сессии нельзя."""
    enroll(owner)
    staff = client_user(gw, "3003", "olga")
    db.execute(text("UPDATE user_session SET created_at = now() - interval '1 hour' WHERE user_id = "
                    "(SELECT id FROM app_user WHERE yandex_uid = '3003')"))
    db.execute(text("UPDATE app_user SET platform_role = 'admin' WHERE yandex_uid = '3003'"))
    db.commit()
    assert staff.post("/api/account/totp/setup", headers=H).json() == {"error": "reauth_required"}
    # без приложения второй фактор не спрашивается (решение 93), но и подключить свое из давней сессии нельзя
    assert staff.get("/api/admin/ai-keys").json() not in ({"error": "totp_required"}, {"error": "totp_setup_required"})


# ---- А2. Гонки verify/confirm, повтор кода ---------------------------------------------------------------------

def test_a2_same_code_two_sessions_in_parallel_only_one_wins(owner, gw, db, monkeypatch):
    secret, _ = enroll(owner)
    later(monkeypatch, 30)
    code = code_now(secret)
    a, b, c = new_session(gw), new_session(gw), new_session(gw)
    rs = parallel([lambda s=s: s.post("/api/account/totp/verify", json={"code": code}, headers=H) for s in (a, b, c)])
    assert sorted(r.status_code for r in rs) == [200, 400, 400], [r.text for r in rs]


def test_a2_same_recovery_code_in_parallel_only_once(owner, gw, db):
    _, codes = enroll(owner)
    a, b, c = new_session(gw), new_session(gw), new_session(gw)
    rs = parallel([lambda s=s: s.post("/api/account/totp/verify", json={"code": codes[3]}, headers=H)
                   for s in (a, b, c)])
    assert sorted(r.status_code for r in rs) == [200, 400, 400], [r.text for r in rs]
    assert len(db.scalar(select(UserTotp.recovery).execution_options(populate_existing=True))) == 9


def test_a2_parallel_bad_codes_respect_limit(owner, gw, db, monkeypatch):
    secret, _ = enroll(owner)
    bad = bad_for(secret)
    sessions = [new_session(gw) for _ in range(12)]
    rs = parallel([lambda s=s: s.post("/api/account/totp/verify", json={"code": bad}, headers=H) for s in sessions])
    codes = sorted(r.status_code for r in rs)
    assert codes.count(400) == 4 and codes.count(429) == 8, codes
    later(monkeypatch, 30)
    r = sessions[0].post("/api/account/totp/verify", json={"code": code_now(secret)}, headers=H)
    assert r.status_code == 429


def test_a2_confirm_code_not_reusable_and_future_step(owner, gw, db, monkeypatch):
    """Код, которым подтвердили приложение, не открывает другую сессию. Код следующего шага принят один раз."""
    secret = owner.post("/api/account/totp/setup", headers=H).json()["secret"]
    used = code_now(secret)
    assert owner.post("/api/account/totp/confirm", json={"code": used}, headers=H).status_code == 200
    other = new_session(gw)
    assert other.post("/api/account/totp/verify", json={"code": used}, headers=H).json()["error"] == "bad_code"
    nxt = code_now(secret, 1)
    assert other.post("/api/account/totp/verify", json={"code": nxt}, headers=H).status_code == 200
    third = new_session(gw)
    assert third.post("/api/account/totp/verify", json={"code": nxt}, headers=H).json()["error"] == "bad_code"


def test_a2_verify_old_app_races_replacement(owner, gw, db, monkeypatch):
    """Замена приложения в сессии A одновременно с вводом кода прежнего приложения в сессии B: B после замены
    без кода нового приложения в админку не попадает, как бы ни легла гонка."""
    secret, _ = enroll(owner)
    later(monkeypatch, 30)
    new_secret = owner.post("/api/account/totp/setup", headers=H).json()["secret"]
    later(monkeypatch, 60)
    b = new_session(gw)
    old_code, new_code = code_now(secret), code_now(new_secret)
    rs = parallel([lambda: owner.post("/api/account/totp/confirm", json={"code": new_code}, headers=H),
                   lambda: b.post("/api/account/totp/verify", json={"code": old_code}, headers=H)])
    assert rs[0].status_code == 200, rs[0].text
    assert b.get("/api/admin/ai-keys").json() == {"error": "totp_required"}


def test_a2_reset_races_verify(owner, gw, db, monkeypatch):
    """Сброс суперадмином одновременно с вводом кода админом: после сброса у админа нет ни сессий, ни приложения."""
    enroll(owner)
    staff = staff_user(gw, db)
    staff_secret, _ = enroll(staff)
    staff_id = db.scalar(text("SELECT id FROM app_user WHERE yandex_login = 'olga'"))
    gw.info = y.YandexUser("3003", "olga", "Ольга")
    staff2 = TestClient(app, follow_redirects=False)
    sign_in(staff2)
    later(monkeypatch, 30)
    rs = parallel([lambda: owner.post("/api/admin/admins/%s/totp/reset" % staff_id, headers=H),
                   lambda: staff2.post("/api/account/totp/verify", json={"code": code_now(staff_secret)}, headers=H)])
    assert rs[0].status_code == 200, rs[0].text
    assert rs[1].status_code in (200, 401, 409), rs[1].text
    assert staff2.get("/api/admin/ai-keys").status_code == 401
    assert db.scalar(select(UserTotp).where(UserTotp.user_id == staff_id)) is None


# ---- А3. Утечки секрета и кодов -----------------------------------------------------------------------------------

def test_a3_secret_and_codes_only_once_and_nowhere_else(owner, gw, db, caplog):
    caplog.set_level(logging.DEBUG)
    r = owner.post("/api/account/totp/setup", headers=H)
    assert r.headers["cache-control"] == "no-store"
    secret = r.json()["secret"]
    code = code_now(secret)
    r = owner.post("/api/account/totp/confirm", json={"code": code}, headers=H)
    assert r.headers["cache-control"] == "no-store"
    rec = r.json()["recovery_codes"]
    plain = [c.replace("-", "") for c in rec]
    staff = staff_user(gw, db)
    enroll(staff)
    bodies = [owner.get("/api/account/totp").text, owner.get("/api/me").text, owner.get("/api/admin/admins").text,
              owner.get("/api/admin/audit").text, owner.post("/api/account/totp/setup", headers=H).text]
    bodies.append(owner.post("/api/account/totp/verify", json={"code": "x" * 40}, headers=H).text)  # 422
    rows = db.execute(text("SELECT t.recovery::text, encode(t.secret_enc, 'escape') FROM user_totp t")).all()
    journal = db.execute(text("SELECT coalesce(detail::text, '') FROM platform_audit_log")).all()
    hay = "\n".join(bodies + [str(x) for row in rows for x in row] + [j for (j,) in journal] + [caplog.text])
    assert secret not in hay and secret.lower() not in hay
    for c in plain + rec:
        assert c not in hay
    assert "x" * 40 not in hay


def test_a3_secret_bound_to_user_cannot_be_moved(owner, gw, db):
    """Шифртекст секрета, перенесенный в строку другого админа, не расшифровывается (AAD id человека)."""
    enroll(owner)
    staff = staff_user(gw, db)
    staff_secret, _ = enroll(staff)
    db.execute(text("UPDATE user_totp SET secret_enc = (SELECT secret_enc FROM user_totp t JOIN app_user u "
                    "ON u.id = t.user_id WHERE u.yandex_login = 'olga') WHERE user_id = "
                    "(SELECT id FROM app_user WHERE yandex_login = 'ivan')"))
    db.commit()
    second = new_session(gw)
    r = second.post("/api/account/totp/verify", json={"code": code_now(staff_secret, 1)}, headers=H)
    assert r.status_code == 503 and r.json() == {"error": "totp_unavailable"}


# ---- А4. Перебор кода ---------------------------------------------------------------------------------------------

def test_a4_lock_counter_escalates(owner, gw, db):
    """НАХОДКА: блокировка сбрасывает счетчик в 0, поэтому перебор бесконечен со скоростью 5 кодов на 15 минут
    (480 в сутки). Одна украденная сессия живет до 90 дней (ABSOLUTE_SESSION_DAYS): 43 200 попыток, вероятность
    угадать около 12% (окно 3 шага, 3/10^6 на попытку). NIST SP 800-63B 5.2.2: не больше 100 неудачных попыток
    подряд. Желаемое: после нескольких блокировок подряд без верного кода ввод закрыт надолго или до сброса."""
    secret, _ = enroll(owner)
    bad = bad_for(secret)
    attacker = new_session(gw)
    tries = 0
    for cycle in range(25):  # 125 неверных кодов подряд, без единого верного
        for _ in range(5):
            r = attacker.post("/api/account/totp/verify", json={"code": bad}, headers=H)
            tries += 1
            if r.status_code == 429 and r.json()["retry_after"] > 15 * 60:
                return  # блокировка выросла: защита есть
        db.execute(text("UPDATE user_totp SET locked_until = now() - interval '1 second'"))  # прошло 15 минут
        db.commit()
    locks = db.scalar(select(text("count(*)")).select_from(PlatformAuditLog)
                      .where(PlatformAuditLog.action == "admin.mfa_locked"))
    pytest.fail("%d неверных кодов подряд, %d блокировок по 15 минут, перебор не остановлен" % (tries, locks))


def test_a4_brute_force_math():
    """Расчет к находке А4: вероятность угадать за 90 дней одной сессией при 5 попытках на 15 минут."""
    per_try = 3 / 10 ** totp.DIGITS
    tries = 5 * (24 * 60 // 15) * 90
    p = 1 - (1 - per_try) ** tries
    assert 0.11 < p < 0.13, p


def test_a4_recovery_shares_counter(owner, gw, db):
    _, codes = enroll(owner)
    second = new_session(gw)
    for _ in range(5):
        r = second.post("/api/account/totp/verify", json={"code": "abcdefghjk"}, headers=H)
    assert r.status_code == 429
    r = second.post("/api/account/totp/verify", json={"code": codes[0]}, headers=H)
    assert r.status_code == 429


def test_a4_confirm_path_counts_failures(owner, gw, db):
    owner.post("/api/account/totp/setup", headers=H)
    for _ in range(5):
        r = owner.post("/api/account/totp/confirm", json={"code": "000000"}, headers=H)
    assert r.status_code == 429
    assert owner.post("/api/account/totp/setup", headers=H).status_code == 429 or \
        owner.post("/api/account/totp/confirm", json={"code": "000000"}, headers=H).status_code == 429


# ---- А5. Восстановление ------------------------------------------------------------------------------------------

def test_a5_reset_super_closes_all_and_old_secret_dead(owner, gw, db):
    from echo_api import totp_admin

    secret, codes = enroll(owner)
    other = new_session(gw)
    assert totp_admin.reset_super(db) == 0
    assert other.get("/api/me").status_code == 401
    fresh = new_session(gw)
    assert fresh.post("/api/account/totp/verify", json={"code": codes[1]}, headers=H).json()["error"] \
        == "totp_setup_required"


def test_a5_admin_cannot_reset_self_via_team(owner, gw, db):
    enroll(owner)
    staff = staff_user(gw, db)
    enroll(staff)
    staff_id = db.scalar(text("SELECT id FROM app_user WHERE yandex_login = 'olga'"))
    r = staff.post("/api/admin/admins/%s/totp/reset" % staff_id, headers=H)
    assert r.status_code == 403


def test_a5_reset_needs_fresh_code_of_super(owner, gw, db, monkeypatch):
    secret, _ = enroll(owner)
    staff = staff_user(gw, db)
    enroll(staff)
    staff_id = db.scalar(text("SELECT id FROM app_user WHERE yandex_login = 'olga'"))
    second = new_session(gw)  # сессия суперадмина без кода
    assert second.post("/api/admin/admins/%s/totp/reset" % staff_id, headers=H).json() == {"error": "totp_required"}
    age(db, 11, "mfa_at", user_id=db.scalar(text("SELECT id FROM app_user WHERE yandex_login = 'ivan'")))
    assert owner.post("/api/admin/admins/%s/totp/reset" % staff_id, headers=H).json() == {"error": "reauth_required"}


def test_a5_session_check_reads_db_each_request(owner, gw, db):
    """Состояние приложения читается из базы в каждом запросе: подключение в одной сессии сразу закрывает другую
    сессию без кода, удаление приложения в базе (сброс) сразу снимает требование кода (решение 93)."""
    second = new_session(gw)
    assert second.get("/api/admin/ai-keys").status_code == 200  # приложения нет: код не нужен
    enroll(owner)
    assert owner.get("/api/admin/ai-keys").status_code == 200
    assert second.get("/api/admin/ai-keys").json() == {"error": "totp_required"}
    db.execute(text("DELETE FROM user_totp"))
    db.commit()
    assert second.get("/api/admin/ai-keys").status_code == 200


def test_a5_mfa_module_unpatched_here():
    """Подмена из conftest в этом файле не действует (метка real_mfa)."""
    assert mfa.check_session.__module__ == "echo_api.mfa"
