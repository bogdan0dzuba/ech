"""Живость подключений Яндекса (Issue #111): статусы, плановое обновление, оповещения нам и гонки с «Отключить»."""
import io
import logging
import threading
import time
import urllib.error
from datetime import timedelta
from unittest import mock

import pytest
from helpers import ORIGIN, TOKEN, sign_in
from sqlalchemy import select, text, update

from echo_api import alerts, crypto, token_health
from echo_api import connections as conn_svc
from echo_api import yandex_oauth as y
from echo_api.database import session_factory
from echo_api.models import Client, Connection, now

H = {"Origin": ORIGIN}
DAY = 86400


class CheckApi:
    """Поддельные Метрика и Вебмастер для проверки живости: ответ задается функцией от токена."""

    def __init__(self):
        self.seen = []
        self.answer = lambda token: "ok"

    def check(self, token):
        self.seen.append(token)
        return self.answer(token)


class Notes:
    def __init__(self, ok=True):
        self.sent, self.ok = [], ok

    def __call__(self, message):
        self.sent.append(message)
        return self.ok


def other_session():
    return session_factory()()


def run(gw, api, notes=None):
    return token_health.run(session_factory(), gw, api, notes or Notes())


def conn_row(db) -> Connection:
    c = db.scalar(select(Connection))
    db.refresh(c)
    return c


def set_row(db, **values):
    db.execute(update(Connection).values(**values))
    db.commit()


def decrypt_access(c):
    return crypto.decrypt(c.access_token_enc, c.client_id, "yandex", "access")


def refresh_with(gw, fn):
    """Подменить обновление токена у поддельного шлюза, считая вызовы."""
    gw.refreshed = 0

    def call(token):
        gw.refreshed += 1
        return fn(token)

    gw.refresh = call


def fresh(token="NEW-ACCESS-TOKEN", days=365):
    return lambda _: y.Tokens(token, "NEW-REFRESH-TOKEN", int(time.time()) + days * DAY, None)


def fail(exc):
    def raise_(_):
        raise exc

    return raise_


@pytest.fixture
def api():
    return CheckApi()


# ---- статусы и плановое обновление ----------------------------------------------------------------

def test_healthy_connection_is_checked_without_refresh(web, db, gw, api):
    sign_in(web)
    refresh_with(gw, fresh())
    notes = Notes()
    counts = run(gw, api, notes)
    c = conn_row(db)
    assert counts["ok"] == 1 and gw.refreshed == 0 and api.seen == [TOKEN]
    assert c.status == "active" and c.check_result == "ok" and c.checked_at is not None and c.check_failures == 0
    assert notes.sent == []


def test_token_expiring_within_30_days_is_refreshed(web, db, gw, api):
    sign_in(web)
    set_row(db, expires_at=now() + timedelta(days=20))
    refresh_with(gw, fresh())
    counts = run(gw, api)
    c = conn_row(db)
    assert counts["ok"] == 1 and gw.refreshed == 1 and api.seen == ["NEW-ACCESS-TOKEN"]
    assert decrypt_access(c) == "NEW-ACCESS-TOKEN" and c.expires_at > now() + timedelta(days=300)


def test_token_not_refreshed_for_90_days_is_refreshed(web, db, gw, api):
    sign_in(web)
    set_row(db, refreshed_at=now() - timedelta(days=91))
    refresh_with(gw, fresh())
    run(gw, api)
    c = conn_row(db)
    assert gw.refreshed == 1 and c.refreshed_at > now() - timedelta(minutes=1)
    run(gw, api)
    assert gw.refreshed == 1  # следующий прогон не обновляет снова


def test_expiry_not_extended_alerts_us_once(web, db, gw, api):
    sign_in(web)
    set_row(db, expires_at=now() + timedelta(days=10))
    refresh_with(gw, fresh(days=10))  # Яндекс вернул токен с тем же коротким сроком
    notes = Notes()
    assert run(gw, api, notes)["expiring"] == 1
    assert len(notes.sent) == 1 and "истекает (через" in notes.sent[0]
    run(gw, api, notes)
    assert len(notes.sent) == 1  # один сбой = одно оповещение
    assert conn_row(db).status == "active"  # токен еще работает: клиента не трогаем


def test_refresh_rejected_marks_needs_action_and_shows_banner(web, db, gw, api):
    sign_in(web)
    set_row(db, expires_at=now() - timedelta(minutes=1))  # срок вышел: отказ в обновлении сразу «нужно действие»
    refresh_with(gw, fail(y.OAuthRejected("Яндекс OAuth HTTP 400 invalid_grant")))
    notes = Notes()
    assert run(gw, api, notes)["needs_action"] == 1
    c = conn_row(db)
    assert c.status == "needs_action" and c.reason == "refresh_rejected"
    assert c.access_token_enc is not None  # данные не стираются, стирает только «Отключить»
    me = web.get("/api/me").json()["connections"][0]
    assert me["status"] == "action_required" and me["reason"] == "refresh_rejected"
    assert len(notes.sent) == 1 and "нужно действие" in notes.sent[0] and "Подключить заново" in notes.sent[0]
    run(gw, api, notes)
    assert len(notes.sent) == 1 and api.seen == []  # в Яндекс по «нужно действие» не ходим, повторно не сообщаем


