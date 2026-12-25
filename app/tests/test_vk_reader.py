"""Записи сообщества ВКонтакте для отчета продаж: ключ, счет записей, отказы. ВКонтакте подменен, сети нет."""
import itertools
import json
import os
import time
import urllib.parse
from datetime import UTC, date, datetime

import httpx
import pytest
from helpers import sign_in
from notify_support import HEADERS as H
from sqlalchemy import select

from echo_api import audit_activity, crypto, rewrap, vk_reader
from echo_api.admin_routes import get_notify_transport
from echo_api.main import app
from echo_api.models import PlatformAuditLog, VkReaderKey, now

DAY, URL = date(2026, 12, 25), "/api/admin/vk-key"
KEY = "vk1.a." + "Z" * 60 + "tail"


GROUP = {"id": 7, "members_count": 1250, "is_closed": 0}


def fake(group, wall):
    """Поддельный ВКонтакте: ответы на groups.getById и wall.get, словарь ответа или номер отказа."""
    calls = []

    def handle(request):
        method = request.url.path.rpartition("/")[2]
        calls.append((method, dict(urllib.parse.parse_qsl(request.content.decode()))))
        said = group if method == "groups.getById" else wall(calls[-1][1]["filter"]) if callable(wall) else wall
        if type(said) is int:
            return httpx.Response(200, json={"error": {"error_code": said, "error_msg": KEY}})
        return httpx.Response(200, json={"response": said})

    return httpx.MockTransport(handle), calls


def posts(*items, total=None):
    """items: (день, закреплена ли)."""
    rows = [{"is_pinned": int(p), "date": int(datetime.fromisoformat(d).replace(tzinfo=UTC).timestamp())}
            for d, p in items]
    return {"count": len(rows) if total is None else total, "items": rows}


def answer(*items, total=None, **group):
    return fake({"groups": [{**GROUP, **group}]}, posts(*items, total=total))


def refused(code):
    return httpx.MockTransport(lambda _r: httpx.Response(200, json={"error": {"error_code": code, "error_msg": KEY}}))


@pytest.fixture()
def saved(monkeypatch):
    monkeypatch.setattr(vk_reader, "_saved_key", lambda: KEY)
    monkeypatch.setattr(vk_reader, "PAUSE", 0)


def read(transport, name="lead"):
    return vk_reader.activity(name, DAY, 30, audit_activity.MSK, None, transport)


def test_posts_of_the_month_and_the_last_day(saved):
    transport, calls = answer(("2024-01-01T10:00", True), ("2026-12-24T22:30", False), ("2026-11-26T10:00", False),
                              ("2026-11-25T10:00", False), total=900)
    assert read(transport) == {"status": "ok", "name": "lead", "d30": 2, "whole": True, "quiet": False,
                               "last": "2026-12-25", "members": 1250}  # день по Москве
    assert calls[0][1]["group_id"] == "lead" and (calls[1][1]["owner_id"], calls[1][1]["filter"]) == ("-7", "owner")
    transport, calls = answer()
    assert read(transport, "club7")["last"] is None and calls[0][1]["group_id"] == "7"


def test_old_pinned_post_does_not_make_the_count_whole(saved):
    assert read(answer(("2024-01-01T10:00", True), ("2026-12-24T10:00", False), total=900)[0])["whole"] is False
    assert read(answer(("2024-01-01T10:00", True), ("2026-12-24T10:00", False))[0])["whole"] is True  # все


ONE = {"groups": [GROUP]}


@pytest.mark.parametrize("group, wall, status", [
    (100, {}, "not_group"), ({"groups": []}, {}, "not_group"), (5, {}, "no_key"), (6, {}, "no_data"),
    ([], {}, "no_data"), ({"groups": [None]}, {}, "no_data"), ({"groups": [{}]}, {}, "no_data"),
    ({"groups": [{**GROUP, "is_closed": 1}]}, {}, "closed"),
    ({"groups": [{**GROUP, "deactivated": "banned"}]}, {}, "deleted"),
    (ONE, 15, "closed"), (ONE, 28, "no_key"), (ONE, 6, "no_data"), (ONE, [], "no_data"),
    (ONE, {"count": 1, "items": [{}]}, "no_data"), (ONE, {"count": 1, "items": [{"date": 10**18}]}, "no_data"),
    (ONE, {"count": 1, "items": [{"date": 10**10}]}, "no_data"), (ONE, {"count": 5, "items": []}, "no_data"),
    (ONE, {"count": 0, "items": []}, "ok"),
])
def test_unknown_is_not_a_zero(saved, group, wall, status):
    assert read(fake(group, wall)[0])["status"] == status


@pytest.mark.parametrize("handler", [
    lambda _r: httpx.Response(502, json={"response": ONE}), lambda _r: httpx.Response(200, text="<html>"),
    lambda _r: httpx.Response(200, json=[1]), lambda _r: httpx.Response(200, text="[" * 100_000),
    lambda _r: httpx.Response(200, content=b" " * vk_reader.LIMIT + json.dumps({"response": ONE}).encode()),
])
def test_strange_answer_is_no_data(saved, handler):
    assert read(httpx.MockTransport(handler)) == {"status": "no_data", "code": 0}


