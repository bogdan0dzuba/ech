"""Оповещение команды о застое в ходе работы клиента (echo_api.client_stall, поручение 18.12, направление 6).
Telegram не вызывается: notify подменяется списком."""
import dataclasses
import uuid
from collections import Counter
from datetime import UTC, date, datetime, timedelta

import pytest
from helpers import sign_in
from sqlalchemy import delete, func, select, text, update
from test_strategy_api import client_of, sign_boss
from test_strategy_generation_input import H

from echo_api import alert_sites, alerts, client_overview, client_stall, domain_moves
from echo_api.config import get_settings
from echo_api.database import session_factory
from echo_api.models import Brief, Client, PlatformAuditLog, Site, TeamAlertChat
from echo_api.notify import sender

T0 = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)


class Box:
    def __init__(self, ok=True):
        self.sent, self.ok = [], ok

    def __call__(self, text):
        self.sent.append(text)
        return self.ok


def go(box, at, force=True, chat=True):
    return client_stall.run(session_factory(), notify=box, now=at, force=force, ready=lambda: chat)


def actions(db, cid):
    db.expire_all()
    return [(a, d.get("step")) for a, d in db.execute(
        select(PlatformAuditLog.action, PlatformAuditLog.detail).where(PlatformAuditLog.object_id == str(cid))
        .order_by(PlatformAuditLog.id))]


def new_client(web, db):
    sign_in(web)
    cid = client_of(db)
    db.execute(update(Client).where(Client.id == cid).values(name="Секретная Компания"))
    db.commit()
    return cid


def test_first_pass_only_starts_the_clock(web, db, gw, monkeypatch):
    cid = new_client(web, db)
    box = Box()
    counts = go(box, T0)
    assert box.sent == [] and counts["seen"] >= 3
    assert {s for a, s in actions(db, cid) if a == client_stall.SEEN} == {"site", "company", "package"}


def test_team_after_24h_client_after_72h_once_per_reason(web, db, gw, monkeypatch):
    cid = new_client(web, db)
    slug = db.scalar(select(Client.slug).where(Client.id == cid))
    box = Box()
    go(box, T0)
    go(box, T0 + timedelta(hours=23))
    assert box.sent == []
    go(box, T0 + timedelta(hours=25))  # пакет за командой: порог 24 часа; сайт и анкета за клиентом еще ждут
    assert len(box.sent) == 1
    text = box.sent[0]
    assert "Сделать нам\n- %s: " % slug in text and "назначить тариф" in text
    assert "Нет тарифа" not in text and "добавить сайт" not in text  # без объяснений и без дел не по порогу
    assert "Секретная" not in text and "@" not in text
    go(box, T0 + timedelta(hours=30))
    assert len(box.sent) == 1  # одна причина: одно сообщение
    go(box, T0 + timedelta(hours=73))
    assert len(box.sent) == 2 and "Напомнить клиенту\n- %s: " % slug in box.sent[1]
    assert "добавить сайт" in box.sent[1] and "назначить тариф" not in box.sent[1]
    go(box, T0 + timedelta(days=10))
    assert len(box.sent) == 2


def test_moved_step_is_cleared_and_new_reason_counts_again(web, db, gw, monkeypatch):
    cid = new_client(web, db)
    box = Box()
    go(box, T0)
    boss = sign_boss(gw, monkeypatch)
    r = boss.put("/api/admin/clients/%s/strategy-month" % cid, json={"month_articles": 5, "reason": "по договору"},
                 headers=H)
    assert r.status_code in (200, 204), r.text
    go(box, T0 + timedelta(hours=1))
    assert (client_stall.CLEARED, "package") in actions(db, cid)
    go(box, T0 + timedelta(hours=30))
    # пакет назначен до порога: оповещения по этому клиенту нет (клиент сотрудника из sign_boss ждет свой пакет)
    slug = db.scalar(select(Client.slug).where(Client.id == cid))
    assert all(slug not in t for t in box.sent)


def failed_rows(db):
    db.expire_all()
    return db.scalar(select(func.count()).select_from(PlatformAuditLog)
                     .where(PlatformAuditLog.action == client_stall.FAILED))


def test_failed_send_retries_after_six_hours(web, db, gw, monkeypatch):
    new_client(web, db)
    bad = Box(ok=False)
    go(bad, T0)
    go(bad, T0 + timedelta(hours=25))
    assert len(bad.sent) == 1 and failed_rows(db) == 1  # одна запись на проход, а не на застой
    go(bad, T0 + timedelta(hours=30, minutes=30))
    assert len(bad.sent) == 1  # повтор не раньше 6 часов
    good = Box()
    go(good, T0 + timedelta(hours=31, minutes=1))
    assert len(good.sent) == 1


