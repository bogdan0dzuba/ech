"""Прогон отправки сводок: инварианты 1-6, 9 и 11 docs/TELEGRAM-NOTIFY.md (решение 51). Поддельный Telegram."""
import logging
import threading
from datetime import timedelta
from types import SimpleNamespace

import pytest
from notify_support import (
    NOW,
    SLOT_10,
    TOKEN,
    fail,
    make_chat,
    make_client,
    make_published,
    messages,
    reload,
    restore_hold,
)
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from echo_api import telegram_publisher as tp
from echo_api.database import session_factory
from echo_api.models import AuditLog, NotifyMessage, NotifyReportMessage
from echo_api.notify import __main__ as notify_cli
from echo_api.notify import sender
from echo_api.notify.sender import Runner

pytestmark = pytest.mark.usefixtures("plain_only")


TITLE = "Как выбрать кухню"


def runner(tg, at=NOW, **kw):
    sleeps = []
    r = Runner(session_factory(), transport=tg.transport, clock=lambda: at, sleep=sleeps.append,
               monotonic=lambda: 0.0, **kw)
    return r, sleeps


def run(tg, at=NOW, **kw):
    r, sleeps = runner(tg, at, **kw)
    r.run_once()
    return r.counts, sleeps


@pytest.fixture
def world(db, bot, tg):
    """Клиент с чатом (согласие и галочка «опубликовано») и статьей, опубликованной внутри окна сводки."""
    client, user = make_client(db)
    chat = make_chat(db, client, 1001)
    make_published(db, client, TITLE, NOW - timedelta(hours=3))
    tg.calls.clear()
    return SimpleNamespace(client=client, user=user, chat=chat)


def pending_row(db, chat, slot_offset=0, status="pending", **kw):
    slot = SLOT_10 - timedelta(hours=20 + slot_offset)  # моложе 24 часов: старше устаревает (expired)
    row = NotifyMessage(client_id=chat.client_id, chat_id=chat.id, slot_at=slot,
                        window_from=NOW - timedelta(days=2), window_to=NOW - timedelta(days=1), text="Сводка",
                        text_sha256="0" * 64, status=status, **kw)
    db.add(row)
    db.commit()
    return row


# ---- 1. без согласия ничего ---------------------------------------------------------------------------

@pytest.mark.parametrize("change", [
    {"consent_at": None}, {"kinds": []}, {"paused_at": NOW}, {"status": "stopped"},
    {"status": "blocked"}, {"status": "unlinked"},
])
def test_inv1_chat_without_consent_or_active_state_gets_nothing(world, db, tg, change):
    for key, value in change.items():
        setattr(world.chat, key, value)
    db.commit()
    counts, _ = run(tg)
    assert tg.sent() == [] and messages(db) == [] and counts["slot_created"] == 0


@pytest.mark.parametrize("change", [
    "paused_at = now()", "status = 'unlinked'", "status = 'stopped'", "status = 'blocked'", "consent_at = NULL",
    "kinds = '{}'",
])
def test_inv1_change_after_row_creation_cancels_the_message(world, db, tg, change):
    """Условия проверяются в UPDATE взятия строки, а не только при создании сводки."""
    r, _ = runner(tg)
    r.create_slots()
    assert [m.status for m in messages(db)] == ["pending"]
    db.execute(text("UPDATE notify_chat SET %s" % change))
    db.commit()
    counts, _ = run(tg)
    assert tg.sent() == [] and [(m.status, m.error) for m in messages(db)] == [("cancelled", "chat_not_allowed")]
    assert counts["cancelled"] == 1


def test_disabled_person_gets_nothing_in_private_chat_until_enabled(world, db, tg):
    """Вход сотрудника отключили: сводки клиента в его личный Telegram не идут. Группу клиента это не трогает, а после
    включения входа сводки возвращаются сами."""
    group = make_chat(db, world.client, -1002, chat_type="group")
    world.chat.linked_by = group.linked_by = world.user.id
    r, _ = runner(tg)
    r.create_slots()  # строка для личного чата готова до отключения
    world.user.disabled_at = NOW
    db.commit()
    run(tg)
    assert [call["chat_id"] for call in tg.sent()] == [-1002]
    assert [(m.status, m.error) for m in messages(db, world.chat)] == [("cancelled", "chat_not_allowed")]

    later = NOW + timedelta(days=1)
    run(tg, later)
    assert len(messages(db, world.chat)) == 1  # и новых строк для него не готовим
    db.execute(text("UPDATE app_user SET disabled_at = NULL"))
    db.commit()
    tg.calls.clear()
    run(tg, later)
    assert 1001 in [call["chat_id"] for call in tg.sent()]


