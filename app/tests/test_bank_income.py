"""Приходы на счет компании в личный Telegram (Issue #1595). Поддельные банк и Telegram, без сети."""
import json
import ssl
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
            "accountAmount": Decimal(amount), "operationDate": now().strftime("%Y-%m-%dT10:07:00Z"),
            "payPurpose": "Оплата по счету 7", "payer": {"name": "ООО «Ромашка»", "inn": "7707083893", "acct": "1"},
            "receiver": {"inn": OWN_INN}}
    return {**base, **over}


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
    bank.ops[RS] = [op("old")]
    assert go(db, tg, bank)["baseline"] == 1 and texts(tg) == []
    bank.ops[BOX] = [op("new")]
    assert go(db, tg, bank)["sent"] == 1
    assert go(db, tg, bank)["sent"] == 0
    [body] = tg.sent()
    assert body["chat_id"] == "777"
    assert body["text"].startswith("Приход: 45 000,00 ₽\nСчет: Проект, …2222\n") and "13:07" in body["text"]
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
    db.execute(update(BankFeed).values(ok_at=now() - timedelta(days=10)))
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
    assert admin.get(URL).json()["configured"] is False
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
    bank.status["accounts"] = 500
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