def test_api_rejection_retries_with_refreshed_token_first(web, db, gw, api):
    sign_in(web)
    refresh_with(gw, fresh())
    api.answer = lambda token: "token_rejected" if token == TOKEN else "ok"
    assert run(gw, api)["ok"] == 1
    c = conn_row(db)
    assert gw.refreshed == 1 and api.seen == [TOKEN, "NEW-ACCESS-TOKEN"] and c.status == "active"


def test_api_rejection_after_refresh_marks_needs_action(web, db, gw, api):
    sign_in(web)
    refresh_with(gw, fresh())
    api.answer = lambda token: "token_rejected"
    assert run(gw, api)["needs_action"] == 1
    c = conn_row(db)
    assert c.status == "needs_action" and c.reason == "api_rejected" and gw.refreshed == 1


def test_temporary_failure_keeps_status_and_alerts_after_three_runs(web, db, gw, api):
    sign_in(web)
    api.answer = lambda token: "unavailable"
    notes = Notes()
    for _ in range(2):
        assert run(gw, api, notes)["unavailable"] == 1
    assert notes.sent == [] and conn_row(db).check_failures == 2
    run(gw, api, notes)
    run(gw, api, notes)
    assert len(notes.sent) == 1 and "3 раз подряд" in notes.sent[0]
    c = conn_row(db)
    assert c.status == "active" and c.reason is None and c.check_failures == 4
    api.answer = lambda token: "ok"
    run(gw, api, notes)
    assert len(notes.sent) == 2 and "снова в порядке" in notes.sent[1] and conn_row(db).check_failures == 0


def test_temporary_refresh_failure_keeps_status(web, db, gw, api):
    sign_in(web)
    set_row(db, expires_at=now() + timedelta(days=5))
    refresh_with(gw, fail(y.OAuthError("Яндекс OAuth HTTP 503")))
    assert run(gw, api)["unavailable"] == 1
    c = conn_row(db)
    assert c.status == "active" and decrypt_access(c) == TOKEN


def test_app_rejected_is_our_problem_not_clients(web, db, gw, api):
    sign_in(web)
    set_row(db, expires_at=now() + timedelta(days=5))
    refresh_with(gw, fail(y.AppRejected("Яндекс OAuth HTTP 401 invalid_client")))
    notes = Notes()
    for _ in range(4):
        assert run(gw, api, notes)["app_rejected"] == 1
    c = conn_row(db)
    assert c.status == "active" and c.check_failures == 0  # клиента не просим переподключаться
    assert all("отклоняет наше приложение" in m for m in notes.sent)
    set_row(db, expires_at=now() - timedelta(minutes=1))  # поиск счетчиков обновляет только просроченный токен
    r = web.post("/api/connections/yandex/discover", headers=H)
    assert r.status_code == 503 and r.json() == {"error": "yandex_unavailable"}


def test_unreadable_token_is_reported_without_status_change(web, db, gw, api, monkeypatch):
    sign_in(web)
    monkeypatch.setenv("TOKEN_ENC_KEY", "B" * 43)  # другой ключ: токен не расшифровывается
    notes = Notes()
    assert run(gw, api, notes)["unreadable"] == 1
    assert conn_row(db).status == "active" and "не расшифровывается" in notes.sent[0]


def test_missing_key_stops_the_run(web, db, gw, api, monkeypatch):
    sign_in(web)
    monkeypatch.delenv("TOKEN_ENC_KEY")
    notes = Notes()
    counts = run(gw, api, notes)
    assert counts["key_unavailable"] == 1 and "ключ шифрования" in notes.sent[0]
    assert conn_row(db).status == "active" and conn_row(db).checked_at is None


def test_needs_action_from_discover_is_reported(web, db, gw):
    from echo_api.main import app
    from echo_api.yandex_api import ApiError, get_api

    class Rejecting:
        def metrika_counters(self, token):
            raise ApiError("token_rejected")

        def webmaster_hosts(self, token):
            return []

    app.dependency_overrides[get_api] = lambda: Rejecting()
    sign_in(web)
    web.post("/api/connections/yandex/discover", headers=H)
    c = conn_row(db)
    assert c.status == "needs_action" and c.reason == "api_rejected"
    notes = Notes()
    run(gw, CheckApi(), notes)
    assert len(notes.sent) == 1 and "Метрика или Вебмастер отклоняют токен" in notes.sent[0]


