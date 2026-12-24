"""Приходы на счет компании в личный Telegram (Issue #1595). Поддельные банк и Telegram, без сети."""
import http.client
import json
import socket
import ssl
import threading
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from urllib.parse import parse_qs, urlsplit

import pytest
from helpers import sign_in
from notify_support import (
    HEADERS,
    TOKEN,
    configure_bot,
    fail,
    group_msg,
    make_user,
    member_update,
    post_update,
    private_msg,
    web_user,
)
from sqlalchemy import select, text, update

from echo_api import admin_bank_routes, admin_routes, alerts, bank_api, bank_income
from echo_api.database import session_factory
from echo_api.main import app
from echo_api.models import BankFeed, BankIncomeSeen, now
from echo_api.notify import bot as bot_mod

URL = "/api/admin/bank-income"
BANK_TOKEN = "t.not-a-real-token_0123456789"
RS, BOX, SAFE = "4080281000000000" + "1111", "4080281000000000" + "2222", "4210281000000000" + "3333"
OWN_INN = "500100732259"


def op(op_id, amount="45000.00", **over):
    base = {"operationId": op_id, "operationStatus": "Transaction", "typeOfOperation": "Credit",
            "accountAmount": Decimal(amount), "operationDate": now().strftime("%Y-%m-%dT%H:%M:%SZ"),
            "payPurpose": "Оплата по счету 7", "payer": {"name": "ООО «Ромашка»", "inn": "7707083893", "acct": "1"},
            "receiver": {"inn": OWN_INN}}
    return {**base, **over}


def ago(**kw):
    return (now() - timedelta(**kw)).strftime("%Y-%m-%dT%H:%M:%SZ")


class FakeBank:
    def __init__(self):
        self.accounts = [{"accountNumber": RS, "name": "Основной", "currency": "643"},
                         {"accountNumber": BOX, "name": "Проект", "currency": "643"}]
        self.ops = {RS: [], BOX: []}
        self.status = {}  # путь или номер счета -> статус
        self.error = None
        self.page = 1000
        self.calls = []

    def __call__(self, path, headers):
        assert headers["Authorization"] == "Bearer " + BANK_TOKEN and BANK_TOKEN not in path
        parts = urlsplit(path)
        query = {k: v[0] for k, v in parse_qs(parts.query).items()}
        self.calls.append((parts.path, query))
        if self.error:
            raise self.error
        if parts.path == bank_api.ACCOUNTS_PATH:
            return self.status.get("accounts", 200), json.dumps(self.accounts).encode()
        assert parts.path == bank_api.STATEMENT_PATH
        number, start = query["accountNumber"], int(query.get("cursor", "0"))
        chunk = self.ops[number][start:start + self.page]
        after = start + self.page
        body = {"operations": chunk, "nextCursor": str(after) if after < len(self.ops[number]) else None}
        return self.status.get(number, 200), json.dumps(body, default=float).encode()


@pytest.fixture
def bank():
    return FakeBank()


@pytest.fixture
def feed(db, tg, bank):
    """Токен введен, чат привязан, первый проход еще не был."""
    configure_bot(db, tg)
    boss = make_user(db, "boss", role="super_admin")
    db.commit()
    bank_income.set_token(db, boss, BANK_TOKEN, bank)
    code, _ = bank_income.issue(db, boss)
    assert bank_income.redeem(db, code, 777, "private")
    db.commit()
    return boss


def go(db, tg, bank):
    db.rollback()
    counts = bank_income.run(session_factory(), bank, bot_mod.api_for(bot_mod.get_row(db), tg.transport))
    db.rollback()
    db.expire_all()
    return counts


def texts(tg):
    return [m["text"] for m in tg.sent()]


def test_first_run_is_silent_then_each_income_comes_once(db, tg, bank, feed):
    bank.ops[RS] = [op("old", operationDate=ago(minutes=5))]
    assert go(db, tg, bank)["baseline"] == 1 and texts(tg) == []
    bank.ops[BOX] = [op("new")]
    assert go(db, tg, bank)["sent"] == 1
    assert go(db, tg, bank)["sent"] == 0
    [body] = tg.sent()
    assert body["chat_id"] == "777"
    assert body["text"].startswith("Приход: 45 000,00 ₽\nСчет: Проект, …2222\n")
    assert now().astimezone(bank_income.MSK).strftime("%d.%m.%Y ") in body["text"]
    assert "Ромашка" not in body["text"] and "Оплата" not in body["text"]


