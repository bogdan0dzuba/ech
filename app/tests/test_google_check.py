"""Санкции Google раз в месяц смотрит человек (echo_api.google_check, Issue #2037): кого и когда просим проверить,
отметка сотрудника и пауза публикаций. Telegram не вызывается: notify подменяется списком."""
import json
import uuid
from collections import Counter
from datetime import UTC, datetime, timedelta

import pytest
from helpers import ORIGIN
from sqlalchemy import delete, select, text, update
from test_admin_pause import H, two

from echo_api import alert_sites, alerts, domain_moves, google_check, service_hold
from echo_api.database import session_factory
from echo_api.models import AuditLog, Client, PlatformAuditLog, Site
from echo_api.notify import sender

RESOURCE = "sc-domain:shop.ru"


def msk(day, hour=10, month=12, year=2026, minute=5):
    return datetime(year, month, day, hour, minute, tzinfo=google_check.MSK).astimezone(UTC)


WED = msk(30)  # среда, первый рабочий день после выката


class Box:
    def __init__(self, ok=True):
        self.sent, self.ok = [], ok

    def __call__(self, message):
        self.sent.append(message)
        if isinstance(self.ok, Exception):
            raise self.ok
        return self.ok


def go(box, at=WED, chat=True):
    return google_check.run(session_factory(), notify=box, now=at, ready=lambda: chat)


def client(db, host="shop.ru", resource=RESOURCE, **fields):
    cid = uuid.uuid4()
    db.add(Client(id=cid, slug="p-%s" % cid.hex[:8], name="Секретная Компания", **fields))
    db.flush()
    db.add(Site(client_id=cid, url="https://www.%s/katalog" % host, gsc_site_url=resource))
    db.commit()
    return cid


def asked(db, action=google_check.ASKED):
    db.expire_all()
    return db.scalars(select(PlatformAuditLog.object_id).where(PlatformAuditLog.action == action)
                      .order_by(PlatformAuditLog.id)).all()


def marked(db, cid, at, result=google_check.CLEAN, note=""):
    google_check.mark(db, cid, None, result, note, at)
    db.commit()


# ---- просьба команде ----

def test_asks_once_and_again_next_month(db):
    first, second = client(db), client(db, "mebel.ru")
    # чужие записи журнала платформы о том же клиенте просьбой и неудачной отправкой не считаются
    db.add(PlatformAuditLog(actor_role="admin", action="client.pause", object_id=str(first), detail={},
                            created_at=WED - timedelta(hours=1)))
    db.commit()
    box = Box()
    assert go(box) == Counter(sent=2)
    said = box.sent[0]
    link = "%s/admin/clients/%s/google" % (ORIGIN, first)
    assert said.startswith("Проверить санкции Google\n- shop.ru. Прошлая проверка: еще не было.\nОткрыть: " + link)
    assert "mebel.ru" in said and "/admin/clients/%s/google" % second in said
    assert "<table" in said.rich and 'href="%s"' % link in said.rich and "<td>еще не было</td>" in said.rich
    for shown in (said, said.rich):  # имени клиента, страниц и данных Google в Telegram нет
        assert "Секретная" not in shown and "katalog" not in shown
        assert "sc-domain" not in shown and "search.google.com" not in shown
    assert asked(db) == [str(first), str(second)]  # перезапуск службы просьбу не повторяет
    assert go(box, WED + timedelta(minutes=5)) == Counter() and len(box.sent) == 1
    # просили 30 декабря: январь пропускаем, дальше в первый рабочий день месяца
    assert go(box, msk(11, month=1, year=2027)) == Counter() and len(box.sent) == 1
    assert go(box, msk(29, month=1, year=2027)) == Counter() and len(box.sent) == 1
    assert go(box, msk(1, month=2, year=2027)) == Counter(sent=2) and len(box.sent) == 2
    assert go(box, msk(1, month=3, year=2027)) == Counter(sent=2) and len(box.sent) == 3


def test_marks_on_different_days_still_make_one_message(db):
    """Отметки 17-21 января: в начале февраля одно сообщение, а не по одному в день; остальные ждут марта."""
    ids = [client(db, "site-%d.ru" % n) for n in range(5)]
    for n, cid in enumerate(ids):
        marked(db, cid, msk(17 + n, month=1, year=2027))
    box = Box()
    assert go(box, msk(1, month=2, year=2027)) == Counter(sent=1) and asked(db) == [str(ids[0])]
    for day in (2, 3, 4, 5, 26):
        assert go(box, msk(day, month=2, year=2027)) == Counter()
    assert go(box, msk(1, month=3, year=2027)) == Counter(sent=5) and len(box.sent) == 2


