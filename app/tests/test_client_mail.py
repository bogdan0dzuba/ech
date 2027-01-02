"""Письмо клиенту без Telegram о том, что нужно действие (echo_api.client_mail, Issue #626). SMTP не вызывается."""
from collections import Counter
from datetime import UTC, date, datetime, timedelta

import pytest
from notify_support import HEADERS, client_of, make_article, make_chat, make_client, restore_hold, web_user
from sqlalchemy import select

from echo_api import client_mail, client_stall, mail
from echo_api.database import session_factory
from echo_api.models import (
    AppUser,
    AuditLog,
    Client,
    Connection,
    Membership,
    MonthlyReportPart,
    NotifyChat,
    NotifyReportMessage,
    WeeklyReportPart,
)
from echo_api.notify import sender

DAY = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)  # 12:00 по Москве
ORIGIN = "https://app.echo-ai.tech/"


class Box:
    def __init__(self, fail=None):
        self.sent, self.fail = [], fail

    def __call__(self, to, subject, text, html=None, unsubscribe=None):
        if self.fail:
            raise self.fail
        self.sent.append((to, subject, text))
        self.parts = (html, unsubscribe)


def go(box, at=DAY):
    return client_mail.run(session_factory(), send=box, now=at, app_origin=ORIGIN)


def subscribe(db, user, client, email="owner@example.ru"):
    user.email = email
    member = db.get(Membership, (user.id, client.id))
    member.mail_notify, member.mail_notify_at = True, DAY - timedelta(days=1)
    db.commit()
    return member


def world(db, on=True, name="Кухни на заказ", owner="ivan", email="owner@example.ru"):
    client, user = make_client(db, name=name, owner=owner)
    if on:
        subscribe(db, user, client, email)
    return client, user


def test_article_awaiting_approval_without_telegram_gives_letter(db):
    client, _ = world(db)
    make_article(db, client, "Как выбрать кухню")
    box = Box()
    assert go(box)["sent"] == 1
    to, subject, body = box.sent[0]
    assert to == "owner@example.ru" and subject == "Echo AI: нужно ваше действие"
    assert "Статья ждет согласования: «Как выбрать кухню»" in body and "Проект «Кухни на заказ»" in body
    assert ORIGIN in body and "Уведомления" in body


def test_no_letter_without_own_choice(db):
    client, user = world(db, on=False)
    user.email = "owner@example.ru"
    db.commit()
    make_article(db, client)
    box = Box()
    go(box)
    assert box.sent == []


def test_telegram_chat_covers_only_its_kinds(db):
    client, _ = world(db)
    make_article(db, client, "Статья про мойки")
    db.add(Connection(client_id=client.id, provider="yandex", provider_uid="1", status="needs_action"))
    db.commit()
    make_chat(db, client, kinds=("awaiting",))
    box = Box()
    go(box)
    body = box.sent[0][2]
    assert "мойки" not in body and "Подключение Яндекса требует действия" in body
    other, _ = world(db, name="Второй", owner="petr", email="petr@example.ru")
    make_article(db, other)
    make_chat(db, other, 1002, kinds=("awaiting", "connections"))
    box = Box()
    go(box)
    assert box.sent == []


def test_private_chat_of_disabled_person_does_not_count(db):
    """Сводка в чат, привязанный по коду отключенного сотрудника, не идет: клиент узнает о деле письмом."""
    client, _ = world(db)
    make_article(db, client)
    chat = make_chat(db, client, kinds=("awaiting",))
    _, person = make_client(db, name="Другой", owner="petr")
    chat.linked_by, person.disabled_at = person.id, DAY
    db.commit()
    box = Box()
    go(box)
    assert len(box.sent) == 1


def test_paused_or_unconsented_chat_does_not_count(db):
    client, _ = world(db)
    make_article(db, client)
    make_chat(db, client, 1001, kinds=("awaiting",), paused=True)
    make_chat(db, client, 1002, kinds=("awaiting",), consent=False)
    box = Box()
    go(box)
    assert len(box.sent) == 1