def test_inv1_pending_row_for_chat_without_consent_is_never_sent(world, db, tg):
    chat = make_chat(db, world.client, 1002, consent=False, kinds=())
    pending_row(db, chat)
    run(tg)
    assert all(call["chat_id"] != 1002 for call in tg.sent())
    assert [m.status for m in messages(db, chat)] == ["cancelled"]


# ---- 2. один слот = одно сообщение ----------------------------------------------------------------------

def test_inv2_rerun_in_same_slot_creates_no_second_message(world, db, tg):
    run(tg)
    run(tg)
    run(tg, NOW + timedelta(minutes=5))
    assert len(tg.sent()) == 1 and [m.status for m in messages(db)] == ["sent"]
    row = messages(db)[0]
    assert (row.attempts, row.slot_at, row.tg_message_id) == (1, SLOT_10, 101)
    assert tg.sent()[0]["chat_id"] == 1001 and TITLE in tg.sent()[0]["text"]
    assert reload(db, world.chat).last_sent_at == NOW


def test_inv2_slot_is_unique_in_database(world, db):
    pending_row(db, world.chat)
    with pytest.raises(IntegrityError, match="uq_notify_message_slot"):
        pending_row(db, world.chat)
    db.rollback()


def test_inv2_request_goes_out_only_after_claim_with_send_started_at(world, db, tg):
    seen = []

    def inside_request():
        with session_factory()() as other:
            row = other.execute(select(NotifyMessage.status, NotifyMessage.send_started_at,
                                       NotifyMessage.attempts)).one()
        seen.append(row)

    tg.gate = inside_request
    run(tg)
    assert seen == [("sending", NOW, 1)]  # к моменту запроса строка уже sending и с отметкой


def test_inv2_claim_is_one_shot_and_foreign_sending_row_is_not_sent(world, db, tg):
    row = pending_row(db, world.chat)
    r, _ = runner(tg)
    assert r._claim(row.id) is not None
    assert r._claim(row.id) is None  # второй захват той же строки не проходит
    db.execute(text("UPDATE notify_message SET send_started_at = :t"), {"t": NOW})
    db.commit()
    other_chat = make_chat(db, world.client, 1002, frequency="weekly")  # в четверг слота нет: своей сводки не будет
    taken = pending_row(db, other_chat, status="sending", send_started_at=NOW - timedelta(minutes=1))
    run(tg)
    assert reload(db, taken).status == "sending"  # чужая строка в отправке не трогается и не шлется
    assert all(call["chat_id"] != 1002 for call in tg.sent())


# ---- 3. неизвестный исход не повторяется ---------------------------------------------------------------

@pytest.mark.parametrize("outcome,error", [
    (TimeoutError("read timed out"), "no_reply"),
    ((502, b"<html>Bad Gateway</html>"), "http_502"),
    ((200, b"not json"), "http_200"),
    ((500, {"ok": False, "error_code": 500, "description": "Internal"}), "http_500"),
])
def test_inv3_unknown_outcome_is_never_retried(world, db, tg, outcome, error):
    tg.on("sendMessage", outcome)
    counts, _ = run(tg)
    assert counts["unknown"] == 1
    row = messages(db)[0]
    assert (row.status, row.error, row.attempts) == ("unknown", error, 1)
    for later in (NOW, NOW + timedelta(minutes=5), NOW + timedelta(hours=1)):
        run(tg, later)
    assert len(tg.sent()) == 1 and messages(db)[0].status == "unknown"


def test_inv3_stale_sending_older_than_10_minutes_becomes_unknown(world, db, tg):
    old = pending_row(db, world.chat, status="sending", send_started_at=NOW - timedelta(minutes=11))
    fresh = pending_row(db, make_chat(db, world.client, 1002, frequency="weekly"), status="sending",
                        send_started_at=NOW - timedelta(minutes=5))
    counts, _ = run(tg)
    assert counts["stale_to_unknown"] == 1
    assert (reload(db, old).status, reload(db, old).error) == ("unknown", "stale_sending")
    assert reload(db, fresh).status == "sending"
    assert all(call["chat_id"] not in (1002,) for call in tg.sent())
    run(tg, NOW + timedelta(minutes=30))
    assert [call["text"] for call in tg.sent()].count("Сводка") == 0  # старое сообщение заново не шлется