def test_payer_and_purpose_only_when_switched_on(db, tg, bank, feed):
    go(db, tg, bank)
    bank_income.set_show_payer(db, feed, True)
    bank.ops[RS] = [op("a", payPurpose="Счет 7\nПриход: 1 ₽")]
    go(db, tg, bank)
    [body] = texts(tg)
    assert "От: ООО «Ромашка»" in body
    assert body.splitlines()[-1] == "Назначение: Счет 7 Приход: 1 ₽"  # чужой текст не рисует своих строк


def test_not_incomes(db, tg, bank, feed):
    go(db, tg, bank)
    bank.ops[RS] = [op("debit", typeOfOperation="Debit"), op("hold", operationStatus="Authorization"),
                    op("self", payer={"inn": OWN_INN, "name": "Я"}), op("box", payer={"acct": BOX})]
    assert go(db, tg, bank)["sent"] == 0
    bank.ops[RS].append(op("noinn", payer={"inn": "0"}, receiver={"inn": "0"}))  # пустой ИНН не «свой»
    assert go(db, tg, bank)["sent"] == 1


def test_same_operation_id_on_two_accounts_and_pages(db, tg, bank, feed):
    go(db, tg, bank)
    bank.page = 2
    bank.ops[RS] = [op(str(i)) for i in range(5)]
    bank.ops[BOX] = [op("1")]
    assert go(db, tg, bank)["sent"] == 6


@pytest.mark.parametrize("when", ["%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT00:00:00Z"])  # время или только дата
def test_changed_operation_id_is_not_a_second_income(db, tg, bank, feed, when):
    go(db, tg, bank)
    at = {"operationDate": now().strftime(when)}
    bank.ops[RS] = [op("evening", **at)]
    assert go(db, tg, bank)["sent"] == 1
    bank.ops[RS] = [op("morning", **at)]
    assert go(db, tg, bank)["sent"] == 0
    bank.ops[RS].append(op("twin", **at))  # второй настоящий такой же платеж
    assert go(db, tg, bank)["sent"] == 1
    bank.ops[RS] = [op("x", **at), op("y", **at)]  # сменились оба номера
    assert go(db, tg, bank)["sent"] == 0
    bank.ops[RS].append(op("other", **{**at, "payPurpose": "Оплата по счету 8"}))
    bank.ops[BOX] = [op("box", **at)]  # другой счет это другой приход
    assert go(db, tg, bank)["sent"] == 2


def test_changed_id_of_income_from_before_the_link(db, tg, bank, feed):
    at = {"operationDate": ago(minutes=5)}
    bank.ops[RS] = [op("evening", **at)]
    assert go(db, tg, bank)["baseline"] == 1
    bank.ops[RS] = [op("morning", **at)]
    assert go(db, tg, bank)["sent"] == 0


def test_without_date_only_the_id_counts(db, tg, bank, feed):
    go(db, tg, bank)
    for name in ("a", "b"):  # такой же платеж через неделю не должен пропасть
        bank.ops[RS] = [op(name, operationDate=None)]
        assert go(db, tg, bank)["sent"] == 1


def test_new_encryption_key_does_not_repeat_or_forget(db, tg, bank, feed, monkeypatch):
    go(db, tg, bank)
    at = {"operationDate": ago(seconds=0)}
    bank.ops[RS] = [op("evening", **at)]
    assert go(db, tg, bank)["sent"] == 1
    bank.ops[RS] = [op("midnight", **at)]
    assert go(db, tg, bank)["sent"] == 0
    monkeypatch.setattr(bank_income.crypto, "derive", lambda _label: b"n" * 32)
    assert go(db, tg, bank)["sent"] == 0
    bank.ops[RS] = [op("morning", **at)]
    assert go(db, tg, bank)["sent"] == 0


@pytest.mark.parametrize("spoil", ["role", "disabled"])
def test_former_owner_gets_nothing(db, tg, bank, feed, spoil):
    go(db, tg, bank)
    if spoil == "role":
        feed.platform_role = "admin"
    else:
        feed.disabled_at = now()
    db.commit()
    bank.ops[RS] = [op("a")]
    assert go(db, tg, bank) == {"owner_changed": 1}
    assert texts(tg) == [] and bank_income.chat_id(db) is None


