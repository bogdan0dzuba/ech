"""Недельный отчет сайта из списка «Мои сайты» (Issue #1316): текст, PDF, отправка в чат этого сайта, чужие сайты."""
import uuid
from datetime import timedelta

import pytest
from helpers import ORIGIN, sign_in
from notify_support import configure_bot, make_chat
from sqlalchemy import select
from test_notify_report import AFTER, H10, KIND, rows, run, tgw  # noqa: F401
from test_person_locks import meet
from test_weekly_report import W0, W_1, build, cid, clock, full  # noqa: F401
from test_weekly_report_api import connect_google

from echo_api import projects_routes, site_report
from echo_api.models import AppUser, AuditLog, Client, Membership, NotifyChat, WeeklyReportPart

H = {"Origin": ORIGIN}


def url(client_id, tail=""):
    return "/api/projects/%s/weekly-report%s" % (client_id, tail)


@pytest.fixture
def mine(web, db, full, monkeypatch):  # noqa: F811
    """Сотрудник владеет сайтом с собранной неделей; вкладка открыта на другом его сайте."""
    monkeypatch.setattr(projects_routes, "now", lambda: H10)
    sign_in(web)
    own = web.get("/api/projects").json()["current"]
    user = db.scalar(select(Membership.user_id).where(Membership.client_id == uuid.UUID(own)))
    db.add(Membership(user_id=user, client_id=full, role="owner"))
    db.commit()
    assert build(full) == "built"
    web.headers["X-Echo-Project"] = own
    return full, user


def chat_of(db, client_id, tg=1001, **kw):
    return make_chat(db, db.get(Client, client_id), tg, **kw)


def send(web, client_id, chat_id, week=W0):
    return web.post(url(client_id, "/telegram"), json={"chat_id": str(chat_id), "week_start": week.isoformat()},
                    headers=H)


def test_report_is_read_without_opening_the_site(web, db, mine):
    client_id, _ = mine
    connect_google(db, client_id)
    chat_of(db, client_id, title="Кухни", chat_type="group")
    r = web.get(url(client_id))
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    body = r.json()
    assert (body["week_start"], body["week_end"]) == ("2026-12-21", "2026-12-27")
    assert body["waiting"] is None and body["bot"] is False
    text = "\n".join(body["lines"])
    assert "Визиты без роботов (Метрика): 350" in text and "/stop" not in text
    assert "http" not in text  # ссылка нужна в чате, на экране и в PDF ее нет
    chat = body["chats"][0]
    assert (chat["title"], chat["weekly"], chat["state"], chat["sent"]) == ("Кухни", False, "active", None)
    assert web.get("/api/me").json()["client"]["id"] == web.headers["X-Echo-Project"] != str(client_id)
    pdf = web.get(url(client_id, ".pdf?week=2026-12-21"))
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    assert pdf.headers["content-disposition"] == 'attachment; filename="echo-ai-2026-12-21.pdf"'


def test_pdf_keeps_google_out(monkeypatch):
    """1323-С4: строка Google из текста Telegram в файл не попадает, вместо нее сказано, что этих данных нет."""
    shown, real = [], site_report.Paragraph
    monkeypatch.setattr(site_report, "Paragraph", lambda text, style: shown.append(text) or real(text, style))
    text = "Echo AI: отчет за неделю\nСайт: example.ru\nВизиты без роботов (Метрика): 5\nGoogle: в кабинете"
    text += "\n%s: https://app.echo-ai.tech/x" % site_report.notify_report.OPEN
    assert site_report.pdf(text, W0).startswith(b"%PDF")
    assert [x for x in shown if "Google" in x] == ["Данные Google в этот файл не входят."] and "5" in shown
    assert not [x for x in shown if "http" in x]


def test_no_numbers_no_report(web, db, mine, cid):  # noqa: F811
    client_id, _ = mine
    for part in db.scalars(select(WeeklyReportPart)):
        db.delete(part)
    chat = chat_of(db, client_id)
    db.commit()
    body = web.get(url(client_id)).json()
    assert body["week_start"] is None and body["lines"] == [] and body["waiting"]
    assert (body["expected"] is not None) == (body["waiting"] == "waiting")
    assert web.get(url(client_id, ".pdf?week=2026-12-21")).status_code == 404
    assert send(web, client_id, chat.id).status_code == 409  # бота нет: сказать об этом важнее


def test_old_week_is_not_offered_as_the_latest(web, db, mine, monkeypatch):
    client_id, _ = mine
    build(client_id, W_1)
    later = W0 + timedelta(days=16)
    monkeypatch.setattr(site_report.weekly_report, "_today", lambda: later)  # собрана прошлая неделя, эта еще нет
    assert site_report.latest(db, client_id)[0] == W0
    monkeypatch.setattr(site_report.weekly_report, "_today", lambda: later + timedelta(days=7))
    assert site_report.latest(db, client_id) is None


