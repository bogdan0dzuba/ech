"""Приходы на счет компании в Telegram (Issue #1595). Поддельные банк и Telegram, без сети."""
import hashlib
import http.client
import json
import re
import socket
import ssl
import subprocess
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
    channel_post,
    configure_bot,
    fail,
    group_msg,
    make_client,
    make_user,
    member_update,
    post_update,
    private_msg,
    restore_hold,
    web_user,
)
from sqlalchemy import select, text, update

from echo_api import (
    admin_bank_routes,
    admin_routes,
    alerts,
    backup_check,
    bank_api,
    bank_ca,
    bank_income,
    rewrap,
    tg_channel,
)
from echo_api.database import session_factory
from echo_api.main import app
from echo_api.models import AppUser, BankFeed, BankIncomeSeen, now
from echo_api.notify import bot as bot_mod
from echo_api.notify import sender

pytestmark = pytest.mark.usefixtures("plain_only")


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
    # день банка московский: с 00:00 до 03:00 по Москве в UTC еще вчера, а вчерашний приход до подключения не шлем
    at = {"operationDate": (now() if "%H" in when else now().astimezone(bank_income.MSK)).strftime(when)}
    bank.ops[RS] = [op("evening", **at)]
    assert go(db, tg, bank)["sent"] == 1
    bank.ops[RS] = [op("morning", **at)]
    assert go(db, tg, bank)["sent"] == 0
    bank.ops[RS].append(op("twin", **at))  # второй настоящий такой же платеж
    assert go(db, tg, bank)["sent"] == 1
    bank.ops[RS] = [op("x", **at), op("y", **at)]  # сменились оба номера
    assert go(db, tg, bank)["sent"] == 0
    bank.ops[RS] += [op("other", **{**at, "payPurpose": "Оплата по счету 8"}), op("sum", "1.00", **at),
                     op("payer", **{**at, "payer": {"name": "ИП Иванов", "inn": "1"}})]
    bank.ops[BOX] = [op("box", **at)]  # другой счет это другой приход
    assert go(db, tg, bank)["sent"] == 4


@pytest.mark.parametrize("change", [{"accountAmount": Decimal(1)}, {"payPurpose": "Другой счет"}, "account",
                                    {"payer": {"name": "ИП Иванов", "inn": "1"}}])
def test_other_income_of_the_same_day_is_not_taken_for_a_shown_one(db, tg, bank, feed, change):
    go(db, tg, bank)
    day = {"operationDate": now().astimezone(bank_income.MSK).strftime("%Y-%m-%dT00:00:00Z")}
    bank.ops[RS] = [op("a", **day)]
    go(db, tg, bank)
    if change == "account":
        bank.ops[RS], bank.ops[BOX] = [], [op("b", **day)]
    else:
        bank.ops[RS] = [op("b", **{**day, **change})]
    assert go(db, tg, bank)["sent"] == 1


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
    """Токен ограничен IPv4 сервера. Адрес источника IPv4 не дает соединиться по IPv6."""
    tried = []

    def refuse(address, _timeout, source):
        tried.append((address, source))
        raise ConnectionRefusedError

    monkeypatch.setattr(socket, "create_connection", refuse)
    with pytest.raises(ConnectionRefusedError):
        bank_api.https_transport("/", {})
    assert tried == [(("business.tbank.ru", 443), ("0.0.0.0", 0))]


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
                                 {"accountAmount": None},                                  {"accountAmount": True}])
def test_unknown_shape_is_an_error_not_silence(db, tg, bank, feed, bad):
    go(db, tg, bank)
    was = db.get(BankFeed, "bank").accounts[0]["read_at"]
    bank.ops[RS] = [op("a", **bad), op("b")]
    bank.ops[BOX] = [op("c")]
    counts = go(db, tg, bank)
    assert (counts["unclear"], counts["sent"]) == (1, 2)  # остальные приходы доходят
    go(db, tg, bank)
    assert texts(tg)[2:] == [bank_income.TEXT_UNCLEAR] and bank_income.view(db)["error"] == "bad_answer"
    rs, box = db.get(BankFeed, "bank").accounts
    assert rs["read_at"] == was < box["read_at"]  # окно ждет, пока операцию не научимся читать
    bank.ops[RS][0] = op("a")
    assert go(db, tg, bank)["sent"] == 1 and bank_income.view(db)["error"] is None


def test_same_id_with_other_amount_is_not_swallowed(db, tg, bank, feed):
    go(db, tg, bank)
    bank.ops[RS] = [op("same", "1.00"), op("same", "2.00"), op("twice"), op("twice")]
    counts = go(db, tg, bank)
    assert (counts["unclear"], counts["sent"]) == (1, 1)  # какая сумма у same верна, неизвестно: не пишем ни одну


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
    db.execute(update(BankFeed).values(since_at=now() - timedelta(seconds=30)))
    db.commit()
    counts = go(db, tg, bank)
    assert (counts["baseline"], counts["sent"]) == (2, 2)


def test_empty_account_list_is_an_error(db, tg, bank, feed):
    go(db, tg, bank)
    ok_at = db.get(BankFeed, "bank").ok_at
    bank.accounts = []
    go(db, tg, bank)
    assert bank_income.view(db)["error"] == "refused" and texts(tg) == [bank_income.TEXT_REFUSED]
    assert db.get(BankFeed, "bank").ok_at == ok_at and len(bank_income.view(db)["accounts"]) == 2


def test_account_missing_from_the_new_token_is_told(db, tg, bank, feed):
    go(db, tg, bank)
    listed, bank.accounts = bank.accounts, bank.accounts[:1]
    for _ in range(2):  # и повторная замена пометку не стирает
        shown = bank_income.set_token(db, feed, BANK_TOKEN, bank)["accounts"]
        assert [(a["last4"], a["error"]) for a in shown] == [("1111", None), ("2222", "missing")]
    go(db, tg, bank)
    assert texts(tg) == [bank_income.TEXT_ACCOUNT] and bank_income.view(db)["error"] == "account_refused"
    bank.accounts = listed
    bank.ops[BOX] = [op("while-missing")]
    assert go(db, tg, bank)["sent"] == 1 and bank_income.view(db)["error"] is None


@pytest.mark.parametrize("how", ["refused", "missing"])
def test_account_with_an_unclear_first_pass_is_watched_too(db, tg, bank, feed, how):
    db.execute(update(BankFeed).values(since_at=now() - timedelta(days=90)))  # счет завели позже привязки
    db.commit()
    bank.ops[BOX] = [op("odd", typeOfOperation="?")]
    go(db, tg, bank)
    if how == "refused":
        bank.status[BOX] = 400
    else:
        bank.accounts = bank.accounts[:1]
    go(db, tg, bank)
    assert texts(tg) == [bank_income.TEXT_UNCLEAR, bank_income.TEXT_ACCOUNT]
    assert bank_income.view(db)["accounts"][1]["error"] == how


def test_unclear_operation_from_before_the_link_is_silent(db, tg, bank, feed):
    bank.ops[RS] = [op("odd", typeOfOperation="?", operationDate=ago(days=1))]
    go(db, tg, bank)
    assert texts(tg) == [] and bank_income.view(db)["error"] is None
    bank.ops[RS] = ["не операция"]  # времени нет: молчать нельзя
    go(db, tg, bank)
    assert texts(tg) == [bank_income.TEXT_UNCLEAR]


def test_closed_account_leaves_the_screen(db, tg, bank, feed):
    row = db.get(BankFeed, "bank")
    row.accounts = [{**a, "read_at": (now() - timedelta(days=31)).isoformat()} for a in row.accounts]
    db.commit()
    bank.accounts = bank.accounts[:1]
    go(db, tg, bank)
    assert texts(tg) == [] and [a["last4"] for a in bank_income.view(db)["accounts"]] == ["1111"]


def test_new_trouble_is_told_again(db, tg, bank, feed):
    go(db, tg, bank)
    bank.status[BOX] = 400
    go(db, tg, bank)
    bank.ops[RS] = [op("odd", typeOfOperation="?")]  # к прежней беде добавилась новая
    go(db, tg, bank)
    assert bank_income.view(db)["error"] == "account_unclear"
    bank.ops[RS], bank.status = [], {}
    go(db, tg, bank)
    for status in (400, None, 400):  # починилось и сломалось опять, дважды
        bank.status = {BOX: status} if status else {}
        go(db, tg, bank)
    both = bank_income.TEXT_ACCOUNT + "\n\n" + bank_income.TEXT_UNCLEAR
    assert texts(tg) == [bank_income.TEXT_ACCOUNT, both, bank_income.TEXT_ACCOUNT, bank_income.TEXT_ACCOUNT]