def test_unreadable_token_is_not_blamed_on_the_bank(db, tg, bank, feed):
    db.execute(update(BankFeed).values(token_enc=b"broken"))
    db.commit()
    go(db, tg, bank)
    go(db, tg, bank)
    assert texts(tg) == [bank_income.TEXT_KEY]


def test_bank_is_asked_over_ipv4_only(monkeypatch):
    server = socket.create_server(("127.0.0.1", 0))
    v6 = (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::1", server.getsockname()[1], 0, 0))
    v4 = (socket.AF_INET, socket.SOCK_STREAM, 6, "", server.getsockname())
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_k: [v6, v4])
    peers = []

    class Seen(Exception):
        pass

    def wrap(_self, sock, **_k):
        peers.append(sock.family)
        raise Seen

    monkeypatch.setattr(ssl.SSLContext, "wrap_socket", wrap)
    with pytest.raises(Seen):
        bank_api.https_transport("/", {})
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_k: [v6])
    with pytest.raises(OSError):
        bank_api.https_transport("/", {})
    server.close()
    assert peers == [socket.AF_INET]


def test_unsent_income_is_repeated(db, tg, bank, feed):
    go(db, tg, bank)
    before = db.get(BankFeed, "bank").ok_at
    bank.ops[RS] = [op("a"), op("b")]
    tg.on("sendMessage", fail(429, "Too Many Requests", retry_after=1))
    assert go(db, tg, bank)["sent"] == 0
    assert db.get(BankFeed, "bank").ok_at == before  # окно не сдвинулось
    assert go(db, tg, bank)["sent"] == 2


def test_window_reaches_back_to_last_success(db, tg, bank, feed):
    go(db, tg, bank)
    row = db.get(BankFeed, "bank")
    row.accounts = [{**a, "read_at": (now() - timedelta(days=10)).isoformat()} for a in row.accounts]
    db.commit()
    bank.calls.clear()
    go(db, tg, bank)
    start = datetime.fromisoformat(next(q["from"] for p, q in bank.calls if p == bank_api.STATEMENT_PATH))
    assert timedelta(days=10) < datetime.now(UTC) - start < timedelta(days=12)


def test_many_incomes_are_split_between_runs(db, tg, bank, feed):
    go(db, tg, bank)
    bank.ops[RS] = [op(str(i)) for i in range(bank_income.MAX_MESSAGES + 3)]
    assert go(db, tg, bank)["sent"] == bank_income.MAX_MESSAGES
    assert go(db, tg, bank)["sent"] == 3


def test_rejected_token_is_told_once_and_recovers(db, tg, bank, feed):
    go(db, tg, bank)
    bank.status["accounts"] = 401
    go(db, tg, bank)
    go(db, tg, bank)
    assert texts(tg) == [bank_income.TEXT_REJECTED]
    assert bank_income.view(db)["error"] == "rejected"
    bank.status.clear()
    bank.ops[RS] = [op("while-down")]
    assert go(db, tg, bank)["sent"] == 1 and bank_income.view(db)["error"] is None


def test_silent_bank_is_told_after_three_hours(db, tg, bank, feed):
    go(db, tg, bank)
    bank.error = TimeoutError()
    go(db, tg, bank)
    assert texts(tg) == [] and bank_income.view(db)["error"] == "unavailable"
    db.execute(update(BankFeed).values(ok_at=now() - timedelta(hours=4)))
    db.commit()
    go(db, tg, bank)
    go(db, tg, bank)
    assert texts(tg) == [bank_income.TEXT_SILENT]


def test_one_refused_account_does_not_stop_others(db, tg, bank, feed):
    bank.accounts.append({"accountNumber": SAFE, "name": "Вклад", "currency": "643"})
    bank.ops[SAFE], bank.status[SAFE] = [], 400
    go(db, tg, bank)
    bank.ops[RS] = [op("a")]
    assert go(db, tg, bank)["sent"] == 1
    assert [a["error"] for a in bank_income.view(db)["accounts"]] == [None, None, "refused"]


@pytest.mark.parametrize("bad", [{"typeOfOperation": "Приход"}, {"operationId": None}, {"accountAmount": "NaN"},
                                 {"accountAmount": True}])
def test_unknown_shape_is_an_error_not_silence(db, tg, bank, feed, bad):
    go(db, tg, bank)
    bank.ops[RS] = [op("a", **bad)]
    assert go(db, tg, bank)["failed_bad_answer"] == 1
    assert bank_income.view(db)["error"] == "bad_answer"


