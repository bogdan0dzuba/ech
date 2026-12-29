"""Отчеты в Telegram таблицей: выбор недельного и месячного у чата, пример, месячный отчет в очереди."""
import uuid
from collections import Counter
from datetime import date, timedelta

import pytest
from helpers import ORIGIN, sign_in
from notify_support import configure_bot, fail, make_chat, reload
from sqlalchemy import select, update
from test_notify_report import AFTER, H10, KIND, built, rows, run, tgw  # noqa: F401
from test_site_report import chat_of, mine, send, url  # noqa: F401
from test_weekly_report import W0, cid, clock, full  # noqa: F401

from echo_api import monthly_report, numbers_summary, site_connections, weekly_report
from echo_api.database import session_factory
from echo_api.models import AuditLog, Client, Membership, NotifyChat, NotifyReportMessage
from echo_api.notify import link
from echo_api.notify import report as nr
from echo_api.notify.sender import REPORTS, Runner

H = {"Origin": ORIGIN}
MONTH = link.MONTH_KIND
GROUP = -4001
CLOSING = H10 + timedelta(hours=9, minutes=59, seconds=59)  # 19:59:59 по Москве
JAN = date(2027, 1, 1)


def summary(changes, status="ok", key="current", leads=None):
    return {"body": {"sources": [
        {"key": "search", "status": status, "reason": None if status == "ok" else "days_missing",
         key: {"values": {m: c["now"] for m, c in changes.items()}}, "changes": changes},
        {"key": "goals", "status": status, "reason": None, "leads": leads, key: {"values": {}}, "changes": {}}]}}


def choose(web, client_id, chat, weekly, monthly):
    return web.put(url(client_id, "/chats/%s/kinds" % chat.id), json={"weekly": weekly, "monthly": monthly}, headers=H)


def sample(web, client_id, chat):
    return web.post(url(client_id, "/chats/%s/sample" % chat.id), headers=H)


# ---- таблица ---------------------------------------------------------------------------------------------------

def test_report_leaves_as_a_table_and_says_the_same_as_the_text(db, full, tgw):  # noqa: F811
    chat = make_chat(db, db.get(Client, full), 1001, kinds=(KIND,))
    built(full)
    row, = rows(db, chat)
    run(tgw)
    (method, body), = [c for c in tgw.calls if c[0].startswith("send")]
    assert method == "sendRichMessage" and body == {"chat_id": 1001, "rich_message": {"html": row.rich}}
    assert "<h3>Отчет за неделю 21.12 - 27.12.2026</h3>" in row.rich and "/stop" in row.rich
    assert "<tr><th>Показатель</th><th>За неделю</th><th>Было</th><th>Изменение</th></tr>" in row.rich
    assert "Визиты без роботов (Метрика): 350" in row.text and "<td>Визиты без роботов</td><td>350</td>" in row.rich
    assert rows(db, chat)[0].status == "sent"


def test_refused_table_goes_as_text_once(db, full, tgw):  # noqa: F811
    chat = make_chat(db, db.get(Client, full), 1001, kinds=(KIND,))
    built(full)
    tgw.on("sendRichMessage", fail(400, "Bad Request: can't parse rich message"))
    assert run(tgw)["rpt_table_refused"] == 1
    row, = rows(db, chat)
    sent = tgw.sent()
    assert len(sent) == 2 and sent[1]["text"] == row.text and row.status == "sent" and row.attempts == 1


def during_table(db, cid, tgw, act, seconds=0, **chat_args):  # noqa: F811
    """Telegram отказал таблице, а пока он думал, случилось act и прошло seconds."""
    chat = make_chat(db, db.get(Client, cid), GROUP, chat_type="group", kinds=(KIND, MONTH), **chat_args)
    built(cid)
    tgw.on("sendRichMessage", fail(400, "Bad Request: can't parse rich message"))
    at = [CLOSING if seconds else H10]

    def transport(path, body, content_type=None):
        if path.endswith("/sendRichMessage"):
            act(chat)
            at[0] += timedelta(seconds=seconds)
        return tgw.transport(path, body, content_type)
    sender = Runner(session_factory(), transport=transport, clock=lambda: at[0], sleep=lambda s: None,
                    monotonic=lambda: 0.0)
    sender.run_once()
    return chat, sender.counts