def test_account_opened_later_sends_only_new(db, tg, bank, feed):
    bank.status[BOX] = 400
    go(db, tg, bank)
    bank.status.clear()
    bank.ops[BOX] = [op("before-link", operationDate=ago(days=2)), op("after")]
    counts = go(db, tg, bank)
    assert (counts["baseline"], counts["sent"]) == (1, 1)


def test_moving_the_chat_during_an_outage_loses_nothing(db, tg, bank, feed):
    bank.error = TimeoutError()
    db.execute(update(BankFeed).values(since_at=now() - timedelta(hours=5), linked_at=now() - timedelta(hours=5)))
    db.commit()
    code, _ = bank_income.issue(db, feed)
    assert bank_income.redeem(db, code, 888, "private")
    db.commit()
    go(db, tg, bank)
    assert texts(tg) == [bank_income.TEXT_SILENT]  # молчание банка считаем от первой привязки
    bank.error = None
    bank.ops[RS] = [op("old", operationDate=ago(hours=6)), op("paid", operationDate=ago(hours=2))]
    counts = go(db, tg, bank)
    assert (counts["baseline"], counts["sent"]) == (1, 1)


def test_window_bounds():
    moment = now()
    since = lambda **kw: moment - bank_income._since(moment, moment - timedelta(**kw))  # noqa: E731
    assert since(minutes=5) == timedelta(days=3)  # операция появляется в выписке позже своей даты
    assert since(days=10) == timedelta(days=11)
    assert since(days=90) == timedelta(days=30)
    assert bank_income.KEEP_SEEN > bank_income.MAX_WINDOW  # иначе после простоя показанное придет снова


def test_marks_live_longer_than_the_window(db, tg, bank, feed):
    db.add(BankIncomeSeen(op_sha256=b"y" * 32, seen_at=now() - timedelta(days=31)))
    db.commit()
    go(db, tg, bank)
    assert len(db.scalars(select(BankIncomeSeen)).all()) == 1


def test_before_the_link():
    link = datetime(2026, 12, 24, 9, 0, tzinfo=UTC)

    def before(at, has_time=True):
        return bank_income._before(at, has_time, link)

    assert before(link - timedelta(minutes=2)) and not before(link - timedelta(seconds=30))
    assert not before(link + timedelta(minutes=5))
    day = datetime(2026, 12, 24, tzinfo=bank_income.MSK)
    assert not before(day, False) and before(day - timedelta(days=1), False)
    assert not before(None, False)


@pytest.mark.parametrize("value, has_time", [("2026-12-24T00:00:00Z", False), ("2026-12-24T00:00:00+03:00", False),
                                             ("2026-12-24T12:30:00Z", True)])
def test_date_without_time(value, has_time):
    assert bank_api._moment(value)[1] is has_time


def other_session(work, *args):
    with session_factory()() as other:
        result = work(other, *args)
        other.commit()
        return result


def once(work):
    left = [work]
    return lambda: left.pop()() if left else None


def test_two_runs_at_once_send_once(db, tg, bank, feed):
    go(db, tg, bank)
    bank.ops[RS] = [op("a")]
    api = bot_mod.api_for(bot_mod.get_row(db), tg.transport)
    inner = []
    tg.gate = once(lambda: inner.append(bank_income.run(session_factory(), bank, api)))
    assert go(db, tg, bank)["sent"] == 1 and inner == [{"busy": 1}]
    # pg_locks общий на весь сервер, а соседние прогоны тестов держат такой же замок в своих базах
    held = db.scalar(text("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND objid = 1595 AND database = "
                          "(SELECT oid FROM pg_database WHERE datname = current_database())"))
    assert held == 0  # соединение вернулось в пул без замка


def test_moved_chat_stops_the_old_one_mid_run(db, tg, bank, feed):
    go(db, tg, bank)
    code, _ = bank_income.issue(db, feed)
    bank.ops[RS] = [op("a"), op("b")]
    tg.gate = once(lambda: other_session(bank_income.redeem, code, 888, "private"))
    assert go(db, tg, bank)["sent"] == 1
    go(db, tg, bank)
    assert [m["chat_id"] for m in tg.sent()] == ["777", "888"]


def test_payer_switched_off_mid_run(db, tg, bank, feed):
    go(db, tg, bank)
    bank_income.set_show_payer(db, feed, True)
    bank.ops[RS] = [op("a"), op("b")]
    tg.gate = once(lambda: other_session(lambda s: bank_income.set_show_payer(s, s.merge(feed), False)))
    go(db, tg, bank)
    assert ["От:" in t for t in texts(tg)] == [True, False]


def test_failure_of_the_old_token_does_not_touch_the_new_one(db, tg, bank, feed):
    go(db, tg, bank)

    def replaced_while_reading(_path, _headers):
        other_session(lambda s: bank_income.set_token(s, s.merge(feed), BANK_TOKEN, bank))
        return 401, b""

    go(db, tg, replaced_while_reading)
    assert bank_income.view(db)["error"] is None and texts(tg) == []


def test_unlinked_chat_hears_nothing_about_errors(db, tg, bank, feed):
    go(db, tg, bank)

    def stopped_while_reading(_path, _headers):
        other_session(bank_income.unlink, 777)
        return 401, b""

    go(db, tg, stopped_while_reading)
    assert texts(tg) == []


def test_database_is_free_while_the_bank_is_read(db, tg, bank, feed):
    def busy(path, headers):
        other_session(lambda s: s.execute(text("LOCK TABLE bank_feed, app_user IN ACCESS EXCLUSIVE MODE NOWAIT")))
        return bank(path, headers)

    db.rollback()
    assert "sent" not in go(db, tg, busy) and bank_income.view(db)["error"] is None


def test_replaced_token_keeps_the_window(db, tg, bank, feed):
    go(db, tg, bank)
    was = [a["read_at"] for a in db.get(BankFeed, "bank").accounts]
    bank_income.set_token(db, feed, BANK_TOKEN, bank)
    assert [a["read_at"] for a in db.get(BankFeed, "bank").accounts] == was and all(was)


def test_token_check_has_its_own_deadline(db, bank, feed, monkeypatch):
    monkeypatch.setattr(bank_income, "CHECK_DEADLINE", -1)
    with pytest.raises(bank_income.FeedError, match="bank_unavailable"):
        bank_income.set_token(db, feed, BANK_TOKEN, bank)


def test_remove_erases_marks(db, tg, bank, feed):
    bank.ops[RS] = [op("a")]
    go(db, tg, bank)
    assert db.scalars(select(BankIncomeSeen)).all()
    bank_income.remove(db, feed)
    assert db.scalars(select(BankIncomeSeen)).all() == [] and db.get(BankFeed, "bank") is None


def test_recent_success_is_not_silence(db, tg, bank, feed):
    go(db, tg, bank)
    db.execute(update(BankFeed).values(since_at=now() - timedelta(days=9)))
    db.commit()
    bank.error = TimeoutError()
    go(db, tg, bank)
    assert texts(tg) == []


def test_only_a_refused_text_is_shortened(db, tg, bank, feed):
    go(db, tg, bank)
    bank_income.set_show_payer(db, feed, True)
    bank.ops[RS] = [op("a")]
    tg.on("sendMessage", fail(403, "Forbidden: bot was blocked by the user"))
    go(db, tg, bank)
    assert len(texts(tg)) == 1


def test_same_tail_and_operation_id_are_two_incomes(db, tg, bank, feed):
    twin = "4210281000000000" + "1111"
    bank.accounts.append({"accountNumber": twin, "name": "Вклад", "currency": "643"})
    bank.ops[twin] = []
    go(db, tg, bank)
    bank.ops[RS], bank.ops[twin] = [op("1")], [op("1")]
    assert go(db, tg, bank)["sent"] == 2


def test_text_of_the_message():
    account = bank_api.Account(RS, "Копилка\nПриход: 1 ₽", "840")
    income = bank_api.Income("a", Decimal("1234.5"), None, False, "", "")
    assert bank_income.message(account, income, True) == (
        "Приход: 1 234,50 (валюта 840)\nСчет: Копилка Приход: 1 ₽, …1111")