def fake_clients(db, n):
    ids = []
    for i in range(n):
        cid = uuid.uuid4()
        db.add(Client(id=cid, name="Клиент %d" % i, slug="c-%02d-%s" % (i, cid.hex[:6])))
        ids.append(cid)
    db.commit()
    return ids


def fake_progress(monkeypatch, steps_of):
    """Подмена хода работы: steps_of(client) -> список (ключ, код, кто) мешающих шагов; исключение = сбой клиента."""
    def build(db_, client):
        return {"steps": [{"key": k, "state": "blocked", "code": c, "who": w, "title": k, "text": "Причина " + c}
                          for k, c, w in steps_of(client)]}

    monkeypatch.setattr(client_stall.progress, "build", build)


def test_no_chat_means_no_attempts_and_no_rows(web, db, gw, monkeypatch):
    fake_clients(db, 20)
    fake_progress(monkeypatch, lambda c: [("package", "none", "team")])
    box = Box(ok=False)
    for h in range(0, 49):  # двое суток проходов раз в час
        counts = go(box, T0 + timedelta(hours=h), chat=False)
    assert box.sent == [] and failed_rows(db) == 0 and counts["no_chat"] == 20


def test_failing_chat_with_many_stalls_tries_rarely(web, db, gw, monkeypatch):
    fake_clients(db, 40)
    fake_progress(monkeypatch, lambda c: [("package", "none", "team")])
    bad = Box(ok=False)
    for h in range(0, 49):
        go(bad, T0 + timedelta(hours=h))
    # порог 24 часа, затем попытка раз в 6 часов: часы 24, 30, 36, 42, 48
    assert len(bad.sent) == 5 and failed_rows(db) == 5


def test_message_holds_at_most_max_lines_and_rest_comes_next(web, db, gw, monkeypatch):
    fake_clients(db, 20)
    fake_progress(monkeypatch, lambda c: [("package", "none", "team")])
    box = Box()
    go(box, T0)
    go(box, T0 + timedelta(hours=25))
    assert box.sent[0].count("\n- ") == client_stall.MAX_LINES and "И еще застоев: 5" in box.sent[0]
    go(box, T0 + timedelta(hours=26))
    assert box.sent[1].count("\n- ") == 5 and "И еще" not in box.sent[1]
    go(box, T0 + timedelta(hours=27))
    assert len(box.sent) == 2


def test_long_lines_are_cut_by_length_not_marked_sent(web, db, gw, monkeypatch):
    fake_clients(db, 10)
    fake_progress(monkeypatch, lambda c: [("package", "x" * 230, "team")])
    monkeypatch.setattr(alerts, "MAX_TEXT", 1200)
    box = Box()
    go(box, T0)
    go(box, T0 + timedelta(hours=25))
    text = box.sent[0]
    lines = text.count("\n- ")
    assert len(text) <= 1200 and 0 < lines < 10 and "И еще застоев: %d" % (10 - lines) in text
    db.expire_all()
    alerted = db.scalar(select(func.count()).select_from(PlatformAuditLog)
                        .where(PlatformAuditLog.action == client_stall.ALERT))
    assert alerted == lines  # отмечены доставленными только вошедшие строки
    go(box, T0 + timedelta(hours=26))
    assert box.sent[1].count("\n- ") == 10 - lines or "И еще" in box.sent[1]


def test_who_change_restarts_clock_code_change_does_not(web, db, gw, monkeypatch):
    fake_clients(db, 1)
    state = {"code": "a", "who": "team"}
    fake_progress(monkeypatch, lambda c: [("package", state["code"], state["who"])])
    box = Box()
    go(box, T0)
    state["code"] = "b"  # тот же исполнитель, другой код: отсчет идет (Н1)
    go(box, T0 + timedelta(hours=12))
    go(box, T0 + timedelta(hours=24))
    assert len(box.sent) == 1 and "Сделать нам\n- " in box.sent[0] and ": назначить тариф." in box.sent[0]
    other = Box()
    fake_clients(db, 1)
    for k in ("code", "who"):
        state[k] = {"code": "c", "who": "client"}[k]
    go(other, T0 + timedelta(hours=30))  # исполнитель сменился: новая причина, отсчет заново (72 часа)
    go(other, T0 + timedelta(hours=60))
    assert other.sent == []
    go(other, T0 + timedelta(hours=102))
    assert len(other.sent) == 1 and other.sent[0].count("\n- ") == 2