@pytest.mark.parametrize("how", ["both", "pause", "unlink", "hold"])
def test_report_switched_off_while_telegram_refuses_the_table(db, full, tgw, web, how):  # noqa: F811
    from test_service_hold import hold

    def off(chat):
        if how == "both":
            sign_in(web)
            own = uuid.UUID(web.get("/api/projects").json()["current"])
            user = db.scalar(select(Membership.user_id).where(Membership.client_id == own))
            db.add(Membership(user_id=user, client_id=full, role="owner"))
            db.commit()
            assert choose(web, full, chat, False, False).status_code == 200
        elif how == "hold":
            hold(db, full, "closed", H10)
        else:
            values = {"paused_at": H10} if how == "pause" else {"status": "unlinked"}
            db.execute(update(NotifyChat).where(NotifyChat.id == chat.id).values(**values))
            db.commit()
    chat, _ = during_table(db, full, tgw, off)
    assert [m for m, _ in tgw.calls if m.startswith("send")] == ["sendRichMessage"]
    row, = rows(db, chat)
    assert (row.status, row.error) == ("cancelled", "service_hold" if how == "hold" else "chat_not_allowed")


def test_text_goes_where_the_chat_is_now(db, full, tgw):  # noqa: F811
    def move(chat):
        db.execute(update(NotifyChat).where(NotifyChat.id == chat.id).values(tg_thread_id=78))
        db.commit()
    during_table(db, full, tgw, move, tg_thread_id=77)
    assert [b["message_thread_id"] for b in tgw.sent()] == [77, 78]


def test_text_after_the_window_waits_for_the_next_day(db, full, tgw):  # noqa: F811
    chat, counts = during_table(db, full, tgw, lambda chat: None, seconds=2)
    assert len(tgw.sent()) == 1 and counts["rpt_outside_window"] == 1
    row, = rows(db, chat)
    assert (row.status, row.error, row.rich, row.attempts) == ("pending", "table_refused", None, 0)
    run(tgw, CLOSING + timedelta(hours=14, seconds=1))
    row, = rows(db, chat)
    assert row.status == "sent" and [m for m, _ in tgw.calls if m.startswith("send")][1:] == ["sendMessage"]
    assert tgw.sent()[1]["text"] == row.text


def test_only_the_refused_report_returns_to_the_queue(db, full, tgw):  # noqa: F811
    chat, other = (make_chat(db, db.get(Client, full), tg, kinds=(KIND,)) for tg in (1001, 1002))
    built(full)
    db.execute(update(NotifyReportMessage).values(status="sending", attempts=1))
    db.commit()
    runner = Runner(session_factory())
    runner._queue = REPORTS  # таблицы теперь есть и у сводок: строка возвращается в свою очередь
    assert runner._requeue_as_text(rows(db, chat)[0].id)
    (back,), (still,) = rows(db, chat), rows(db, other)
    assert (back.status, back.rich, still.status, bool(still.rich)) == ("pending", None, "sending", True)


def test_table_taken_over_by_another_run_is_not_repeated(db, full, tgw):  # noqa: F811
    """Строку, пока Telegram думал, признали зависшей: исход у нее уже записан, второго сообщения нет."""
    def lost(chat):
        db.execute(update(NotifyReportMessage).values(status="unknown", error="stale_sending"))
        db.commit()
    chat, counts = during_table(db, full, tgw, lost)
    assert len(tgw.sent()) == 1 and rows(db, chat)[0].status == "unknown" and counts["rpt_settle_lost"] == 1


