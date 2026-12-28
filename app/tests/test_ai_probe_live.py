"""Платные адаптеры и включение замера (Issue #662). Сети нет: соединение и отправка поддельные."""
import http.client as http_client
import json
import socket
import threading
import time
from datetime import UTC, date, datetime, timedelta

import pytest
from helpers import ORIGIN, sign_in
from sqlalchemy import delete, select, update
from test_ai_probe_runner import Notes, approved_panel, clean_registry, make_user, ready  # noqa: F401
from test_ai_probe_store import BRIEF, make_client
from test_strategy_api import sign_boss

from echo_api import ai_keys, ai_probe_service
from echo_api import ai_panel_service as svc
from echo_api import ai_probe_limits as lim
from echo_api import ai_probe_live as live
from echo_api import ai_probe_runner as rn
from echo_api.ai_providers import (
    AccessRefused,
    Answer,
    FakeProvider,
    NotSent,
    ProviderError,
    Question,
    Registry,
    Retryable,
    SentNoAnswer,
    normalize,
)
from echo_api.database import session_factory
from echo_api.models import AiProbeRun, AiProbeSpend, Client, PlatformAuditLog, PlatformSecret

H = {"Origin": ORIGIN}
URL = "/api/admin/ai-probe"
Q = Question("g01", "Где купить диван?", "general")
KEY = "sk-" + "s" * 30
DAY = date(2026, 12, 28)


# --- соединение ---------------------------------------------------------------------------------------------------

class Conn:
    """Поддельное HTTPS-соединение: где оборвать и что ответить."""

    log: list = []
    status, body, headers = 200, b"{}", {}
    fail_connect = fail_read = None

    def __init__(self, host, port, timeout, context):
        self.sock = self
        Conn.log.append(("host", host, port, timeout))

    def settimeout(self, value):
        Conn.log.append(("wait", value))

    def connect(self):
        if self.fail_connect:
            raise self.fail_connect

    def request(self, method, path, body, headers):
        Conn.log.append((method, path, json.loads(body), headers))

    def getresponse(self):
        if self.fail_read:
            raise self.fail_read
        return self

    def isclosed(self):
        return False

    def read1(self, limit):
        part, self.body = self.body[:limit], self.body[limit:]
        return part

    def getheader(self, name):
        return self.headers.get(name)

    def close(self):
        Conn.log.append("closed")


def send(slept=None, **kw):
    Conn.log = []
    conn = type("C", (Conn,), kw)
    return live.post_json("h.example", "/p", {"Authorization": "x"}, {"a": "я"}, connection=conn,
                          sleep=(slept if slept is not None else []).append)


def test_post_tells_what_was_sent_and_what_may_be_repeated():
    assert send(body=b'{"ok": 1}') == {"ok": 1}
    assert Conn.log[0] == ("host", "h.example", 443, 10) and Conn.log[1] == ("wait", 90)  # ответ с поиском ждем дольше
    assert Conn.log[2][:3] == ("POST", "/p", {"a": "я"})
    assert Conn.log[-1] == "closed"
    assert send(body=b'{"n": 1}\n{"n": 2}\n') == [{"n": 1}, {"n": 2}]
    with pytest.raises(NotSent):
        send(fail_connect=OSError("secret"))
    for broken in (TimeoutError(), OSError("x")):
        with pytest.raises(SentNoAnswer):
            send(fail_read=broken)
    for status in (401, 403):
        with pytest.raises(AccessRefused):
            send(status=status)
    for status in (429, 500, 503):
        with pytest.raises(Retryable):
            send(status=status)
    for status, body, code in ((400, b"{}", "http_400"), (302, b"{}", "http_302"), (200, b"<html>", "bad_response"),
                               (200, b"\xff", "bad_response"), (200, b"1" * (live.MAX_BODY + 1), "too_long")):
        with pytest.raises(ProviderError) as got:
            send(status=status, body=body)
        assert type(got.value) is ProviderError and got.value.code == code