def test_one_letter_per_item_and_not_more_than_daily(db):
    client, _ = world(db)
    make_article(db, client, "Первая")
    box = Box()
    go(box)
    go(box, DAY + timedelta(minutes=5))
    go(box, DAY + timedelta(days=3))  # статья все еще ждет: второго письма о ней нет
    assert len(box.sent) == 1
    make_article(db, client, "Вторая")
    go(box, DAY + timedelta(days=3, minutes=5))
    make_article(db, client, "Третья")
    go(box, DAY + timedelta(days=3, hours=3))  # раньше 20 часов после прошлого письма
    assert len(box.sent) == 2
    go(box, DAY + timedelta(days=4))
    assert len(box.sent) == 3 and "Первая" in box.sent[2][2] and "Третья" in box.sent[2][2]


def test_closed_item_is_forgotten_and_counts_again(db):
    client, _ = world(db)
    connection = Connection(client_id=client.id, provider="google", provider_uid="1", status="needs_action")
    db.add(connection)
    db.commit()
    box = Box()
    go(box)
    connection.status = "active"
    db.commit()
    go(box, DAY + timedelta(days=1))
    connection.status = "needs_action"
    db.commit()
    go(box, DAY + timedelta(days=2))
    assert len(box.sent) == 2


def test_only_moscow_day_hours(db):
    client, _ = world(db)
    make_article(db, client)
    box = Box()
    go(box, datetime(2026, 12, 10, 6, 59, tzinfo=UTC))
    go(box, datetime(2026, 12, 10, 17, 0, tzinfo=UTC))
    assert box.sent == []
    go(box, datetime(2026, 12, 10, 7, 0, tzinfo=UTC))
    assert len(box.sent) == 1


def test_disabled_user_member_role_and_held_client_get_nothing(db):
    client, user = world(db)
    make_article(db, client)
    box = Box()
    user.disabled_at = DAY
    db.commit()
    go(box)
    user.disabled_at = None
    db.get(Membership, (user.id, client.id)).role = "member"
    db.commit()
    go(box)
    db.get(Membership, (user.id, client.id)).role = "owner"
    for status in ("suspended", "closed"):  # любая ступень остановки: приостановленного не просим действовать
        db.get(Client, client.id).status = status
        db.commit()
        go(box)
    assert box.sent == []


def test_rejected_is_retried_later_and_unknown_is_not_repeated(db):
    client, _ = world(db)
    make_article(db, client)
    assert go(Box(mail.MailRejected("x")))["rejected"] == 1
    box = Box()
    go(box, DAY + timedelta(minutes=5))
    assert box.sent == []
    go(box, DAY + timedelta(days=1))
    assert len(box.sent) == 1
    make_article(db, client, "Еще одна")
    assert go(Box(mail.MailError("x")), DAY + timedelta(days=2))["unknown"] == 1
    box = Box()
    go(box, DAY + timedelta(days=3))
    assert box.sent == []


def test_letter_has_only_own_project(db):
    mine, _ = world(db)
    other, _ = world(db, on=False, name="Чужой", owner="petr")
    make_article(db, mine, "Моя статья")
    make_article(db, other, "Чужая статья")
    box = Box()
    go(box)
    assert len(box.sent) == 1 and "Чужая" not in box.sent[0][2]


def test_other_project_connection_and_chat_do_not_leak(db):
    mine, _ = world(db)
    other, _ = world(db, on=False, name="Чужой", owner="petr")
    make_article(db, mine, "Моя статья")
    db.add(Connection(client_id=other.id, provider="google", provider_uid="1", status="needs_action"))
    db.commit()
    make_chat(db, other, 1003, kinds=("awaiting", "connections"))  # чужой чат не глушит мои письма
    box = Box()
    go(box)
    assert len(box.sent) == 1 and "Моя статья" in box.sent[0][2] and "Google" not in box.sent[0][2]


def test_stopped_chat_does_not_count(db):
    client, _ = world(db)
    make_article(db, client)
    make_chat(db, client, 1001, kinds=("awaiting",)).status = "stopped"
    db.commit()
    box = Box()
    go(box)
    assert len(box.sent) == 1


@pytest.mark.parametrize("error", [mail.MailUnreachable("x"), mail.MailBlocked("x"), mail.MailDisabled("x")])
def test_postbox_down_stops_pass_and_is_retried_next_time(db, error):
    for n, owner in enumerate(("ivan", "petr", "olga")):
        client, _ = world(db, name="Проект %d" % n, owner=owner, email="%s@example.ru" % owner)
        make_article(db, client)
    calls = []

    def down(*a, **k):
        calls.append(a)
        raise error

    counts = go(down)
    assert counts["down"] == 1 and len(calls) == 1
    box = Box()
    go(box, DAY + timedelta(minutes=5))
    assert len(box.sent) == 3