def moved(db, cid, at, action="site.moved"):
    db.add(AuditLog(client_id=cid, actor_role="client", action=action, object_id="1", detail={}, created_at=at))
    db.commit()


def test_new_site_is_checked_anew(db):
    """Проверен был прежний сайт: о новом просим снова, старая отметка к нему не относится."""
    was_marked, was_asked, neighbour = client(db), client(db, "mebel.ru"), client(db, "sosed.ru")
    waits = client(db, "zhdet.ru")
    marked(db, was_marked, msk(29))
    marked(db, neighbour, msk(29))
    assert go(Box(), msk(29, hour=12)) == Counter(sent=2) and asked(db) == [str(was_asked), str(waits)]
    for cid in (was_marked, was_asked):
        moved(db, cid, msk(29, hour=15))
    for cid in (neighbour, waits):  # другие дела клиента проверку не отменяют
        moved(db, cid, msk(29, hour=15), "publishing_paused")
    with session_factory()() as s:
        assert set(google_check.marks(s, [was_marked, neighbour])) == {neighbour}
        assert google_check.view(s, was_marked)["last"] is None
    box = Box()
    assert go(box) == Counter(sent=2)
    assert "- shop.ru. Прошлая проверка: еще не было." in box.sent[0]
    assert "sosed.ru" not in box.sent[0] and "zhdet.ru" not in box.sent[0]
    assert go(box, WED + timedelta(minutes=5)) == Counter()
    marked(db, was_marked, WED + timedelta(hours=1))
    with session_factory()() as s:
        assert google_check.view(s, was_marked)["last"]["result"] == "clean"


def test_month_begins_in_moscow(db):
    """31 января 23:30 по Москве еще январь, 1 февраля 00:30 уже февраль, хотя в UTC январь."""
    cid = client(db)
    marked(db, cid, msk(5, month=1, year=2027))
    with session_factory()() as s:
        assert google_check.due(s, msk(31, hour=23, month=1, year=2027, minute=30)) == []
        assert [r.client_id for r in google_check.due(s, msk(1, hour=0, month=2, year=2027, minute=30))] == [cid]


@pytest.mark.parametrize("at, counts", [
    (msk(30, hour=9, minute=59), Counter()), (msk(30, hour=20, minute=0), Counter()),
    (msk(27), Counter(skipped_rest=1)), (msk(4, month=1, year=2027), Counter(skipped_rest=1)),
])
def test_only_on_working_days_and_hours(db, at, counts):
    client(db)
    box = Box()
    assert go(box, at) == counts and box.sent == [] and asked(db) == []


def test_nobody_to_ask_is_silent(db):
    client(db, resource=None)  # сайт в Search Console не выбран: смотреть нечего
    held = client(db, "stop.ru")
    db.execute(update(Client).where(Client.id == held).values(status="suspended"))
    client(db, "test.ru", test=True)
    client(db, "hidden.ru", hidden=True)
    moved = client(db, "moved.ru")
    db.add(PlatformAuditLog(actor_role="system", action=domain_moves.PREPARE, object_id=str(moved), detail={}))
    db.commit()
    with session_factory()() as s:
        assert service_hold.is_held(s, held)
    box = Box()
    assert go(box) == Counter() and box.sent == [] and asked(db) == []
    # обслуживание вернули: просим
    db.execute(update(Client).where(Client.id == held).values(status="active"))
    db.commit()
    assert go(box) == Counter(sent=1) and asked(db) == [str(held)]


def test_marked_client_is_not_asked_and_its_answer_is_shown_later(db):
    clean, found, new = client(db), client(db, "mebel.ru"), client(db, "novy.ru")
    marked(db, clean, msk(29))
    marked(db, found, msk(20), google_check.FOUND, "Скрытый текст на страницах")
    box = Box()
    assert go(box) == Counter(sent=1) and asked(db) == [str(new)]
    assert go(box, msk(1, month=2, year=2027)) == Counter(sent=3)
    said = box.sent[1]
    assert "- shop.ru. Прошлая проверка: 29.12.2026, пусто." in said
    assert "- mebel.ru. Прошлая проверка: 20.12.2026, есть запись." in said
    assert "Скрытый" not in said and "Скрытый" not in said.rich


def test_failed_send_retries_after_six_hours(db):
    cid = client(db)
    for broken in (Box(ok=False), Box(ok=RuntimeError("сеть"))):
        db.execute(delete(PlatformAuditLog))
        db.commit()
        assert go(broken) == Counter(send_failed=1) and asked(db) == []
        assert asked(db, google_check.FAILED) == [""]
        assert go(broken, WED + timedelta(hours=5, minutes=50)) == Counter() and len(broken.sent) == 1
        box = Box()
        assert go(box, WED + timedelta(hours=6, minutes=5)) == Counter(sent=1) and asked(db) == [str(cid)]