@pytest.mark.parametrize("head", [
    b"HTTP/1.1 200 OK\r\nContent-Length: 9\r\nConnection: close\r\n\r\n",
    b"HTTP/1.0 200 OK\r\nContent-Length: 9\r\n\r\n",
    b"HTTP/1.1 200 OK\r\nContent-Length: 9\r\n\r\n", b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n",
    b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n"])
def test_paid_answer_is_read_whatever_the_server_does_with_the_connection(head):
    """Настоящий сокет: http.client закрывает его, как только тело прочитано, и ответ на этом не теряется."""
    body = b"9\r\n{\"ok\": 1}\r\n0\r\n\r\n" if b"chunked" in head else b'{"ok": 1}'
    server = socket.create_server(("127.0.0.1", 0))

    def answer():
        peer, _ = server.accept()
        with peer:
            data = b""
            while b"\r\n\r\n" not in data or not data.endswith(b"}"):
                data += peer.recv(65_536)
            peer.sendall(head + body)

    thread = threading.Thread(target=answer)
    thread.start()
    try:
        got = live.post_json("127.0.0.1", "/p", {}, {"a": 1}, connection=lambda host, port, timeout, context:
                             http_client.HTTPConnection(host, server.getsockname()[1], timeout=5))
    finally:
        thread.join()
        server.close()
    assert got == {"ok": 1}


def test_answer_that_never_ends_is_cut_by_the_total_time():
    now = [0.0]

    class Drip(Conn):
        def read1(self, limit):
            now[0] += 50  # каждый кусок быстрее срока ожидания, весь ответ нет
            return b" "

    Conn.log = []
    with pytest.raises(SentNoAnswer):
        live.post_json("h.example", "/p", {}, {}, connection=Drip, clock=lambda: now[0])
    # ждем кусок не дольше того, что осталось от общего срока
    assert [x[1] for x in Conn.log if x[0] == "wait"] == [90, 90, 70, 20] and now[0] == 150


@pytest.mark.parametrize("header, seconds", [("5", 5), ("600", 30), ("-1", 0), ("завтра", 0), (None, 0), ("nan", 0),
                                             ("inf", 30)])
def test_retry_after_is_followed_but_not_for_long(header, seconds):
    slept: list = []
    with pytest.raises(Retryable):
        send(slept, status=429, headers={"Retry-After": header})
    assert slept == [seconds]


# --- адаптеры -----------------------------------------------------------------------------------------------------

def asked(cls, data, *args, **kw):
    calls = []
    provider = cls(KEY, *args, post=lambda *a: calls.append(a) or data, **kw)
    return provider.ask(Q), calls


def test_alice_sends_one_question_and_takes_only_used_sources():
    data = [{"message": {"content": "Черновик"}}, {"result": {
        "message": {"content": "Советуем Ромашка", "role": "ROLE_ASSISTANT"},
        "sources": [{"url": "https://a.ru", "used": True}, {"url": "https://b.ru", "used": False}, "мусор"]}}]
    got, ((host, path, headers, body),) = asked(live.Alice, data, "b1gfolder")
    assert host == "searchapi.api.cloud.yandex.net" and path == "/v2/gen/search"
    assert headers == {"Authorization": "Api-Key " + KEY}
    assert body == {"messages": [{"content": Q.text, "role": "ROLE_USER"}], "folderId": "b1gfolder",
                    "searchType": "SEARCH_TYPE_RU"}
    assert got.text == "Советуем Ромашка" and got.citations == ["https://a.ru"] and got.complete
    assert got.cost_kop is None  # сумму сервис не сообщает: расход по оценке 5,08 руб.
    for empty in ({}, [], "x", {"message": {"content": "Не могу"}, "isAnswerRejected": True}, {"message": {}}):
        assert asked(live.Alice, empty, "f")[0].text is None


def test_alice_keeps_the_service_rate():
    now, slept = [100.0], []
    provider = live.Alice(KEY, "f", post=lambda *a: {}, clock=lambda: now[0], sleep=slept.append)
    provider.ask(Q)
    now[0] += 0.4
    provider.ask(Q)
    now[0] += 5
    provider.ask(Q)
    assert [round(x, 2) for x in slept] == [0.7, 0]


CHAT = {"model": "sonar-x", "choices": [{"finish_reason": "stop", "message": {
    "content": "Ответ", "annotations": [{"type": "url_citation", "url_citation": {"url": "https://a.ru"}}] * 2}}],
    "usage": {"prompt_tokens": 1000, "completion_tokens": 500, "cost": 0.9}}


def test_perplexity_answer_sources_and_cost():
    got, ((host, path, headers, body),) = asked(live.Perplexity, CHAT)
    assert (host, path, headers) == ("routerai.ru", "/api/v1/chat/completions", {"Authorization": "Bearer " + KEY})
    assert body["model"] == "perplexity/sonar" and body["max_tokens"] == 1500 and body["stream"] is False
    assert body["messages"] == [{"role": "user", "content": Q.text}]
    assert (got.citations, got.complete, got.cost_kop, got.model_version) == (["https://a.ru"], True, 90, "sonar-x")
    # поиска не было: ответ оборванный, а не «не упомянули»; источники в другом поле тоже источники
    bare = {**CHAT, "choices": [{"finish_reason": "stop", "message": {"content": "Ответ"}}]}
    assert asked(live.Perplexity, bare)[0].complete is False
    assert asked(live.Perplexity, {**bare, "citations": ["https://c.ru"]})[0].citations == ["https://c.ru"]
    assert asked(live.Perplexity, {**bare, "search_results": [{"url": "https://s.ru"}]})[0].complete is True
    cut = {**CHAT, "choices": [{**CHAT["choices"][0], "finish_reason": "length"}]}
    assert asked(live.Perplexity, cut)[0].complete is False
    for junk in ({}, [], None, {"choices": "x"}, {"choices": [None]}, {"choices": [{"message": 5}], "usage": []}):
        assert normalize(asked(live.Perplexity, junk)[0]).text == ""


@pytest.mark.parametrize("cost, kop", [(0.9, 90), (0.01, 71), (0, 71), (None, None), (True, None), ("0.9", None),
                                       (float("nan"), None), (-1, None), (50, 5000)])
def test_reported_cost_cannot_be_lower_than_our_count(cost, kop):
    """1500 токенов по 0,0108 коп. и поиск 54,4 коп.: не меньше 71 коп., даже если сервис назвал меньше."""
    data = {**CHAT, "usage": {**CHAT["usage"], "cost": cost}}
    assert asked(live.Perplexity, data)[0].cost_kop == kop
    # токенов нет: сумма из ответа считается, только если она больше оценки вопроса (396)
    assert asked(live.Perplexity, {**data, "usage": {"cost": cost}})[0].cost_kop == (5000 if cost == 50 else None)


def test_cost_without_the_sum_is_not_lower_than_our_count():
    big = {**CHAT, "usage": {"prompt_tokens": 100_000, "completion_tokens": 500}}
    assert asked(live.Perplexity, big)[0].cost_kop == 1140  # оценка вопроса 396 занизила бы расход
    for junk in (-5, "7", True, None):
        got, _ = asked(live.Perplexity, {**CHAT, "usage": {"prompt_tokens": junk, "completion_tokens": 5, "cost": 0.9}})
        assert got.tokens_in is None and got.cost_kop is None


def test_gigachat_has_no_search_and_no_sources():
    plain = {**CHAT, "choices": [{"finish_reason": "stop", "message": {"content": "Ответ"}}]}
    got, ((host, path, _h, body),) = asked(live.GigaChat, plain)
    assert host == "foundation-models.api.cloud.ru" and path == "/v1/chat/completions"
    assert body["model"] == "GigaChat/GigaChat-3-Pro" and got.complete and got.search_calls == 0
    assert live.GIGACHAT.kind == "model"


def test_model_is_checked_in_the_free_list(monkeypatch):
    seen = []

    def fetch(url, key):
        seen.append((url, key))
        return result

    monkeypatch.setattr(live.ai_keys, "fetch_models", fetch)
    result = ai_keys.CheckResult("ok", None, ["perplexity/sonar"], 1)
    assert live.Perplexity(KEY).check_model() is True and seen == [("https://routerai.ru/api/v1", KEY)]
    assert live.GigaChat(KEY).check_model() is False
    result = ai_keys.CheckResult("failed", "timeout", [], None)
    with pytest.raises(ProviderError):
        live.Perplexity(KEY).check_model()
    assert live.Alice(KEY, "f").check_model() is None
    for without in (live.Alice(None, "f"), live.Alice(KEY, ""), live.Perplexity(None)):
        with pytest.raises(ProviderError):
            without.check_model()
        with pytest.raises(NotSent):
            without.ask(Q)


def test_quote_is_not_lower_than_the_declared_price():
    for cls, spec in ((live.Perplexity, live.PERPLEXITY), (live.GigaChat, live.GIGACHAT)):
        size, searches = (20_000, 3) if spec.kind == "search" else (500, 0)
        assert spec.quote_kop >= size * cls.in_kop + live.MAX_TOKENS * cls.out_kop + searches * cls.search_kop
    assert live.ALICE.quote_kop == 508


# --- ключи --------------------------------------------------------------------------------------------------------

def add_key(db, boss, spec, model=None, key=KEY, name=None):
    model = spec.key_model if model is None else model
    row = ai_keys.create(db, boss, name or spec.title, spec.key_url, model, key, False)
    db.commit()
    return row


def add_keys(db, boss):
    add_key(db, boss, live.ALICE, "b1gfolder")
    add_key(db, boss, live.PERPLEXITY)
    add_key(db, boss, live.GIGACHAT)


def test_key_is_found_by_its_address(db):
    boss = make_user(db)
    assert {live.key_state(db, s) for s in live.CATALOG.values()} == {"missing"}
    add_key(db, boss, live.ALICE, "")  # без каталога ключ Алисы бесполезен
    assert live.key_state(db, live.ALICE) == "missing"
    row = add_key(db, boss, live.PERPLEXITY)
    assert live.key_state(db, live.PERPLEXITY) == "ok" and live.key_state(db, live.GIGACHAT) == "missing"
    found = live.registry(db, ["perplexity", "gigachat", "нет такой"]).all()
    assert [(p.system, p._key) for p in found] == [("gigachat", None), ("perplexity", KEY)]
    old = add_key(db, boss, live.PERPLEXITY, key="o" * 30, name="Старый")
    old.updated_at = row.updated_at - timedelta(days=1)
    db.commit()
    assert live.registry(db, ["perplexity"]).all()[0]._key == KEY  # из двух ключей тот, что меняли последним
    live.reject_key(db, "perplexity", "k" * 30)  # ходили с прежним ключом, его уже заменили
    assert live.key_state(db, live.PERPLEXITY) == "ok"
    live.reject_key(db, "perplexity", KEY)
    assert live.key_state(db, live.PERPLEXITY) == "failed" and row.check_error == "unauthorized"
    assert live.registry(db, ["perplexity"]).all()[0]._key is None  # отвергнутым ключом больше не ходим


def test_search_api_key_has_no_model_list_to_check():
    def never(*a, **kw):
        raise AssertionError("запрос не нужен")

    got = ai_keys.fetch_models(live.ALICE.key_url, KEY, fetcher=type("F", (), {"get": never})())
    assert (got.status, got.error) == ("unverified", "no_list")


# --- включение ----------------------------------------------------------------------------------------------------

def test_launch_turns_everything_on_in_one_step_with_limits_for_this_choice(web, db, gw, monkeypatch):
    cid, _ = approved_panel(db)
    boss = sign_boss(gw, monkeypatch)
    actor = make_user(db, role="admin", uid="b2")
    state = boss.get(URL).json()
    assert state["launched"] is False and [s["key"] for s in state["systems"]] == ["missing"] * 3
    (client,) = state["client_list"]
    assert client["id"] == str(cid) and client["approved"] and not client["draft"] and client["last_done"] is None
    prices = {s["system"]: s["client_kop"] for s in state["systems"]}
    assert prices == {"alice": 11_684, "perplexity": 9_108, "gigachat": 713}  # 20 вопросов и 15% на повторы
    body = {"systems": ["alice", "gigachat"], "per_month": 1, "month_kop": 12_397}
    for mode in ("off", "fake", ""):  # согласие при выключенном сервере не копится до его включения
        monkeypatch.setenv(lim.MODE_ENV, mode)
        r = boss.post(URL + "/launch", json=body, headers=H)
        assert (r.status_code, r.json()) == (409, {"error": "server_off"}) and not lim.live_flag(db)
    monkeypatch.setenv(lim.MODE_ENV, "live")
    assert boss.post(URL + "/launch", json=body, headers=H).json() == {"error": "no_key"}
    add_keys(db, actor)
    assert boss.post(URL + "/launch", json={**body, "month_kop": 12_396}, headers=H).json() == {"error": "changed"}
    assert boss.post(URL + "/launch", json={**body, "month_kop": 12_398}, headers=H).json() == {"error": "changed"}
    assert boss.get(URL).json()["limits"]["total_month"] == 0  # отказ ничего не оставил
    r = boss.post(URL + "/launch", json=body, headers=H)
    assert r.status_code == 200, r.text
    state = r.json()
    assert state["launched"] and state["live"] and state["per_month"] == 1 and state["mode"] == "live"
    assert state["limits"] == {"total_month": 12_397, "client_month": 12_397, "day_total": 12_397,
                               "system_month": {"alice": 11_684, "gigachat": 713}}
    # другой выбор: лимит снятой системы ноль
    body = {"systems": ["perplexity"], "per_month": 2, "month_kop": 18_216}
    state = boss.post(URL + "/launch", json=body, headers=H).json()
    assert state["limits"]["system_month"] == {"alice": 0, "gigachat": 0, "perplexity": 18_216}
    assert [s["system"] for s in state["systems"] if s["chosen"]] == ["perplexity"] and not state["budget_short"]
    approved_panel(db, "second", "https://second.ru")
    assert boss.get(URL).json()["budget_short"] is True  # второй клиент без нового согласия денег не добавляет
    second = db.scalar(select(Client).where(Client.slug == "second"))
    second.site_off_at = datetime.now(UTC)
    db.commit()
    state = boss.get(URL).json()  # остановленного нет ни в списке, ни в сумме
    assert state["clients"] == 1 and len(state["client_list"]) == 1 and not state["budget_short"]
    monkeypatch.setenv(lim.MODE_ENV, "off")  # остановить можно в любом режиме
    state = boss.put(URL + "/live", json={"enabled": False}, headers=H).json()
    assert state["launched"] is False
    seen = {r.action for r in db.scalars(select(PlatformAuditLog)) if r.action.startswith("ai_probe")}
    assert seen == {"ai_probe.limit", "ai_probe.live"}


def test_launch_refuses_bad_choice_and_other_people(web, db, gw, monkeypatch):
    monkeypatch.setenv(lim.MODE_ENV, "live")
    sign_in(web)
    body = {"systems": ["alice"], "per_month": 1, "month_kop": 0}
    assert web.post(URL + "/launch", json=body, headers=H).status_code == 403
    boss = sign_boss(gw, monkeypatch)
    add_keys(db, make_user(db, role="admin", uid="b2"))
    for change, error, status in (({}, "no_panels", 409), ({"systems": []}, "bad_value", 422),
                                  ({"per_month": 3}, "bad_value", 422), ({"systems": ["gemini"]}, "bad_system", 422)):
        r = boss.post(URL + "/launch", json={**body, **change}, headers=H)
        assert (r.status_code, r.json()) == (status, {"error": error})
    monkeypatch.setitem(live.CATALOG, "alice", live.Spec(**{**live.ALICE.__dict__, "quote_kop": 2_000}))
    approved_panel(db)
    monkeypatch.setattr(live, "key_state", lambda db, spec: "ok")
    r = boss.post(URL + "/launch", json={**body, "month_kop": 46_000}, headers=H)
    assert r.json() == {"error": "over_owner_cap"} and not lim.live_flag(db)


# --- платный замер целиком на поддельной сети ----------------------------------------------------------------------

class Paid(FakeProvider):
    live = True
    _key = KEY


@pytest.fixture
def launched(db):
    boss = make_user(db)
    cid, _ = approved_panel(db)
    add_keys(db, boss)
    lim.launch(db, boss, {"alice": 508, "gigachat": 31}, 1, 12_397)
    db.commit()
    return boss, cid


def paid(**kw):
    reg, alice = Registry(), Paid("alice", price_kop=508, **kw)
    reg.register(alice)
    reg.register(Paid("gigachat", "model", price_kop=31))
    reg.register(Paid("perplexity"))  # ключ есть, но ее не выбирали
    return reg, alice


def go(notes, reg, day=DAY, **kw):
    return rn.run_due(session_factory(), mode_value="live", day=day, notify=notes, registry=reg, **kw)


def test_live_run_asks_the_chosen_systems_once_a_month(db, launched):
    reg, alice = paid()
    notes = Notes()
    counts = go(notes, reg)
    assert counts["planned"] == 2 and counts["done"] == 2 and len(alice.calls) == 20
    assert reg.get("perplexity", "search").calls == []
    assert go(notes, reg, DAY)["planned"] == 0 and go(notes, reg, date(2027, 1, 27))["planned"] == 0
    db.expire_all()
    assert {r.mode for r in db.scalars(select(AiProbeRun))} == {"live"}
    assert go(notes, reg, date(2027, 1, 28))["limit"] == 2  # расход еще этого месяца: лимит держит даже срок
    db.execute(update(AiProbeSpend).values(day=date(2026, 11, 28)))
    db.execute(delete(AiProbeRun).where(AiProbeRun.status == "limit"))
    db.commit()
    assert go(notes, reg, date(2027, 1, 28))["done"] == 2  # через 31 день


def test_live_flag_off_stops_before_the_next_question(db, launched):
    boss, cid = launched

    def off(question):
        with session_factory()() as other:
            lim.set_live(other, other.get(type(boss), boss.id), False)
            other.commit()
        return Answer(text="Ответ")

    reg, alice = paid(script=[None, off])
    counts = go(Notes(), reg)
    assert counts["stopped"] == 1 and len(alice.calls) == 2
    assert go(Notes(), reg) == {"live_off": 1}


def test_refused_key_costs_nothing_and_waits_for_a_new_key(db, launched):
    reg, alice = paid(script=[AccessRefused()])
    notes = Notes()
    counts = go(notes, reg)
    assert counts["access_refused"] == 1 and counts["done"] == 1 and len(alice.calls) == 1
    db.expire_all()
    run = db.scalar(select(AiProbeRun).where(AiProbeRun.system == "alice"))
    assert run.status == "planned" and run.started_at is None
    assert db.scalar(select(AiProbeSpend.run_id).where(AiProbeSpend.run_id == run.id)) is None
    assert live.key_state(db, live.ALICE) == "failed"
    # следующий запуск с настоящим списком ключей: запроса нет, команде одно сообщение
    calls = []
    real = live.registry(db, ["alice"])
    real.get("alice", "search")._post = lambda *a: calls.append(a)
    assert go(notes, real)["model_unavailable"] == 1 and calls == []
    assert len(notes.items) == 1 and "не подходит ключ" in notes.items[0] and KEY not in notes.items[0]
    row = db.scalar(select(PlatformSecret).where(PlatformSecret.base_url == live.ALICE.key_url))
    ai_keys.change(db, launched[0], row, key="k" * 30)
    db.commit()
    reg, alice = paid()
    assert go(notes, reg)["done"] == 1 and len(alice.calls) == 20


def test_key_refused_in_the_middle_closes_the_paid_run(db, launched):
    reg, alice = paid(script=[None, AccessRefused()])
    assert go(Notes(), reg)["access_refused"] == 1
    db.expire_all()
    run = db.scalar(select(AiProbeRun).where(AiProbeRun.system == "alice"))
    assert run.status == "failed" and run.cost_kop == 508
    assert rn.next_day(db, run, 1) == date(2027, 1, 28)


def http(code):
    exc = ProviderError(code)
    exc.code = code
    return exc


@pytest.mark.parametrize("fail, code, calls, cost", [
    (lambda: http("http_402"), "http_402", 3, 1524), (NotSent, "not_sent", 9, 0),
    (lambda: Answer(text=None), "empty", 3, 1524)])
def test_silent_system_is_stopped_reported_and_tried_once_a_day(db, launched, fail, code, calls, cost):
    """Баланс кончился или хост недоступен: месяц теряет не каждый клиент, а замер повторится через неделю."""
    second, _ = approved_panel(db, "second", "https://second.ru")
    lim.launch(db, launched[0], {"alice": 508, "gigachat": 31}, 1, 24_794)
    db.commit()
    notes, start = Notes(), datetime.now(UTC)
    reg, alice = paid(script=[fail() for _ in range(60)])
    old = rn.st.create_run(db, second, system="alice", kind="search", route="x", planned_for=date(2026, 11, 1),
                           mode="live")
    rn.st.record_failure(db, old, "g01", error="old_error", asked_at=start + timedelta(hours=1))
    rn.st.finish_run(db, old, "failed")
    old.finished_at = start - timedelta(days=40)
    db.commit()
    counts = go(notes, reg, moment=start)
    db.delete(old)  # чужой код ошибки в оповещение не попал, старый сбой новых замеров не держит
    db.commit()
    assert counts["system_silent"] == 1 and counts["done"] == 2 and len(alice.calls) == calls  # ГигаЧат ни при чем
    db.expire_all()
    runs = db.scalars(select(AiProbeRun).where(AiProbeRun.system == "alice").order_by(AiProbeRun.status)).all()
    assert [(r.status, r.cost_kop) for r in runs] == [("failed", cost), ("planned", 0)]
    assert rn.next_day(db, runs[0], 1) == DAY + timedelta(days=7)
    (note,) = notes.items
    assert "alice" in note and code in note and "%d.%02d руб" % divmod(cost, 100) in note
    assert go(notes, reg, moment=start + timedelta(hours=19))["skipped"] == 1 and len(alice.calls) == calls
    counts = go(notes, reg, moment=start + timedelta(hours=21))
    assert counts["system_silent"] == 1 and len(alice.calls) == 2 * calls and len(notes.items) == 2


def test_only_a_paid_run_without_answers_pauses_the_system(db, launched):
    since = datetime.now(UTC) - timedelta(hours=1)
    for n, (mode, answered) in enumerate((("live", True), ("fake", False))):
        run = rn.st.create_run(db, launched[1], system="alice", kind="search", route="x",
                               planned_for=DAY - timedelta(days=n), mode=mode)
        rn.st.record_failure(db, run, "g01", error="http_500")
        if answered:
            rn.st.record_answer(db, run, "g02", text="Ответ")
        rn.st.finish_run(db, run, "failed")
    db.commit()
    assert rn.st.silent_systems(db, "live", since, 5) == set()
    assert rn.st.silent_systems(db, "fake", since, 5) == {("alice", "search")}


def test_refused_key_is_not_tried_for_the_next_client(db, launched):
    approved_panel(db, "second", "https://second.ru")
    lim.launch(db, launched[0], {"alice": 508}, 1, 23_368)
    db.commit()
    done = rn.st.create_run(db, launched[1], system="alice", kind="search", route="x", planned_for=date(2026, 11, 1),
                            mode="live")
    rn.st.settle(db, rn.st.reserve(db, done, "g01", 1, 508), "not_sent")
    rn.st.finish_run(db, done, "failed")
    db.commit()
    reg, alice = paid(script=[AccessRefused()] * 5)
    counts = go(Notes(), reg)
    assert db.scalar(select(AiProbeSpend.run_id)) == done.id  # строки прежнего замера не тронуты
    assert counts["access_refused"] == 1 and counts["skipped"] == 1 and len(alice.calls) == 1


def test_rare_failures_after_an_answer_do_not_stop_the_run(db, launched):
    bad = [http("http_500")]
    reg, alice = paid(script=bad * 2 + [None] + bad * 4 + [None] + bad * 4)
    assert go(Notes(), reg)["done"] == 2 and len(alice.calls) == 20


def test_system_silent_in_the_middle_is_reported_and_costs_no_more(db, launched):
    approved_panel(db, "second", "https://second.ru")
    lim.launch(db, launched[0], {"alice": 508}, 1, 23_368)
    db.commit()
    notes, start = Notes(), datetime.now(UTC)
    reg, alice = paid(script=[None] * 14 + [http("http_402")] * 60)
    assert go(notes, reg, moment=start)["system_silent"] == 1 and len(alice.calls) == 19  # 14 ответов, пять отказов
    assert go(notes, reg, moment=start + timedelta(hours=1))["skipped"] == 1 and len(alice.calls) == 19  # пауза всем
    db.expire_all()
    run = db.scalar(select(AiProbeRun).where(AiProbeRun.system == "alice", AiProbeRun.status != "planned"))
    assert run.status == "done" and rn.st.summary(db, run)["conclusion"] is True  # 14 из 15 вопросов хватает
    assert "http_402" in next(n for n in notes.items if "не отвечает" in n)


@pytest.mark.parametrize("answers, outcome, calls, conclusion", [
    (5, "system_silent", 13, False), (10, "system_silent", 18, False), (14, "system_silent", 22, True),
    (18, "done", 23, True)])
def test_paid_retries_do_not_eat_the_money_of_other_questions(db, launched, answers, outcome, calls, conclusion):
    """Запас замера три попытки: повторы берут только его, замер не обрывается по лимиту и ответы не пропадают."""
    reg, alice = paid(script=[None] * answers + [Retryable()] * 60)
    notes = Notes()
    counts = go(notes, reg)
    assert counts[outcome] >= 1 and counts["limit"] == 0 and len(alice.calls) == calls
    db.expire_all()
    run = db.scalar(select(AiProbeRun).where(AiProbeRun.system == "alice"))
    assert run.status == "done" and run.cost_kop == calls * 508 <= 11_684
    assert rn.st.summary(db, run)["conclusion"] is conclusion
    assert not any("лимит расходов «" in n for n in notes.items)


def test_retries_of_one_run_do_not_take_the_share_of_another(db, launched):
    """Два замера в месяц, лимит на оба: первый берет только свой запас, три попытки."""
    lim.launch(db, launched[0], {"alice": 508}, 2, 23_368)
    db.commit()
    reg, alice = paid(script=[None] + [Retryable(), Retryable(), None] * 19)
    assert go(Notes(), reg)["done"] == 1 and len(alice.calls) == 23


def test_retries_respect_what_the_client_spent_this_month(db, launched):
    lim.set_limit(db, launched[0], "client_month", 45_000)
    lim.set_limit(db, launched[0], "total_month", 45_000)
    lim.set_limit(db, launched[0], "day_total", 45_000)
    lim.set_limit(db, launched[0], "system_month", 45_000, "alice")
    old = rn.st.create_run(db, launched[1], system="alice", kind="search", route="x",
                           planned_for=DAY - timedelta(days=40), mode="live")
    for key in ("g01", "g02", "g03"):
        rn.st.settle(db, rn.st.reserve(db, old, key, 1, 508), "sent_no_answer")
    rn.st.finish_run(db, old, "failed")
    old.finished_at = datetime.now(UTC) - timedelta(days=2)
    db.commit()
    reg, alice = paid(script=[None] + [Retryable(), Retryable(), None] * 19)
    assert go(Notes(), reg)["done"] == 2 and len(alice.calls) == 20  # запас ушел на неудачное начало


def test_week_after_a_server_failure_the_money_is_enough_for_a_full_run(db, launched):
    """Платный отказ до первого ответа не повторяем: три вопроса по 5,08 руб., остатка хватает на все 20."""
    notes = Notes()
    down, alice = paid(script=[Retryable()] * 60)
    assert go(notes, down)["system_silent"] == 1 and len(alice.calls) == 3
    later = datetime.now(UTC) + timedelta(days=7)
    assert go(notes, paid()[0], DAY + timedelta(days=7), moment=later)["done"] == 1


def test_replaced_key_is_not_blamed_for_the_old_one(db, launched):
    def replaced(question):
        with session_factory()() as other:
            row = other.scalar(select(PlatformSecret).where(PlatformSecret.base_url == live.ALICE.key_url))
            ai_keys.change(other, other.get(type(launched[0]), launched[0].id), row, key="k" * 30)
            other.commit()
        raise AccessRefused()

    assert go(Notes(), paid(script=[replaced])[0])["access_refused"] == 1
    db.expire_all()
    assert live.key_state(db, live.ALICE) == "ok"
    assert db.scalar(select(AiProbeRun.status).where(AiProbeRun.system == "alice")) == "planned"


def test_client_closed_during_the_run_gets_no_more_questions(db, launched):
    def close(question):
        with session_factory()() as other:
            other.get(Client, launched[1]).status = "closed"
            other.commit()
        return Answer(text="Ответ")

    reg, alice = paid(script=[close])
    assert go(Notes(), reg)["work_unavailable"] == 1 and len(alice.calls) == 1


def test_no_transaction_is_open_during_the_request(db, launched, monkeypatch):
    seen = []
    monkeypatch.setattr(rn.work_access, "enforcing", lambda: True)
    monkeypatch.setattr(rn.work_access, "allows", lambda db, *a, **kw: db.scalar(select(1)) == 1)
    run = rn.st.create_run(db, launched[1], system="alice", kind="search", route="x", planned_for=DAY, mode="live")
    db.commit()
    alice = Paid("alice", price_kop=508, script=[lambda q: seen.append(db.in_transaction())] * 20)
    assert rn.execute_run(db, run, alice, notify=Notes()) == "done" and seen == [False] * 20


def test_service_takes_paid_adapters_from_the_saved_keys(db, launched, monkeypatch):
    reg, alice = paid()
    asked_for = []
    monkeypatch.setattr(live, "registry", lambda db, systems: asked_for.append(systems) or reg)
    counts = rn.run_due(session_factory(), mode_value="live", day=DAY, notify=Notes())
    assert asked_for == [["alice", "gigachat"]] and counts["done"] == 2


def test_paid_run_has_its_own_time_limit(db, launched):
    now = [0.0]

    def slow(question):
        now[0] += 60
        return Answer(text="Ответ")

    reg, alice = paid(script=[slow] * 20)  # 20 минут: больше общего предела клиента
    assert go(Notes(), reg, clock=lambda: now[0])["done"] == 2 and len(alice.calls) == 20


def test_fake_run_does_not_move_the_paid_schedule(db, launched):
    run = rn.st.create_run(db, launched[1], system="alice", kind="search", route="x",
                           planned_for=DAY - timedelta(days=1), mode="fake")
    rn.st.finish_run(db, run, "done")
    db.commit()
    assert go(Notes(), paid()[0])["planned"] == 2


def test_run_returned_to_plan_keeps_paid_attempts(db, launched):
    """Оплаченная попытка без ответа, потом отказ ключа: расход остается, в назначенные замер не вернуть."""
    st = rn.st
    run = st.create_run(db, launched[1], system="alice", kind="search", route="x", planned_for=DAY, mode="live")
    st.start_run(db, run)
    st.settle(db, st.reserve(db, run, "g01", 1, 508), "sent_no_answer")
    st.settle(db, st.reserve(db, run, "g01", 2, 508), "not_sent")
    assert st.return_to_plan(db, run) is False
    db.commit()
    assert list(db.scalars(select(AiProbeSpend.outcome).where(AiProbeSpend.run_id == run.id))) == ["sent_no_answer"]


def test_key_refused_after_a_paid_failure_closes_the_run(db, launched):
    reg, alice = paid(script=[Retryable(), AccessRefused()])
    assert go(Notes(), reg)["access_refused"] == 1 and len(alice.calls) == 2
    db.expire_all()
    run = db.scalar(select(AiProbeRun).where(AiProbeRun.system == "alice"))
    assert run.status == "failed" and run.cost_kop == 508


def test_list_shows_only_finished_paid_runs(web, db, gw, monkeypatch):
    boss = sign_boss(gw, monkeypatch)
    cid, _ = approved_panel(db)
    draft = make_client(db, "draft", "https://draft.ru", BRIEF)
    svc.start_draft(db, draft, None)
    for mode, status, day in (("fake", "done", 1), ("live", "failed", 2)):
        run = rn.st.create_run(db, cid, system="alice", kind="search", route="x",
                               planned_for=date(2026, 11, day), mode=mode)
        rn.st.finish_run(db, run, status)
    db.commit()
    state = boss.get(URL).json()
    rows = {c["id"]: c for c in state["client_list"]}
    assert rows[str(cid)]["last_done"] is None and rows[str(cid)]["approved"]
    assert state["clients"] == 1 and rows[str(draft)]["draft"]  # за черновик не платим
    assert not rows[str(draft)]["approved"]
    run = rn.st.create_run(db, cid, system="alice", kind="search", route="x", planned_for=DAY, mode="live")
    rn.st.finish_run(db, run, "done")
    db.commit()
    shown = {c["id"]: c for c in boss.get(URL).json()["client_list"]}[str(cid)]["last_done"]
    assert datetime.fromisoformat(shown) == run.finished_at


def test_limit_alert_is_sent_once_per_start(db, launched):
    approved_panel(db, "second", "https://second.ru")
    lim.set_limit(db, launched[0], "system_month", 100, "alice")
    db.commit()
    notes = Notes()
    assert go(notes, paid()[0])["limit"] >= 2
    assert sum("alice" in n and "лимит" in n for n in notes.items) == 1


def test_live_run_is_not_started_shortly_before_the_end_of_the_service(db, launched):
    reg, alice = paid()
    counts = go(Notes(), reg, hard_stop=rn.RUN_RESERVE - 1, clock=lambda: 0.0)
    assert counts["deadline"] == 1 and alice.calls == []
    assert go(Notes(), reg, hard_stop=rn.RUN_RESERVE + 1, clock=lambda: 0.0)["done"] == 2


def test_service_runs_alone_and_reports_the_exit_code(db, launched, monkeypatch, capsys):
    assert ai_probe_service.run(session_factory(), mode_value="off") == {"off": 1}
    seen, stops = [], []

    def inside(factory, **kw):
        stops.append(kw["hard_stop"])
        seen.append(ai_probe_service.run(factory, mode_value="off"))
        return {"error": 1}

    monkeypatch.setattr(ai_probe_service.ai_probe_runner, "run_due", inside)
    before = time.monotonic()
    ai_probe_service.run(session_factory())
    assert before + 9000 <= stops[0] <= time.monotonic() + 9000  # срок службы 2,5 часа
    seen.clear()
    assert ai_probe_service.main() == 1 and seen == [{"busy": 1}] and "error=1" in capsys.readouterr().out
    monkeypatch.setattr(ai_probe_service.ai_probe_runner, "run_due", lambda factory, **kw: {"done": 2})
    assert ai_probe_service.main() == 0