def test_send_goes_once_to_this_chat_and_turns_weekly_on(web, db, mine, tgw):  # noqa: F811
    client_id, user = mine
    configure_bot(db, tgw)
    chat, other = chat_of(db, client_id, 1001, kinds=("published",), consent=False), chat_of(db, client_id, 1002)
    r = send(web, client_id, chat.id)
    assert r.status_code == 202 and r.json()["now"] is True
    db.expire_all()
    assert db.get(NotifyChat, chat.id).kinds == ["published", KIND] and db.get(NotifyChat, chat.id).consent_by == user
    assert KIND not in db.get(NotifyChat, other.id).kinds
    log = db.scalar(select(AuditLog).where(AuditLog.action == "notify.report_send"))
    assert log.detail == {"week": W0.isoformat(), "enabled": True} and log.actor_user_id == user
    assert send(web, client_id, chat.id).json()["error"] == "already_queued"
    states = {c["id"]: c["sent"] for c in web.get(url(client_id)).json()["chats"]}
    assert states == {str(chat.id): "pending", str(other.id): None}
    run(tgw)
    sent = [r for r in rows(db) if r.status == "sent"]
    assert [r.chat_id for r in sent] == [chat.id] and "Визиты без роботов" in sent[0].text
    page = "/analytics/weeks/2026-12-21?project=%s" % client_id  # сайт строки списка, а не открытый во вкладке
    assert page in sent[0].text and page in sent[0].rich
    again = send(web, client_id, chat.id)
    assert (again.status_code, again.json()["error"]) == (409, "already_sent")
    assert len(rows(db)) == 1


def test_second_press_while_the_report_is_leaving(web, db, mine, tgw):  # noqa: F811
    """Отправитель записывает исход, а человек нажал «Отправить» еще раз: кнопка держит чат и ждет строку отчета."""
    client_id, _ = mine
    configure_bot(db, tgw)
    chat = chat_of(db, client_id, 1001)
    chat_id = chat.id
    assert send(web, client_id, chat_id).status_code == 202
    _, again = meet(db, lambda: run(tgw), r"^UPDATE notify_chat SET last_sent_at",
                    lambda: send(web, client_id, chat_id))
    db.expire_all()
    assert (again.status_code, again.json()) == (409, {"error": "already_sent"})
    assert [r.status for r in rows(db)] == ["sent"]


def test_new_week_is_shown_before_it_is_sent(web, db, mine, tgw):  # noqa: F811
    """Человек смотрел прошлую неделю, а собралась новая: ни отправить, ни скачать непросмотренную нельзя."""
    client_id, _ = mine
    configure_bot(db, tgw)
    chat = chat_of(db, client_id)
    r = send(web, client_id, chat.id, W_1)
    assert (r.status_code, r.json()["error"]) == (409, "report_changed") and rows(db) == []
    r = web.get(url(client_id, ".pdf?week=" + W_1.isoformat()))
    assert (r.status_code, r.json()["error"]) == (409, "report_changed")


def test_other_week_does_not_block_this_one(web, db, mine, tgw):  # noqa: F811
    client_id, _ = mine
    configure_bot(db, tgw)
    chat = chat_of(db, client_id)
    assert send(web, client_id, chat.id).status_code == 202
    row = rows(db)[0]
    row.week_start, row.status = W_1, "sent"  # ушла прошлая неделя
    db.commit()
    assert web.get(url(client_id)).json()["chats"][0]["sent"] is None
    assert send(web, client_id, chat.id).status_code == 202
    assert sorted((r.week_start, r.status) for r in rows(db)) == [(W_1, "sent"), (W0, "pending")]


def test_two_own_sites_do_not_mix(web, db, mine, tgw):  # noqa: F811
    """У одного человека два сайта: отчет и чаты только того, чья строка открыта."""
    client_id, _ = mine
    configure_bot(db, tgw)
    own = uuid.UUID(web.headers["X-Echo-Project"])
    chat_of(db, client_id, 1001, title="Кухни", chat_type="group")
    chat_of(db, own, 1002, title="Окна", chat_type="group")
    ours, other = web.get(url(client_id)).json(), web.get(url(own)).json()
    assert [c["title"] for c in ours["chats"]] == ["Кухни"] and ours["week_start"] == W0.isoformat()
    assert [c["title"] for c in other["chats"]] == ["Окна"]
    assert other["week_start"] is None and other["lines"] == []


def test_listed_chats(web, db, mine):
    client_id, user = mine
    chat_of(db, client_id, 1001, status="unlinked")
    chat_of(db, client_id, 1002, paused=True)
    assert [c["state"] for c in web.get(url(client_id)).json()["chats"]] == ["paused"]