def test_no_chat_leaves_no_trace(db):
    cid = client(db)
    box = Box()
    assert go(box, chat=False) == Counter(no_chat=1) and box.sent == []
    assert asked(db) == [] and asked(db, google_check.FAILED) == []
    assert go(box) == Counter(sent=1) and asked(db) == [str(cid)]


def test_long_list_goes_in_parts_and_only_delivered_part_is_marked(db, monkeypatch):
    ids = [str(client(db, "site-%d.ru" % n)) for n in range(5)]
    one = len(google_check.message([google_check.Row(uuid.UUID(ids[0]), "site-0.ru", "еще не было")]))
    monkeypatch.setattr(alerts, "MAX_TEXT", one * 2)
    box = Box()

    def second_fails(message):
        return box(message) and len(box.sent) != 2

    counts = google_check.run(session_factory(), notify=second_fails, now=WED, ready=lambda: True)
    first = [i for i in ids if i in box.sent[0]]
    assert counts["sent"] == len(first) and 0 < len(first) < 5 and counts["send_failed"] > 0
    assert sorted(asked(db)) == sorted(first) and len(box.sent) == 2
    rest = Box()
    go(rest, WED + timedelta(hours=7))
    assert sorted(asked(db)) == sorted(ids)
    assert all(i not in message for message in rest.sent for i in first)


def test_no_https_cabinet_means_no_links(db, monkeypatch):
    client(db)
    monkeypatch.setattr(alert_sites, "client_link", lambda *a: None)
    box = Box()
    assert go(box) == Counter(sent=1)
    assert box.sent[0] == "Проверить санкции Google\n- shop.ru. Прошлая проверка: еще не было."
    assert "Открыть" not in box.sent[0].rich


def test_two_passes_at_once_send_one_message(db):
    client(db)
    with google_check.run_lock(session_factory(), google_check.LOCK_KEY) as got:
        assert got
        box = Box()
        assert go(box) == Counter(busy=1) and box.sent == []


def test_job_is_in_the_notify_pass(db):
    work = next(w for w in sender.WORKS if w.job == "google_check")
    assert work.call == "echo_api.google_check:run" and work.later
    assert not +google_check.run(session_factory()) - Counter(skipped_rest=1)  # без времени и чата, как зовет служба


# ---- отметка сотрудника ----

def path(cid):
    return "/api/admin/clients/%s/google-check" % cid


@pytest.fixture
def pair(web, db, gw, monkeypatch):
    admin, petr, cid = two(web, gw, monkeypatch)
    marked(db, client(db, "neighbour.ru", "sc-domain:neighbour.ru"), WED, google_check.FOUND, "Чужая запись")
    db.add(Site(client_id=uuid.UUID(cid), url="https://shop.ru", gsc_site_url="https://shop.ru/a b/"))
    db.commit()
    return admin, petr, cid


def test_card_gives_links_and_keeps_the_last_mark(pair, db):
    admin, petr, cid = pair
    r = admin.get(path(cid))
    report = "https://search.google.com/search-console/%s?resource_id=https%%3A%%2F%%2Fshop.ru%%2Fa%%20b%%2F"
    assert r.status_code == 200 and r.json() == {"last": None, "links": {
        "actions": report % "manual-actions", "security": report % "security-issues"}}
    r = admin.post(path(cid), json={"result": "clean"}, headers=H)
    assert r.status_code == 200, r.text
    assert r.json()["paused_now"] is False and petr.get("/api/publishing").json()["paused"] is None
    last = r.json()["last"]
    assert (last["result"], last["note"]) == ("clean", "") and datetime.fromisoformat(last["at"]).tzinfo
    assert admin.get(path(cid)).json()["last"] == last
    db.execute(update(Site).where(Site.client_id == uuid.UUID(cid)).values(gsc_site_url=None))
    db.commit()
    assert admin.get(path(cid)).json() == {"links": None, "last": last}


