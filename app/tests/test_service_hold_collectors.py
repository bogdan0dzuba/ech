"""Остановка «полной» ступени (Issue #627, PR 1): сборщики Метрики, Вебмастера, Google, результатов статей, проверка
токенов, сводки Telegram. Матрица docs/DATA-DELETION.md, раздел 4.1: при `deletion_overdue`, `deletion_approved`,
`closed` процесс стоит; при `deletion_request` и `suspended` («легкая» ступень) работает: заявку можно отозвать.
Подмены вместо сети, реальных данных нет. Соседний клиент обрабатывается всегда.
"""
from collections import Counter
from datetime import timedelta

import pytest
from helpers import sign_in
from notify_support import NOW, make_chat, make_client, make_published, messages
from sqlalchemy import select
from test_article_results import TODAY, PageApi, published
from test_article_results import collect as collect_results
from test_article_results import world as results_world
from test_google_metrics import collect as collect_google
from test_google_metrics import connect, genv, ggw  # noqa: F401  (фикстуры)
from test_google_metrics import world as google_world
from test_metrika_collect import World
from test_metrika_collect import make_client as make_metrika_client
from test_notify_sender import pending_row, run
from test_service_hold import FULL_STATES, STATES, hold, release
from test_token_health import CheckApi
from test_token_health import run as run_token_health
from test_webmaster_collect import FakeWm, setup_client
from test_webmaster_collect import collect as collect_webmaster

from echo_api import metrika_collect
from echo_api.database import session_factory
from echo_api.models import Connection, DeletionRequest, NotifyMessage, SiteMetric


@pytest.fixture
def world():
    return World()


@pytest.fixture
def papi():
    return PageApi()


# ---------- Метрика ----------

@pytest.mark.parametrize("state", STATES)
def test_metrika_collector_stops_only_on_full_hold_and_neighbor_is_collected(db, gw, world, state):
    a = make_metrika_client(db, 1, "TOKEN-A", 111)
    make_metrika_client(db, 2, "TOKEN-B", 222)
    world.add(111, "TOKEN-A", goals=[1], visits=10, reaches={1: 1})
    world.add(222, "TOKEN-B", goals=[1], visits=20, reaches={1: 2})
    hold(db, a, state)
    counts = metrika_collect.run(session_factory(), gw, world.api())
    if state in FULL_STATES:
        assert counts == Counter(service_hold=1, ok=1)
        assert world.tokens_used() == {"TOKEN-B"}  # токен остановленного клиента не использован
        assert db.scalar(select(SiteMetric.client_id).where(SiteMetric.client_id == a)) is None
    else:
        assert counts == Counter(ok=2)  # легкая ступень сбор чисел не останавливает


def test_metrika_collect_client_returns_service_hold_and_release_collects(db, gw, world):
    a = make_metrika_client(db, 1, "TOKEN-A", 111)
    world.add(111, "TOKEN-A", goals=[1])
    hold(db, a, "approved")
    assert metrika_collect.collect_client(session_factory(), gw, world.api(), a) == "service_hold"
    assert world.calls == []
    release(db, a)
    assert metrika_collect.collect_client(session_factory(), gw, world.api(), a) == "ok"


def test_service_hold_outcome_is_not_a_failure_of_the_run():
    assert "service_hold" not in metrika_collect.FAIL_OUTCOMES
    assert not metrika_collect.failed(Counter(service_hold=3, ok=1))


# ---------- Вебмастер ----------

@pytest.mark.parametrize("state", STATES)
def test_webmaster_collector_stops_only_on_full_hold(web, db, gw, state):
    cid, _ = setup_client(web, db, gw)
    hold(db, cid, state)
    api = FakeWm()
    api.listing = {"urls": [], "total": 0, "complete": True}
    counts = collect_webmaster(gw, api)
    if state in FULL_STATES:
        assert counts["service_hold"] == 1 and counts["clients"] == 0 and api.calls == []
        assert db.scalar(select(SiteMetric.client_id).where(SiteMetric.client_id == cid)) is None
        release(db, cid)
        assert collect_webmaster(gw, api)["indexing_ok"] == 1
    else:
        assert counts["service_hold"] == 0 and counts["indexing_ok"] == 1 and api.calls


# ---------- Google ----------

@pytest.mark.parametrize("state", STATES)
def test_google_collector_stops_only_on_full_hold(genv, web, db, gw, ggw, state):  # noqa: F811
    from test_google_metrics import FakeApi

    api = FakeApi()
    cid = google_world(web, db, ggw)
    hold(db, cid, state)
    counts = collect_google(cid, ggw, api)
    if state in FULL_STATES:
        assert counts == Counter(service_hold=1) and api.seen("gsc") == [] and api.seen("ga4") == []
        release(db, cid)
        assert collect_google(cid, ggw, api)["ok"] == 2
    else:
        assert counts["ok"] == 2 and counts["service_hold"] == 0