@pytest.mark.parametrize("error, code", [(ssl.SSLCertVerificationError(), "tls"),
                                         (ConnectionResetError(), "unavailable")])
def test_transport_errors(bank, error, code):
    bank.error = error
    with pytest.raises(bank_api.BankError) as e:
        bank_api.BankApi(BANK_TOKEN, bank).accounts()
    assert e.value.code == code


def test_blocked_bot_unlinks(db, tg, bank, feed):
    go(db, tg, bank)
    bank.ops[RS] = [op("a")]
    tg.on("sendMessage", fail(403, "Forbidden: bot was blocked by the user"))
    go(db, tg, bank)
    assert bank_income.chat_id(db) is None
    assert go(db, tg, bank) == {}


def test_nothing_private_is_stored(db, tg, bank, feed):
    go(db, tg, bank)
    bank.ops[RS] = [op("secret-op")]
    go(db, tg, bank)
    dump = " ".join(db.execute(text(
        "SELECT (SELECT string_agg(f::text, ' ') FROM bank_feed f) || (SELECT string_agg(s::text, ' ') "
        "FROM bank_income_seen s) || (SELECT string_agg(a::text, ' ') FROM platform_audit_log a)")).scalars())
    for value in (BANK_TOKEN, RS, BOX, "45000", "Ромашка", "secret-op", "Оплата"):
        assert value not in dump
    assert "45000" not in repr(bank_api.BankApi(BANK_TOKEN, bank).incomes(
        bank_api.Account(RS, "x", "643"), now(), frozenset()))


def test_old_marks_are_removed(db, tg, bank, feed):
    db.add(BankIncomeSeen(op_sha256=b"x" * 32, seen_at=now() - timedelta(days=61)))
    db.commit()
    go(db, tg, bank)
    assert db.scalars(select(BankIncomeSeen)).all() == []


def test_income_during_first_outage_is_not_lost(db, tg, bank, feed):
    bank.error = TimeoutError()
    go(db, tg, bank)
    bank.error = None
    bank.ops[RS] = [op("before", operationDate=ago(minutes=5)), op("after"),
                    op("today", operationDate=now().astimezone(bank_income.MSK).strftime("%Y-%m-%dT00:00:00+03:00")),
                    op("yesterday", operationDate=(now().astimezone(bank_income.MSK) - timedelta(days=1))
                       .strftime("%Y-%m-%dT00:00:00+03:00"))]
    db.execute(update(BankFeed).values(linked_at=now() - timedelta(seconds=30)))
    db.commit()
    counts = go(db, tg, bank)
    assert (counts["baseline"], counts["sent"]) == (2, 2)


def test_all_statements_refused_is_an_error(db, tg, bank, feed):
    go(db, tg, bank)
    bank.status = {RS: 403, BOX: 404}
    go(db, tg, bank)
    go(db, tg, bank)
    assert bank_income.view(db)["error"] == "refused" and texts(tg) == [bank_income.TEXT_REFUSED]


def test_account_that_stopped_reading_is_told_and_caught_up(db, tg, bank, feed):
    go(db, tg, bank)
    bank.status[BOX] = 400
    go(db, tg, bank)
    go(db, tg, bank)
    assert bank_income.view(db)["error"] == "account_refused" and texts(tg) == [bank_income.TEXT_ACCOUNT]
    row = db.get(BankFeed, "bank")
    row.accounts = [{**a, "read_at": (now() - timedelta(days=9)).isoformat()} if a["last4"] == "2222" else a
                    for a in row.accounts]
    db.commit()
    bank.status.clear()
    bank.calls.clear()
    go(db, tg, bank)
    starts = {q["accountNumber"]: datetime.fromisoformat(q["from"]) for p, q in bank.calls if "from" in q}
    assert starts[RS] - starts[BOX] > timedelta(days=5)  # окно у каждого счета свое
    assert bank_income.view(db)["error"] is None


def test_rejection_is_told_even_after_silence(db, tg, bank, feed):
    db.execute(update(BankFeed).values(linked_at=now() - timedelta(hours=4)))
    db.commit()
    bank.error = TimeoutError()
    go(db, tg, bank)
    bank.error, bank.status["accounts"] = None, 401
    go(db, tg, bank)
    assert texts(tg) == [bank_income.TEXT_SILENT, bank_income.TEXT_REJECTED]