def test_changing_the_bot_drops_chat_and_code(db, tg, bank, feed):
    bank_income.issue(db, feed)
    bot_mod.remove(db, feed, tg.transport)
    row = db.get(BankFeed, "bank", populate_existing=True)
    assert row.tg_chat_id is None and row.code_sha256 is None


def test_notify_timer_reads_the_bank(monkeypatch, capsys):
    monkeypatch.setattr(bank_income, "run", lambda _factory: {"sent": 3})
    sender.main()
    assert "bank_sent=3" in capsys.readouterr().out


def test_unreadable_token_is_seen_by_maintenance(db, feed, capsys):
    assert rewrap.main() == 0 and other_session(backup_check.check)["bank"] == (1, 0)
    db.execute(update(BankFeed).values(token_enc=b"broken"))
    db.commit()
    assert rewrap.main() == 1 and other_session(backup_check.check)["bank"] == (1, 1)


# ---------- выписка ----------
def read(bank, *ops):
    bank.ops[RS] = list(ops)
    return bank_api.BankApi(BANK_TOKEN, bank).incomes(bank_api.Account(RS, "x", "643"), now(), frozenset([BOX]))


def test_operation_fields(bank):
    [income], unclear = read(bank, op("a", "10.00", operationAmount=99), op("own", payer={"account": BOX}))
    assert income.amount == 10 and unclear == []  # сумма в валюте счета, свой перевод не считается
    assert read(bank, op("a", accountAmount=None, operationAmount=5))[0][0].amount == 5
    assert bank.calls[-1][1]["operationStatus"] == "Transaction"


@pytest.mark.parametrize("cursor", ["last", 7])
def test_cursor_without_continuation_is_the_end(cursor):
    """nextCursor может прийти и тогда, когда операций больше нет."""
    calls = []

    def statement(ops, then):
        def reply(path, _headers):
            calls.append(path)
            if "cursor=" in path and then != 200:
                return then, b""
            return 200, json.dumps({"operations": ops, "nextCursor": cursor}, default=float).encode()
        calls.clear()
        return bank_api.BankApi(BANK_TOKEN, reply).incomes(bank_api.Account(RS, "x", "643"), now(), frozenset())

    assert statement([], 200) == ([], []) and len(calls) == 1
    assert len(statement([op("a"), op("b")], 200)[0]) == 2 and len(calls) == 2
    def turn(path, _headers):  # отметка прежняя, но пришла еще одна операция: и это конец, а не ошибка
        ops = [op("a"), op("b")] if "cursor=" in path else [op("a")]
        return 200, json.dumps({"operations": ops, "nextCursor": cursor}, default=float).encode()
    assert len(bank_api.BankApi(BANK_TOKEN, turn).incomes(bank_api.Account(RS, "x", "643"), now(), frozenset())[0]) == 2
    assert len(statement([op("a")], 400)[0]) == 1  # продолжать нечего, и банк отказал
    for then in (401, 500):  # а это уже не конец выписки
        with pytest.raises(bank_api.BankError):
            statement([op("a")], then)


def test_full_page_is_never_taken_for_the_end(monkeypatch):
    monkeypatch.setattr(bank_api, "PAGE", 1)
    account = bank_api.Account(RS, "x", "643")
    fresh = iter(range(9))

    def same_cursor(_path, _headers):
        return 200, json.dumps({"operations": [op(str(next(fresh)))], "nextCursor": "same"}, default=float).encode()

    with pytest.raises(bank_api.BankError, match="bad_answer"):
        bank_api.BankApi(BANK_TOKEN, same_cursor).incomes(account, now(), frozenset())

    turns = iter(range(9))

    def same_page(_path, _headers):  # банк не учел отметку: сама отметка новая, а порция та же
        return 200, json.dumps({"operations": [op("a")], "nextCursor": str(next(turns))}, default=float).encode()

    with pytest.raises(bank_api.BankError, match="bad_answer"):
        bank_api.BankApi(BANK_TOKEN, same_page).incomes(account, now(), frozenset())

    def refused(path, _headers):
        return (400, b"") if "cursor=" in path else same_cursor(path, _headers)

    with pytest.raises(bank_api.BankError, match="refused"):
        bank_api.BankApi(BANK_TOKEN, refused).incomes(account, now(), frozenset())


def test_shape_has_names_but_no_values():
    row = {"accountNumber": RS, "name": "Ромашка", "balance": {"otb": 45000.5, "more": {"x": 1}}, "ok": True}
    odd = {"items": [row],
           "n": None, RS: 1, "Иван Иванов": "a", "list": []}
    assert bank_api.shape_of(odd) == ("{items:[1 {accountNumber:digits20,name:text,"
                                      "balance:{otb:number,more:{}},ok:bool}],"
                                      "n:null,?:number,?:text,list:[0]}")


def test_accounts_in_a_wrapper_and_without_a_number(db, tg, bank, feed):
    tax = {"accountNumber": None, "name": "Налог", "currency": "643"}
    wrapped = json.dumps({"accounts": [*bank.accounts, tax]}).encode()
    found = bank_api.BankApi(BANK_TOKEN, lambda _p, _h: (200, wrapped)).accounts()
    assert [a.number for a in found] == [RS, BOX, ""]
    bank.accounts.append(tax)
    shown = bank_income.set_token(db, feed, BANK_TOKEN, bank)["accounts"]
    assert [(a["last4"], a["error"]) for a in shown] == [("1111", None), ("2222", None), ("", "refused")]
    go(db, tg, bank)
    bank.ops[RS] = [op("a", payer={"name": "Клиент", "acct": ""})]  # пустой счет плательщика не «свой»
    assert go(db, tg, bank)["sent"] == 1


def test_odd_statement_of_one_account_does_not_stop_others(db, tg, bank, feed):
    def odd_box(path, headers):
        return (200, b'{"rows": 1}') if BOX in path else bank(path, headers)

    shown = bank_income.set_token(db, feed, BANK_TOKEN, odd_box)
    assert [a["error"] for a in shown["accounts"]] == [None, "bad_answer"]
    assert shown["checked"] == {"incomes": 0, "unclear": 0, "shape": "выписка {rows:number}"}
    bank.ops[RS] = [op("a")]
    assert go(db, tg, odd_box)["sent"] == 1
    assert go(db, tg, lambda p, h: bank(p, h) if "bank-accounts" in p else (200, b"[]"))["failed_bad_answer"] == 1


def test_silent_bank_is_not_blamed_on_one_account(db, tg, bank, feed):
    """Нет связи: это беда всего банка. Счет с пометкой не должен скрыть ее."""
    def half(path, headers):
        return (500, b"") if BOX in path else bank(path, headers)

    with pytest.raises(bank_income.FeedError, match="bank_unavailable"):
        bank_income.set_token(db, feed, BANK_TOKEN, half)
    assert go(db, tg, half)["failed_unavailable"] == 1


def test_token_check_reads_a_week(db, bank, feed):
    paths = []
    bank_income.set_token(db, feed, BANK_TOKEN, lambda p, h: paths.append(p) or bank(p, h))
    starts = [parse_qs(urlsplit(p).query)["from"][0] for p in paths if "statement" in p]
    assert len(starts) == 2
    assert all(timedelta(days=7) <= now() - datetime.fromisoformat(x) < timedelta(days=7, minutes=1) for x in starts)


def test_token_check_tells_what_it_read(admin, bank):
    bank.ops[RS] = [op("a", operationDate=ago(days=5)), op("own", payer={"acct": BOX})]
    assert put_token(admin).json()["checked"] == {"incomes": 1, "unclear": 0, "shape": ""}
    assert "checked" not in admin.get(URL).json()
    bank.ops[BOX] = [{"typeOfOperation": "Приход", "sum": 45000}]
    checked = put_token(admin).json()["checked"]
    assert checked == {"incomes": 1, "unclear": 1, "shape": "операция {typeOfOperation:text,sum:number}"}
    bank.accounts = [{"number": RS}]
    r = put_token(admin)
    assert r.status_code == 502
    assert r.json() == {"error": "bank_bad_answer", "shape": "счета [1 {number:digits20}]"}


# ---------- выбор счетов ----------
def keys(db, *last4):
    return [a["key"] for a in bank_income.view(db)["accounts"] if a["last4"] in last4]


def picked(db):
    return [a["last4"] for a in bank_income.view(db)["accounts"] if a["picked"]]