def test_slow_postbox_does_not_take_whole_pass(db, monkeypatch):
    for n, owner in enumerate(("ivan", "petr")):
        client, _ = world(db, name="Проект %d" % n, owner=owner, email="%s@example.ru" % owner)
        make_article(db, client)
    clock = iter([0.0, 0.0, client_mail.RUN_SECONDS])
    monkeypatch.setattr(client_mail.time, "monotonic", lambda: next(clock))
    box = Box()
    assert go(box)["run_limit"] == 1 and len(box.sent) == 1


def test_one_broken_client_does_not_stop_others(db, monkeypatch):
    for n, owner in enumerate(("ivan", "petr")):
        client, _ = world(db, name="Проект %d" % n, owner=owner, email="%s@example.ru" % owner)
        make_article(db, client)
    real, seen = client_mail.items, []

    def flaky(*a):
        seen.append(a)
        if len(seen) == 1:
            raise RuntimeError("секрет")
        return real(*a)

    monkeypatch.setattr(client_mail, "items", flaky)
    box = Box()
    counts = go(box)
    assert counts["failed"] == 1 and counts["sent"] == 1 and len(box.sent) == 1


def test_choice_revoked_after_selection_is_respected(db):
    client, user = world(db, on=False)
    user.email = "owner@example.ru"
    db.commit()
    make_article(db, client)
    box = Box()
    assert client_mail._one(session_factory(), box, user.id, client.id, DAY, ORIGIN) is None and box.sent == []


def test_notify_pass_runs_mail_and_queue_summary(monkeypatch, capsys):
    monkeypatch.setattr(client_stall, "run", lambda factory: Counter())
    monkeypatch.setattr(client_stall, "daily", lambda factory: Counter({"sent": 1}))
    monkeypatch.setattr(client_mail, "run", lambda factory: Counter({"sent": 2}))
    monkeypatch.setattr(sender.Runner, "run_once", lambda self: Counter())
    assert sender.main() == 0
    out = capsys.readouterr().out
    assert "mail_sent=2" in out and "queue_sent=1" in out


def test_without_postbox_keys_nothing_is_reserved(db, monkeypatch):
    for name in ("POSTBOX_KEY_ID", "POSTBOX_KEY_SECRET", "POSTBOX_FROM"):
        monkeypatch.delenv(name, raising=False)
    client, user = world(db)
    make_article(db, client)
    assert client_mail.run(session_factory(), now=DAY, app_origin=ORIGIN)["mail_off"] == 1
    db.expire_all()
    assert db.get(Membership, (user.id, client.id)).mail_sent_keys is None


def test_owner_turns_letters_on_and_off(db, gw, monkeypatch):
    web = web_user(gw, "u1", "ivan")
    r = web.get("/api/notify/mail")
    assert r.status_code == 200 and r.json()["on"] is False and r.json()["address"] is None
    r = web.put("/api/notify/mail", json={"on": True}, headers=HEADERS)
    assert r.status_code == 409 and r.json() == {"error": "email_required"}
    client = client_of(db, "ivan")
    user = db.scalar(select(AppUser).where(AppUser.yandex_login == "ivan"))
    user.email = "ivan@example.ru"
    db.commit()
    r = web.put("/api/notify/mail", json={"on": True}, headers=HEADERS)
    assert r.status_code == 200 and r.json()["on"] is True and r.json()["address"] == "ivan@example.ru"
    r = web.put("/api/notify/mail", json={"on": False}, headers=HEADERS)
    assert r.json()["on"] is False
    db.expire_all()
    assert db.get(Membership, (user.id, client.id)).mail_notify is False
    details = [x.detail for x in db.scalars(select(AuditLog).where(AuditLog.action == "notify.mail")
                                            .order_by(AuditLog.id))]
    assert details == [{"on": True}, {"on": False}]


def test_member_cannot_read_or_change(db, gw, monkeypatch):
    web = web_user(gw, "u1", "ivan")
    client = client_of(db, "ivan")
    user = db.scalar(select(AppUser).where(AppUser.yandex_login == "ivan"))
    db.get(Membership, (user.id, client.id)).role = "member"
    db.commit()
    assert web.get("/api/notify/mail").status_code == 403
    assert web.put("/api/notify/mail", json={"on": False}, headers=HEADERS).status_code == 403


