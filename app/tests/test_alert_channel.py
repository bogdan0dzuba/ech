"""Запасной канал оповещений без базы и ключа, оповещение о 500 и код выхода echo-notify (Issue #628)."""
import asyncio
import os
import stat

import pytest
from fastapi.testclient import TestClient
from helpers import sign_in
from notify_support import HEADERS, TOKEN, post_update, private_msg

from echo_api import admin_routes, alert_channel, alerts, api_errors, main
from echo_api.database import session_factory
from echo_api.notify import sender, team

CHAT = "-1001234567890"


@pytest.fixture(autouse=True)
def no_env_chat(monkeypatch):
    monkeypatch.delenv("TELEGRAM_ALERT_CHAT_ID", raising=False)


def test_write_is_private_and_strict():
    assert alert_channel.write(TOKEN, CHAT) is True
    assert alert_channel.read() == (TOKEN, CHAT)
    assert stat.S_IMODE(os.stat(alert_channel.path()).st_mode) == 0o600
    assert alert_channel.write(TOKEN, CHAT) is False  # без изменений не переписывается
    for token, chat in (("x", CHAT), (TOKEN, "1\nTOKEN=2"), (TOKEN + "\n", CHAT), (TOKEN, "")):
        assert alert_channel.write(token, chat) is False
    assert alert_channel.read() == (TOKEN, CHAT)
    alert_channel.forget()
    alert_channel.forget()  # повтор без файла не ошибка
    assert alert_channel.read() == ("", "")


@pytest.fixture
def closed_db(monkeypatch):
    """База закрыта: на порту 1 никто не слушает."""
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://echo:x@127.0.0.1:1/echo?connect_timeout=3")
    session_factory.cache_clear()
    yield
    session_factory.cache_clear()


def test_alert_is_sent_when_database_is_closed(closed_db, monkeypatch, tg):
    alert_channel.write(TOKEN, CHAT)
    real = alerts.cached_api
    monkeypatch.setattr(alerts, "cached_api", lambda: real(tg.transport))
    assert alerts.send("Echo AI: проверка") is True
    assert [(m["chat_id"], m["text"]) for m in tg.sent()] == [(CHAT, "Echo AI: проверка")]


def test_without_cache_closed_database_is_only_logged(closed_db, tg, caplog):
    assert alerts.send("Echo AI: проверка") is False
    assert tg.sent() == []
    assert TOKEN not in caplog.text


def test_env_chat_used_when_cache_is_empty(closed_db, monkeypatch):
    monkeypatch.setenv("TELEGRAM_ALERT_CHAT_ID", "-100555")
    assert alerts.resolve_chat() == "-100555"
    alert_channel.write(TOKEN, CHAT)
    assert alerts.resolve_chat() == CHAT  # последний известный чат команды важнее настройки окружения


@pytest.fixture
def admin(web, gw, monkeypatch, tg):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    main.app.dependency_overrides[admin_routes.get_notify_transport] = lambda: tg.transport
    monkeypatch.setattr(alerts, "send_async_to", lambda chat, text: True)
    return web


def link_team(admin):
    assert admin.put("/api/admin/telegram-bot", json={"token": TOKEN}, headers=HEADERS).status_code == 200
    code = admin.post("/api/admin/telegram-bot/team-chat/code", headers=HEADERS).json()["link"].split("=", 1)[1]
    post_update(admin, private_msg(1, "/start " + code, chat_id=555))


def test_refresh_follows_the_cabinet(admin, db):
    assert alert_channel.refresh() == "no_bot"
    link_team(admin)
    assert alert_channel.refresh() == "saved"
    assert alert_channel.read() == (TOKEN, "555")
    assert alert_channel.refresh() == "same"


def test_unlink_and_removal_drop_the_cache(admin, db):
    link_team(admin)
    alert_channel.refresh()
    assert admin.delete("/api/admin/telegram-bot/team-chat", headers=HEADERS).status_code == 200
    assert alert_channel.read() == ("", "")
    assert alert_channel.refresh() == "no_chat"
    link_team(admin)
    alert_channel.refresh()
    assert admin.delete("/api/admin/telegram-bot", headers=HEADERS).status_code == 200
    assert alert_channel.read() == ("", "")


@pytest.mark.parametrize("action", ["replace", "remove"])
def test_bot_change_alone_drops_the_cache(admin, db, action):
    """Без привязанного чата: стирает само действие с ботом, а не отвязка чата."""
    assert admin.put("/api/admin/telegram-bot", json={"token": TOKEN}, headers=HEADERS).status_code == 200
    alert_channel.write(TOKEN, CHAT)
    if action == "replace":
        reply = admin.put("/api/admin/telegram-bot", json={"token": TOKEN}, headers=HEADERS)
    else:
        reply = admin.delete("/api/admin/telegram-bot", headers=HEADERS)
    assert reply.status_code == 200, reply.text
    assert alert_channel.read() == ("", "")


def test_blocked_team_chat_drops_the_cache_only_after_commit(admin, db):
    link_team(admin)
    alert_channel.refresh()
    with session_factory()() as s:
        assert team.drop_blocked(s, 555, team.now()) is True
        assert alert_channel.read() == (TOKEN, "555")  # до фиксации действия файл цел
        s.commit()
    assert alert_channel.read() == ("", "")