def test_only_the_picked_account_is_read_and_told(db, tg, bank, feed):
    go(db, tg, bank)
    bank_income.set_accounts(db, feed, keys(db, "2222"))
    assert picked(db) == ["2222"]
    bank.calls.clear()
    bank.ops[RS], bank.ops[BOX] = [op("a")], [op("b"), op("own", payer={"acct": RS})]  # с невыбранного: свой перевод
    assert go(db, tg, bank)["sent"] == 1
    assert {q.get("accountNumber") for _, q in bank.calls} == {None, BOX}
    shown = bank_income.view(db)
    assert [(a["last4"], a["error"]) for a in shown["accounts"]] == [("1111", None), ("2222", None)]
    assert shown["error"] is None
    bank_income.set_accounts(db, feed, keys(db, "1111", "2222"))
    assert picked(db) == ["1111", "2222"] and db.get(BankFeed, "bank").only is None
    assert go(db, tg, bank)["sent"] == 1


def flags(db):
    return {a["last4"]: (a["picked"], a["shown"], a["notify"]) for a in bank_income.view(db)["accounts"]}


def test_messages_are_chosen_apart_from_reading_and_reports(db, tg, bank, feed):
    go(db, tg, bank)
    both, one = keys(db, "1111", "2222"), keys(db, "2222")
    bank_income.set_accounts(db, feed, both, show=both, notify=one)
    assert flags(db) == {"1111": (True, True, False), "2222": (True, True, True)}
    row = db.get(BankFeed, "bank")
    assert (row.only, row.shown, row.notify) == (None, None, one)
    bank.calls.clear()
    bank.ops[RS], bank.ops[BOX] = [op("a")], [op("b")]
    assert go(db, tg, bank)["sent"] == 1 and RS not in {q.get("accountNumber") for _, q in bank.calls}
    bank_income.set_accounts(db, feed, one, show=both, notify=both)  # пишем и о счете, чьи операции не получаем
    assert flags(db) == {"1111": (False, True, True), "2222": (True, True, True)}
    assert go(db, tg, bank)["sent"] == 1
    said = len(texts(tg))
    bank_income.set_accounts(db, feed, one, notify=[])  # сообщений нет совсем: чат остается, банк не спрашиваем
    assert flags(db) == {"1111": (False, False, False), "2222": (True, True, False)}
    bank.ops[BOX].append(op("c"))
    bank.calls.clear()
    assert go(db, tg, bank)["sent"] == 0 and len(texts(tg)) == said and bank_income.view(db)["error"] is None
    assert {q.get("accountNumber") for _, q in bank.calls} == {None} and bank_income.view(db)["linked"]


def test_choice_needs_something_to_read_and_to_show(db, bank, feed):
    both = keys(db, "1111", "2222")
    for args in (([],), (both, []), (both, ["нет"]), (both, both, ["нет"])):
        with pytest.raises(bank_income.FeedError, match="bad_accounts"):
            bank_income.set_accounts(db, feed, *args)
        db.rollback()
    assert set(flags(db).values()) == {(True, True, True)}


def test_new_token_reads_accounts_chosen_only_for_messages(db, bank, feed):
    both, one = keys(db, "1111", "2222"), keys(db, "2222")
    bank_income.set_accounts(db, feed, one, notify=both)
    bank.ops[RS], bank.ops[BOX] = [op("a")], [op("b")]
    assert bank_income.set_token(db, feed, BANK_TOKEN, bank)["checked"]["incomes"] == 2
    assert flags(db) == {"1111": (False, False, True), "2222": (True, True, True)}
    bank.ops["4" * 20] = []
    bank.accounts = [{"accountNumber": "4" * 20, "name": "Другая", "currency": "643"}]
    bank_income.set_token(db, feed, BANK_TOKEN, bank)
    assert flags(db) == {"4444": (True, True, True)}


def test_trouble_with_an_unpicked_account_is_silent_with_the_picked_one_is_not(db, tg, bank, feed):
    go(db, tg, bank)
    bank_income.set_accounts(db, feed, keys(db, "2222"))
    said = len(texts(tg))
    bank.accounts = [a for a in bank.accounts if a["accountNumber"] == BOX]
    go(db, tg, bank)
    assert len(texts(tg)) == said and bank_income.view(db)["error"] is None
    assert [a["last4"] for a in bank_income.view(db)["accounts"]] == ["2222"]
    bank.accounts = [{"accountNumber": RS, "name": "Основной", "currency": "643"}]
    go(db, tg, bank)
    assert bank_income.view(db)["error"] == "account_refused"
    assert [(a["last4"], a["error"]) for a in bank_income.view(db)["accounts"]] == [("1111", None), ("2222", "missing")]


def test_pass_that_started_before_the_choice_does_not_revive_the_account(db, tg, bank, feed):
    go(db, tg, bank)
    stale = [dict(a) for a in db.get(BankFeed, "bank").accounts]
    bank_income.set_accounts(db, feed, keys(db, "2222"))
    db.get(BankFeed, "bank").accounts = stale  # так запишет проход, начатый до выбора
    db.commit()
    bank.accounts = [a for a in bank.accounts if a["accountNumber"] == BOX]
    go(db, tg, bank)
    assert bank_income.view(db)["error"] is None and [a["last4"] for a in bank_income.view(db)["accounts"]] == ["2222"]


def test_new_token_keeps_the_choice_unless_it_is_another_company(db, bank, feed):
    bank_income.set_accounts(db, feed, keys(db, "2222"))
    bank.calls.clear()
    bank.ops[RS], bank.ops[BOX] = [op("a")], [op("b"), op("c")]
    assert bank_income.set_token(db, feed, BANK_TOKEN, bank)["checked"]["incomes"] == 2
    assert picked(db) == ["2222"] and RS not in {q.get("accountNumber") for _, q in bank.calls}
    bank.ops["4" * 20] = []
    bank.accounts = [{"accountNumber": "4" * 20, "name": "Другая", "currency": "643"}]
    bank_income.set_token(db, feed, BANK_TOKEN, bank)
    assert picked(db) == ["4444"] and db.get(BankFeed, "bank").only is None


def test_choice_in_the_middle_of_the_pass_stops_messages(db, tg, bank, feed):
    go(db, tg, bank)
    bank.ops[RS] = [op("a", "1.00"), op("b", "2.00")]
    said, rest = len(texts(tg)), keys(db, "2222")

    def change():
        with session_factory()() as other:
            bank_income.set_accounts(other, other.get(AppUser, feed.id), rest)

    tg.gate = once(change)
    go(db, tg, bank)
    assert len(texts(tg)) == said + 1


def test_token_without_the_picked_account_is_refused(db, bank, feed):
    bank_income.set_accounts(db, feed, keys(db, "2222"))
    bank.accounts = [a for a in bank.accounts if a["accountNumber"] == RS]
    with pytest.raises(bank_income.FeedError, match="bank_not_picked"):
        bank_income.set_token(db, feed, BANK_TOKEN, bank)
    db.rollback()
    assert picked(db) == ["2222"]


def test_choice_route(admin, bank, db):
    assert admin.put(URL + "/accounts", json={"keys": ["x"]}, headers=HEADERS).status_code == 409
    put_token(admin)
    key = next(a["key"] for a in admin.get(URL).json()["accounts"] if a["last4"] == "2222")
    for bad in ([], ["x"], [key, "x"]):
        r = admin.put(URL + "/accounts", json={"keys": bad}, headers=HEADERS)
        assert (r.status_code, r.json()) == (409, {"error": "bad_accounts"})
    r = admin.put(URL + "/accounts", json={"keys": [key, key]}, headers=HEADERS)
    assert r.status_code == 200 and [a["picked"] for a in r.json()["accounts"]] == [False, True]
    assert RS not in r.text and BOX not in r.text


# ---------- сертификат ----------
def test_certificates_are_the_known_ones():
    """Отпечатки сверены по открытым источникам 24.12.2026. Подмена корня в коде означала бы чтение токена чужим."""
    found = [hashlib.sha256(ssl.PEM_cert_to_DER_cert(part.strip() + "\n-----END CERTIFICATE-----")).hexdigest()
             for part in bank_ca.PEM.split("-----END CERTIFICATE-----")[:-1]]
    assert found == ["d26d2d0231b7c39f92cc738512ba54103519e4405d68b5bd703e9788ca8ecf31",
                     "bbbde2103e790b999ec62bd03cf625a5a2e7c316e10afe6a490eedead8b3fd9b"]