def test_inv3_no_connection_retries_up_to_three_takes_then_failed(world, db, tg):
    tg.on("sendMessage", tp.NotSent("OSError"), tp.NotSent("OSError"), tp.NotSent("OSError"))
    at = NOW
    for attempt in (1, 2):
        counts, _ = run(tg, at)
        row = messages(db)[0]
        assert (row.status, row.attempts, row.error) == ("pending", attempt, "no_connection")
        assert row.not_before == at + timedelta(minutes=1) and counts["retry_no_connection"] == 1
        run(tg, at + timedelta(seconds=30))  # пауза еще идет
        assert len(tg.sent()) == attempt
        at += timedelta(minutes=2)
    run(tg, at)
    row = messages(db)[0]
    assert (row.status, row.attempts, row.error) == ("failed", 3, "no_connection")
    run(tg, at + timedelta(hours=1))
    assert len(tg.sent()) == 3  # failed не повторяется


def test_inv3_no_connection_then_success_sends_exactly_once(world, db, tg):
    tg.on("sendMessage", tp.NotSent("OSError"))
    run(tg)
    run(tg, NOW + timedelta(minutes=2))
    assert [m.status for m in messages(db)] == ["sent"] and len(tg.sent()) == 2 and messages(db)[0].attempts == 2


def test_inv3_429_pauses_message_and_stops_the_whole_run(world, db, tg):
    second = make_chat(db, world.client, 1002)
    tg.on("sendMessage", fail(429, "Too Many Requests: retry after 40", retry_after=40))
    counts, _ = run(tg)
    assert len(tg.sent()) == 1 and counts["retry_rate_limited"] == 1  # второй чат в этом прогоне не отправлен
    first, other = messages(db)[0], messages(db)[1]
    assert {first.status, other.status} == {"pending"}
    paused = first if first.not_before else other
    assert paused.not_before == NOW + timedelta(seconds=40) and paused.error == "rate_limited"
    run(tg, NOW + timedelta(seconds=10))  # пауза не прошла: ушла только вторая строка
    assert len(tg.sent()) == 2 and tg.sent()[0]["chat_id"] != tg.sent()[1]["chat_id"]
    assert second.id in {m.chat_id for m in messages(db)}
    run(tg, NOW + timedelta(seconds=60))
    assert len(tg.sent()) == 3 and {m.status for m in messages(db)} == {"sent"}


# ---- 4. блокировка бота ------------------------------------------------------------------------------

@pytest.mark.parametrize("outcome,reason", [
    (fail(403, "Forbidden: bot was blocked by the user"), "user_blocked"),
    (fail(403, "Forbidden: user is deactivated"), "user_blocked"),
    (fail(403, "Forbidden: bot was kicked from the group chat"), "bot_removed"),
    (fail(403, "Forbidden: bot is not a member of the channel chat"), "bot_removed"),
    (fail(403, "Forbidden: need administrator rights in the channel chat"), "no_rights"),
    (fail(400, "Bad Request: chat not found"), "chat_not_found"),
    (fail(400, "Bad Request: need administrator rights in the channel chat"), "no_rights"),
    (fail(400, "Bad Request: not enough rights to send text messages to the chat"), "no_rights"),
])
def test_inv4_blocked_chat_cancels_its_messages_and_stays_silent(world, db, tg, outcome, reason):
    extra = pending_row(db, world.chat)  # еще одна неотправленная сводка этого чата
    tg.on("sendMessage", outcome)
    counts, _ = run(tg)
    assert counts["blocked"] == 1
    chat = reload(db, world.chat)
    assert (chat.status, chat.status_reason) == ("blocked", reason)
    assert {m.status for m in messages(db)} == {"cancelled"} and reload(db, extra).status == "cancelled"
    assert any(a.action == "notify.blocked" for a in db.scalars(select(AuditLog)))
    run(tg, NOW + timedelta(minutes=5))
    run(tg, NOW + timedelta(days=1, minutes=5))
    assert len(tg.sent()) == 1  # следующие прогоны ничего не шлют