@pytest.mark.parametrize(("answer", "status"), [
    (fail(400, "Bad Request: chat not found"), "cancelled"), (fail(403, "Forbidden: bot was kicked"), "cancelled"),
    (fail(400, "Bad Request: TOPIC_CLOSED"), "cancelled"), (fail(429, "Too Many Requests", retry_after=9), "pending"),
    (fail(400, "group upgraded", migrate_to_chat_id=-1001234567890), "pending"), ((502, b"bad gateway"), "unknown"),
])
def test_other_refusals_are_not_repeated_as_text(db, full, tgw, answer, status):  # noqa: F811
    """Отказ самого чата и неясный исход: второго сообщения в том же прогоне нет."""
    chat = make_chat(db, db.get(Client, full), GROUP, chat_type="group", kinds=(KIND,))
    built(full)
    tgw.on("sendRichMessage", answer)
    run(tgw)
    assert len(tgw.sent()) == 1 and rows(db, chat)[0].status == status


@pytest.mark.parametrize(("text_answer", "status", "chat_status"), [
    (None, "sent", "active"),
    (fail(400, "Bad Request: not enough rights to send text messages"), "cancelled", "blocked"),
])
def test_rights_refusal_is_decided_by_the_text(db, full, tgw, text_answer, status, chat_status):  # noqa: F811
    chat = make_chat(db, db.get(Client, full), GROUP, chat_type="group", kinds=(KIND,), tg_thread_id=77)
    built(full)
    tgw.on("sendRichMessage", fail(400, "Bad Request: not enough rights to send rich messages"))
    if text_answer:
        tgw.on("sendMessage", text_answer)
    run(tgw)
    assert [b["message_thread_id"] for b in tgw.sent()] == [77, 77]  # таблица и текст идут в тему группы
    assert (rows(db, chat)[0].status, reload(db, chat).status) == (status, chat_status)


def test_missing_numbers_are_words_with_a_reason():
    changes = {"impressions": {"now": 120, "before": 9, "pct": None, "reason": "small_base"}}
    html = nr.table_of({"summary_yandex": summary(changes, "partial", "week", "not_chosen")}, W0)
    assert "<td>Показы в Яндексе</td><td>120</td><td>9</td><td>-</td>" in html
    assert "<td>Клики из Яндекса</td><td>нет данных</td><td>-</td><td>-</td>" in html
    assert "Показы в Яндексе: мало данных для процентов." in html
    assert "Клики из Яндекса: неполно: не хватает данных за дни недели." in html
    assert "Заявки: цели не отмечены в кабинете." in html
    assert nr.table_of({"summary_yandex": summary({}, key="week")}, W0) is None


def test_site_name_is_escaped():
    parts = {"header": {"body": {"site": "https://a.example"}},
             "summary_yandex": summary({"clicks": {"now": 1, "before": 1, "pct": 0.0, "reason": None}}, key="week")}
    assert "<b>a.example</b>" in nr.table_of(parts, W0) and "без изменений" in nr.table_of(parts, W0)
    assert "&lt;b&gt;" in nr._html("<b>", "", "За неделю", [], [], [])


# ---- месяц -----------------------------------------------------------------------------------------------------

def test_month_text_and_table():
    changes = {"impressions": {"now": 3100, "before": 2800, "pct": 0.0, "reason": None}}
    parts = {"summary_yandex": summary(changes, "partial"), "summary_google": {"status": "ok"},
             "materials": {"body": {"counts": {"site": 5, "tg": 4}}}}
    text, html = nr.month(parts, JAN, date(2027, 1, 31))
    assert text.startswith("Echo AI: Отчет за январь 2027\n") and "Показы в Яндексе: 3 100, было 2 800" in text
    assert "дни месяца" in text and "недел" not in text + html and "Google: в кабинете." in text
    assert "<h3>Отчет за январь 2027</h3>" in html and "<th>За месяц</th>" in html
    assert "<td>На сайте</td><td>5</td>" in html and "<td>В Telegram</td><td>4</td>" in html
    assert nr.month({"summary_yandex": summary({})}, JAN) is None  # ни числа, ни статьи: сказать нечего


