"""Оповещение команды о застое в ходе работы клиента (echo_api.client_stall, поручение 18.12, направление 6).
Telegram не вызывается: notify подменяется списком."""
from datetime import UTC, datetime, timedelta

from helpers import sign_in
from sqlalchemy import select, update
from test_strategy_api import client_of, sign_boss
from test_strategy_generation_input import H

from echo_api import client_stall
from echo_api.database import session_factory
from echo_api.models import Client, PlatformAuditLog

T0 = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)


class Box:
    def __init__(self, ok=True):
        self.sent, self.ok = [], ok

    def __call__(self, text):
        self.sent.append(text)
        return self.ok


def go(box, at, force=True):
    return client_stall.run(session_factory(), notify=box, now=at, force=force)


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
    assert slug in text and "«Пакет назначен», за Echo AI, 25 ч" in text and "Нет тарифа" in text
    assert "«Сайт добавлен»" not in text and "Секретная" not in text and "@" not in text
    go(box, T0 + timedelta(hours=30))
    assert len(box.sent) == 1  # одна причина: одно сообщение
    go(box, T0 + timedelta(hours=73))
    assert len(box.sent) == 2 and "«Сайт добавлен», ждем клиента, 3 дн." in box.sent[1]
    assert "«Пакет назначен»" not in box.sent[1]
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


def test_failed_send_retries_after_six_hours(web, db, gw, monkeypatch):
    new_client(web, db)
    bad = Box(ok=False)
    go(bad, T0)
    go(bad, T0 + timedelta(hours=25))
    assert len(bad.sent) == 1
    go(bad, T0 + timedelta(hours=30, minutes=30))
    assert len(bad.sent) == 1  # повтор не раньше 6 часов
    good = Box()
    go(good, T0 + timedelta(hours=31, minutes=1))
    assert len(good.sent) == 1


def test_service_hold_clears_and_stays_silent(web, db, gw, monkeypatch):
    cid = new_client(web, db)
    box = Box()
    go(box, T0)
    db.execute(update(Client).where(Client.id == cid).values(status="suspended"))
    db.commit()
    go(box, T0 + timedelta(hours=100))
    assert box.sent == [] and (client_stall.CLEARED, "package") in actions(db, cid)


def test_scan_runs_once_an_hour(web, db, gw, monkeypatch):
    new_client(web, db)
    box = Box()
    assert "skipped_recent" not in go(box, T0, force=False)
    assert go(box, T0 + timedelta(minutes=30), force=False) == {"skipped_recent": 1}
    assert "skipped_recent" not in go(box, T0 + timedelta(minutes=56), force=False)


def test_card_shows_since_for_blocked_steps(web, db, gw, monkeypatch):
    cid = new_client(web, db)
    go(Box(), T0)
    boss = sign_boss(gw, monkeypatch)
    steps = {s["key"]: s for s in boss.get("/api/admin/clients/%s/overview" % cid).json()["progress"]["steps"]}
    assert steps["package"]["since"].startswith("2026-12-18T12:00")
    assert steps["plan"]["since"] is None  # ждет другого шага: не мешает сам