def test_inv4_group_migrated_to_supergroup_keeps_message_pending_and_updates_id(world, db, tg):
    group = make_chat(db, world.client, -777, chat_type="group")
    world.chat.status = "stopped"
    db.commit()
    tg.on("sendMessage", fail(400, "Bad Request: group chat was upgraded to a supergroup chat",
                              migrate_to_chat_id=-1001999888777))
    counts, _ = run(tg)
    assert counts["migrated"] == 1
    chat = reload(db, group)
    assert (chat.tg_chat_id, chat.chat_type, chat.status) == (-1001999888777, "supergroup", "active")
    row = messages(db)[0]
    assert (row.status, row.error) == ("pending", "migrated")  # не считается отправленным
    run(tg, NOW + timedelta(minutes=5))
    assert tg.sent()[-1]["chat_id"] == -1001999888777 and messages(db)[0].status == "sent"
    assert len(tg.sent()) == 2


def test_other_rejections_fail_the_message_but_not_the_chat(world, db, tg):
    tg.on("sendMessage", fail(400, "Bad Request: message is too long"))
    run(tg)
    assert [(m.status, m.error) for m in messages(db)] == [("failed", "rejected_400")]
    assert reload(db, world.chat).status == "active"


def test_revoked_token_keeps_message_and_stops_run(world, db, tg):
    tg.on("sendMessage", fail(401, "Unauthorized"))
    counts, _ = run(tg)
    row = messages(db)[0]
    assert counts["unauthorized"] == 1 and (row.status, row.error) == ("pending", "unauthorized")
    assert row.not_before == NOW + timedelta(minutes=30)


# ---- 5. один запуск за раз -----------------------------------------------------------------------------

def test_inv5_second_parallel_run_exits_at_once(world, db, tg):
    started, release = threading.Event(), threading.Event()

    def hold():
        started.set()
        assert release.wait(10)

    tg.gate = hold
    first, _ = runner(tg)
    thread = threading.Thread(target=first.run_once)
    thread.start()
    try:
        assert started.wait(10)
        second, _ = runner(tg)
        second.run_once()
        assert second.counts["busy"] == 1 and sum(second.counts.values()) == 1
        assert len(tg.sent()) == 1
    finally:
        release.set()
        thread.join(10)
    assert messages(db)[0].status == "sent" and len(tg.sent()) == 1
    third, _ = runner(tg)
    third.run_once()  # блокировка снята после первого прогона
    assert third.counts["busy"] == 0


# ---- 6. пределы Telegram --------------------------------------------------------------------------------

def test_inv6_pause_between_messages_is_at_least_50_ms(world, db, tg):
    for i in range(2):
        make_chat(db, world.client, 2000 + i)
    counts, sleeps = run(tg)
    assert counts["sent"] == 3 and len(tg.sent()) == 3
    assert len(sleeps) == 2 and all(s >= 0.05 for s in sleeps)


def test_window_of_the_report_does_not_hold_the_digest(world, db, tg):
    """Окно 10:00-20:00 только у отчетов: сводка, готовая к отправке, уходит и в 21:00."""
    row = pending_row(db, world.chat)
    run(tg, NOW + timedelta(hours=11) - timedelta(days=1))
    db.refresh(row)
    assert row.status == "sent"


def test_inv6_pace_uses_real_elapsed_time(world, db, tg):
    clock = iter([10.0, 10.02, 10.02, 10.2, 10.2, 11.0])
    sleeps = []
    for i in range(2):
        make_chat(db, world.client, 2000 + i)
    r = Runner(session_factory(), transport=tg.transport, clock=lambda: NOW, sleep=sleeps.append,
               monotonic=lambda: next(clock))
    r.run_once()
    assert r.counts["sent"] == 3 and len(sleeps) == 1 and sleeps[0] == pytest.approx(0.03)  # 50 - 20 мс прошло


def test_inv6_one_slot_per_chat_per_run_and_run_limit(world, db, tg):
    pending_row(db, world.chat)  # второй неотправленный слот того же чата
    counts, _ = run(tg)
    assert len(tg.sent()) == 1 and counts["deferred_same_chat"] == 1
    run(tg, NOW + timedelta(minutes=5))
    assert len(tg.sent()) == 2  # вторая строка уходит в следующем прогоне
    for i in range(3):
        pending_row(db, make_chat(db, world.client, 3000 + i, frequency="weekly"), slot_offset=i)
    counts, _ = run(tg, NOW + timedelta(minutes=10), max_per_run=2)
    assert len(tg.sent()) == 4 and counts["sent"] == 2
    assert sorted(m.status for m in messages(db)).count("pending") == 1