def test_one_client_failure_does_not_stop_others(web, db, gw, monkeypatch):
    bad, good = fake_clients(db, 2)

    def steps_of(client):
        if client.id == bad:
            raise RuntimeError("секрет")
        return [("package", "none", "team")]

    fake_progress(monkeypatch, steps_of)
    box = Box()
    assert go(box, T0)["failed"] == 1
    go(box, T0 + timedelta(hours=24))  # ровно порог: уже застой
    assert len(box.sent) == 1 and "секрет" not in box.sent[0]


def test_parallel_run_is_skipped(web, db, gw, monkeypatch):
    with session_factory()() as holder:
        assert holder.scalar(select(func.pg_try_advisory_lock(client_stall.LOCK_KEY)))
        try:
            assert go(Box(), T0) == {"skipped_busy": 1}
        finally:
            holder.scalar(select(func.pg_advisory_unlock(client_stall.LOCK_KEY)))
    assert "skipped_busy" not in go(Box(), T0)


def test_notify_pass_runs_stall_even_when_summaries_fail(monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(client_stall, "run", lambda factory: calls.append(1) or Counter({"seen": 2}))
    monkeypatch.setattr(sender.Runner, "run_once", lambda self: Counter({"sent": 1}))
    assert sender.main() == 0 and calls == [1] and "stall_seen=2" in capsys.readouterr().out

    def broken(*a, **k):
        raise RuntimeError("секрет")

    monkeypatch.setattr(client_stall, "run", broken)
    assert sender.main() == 0  # сбой застоя не меняет код выхода и сводки
    out = capsys.readouterr()
    assert "sent=1" in out.out and "stall_error=1" in out.out and "секрет" not in out.err
    monkeypatch.setattr(sender.Runner, "run_once", broken)
    monkeypatch.setattr(client_stall, "run", lambda factory: calls.append(2) or Counter())
    assert sender.main() == 1 and calls == [1, 2]  # сводки упали, застой все равно посчитан (Н3)


def test_service_hold_clears_and_stays_silent(web, db, gw, monkeypatch):
    cid = new_client(web, db)
    box = Box()
    go(box, T0)
    db.execute(update(Client).where(Client.id == cid).values(status="suspended"))
    db.commit()
    go(box, T0 + timedelta(hours=100))
    assert box.sent == [] and (client_stall.CLEARED, "package") in actions(db, cid)
    go(box, T0 + timedelta(hours=130))  # второй проход после порога: остановленный клиент так и молчит
    assert box.sent == [] and all(s != "service" for a, s in actions(db, cid))


def test_scan_runs_once_an_hour(web, db, gw, monkeypatch):
    new_client(web, db)
    box = Box()
    assert "skipped_recent" not in go(box, T0, force=False)
    assert go(box, T0 + timedelta(minutes=30), force=False) == {"skipped_recent": 1}
    assert "skipped_recent" not in go(box, T0 + timedelta(minutes=56), force=False)


def test_chat_linked_in_admin_counts_without_env(web, db, gw, monkeypatch):
    """Решение 1228: чат привязывается в админке, переменной окружения на сервере может не быть."""
    fake_clients(db, 1)
    fake_progress(monkeypatch, lambda c: [("package", "none", "team")])
    monkeypatch.delenv("TELEGRAM_ALERT_CHAT_ID", raising=False)
    box = Box()

    def run(at):
        return client_stall.run(session_factory(), notify=box, now=at, force=True)  # ready по умолчанию

    run(T0)
    assert run(T0 + timedelta(hours=25))["no_chat"] == 1 and box.sent == []
    db.add(TeamAlertChat(name="team", tg_chat_id=4242, chat_type="private", linked_at=T0, updated_at=T0))
    db.commit()
    assert run(T0 + timedelta(hours=26))["sent"] == 1 and len(box.sent) == 1


def test_scan_mark_is_one_row(web, db, gw, monkeypatch):
    fake_clients(db, 1)
    fake_progress(monkeypatch, lambda c: [("package", "none", "team")])
    for h in range(5):
        go(Box(), T0 + timedelta(hours=h), force=False)
    db.expire_all()
    rows = db.scalars(select(PlatformAuditLog.created_at)
                      .where(PlatformAuditLog.action == client_stall.SCAN)).all()
    assert rows == [T0 + timedelta(hours=4)]


def test_new_reason_after_alert_is_reported_again(web, db, gw, monkeypatch):
    fake_clients(db, 1)
    state = {"code": "topics_none"}
    fake_progress(monkeypatch, lambda c: [("strategy", state["code"], "team")])
    box = Box()
    go(box, T0)
    go(box, T0 + timedelta(hours=25))
    state["code"] = "review_left"  # другой этап того же шага после оповещения
    go(box, T0 + timedelta(hours=26))
    go(box, T0 + timedelta(hours=49))
    assert len(box.sent) == 1
    go(box, T0 + timedelta(hours=50))
    assert len(box.sent) == 2 and ": подготовить стратегию." in box.sent[1]
    go(box, T0 + timedelta(hours=100))
    assert len(box.sent) == 2


def test_stall_line_is_two_words(web, db, gw, monkeypatch):
    fake_clients(db, 1)
    fake_progress(monkeypatch, lambda c: [("package", "none", "team")])
    box = Box()
    go(box, T0)
    go(box, T0 + timedelta(days=3))
    cid, slug = db.execute(select(Client.id, Client.slug)).one()
    link = client_stall.alert_sites.client_link(cid)
    assert box.sent[0] == "Что доделать по клиентам\n\nСделать нам\n- %s: назначить тариф.\nОткрыть: %s" % (slug, link)


def test_unissued_domain_card_is_silent(web, db, gw, monkeypatch):
    bad, good = fake_clients(db, 2)
    fake_progress(monkeypatch, lambda c: [("package", "none", "team")])
    box = Box()
    go(box, T0)
    db.add(PlatformAuditLog(actor_role="super_admin", action=domain_moves.PREPARE, object_id=str(bad), detail={}))
    db.commit()
    go(box, T0 + timedelta(hours=25))
    assert box.sent[0].count("\n- ") == 1 and (client_stall.CLEARED, "package") in actions(db, bad)


def test_notify_exception_is_a_failed_send(web, db, gw, monkeypatch):
    fake_clients(db, 1)
    fake_progress(monkeypatch, lambda c: [("package", "none", "team")])

    def boom(text):
        raise RuntimeError("секрет")

    go(boom, T0)
    assert go(boom, T0 + timedelta(hours=25))["send_failed"] == 1 and failed_rows(db) == 1


def test_broken_session_of_one_client_does_not_spoil_next(web, db, gw, monkeypatch):
    bad, good = fake_clients(db, 2)

    def build(db_, client):
        if client.id == bad:
            db_.execute(text("SELECT no_such_column"))  # транзакция сессии остается сломанной без rollback
        return {"steps": [{"key": "package", "state": "blocked", "code": "none", "who": "team", "title": "package",
                           "text": "Причина"}]}

    monkeypatch.setattr(client_stall.progress, "build", build)
    counts = go(Box(), T0)
    assert (counts["failed"], counts["seen"], counts["clients"]) == (1, 2, 1)  # второй seen: progress_failed


def test_since_is_per_client_and_only_for_blocked(web, db, gw, monkeypatch):
    cid = new_client(web, db)
    other = fake_clients(db, 1)[0]
    for who, step, hours in ((other, "package", 1), (cid, "plan", 2), (cid, "package", 3)):
        db.add(PlatformAuditLog(actor_role="system", action=client_stall.SEEN, object_id=str(who),
                                detail={"step": step, "code": "none", "who": "team"},
                                created_at=T0 + timedelta(hours=hours)))
    db.add(PlatformAuditLog(actor_role="system", action=client_stall.SEEN, object_id=str(other),
                            detail={"step": "site", "code": "no_site", "who": "client"}, created_at=T0))
    db.commit()
    assert client_stall.since_of(db, cid) == {"plan": (T0 + timedelta(hours=2)).isoformat(),
                                              "package": (T0 + timedelta(hours=3)).isoformat()}
    boss = sign_boss(gw, monkeypatch)
    steps = {s["key"]: s for s in boss.get("/api/admin/clients/%s/overview" % cid).json()["progress"]["steps"]}
    assert steps["package"]["since"].startswith("2026-12-18T15:00")
    assert steps["plan"]["state"] == "wait" and steps["plan"]["since"] is None
    assert steps["site"]["since"] is None  # застой чужого клиента на карточке не виден


def test_card_shows_since_for_blocked_steps(web, db, gw, monkeypatch):
    cid = new_client(web, db)
    go(Box(), T0)
    boss = sign_boss(gw, monkeypatch)
    steps = {s["key"]: s for s in boss.get("/api/admin/clients/%s/overview" % cid).json()["progress"]["steps"]}
    assert steps["package"]["since"].startswith("2026-12-18T12:00")
    assert steps["plan"]["since"] is None  # ждет другого шага: не мешает сам


# ---------- хвосты приемок PR #1257 (Issue #1271) ----------

def test_constant_progress_failure_is_one_alert_after_24h(web, db, gw, monkeypatch):
    cid = fake_clients(db, 1)[0]
    broken = {"on": True}

    def steps_of(client):
        if broken["on"]:
            raise RuntimeError("секрет")
        return []

    fake_progress(monkeypatch, steps_of)
    box = Box()
    go(box, T0)
    go(box, T0 + timedelta(hours=23))
    assert box.sent == []
    go(box, T0 + timedelta(hours=24))
    assert len(box.sent) == 1 and "Сделать нам\n- " in box.sent[0]
    assert ": починить расчет хода работы." in box.sent[0]
    assert "секрет" not in box.sent[0]
    go(box, T0 + timedelta(hours=100))
    assert len(box.sent) == 1  # одна причина: одно сообщение
    broken["on"] = False
    go(box, T0 + timedelta(hours=101))
    assert (client_stall.CLEARED, client_stall.PROGRESS_FAILED) in actions(db, cid)
    broken["on"] = True  # сломалось снова: новая причина, отсчет заново
    go(box, T0 + timedelta(hours=102))
    go(box, T0 + timedelta(hours=125))
    assert len(box.sent) == 1
    go(box, T0 + timedelta(hours=126))
    assert len(box.sent) == 2


def test_progress_failure_keeps_open_stalls(web, db, gw, monkeypatch):
    first, second = fake_clients(db, 2)
    broken = set()

    def steps_of(client):
        if client.id in broken:
            raise RuntimeError("x")
        return [("package", "none", "team")] if client.id == second else [("company", "none", "client")]

    fake_progress(monkeypatch, steps_of)
    box = Box()
    go(box, T0)  # у первого ждем клиента, у второго команду
    broken.add(first)
    go(box, T0 + timedelta(hours=1))
    assert (client_stall.CLEARED, "company") not in actions(db, first)  # шаг неизвестен, а не сдвинулся
    go(box, T0 + timedelta(hours=73))  # порог клиента прошел, но шаг при сбое не присылается
    assert len(box.sent) == 1
    assert "анкету о компании" not in box.sent[0] and "починить расчет хода работы" in box.sent[0]
    broken.clear()
    go(box, T0 + timedelta(hours=74))
    assert "Напомнить клиенту\n- " in box.sent[-1]  # отсчет шага не сброшен сбоем
    assert "заполнить анкету о компании" in box.sent[-1]


def test_system_threshold_is_24_hours(web, db, gw, monkeypatch):
    fake_clients(db, 1)
    fake_progress(monkeypatch, lambda c: [("published", "queued", "system")])
    box = Box()
    go(box, T0)
    go(box, T0 + timedelta(hours=23, minutes=59))
    assert box.sent == []
    go(box, T0 + timedelta(hours=24))
    assert len(box.sent) == 1 and "Доделывает сервер\n- " in box.sent[0]


def test_oldest_stall_comes_first(web, db, gw, monkeypatch):
    young, old = fake_clients(db, 2)
    steps = {young: [], old: [("package", "none", "team")]}
    fake_progress(monkeypatch, lambda c: steps[c.id])
    box = Box()
    go(box, T0)
    steps[young] = [("package", "none", "team")]
    go(box, T0 + timedelta(hours=10), chat=False)
    go(box, T0 + timedelta(hours=40))
    slugs = dict(db.execute(select(Client.id, Client.slug)).all())
    text = box.sent[0]
    assert text.index(slugs[old]) < text.index(slugs[young])


def test_card_survives_failed_since_read(web, db, gw, monkeypatch):
    cid = new_client(web, db)
    go(Box(), T0)
    boss = sign_boss(gw, monkeypatch)

    def broken(db_, client_id):
        db_.execute(text("SELECT no_such_column"))

    monkeypatch.setattr(client_stall, "since_of", broken)
    r = boss.get("/api/admin/clients/%s/overview" % cid)
    assert r.status_code == 200, r.text
    steps = {s["key"]: s for s in r.json()["progress"]["steps"]}
    assert steps["package"]["state"] == "blocked" and steps["package"]["since"] is None


def test_notify_pass_survives_profile_failure(monkeypatch, capsys):
    from echo_api.notify import profile

    def broken(*a, **k):
        raise RuntimeError("секрет")

    monkeypatch.setattr(client_stall, "run", lambda factory: Counter())
    monkeypatch.setattr(sender.Runner, "run_once", lambda self: Counter({"sent": 1}))
    monkeypatch.setattr(profile, "sync", broken)
    assert sender.main() == 0  # описание бота сводкам не мешает
    out = capsys.readouterr()
    assert "sent=1" in out.out and "описание бота: ошибка RuntimeError" in out.err and "секрет" not in out.err


# ---------- очередь оператора и суточная сводка (Issue #626) ----------
def test_queue_shows_event_with_age_and_new_reason(web, db, gw, monkeypatch):
    cid = new_client(web, db)
    go(Box(), T0)
    items = client_stall.queue(db, T0 + timedelta(hours=50, minutes=10))
    mine = {x["step"]: x for x in items if x["client_id"] == str(cid)}
    assert set(mine) >= {"site", "company", "package"}
    assert mine["site"]["hours"] == 50 and mine["site"]["who"] == "client" and mine["site"]["title"] == "Добавить сайт"
    assert mine["site"]["since"] == T0.isoformat() and mine["site"]["client_name"] == "Секретная Компания"
    assert mine["package"]["text"]


def test_queue_is_in_admin_attention(web, db, gw, monkeypatch):
    cid = new_client(web, db)
    go(Box(), datetime.now(UTC) - timedelta(hours=26))
    boss = sign_boss(gw, monkeypatch)
    r = boss.get("/api/admin/publications/attention")
    assert r.status_code == 200, r.text
    mine = [x for x in r.json()["queue"] if x["client_id"] == str(cid)]
    assert mine and all(x["hours"] >= 25 for x in mine)


def test_test_projects_and_empty_staff_projects_are_not_in_queue(web, db, gw, monkeypatch):
    cid = new_client(web, db)
    db.add(Site(client_id=cid, url="https://proba.example"))
    db.commit()
    boss = sign_boss(gw, monkeypatch)  # вход сотрудника создает ему пустой проект
    empty = db.scalar(select(Client.id).where(Client.id != cid))
    box = Box()
    go(box, T0)
    queue = client_stall.queue(db, T0)
    assert {(x["client_id"], x["site_url"]) for x in queue} == {(str(cid), "https://proba.example")}
    assert actions(db, empty) == []
    db.add(Brief(client_id=empty, data={"niche": "кухни"}))  # бриф заполнен: проект уже не пустой
    db.commit()
    assert empty not in client_overview.not_client_ids(db)
    db.execute(delete(Brief).where(Brief.client_id == empty))
    db.commit()
    assert boss.post(f"/api/admin/clients/{cid}/test", json={"test": True}, headers=H).status_code == 200
    assert client_stall.queue(db, T0) == []  # сразу, до следующего расчета
    go(box, T0 + timedelta(hours=100))
    assert box.sent == [] and client_stall.open_stalls(db, [cid]) == {}
    boss.post(f"/api/admin/clients/{cid}/test", json={"test": False}, headers=H)
    go(box, T0 + timedelta(hours=101))  # метку сняли: отсчет заново
    assert {x["hours"] for x in client_stall.queue(db, T0 + timedelta(hours=101))} == {0}


def test_reason_change_before_alert_keeps_age_and_updates_text(web, db, gw, monkeypatch):
    cid = new_client(web, db)
    go(Box(), T0)
    for row in db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.object_id == str(cid),
                                                         PlatformAuditLog.action == client_stall.SEEN)):
        row.detail = {**row.detail, "code": "old", "text": "старая причина"}
    db.commit()
    go(Box(), T0 + timedelta(hours=1))
    assert (client_stall.NOTE, "package") in actions(db, cid)
    mine = {x["step"]: x for x in client_stall.queue(db, T0 + timedelta(hours=2))}
    assert mine["package"]["hours"] == 2 and mine["package"]["text"] != "старая причина"