# ---------- письмо о готовом отчете (выключатель ECHO_REPORT_MAIL) ----------

def weekly(db, client, built=DAY - timedelta(hours=1), week=date(2026, 11, 30), late=False, status="ok",
           part="summary_yandex"):
    db.add(WeeklyReportPart(client_id=client.id, week_start=week, part=part, google=False, status=status, body={},
                            rules_version=1, built_at=built, late=late))
    db.commit()


def monthly(db, client, built=DAY - timedelta(hours=1), month=date(2026, 11, 1)):
    db.add(MonthlyReportPart(client_id=client.id, month_start=month, part="header", google=False, status="ok", body={},
                             rules_version=1, built_at=built, late=False))
    db.commit()


@pytest.fixture
def report_mail(monkeypatch):
    monkeypatch.setenv("ECHO_REPORT_MAIL", "on")


def report_world(db, **kw):
    """Владелец, который отметил и письма о действии, и письма об отчете (за сутки до DAY)."""
    client, user = world(db, **kw)
    member = db.get(Membership, (user.id, client.id))
    member.mail_reports, member.mail_reports_at = True, DAY - timedelta(days=1)
    db.commit()
    return client, user


def queued(db, client, chat, status, week=date(2026, 11, 30)):
    db.add(NotifyReportMessage(client_id=client.id, chat_id=chat.id, week_start=week, text="т", text_sha256="0" * 64,
                               status=status, attempts=1, not_before=DAY, expires_at=DAY + timedelta(days=2),
                               created_at=DAY))
    db.commit()


def test_weekly_letter_opens_the_week_of_its_own_site(db, report_mail):
    """Два сайта у разных людей: у каждого письма ссылка на свою неделю, в тексте и в оформленной версии."""
    worlds = [report_world(db), report_world(db, name="Окна", owner="olga", email="olga@example.ru")]
    for client, _ in worlds:
        weekly(db, client)
    sent = {}
    client_mail.run(session_factory(), now=DAY, app_origin=ORIGIN,
                    send=lambda to, subject, text, html, unsubscribe: sent.update({to: (text, html)}))
    assert len(sent) == 2
    for client, user in worlds:
        body, html = sent[user.email]
        page = "%sanalytics/weeks/2026-11-30?project=%s" % (ORIGIN, client.id)
        assert "Готов отчет за неделю с 30.11 по 06.12. Открыть отчет: %s\n" % page in body
        assert '<a href="%s"' % page in html and "project=" not in html.replace(page, "")
        first_line = html.split("overflow:hidden;opacity:0;\">")[1].split("</div>")[0]  # ее показывает список писем
        assert first_line == "Готов отчет за неделю с 30.11 по 06.12."


def test_old_mark_is_not_consent_to_report_letters(db, gw, report_mail):
    """Issue #1461: прежняя отметка о письмах о действии писем об отчете не дает, отдельная дает."""
    web = web_user(gw, "u1", "ivan")
    client = client_of(db, "ivan")
    user = db.scalar(select(AppUser).where(AppUser.yandex_login == "ivan"))
    subscribe(db, user, client)
    weekly(db, client)
    monthly(db, client)
    box = Box()
    go(box)
    assert box.sent == []
    assert web.get("/api/notify/mail").json()["reports_on"] is False
    r = web.put("/api/notify/mail", json={"reports_on": True}, headers=HEADERS)
    assert r.status_code == 200 and (r.json()["on"], r.json()["reports_on"]) == (True, True)
    db.expire_all()
    db.get(Membership, (user.id, client.id)).mail_reports_at = DAY - timedelta(days=1)
    db.commit()
    go(box)
    assert len(box.sent) == 1 and box.sent[0][1] == "Echo AI: готов отчет"


def test_report_consent_alone_gives_no_action_letters(db, report_mail, monkeypatch):
    client, user = report_world(db)
    db.get(Membership, (user.id, client.id)).mail_notify = False
    db.commit()
    make_article(db, client, "Статья")
    box = Box()
    go(box)
    assert box.sent == []
    weekly(db, client)
    monkeypatch.setenv("ECHO_REPORT_MAIL", "off")
    go(box)
    assert box.sent == []
    monkeypatch.setenv("ECHO_REPORT_MAIL", "on")
    go(box)
    assert len(box.sent) == 1 and "Статья" not in box.sent[0][2] and "Готов отчет за неделю" in box.sent[0][2]