def test_bot_not_configured_everything_stands(db, tg):
    client, _ = make_client(db)
    make_chat(db, client)
    counts, _ = run(tg)
    assert counts["no_bot"] == 1 and tg.calls == [] and messages(db) == []


# ---- 9. токен не попадает наружу ------------------------------------------------------------------------

def test_inv9_token_never_appears_in_output_logs_or_tables(world, db, tg, bot, monkeypatch, capsys, caplog):
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(tp, "make_transport", lambda *a, **k: tg.transport)
    other = make_chat(db, world.client, 1002)
    third = make_chat(db, world.client, 1003)
    tg.on("sendMessage", fail(403, "Forbidden: bot was blocked by the user, token " + TOKEN),
          TimeoutError("read timed out for /bot" + TOKEN + "/sendMessage"),
          fail(400, "Bad Request: " + TOKEN))
    monkeypatch.setattr(sender, "utcnow", lambda: NOW)
    assert notify_cli.main(["run"]) == 0
    out = capsys.readouterr()
    assert out.out.startswith("итог: ") and "blocked=1" in out.out and "unknown=1" in out.out
    dump = ""
    for table in ("notify_message", "notify_chat", "audit_log", "platform_audit_log", "notify_link_code"):
        dump += db.execute(text("SELECT coalesce(string_agg(t::text, ' '), '') FROM %s t" % table)).scalar_one()
    for blob in (out.out, out.err, caplog.text, dump):
        assert TOKEN not in blob and TOKEN.split(":")[1] not in blob
    assert other and third
    # текст сводки в итог прогона не попал
    assert TITLE not in out.out and TITLE not in out.err


def test_cli_usage(capsys):
    assert notify_cli.main([]) == 2 and notify_cli.main(["status"]) == 2
    assert "echo_api.notify run" in capsys.readouterr().err


def test_cli_db_failure_prints_only_exception_type(monkeypatch, capsys):
    def broken(*a, **k):
        raise RuntimeError("password=secret " + TOKEN)

    monkeypatch.setattr(sender.Runner, "run_once", broken)
    assert sender.main() == 1
    err = capsys.readouterr().err
    assert err.strip() == "ошибка: RuntimeError" and TOKEN not in err


def test_unreadable_token_counts_as_not_configured(world, db, tg):
    """Строка токена не расшифровывается (смена ключа без rewrap): прогон не падает каждые 5 минут, ничего не шлет."""
    db.execute(text("UPDATE platform_secret SET key_enc = '\\x0100' WHERE kind = 'telegram_notify'"))
    db.commit()
    counts, _ = run(tg)
    assert counts["token_unreadable"] == 1 and tg.sent() == []


def test_lost_settle_does_not_touch_last_sent_at(world, db, tg, monkeypatch):
    """Строку успели перевести из sending (например, в unknown): итог ok не пишет отправку и время в чат."""
    real = Runner._settle

    def steal(self, message_id, *args):
        with session_factory()() as s, s.begin():
            s.execute(text("UPDATE notify_message SET status = 'unknown' WHERE id = :id"), {"id": message_id})
        return real(self, message_id, *args)

    monkeypatch.setattr(Runner, "_settle", steal)
    counts, _ = run(tg)
    assert counts["settle_lost"] == 1 and reload(db, world.chat).last_sent_at is None


def test_two_clients_in_one_telegram_chat_get_one_message_per_run(db, bot, tg):
    """Один Telegram-чат привязан к двум клиентам: за прогон в него уходит одно сообщение (предел 1 в секунду)."""
    first, _ = make_client(db, "Первый")
    second, _ = make_client(db, "Второй")
    make_chat(db, first, -1001777)
    make_chat(db, second, -1001777)
    make_published(db, first, "Статья первого", NOW - timedelta(hours=3))
    make_published(db, second, "Статья второго", NOW - timedelta(hours=3))
    tg.calls.clear()
    counts, _ = run(tg)
    assert len(tg.sent()) == 1 and counts["deferred_same_chat"] == 1
    run(tg, NOW + timedelta(minutes=5))
    assert len(tg.sent()) == 2 and {m.status for m in messages(db)} == {"sent"}


def test_pending_older_than_24_hours_expires_and_its_window_rolls_forward(world, db, tg):
    """Бот был не настроен сутки: старая сводка не уходит с устаревшим текстом, ее содержимое войдет в следующую."""
    old = pending_row(db, world.chat, slot_offset=10)  # слот 30 часов назад
    counts, _ = run(tg)
    assert counts["expired"] == 1 and reload(db, old).status == "cancelled" and reload(db, old).error == "expired"
    assert len(tg.sent()) == 1 and TITLE in tg.sent()[0]["text"]