@pytest.mark.parametrize(("kinds", "late", "queued"), [
    ((MONTH,), False, True), ((KIND, MONTH), False, True), ((KIND,), False, False), ((MONTH,), True, False),
])
def test_month_is_queued_only_for_its_kind_and_in_time(db, full, tgw, monkeypatch, kinds, late, queued):  # noqa: F811
    chat = make_chat(db, db.get(Client, full), 1001, kinds=kinds)
    monkeypatch.setattr(monthly_report, "build_parts", lambda ctx: {
        "header": {"status": "ok", "body": {"site": "https://a.example"}},
        "summary_yandex": {"status": "ok"} | summary({"clicks": {"now": 9, "before": None, "pct": None,
                                                                "reason": "no_data_month"}})})
    assert monthly_report.build_month(session_factory(), full, date(2026, 12, 1), date(2027, 1, 3), late) == "built"
    got = [(m.period, m.week_start) for m in rows(db, chat)]
    assert got == ([("month", date(2026, 12, 1))] if queued else [])
    if queued:
        run(tgw)
        assert "Отчет за декабрь 2026" in tgw.sent()[0]["rich_message"]["html"]
        assert monthly_report.build_month(session_factory(), full, date(2026, 12, 1), date(2027, 1, 3)) == "exists"
        assert len(rows(db, chat)) == 1


def test_month_date_is_without_google_and_a_changed_chat_is_retried(db, full, monkeypatch):  # noqa: F811
    from sqlalchemy.exc import IntegrityError

    make_chat(db, db.get(Client, full), 1001, kinds=(MONTH,))
    monkeypatch.setattr(monthly_report, "build_parts", lambda ctx: {
        "header": {"status": "ok", "body": {}}, "materials": {"status": "ok", "body": {"counts": {"site": 1}}}})
    monkeypatch.setattr(monthly_report.wr, "data_as_of", lambda ctx, google: date(2027, 1, 2 if google else 1))
    real, args = monthly_report.wr._enqueue_report, (session_factory(), full, date(2026, 12, 1), date(2027, 1, 3))

    class Lost(Exception):
        sqlstate = "40001"

    def lost(*a, **kw):
        raise IntegrityError("", {}, Lost())
    monkeypatch.setattr(monthly_report.wr, "_enqueue_report", lost)
    assert monthly_report.build_month(*args) == "exists" and rows(db) == []
    monkeypatch.setattr(monthly_report.wr, "_enqueue_report", real)
    assert monthly_report.build_month(*args) == "built"  # следующий запуск собирает месяц и ставит отчет
    row, = rows(db)
    assert "данные на 01.01.2027" in row.text


def test_month_and_sample_do_not_stand_for_the_week(web, db, mine, tgw):  # noqa: F811
    """Тот же понедельник у примера и отчета недели: сведения о недельном отчете пример не меняет."""
    client_id, _ = mine
    configure_bot(db, tgw)
    chat = chat_of(db, client_id, GROUP, chat_type="group", kinds=(KIND, MONTH))
    for period in ("week_sample", "month"):
        db.add(NotifyReportMessage(client_id=client_id, chat_id=chat.id, period=period, week_start=W0, text="x",
                                   text_sha256="0" * 64, status="sent", expires_at=H10, send_started_at=H10))
    db.commit()
    assert web.get(url(client_id)).json()["chats"][0]["sent"] is None
    assert site_connections.reports(db, [client_id])[client_id]["sent_at"] is None
    assert numbers_summary._report_sent(db, client_id, date(2026, 12, 30)) == "-"
    assert send(web, client_id, chat.id).status_code == 202


# ---- выбор -----------------------------------------------------------------------------------------------------

def test_choose_reports_keeps_digests_and_cancels_only_the_removed(web, db, mine, tgw):  # noqa: F811
    client_id, _ = mine
    configure_bot(db, tgw)
    chat = chat_of(db, client_id, GROUP, chat_type="group", kinds=("published", KIND, MONTH))
    for period, day in (("week", W0), ("month", JAN), ("week_sample", W0)):
        db.add(NotifyReportMessage(client_id=client_id, chat_id=chat.id, period=period, week_start=day, text="x",
                                   text_sha256="0" * 64, expires_at=H10 + timedelta(days=1)))
    db.commit()
    assert choose(web, client_id, chat, False, True).json() == {"weekly": False, "monthly": True}
    assert reload(db, chat).kinds == ["published", MONTH]
    assert {m.period: m.status for m in rows(db)} == {"week": "cancelled", "month": "pending", "week_sample": "pending"}
    shown = web.get(url(client_id)).json()["chats"][0]
    assert (shown["weekly"], shown["monthly"]) == (False, True)
    assert site_connections.reports(db, [client_id])[client_id]["auto"] is True  # месячный тоже приходит сам
    assert choose(web, client_id, chat, False, False).status_code == 200
    assert reload(db, chat).kinds == ["published"] and {m.status for m in rows(db) if m.period == "month"} == {
        "cancelled"}
    assert site_connections.reports(db, [client_id])[client_id]["auto"] is False