# ---------- результаты статей ----------

@pytest.mark.parametrize("state", STATES)
def test_article_results_collector_stops_only_on_full_hold(genv, web, db, gw, ggw, papi, state):  # noqa: F811
    cid = results_world(web, db, ggw)
    published(db, cid, "a", TODAY - timedelta(days=20))
    hold(db, cid, state)
    counts = collect_results(cid, ggw, papi)
    if state in FULL_STATES:
        assert counts == Counter(service_hold=1) and papi.page_calls == []
        release(db, cid)
        assert collect_results(cid, ggw, papi)["ok"] == 3
    else:
        assert counts["ok"] == 3 and counts["service_hold"] == 0


# ---------- проверка токенов ----------

@pytest.mark.parametrize("state", STATES)
def test_token_health_does_not_check_or_refresh_tokens_on_full_hold(web, db, gw, state):
    sign_in(web)
    cid = db.scalar(select(Connection.client_id))
    hold(db, cid, state)
    api = CheckApi()
    counts = run_token_health(gw, api)
    row = db.scalar(select(Connection).execution_options(populate_existing=True))
    if state in FULL_STATES:
        assert counts["service_hold"] == 1 and counts["ok"] == 0 and api.seen == []
        assert row.checked_at is None and row.check_result is None
        release(db, cid)
        assert run_token_health(gw, api)["ok"] == 1
    else:
        assert counts["ok"] == 1 and counts["service_hold"] == 0 and len(api.seen) == 1


# ---------- сводки Telegram ----------

@pytest.fixture
def notify_world(db, bot, tg):
    held, _ = make_client(db, "Первый")
    other, _ = make_client(db, "Второй")
    chats = []
    for client, chat_id in ((held, 1001), (other, 1002)):
        chats.append(make_chat(db, client, chat_id))
        make_published(db, client, "Как выбрать кухню", NOW - timedelta(hours=3))
    tg.calls.clear()
    return held, other, chats


@pytest.mark.parametrize("state", STATES)
def test_digest_slots_and_sending_stop_only_on_full_hold(db, tg, notify_world, state):
    held, other, chats = notify_world
    hold(db, held.id, state, NOW)
    counts, _ = run(tg)
    sent = {m.chat_id for m in messages(db) if m.status == "sent"}
    if state in FULL_STATES:
        assert chats[0].id not in {m.chat_id for m in messages(db)}  # слот остановленного не создан
        assert sent == {chats[1].id} and counts["slot_created"] == 1
        release(db, held.id)
        run(tg, NOW + timedelta(minutes=5))
        assert {m.chat_id for m in messages(db) if m.status == "sent"} == {chats[0].id, chats[1].id}
    else:
        assert sent == {chats[0].id, chats[1].id}  # легкая ступень сводки не останавливает


@pytest.mark.parametrize("state", FULL_STATES)
def test_ready_message_of_held_client_is_cancelled_not_sent(db, tg, notify_world, state):
    held, other, chats = notify_world
    row = pending_row(db, chats[0])
    hold(db, held.id, state, NOW)
    counts, _ = run(tg)
    db.expire_all()
    assert db.get(NotifyMessage, row.id).status == "cancelled" and db.get(NotifyMessage, row.id).error == "service_hold"
    assert counts["service_hold"] >= 1 and all(c[0] != "sendMessage" or c[1].get("chat_id") != 1001 for c in tg.calls)


def test_cancelled_message_does_not_move_the_digest_window(db, tg, notify_world):
    """Отмененная остановкой сводка окно не двигает: после снятия остановки сводка покроет и пропущенное время."""
    held, other, chats = notify_world
    hold(db, held.id, "approved", NOW)
    run(tg)
    release(db, held.id)
    run(tg, NOW + timedelta(minutes=5))
    sent = [m for m in messages(db, chats[0]) if m.status == "sent"]
    assert len(sent) == 1 and sent[0].window_from < NOW - timedelta(hours=3)


def test_sender_uses_its_clock_for_overdue(db, tg, notify_world):
    held, other, chats = notify_world
    db.add(DeletionRequest(client_id=held.id, client_ref=str(held.id), status="new",
                           created_at=NOW - timedelta(days=3)))
    db.commit()
    run(tg)
    assert {m.chat_id for m in messages(db) if m.status == "sent"} == {chats[0].id, chats[1].id}  # 3 дня: легкая