def test_alert_is_resent_when_telegram_did_not_accept(web, db, gw, api):
    sign_in(web)
    set_row(db, status="needs_action", reason="scopes_missing")
    down = Notes(ok=False)
    assert run(gw, api, down)["alert_failed"] == 1
    assert conn_row(db).alert_kind is None
    up = Notes()
    run(gw, api, up)
    assert len(up.sent) == 1 and conn_row(db).alert_kind == "needs_action"


def test_alerts_have_slug_but_no_tokens_or_logins(web, db, gw, api):
    sign_in(web)
    refresh_with(gw, fail(y.OAuthRejected("x")))
    set_row(db, expires_at=now() + timedelta(days=5))
    notes = Notes()
    run(gw, api, notes)
    slug = db.scalar(select(Client.slug))
    assert slug in notes.sent[0]
    for secret in (TOKEN, "REFRESH-TOKEN-456", "ivan", "Иван"):
        assert secret not in notes.sent[0]


def test_one_message_per_run_for_many_clients(web, db, gw, api):
    sign_in(web)
    client_id = db.scalar(select(Connection.client_id))
    for i in range(3):  # еще три клиента с тем же отказом
        cid = db.scalar(text("INSERT INTO client (id, name, slug, created_at) "
                             "VALUES (gen_random_uuid(), 'x', :s, now()) RETURNING id"), {"s": "c-test%d" % i})
        db.execute(text("INSERT INTO connection (id, client_id, provider, provider_uid, scopes, status, reason, "
                        "check_failures, created_at, updated_at) VALUES (gen_random_uuid(), :c, 'yandex', '1', '', "
                        "'needs_action', 'refresh_rejected', 0, now(), now())"), {"c": cid})
    db.commit()
    set_row(db, status="needs_action", reason="refresh_rejected")
    notes = Notes()
    run(gw, api, notes)
    assert len(notes.sent) == 1 and notes.sent[0].count("\n- ") == 4
    assert client_id is not None


# ---- гонки с «Отключить», повторным подключением и вторым прогоном ---------------------------------

def test_revoke_during_check_stays_revoked(web, db, gw, api):
    sign_in(web)
    client_id = db.scalar(select(Connection.client_id))
    refresh_with(gw, fresh())

    def revoke_then_reject(token):
        with other_session() as second:  # «Отключить» нажато, пока идет запрос к Метрике
            assert conn_svc.revoke(second, client_id)
        return "token_rejected"

    api.answer = revoke_then_reject
    notes = Notes()
    assert run(gw, api, notes)["revoked"] == 1
    c = conn_row(db)
    assert c.status == "revoked" and c.access_token_enc is None and c.refresh_token_enc is None
    assert gw.refreshed == 0 and c.checked_at is None and notes.sent == []
    web.post("/auth/logout", headers=H)
    sign_in(web)  # следующий вход не оживляет отозванное
    assert conn_row(db).status == "revoked"


def test_reconnect_during_check_keeps_fresh_token(web, db, gw, api):
    """Последний победитель не затирает свежий токен: отказ по старому токену не трогает новый."""
    sign_in(web)
    c = conn_row(db)
    refresh_with(gw, fresh())

    def reconnect_then_reject(token):
        if token == TOKEN:
            with other_session() as second:  # клиент подключился заново, пока шла проверка
                conn_svc.save_tokens(second, c.client_id, c.created_by, c.provider_uid,
                                     y.Tokens("RECONNECTED", "R2", int(time.time()) + 365 * DAY, None))
            return "token_rejected"
        return "ok"

    api.answer = reconnect_then_reject
    assert run(gw, api)["ok"] == 1
    c = conn_row(db)
    assert c.status == "active" and decrypt_access(c) == "RECONNECTED"
    assert gw.refreshed == 0 and api.seen == [TOKEN, "RECONNECTED"]  # refresh не потрачен, проверен новый токен


def test_mark_needs_action_skips_replaced_token(web, db, gw):
    sign_in(web)
    c = conn_row(db)  # объект со старым токеном
    with other_session() as second:
        conn_svc.save_tokens(second, c.client_id, c.created_by, c.provider_uid,
                             y.Tokens("RECONNECTED", "R2", 9999999999, None))
    assert conn_svc.mark_needs_action(db, c, "api_rejected", used=c.access_token_enc) is False
    c = conn_row(db)
    assert c.status == "active" and decrypt_access(c) == "RECONNECTED"