def test_digest_ends_with_unsubscribe_line(world, db, tg):
    run(tg)
    assert tg.sent()[0]["text"].split("\n")[-1] == "Остановить: /stop в этом чате или кабинет Echo AI, Уведомления"


@pytest.mark.parametrize("new_id,chat_type", [(-1001999888777, "private"), (-555, "group"), (12345, "group")])
def test_migrate_reply_is_applied_only_from_group_to_supergroup_id(db, bot, tg, new_id, chat_type):
    client, _ = make_client(db)
    chat = make_chat(db, client, -777 if chat_type == "group" else 777, chat_type=chat_type)
    make_published(db, client, TITLE, NOW - timedelta(hours=3))
    tg.calls.clear()
    tg.on("sendMessage", fail(400, "Bad Request: group chat was upgraded to a supergroup chat",
                              migrate_to_chat_id=new_id))
    run(tg)
    got = reload(db, chat)
    assert got.tg_chat_id != new_id and messages(db)[0].status == "failed"
    assert messages(db)[0].error == "migrate_refused"


# ---- 11. база восстановлена из копии (Issue #1635) -------------------------------------------------------

def report_row(db, chat):
    row = NotifyReportMessage(client_id=chat.client_id, chat_id=chat.id, week_start=NOW.date() - timedelta(days=10),
                              text="Отчет", text_sha256="0" * 64, status="pending", expires_at=NOW + timedelta(days=1),
                              created_at=NOW)
    db.add(row)
    db.commit()
    return row


@pytest.mark.parametrize("reason", ["db_identity_changed", "guard_missing", "manual"])
def test_inv11_after_restore_nothing_goes_and_the_queue_is_dropped(world, db, tg, reason):
    """Сводка могла уйти после копии: из очереди она снимается, слот занят, после снятия запрета не вернется."""
    old, weekly = pending_row(db, world.chat), report_row(db, world.chat)
    done = pending_row(db, world.chat, 1, status="sent")
    restore_hold(db, reason)
    counts, _ = run(tg)
    assert tg.sent() == [] and (counts["restore_hold"], counts["restore_cancelled"]) == (1, 3)
    assert {(m.slot_at, m.status, m.error) for m in messages(db) if m.id != done.id} == {
        (old.slot_at, "cancelled", "restore_hold"), (SLOT_10, "cancelled", "restore_hold")}
    assert reload(db, done).status == "sent"
    assert (reload(db, weekly).status, weekly.error) == ("cancelled", "restore_hold")
    restore_hold(db, None)
    counts, _ = run(tg)
    assert tg.sent() == [] and counts["slot_created"] == 0
    run(tg, NOW + timedelta(days=1))
    [message] = tg.sent()
    assert TITLE in message["text"]  # окно не сдвинулось: событие приходит со следующей сводкой


def test_inv11_restored_copy_is_seen_before_the_publisher(world, db, tg):
    """Публикатор после восстановления еще не запускался, запрета в строке нет: база узнается по опознанию."""
    pending_row(db, world.chat)
    restore_hold(db, None)
    db.execute(text("UPDATE publisher_guard SET db_identity = 'copy-of-another-db:1'"))
    db.commit()
    counts, _ = run(tg)
    assert tg.sent() == [] and counts["restore_cancelled"] == 2


def test_inv11_after_downtime_the_queue_waits(world, db, tg):
    old = pending_row(db, world.chat)
    restore_hold(db, "run_gap")
    counts, _ = run(tg)
    assert tg.sent() == [] and counts["restore_hold"] == 1 and counts["restore_cancelled"] == 0
    assert [(m.id, m.status) for m in messages(db)] == [(old.id, "pending")]
    restore_hold(db, None)
    run(tg)
    assert len(tg.sent()) == 1 and reload(db, old).status == "sent"


def test_inv11_hold_in_the_middle_of_a_run_stops_the_next_send(world, db, tg):
    second = make_chat(db, world.client, 1002)
    pending_row(db, world.chat)
    pending_row(db, second)
    tg.gate = lambda: restore_hold(db, "manual")
    counts, _ = run(tg)
    assert len(tg.sent()) == 1 and counts["sent"] == 1 and counts["restore_hold"] >= 1
    assert sorted(m.status for m in messages(db)) == ["pending", "pending", "pending", "sent"]