def daily(box, at, chat=True):
    return client_stall.daily(session_factory(), notify=box, now=at, ready=lambda: chat)


def test_daily_summary_once_a_day_in_moscow_hours(web, db, gw, monkeypatch):
    cid = new_client(web, db)
    slug = db.scalar(select(Client.slug).where(Client.id == cid))
    go(Box(), T0)  # 15:00 по Москве
    box = Box()
    daily(box, datetime(2026, 12, 21, 6, 59, tzinfo=UTC))  # 09:59 по Москве
    daily(box, datetime(2026, 12, 21, 17, 0, tzinfo=UTC))  # 20:00
    assert box.sent == []
    daily(box, datetime(2026, 12, 21, 7, 0, tzinfo=UTC))
    daily(box, datetime(2026, 12, 21, 12, 0, tzinfo=UTC))
    assert len(box.sent) == 1
    message = box.sent[0]
    assert message.startswith("Ждет вас\n")
    assert slug in message and "Секретная" not in message
    name = slug + ", сайт не добавлен: "
    assert "\n- %sназначить тариф. Напомнить: добавить сайт, заполнить анкету о компании." % name in message


def morning(day, month=12, year=2026):
    return datetime(year, month, day, 7, 0, tzinfo=UTC)  # 10:00 по Москве