def test_revoke_waits_for_refresh_and_erases_new_tokens(web, db, gw, api):
    sign_in(web)
    client_id = db.scalar(select(Connection.client_id))
    set_row(db, expires_at=now() + timedelta(days=5))
    inside, release = threading.Event(), threading.Event()

    def slow(token):
        inside.set()
        assert release.wait(10)
        return fresh()(token)

    refresh_with(gw, slow)
    done = {}
    job = threading.Thread(target=lambda: done.setdefault("counts", run(gw, api)))
    job.start()
    assert inside.wait(10)  # проверка держит строку под блокировкой и ждет Яндекс

    def revoke():
        with other_session() as second:
            done["revoked"] = conn_svc.revoke(second, client_id)

    stopper = threading.Thread(target=revoke)
    stopper.start()
    release.set()
    job.join(10)
    stopper.join(10)
    assert done["revoked"] is True
    c = conn_row(db)
    assert c.status == "revoked" and c.access_token_enc is None and c.refresh_token_enc is None


def test_parallel_refresh_spends_refresh_token_once(web, db, gw, api):
    sign_in(web)
    set_row(db, expires_at=now() + timedelta(days=5))
    refresh_with(gw, fresh())
    conn_id = db.scalar(select(Connection.id))
    errors = []

    def one():
        try:
            with other_session() as s:
                token_health.check_one(s, conn_id, gw, api)
        except Exception as e:  # pragma: no cover - для сообщения теста
            errors.append(e)

    threads = [threading.Thread(target=one) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert errors == [] and gw.refreshed == 1
    assert decrypt_access(conn_row(db)) == "NEW-ACCESS-TOKEN"


def test_second_run_is_refused_while_first_holds_lock(web, db, gw, api):
    sign_in(web)
    engine = session_factory().kw["bind"]
    with engine.connect() as holder:
        assert holder.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": token_health.LOCK_KEY})
        assert run(gw, api) == {"busy": 1} and api.seen == []
        holder.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": token_health.LOCK_KEY})
        holder.commit()
    assert run(gw, api)["ok"] == 1


def test_revoked_connection_is_not_checked(web, db, gw, api):
    sign_in(web)
    web.delete("/api/connections/yandex", headers=H)
    assert run(gw, api) == {} and api.seen == []


def test_revoke_is_one_update_against_stale_object(web, db, gw):
    """«Отключить» стирает токены, даже если в памяти устаревший объект без refresh-токена."""
    sign_in(web)
    c = conn_row(db)
    set_row(db, refresh_token_enc=None)
    stale = db.get(Connection, c.id, populate_existing=True)
    assert stale.refresh_token_enc is None
    with other_session() as second:  # после загрузки объекта другой процесс записал новый refresh-токен
        row = second.get(Connection, c.id)
        row.refresh_token_enc = crypto.encrypt("LATE", c.client_id, "yandex", "refresh")
        second.commit()
    assert conn_svc.revoke(db, c.client_id) is True
    c = conn_row(db)
    assert c.status == "revoked" and c.refresh_token_enc is None and c.access_token_enc is None
    assert conn_svc.revoke(db, c.client_id) is False  # повтор безопасен


def test_reconnect_clears_reason(web, db, gw):
    sign_in(web)
    set_row(db, status="needs_action", reason="refresh_rejected")
    c = conn_row(db)
    conn_svc.save_tokens(db, c.client_id, c.created_by, c.provider_uid, y.Tokens("A", "R", 9999999999, None))
    c = conn_row(db)
    assert c.status == "active" and c.reason is None
    assert web.get("/api/me").json()["connections"][0]["reason"] is None


# ---- ошибки Яндекс OAuth и оповещения --------------------------------------------------------------

def _http_error(code, body):
    return urllib.error.HTTPError(y.TOKEN_URL, code, "x", {}, io.BytesIO(body))


@pytest.mark.parametrize(
    "code, body, exc",
    [
        (400, b'{"error": "invalid_grant", "error_description": "expired"}', y.OAuthRejected),
        (400, b'{"error": "invalid_client"}', y.AppRejected),
        (401, b'{"error": "unauthorized_client"}', y.AppRejected),
        (400, b'{"error": "invalid_request"}', y.OAuthError),
        (400, b"<html>bad gateway</html>", y.OAuthError),
        (503, b'{"error": "invalid_grant"}', y.OAuthError),
    ],
)
def test_oauth_errors_are_classified_by_error_code(env, code, body, exc):
    with mock.patch("urllib.request.urlopen", side_effect=_http_error(code, body)):
        with pytest.raises(y.OAuthError) as e:
            y.refresh("SECRET-REFRESH")
    assert type(e.value) is exc
    assert "SECRET-REFRESH" not in str(e.value) and "expired" not in str(e.value)


def test_refresh_uses_short_timeout(env):
    seen = {}

    def fake(req, timeout):
        seen["timeout"] = timeout
        raise urllib.error.URLError("x")

    with mock.patch("urllib.request.urlopen", side_effect=fake), pytest.raises(y.OAuthError):
        y.refresh("R")
    assert seen["timeout"] == y.REFRESH_TIMEOUT


BOT = "123456:" + "A" * 35


class FakeTelegram:
    def __init__(self, reply):
        self.reply, self.calls = reply, []

    def __call__(self):  # api_provider: возвращает «клиент» Telegram
        return self

    def send_message(self, chat_id, text):
        self.calls.append((chat_id, text))
        return self.reply


def test_alert_without_settings_is_logged_not_sent(monkeypatch, caplog):
    from echo_api.telegram_publisher import OK, Reply

    monkeypatch.delenv("TELEGRAM_ALERT_CHAT_ID", raising=False)
    tg = FakeTelegram(Reply(OK))
    with caplog.at_level(logging.WARNING):
        assert alerts.send("текст", api_provider=tg) is False
    assert tg.calls == [] and "TELEGRAM_ALERT_CHAT_ID" in caplog.text
    monkeypatch.setenv("TELEGRAM_ALERT_CHAT_ID", "12 45; drop")  # неверный чат не уходит в запрос
    assert alerts.send("текст", api_provider=tg) is False and tg.calls == []


def test_alert_without_bot_in_cabinet_is_logged_not_sent(db, monkeypatch, caplog):
    monkeypatch.setenv("TELEGRAM_ALERT_CHAT_ID", "-100123")
    with caplog.at_level(logging.WARNING):
        assert alerts.send("текст") is False  # токена в платформенных секретах нет, сети нет
    assert "не введен в кабинете" in caplog.text


def test_alert_provider_failure_is_logged_without_token(monkeypatch, caplog):
    monkeypatch.setenv("TELEGRAM_ALERT_CHAT_ID", "-100123")

    def broken():
        raise RuntimeError("ключ шифрования недоступен " + BOT)

    with caplog.at_level(logging.WARNING):
        assert alerts.send("текст", api_provider=broken) is False
    assert "RuntimeError" in caplog.text and BOT not in caplog.text and "A" * 35 not in caplog.text


def test_alert_uses_cabinet_token_and_sends_to_owner_chat(db, tg, monkeypatch):
    from notify_support import configure_bot

    configure_bot(db, tg)  # токен введен в «админке»: platform_secret, зашифрован
    tg.calls.clear()
    monkeypatch.setenv("TELEGRAM_ALERT_CHAT_ID", "-100123")
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)  # из окружения токен не берется
    assert alerts.send("x" * 5000, api_provider=lambda: alerts.cabinet_api(tg.transport)) is True
    sent = tg.sent()
    assert len(sent) == 1 and sent[0]["chat_id"] == "-100123" and sent[0]["text"] == "x" * alerts.MAX_TEXT