def test_withdrawn_report_consent_stops_only_report_letters(db, report_mail):
    client, user = report_world(db)
    db.get(Membership, (user.id, client.id)).mail_reports = False
    db.commit()
    weekly(db, client)
    make_article(db, client, "Статья")
    box = Box()
    go(box)
    assert len(box.sent) == 1 and "Готов отчет" not in box.sent[0][2]


def test_report_consent_is_logged_and_needs_switch_and_address(db, gw, monkeypatch):
    web = web_user(gw, "u1", "ivan")

    def put(**body):
        r = web.put("/api/notify/mail", json=body, headers=HEADERS)
        return r.status_code, r.json()
    monkeypatch.delenv("ECHO_REPORT_MAIL", raising=False)
    assert put(reports_on=True) == (409, {"error": "email_required"})
    user = db.scalar(select(AppUser).where(AppUser.yandex_login == "ivan"))
    user.email = "ivan@example.ru"
    db.commit()
    assert put(reports_on=True) == (409, {"error": "reports_off"})
    assert put() == (400, {"error": "invalid_request"})
    monkeypatch.setenv("ECHO_REPORT_MAIL", "on")
    assert put(reports_on=True)[1]["reports_on"] is True
    client = client_of(db, "ivan")
    first = db.get(Membership, (user.id, client.id)).mail_reports_at
    assert first is not None and db.get(Membership, (user.id, client.id)).mail_notify is None
    assert put(reports_on=True)[0] == 200  # повтор: дата согласия прежняя, в журнале одна запись
    monkeypatch.setenv("ECHO_REPORT_MAIL", "off")
    seen = web.get("/api/notify/mail").json()
    assert (seen["reports"], seen["reports_on"]) == (False, True)  # отметка видна, иначе от нее не отказаться
    assert put(reports_on=False)[1]["reports_on"] is False  # отказаться можно и при выключенном переключателе
    db.expire_all()
    assert db.get(Membership, (user.id, client.id)).mail_reports_at == first
    details = [x.detail for x in db.scalars(select(AuditLog).where(AuditLog.action == "notify.mail")
                                            .order_by(AuditLog.id))]
    assert details == [{"reports_on": True}, {"reports_on": False}]


def test_action_letters_turned_on_again_do_not_repeat_the_report(db, gw, report_mail):
    web = web_user(gw, "u1", "ivan")
    client = client_of(db, "ivan")
    user = db.scalar(select(AppUser).where(AppUser.yandex_login == "ivan"))
    member = subscribe(db, user, client)
    member.mail_reports, member.mail_reports_at = True, DAY - timedelta(days=1)
    db.commit()
    weekly(db, client)
    make_article(db, client, "Статья")
    box = Box()
    go(box)
    for on in (False, True):
        assert web.put("/api/notify/mail", json={"on": on}, headers=HEADERS).status_code == 200
    db.expire_all()
    go(box, DAY + timedelta(days=1))
    assert len(box.sent) == 2
    assert "Статья ждет" in box.sent[1][2] and "Готов отчет" not in box.sent[1][2]


@pytest.mark.parametrize("value", ["", "off", "1", "true", "yes", "онн"])
def test_wrong_switch_value_sends_no_report_letters(db, monkeypatch, value):
    monkeypatch.setenv("ECHO_REPORT_MAIL", value)
    client, _ = report_world(db)
    weekly(db, client)
    monthly(db, client)
    box = Box()
    go(box)
    assert box.sent == []


@pytest.mark.parametrize("status,mailed", [
    ("pending", False), ("sending", False), ("sent", False), ("unknown", False), ("skipped", False),
    ("failed", True), ("cancelled", True), (None, True),  # None: чат привязали после сборки недели
])
def test_report_not_delivered_to_active_chat_is_mailed(db, report_mail, status, mailed):
    client, _ = report_world(db)
    chat = make_chat(db, client, kinds=("weekly_report",))
    weekly(db, client)
    if status:
        queued(db, client, chat, status)
    box = Box()
    go(box)
    assert bool(box.sent) is mailed