def test_daily_summary_repeats_on_working_days_until_the_step_moves(web, db, gw, monkeypatch):
    new_client(web, db)
    go(Box(), T0)
    box = Box()
    for day in (18, 19, 20):  # пятница, суббота, воскресенье
        daily(box, morning(day))
    assert len(box.sent) == 1
    assert daily(box, morning(19)) == Counter({"skipped_rest": 1})
    daily(box, morning(21))
    daily(box, morning(22))
    assert len(box.sent) == 3 and box.sent[2] == box.sent[1]  # повтор через день, пока шаг стоит
    for key in client_stall.open_stalls(db):
        client_stall._log(db, client_stall.CLEARED, key[0], morning(22), step=key[1])
    db.commit()
    daily(box, morning(23))
    assert len(box.sent) == 3  # шаг сдвинулся: тишина


@pytest.mark.parametrize("day, month, year, rest", [
    (31, 12, 2026, False), (1, 1, 2027, True), (8, 1, 2027, True), (11, 1, 2027, False), (23, 2, 2027, True),
    (8, 3, 2027, True), (3, 5, 2027, False), (4, 11, 2027, True), (25, 12, 2027, True)])
def test_workday(day, month, year, rest):
    assert client_stall.workday(date(year, month, day)) is not rest


def test_daily_summary_skips_stops_without_anyone_to_act(web, db, gw, monkeypatch):
    cid = new_client(web, db)
    moment = datetime(2026, 12, 18, 8, 0, tzinfo=UTC)
    client_stall._log(db, client_stall.SEEN, cid, T0, step="published", code="index_share_hold", who=None, text="Ждем.")
    client_stall._log(db, client_stall.SEEN, cid, T0, step="data", code="wait_first_data", who="system", text="Ждем.")
    db.commit()
    box = Box()
    daily(box, moment)
    assert len(client_stall.queue(db, moment)) == 2 and box.sent == []