def test_telegram_refusal_is_visible_and_short_text_is_tried(db, tg, bank, feed):
    go(db, tg, bank)
    bank.ops[RS] = [op("a")]
    tg.on("sendMessage", fail(400, "Bad Request: chat not found"))
    go(db, tg, bank)
    assert bank_income.view(db)["error"] == "telegram"
    bank_income.set_show_payer(db, feed, True)
    tg.on("sendMessage", fail(400, "Bad Request: message is too long"))
    assert go(db, tg, bank)["sent"] == 1 and "От:" not in texts(tg)[-1]
    assert bank_income.view(db)["error"] is None


def test_new_link_starts_over(db, tg, bank, feed):
    go(db, tg, bank)
    bank_income.unlink(db, 777)
    db.commit()
    code, _ = bank_income.issue(db, feed)
    assert bank_income.redeem(db, code, 888, "private")
    db.commit()
    bank.ops[RS] = [op("gap", operationDate=ago(days=1)), op("new")]
    counts = go(db, tg, bank)
    assert (counts["baseline"], counts["sent"]) == (1, 1)


@pytest.mark.parametrize("spoil", ["expired", "demoted", "new_owner", "bot_changed", "wrong"])
def test_code_that_must_not_work(db, tg, bank, feed, spoil):
    code, _ = bank_income.issue(db, feed)
    if spoil == "expired":
        db.execute(update(BankFeed).values(code_expires_at=now() - timedelta(seconds=1)))
    elif spoil == "demoted":
        feed.platform_role = "admin"
        db.flush()
    elif spoil == "new_owner":
        feed.platform_role = "admin"
        db.flush()
        bank_income.set_show_payer(db, make_user(db, "next", role="super_admin"), True)
    elif spoil == "bot_changed":
        bank_income.unlink(db)
    else:
        code = code[:-1] + ("A" if code[-1] != "A" else "B")
    assert not bank_income.redeem(db, code, 888, "private")


def test_late_block_event_keeps_newer_link(db, tg, bank, feed):
    assert not bank_income.unlink(db, 777, now() - timedelta(hours=1))
    assert not bank_income.unlink(db, 1)
    assert bank_income.unlink(db, 777, now())


def test_token_replaced_during_the_run_stops_sending(db, tg, bank, feed):
    go(db, tg, bank)
    bank.ops[RS] = [op("a"), op("b")]

    def replaced():
        with session_factory()() as other:
            bank_income.set_token(other, other.merge(feed), BANK_TOKEN, bank)

    tg.gate = replaced
    assert go(db, tg, bank)["sent"] == 1


def test_run_deadline_covers_telegram(db, tg, bank, feed, monkeypatch):
    go(db, tg, bank)
    bank.ops[RS] = [op("a"), op("b")]
    monkeypatch.setattr(bank_income, "DEADLINE", 0.3)
    tg.gate = lambda: time.sleep(0.4)
    assert go(db, tg, bank)["sent"] == 1


def test_slow_answer_is_cut(monkeypatch):
    server = socket.create_server(("127.0.0.1", 0))

    def drip():
        conn, _ = server.accept()
        conn.recv(4096)
        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n")
        try:
            for _ in range(60):
                conn.sendall(b" ")
                time.sleep(0.1)
        except OSError:
            pass

    threading.Thread(target=drip, daemon=True).start()
    conn = http.client.HTTPConnection(*server.getsockname(), timeout=5)
    conn.connect()
    begin = time.monotonic()
    with pytest.raises((OSError, http.client.HTTPException)):
        bank_api._exchange(conn, "/", {}, 0.5)
    assert time.monotonic() - begin < 3
    server.close()


@pytest.mark.parametrize("answer", [b"{}", b"[1]", b'[{"accountNumber": "12"}]', b"no json"])
def test_unknown_accounts_answer(answer):
    with pytest.raises(bank_api.BankError) as e:
        bank_api.BankApi(BANK_TOKEN, lambda _p, _h: (200, answer)).accounts()
    assert e.value.code == "bad_answer"


@pytest.mark.parametrize("answer", [b"[]", b'{"operations": 1}', b'{"operations": [1]}',
                                    b'{"operations": [], "nextCursor": "same"}'])
def test_unknown_statement_answer(answer):
    api = bank_api.BankApi(BANK_TOKEN, lambda _p, _h: (200, answer))
    with pytest.raises(bank_api.BankError) as e:
        api.incomes(bank_api.Account(RS, "x", "643"), now(), frozenset())
    assert e.value.code == "bad_answer"