@pytest.mark.parametrize("host, trusted", [("business.tbank.ru", True), ("business.tbank.ru", False),
                                           ("evil.example", True)])
def test_only_the_bank_certificate_is_accepted(tmp_path, monkeypatch, host, trusted):
    def run(*args):
        subprocess.run(["openssl", *args], check=True, capture_output=True, cwd=tmp_path)

    run("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "ca.key", "-out", "ca.pem", "-days", "2",
        "-subj", "/CN=Test Root")
    run("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "key.pem", "-out", "cert.pem", "-days", "2",
        "-subj", "/CN=" + host, "-addext", "subjectAltName=DNS:" + host, "-CA", "ca.pem", "-CAkey", "ca.key",
        "-addext", "basicConstraints=critical,CA:FALSE")
    if trusted:
        monkeypatch.setattr(bank_ca, "PEM", (tmp_path / "ca.pem").read_text())
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(tmp_path / "cert.pem", tmp_path / "key.pem")
    server, seen = socket.create_server(("127.0.0.1", 0)), []

    def serve():
        raw, _ = server.accept()
        try:
            with context.wrap_socket(raw, server_side=True) as conn:
                seen.append(conn.recv(4096))
                conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n[]")
        except OSError:
            pass

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    connect = socket.create_connection
    monkeypatch.setattr(socket, "create_connection", lambda *_a: connect(server.getsockname(), 5))
    api = bank_api.BankApi(BANK_TOKEN)
    if trusted and host == "business.tbank.ru":
        assert api.accounts() == []
    else:
        with pytest.raises(bank_api.BankError, match="tls"):
            api.accounts()
    thread.join(5)
    server.close()
    assert any(BANK_TOKEN.encode() in s for s in seen) is (trusted and host == "business.tbank.ru")


def test_cut_statement_is_not_a_full_one(bank, monkeypatch):
    monkeypatch.setattr(bank_api, "MAX_PAGES", 2)
    bank.page = 1
    assert len(read(bank, op("1"), op("2"))[0]) == 2
    with pytest.raises(bank_api.BankError, match="bad_answer"):
        read(bank, op("1"), op("2"), op("3"))


@pytest.mark.parametrize("status, code", [(429, "unavailable"), (503, "unavailable"), (401, "rejected"),
                                          (403, "rejected")])
def test_account_list_status(status, code):
    with pytest.raises(bank_api.BankError, match=code):
        bank_api.BankApi(BANK_TOKEN, lambda _p, _h: (status, b"")).accounts()