def test_daily_summary_marks_only_clients_without_site(web, db, gw, monkeypatch):
    with_site = new_client(web, db)
    other = fake_clients(db, 1)[0]
    go(Box(), T0)
    db.add(Site(client_id=with_site, url="https://example.test/", engine="unknown"))
    db.commit()
    box = Box()
    daily(box, datetime(2026, 12, 18, 8, 0, tzinfo=UTC))
    slugs = dict(db.execute(select(Client.id, Client.slug).where(Client.id.in_([with_site, other]))).all())
    assert slugs[other] + ", сайт не добавлен" in box.sent[0]
    assert "\n- example.test: " in box.sent[0] and "example.test, сайт" not in box.sent[0]
    assert slugs[with_site] not in box.sent[0] and "/admin/clients/%s" % with_site in box.sent[0]


def test_daily_summary_empty_queue_or_no_chat_is_silent(web, db, gw, monkeypatch):
    box = Box()
    daily(box, datetime(2026, 12, 18, 8, 0, tzinfo=UTC))
    new_client(web, db)
    go(Box(), T0)
    daily(box, datetime(2026, 12, 18, 8, 0, tzinfo=UTC), chat=False)
    assert box.sent == []


@pytest.mark.parametrize("alerted", [False, True])
def test_old_stall_without_reason_gets_it_on_next_scan(web, db, gw, monkeypatch, alerted):
    cid = new_client(web, db)
    go(Box(), T0)
    if alerted:
        go(Box(), T0 + timedelta(hours=72))
        assert (client_stall.ALERT, "package") in actions(db, cid)
    for row in db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.object_id == str(cid),
                                                         PlatformAuditLog.action == client_stall.SEEN)):
        row.detail = {k: v for k, v in row.detail.items() if k != "text"}  # запись, сделанная до этой версии
    db.commit()
    go(Box(), T0 + timedelta(hours=73 if alerted else 1))
    mine = {x["step"]: x for x in client_stall.queue(db, T0 + timedelta(hours=80)) if x["client_id"] == str(cid)}
    assert mine["package"]["text"] and mine["package"]["hours"] == 80