def test_missing_bot_row_keeps_the_cache(db):
    """Пустая база (например, только что пересозданная) канал не стирает."""
    alert_channel.write(TOKEN, CHAT)
    assert alert_channel.refresh() == "no_bot"
    assert alert_channel.read() == (TOKEN, CHAT)


def test_notify_run_saves_the_channel(admin, db, monkeypatch, capsys):
    link_team(admin)
    monkeypatch.setattr(sender.Runner, "run_once", lambda self: sender.Counter())
    assert sender.main() == 0
    assert alert_channel.read() == (TOKEN, "555")
    assert "alert_channel_saved=1" in capsys.readouterr().out


@pytest.mark.parametrize("key", ["unauthorized", "rpt_unauthorized", "token_unreadable"])
def test_notify_run_fails_when_the_bot_is_dead(db, monkeypatch, capsys, key):
    monkeypatch.setattr(sender.Runner, "run_once", lambda self: sender.Counter({key: 1}))
    assert sender.main() == 1
    assert "бот не принят" in capsys.readouterr().err


@pytest.fixture
def broken(monkeypatch):
    """Маршрут, который падает необработанной ошибкой, и перехваченные оповещения."""
    sent = []
    monkeypatch.setattr(alerts, "send_async", sent.append)
    monkeypatch.setattr(main, "_errors", api_errors.ErrorMeter())

    def boom(item: str):
        raise LookupError("секретный текст ошибки " + item)

    before = list(main.app.router.routes)
    main.app.add_api_route("/zz-boom/{item}", boom, methods=["GET"])
    main.app.add_api_route("/public/zz-boom/{item}", boom, methods=["GET"])
    yield TestClient(main.app, raise_server_exceptions=False), sent
    main.app.router.routes[:] = before


def test_unhandled_error_answers_500_and_alerts_without_details(broken):
    client, sent = broken
    reply = client.get("/zz-boom/token-abc123?secret=1")
    assert (reply.status_code, reply.json()) == (500, {"error": "internal_error"})
    assert len(sent) == 1
    assert "LookupError на GET /zz-boom/{item}" in sent[0]
    assert "token-abc123" not in sent[0] and "секретный" not in sent[0] and "secret=1" not in sent[0]
    client.get("/zz-boom/2")
    assert len(sent) == 1 and main._errors.total == 2


@pytest.mark.parametrize(
    "path,site,credentials", [("/zz-boom/1", "cabinet", "true"), ("/public/zz-boom/1", "landing", None)])
def test_unhandled_error_keeps_cors_headers(broken, path, site, credentials):
    """Без заголовков CORS браузер скрывает ответ 500, и человек видит «Нет связи с сервером» (Issue #1385)."""
    client, _sent = broken
    own = {"cabinet": main._CORS["cabinet_origin"], "landing": main._CORS["public_origins"][0]}
    reply = client.get(path, headers={"Origin": own[site]})
    assert (reply.status_code, reply.json()) == (500, {"error": "internal_error"})
    assert reply.headers["access-control-allow-origin"] == own[site]
    assert reply.headers.get("access-control-allow-credentials") == credentials
    # чужому адресу и адресу соседнего пути ответ остается закрытым
    other = own["landing" if site == "cabinet" else "cabinet"]
    for origin in {"https://evil.example", other} - {own[site]}:
        assert "access-control-allow-origin" not in client.get(path, headers={"Origin": origin}).headers


def test_error_meter_repeats_after_window_with_count(monkeypatch):
    sent, moment = [], [1000.0]
    monkeypatch.setattr(alerts, "send_async", sent.append)
    meter = api_errors.ErrorMeter(clock=lambda: moment[0])
    for _ in range(3):
        meter.note("POST", "/api/x", "ValueError")
    moment[0] += api_errors.WINDOW
    meter.note("POST", "/api/x", "ValueError")
    assert len(sent) == 2
    assert "Ошибок с прошлого сообщения: 3, с запуска: 4" in sent[1]


def test_dropped_request_body_is_not_an_api_error(broken):
    """Оборвать тело может любой без входа: это не сбой сервиса, и окно оповещений настоящих ошибок оно не занимает."""
    _client, sent = broken
    messages = [{"type": "http.request", "body": b"{", "more_body": True}, {"type": "http.disconnect"}]
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "scheme": "http",
             "path": "/api/author/admission", "raw_path": b"/api/author/admission", "query_string": b"",
             "root_path": "", "headers": [(b"host", b"testserver"), (b"content-length", b"100")],
             "client": ("127.0.0.1", 50000), "server": ("testserver", 80)}

    async def receive():
        return messages.pop(0) if messages else {"type": "http.disconnect"}

    async def send(message):
        pass

    asyncio.run(main.app(scope, receive, send))
    assert messages == []  # тело действительно читали и дошли до обрыва
    assert sent == [] and main._errors.total == 0


@pytest.mark.parametrize("path", ["/api/admin/telegram-bot/team-chat", "/api/admin/telegram-bot"])
def test_cabinet_change_during_refresh_leaves_no_old_token(admin, db, monkeypatch, path):
    """Чат отвязали или бота удалили, пока echo-notify уже прочитал кабинет и еще не записал файл."""
    link_team(admin)
    real_write = alert_channel.write

    def change_then_write(token, chat):
        assert admin.delete(path, headers=HEADERS).status_code == 200
        return real_write(token, chat)

    monkeypatch.setattr(alert_channel, "write", change_then_write)
    assert alert_channel.refresh() == "changed"
    assert alert_channel.read() == ("", "")