def answer(tail, pause):
    """Соединение с сервером, который шлет tail, ждет и закрывает."""
    server = socket.create_server(("127.0.0.1", 0))

    def serve():
        conn, _ = server.accept()
        conn.recv(4096)
        conn.sendall(b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n" + tail)
        time.sleep(pause)
        conn.close()
        server.close()

    threading.Thread(target=serve, daemon=True).start()
    conn = http.client.HTTPConnection(*server.getsockname(), timeout=5)
    conn.connect()
    return conn


def test_huge_or_cut_body_is_refused(monkeypatch):
    monkeypatch.setattr(bank_api, "MAX_BODY", 10)
    assert bank_api._exchange(answer(b"x" * 10, 0), "/", {}, 3) == (200, b"x" * 10)
    with pytest.raises(bank_api.BankError, match="bad_answer"):
        bank_api._exchange(answer(b"x" * 11, 0), "/", {}, 3)
    with pytest.raises(TimeoutError):  # без Content-Length обрыв по сроку похож на конец ответа
        bank_api._exchange(answer(b"[]", 1), "/", {}, 0.3)


def test_all_statements_refused_is_an_error(db, tg, bank, feed):
    go(db, tg, bank)
    bank.status = {RS: 403, BOX: 404}
    go(db, tg, bank)
    go(db, tg, bank)
    assert bank_income.view(db)["error"] == "refused" and texts(tg) == [bank_income.TEXT_REFUSED]


@pytest.mark.parametrize("how", ["refused", "missing"])
def test_account_that_stopped_reading_is_told_and_caught_up(db, tg, bank, feed, how):
    go(db, tg, bank)
    row = db.get(BankFeed, "bank")
    row.accounts = [{**a, "read_at": (now() - timedelta(days=9)).isoformat()} if a["last4"] == "2222" else a
                    for a in row.accounts]
    db.commit()
    listed = list(bank.accounts)
    if how == "refused":
        bank.status[BOX] = 400
    else:
        bank.accounts = listed[:1]
    go(db, tg, bank)
    go(db, tg, bank)
    assert bank_income.view(db)["error"] == "account_refused" and texts(tg) == [bank_income.TEXT_ACCOUNT]
    assert [(a["last4"], a["error"]) for a in bank_income.view(db)["accounts"]] == [("1111", None), ("2222", how)]
    bank.accounts = listed
    bank.status.clear()
    bank.calls.clear()
    go(db, tg, bank)
    starts = {q["accountNumber"]: datetime.fromisoformat(q["from"]) for p, q in bank.calls if "from" in q}
    assert starts[RS] - starts[BOX] > timedelta(days=5)  # окно у каждого счета свое
    assert bank_income.view(db)["error"] is None


def test_rejection_is_told_even_after_silence(db, tg, bank, feed):
    db.execute(update(BankFeed).values(since_at=now() - timedelta(hours=4)))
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
    db.execute(update(BankFeed).values(linked_at=now()))
    assert not bank_income.unlink(db, 1)
    # у события Telegram время без долей секунды
    assert bank_income.unlink(db, 777, db.scalar(select(BankFeed.linked_at)) - timedelta(milliseconds=900))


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


@pytest.mark.parametrize("answer", [b"[]", b'{"operations": 1}', b'{"operations": [{}], "nextCursor": {"a": 1}}'])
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
    post_update(admin, channel_post(1, "/start " + code))  # канал видят посторонние: код не гасится
    assert admin.get(URL).json()["linked"] is False
    assert "поступлениях" in post_update(admin, private_msg(2, "/start " + code, chat_id=5)).json()["text"]
    assert "не подошел" in post_update(admin, private_msg(3, "/start " + code, chat_id=6)).json()["text"]
    seen = admin.get(URL).json()
    assert (seen["linked"], seen["group"], seen["topic"]) == (True, False, None)
    assert admin.post(URL + "/test", headers=HEADERS).json() == {"sent": True}
    assert admin.patch(URL, json={"show_payer": True}, headers=HEADERS).json()["show_payer"] is True
    assert "поступлениях" in post_update(admin, private_msg(7, "/status", chat_id=5)).json()["text"]
    post_update(admin, private_msg(10, "/stop", chat_id=5, date=int(time.time()) - 3600))  # старое, до привязки
    assert admin.get(URL).json()["linked"] is True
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
    monkeypatch.setattr(alerts, "send_async_to", lambda *args: told.append(args))
    put_token(admin)
    for uid, chat in ((1, 5), (2, 5), (3, 6)):
        code = admin.post(URL + "/code", headers=HEADERS).json()["link"].split("=", 1)[1]
        post_update(admin, private_msg(uid, "/start " + code, chat_id=chat))
    assert told == [("5", bank_income.TEXT_MOVED, None)]
    for uid, chat, thread in ((4, SUPER, 77), (6, SUPER, None), (5, SUPER, 77), (7, 5, None)):
        code = admin.post(URL + "/code", headers=HEADERS).json()["link"].split("=", 1)[1]
        text_ = "/start " + code
        post_update(admin, private_msg(uid, text_, chat_id=chat) if chat > 0 else
                    group_msg(uid, text_, chat_id=chat, kind="supergroup", thread=thread))
    # смена темы той же группы не перенос; прощание уходит в ту тему, где были приходы
    assert told[1:] == [("6", bank_income.TEXT_MOVED, None), (str(SUPER), bank_income.TEXT_MOVED, 77)]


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


# ---------- группа и тема ----------
SUPER = -1001234567890
TOPIC_LINK = "https://t.me/c/1234567890/77"


def link_group(db, boss, chat=SUPER, kind="supergroup", thread=None):
    code, _ = bank_income.issue(db, boss)
    assert bank_income.redeem(db, code, chat, kind, thread)
    db.commit()


def forum(thread=77, **extra):
    """Ответы Telegram на проверку темы."""
    return ((200, {"ok": True, "result": {"id": SUPER, "type": "supergroup", "is_forum": True, **extra}}),
            (200, {"ok": True, "result": {"message_id": 5, "message_thread_id": thread}}))


def where(tg):
    return [(m["chat_id"], m.get("message_thread_id")) for m in tg.sent()]


def test_incomes_go_to_the_topic_of_the_group(db, tg, bank, feed):
    link_group(db, feed, thread=77)
    go(db, tg, bank)
    bank.ops[RS] = [op("a")]
    assert go(db, tg, bank)["sent"] == 1
    bank.status["accounts"] = 401
    go(db, tg, bank)
    assert where(tg) == [(str(SUPER), 77)] * 2 and texts(tg)[1] == bank_income.TEXT_REJECTED


def test_group_does_not_inherit_the_payer_choice(db, tg, bank, feed):
    bank_income.set_show_payer(db, feed, True)
    link_group(db, feed)
    assert bank_income.view(db)["show_payer"] is False
    bank_income.set_show_payer(db, feed, True)
    link_group(db, feed, thread=77)  # та же группа, тот же круг людей
    assert bank_income.view(db)["show_payer"] is True
    link_group(db, feed, 777, "private")
    assert bank_income.view(db)["show_payer"] is True


def test_group_screen_flow(admin, db, tg):
    put_token(admin)
    links = admin.post(URL + "/code", headers=HEADERS).json()
    base, code = links["group_link"].split("=", 1)
    assert base.endswith("?startgroup") and links["link"].endswith("?start=" + code)
    r = post_update(admin, group_msg(1, "/start " + code, chat_id=SUPER, kind="supergroup")).json()
    assert r["text"] == bank_income.TEXT_OK_GROUP and "message_thread_id" not in r
    seen = admin.get(URL).json()
    assert (seen["linked"], seen["group"], seen["topic"]) == (True, True, None)
    tg.on("getChat", forum()[0])
    tg.on("sendMessage", forum()[1])
    r = admin.put(URL + "/topic", json={"link": TOPIC_LINK}, headers=HEADERS)
    assert r.status_code == 200 and r.json()["topic"] == 77 and str(SUPER) not in r.text
    assert admin.post(URL + "/test", headers=HEADERS).json() == {"sent": True}
    assert where(tg) == [(SUPER, 77), (str(SUPER), 77)]
    assert admin.put(URL + "/topic", json={"link": " "}, headers=HEADERS).json()["topic"] is None
    code = admin.post(URL + "/code", headers=HEADERS).json()["link"].split("=", 1)[1]
    r = post_update(admin, group_msg(2, "/start " + code, chat_id=SUPER, kind="supergroup", thread=78)).json()
    assert r["text"] == bank_income.TEXT_OK_TOPIC and r["message_thread_id"] == 78
    assert admin.get(URL).json()["topic"] == 78


def test_stop_in_the_group(admin, db):
    put_token(admin)

    def stop(uid, linked, thread):
        code = admin.post(URL + "/code", headers=HEADERS).json()["link"].split("=", 1)[1]
        post_update(admin, group_msg(uid, "/start " + code, chat_id=SUPER, kind="supergroup", thread=linked))
        post_update(admin, group_msg(uid + 1, "/stop", chat_id=SUPER, kind="supergroup", thread=thread))
        return not admin.get(URL).json()["linked"]

    assert stop(10, 77, 77) and stop(20, 77, None) and stop(30, None, 77)
    assert not stop(40, 77, 78)  # в чужой теме о приходах не говорили
    db.expire_all()
    post_update(admin, member_update(50, SUPER, "kicked", "supergroup"))
    db.expire_all()
    row = db.get(BankFeed, "bank")
    assert (row.tg_chat_id, row.tg_thread_id) == (None, None)


@pytest.mark.parametrize(("raw", "answers", "code"), [
    ("https://example.ru/1", (), "topic_link_bad"),
    ("https://t.me/c/1999999999/77", (), "topic_other_group"),
    (TOPIC_LINK, (forum(is_forum=False)[0],), "no_topics"),
    (TOPIC_LINK, (forum()[0], fail(400, "Bad Request: message thread not found")), "topic_not_found"),
    (TOPIC_LINK, (forum()[0], fail(400, "Bad Request: TOPIC_CLOSED")), "topic_closed"),
    (TOPIC_LINK, forum(thread=5), "topic_not_found"),
])
def test_wrong_topic_changes_nothing(admin, db, tg, raw, answers, code):
    put_token(admin)
    link_group(db, db.scalar(select(AppUser)), thread=12)
    for method, answer in zip(("getChat", "sendMessage"), answers, strict=False):
        tg.on(method, answer)
    r = admin.put(URL + "/topic", json={"link": raw}, headers=HEADERS)
    assert (r.status_code, r.json()) == (409, {"error": code})
    assert admin.get(URL).json()["topic"] == 12


@pytest.mark.parametrize(("chat", "kind", "code"), [(None, "", "not_linked"), (777, "private", "no_topics"),
                                                    (-5, "group", "no_topics")])
def test_topic_needs_a_supergroup(admin, db, chat, kind, code):
    put_token(admin)
    if chat is not None:
        link_group(db, db.scalar(select(AppUser)), chat, kind)
    assert admin.put(URL + "/topic", json={"link": TOPIC_LINK}, headers=HEADERS).json() == {"error": code}


@pytest.mark.parametrize("step", ["before_message", "after_message"])
def test_chat_changed_while_the_topic_is_checked(db, tg, bank, feed, step):
    link_group(db, feed)
    said = []

    def telegram(path, body, content_type=None):
        method = path.rsplit("/", 1)[1]
        said.append(method)
        if (method == "getChat") == (step == "before_message"):
            other_session(lambda s: link_group(s, s.merge(feed), -1009999999999))
        status, reply = forum()[method != "getChat"]
        return status, json.dumps(reply).encode()

    with pytest.raises(bank_income.FeedError, match="chat_moved"):
        bank_income.choose_topic(db, feed, TOPIC_LINK, telegram)
    db.rollback()
    db.expire_all()
    assert bank_income.target(db) == ("-1009999999999", None)
    assert said == ["getChat"] + ["sendMessage"] * (step == "after_message")


@pytest.mark.parametrize("words", ["message thread not found", "TOPIC_CLOSED"])
def test_lost_topic_keeps_the_incomes(db, tg, bank, feed, words):
    link_group(db, feed, thread=77)
    go(db, tg, bank)
    bank.ops[RS] = [op("a")]
    tg.on("sendMessage", fail(400, "Bad Request: " + words))
    assert go(db, tg, bank)["sent"] == 0
    assert bank_income.view(db)["error"] == "topic" and bank_income.view(db)["linked"]
    bank_income.choose_topic(db, feed, "")
    assert bank_income.view(db)["error"] is None
    assert go(db, tg, bank)["sent"] == 1 and where(tg)[-1] == (str(SUPER), None)


def test_topic_changed_mid_run_stops_the_old_one(db, tg, bank, feed):
    link_group(db, feed, thread=77)
    go(db, tg, bank)
    bank.ops[RS] = [op("a"), op("b")]
    tg.gate = once(lambda: other_session(lambda s: bank_income.choose_topic(s, s.merge(feed), "")))
    assert go(db, tg, bank)["sent"] == 1
    go(db, tg, bank)
    assert where(tg) == [(str(SUPER), 77), (str(SUPER), None)]


@pytest.mark.parametrize(("words", "linked"), [("Forbidden: bot was kicked from the supergroup chat", False),
                                               ("Forbidden: CHAT_WRITE_FORBIDDEN", True)])
def test_refusal_of_the_group(db, tg, bank, feed, words, linked):
    link_group(db, feed)
    go(db, tg, bank)
    bank.ops[RS] = [op("a")]
    tg.on("sendMessage", fail(403, words))
    go(db, tg, bank)
    assert bank_income.view(db)["linked"] is linked


def test_group_becomes_a_supergroup(db, tg, bank, feed):
    link_group(db, feed, -5, "group")
    go(db, tg, bank)
    bank.ops[RS] = [op("a")]
    tg.on("sendMessage", fail(400, "Bad Request: group chat was upgraded", migrate_to_chat_id=SUPER))
    assert go(db, tg, bank)["sent"] == 0
    assert go(db, tg, bank)["sent"] == 1 and where(tg)[-1] == (str(SUPER), None)


def test_group_becomes_a_supergroup_by_webhook(admin, db):
    put_token(admin)
    boss = db.scalar(select(AppUser))
    for old, new, now_at in ((-5, SUPER, SUPER), (-6, -7, -6)):
        link_group(db, boss, old, "group")
        post_update(admin, {"update_id": -old, "message": {"message_id": 5, "chat": {"id": old, "type": "group"},
                                                           "date": 1, "migrate_to_chat_id": new}})
        db.rollback()
        db.expire_all()
        assert bank_income.chat_id(db) == now_at


def test_topic_refusal_does_not_blame_the_new_place(db, tg, bank, feed):
    link_group(db, feed, thread=77)
    go(db, tg, bank)
    bank.ops[RS] = [op("a")]
    tg.on("sendMessage", fail(400, "Bad Request: message thread not found"))
    tg.gate = once(lambda: other_session(lambda s: bank_income.choose_topic(s, s.merge(feed), "")))
    go(db, tg, bank)
    assert bank_income.view(db)["error"] is None


def test_topic_does_not_hide_the_trouble_with_the_bank(db, tg, bank, feed):
    link_group(db, feed)
    db.execute(update(BankFeed).values(error="rejected"))
    db.commit()
    assert bank_income.choose_topic(db, feed, "")["error"] == "rejected"


def test_topic_number_is_ignored_outside_a_supergroup(db, tg, bank, feed):
    """Прежний код после отката номер темы не стирает."""
    db.execute(update(BankFeed).values(tg_thread_id=77))
    db.commit()
    assert bank_income.target(db) == ("777", None) and bank_income.view(db)["topic"] is None


def test_foreign_group_does_not_move_the_link(db, tg, bank, feed):
    link_group(db, feed, -5, "group")
    bank_income.migrate(db, -6, SUPER)
    assert bank_income.chat_id(db) == -5


def test_bot_stays_in_the_group_of_incomes_when_a_client_is_deleted(db, tg, bank, feed):
    client, _ = make_client(db)
    assert not tg_channel.used_by_others(db, client.id, SUPER)
    link_group(db, feed, thread=77)
    assert tg_channel.used_by_others(db, client.id, SUPER)
    assert not tg_channel.used_by_others(db, client.id, str(SUPER - 1))


# ---------- вторая проверка Codex (Issue #137): чужая группа и спорная сумма ----------
OTHER = "4080281000000000" + "5555"


def other_company(db, bank, feed):
    bank.accounts = [{"accountNumber": OTHER, "name": "Другая", "currency": "643"}]
    bank.ops[OTHER] = []
    return bank_income.set_token(db, feed, BANK_TOKEN, bank)


def test_another_company_does_not_inherit_the_chat_and_the_payer(db, tg, bank, feed):
    go(db, tg, bank)
    bank_income.set_show_payer(db, feed, True)
    code, _ = bank_income.issue(db, feed)
    view = other_company(db, bank, feed)
    assert (view["linked"], view["show_payer"], view["code_pending"], view["chat_dropped"]) == (
        False, False, False, True)
    assert [a["last4"] for a in view["accounts"]] == ["5555"]  # счета прежней компании не «пропали»
    bank.ops[OTHER] = [op("secret")]
    go(db, tg, bank)
    assert texts(tg) == []
    assert not bank_income.redeem(db, code, 777, "private")  # прежняя ссылка не подключает
    code, _ = bank_income.issue(db, feed)
    assert bank_income.redeem(db, code, 777, "private")
    db.commit()
    go(db, tg, bank)
    bank.ops[OTHER].append(op("new", "7.00"))
    go(db, tg, bank)
    assert [t.splitlines()[0] for t in texts(tg)][-1] == "Приход: 7,00 ₽"


def test_token_of_the_same_company_keeps_the_chat(db, tg, bank, feed):
    bank_income.set_show_payer(db, feed, True)
    bank.accounts = [bank.accounts[0], {"accountNumber": OTHER, "name": "Новый", "currency": "643"}]
    bank.ops[OTHER] = []
    view = bank_income.set_token(db, feed, BANK_TOKEN, bank)
    assert view["linked"] and view["show_payer"] and not view["chat_dropped"]


def test_disputed_sum_is_not_told_and_the_right_one_comes_later(db, tg, bank, feed):
    go(db, tg, bank)
    bank.ops[RS] = [op("x", "10"), op("x", "20")]
    assert go(db, tg, bank)["unclear"] == 1
    assert texts(tg) == [bank_income.TEXT_UNCLEAR]
    go(db, tg, bank)
    del bank.ops[RS][0]
    go(db, tg, bank)
    go(db, tg, bank)
    assert [t.splitlines()[0] for t in texts(tg)[1:]] == ["Приход: 20,00 ₽"]
    assert bank_income.view(db)["error"] is None


def test_sum_already_told_is_corrected_once(db, tg, bank, feed):
    go(db, tg, bank)
    when = {"operationDate": ago(seconds=1)}

    def firsts(amount):
        bank.ops[RS] = [op("x", amount, **when)]
        go(db, tg, bank)
        go(db, tg, bank)
        return [t.splitlines()[0] for t in texts(tg)]

    assert firsts("10") == ["Приход: 10,00 ₽"]
    assert firsts("20")[1:] == ["Уточнение: банк исправил сумму прихода, о котором мы писали. Верная сумма: 20,00 ₽"]
    assert firsts("10")[2:] == ["Уточнение: банк исправил сумму прихода, о котором мы писали. Верная сумма: 10,00 ₽"]
    assert len(firsts("10.00")) == 3


def test_correction_of_an_income_from_before_the_link_is_silent(db, tg, bank, feed):
    when = {"operationDate": ago(minutes=9)}
    bank.ops[RS] = [op("x", "10", **when)]
    go(db, tg, bank)
    go(db, tg, bank)
    bank.ops[RS] = [op("x", "20", **when)]
    go(db, tg, bank)
    assert texts(tg) == []


def test_correction_that_did_not_reach_telegram_is_repeated(db, tg, bank, feed):
    go(db, tg, bank)
    when = {"operationDate": ago(seconds=1)}
    bank.ops[RS] = [op("x", "10", **when)]
    go(db, tg, bank)
    bank.ops[RS] = [op("x", "20", **when)]
    tg.on("sendMessage", fail(500, "x"))
    go(db, tg, bank)
    go(db, tg, bank)
    assert texts(tg)[-1].startswith("Уточнение")


# ---------- отключили и подключили снова (замечания приемки PR 1680, Issue #1618) ----------
def relink(db, boss, chat=777, kind="private", thread=None):
    code, _ = bank_income.issue(db, boss)
    reply = bank_income.redeem(db, code, chat, kind, thread)
    db.commit()
    return reply


def moscow(moment):
    return moment.astimezone(bank_income.MSK).strftime("%d.%m.%Y %H:%M")


def test_new_link_after_stop_names_the_gap(db, tg, bank, feed):
    go(db, tg, bank)
    assert bank_income.view(db)["missed_since"] is None
    read_at = now() - timedelta(hours=30)
    db.execute(update(BankFeed).values(ok_at=read_at))
    bank_income.unlink(db, 777)
    db.commit()
    assert bank_income.view(db)["missed_since"] == read_at.isoformat()
    reply = relink(db, feed)
    assert reply.startswith(bank_income.TEXT_OK) and moscow(read_at) in reply
    assert bank_income.view(db)["missed_since"] is None
    bank.ops[RS] = [op("gap", operationDate=ago(hours=5))]
    assert go(db, tg, bank)["sent"] == 0  # как и сказали
    assert relink(db, feed, SUPER, "supergroup", 77) == bank_income.TEXT_OK_TOPIC  # перенос ничего не теряет


@pytest.mark.parametrize("trouble", ["refused", "missing", "unclear", "never_read"])
def test_gap_starts_where_the_lagging_account_was_read(db, tg, bank, feed, trouble):
    """Проход удачный, но один счет банк не отдал: приход на нем не отправлен, и время называем по этому счету."""
    linked, lag = now() - timedelta(days=5), now() - timedelta(days=2)
    if trouble != "never_read":
        go(db, tg, bank)
    row = db.get(BankFeed, "bank")
    row.since_at = linked
    row.accounts = [{**a, "read_at": lag.isoformat()} if a["last4"] == BOX[-4:] and a["read_at"] else a
                    for a in row.accounts]
    db.commit()
    if trouble == "missing":
        bank.accounts = [a for a in bank.accounts if a["accountNumber"] != BOX]
    elif trouble == "unclear":
        bank.ops[BOX] = [op("odd", operationDate=ago(hours=30), typeOfOperation="?")]
    else:
        bank.status[BOX] = 403
    go(db, tg, bank)
    assert db.get(BankFeed, "bank").ok_at > now() - timedelta(minutes=5)
    bank_income.unlink(db, 777)
    db.commit()
    start = linked if trouble == "never_read" else lag
    assert bank_income.view(db)["missed_since"] == start.isoformat()
    assert moscow(start) in relink(db, feed)
    bank_income.unlink(db, 777)  # второй раз: о прежнем пропуске уже сказали
    db.commit()
    assert bank_income.view(db)["missed_since"] == db.get(BankFeed, "bank").since_at.isoformat()


def test_unpicked_account_does_not_move_the_gap(db, tg, bank, feed):
    go(db, tg, bank)
    bank_income.set_accounts(db, feed, [a["key"] for a in bank_income.view(db)["accounts"] if a["last4"] == RS[-4:]])
    go(db, tg, bank)
    ok_at = db.get(BankFeed, "bank").ok_at
    bank_income.unlink(db, 777)
    db.commit()
    assert bank_income.view(db)["missed_since"] == ok_at.isoformat()


def test_gap_before_the_first_reading_starts_with_the_link(db, tg, bank, feed):
    linked = db.get(BankFeed, "bank").since_at
    bank_income.unlink(db, 777)
    db.commit()
    assert bank_income.view(db)["missed_since"] == linked.isoformat()
    assert moscow(linked) in relink(db, feed, SUPER, "supergroup")


def test_first_link_and_another_company_have_no_gap(admin, db, bank):
    put_token(admin)
    assert admin.get(URL).json()["missed_since"] is None
    boss = db.scalar(select(AppUser))
    assert relink(db, boss) == bank_income.TEXT_OK
    bank.accounts = [{"accountNumber": "4080281000000000" + "9999", "name": "Чужой", "currency": "643"}]
    bank.ops["4080281000000000" + "9999"] = []
    assert put_token(admin).json()["chat_dropped"] is True
    db.expire_all()
    assert admin.get(URL).json()["missed_since"] is None and relink(db, boss) == bank_income.TEXT_OK


def test_stop_and_start_say_it_in_the_chat(admin, db, tg):
    put_token(admin)

    def code():
        return admin.post(URL + "/code", headers=HEADERS).json()["link"].split("=", 1)[1]

    def says(uid, words):
        return post_update(admin, private_msg(uid, words, chat_id=5)).json()["text"]

    assert says(1, "/start " + code()) == bank_income.TEXT_OK
    assert says(2, "/stop") == bank_income.TEXT_STOPPED and "не придут" in bank_income.TEXT_STOPPED
    late = code()
    assert "могли пройти мимо" in says(3, "/start " + late)
    bank_income.remove(db, db.scalar(select(AppUser)))  # токен удалили раньше, чем открыли ссылку
    assert says(4, "/start " + late) == bank_income.TEXT_BAD


def test_check_message_follows_the_group_to_its_new_id(admin, db, tg):
    put_token(admin)
    link_group(db, db.scalar(select(AppUser)), -5, "group")
    tg.on("sendMessage", fail(400, "Bad Request: message is too long"))
    assert admin.post(URL + "/test", headers=HEADERS).json()["sent"] is False
    db.expire_all()
    assert bank_income.chat_id(db) == -5  # другой отказ чат не меняет
    tg.on("sendMessage", fail(400, "Bad Request: group chat was upgraded", migrate_to_chat_id=SUPER))
    assert admin.post(URL + "/test", headers=HEADERS).json() == {"sent": True}
    assert where(tg)[-2:] == [("-5", None), (str(SUPER), None)]
    db.expire_all()
    assert bank_income.chat_id(db) == SUPER


def test_trouble_message_follows_the_group_to_its_new_id(db, tg, bank, feed):
    link_group(db, feed, -5, "group")
    bank.status["accounts"] = 401
    tg.on("sendMessage", fail(400, "Bad Request: group chat was upgraded", migrate_to_chat_id=SUPER))
    go(db, tg, bank)
    go(db, tg, bank)
    assert where(tg) == [("-5", None), (str(SUPER), None)] and texts(tg)[-1] == bank_income.TEXT_REJECTED


def test_refusal_does_not_drop_a_link_made_during_the_run(db, tg, bank, feed):
    link_group(db, feed)
    go(db, tg, bank)
    bank.ops[RS] = [op("a")]
    tg.on("sendMessage", fail(403, "Forbidden: bot was kicked from the supergroup chat"))

    def again():
        with session_factory()() as other:
            relink(other, other.merge(feed), SUPER, "supergroup")
            other.execute(update(BankFeed).values(linked_at=now() + timedelta(seconds=5)))  # проход идет дольше секунды
            other.commit()

    tg.gate = once(again)
    go(db, tg, bank)
    assert bank_income.chat_id(db) == SUPER


def test_income_waits_after_restore(db, tg, bank, feed):
    """Issue #1635: о приходе могли сообщить после копии базы. До решения человека в банк не ходим и ничего не шлем."""
    go(db, tg, bank)
    bank.ops[RS] = [op("new")]
    restore_hold(db)
    bank.calls.clear()
    assert go(db, tg, bank) == {"restore_hold": 1} and texts(tg) == [] and bank.calls == []
    restore_hold(db, None)
    go(db, tg, bank)
    assert len(texts(tg)) == 1


@pytest.mark.parametrize("name,shown", [
    ("ООО Ромашка", True), ('АО "Кухни Плюс"', True), ("Общество с ограниченной ответственностью Кедр", True),
    ("ИП Иванов Иван Иванович", False), ("Индивидуальный предприниматель Петрова Анна", False), ("Иванов И. И.", False),
    ("ПЕТРОВА МАРИНА СЕРГЕЕВНА", False), ("Кедр", False), ("КФХ Петров", False),
    ("АО Т-Банк, Петрова Марина", False), ("Нотариус Банк Ольга", False), ("ИП Кедр, АО Банк", False),
    ("АО АЛЬФА-БАНК КУЛАКОВ", False), ("ПАО СБЕРБАНК", True)])
def test_a_person_who_paid_is_not_named_in_telegram(name, shown):
    """Катя 29.12.2026: личные данные за границу не уходят, Telegram тоже за границей."""
    assert bank_income.payer_shown(name) == (name if shown else bank_income.HIDDEN)


@pytest.mark.parametrize("tail", ["ИП Кедр", "Петрова Марина Сергеевна"])
def test_a_person_past_the_limit_still_hides_the_payer(tail):
    """Предел 200 знаков считаем после проверки: человек в конце длинного названия не дает показать его начало."""
    account = bank_api.Account(RS, "Основной", "643")
    for back in range(len(tail) + 2):
        name = "ООО " + ("Ромашка " * 40)[:200 - 4 - back - 1] + " " + tail
        income = bank_api.Income("a", Decimal(1), None, False, name, "")
        assert bank_income.message(account, income, True).split("От: ")[1] == bank_income.HIDDEN
    income = bank_api.Income("a", Decimal(1), None, False, "ООО " + "Ромашка " * 40, "")
    assert len(bank_income.message(account, income, True).split("От: ")[1]) == 200


def test_purpose_in_telegram_has_no_people():
    assert bank_income.payer_shown("") == bank_income.purpose_shown("") == ""
    assert bank_income.purpose_shown("Оплата по счету 12 от Петровой Марины, +79001234567") == (
        "Оплата по счету 12 от ЛИЧНОЕ1, ЛИЧНОЕ2")
    assert "хабибуллин" not in bank_income.purpose_shown("перевод от хабибуллин и.р.")
    assert "4276" not in bank_income.purpose_shown("перевод на карту 4276 1234 5678 9014")


@pytest.mark.parametrize("value", ["+7 903 123-45-67", "zulfiya.k@example.org", "Кириллова Анна Петровна"])
def test_cut_purpose_keeps_no_piece_of_personal_data(value):
    """Предел 400 знаков приходится на каждый знак номера, почты и имени."""
    account = bank_api.Account(RS, "Основной", "643")
    for back in range(len(value) + 1):
        purpose = ("оплата " * 80)[:400 - back - 1] + " " + value + " по счету"
        income = bank_api.Income("a", Decimal(1), None, False, "", purpose)
        shown = bank_income.message(account, income, True).split("Назначение: ")[1]
        assert 390 < len(shown) <= 400
        assert not re.search(r"\+7|903|zulf|example|Кирил|Анн|Петр", shown), shown[-60:]