def test_queue_words_follow_the_same_reason(web, db, gw, monkeypatch):
    """Причина та же, а слова в ней новые (время следующей проверки сайта): очередь не держит прежнее обещание."""
    cid = new_client(web, db)
    go(Box(), T0)
    row = db.scalar(select(PlatformAuditLog).where(PlatformAuditLog.object_id == str(cid), PlatformAuditLog.action
                    == client_stall.SEEN, PlatformAuditLog.detail["step"].as_string() == "package"))
    now = row.detail["text"]
    row.detail = {**row.detail, "text": "повторим 23.12"}
    db.commit()
    for hours in (1, 2):
        go(Box(), T0 + timedelta(hours=hours))
    mine = {x["step"]: x for x in client_stall.queue(db, T0 + timedelta(hours=3)) if x["client_id"] == str(cid)}
    assert mine["package"]["text"] == now and mine["package"]["hours"] == 3
    assert actions(db, cid).count((client_stall.NOTE, "package")) == 1  # тот же текст второй раз не пишем


def test_failed_daily_summary_does_not_silence_stall_alerts(web, db, gw, monkeypatch):
    new_client(web, db)
    go(Box(), T0)

    def down(text):
        raise RuntimeError("секрет")

    at = datetime(2026, 12, 18, 8, 0, tzinfo=UTC)
    assert daily(down, at) == {"not_sent": 1}
    assert daily(Box(), at + timedelta(hours=1)) == Counter()  # повтор не раньше чем через RETRY_FAILED
    box = Box()
    go(box, T0 + timedelta(hours=72))
    assert len(box.sent) == 1
    box = Box()
    daily(box, at + client_stall.RETRY_FAILED + timedelta(minutes=1))
    assert len(box.sent) == 1