def test_alert_failure_does_not_log_bot_token(monkeypatch, caplog):
    from echo_api.telegram_publisher import TelegramApi, TelegramConfig

    monkeypatch.setenv("TELEGRAM_ALERT_CHAT_ID", "-100123")

    def transport(path, body):
        raise OSError("failed " + path)  # в тексте исключения адрес с токеном

    with caplog.at_level(logging.ERROR):
        assert alerts.send("текст", api_provider=lambda: TelegramApi(TelegramConfig(BOT), transport)) is False
    assert BOT not in caplog.text and "A" * 35 not in caplog.text


def test_alert_rejected_by_telegram_returns_false(monkeypatch):
    from echo_api.telegram_publisher import REJECTED, Reply

    monkeypatch.setenv("TELEGRAM_ALERT_CHAT_ID", "-100123")
    assert alerts.send("x", api_provider=FakeTelegram(Reply(REJECTED, code=403, reason="нет прав"))) is False


def test_yandex_api_check_reports_worst_state():
    from echo_api.yandex_api import ApiError, YandexApi

    def get(answers):
        def call(url, headers):
            value = answers[url]
            if value != "ok":
                raise ApiError(value)
            return {}

        return call

    from echo_api.yandex_api import METRIKA_PING, WEBMASTER_USER

    assert YandexApi(get({METRIKA_PING: "ok", WEBMASTER_USER: "ok"})).check("t") == "ok"
    assert YandexApi(get({METRIKA_PING: "unavailable", WEBMASTER_USER: "ok"})).check("t") == "unavailable"
    worst = YandexApi(get({METRIKA_PING: "unavailable", WEBMASTER_USER: "token_rejected"}))
    assert worst.check("t") == "token_rejected"