def test_telegram_report_of_another_client_or_week_does_not_hold_the_letter(db, report_mail):
    client, _ = report_world(db)
    other, _ = world(db, on=False, name="Второй", owner="petr", email="petr@example.ru")
    queued(db, other, make_chat(db, other, 2002, kinds=("weekly_report",)), "sent")
    queued(db, client, make_chat(db, client, kinds=("weekly_report",)), "sent", week=date(2026, 11, 23))
    chat = make_chat(db, client, 1003, kinds=("monthly_report",))
    db.add(NotifyReportMessage(client_id=client.id, chat_id=chat.id, period="month", week_start=date(2026, 11, 30),
                               text="т", text_sha256="0" * 64, status="sent", expires_at=DAY, send_started_at=DAY))
    db.commit()
    weekly(db, client)
    box = Box()
    go(box)
    assert len(box.sent) == 1


def test_report_letter_is_off_by_default(db, monkeypatch):
    monkeypatch.delenv("ECHO_REPORT_MAIL", raising=False)
    client, _ = report_world(db)
    weekly(db, client)
    monthly(db, client)
    box = Box()
    go(box)
    assert box.sent == []


def test_ready_reports_give_one_letter_and_are_not_repeated(db, report_mail):
    client, _ = report_world(db)
    weekly(db, client)
    monthly(db, client)
    box = Box()
    assert go(box)["sent"] == 1
    _, subject, body = box.sent[0]
    assert subject == "Echo AI: готов отчет"
    assert "за неделю с 30.11 по 06.12" in body and "отчет за ноябрь 2026" in body
    go(box, DAY + timedelta(minutes=5))
    go(box, DAY + timedelta(days=2))
    assert len(box.sent) == 1


def test_report_is_not_repeated_after_switch_or_chat_changes(db, report_mail, monkeypatch):
    client, _ = report_world(db)
    weekly(db, client)
    box = Box()
    go(box)
    monkeypatch.setenv("ECHO_REPORT_MAIL", "off")
    go(box, DAY + timedelta(days=1))
    monkeypatch.setenv("ECHO_REPORT_MAIL", "on")
    go(box, DAY + timedelta(days=2))
    make_chat(db, client, kinds=("weekly_report",))
    go(box, DAY + timedelta(days=3))
    db.query(NotifyChat).delete()
    db.commit()
    go(box, DAY + timedelta(days=4))
    assert len(box.sent) == 1


def test_weekly_in_telegram_is_not_mailed_but_monthly_is(db, report_mail):
    client, _ = report_world(db)
    queued(db, client, make_chat(db, client, kinds=("weekly_report",)), "pending")
    weekly(db, client)
    box = Box()
    go(box)
    assert box.sent == []
    monthly(db, client)
    go(box)
    assert len(box.sent) == 1 and "неделю" not in box.sent[0][2]


@pytest.mark.parametrize("extra", [
    {"late": True}, {"status": "no_data"}, {"part": "header"},
    {"week": date(2026, 11, 23)},  # не последняя неделя
    {"built": DAY - timedelta(days=2)},  # раньше согласия (она за сутки до DAY)
])
def test_weekly_report_that_is_not_news_gives_no_letter(db, report_mail, extra):
    client, _ = report_world(db)
    weekly(db, client, **extra)
    box = Box()
    go(box)
    assert box.sent == []


def test_old_monthly_report_gives_no_letter(db, report_mail):
    client, user = report_world(db)
    db.get(Membership, (user.id, client.id)).mail_reports_at = DAY - timedelta(days=30)
    db.commit()
    monthly(db, client, built=DAY - timedelta(days=8))
    box = Box()
    go(box)
    assert box.sent == []


def test_report_and_action_go_in_one_letter(db, report_mail):
    client, _ = report_world(db)
    weekly(db, client)
    make_article(db, client, "Статья")
    box = Box()
    go(box)
    assert len(box.sent) == 1 and box.sent[0][1] == "Echo AI: нужно ваше действие"
    assert "Статья ждет" in box.sent[0][2] and "Готов отчет за неделю" in box.sent[0][2]


def test_rejected_report_letter_is_retried_next_day(db, report_mail):
    client, _ = report_world(db)
    weekly(db, client)
    go(Box(mail.MailRejected("нет")))
    box = Box()
    go(box, DAY + timedelta(hours=24))
    assert len(box.sent) == 1