def test_first_choice_is_the_consent(web, db, mine):  # noqa: F811
    client_id, user = mine
    chat = chat_of(db, client_id, GROUP, chat_type="group", kinds=(), consent=False)
    assert choose(web, client_id, chat, False, False).status_code == 200 and reload(db, chat).consent_at is None
    assert choose(web, client_id, chat, False, True).status_code == 200
    got = reload(db, chat)
    assert (got.kinds, got.consent_by) == ([MONTH], user) and got.consent_at is not None
    log = db.scalars(select(AuditLog).where(AuditLog.action == "notify.settings")).all()
    assert [a.detail for a in log] == [{"kinds": [MONTH]}]


@pytest.mark.parametrize("call", [lambda *a: choose(*a, False, True), sample])
def test_group_of_another_site_is_refused(web, db, mine, tgw, call):  # noqa: F811
    client_id, _ = mine
    configure_bot(db, tgw)
    chat = chat_of(db, client_id, GROUP, chat_type="group", kinds=())
    other = Client(name="Окна", slug="c-okna")
    db.add(other)
    db.flush()
    make_chat(db, other, GROUP, chat_type="group", kinds=("published",))
    r = call(web, client_id, chat)
    assert (r.status_code, r.json()["error"]) == (409, "group_busy")
    assert reload(db, chat).kinds == [] and rows(db) == []


@pytest.mark.parametrize("kinds,busy", [((MONTH,), True), ((link.REPORT_KIND,), True), (("published",), False)])
def test_any_report_of_another_site_keeps_the_group(db, mine, kinds, busy):  # noqa: F811

    other = Client(name="Окна", slug="c-okna")
    db.add(other)
    db.flush()
    make_chat(db, other, GROUP, chat_type="group", kinds=kinds)
    assert link.group_busy(db, mine[0], GROUP, "group", report=False) is busy


@pytest.mark.parametrize("call", [lambda *a: choose(*a, True, True), sample])
def test_only_the_owner_and_only_own_chat(web, db, mine, tgw, call):  # noqa: F811
    from echo_api.models import Membership

    client_id, user = mine
    configure_bot(db, tgw)
    chat = chat_of(db, client_id, GROUP, chat_type="group", kinds=())
    other = Client(name="Окна", slug="c-okna")
    db.add(other)
    db.flush()
    alien = make_chat(db, other, -4002, chat_type="group", kinds=())
    assert call(web, client_id, alien).status_code == 404 and reload(db, alien).kinds == []
    member = db.scalar(select(Membership).where(Membership.client_id == client_id, Membership.user_id == user))
    member.role = "member"
    db.commit()
    assert call(web, client_id, chat).status_code == 403
    db.delete(member)
    db.commit()
    assert call(web, client_id, chat).status_code == 404 and rows(db) == []


# ---- пример ----------------------------------------------------------------------------------------------------

def test_sample_of_each_chosen_report(web, db, mine, tgw):  # noqa: F811
    client_id, _ = mine
    configure_bot(db, tgw)
    chat = chat_of(db, client_id, GROUP, chat_type="group", kinds=(KIND, MONTH))
    r = sample(web, client_id, chat)
    assert r.status_code == 202 and (r.json()["now"], r.json()["count"]) == (True, 2)
    assert sample(web, client_id, chat).json()["error"] == "already_queued"
    assert Counter(m.period for m in rows(db)) == {"week_sample": 1, "month_sample": 1}
    run(tgw)
    run(tgw, H10 + timedelta(minutes=5))  # одно сообщение в чат за прогон
    texts = [b["rich_message"]["html"] for b in tgw.sent()]
    assert len(texts) == 2 and all("<h3>Пример. Отчет за" in t and "числа вымышленные" in t for t in texts)
    assert all(m.text.count("числа вымышленные") == 1 for m in rows(db))
    assert sample(web, client_id, chat).status_code == 202  # посмотрел, хочет еще раз
    assert {m.status for m in rows(db)} == {"pending"} and len(rows(db)) == 2