def test_reconnect_during_discover_keeps_fresh_token(web, db, gw):
    """Поиск счетчиков: отказ по старому токену не помечает мертвым токен, выданный при повторном подключении."""
    from echo_api.main import app
    from echo_api.yandex_api import ApiError, get_api

    sign_in(web)
    c = conn_row(db)

    class ReconnectWhileAsking:
        def metrika_counters(self, token):
            with other_session() as second:
                conn_svc.save_tokens(second, c.client_id, c.created_by, c.provider_uid,
                                     y.Tokens("RECONNECTED", "R2", 9999999999, None))
            raise ApiError("token_rejected")

        def webmaster_hosts(self, token):
            return []

    app.dependency_overrides[get_api] = lambda: ReconnectWhileAsking()
    web.post("/api/connections/yandex/discover", headers=H)
    c = conn_row(db)
    assert c.status == "active" and decrypt_access(c) == "RECONNECTED"


# ---- замечания /code-review ------------------------------------------------------------------------

def test_no_refresh_token_does_not_break_working_connection(web, db, gw, api):
    """Работающий токен без refresh-токена не уходит в «нужно действие» плановым обновлением; нам «истекает»."""
    sign_in(web)
    set_row(db, refresh_token_enc=None, refreshed_at=now() - timedelta(days=200), expires_at=now() + timedelta(days=20))
    refresh_with(gw, fresh())
    notes = Notes()
    assert run(gw, api, notes)["expiring"] == 1
    c = conn_row(db)
    assert c.status == "active" and gw.refreshed == 0 and "нет refresh-токена" in notes.sent[0]
    set_row(db, expires_at=now() + timedelta(days=200))
    assert run(gw, api)["ok"] == 1 and conn_row(db).status == "active"


def test_unknown_expiry_is_no_data_not_zero(web, db, gw, api):
    sign_in(web)
    c = conn_row(db)
    with other_session() as s:
        assert token_health.decide(s, c.id, token_health.Result("expiring"))[0].count("срок: нет данных") == 1


def test_our_code_error_is_reported_as_ours(web, db, gw, api):
    sign_in(web)

    def boom(token):
        raise TypeError("ошибка в коде")

    api.answer = boom
    notes = Notes()
    assert run(gw, api, notes)["error"] == 1
    assert "ошибка в нашем коде" in notes.sent[0] and conn_row(db).check_failures == 0


def test_reconnect_resets_alert_so_next_failure_is_reported(web, db, gw, api):
    sign_in(web)
    set_row(db, status="needs_action", reason="refresh_rejected")
    notes = Notes()
    run(gw, api, notes)
    c = conn_row(db)
    assert c.alert_kind == "needs_action"
    conn_svc.save_tokens(db, c.client_id, c.created_by, c.provider_uid, y.Tokens("A2", "R2", 9999999999, None))
    assert conn_row(db).alert_kind is None
    set_row(db, status="needs_action", reason="api_rejected")  # новый сбой до следующего прогона
    run(gw, api, notes)
    assert len(notes.sent) == 2 and "Метрика или Вебмастер" in notes.sent[1]


def test_long_alert_fits_and_unsent_lines_wait_for_next_run(web, db, gw, api):
    sign_in(web)
    for i in range(60):
        cid = db.scalar(text("INSERT INTO client (id, name, slug, created_at) "
                             "VALUES (gen_random_uuid(), 'x', :s, now()) RETURNING id"), {"s": "c-many%02d" % i})
        db.execute(text("INSERT INTO connection (id, client_id, provider, provider_uid, scopes, status, reason, "
                        "check_failures, created_at, updated_at) VALUES (gen_random_uuid(), :c, 'yandex', '1', '', "
                        "'needs_action', 'refresh_rejected', 0, now(), now())"), {"c": cid})
    db.commit()
    notes = Notes()
    run(gw, api, notes)
    first = notes.sent[0]
    assert len(first) <= alerts.MAX_TEXT and "придут в следующий прогон" in first
    named = first.count("\nc-many")
    marked = db.scalar(text("SELECT count(*) FROM connection WHERE alert_kind = 'needs_action'"))
    assert marked == named  # отмечены только названные в сообщении
    run(gw, api, notes)
    assert sum(m.count("\nc-many") for m in notes.sent) >= named + 1


def test_discover_retries_with_refreshed_token_before_marking(web, db, gw):
    from echo_api.main import app
    from echo_api.yandex_api import ApiError, get_api

    class OldTokenRejected:
        def metrika_counters(self, token):
            if token == TOKEN:
                raise ApiError("token_rejected")
            return []

        def webmaster_hosts(self, token):
            return []

    app.dependency_overrides[get_api] = lambda: OldTokenRejected()
    sign_in(web)
    refresh_with(gw, fresh())
    r = web.post("/api/connections/yandex/discover", headers=H)
    assert r.status_code == 200 and r.json()["metrika"]["status"] == "none"
    c = conn_row(db)
    assert c.status == "active" and gw.refreshed == 1 and decrypt_access(c) == "NEW-ACCESS-TOKEN"