def test_found_record_pauses_publishing(pair, db):
    admin, petr, cid = pair
    note = "Скрытый   текст на 3 страницах"
    r = admin.post(path(cid), json={"result": "found", "note": note}, headers=H)
    assert r.status_code == 200 and r.json()["paused_now"] is True
    assert r.json()["last"]["note"] == "Скрытый текст на 3 страницах"
    paused = petr.get("/api/publishing").json()["paused"]
    assert (paused["by"], paused["reason"]) == ("admin", "Запись Google о сайте: Скрытый текст на 3 страницах")
    assert petr.post("/api/publishing/resume", headers=H).json() == {"error": "paused_by_admin"}
    # «пусто» паузу не снимает: ее снимает человек кнопкой
    assert admin.post(path(cid), json={"result": "clean"}, headers=H).json()["paused_now"] is False
    assert petr.get("/api/publishing").json()["paused"] == paused
    # на паузе со своей причиной: отметка записана, причина прежняя
    r = admin.post(path(cid), json={"result": "found", "note": "Взлом"}, headers=H).json()
    assert r["paused_now"] is False and r["last"]["note"] == "Взлом"
    assert petr.get("/api/publishing").json()["paused"] == paused
    db.expire_all()
    own = db.execute(select(AuditLog.action, AuditLog.detail, AuditLog.actor_role).where(
        AuditLog.client_id == uuid.UUID(cid), AuditLog.action != "support.view").order_by(AuditLog.id)).all()
    assert [a for a, _, _ in own] == ["publishing_paused", "google_checked", "google_checked", "google_checked"]
    assert own[1][1] == {"result": "found", "note": "Скрытый текст на 3 страницах"} and own[2][1] == {"result": "clean"}
    assert {role for _, _, role in own} == {"admin"}
    plat = db.execute(select(PlatformAuditLog.action, PlatformAuditLog.detail).where(
        PlatformAuditLog.object_id == cid, PlatformAuditLog.action.like("client.%"))
        .order_by(PlatformAuditLog.id)).all()
    assert [(a, d.get("result")) for a, d in plat] == [
        ("client.google_check", "found"), ("client.pause", None), ("client.google_check", "clean"),
        ("client.google_check", "found")]
    assert "Скрытый" not in str(plat) and "Взлом" not in str(plat)


def test_record_takes_over_the_pause_of_the_client(pair):
    """Свою паузу клиент снял бы сам, и статьи пошли бы на сайт с санкцией."""
    admin, petr, cid = pair
    assert petr.post("/api/publishing/pause", json={"reason": "Отпуск"}, headers=H).status_code == 200
    # «пусто» паузу клиента не трогает
    admin.post(path(cid), json={"result": "clean"}, headers=H)
    assert petr.get("/api/publishing").json()["paused"]["by"] == "client"
    assert admin.post(path(cid), json={"result": "found", "note": "Спам"}, headers=H).json()["paused_now"] is True
    paused = petr.get("/api/publishing").json()["paused"]
    assert (paused["by"], paused["reason"]) == (
        "admin", "Запись Google о сайте: Спам (до этого паузу поставил клиент)")
    assert petr.post("/api/publishing/resume", headers=H).json() == {"error": "paused_by_admin"}
    assert len(google_check.PAUSE + google_check.CLIENT_PAUSED) + google_check.MAX_NOTE <= 500


def test_longest_note_fits_the_pause_reason(pair):
    admin, petr, cid = pair
    note = "я" * google_check.MAX_NOTE
    assert admin.post(path(cid), json={"result": "found", "note": note}, headers=H).status_code == 200
    assert petr.get("/api/publishing").json()["paused"]["reason"] == google_check.PAUSE % note


@pytest.mark.parametrize("body, code", [
    ({"result": "found"}, "reason_required"), ({"result": "found", "note": "  "}, "reason_required"),
    ({"result": "found", "note": "я" * 401}, "reason_too_long"),
    ({"result": "found", "note": "a\0b"}, "invalid_reason"), ({"result": "found", "note": "\ud800"}, "invalid_reason"),
    ({"result": "clean", "note": "текст"}, "note_not_expected"),
    ({"result": "maybe"}, None), ({"result": "clean", "extra": 1}, None), ({}, None),
])
def test_wrong_mark_changes_nothing(pair, db, body, code):
    admin, petr, cid = pair
    r = admin.post(path(cid), content=json.dumps(body).encode(), headers={"Content-Type": "application/json", **H})
    assert (r.status_code, r.json().get("error")) == ((400, code) if code else (422, r.json().get("error")))
    assert petr.get("/api/publishing").json()["paused"] is None and admin.get(path(cid)).json()["last"] is None


def test_client_and_stranger_do_not_reach_it(pair, web):
    admin, petr, cid = pair
    assert petr.get(path(cid)).status_code == 403
    assert petr.post(path(cid), json={"result": "clean"}, headers=H).status_code == 403
    assert admin.get(path(uuid.uuid4())).status_code == 404
    assert admin.post(path(uuid.uuid4()), json={"result": "found", "note": "есть"}, headers=H).status_code == 404


def test_mark_goes_away_with_the_client(pair, db):
    admin, _, cid = pair
    admin.post(path(cid), json={"result": "found", "note": "Скрытый текст"}, headers=H)
    db.execute(text("DELETE FROM audit_log WHERE client_id = :c"), {"c": cid})  # так стирает заявка на удаление
    db.commit()
    assert admin.get(path(cid)).json()["last"] is None