def test_stall_message_is_a_table_with_client_links(monkeypatch):
    changed = dataclasses.replace(get_settings(), app_origin="https://app.example.test")
    monkeypatch.setattr(alert_sites, "get_settings", lambda: changed)
    items = [{"client_id": "1", "slug": "a", "site": "a.ru", "title": "Назначить тариф", "who": "team"},
             {"client_id": "1", "slug": "a", "site": "a.ru", "title": "Подключить Яндекс", "who": "team"},
             {"client_id": "2", "slug": "b", "site": "b.ru", "title": "Добавить сайт", "who": "client"}]
    said = client_stall.message(items, 3)
    link = "https://app.example.test/admin/clients/"
    assert said.split("\n") == [
        "Что доделать по клиентам", "",
        "Напомнить клиенту", "- b.ru: добавить сайт.", "Открыть: " + link + "2", "",
        "Сделать нам", "- a.ru: назначить тариф, подключить Яндекс.", "Открыть: " + link + "1", "",
        client_stall.MORE % 3]
    assert said.rich.count("<table") == 2 and "<td>a.ru</td><td>Назначить тариф, подключить Яндекс</td>" in said.rich
    assert '<p>Открыть: <a href="%s1">a.ru</a></p>' % link in said.rich
    assert said.button == ("Открыть клиентов", "/admin/clients")


def test_old_prices_are_in_queue_and_daily_summary(db):
    """Вышедшие статьи с прежней ценой (Issue #388): одна строка на клиента, команде; тестовые проекты не видны."""
    from test_article_prices import NEW, out, ready, save
    from test_publisher import pub

    cid, _, _ = out(db)
    assert client_stall.queue(db, T0) == []
    second = pub(db, ready(db, cid, slug="vtoraya"))
    second.status, second.published_at = "published", T0
    save(db, cid, NEW)
    db.execute(update(Brief).where(Brief.client_id == cid).values(updated_at=T0))
    db.commit()
    moment = datetime(2026, 12, 21, 8, 0, tzinfo=UTC)
    line, = client_stall.queue(db, moment)
    assert (line["client_id"], line["step"], line["who"], line["since"], line["hours"]) == (
        str(cid), "old_prices", "team", T0.isoformat(), 68)
    assert line["title"] == "Поправить цены в вышедших статьях: 2" and "Ждет решения" in line["text"]
    box = Box()
    daily(box, moment)
    message, = box.sent
    assert "- " in message and "оправить цены в вышедших статьях: 2" in message
    db.execute(update(Client).where(Client.id == cid).values(test=True))
    db.commit()
    assert client_stall.queue(db, moment) == []


def test_old_prices_of_hidden_project_do_not_reach_team_chat(db):
    """Скрытый проект (решение 1687): в общий чат ни строки, ни ссылки, соседняя работа уходит; в списке он остается."""
    from test_article_prices import NEW, out, save

    moment = datetime(2026, 12, 21, 8, 0, tzinfo=UTC)
    secret, _, _ = out(db)
    save(db, secret, NEW)
    db.execute(update(Client).where(Client.id == secret).values(hidden=True))
    db.commit()
    box = Box()
    daily(box, moment)
    assert box.sent == [] and [x["client_id"] for x in client_stall.queue(db, moment)] == [str(secret)]
    seen, _, _ = out(db, slug="sosed", site="https://sosed.ru")
    save(db, seen, NEW)
    daily(box, moment)
    message, = box.sent
    assert message.count("\n- ") == 1 and str(seen) in message and str(secret) not in message