def test_refresh_with_fewer_scopes_keeps_new_tokens(web, db, gw, api):
    """Ответ на обновление с урезанными правами не отбрасывается: Яндекс мог уже сменить refresh-токен."""
    sign_in(web)
    set_row(db, expires_at=now() + timedelta(days=5))
    refresh_with(gw, lambda _: y.Tokens("NARROW", "R-NARROW", int(time.time()) + 365 * DAY, "login:info metrika:read"))
    run(gw, api)
    c = conn_row(db)
    assert c.status == "needs_action" and c.reason == "scopes_missing" and decrypt_access(c) == "NARROW"
    assert crypto.decrypt(c.refresh_token_enc, c.client_id, "yandex", "refresh") == "R-NARROW"


def test_yandex_refresh_does_not_drop_tokens_on_scope_check(env):
    reply = {"access_token": "a", "refresh_token": "r", "expires_in": 10, "scope": "login:info"}
    tokens = y.refresh("old", post=lambda u, d, h: reply, now=0)
    assert tokens.access_token == "a" and tokens.scope == "login:info"


def _extra_active_clients(db, n, prefix="c-mass"):
    from echo_api import crypto as cr

    for i in range(n):
        cid = db.scalar(text("INSERT INTO client (id, name, slug, created_at) "
                             "VALUES (gen_random_uuid(), 'x', :s, now()) RETURNING id"), {"s": "%s%d" % (prefix, i)})
        db.execute(text("INSERT INTO connection (id, client_id, provider, provider_uid, scopes, status, "
                        "check_failures, access_token_enc, refresh_token_enc, expires_at, refreshed_at, created_at, "
                        "updated_at) VALUES (gen_random_uuid(), :c, 'yandex', '1', '', 'active', 0, :a, :r, "
                        "now() + interval '300 days', now(), now(), now())"),
                   {"c": cid, "a": cr.encrypt("TOK%d" % i, cid, "yandex", "access"),
                    "r": cr.encrypt("REF%d" % i, cid, "yandex", "refresh")})
    db.commit()


def test_mass_api_rejection_does_not_touch_clients(web, db, gw, api):
    """Метрика отказала всем сразу (сбой у нас): статусы не меняются, нам одна строка."""
    sign_in(web)
    _extra_active_clients(db, 3)
    refresh_with(gw, fresh())
    api.answer = lambda token: "token_rejected"
    notes = Notes()
    counts = run(gw, api, notes)
    assert counts["api_rejected_held"] == 4 and counts["needs_action"] == 0
    assert db.scalar(text("SELECT count(*) FROM connection WHERE status = 'active'")) == 4
    assert "у 4 из 4" in notes.sent[0]


def test_single_api_rejection_among_many_is_marked(web, db, gw, api):
    sign_in(web)
    _extra_active_clients(db, 3)
    refresh_with(gw, fresh())
    api.answer = lambda token: "token_rejected" if token in (TOKEN, "NEW-ACCESS-TOKEN") else "ok"
    counts = run(gw, api)
    assert counts["needs_action"] == 1 and counts["ok"] == 3
    assert db.scalar(text("SELECT count(*) FROM connection WHERE status = 'needs_action'")) == 1


# ---- проверка 1 и 2 PR 135 ----------------------------------------------------------------------------

def test_reconnect_inside_notify_does_not_hide_next_failure(web, db, gw, api):
    """Отметка старого сбоя не ложится на новое подключение, сделанное, пока уходило сообщение."""
    sign_in(web)
    set_row(db, status="needs_action", reason="refresh_rejected")
    c = conn_row(db)

    class ReconnectWhileSending(Notes):
        def __call__(self, message):
            if not self.sent:
                with other_session() as second:
                    conn_svc.save_tokens(second, c.client_id, c.created_by, c.provider_uid,
                                         y.Tokens("A2", "R2", 9999999999, None))
            return super().__call__(message)

    notes = ReconnectWhileSending()
    run(gw, api, notes)
    c = conn_row(db)
    assert c.status == "active" and c.alert_kind is None
    set_row(db, status="needs_action", reason="refresh_rejected")  # новое подключение отвалилось
    run(gw, api, notes)
    assert len(notes.sent) == 2


def test_revoke_inside_notify_leaves_no_mark(web, db, gw, api):
    sign_in(web)
    set_row(db, status="needs_action", reason="refresh_rejected")
    client_id = db.scalar(select(Connection.client_id))

    class RevokeWhileSending(Notes):
        def __call__(self, message):
            with other_session() as second:
                conn_svc.revoke(second, client_id)
            return super().__call__(message)

    run(gw, api, RevokeWhileSending())
    c = conn_row(db)
    assert c.status == "revoked" and c.alert_kind is None