# ---------- админка и привязка ----------
@pytest.fixture
def admin(web, gw, monkeypatch, tg, bank):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    app.dependency_overrides[admin_routes.get_notify_transport] = lambda: tg.transport
    app.dependency_overrides[admin_bank_routes.get_bank_transport] = lambda: bank
    web.put("/api/admin/telegram-bot", json={"token": TOKEN}, headers=HEADERS)
    return web


def put_token(client, token=BANK_TOKEN):
    return client.put(URL + "/token", json={"token": token}, headers=HEADERS)


def test_screen_flow(admin, db, tg):
    assert admin.get(URL).json()["configured"] is False and admin.get(URL).json()["server_ip"] == "159.194.252.11"
    assert admin.post(URL + "/code", headers=HEADERS).json() == {"error": "bank_not_configured"}
    r = put_token(admin)
    assert r.status_code == 200 and [a["last4"] for a in r.json()["accounts"]] == ["1111", "2222"]
    assert BANK_TOKEN not in r.text and RS not in r.text
    code = admin.post(URL + "/code", headers=HEADERS).json()["link"].split("=", 1)[1]
    # в группе код не гасится: суммы увидели бы посторонние
    assert "не подошел" in post_update(admin, group_msg(1, "/start " + code, chat_id=-5)).json()["text"]
    assert "поступлениях" in post_update(admin, private_msg(2, "/start " + code, chat_id=5)).json()["text"]
    assert "не подошел" in post_update(admin, private_msg(3, "/start " + code, chat_id=6)).json()["text"]
    assert admin.get(URL).json()["linked"] is True
    assert admin.post(URL + "/test", headers=HEADERS).json() == {"sent": True}
    assert admin.patch(URL, json={"show_payer": True}, headers=HEADERS).json()["show_payer"] is True
    assert "поступлениях" in post_update(admin, private_msg(7, "/status", chat_id=5)).json()["text"]
    assert "остановлены" in post_update(admin, private_msg(8, "/stop", chat_id=5)).json()["text"]
    assert admin.get(URL).json()["linked"] is False
    assert admin.post(URL + "/test", headers=HEADERS).json() == {"error": "not_linked"}
    code = admin.post(URL + "/code", headers=HEADERS).json()["link"].split("=", 1)[1]
    post_update(admin, private_msg(9, "/start " + code, chat_id=5))
    assert admin.get(URL).json()["linked"] is True
    post_update(admin, member_update(4, 5, "kicked"))
    assert admin.get(URL).json()["linked"] is False
    assert admin.delete(URL, headers=HEADERS).json() == {"configured": False}
    db.expire_all()
    assert db.scalars(select(BankFeed)).all() == []


def test_previous_chat_is_told_about_the_move(admin, monkeypatch):
    told = []
    monkeypatch.setattr(alerts, "send_async_to", lambda chat, body: told.append((chat, body)))
    put_token(admin)
    for uid, chat in ((1, 5), (2, 5), (3, 6)):
        code = admin.post(URL + "/code", headers=HEADERS).json()["link"].split("=", 1)[1]
        post_update(admin, private_msg(uid, "/start " + code, chat_id=chat))
    assert told == [("5", bank_income.TEXT_MOVED)]


def test_bad_tokens(admin, bank):
    assert put_token(admin, "short").json() == {"error": "bad_token"}
    assert put_token(admin, "x" * 20 + "\r\nX: 1").json() == {"error": "bad_token"}
    bank.status["accounts"] = 403
    assert put_token(admin).json() == {"error": "bank_rejected"}
    bank.status = {RS: 403, BOX: 403}  # счета видны, а права на выписку нет
    assert put_token(admin).json() == {"error": "bank_refused"}
    bank.status = {"accounts": 500}
    assert put_token(admin).status_code == 502
    assert admin.get(URL).json()["configured"] is False


def test_only_super_admin(admin, gw, db):
    put_token(admin)
    other = web_user(gw, "2002", "petr")
    db.execute(text("UPDATE app_user SET platform_role = 'admin' WHERE yandex_login = 'petr'"))
    db.commit()
    assert other.get(URL).json() == {"error": "super_admin_only"}
    assert put_token(other).status_code == 403
    assert other.delete(URL, headers=HEADERS).status_code == 403