def test_unknown_outcome_of_report_letter_is_not_repeated(db, report_mail):
    client, _ = report_world(db)
    weekly(db, client)
    go(Box(mail.MailError("обрыв")))
    box = Box()
    go(box, DAY + timedelta(days=1))
    assert box.sent == []


def test_report_of_another_client_is_not_mailed(db, report_mail):
    report_world(db)
    other, _ = world(db, on=False, name="Второй", owner="petr", email="petr@example.ru")
    weekly(db, other)
    monthly(db, other)
    box = Box()
    go(box)
    assert box.sent == []


@pytest.mark.parametrize("status", ["sent", "unknown"])
def test_report_delivered_to_telegram_is_not_mailed_after_pause(db, report_mail, status):
    client, _ = report_world(db)
    chat = make_chat(db, client, kinds=("weekly_report",), paused=True)
    weekly(db, client)
    queued(db, client, chat, status)
    box = Box()
    go(box)
    assert box.sent == []


def test_next_letter_does_not_repeat_report_line_and_switch_keeps_key(db, report_mail, monkeypatch):
    client, _ = report_world(db)
    weekly(db, client)
    box = Box()
    go(box)
    monkeypatch.setenv("ECHO_REPORT_MAIL", "off")
    make_article(db, client, "Статья")
    go(box, DAY + timedelta(days=1))  # письмо о статье при выключенном переключателе не забывает отчет
    monkeypatch.setenv("ECHO_REPORT_MAIL", "on")
    make_article(db, client, "Вторая")
    go(box, DAY + timedelta(days=2))
    assert len(box.sent) == 3
    assert box.sent[2][1] == "Echo AI: нужно ваше действие" and "Готов отчет" not in box.sent[2][2]


def test_monthly_report_built_before_consent_is_not_mailed(db, report_mail):
    client, _ = report_world(db)
    monthly(db, client, built=DAY - timedelta(days=2))  # отметка стоит за сутки до DAY
    box = Box()
    go(box)
    assert box.sent == []


def test_traffic_alone_and_missing_consent_time_give_no_letter(db, report_mail):
    client, user = report_world(db)
    weekly(db, client, part="traffic")
    box = Box()
    go(box)
    assert box.sent == []
    weekly(db, client)
    db.get(Membership, (user.id, client.id)).mail_reports_at = None
    db.commit()
    go(box)
    assert box.sent == []


@pytest.mark.parametrize("value,expected", [(None, False), ("on", True)])
def test_api_says_whether_reports_are_mailed(db, gw, monkeypatch, value, expected):
    monkeypatch.delenv("ECHO_REPORT_MAIL", raising=False)
    if value:
        monkeypatch.setenv("ECHO_REPORT_MAIL", value)
    assert web_user(gw, "u1", "ivan").get("/api/notify/mail").json()["reports"] is expected


@pytest.mark.parametrize("yes", [True, False])
def test_answer_to_the_question_is_remembered_either_way(db, gw, report_mail, yes):
    """Вопрос при регистрации: один ответ на оба вида писем, отказ помнится так же, как согласие, и виден в журнале."""
    web = web_user(gw, "u1", "ivan")
    user = db.scalar(select(AppUser))
    user.email = "ivan@example.ru"
    db.commit()
    assert web.get("/api/notify/mail").json()["asked"] is False
    r = web.put("/api/notify/mail", json={"on": yes, "reports_on": yes}, headers=HEADERS)
    assert r.status_code == 200, r.text
    assert (r.json()["on"], r.json()["reports_on"], r.json()["asked"]) == (yes, yes, True)
    assert web.get("/api/notify/mail").json()["asked"] is True
    db.expire_all()
    member = db.scalar(select(Membership))
    assert (member.mail_notify, member.mail_reports) == (yes, yes)
    assert (member.mail_notify_at is not None, member.mail_reports_at is not None) == (yes, yes)
    [row] = db.scalars(select(AuditLog).where(AuditLog.action == "notify.mail")).all()
    assert row.detail["on"] is yes and row.detail["reports_on"] is yes
    assert web.put("/api/notify/mail", json={"on": yes, "reports_on": yes}, headers=HEADERS).status_code == 200
    [_] = db.scalars(select(AuditLog).where(AuditLog.action == "notify.mail")).all()  # повтор без новой записи