def test_time_for_vk_is_common_for_all_requests(saved, monkeypatch):
    transport, calls = answer(("2026-12-24T10:00", False))
    late = time.monotonic() - 1
    assert vk_reader.activity("lead", DAY, 30, audit_activity.MSK, late, transport) == {"status": "no_data", "code": 0}
    assert calls == []
    seen = []
    drip = httpx.MockTransport(lambda _r: httpx.Response(200, content=(seen.append(1) or b" " for _ in range(10**5))))
    ticks = itertools.count(0, 3)
    monkeypatch.setattr(vk_reader, "time", type("Clock", (), {
        "monotonic": staticmethod(lambda: next(ticks)), "sleep": lambda _s: None}))
    assert vk_reader.activity("lead", DAY, 30, audit_activity.MSK, None, drip) == {"status": "no_data", "code": 0}
    assert len(seen) < 10


@pytest.mark.parametrize("own, everyone, quiet", [
    (posts(), posts(), True),
    (posts(("2026-10-01T10:00", False)), posts(("2026-11-01T10:00", False), ("2026-10-01T10:00", False)), True),
    (posts(), posts(("2026-12-24T10:00", False)), False),  # администратор пишет от себя: тишины нет
    (posts(), 6, False), (posts(), [], False),  # не ответил: о тишине не говорим
    (posts(), posts(("2024-01-01T10:00", True), total=900), False),  # прочитали не все
    (posts(("2026-12-24T10:00", False)), 6, False),
])
def test_silence_means_no_posts_from_anyone(saved, own, everyone, quiet):
    transport, calls = fake(ONE, lambda whose: {"owner": own, "all": everyone}[whose])
    seen = read(transport)
    assert (seen["status"], seen["quiet"], seen["whole"]) == ("ok", quiet, True)
    # второй раз стену читаем, только когда своих записей нет; отказ 6 спрашиваем дважды
    assert len(calls) == (2 if seen["d30"] else 4 if everyone == 6 else 3)


def test_members_may_be_hidden(saved):
    assert read(answer(members_count=None)[0])["members"] is None


def test_without_a_readable_key_vk_is_not_asked(db):
    assert read(None) == {"status": "no_key"}
    db.add(VkReaderKey(id=1, key_enc=b"broken", key_hint="tail", updated_at=now()))
    db.commit()
    assert read(None) == {"status": "no_key"}


@pytest.fixture()
def admin(web, monkeypatch):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    return web


def put(admin, transport, key=KEY):
    app.dependency_overrides[get_notify_transport] = lambda: transport
    return admin.put(URL, json={"key": key}, headers=H)


def test_key_is_checked_saved_encrypted_and_never_shown(admin, db, monkeypatch):
    assert admin.get(URL).json() == {"configured": False}
    reply = put(admin, answer()[0], " %s " % KEY)
    assert reply.status_code == 200 and reply.json()["key_hint"] == "…tail"
    row = db.scalar(select(VkReaderKey))
    assert KEY.encode() not in row.key_enc and vk_reader._saved_key() == KEY
    assert KEY not in admin.get(URL).text
    assert KEY not in json.dumps([x.detail for x in db.scalars(select(PlatformAuditLog))])
    other = "vk1.a." + "Y" * 60 + "next"
    assert put(admin, answer()[0], other).json()["key_hint"] == "…next" and vk_reader._saved_key() == other
    assert put(admin, answer()[0]).status_code == 200
    old, new = os.environ["TOKEN_ENC_KEY"], crypto.generate_key()
    monkeypatch.setenv("TOKEN_ENC_KEY", new)
    monkeypatch.setenv("TOKEN_ENC_KEY_PREV", old)
    assert rewrap.main() == 0
    monkeypatch.delenv("TOKEN_ENC_KEY_PREV")
    assert vk_reader._saved_key() == KEY
    assert admin.delete(URL, headers=H).json() == {"configured": False} and vk_reader._saved_key() is None


@pytest.mark.parametrize("transport, key, status, code", [
    (None, "короткий", 400, "bad_key"), (refused(5), KEY, 400, "key_invalid"),
    (refused(28), KEY, 400, "not_service_key"),
    (refused(6), KEY, 502, "vk_unavailable"),
    (httpx.MockTransport(lambda _r: httpx.Response(500)), KEY, 502, "vk_unavailable"),
])
def test_bad_key_does_not_replace_the_good_one(admin, db, transport, key, status, code):
    assert put(admin, answer()[0]).status_code == 200
    reply = put(admin, transport, key)
    assert (reply.status_code, reply.json()) == (status, {"error": code}) and vk_reader._saved_key() == KEY


@pytest.mark.parametrize("first, status, asked", [
    (6, "ok", 3), (10, "ok", 3), (None, "ok", 3), (5, "no_key", 1), (100, "not_group", 1)])
def test_a_lost_answer_is_asked_again_once(saved, first, status, asked):
    """25.12.2026: один потерянный ответ оставил клиентский файл без ВКонтакте."""
    good, calls = answer(("2026-12-24T10:00", False))[0], []

    def handle(request):
        calls.append(1)
        if len(calls) > 1:
            return good.handler(request)
        if first is None:
            raise httpx.ReadTimeout("t")
        return httpx.Response(200, json={"error": {"error_code": first}})

    seen = read(httpx.MockTransport(handle))
    assert (seen["status"], len(calls)) == (status, asked)
    assert status == "ok" or seen["code"] == first
    always = read(refused(6))
    assert always == {"status": "no_data", "code": 6}