def test_earlier_consent_is_kept(web, db, mine, tgw):  # noqa: F811
    client_id, user = mine
    configure_bot(db, tgw)
    chat = chat_of(db, client_id)
    first = db.scalar(select(Membership.user_id).where(Membership.client_id == client_id,
                                                       Membership.user_id != user).limit(1))
    before = chat.consent_at
    chat.consent_by = first
    db.commit()
    assert before is not None and send(web, client_id, chat.id).status_code == 202
    db.expire_all()
    assert (db.get(NotifyChat, chat.id).consent_by, db.get(NotifyChat, chat.id).consent_at) == (first, before)


@pytest.mark.parametrize(("status", "again"), [
    ("cancelled", None), ("failed", None), ("skipped", None), ("unknown", "already_sent"), ("sent", "already_sent"),
    ("sending", "already_queued"),
])
def test_what_can_be_sent_again(web, db, mine, tgw, status, again):  # noqa: F811
    client_id, _ = mine
    configure_bot(db, tgw)
    chat = chat_of(db, client_id, kinds=(KIND,))
    send(web, client_id, chat.id)
    rows(db)[0].status = status
    db.commit()
    assert web.get(url(client_id)).json()["chats"][0]["sent"] == status
    r = send(web, client_id, chat.id)
    assert (r.status_code, r.json().get("error")) == ((409, again) if again else (202, None))


def test_cancelled_report_can_be_sent_again(web, db, mine, tgw):  # noqa: F811
    client_id, _ = mine
    configure_bot(db, tgw)
    chat = chat_of(db, client_id, kinds=(KIND,))
    assert send(web, client_id, chat.id).status_code == 202
    row = rows(db)[0]
    row.status, row.error, row.attempts = "cancelled", "paused", 3
    db.commit()
    assert web.get(url(client_id)).json()["chats"][0]["sent"] == "cancelled"
    assert send(web, client_id, chat.id).status_code == 202
    row = rows(db)[0]
    assert (row.status, row.error, row.attempts, len(rows(db))) == ("pending", None, 0, 1)


def test_at_night_it_waits_for_the_morning(web, db, mine, tgw, monkeypatch):  # noqa: F811
    client_id, _ = mine
    configure_bot(db, tgw)
    chat = chat_of(db, client_id)
    monkeypatch.setattr(projects_routes, "now", lambda: AFTER)
    r = send(web, client_id, chat.id).json()
    assert r["now"] is False and rows(db)[0].not_before == H10 + timedelta(days=1)
    assert rows(db)[0].expires_at == H10 + timedelta(days=3)
    run(tgw, at=AFTER)
    assert rows(db)[0].status == "pending"


@pytest.mark.parametrize(("change", "code"), [
    ({"status": "blocked"}, "chat_stopped"), ({"status": "stopped"}, "chat_stopped"), ({"paused": True}, "chat_paused"),
    ({"status": "unlinked"}, "not_found"),
])
def test_silent_chat_is_not_written_to(web, db, mine, tgw, change, code):  # noqa: F811
    client_id, _ = mine
    configure_bot(db, tgw)
    chat = chat_of(db, client_id, kinds=(), **change)
    r = send(web, client_id, chat.id)
    assert r.json()["error"] == code and rows(db) == []
    db.expire_all()
    assert db.get(NotifyChat, chat.id).kinds == []


def test_held_client_gets_nothing(web, db, mine, tgw):  # noqa: F811
    client_id, _ = mine
    configure_bot(db, tgw)
    chat = chat_of(db, client_id)
    db.get(Client, client_id).status = "closed"
    db.commit()
    assert send(web, client_id, chat.id).json()["error"] == "service_hold" and rows(db) == []


def test_foreign_site_and_foreign_chat(web, db, mine, tgw):  # noqa: F811
    client_id, user = mine
    configure_bot(db, tgw)
    own = uuid.UUID(web.headers["X-Echo-Project"])
    alien = chat_of(db, own, 1003)
    assert send(web, client_id, alien.id).json()["error"] == "not_found"  # чат другого своего сайта
    chat = chat_of(db, client_id)
    member = db.scalar(select(Membership).where(Membership.client_id == client_id, Membership.user_id == user))
    member.role = "member"
    db.commit()
    assert web.get(url(client_id)).json()["chats"] == [] and web.get(url(client_id)).json()["lines"]
    assert send(web, client_id, chat.id).json()["error"] == "owner_only"
    db.delete(member)
    db.commit()
    missing = web.get(url(uuid.uuid4()))
    for r in (web.get(url(client_id)), web.get(url(client_id, ".pdf?week=2026-12-21")), send(web, client_id, chat.id)):
        assert (r.status_code, r.json()) == (404, missing.json())
    db.get(AppUser, user).platform_role = "super_admin"  # чужой сайт не открывает и роль в управлении
    db.commit()
    assert web.get(url(client_id)).status_code == 404
    assert rows(db) == []