@pytest.mark.parametrize("reason", ["db_identity_changed", "run_gap"])
def test_letters_wait_after_restore(db, reason):
    """Issue #1635: письмо могло уйти после копии базы. До решения человека стоим, пункт в отправленные не пишем."""
    client, _ = world(db)
    make_article(db, client)
    restore_hold(db, reason)
    box = Box()
    assert go(box) == {"restore_hold": 1} and box.sent == []
    restore_hold(db, None)
    assert go(box)["sent"] == 1


def test_hold_in_the_middle_of_a_pass_stops_the_next_letter(db):
    for name in ("a", "b"):
        client, _ = world(db, name=name, owner=name, email=name + "@example.ru")
        make_article(db, client)
    box = Box()

    def send(*letter, **parts):
        box(*letter, **parts)
        restore_hold(db, "manual")

    assert go(send)["sent"] == 1 and len(box.sent) == 1


@pytest.mark.parametrize("mark", ["mail_notify", "mail_reports"])
def test_one_earlier_choice_is_enough_not_to_ask(db, gw, mark):
    """Кто уже выбрал хоть одну отметку в «Уведомлениях», вопроса при регистрации не видит."""
    web = web_user(gw, "u1", "ivan")
    setattr(db.scalar(select(Membership)), mark, False)
    db.commit()
    assert web.get("/api/notify/mail").json()["asked"] is True


# ---- клиент, чей сайт ведет сотрудник (client_seat) ----

def seat_world(db):
    """Проектом владеет сотрудник, клиент вошел в готовый кабинет и согласился на оба вида писем."""
    client, staff = world(db, on=False, owner="olga")
    staff.platform_role, staff.email = "admin", "olga@example.ru"
    _, person = make_client(db, name="Свой", owner="shop")
    member = Membership(user_id=person.id, client_id=client.id, role="member")
    db.add(member)
    db.commit()
    subscribe(db, person, client, "shop@example.ru")
    member.mail_reports, member.mail_reports_at = True, DAY - timedelta(days=1)
    db.commit()
    return client, staff, person


def test_client_of_a_led_site_gets_letters_about_approval_and_reports(db, report_mail, monkeypatch):
    client, _, _ = seat_world(db)
    make_article(db, client, "Как выбрать кухню")
    db.add(Connection(client_id=client.id, provider="yandex", provider_uid="1", status="needs_action"))
    db.commit()
    monkeypatch.setattr(client_mail.strategy_service, "awaits_approval", lambda *_: True)
    weekly(db, client)
    box = Box()
    assert go(box)["sent"] == 1
    [(to, _, body)] = box.sent
    assert to == "shop@example.ru" and "Как выбрать кухню" in body and "Готов отчет за неделю" in body
    assert "Подключение" not in body and "план статей" not in body  # подключениями и планом занят сотрудник


@pytest.mark.parametrize("chat_type,mailed", [("private", True), ("supergroup", False)])
def test_staff_private_chat_does_not_replace_letters_to_the_client(db, report_mail, chat_type, mailed):
    client, _, _ = seat_world(db)
    make_article(db, client)
    weekly(db, client)
    queued(db, client, make_chat(db, client, chat_type=chat_type, kinds=("awaiting", "weekly_report")), "sent")
    box = Box()
    go(box)
    assert bool(box.sent) is mailed
    if mailed:
        assert "ждет согласования" in box.sent[0][2] and "Готов отчет" in box.sent[0][2]
        assert "/analytics/weeks/2026-11-30?project=%s" % client.id in box.sent[0][2]  # и рядом с просьбой о действии


def test_plain_member_gets_no_letters_even_with_the_mark(db, report_mail):
    """Кабинетом владеет сам клиент: участник только читает, письма идут одному владельцу."""
    client, staff, _ = seat_world(db)
    staff.platform_role = "client"
    db.commit()
    make_article(db, client)
    weekly(db, client)
    box = Box()
    go(box)
    assert box.sent == []


def test_role_change_between_choice_and_sending_stops_the_letter(db):
    """Список получателей собран, а место клиента за это время закрыли: письмо не уходит."""
    client, staff, person = seat_world(db)
    make_article(db, client)
    staff.platform_role = "client"
    db.commit()
    box = Box()
    assert client_mail._one(session_factory(), box, person.id, client.id, DAY, ORIGIN) is None and box.sent == []