def test_planned_refresh_rejected_but_token_works_keeps_status(web, db, gw, api):
    """Ответ прошлого обновления мог потеряться: токен жив, клиента не трогаем, нам «Яндекс отклонил»."""
    sign_in(web)
    set_row(db, refreshed_at=now() - timedelta(days=91), expires_at=now() + timedelta(days=200))
    refresh_with(gw, fail(y.OAuthRejected("Яндекс OAuth HTTP 400 invalid_grant")))
    notes = Notes()
    assert run(gw, api, notes)["refresh_lost"] == 1
    c = conn_row(db)
    assert c.status == "active" and c.reason is None and "токен пока работает" in notes.sent[0]
    assert "осталось 199 дн." in notes.sent[0] or "осталось 200 дн." in notes.sent[0]


def test_planned_refresh_rejected_and_token_dead_is_needs_action(web, db, gw, api):
    sign_in(web)
    set_row(db, refreshed_at=now() - timedelta(days=91))
    refresh_with(gw, fail(y.OAuthRejected("Яндекс OAuth HTTP 400 invalid_grant")))
    api.answer = lambda token: "token_rejected"
    assert run(gw, api)["needs_action"] == 1
    c = conn_row(db)
    assert c.status == "needs_action" and c.reason == "refresh_rejected"


def test_expired_token_refresh_rejected_is_needs_action_directly(web, db, gw, api):
    sign_in(web)
    set_row(db, expires_at=now() - timedelta(minutes=5))
    refresh_with(gw, fail(y.OAuthRejected("x")))
    assert run(gw, api)["needs_action"] == 1 and api.seen == []


def test_run_deadline_stops_and_reports(web, db, gw, api, monkeypatch):
    sign_in(web)
    _extra_active_clients(db, 2, prefix="c-slow")
    monkeypatch.setattr(token_health, "RUN_DEADLINE", -1)  # срок уже вышел: ни одного вызова Яндекса
    notes = Notes()
    counts = run(gw, api, notes)
    assert counts["not_checked"] == 3 and api.seen == [] and "остановлен по сроку" in notes.sent[0]


def test_least_recently_checked_go_first(web, db, gw, api):
    sign_in(web)
    _extra_active_clients(db, 1, prefix="c-never")
    set_row(db, checked_at=now())  # обе строки проверены сейчас
    db.execute(text("UPDATE connection SET checked_at = NULL WHERE client_id = "
                    "(SELECT id FROM client WHERE slug = 'c-never0')"))
    db.commit()
    run(gw, api)
    assert api.seen[0] == "TOK0"


def test_crash_is_reported(monkeypatch):
    sent = []
    monkeypatch.setattr(token_health.alerts, "send", lambda text: sent.append(text) or True)

    def boom(*a, **k):
        raise OSError("база недоступна")

    monkeypatch.setattr(token_health, "run", boom)
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://nobody@127.0.0.1:1/none")
    assert token_health.main() == 1 and "упала (OSError)" in sent[0]


def test_webmaster_calls_use_new_mark_contract():
    """PR 128 + PR 135: вызов без шифртекста отвергнутого токена ловится тестом, а не ошибкой 500 на проде."""
    import inspect

    from echo_api import webmaster_routes

    src = inspect.getsource(webmaster_routes)
    assert "mark_needs_action(db, conn)" not in src and "access_token(" not in src


def test_unexpected_errors_never_put_token_values_in_log_or_output(web, db, gw, api, caplog, capsys):
    """Issue #111 и #114: даже если исключение несет значение токена (чужой код, ответ Яндекса), ни журнал, ни вывод
    прогона, ни сообщение нам его не содержат; прогон идет дальше и ставит «ошибка», а не меняет статус клиента."""
    sign_in(web)
    refresh_with(gw, fresh())
    notes = Notes()

    def boom(token):
        raise RuntimeError("Bearer %s REFRESH-TOKEN-456 NEW-ACCESS-TOKEN" % token)

    api.answer = boom
    with caplog.at_level(logging.DEBUG):
        counts = run(gw, api, notes)
    out = capsys.readouterr()
    assert counts["error"] == 1
    for place in (caplog.text, out.out, out.err, " ".join(notes.sent)):
        assert TOKEN not in place and "REFRESH-TOKEN" not in place and "NEW-ACCESS-TOKEN" not in place
    assert conn_row(db).status == "active"


def test_quiet_mark_alone_sends_no_message(web, db, gw, api, monkeypatch):
    """Клиент отключил доступ во время прогона: отметка снимается молча, пустое сообщение не уходит."""
    sign_in(web)
    monkeypatch.setattr(token_health, "decide", lambda *a: ("", None, None, None))
    notes = Notes()
    run(gw, api, notes)
    assert notes.sent == []