def test_sample_waiting_for_the_morning_is_not_doubled_after_midnight(web, db, mine, tgw, monkeypatch):  # noqa: F811
    from echo_api import projects_routes

    client_id, _ = mine
    configure_bot(db, tgw)
    chat = chat_of(db, client_id, GROUP, chat_type="group", kinds=(KIND,))
    late = H10 + timedelta(hours=13)
    for at, code in ((late, 202), (late + timedelta(hours=2), 409)):
        monkeypatch.setattr(projects_routes, "now", lambda at=at: at)
        assert sample(web, client_id, chat).status_code == code
    assert len(rows(db)) == 1


def test_group_with_only_the_month_does_not_move_into_a_taken_one(db, mine):  # noqa: F811
    from echo_api.notify import webhook

    chat = chat_of(db, mine[0], GROUP, chat_type="group", kinds=(MONTH,))
    other = Client(name="Окна", slug="c-okna")
    db.add(other)
    db.flush()
    make_chat(db, other, -1001999888777, chat_type="supergroup", kinds=("published",))
    webhook.migrate(db, GROUP, -1001999888777)
    db.commit()
    assert reload(db, chat).status == "blocked"


@pytest.mark.parametrize("kinds", [(), ("published",)])
def test_sample_without_reports_shows_the_week_and_turns_nothing_on(web, db, mine, tgw, kinds):  # noqa: F811
    client_id, _ = mine
    configure_bot(db, tgw)
    chat = chat_of(db, client_id, GROUP, chat_type="group", kinds=kinds)
    assert sample(web, client_id, chat).json()["count"] == 1
    run(tgw)
    assert [m.status for m in rows(db)] == ["sent"] and reload(db, chat).kinds == list(kinds)


def test_sample_waits_for_the_window_and_respects_the_pause(web, db, mine, tgw, monkeypatch):  # noqa: F811
    from echo_api import projects_routes

    client_id, _ = mine
    configure_bot(db, tgw)
    chat = chat_of(db, client_id, GROUP, chat_type="group", kinds=(KIND,))
    monkeypatch.setattr(projects_routes, "now", lambda: AFTER)
    assert sample(web, client_id, chat).json()["now"] is False
    run(tgw, at=AFTER)
    assert tgw.sent() == []
    chat.paused_at = H10
    db.commit()
    assert sample(web, client_id, chat).json()["error"] == "chat_paused"


def test_stopped_client_is_not_promised_a_date(web, db, mine):  # noqa: F811
    client_id, _ = mine
    from echo_api.models import WeeklyReportPart

    for part in db.scalars(select(WeeklyReportPart)):
        db.delete(part)
    db.commit()
    assert web.get(url(client_id)).json()["expected"] is not None
    db.get(Client, client_id).status = "closed"
    db.commit()
    assert web.get(url(client_id)).json()["expected"] is None
    assert weekly_report.expected(db, client_id) is not None  # дата есть, но при остановке отчет не соберется


def test_month_text_says_the_past_is_recalculated_and_the_sample_percent_is_per_day():
    text, table = nr.sample("month_sample", "shop.example", date(2026, 12, 24))  # ноябрь 30 дней, октябрь 31
    assert "было 44 080, +17" in text.replace("\u00a0", " ") and "ВКонтакте: 8" in text
    parts = {"materials": {"body": {"counts": {"vk": 1}}}}
    for said in nr.month(parts, JAN, date(2027, 2, 2)):
        assert "Числа прошлого месяца пересчитаны, данные на 02.02.2027." in said
