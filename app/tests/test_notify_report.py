"""Недельный отчет в Telegram (Issue #722, B5.9, решение 722, docs/WEEKLY-REPORT.md, раздел 7.2): постановка текста в
очередь при сборке недели, правила чтения в тексте, отправка в окне 10:00-20:00, срок годности, отмены. Поддельный
Telegram, настоящих запросов нет."""
import hashlib
import json
import re
from collections import Counter
from datetime import date, timedelta

import pytest
from notify_support import fail, make_chat, make_user, reload
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError
from test_metrika_collect import make_client
from test_weekly_report import (  # noqa: F401  (фикстуры и помощники)
    COUNTER,
    NOW,
    SEARCH,
    W0,
    W_1,
    build,
    cid,
    clock,
    full,
    goals,
    parts_of,
    put_traffic,
    seed,
)

from echo_api import lead_goals, numbers_summary
from echo_api import telegram_publisher as tp
from echo_api import weekly_report as wr
from echo_api.database import session_factory
from echo_api.models import Client, NotifyReportMessage, WeeklyReportPart
from echo_api.notify import link
from echo_api.notify import report as nr
from echo_api.notify.digest import FOOTER
from echo_api.notify.sender import Runner

KIND = nr.KIND
H10 = NOW  # среда 10:00 по Москве: окно отправки открыто
AFTER = NOW + timedelta(hours=11)  # 21:00 по Москве: окно закрыто
EARLY = NOW - timedelta(hours=4)  # 06:00 по Москве


def client_row(db, cid):
    return db.get(Client, cid)


def tick(db, cid, tg_chat_id=1001, **kw):
    kw.setdefault("kinds", (KIND,))
    return make_chat(db, client_row(db, cid), tg_chat_id, **kw)


def rows(db, chat=None):
    db.expire_all()
    q = select(NotifyReportMessage).order_by(NotifyReportMessage.created_at, NotifyReportMessage.id)
    if chat is not None:
        q = q.where(NotifyReportMessage.chat_id == chat.id)
    return list(db.scalars(q))


def run(tg, at=H10, **kw):
    r = Runner(session_factory(), transport=tg.transport, clock=lambda: at, sleep=lambda s: None,
               monotonic=lambda: 0.0, **kw)
    r.run_once()
    return r.counts


@pytest.fixture
def tgw(db, bot, tg):
    return tg


def built(cid, **kw):
    info = Counter()
    result = wr.build_week(session_factory(), cid, kw.pop("week", W0), kw.pop("late", False), date(2026, 12, 30),
                           info=info, **kw)
    return result, info


# ---- постановка в очередь при сборке -------------------------------------------------------------------------

def test_default_is_off_no_tick_no_rows(db, full):
    tick(db, full, kinds=("published",))  # чат есть, галочки отчета нет
    assert built(full)[0] == "built"
    assert rows(db) == []  # выключено по умолчанию: без галочки ничего не ставится


def test_tick_queues_one_text_with_window_and_expiry(db, full):
    chat = tick(db, full)
    result, info = built(full)
    assert result == "built" and info["queued"] == 1
    (row,) = rows(db, chat)
    assert row.status == "pending" and row.week_start == W0 and row.client_id == full
    assert row.not_before == NOW and row.expires_at == NOW + timedelta(hours=48)  # 10:00 по Москве: сразу
    assert row.text_sha256 and row.attempts == 0


def test_queue_start_moves_to_ten_in_the_morning_or_next_day(db, full):
    assert nr.first_send(EARLY) == NOW  # 06:00 -> 10:00 того же дня
    assert nr.first_send(NOW) == NOW
    assert nr.first_send(AFTER) == NOW + timedelta(days=1)  # 21:00 -> 10:00 следующего дня
    assert not nr.in_window(EARLY) and nr.in_window(NOW) and not nr.in_window(AFTER)
    assert nr.in_window(NOW + timedelta(hours=9, minutes=59)) and not nr.in_window(NOW + timedelta(hours=10))


@pytest.mark.parametrize("change", [
    {"consent": False}, {"paused": True}, {"status": "stopped"}, {"status": "blocked"}, {"status": "unlinked"},
    {"kinds": ()},
])
def test_chat_conditions_without_consent_nothing_is_queued(db, full, change):
    tick(db, full, **change)
    assert built(full)[0] == "built" and rows(db) == []


def test_disabled_person_gets_no_report_in_private_chat(db, full, bot, tg):
    """Вход сотрудника отключили: отчет в его личный Telegram не готовится и не уходит, в группу клиента уходит."""
    person = make_user(db, "olga", role="admin")
    late = tick(db, full, linked_by=person.id)
    assert built(full, week=W_1)[0] == "built" and len(rows(db, late)) == 1  # отчет уже ждал отправки
    person.disabled_at = NOW
    group = tick(db, full, -1002, chat_type="group", linked_by=person.id)
    assert built(full)[0] == "built"
    run(tg)
    assert [call["chat_id"] for call in tg.sent()] == [-1002] and len(rows(db, group)) == 1
    assert [(m.week_start, m.status, m.error) for m in rows(db, late)] == [(W_1, "cancelled", "chat_not_allowed")]


def test_late_week_and_rebuild_do_not_queue_and_rebuild_does_not_repeat(db, full):
    first = tick(db, full)
    assert built(full, late=True)[0] == "built" and rows(db) == []  # собрана позже срока: сообщения нет
    wr.rebuild(session_factory(), client_row(db, full).slug, W0, "проба", today=date(2026, 12, 30))
    assert rows(db) == []  # пересборка сообщения не создает
    # настоящая неделя в срок: одно сообщение, пересборка его не повторяет и новому чату не дает
    assert built(full, week=W_1)[0] == "built"
    (one,) = rows(db, first)
    second = tick(db, full, 1002)  # поставил галочку после сборки
    wr.rebuild(session_factory(), client_row(db, full).slug, W_1, "проба", today=date(2026, 12, 30))
    assert [r.id for r in rows(db, first)] == [one.id] and rows(db, second) == []


def test_rebuild_refreshes_only_the_text_that_still_waits(db, full):
    """Число поправили до 10:00: ждущее сообщение уходит с новым числом, отправленное и чужие не меняются."""
    waits, gone = tick(db, full), tick(db, full, 1002)
    assert built(full, week=W_1)[0] == built(full)[0] == "built"
    db.execute(text("UPDATE notify_report_message SET status = 'sent' WHERE chat_id = :c"), {"c": gone.id})
    db.execute(text("UPDATE site_metric_history SET data = jsonb_set(data, '{impressions}', '300') "
                    "WHERE source = 'search' AND day = '2026-12-27'"))
    other = make_client(db, 7)  # чужой проект и месячный отчет с той же датой тоже ждут отправки
    for client, chat, period in ((other, tick(db, other, 1003), "week"), (full, waits, "month")):
        db.add(NotifyReportMessage(client_id=client, chat_id=chat.id, period=period, week_start=W0, text="чужое",
                                   text_sha256="0" * 64, expires_at=NOW + timedelta(hours=48)))
    db.commit()
    old = {m.id: (m.text, m.rich, m.text_sha256) for m in rows(db)}
    wr.rebuild(session_factory(), client_row(db, full).slug, W0, "проба", today=date(2026, 12, 30))
    after = {m.id: m for m in rows(db)}
    assert after.keys() == old.keys()
    changed = [m for m in after.values() if (m.text, m.rich, m.text_sha256) != old[m.id]]
    assert [(m.chat_id, m.week_start, m.status) for m in changed] == [(waits.id, W0, "pending")]
    assert "Показы в поиске Яндекса: 900" in changed[0].text and "900" in changed[0].rich
    assert "данные на 27.12.2026" in changed[0].text
    assert changed[0].text_sha256 == hashlib.sha256(changed[0].text.encode()).hexdigest()


def test_rebuild_without_numbers_cancels_the_waiting_text(db, full):
    chat = tick(db, full)
    built(full)
    db.execute(text("DELETE FROM site_metric_history"))
    db.commit()
    wr.rebuild(session_factory(), client_row(db, full).slug, W0, "проба", today=date(2026, 12, 30))
    assert [(m.status, m.error) for m in rows(db, chat)] == [("skipped", "no_numbers")]


def test_leads_counted_not_every_day_are_named_plainly(db, cid):
    """Цель-заявка появилась посреди недели: визиты с числом, у заявок понятная причина, а не «неполно: чисел нет»."""
    fp = lead_goals.fingerprint([7])
    db.execute(text("UPDATE site SET lead_goal_ids = '[7]', lead_goals_counter = :c"), {"c": COUNTER})
    seed(db, cid, "goals", W0, date(2026, 12, 29), lambda i: dict(
        goals(10), leads=1 if i > 3 else None, leads_set=fp if i > 3 else None))
    build(cid)
    parts = {k: {"status": p.status, "body": p.body} for k, p in parts_of(db, cid).items()}
    said, table = nr.render(parts, W0), nr.table_of(parts, W0)
    assert "Визиты без роботов (Метрика): 70" in said
    assert "Заявки по отмеченным целям (Метрика): нет данных (посчитаны не за все дни недели)" in said
    assert "<p>Заявки: посчитаны не за все дни недели.</p>" in table
    assert "чисел нет" not in said + table
    assert numbers_summary._report(db, cid)["why"].split(",")[0] == "goals:no_leads"


def test_repeat_enqueue_does_not_duplicate(db, full):
    chat = tick(db, full)
    built(full)
    assert built(full)[0] == "exists"
    f = session_factory()
    with f() as s:  # прямой повтор постановки той же недели: UNIQUE (chat_id, week_start)
        parts = {"header": {"status": "ok", "body": {"site": "https://x.ru"}},
                 "summary_yandex": {"status": "ok", "body": {"sources": [{
                     "key": "search", "week": {"values": {"impressions": 5, "clicks": 1}}, "changes": {}}]}}}
        got = nr.enqueue(s, full, W0, parts, NOW, NOW)
        s.commit()
    assert got["queued"] == 0
    assert len(rows(db, chat)) == 1


def test_two_clients_isolated_each_chat_gets_only_its_own_text(db, full):
    from test_metrika_collect import make_client

    other = make_client(db, n=2, counter=222, url="https://other.example.ru",
                        webmaster_host_id="https:other.example.ru:443", wm_state="VERIFIED")
    seed(db, other, "search", date(2026, 12, 7), date(2026, 12, 29), lambda i: {"impressions": 7, "clicks": 3,
                                                                                  "avg_position": 4.0},
         subject="https:other.example.ru:443")
    c1, c2 = tick(db, full, 1001), tick(db, other, 1002)
    built(full)
    db.expire_all()
    assert [r.chat_id for r in rows(db)] == [c1.id]  # у второго клиента неделя еще не собрана
    wr.build_week(session_factory(), other, W0, False, date(2026, 12, 30))
    got = {r.chat_id: r for r in rows(db)}
    assert set(got) == {c1.id, c2.id}
    assert got[c1.id].client_id == full and got[c2.id].client_id == other
    assert "site1.example.ru" in got[c1.id].text and "other.example.ru" not in got[c1.id].text
    assert "other.example.ru" in got[c2.id].text and "site1.example.ru" not in got[c2.id].text


def test_one_telegram_chat_two_projects_each_text_names_its_site(db, full):
    from test_metrika_collect import make_client

    other = make_client(db, n=2, counter=222, url="https://other.example.ru",
                        webmaster_host_id="https:other.example.ru:443", wm_state="VERIFIED")
    seed(db, other, "search", date(2026, 12, 7), date(2026, 12, 29), lambda i: SEARCH,
         subject="https:other.example.ru:443")
    a, b = tick(db, full, 555), tick(db, other, 555)  # один Telegram-чат привязан к двум проектам
    built(full)
    wr.build_week(session_factory(), other, W0, False, date(2026, 12, 30))
    texts = {r.chat_id: r.text for r in rows(db)}
    assert "Сайт: site1.example.ru" in texts[a.id] and "Сайт: other.example.ru" in texts[b.id]
    for row in rows(db):  # и ссылка каждого ведет на неделю своего проекта, в тексте и в таблице
        mine, foreign = (full, other) if row.chat_id == a.id else (other, full)
        page = "https://app.echo-ai.tech/analytics/weeks/2026-12-21?project=%s" % mine
        assert links(row.text) == links(row.rich) == [page]
        assert str(foreign) not in row.text + row.rich


def links(said):
    return re.findall(r"https?://[^\s\"<]+", said)


def test_link_promises_nothing_and_fits_the_limit(db, full):
    """Отчет в группе читают и люди без кабинета: рядом со ссылкой сказано, кому она откроется. Место: перед отпиской."""
    chat = tick(db, full, -1002, chat_type="group")
    built(full)
    (row,) = rows(db, chat)
    assert row.text.split("\n")[-2] == "%s: %s" % (nr.OPEN, nr.week_url(full, W0)) and "если у вас есть доступ" in nr.OPEN
    assert "если у вас есть доступ к этому сайту" in row.rich.split("<a href=")[1]
    assert nr.tg_len(row.text) <= nr.TEXT_LIMIT


def test_rebuild_keeps_the_link_of_its_week(db, full):
    chat = tick(db, full)
    built(full)
    wr.rebuild(session_factory(), client_row(db, full).slug, W0, "проба", today=date(2026, 12, 30))
    (row,) = rows(db, chat)
    assert links(row.text) == links(row.rich) == [nr.week_url(full, W0)]


def test_no_https_cabinet_no_link(db, full, monkeypatch):
    monkeypatch.setenv("ECHO_APP_ORIGIN", "http://localhost:5173")
    chat = tick(db, full)
    built(full)
    (row,) = rows(db, chat)
    assert row.status == "pending" and links(row.text) == links(row.rich) == [] and nr.OPEN not in row.text


def test_sample_has_no_link():
    """Недели с вымышленными числами в кабинете нет: вести некуда."""
    for period in ("week_sample", "month_sample"):
        assert links("".join(nr.sample(period, "example.ru", date(2026, 12, 30)))) == []


def test_queue_failure_does_not_cancel_the_report(db, full, monkeypatch, caplog):
    tick(db, full)
    monkeypatch.setattr(nr, "render", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("секрет 123")))
    result, info = built(full)
    assert result == "built" and info["queue_error"] == 1
    assert "header" in parts_of(db, full) and rows(db) == []  # отчет есть, сообщения нет
    assert "секрет" not in caplog.text and "RuntimeError" in caplog.text  # в журнал только класс ошибки


def test_concurrent_chat_change_retries_the_whole_week_instead_of_losing_the_message(db, full, monkeypatch):
    from sqlalchemy.exc import DBAPIError

    class Orig(Exception):
        sqlstate = "40001"

    def boom(*a, **k):
        raise DBAPIError("INSERT", {}, Orig())

    tick(db, full)
    monkeypatch.setattr(nr, "enqueue", boom)
    assert built(full)[0] == "exists" and parts_of(db, full) == {}  # ничего не сохранено, следующий запуск повторит
    monkeypatch.undo()
    monkeypatch.setattr(wr, "_moment", lambda: NOW)
    assert built(full)[0] == "built" and len(rows(db)) == 1


def test_busy_chat_row_delays_the_week_instead_of_losing_the_message(db, full, monkeypatch):
    """Строку чата держит другой дольше тайм-аута запроса: готовый отчет без сообщения сам не исправился бы."""
    tick(db, full)
    real = wr._locked

    def locked(s, client_id):
        got = real(s, client_id)
        s.execute(text("SET LOCAL statement_timeout = '300ms'"))
        return got

    with monkeypatch.context() as m:
        m.setattr(wr, "_locked", locked)
        with session_factory()() as other:
            other.execute(text("SELECT 1 FROM notify_chat FOR UPDATE"))
            with pytest.raises(DBAPIError):
                built(full)
    assert parts_of(db, full) == {}
    assert built(full)[0] == "built" and len(rows(db)) == 1


def test_no_numbers_at_all_gives_skipped_row_not_an_empty_message(db, cid):
    chat = tick(db, cid)  # у клиента нет ни одного дня чисел
    seed(db, cid, "search", date(2026, 12, 7), date(2026, 12, 29), lambda i: None)
    built(cid)
    (row,) = rows(db, chat)
    assert row.status == "skipped" and row.error == "no_numbers" and row.text == ""


# ---- текст: правила чтения ------------------------------------------------------------------------------------

def text_of(db, chat):
    (row,) = rows(db, chat)
    return row.text


def test_text_has_whole_site_labels_numbers_percent_and_footer(db, full):
    build(full, W_1, late=True)  # прошлый отчет был: о пересчете его чисел говорим
    chat = tick(db, full)
    built(full)
    t = text_of(db, chat)
    assert t.startswith("Echo AI: отчет за неделю с 21.12 по 27.12.2026")
    assert "Сайт: site1.example.ru" in t and "по всему сайту, не только по нашим статьям" in t
    assert "Показы в поиске Яндекса: 700, было 700, без изменений" in t
    assert "Клики из поиска Яндекса: 70, было 70, без изменений" in t
    assert "Визиты без роботов (Метрика): 350, было 350, без изменений" in t
    assert "Заявки по отмеченным целям (Метрика): цели для заявок не отмечены в кабинете" in t
    assert "Наши статьи Echo AI: вышло за неделю 0, всего 0" in t
    assert "Числа прошлой недели пересчитаны и могут отличаться от прошлого отчета, данные на 27.12.2026" in t  # день данных, не день сборки (30.12)
    assert t.endswith(FOOTER)
    assert nr.tg_len(t) <= nr.TEXT_LIMIT and "ё" not in t


def test_first_report_does_not_speak_about_a_previous_one(db, full):
    chat = tick(db, full)
    db.add(WeeklyReportPart(client_id=full, week_start=W_1, part="header", google=False, status="skipped", body={},
                            rules_version=1, built_at=NOW, late=False))  # заглушку клиент отчетом не получал
    db.commit()
    built(full)
    (row,) = rows(db, chat)
    for said in (row.text, row.rich):
        assert "Это первый недельный отчет, данные на 27.12.2026." in said and "пересчитаны" not in said


def test_percent_only_with_enough_base_else_was_and_became(db, cid):
    chat = tick(db, cid)
    seed(db, cid, "search", date(2026, 12, 7), date(2026, 12, 13), lambda i: SEARCH)  # прошлая-прошлая неделя
    seed(db, cid, "search", date(2026, 12, 14), date(2026, 12, 20), lambda i: {"impressions": 10, "clicks": 1,
                                                                              "avg_position": 5.0})  # было 70 и 7
    seed(db, cid, "search", date(2026, 12, 21), date(2026, 12, 27), lambda i: {"impressions": 30, "clicks": 4,
                                                                              "avg_position": 5.0})  # стало 210 и 28
    seed(db, cid, "goals", date(2026, 12, 7), date(2026, 12, 29), lambda i: goals(50))
    built(cid)
    t = text_of(db, chat)
    assert "Показы в поиске Яндекса: 210, было 70 (мало для процентов)" in t  # 70 < 100
    assert "Клики из поиска Яндекса: 28, было 7 (мало для процентов)" in t  # 7 < 20
    assert "%" not in t.split("Показы")[1].split("Визиты")[0]


def test_percent_is_shown_with_signed_value(db, cid):
    chat = tick(db, cid)
    seed(db, cid, "search", date(2026, 12, 14), date(2026, 12, 20), lambda i: {"impressions": 100, "clicks": 10,
                                                                              "avg_position": 5.0})
    seed(db, cid, "search", date(2026, 12, 21), date(2026, 12, 27), lambda i: {"impressions": 120, "clicks": 9,
                                                                              "avg_position": 5.0})
    seed(db, cid, "goals", date(2026, 12, 14), date(2026, 12, 29), lambda i: goals(50))
    built(cid)
    t = text_of(db, chat)
    assert "Показы в поиске Яндекса: 840, было 700, +20 %" in t
    assert "Клики из поиска Яндекса: 63, было 70, -10 %" in t


def test_missing_day_gives_words_not_a_partial_sum(db, cid):
    chat = tick(db, cid)
    seed(db, cid, "search", date(2026, 12, 7), date(2026, 12, 29), lambda i: SEARCH, skip={date(2026, 12, 24)})
    seed(db, cid, "goals", date(2026, 12, 7), date(2026, 12, 29), lambda i: goals(50))
    built(cid)
    t = text_of(db, chat)
    assert "Показы в поиске Яндекса: нет данных (неполно: не хватает данных за дни недели)" in t
    assert "Клики из поиска Яндекса: нет данных (неполно: не хватает данных за дни недели)" in t
    assert "Визиты без роботов (Метрика): 350" in t  # другой источник собран целиком


def test_closed_source_says_no_data_in_words(db, cid):
    chat = tick(db, cid)
    seed(db, cid, "goals", date(2026, 12, 7), date(2026, 12, 29), lambda i: goals(50))
    db.execute(text("UPDATE site SET webmaster_host_id = NULL WHERE client_id = :c"), {"c": cid})
    db.commit()
    built(cid)
    t = text_of(db, chat)
    assert "Яндекс, показы и клики: нет данных (сайт не выбран в кабинете)" in t
    assert "Визиты без роботов (Метрика): 350" in t


def test_text_never_carries_start_position_queries_pages_or_google_numbers(db, full):
    from echo_api.models import SiteMetricHistory

    for source, val in (("google_search", {"impressions": 123456, "clicks": 7654, "ctr": 6.2, "avg_position": 3.1}),
                        ("google_traffic", {"sessions": 424242})):
        seed(db, full, source, date(2026, 12, 7), date(2026, 12, 29), lambda i, v=val: v, subject="sc-domain:x.ru")
    chat = tick(db, full)
    built(full)
    t = text_of(db, chat).replace(nr.week_url(full, W0), "")  # кроме страницы отчета в кабинете
    for bad in ("123456", "7654", "424242", "с начала", "позици", "запрос", "http", "avg", "CTR"):
        assert bad.lower() not in t.lower(), bad
    assert SiteMetricHistory  # Google в таблице есть, в тексте только строка «Google: в кабинете» или ничего


def test_google_line_only_when_google_has_numbers_and_never_a_number():
    base = {"header": {"body": {"site": "https://x.ru"}},
            "summary_yandex": {"status": "ok", "body": {"sources": [
                {"key": "search", "status": "ok", "week": {"values": {"impressions": 500, "clicks": 50}},
                 "changes": {"impressions": {"now": 500, "before": 400, "pct": 25.0, "reason": None},
                             "clicks": {"now": 50, "before": 40, "pct": 25.0, "reason": None}}}]}},
            "summary_google": {"status": "ok", "body": {"sources": [
                {"key": "google_search", "week": {"values": {"impressions": 99999, "clicks": 8888}}}]}}}
    t = nr.render(base, W0, date(2026, 12, 30))
    assert "Google: в кабинете" in t and "99999" not in t and "99 999" not in t and "8888" not in t
    base["summary_google"]["status"] = "no_data"
    assert "Google" not in nr.render(base, W0, date(2026, 12, 30))
    assert "+25 %" in t and "было 400" in t


def test_pct_below_rounding_is_no_change():
    assert nr._pct(0.04) == "без изменений" and nr._pct(-0.04) == "без изменений"
    assert nr._pct(0.05) == "+0,1 %" and nr._pct(-12.0) == "-12 %"


def test_render_says_data_day_not_the_build_day():
    parts = {"header": {"body": {"site": "https://x.ru"}},
             "summary_yandex": {"status": "ok", "body": {"sources": [
                 {"key": "search", "status": "ok", "week": {"values": {"impressions": 5, "clicks": 1}},
                  "changes": {}}]}}}
    assert "данные на 27.12.2026" in nr.render(parts, W0, date(2026, 12, 27))
    assert "данные на" not in nr.render(parts, W0, None)


def test_render_returns_none_when_nothing_to_say():
    parts = {"header": {"body": {"site": "https://x.ru"}},
             "summary_yandex": {"status": "no_data", "body": {"sources": [
                 {"key": "search", "status": "no_data", "reason": "days_missing",
                  "week": {"values": {"impressions": None, "clicks": None}}}]}}}
    assert nr.render(parts, W0, None) is None


def test_site_host_is_cleaned_from_control_and_bidi_chars():
    parts = {"header": {"body": {"site": "https://bad‮\nhost.ru/path?x=1"}},
             "summary_yandex": {"status": "ok", "body": {"sources": [
                 {"key": "search", "status": "ok", "week": {"values": {"impressions": 5, "clicks": 1}},
                  "changes": {}}]}}}
    t = nr.render(parts, W0, None)
    assert "‮" not in t and "path" not in t and "x=1" not in t


# ---- отправка ---------------------------------------------------------------------------------------------------

@pytest.fixture
def queued(db, full):
    chat = tick(db, full)
    built(full)
    (row,) = rows(db, chat)
    return chat, row


def test_sent_in_window_once_and_not_again(db, tgw, queued):
    chat, row = queued
    c = run(tgw)
    assert c["rpt_sent"] == 1
    body = [b for b in tgw.sent() if b["chat_id"] == 1001]
    assert len(body) == 1 and body[0]["rich_message"] == {"html": row.rich}
    assert body[0]["chat_id"] == 1001
    got = rows(db, chat)[0]
    assert got.status == "sent" and got.tg_message_id and got.attempts == 1
    tgw.calls.clear()
    run(tgw, H10 + timedelta(minutes=5))
    assert tgw.sent() == []  # вторая отправка той же недели невозможна


def test_not_sent_outside_window_until_next_ten(db, tgw, queued):
    chat, row = queued
    assert run(tgw, EARLY)["rpt_outside_window"] == 1 and tgw.sent() == []
    assert run(tgw, AFTER)["rpt_outside_window"] == 1 and tgw.sent() == []  # 21:00: ночью не пишем
    assert rows(db, chat)[0].status == "pending"
    run(tgw, NOW + timedelta(days=1))  # четверг 10:00, до срока годности 48 часов
    assert rows(db, chat)[0].status == "sent"


def test_expired_after_48_hours_is_cancelled_not_sent(db, tgw, queued):
    chat, row = queued
    c = run(tgw, NOW + timedelta(hours=48, minutes=1))
    assert c["rpt_expired"] == 1 and tgw.sent() == []
    got = rows(db, chat)[0]
    assert got.status == "cancelled" and got.error == "expired"


def test_pause_unlink_untick_and_block_cancel_pending(db, tgw, queued):
    chat, row = queued
    with session_factory()() as s, s.begin():
        link.cancel_pending(s, [chat.id], "paused")
    assert rows(db, chat)[0].status == "cancelled" and rows(db, chat)[0].error == "paused"
    run(tgw)
    assert tgw.sent() == []


def test_unticked_between_queue_and_send_is_cancelled_at_claim(db, tgw, queued):
    chat, row = queued
    db.execute(text("UPDATE notify_chat SET kinds = '{published}' WHERE id = :i"), {"i": chat.id})
    db.commit()
    c = run(tgw)
    assert tgw.sent() == [] and c["rpt_cancelled"] == 1
    assert rows(db, chat)[0].status == "cancelled" and rows(db, chat)[0].error == "chat_not_allowed"


@pytest.mark.parametrize("sql", [
    "UPDATE notify_chat SET paused_at = now()", "UPDATE notify_chat SET consent_at = NULL",
    "UPDATE notify_chat SET status = 'stopped'", "UPDATE notify_chat SET status = 'unlinked'",
])
def test_claim_checks_chat_conditions_in_the_same_update(db, tgw, queued, sql):
    chat, row = queued
    db.execute(text(sql))
    db.commit()
    run(tgw)
    assert tgw.sent() == [] and rows(db, chat)[0].status == "cancelled"


@pytest.mark.parametrize("state", ["overdue", "approved", "closed"])
def test_service_hold_cancels_the_report(db, tgw, queued, state):
    from test_service_hold import hold

    chat, row = queued
    hold(db, row.client_id, state, H10)
    c = run(tgw)
    assert tgw.sent() == [] and c["rpt_service_hold"] == 1
    got = rows(db, chat)[0]
    assert got.status == "cancelled" and got.error == "service_hold"


def test_held_client_week_is_not_built_and_nothing_is_queued(db, full):
    from test_service_hold import hold

    tick(db, full)
    hold(db, full, "closed", NOW)
    assert built(full)[0] == "held" and rows(db) == []


def test_unknown_outcome_is_not_retried(db, tgw, queued):
    chat, row = queued
    tgw.on("sendRichMessage", (502, b"bad gateway"))
    run(tgw)
    assert rows(db, chat)[0].status == "unknown"
    tgw.calls.clear()
    run(tgw, H10 + timedelta(minutes=5))
    assert tgw.sent() == []


def test_429_retries_later_and_is_not_limited_by_attempts(db, tgw, queued):
    chat, row = queued
    tgw.on("sendRichMessage", fail(429, "Too Many Requests", retry_after=30))
    c = run(tgw)
    assert c["rpt_retry_rate_limited"] == 1
    got = rows(db, chat)[0]
    assert got.status == "pending" and got.not_before == H10 + timedelta(seconds=30) and got.attempts == 1
    run(tgw, H10 + timedelta(seconds=10))  # пауза не вышла
    assert rows(db, chat)[0].attempts == 1
    run(tgw, H10 + timedelta(minutes=2))
    assert rows(db, chat)[0].status == "sent"


def test_first_report_is_first_for_its_own_client_and_by_week(db, full):
    other = make_client(db, 2)
    for client, week in ((other, W_1), (full, W0 + timedelta(days=7))):  # чужой отчет и более поздняя неделя
        db.add(WeeklyReportPart(client_id=client, week_start=week, part="header", google=False, status="ok", body={},
                                rules_version=1, built_at=NOW, late=False))
    db.commit()
    built(full)
    assert parts_of(db, full)["header"].body["first"] is True
    assert "recalculated" not in [n["code"] for n in parts_of(db, full)["notes"].body["notes"]]


def test_second_report_speaks_about_recalculated_numbers(db, full):
    build(full, W_1, late=True)
    chat = tick(db, full)
    built(full)
    (row,) = rows(db, chat)
    assert "Числа прошлой недели пересчитаны, данные на 27.12.2026." in row.rich
    assert parts_of(db, full)["header"].body["first"] is False
    assert "recalculated" in [n["code"] for n in parts_of(db, full)["notes"].body["notes"]]


def limited_chats(tgw, *chats):
    """Telegram отвечает 429 только этим чатам, остальным принимает."""
    real, asked = tgw.transport, []

    def transport(path, body, content_type=None):
        if path.endswith(("sendMessage", "sendRichMessage")):
            asked.append(json.loads(body)["chat_id"])
            if asked[-1] in chats:
                tgw.on(path.rsplit("/", 1)[-1], fail(429, "Too Many Requests", retry_after=1))
        return real(path, body, content_type)

    tgw.transport = transport
    return asked


def test_429_of_one_chat_does_not_hold_the_others(db, full, tgw):
    for i in range(3):
        tick(db, full, 1001 + i)
    built(full)
    asked = limited_chats(tgw, 1001)
    c = run(tgw)
    assert sorted(asked) == [1001, 1002, 1003] and (c["rpt_sent"], c["rpt_retry_rate_limited"]) == (2, 1)
    assert sorted(r.status for r in rows(db)) == ["pending", "sent", "sent"]


def test_two_chats_with_constant_429_do_not_starve_the_third(db, full, tgw):
    for i in range(3):
        tick(db, full, 1001 + i)
    built(full)
    db.execute(text("UPDATE notify_report_message m SET created_at = m.created_at + (c.tg_chat_id - 1001) * "
                    "interval '1 second', attempts = CASE WHEN c.tg_chat_id = 1003 THEN 1 ELSE 4 END, "
                    "error = 'rate_limited' FROM notify_chat c WHERE c.id = m.chat_id"))
    db.commit()
    asked = limited_chats(tgw, 1001, 1002)
    assert run(tgw)["rpt_sent"] == 1 and asked == [1003, 1001, 1002]


def test_lost_connection_stops_the_run_at_once(db, full, tgw):
    for i in range(3):
        tick(db, full, 1001 + i)
    built(full)
    real, asked = tgw.transport, []

    def transport(path, body, content_type=None):
        if path.endswith(("sendMessage", "sendRichMessage")):
            asked.append(path)
            raise tp.NotSent("OSError")
        return real(path, body, content_type)

    tgw.transport = transport
    assert run(tgw)["rpt_sent"] == 0 and len(asked) == 1  # пропуск одного чата только для 429


def test_second_429_is_a_common_limit_and_these_chats_go_last_next_time(db, full, tgw):
    for i in range(4):
        tick(db, full, 1001 + i)
    built(full)
    db.execute(text("UPDATE notify_report_message m SET created_at = m.created_at + (c.tg_chat_id - 1001) * "
                    "interval '1 second' FROM notify_chat c WHERE c.id = m.chat_id"))
    db.commit()
    asked = limited_chats(tgw, 1001, 1002)
    assert run(tgw)["rpt_sent"] == 0 and asked == [1001, 1002]  # второй отказ останавливает прогон
    asked.clear()
    assert run(tgw, H10 + timedelta(minutes=5))["rpt_sent"] == 2 and asked == [1003, 1004, 1001, 1002]


def test_short_connection_failure_does_not_lose_the_report(db, tgw, queued):
    """Сбой связи дольше трех прогонов: строка остается pending, пока не вышел срок годности (у отчета нет другой
    попытки: следующего выпуска недели не будет), и уходит, когда связь вернулась."""
    chat, row = queued
    tgw.on("sendRichMessage", *[tp.NotSent("OSError") for _ in range(5)])
    at = H10
    for n in range(1, 6):
        run(tgw, at)
        got = rows(db, chat)[0]
        assert (got.status, got.attempts, got.error) == ("pending", n, "no_connection")
        at += timedelta(minutes=5)
    run(tgw, at)  # связь вернулась
    assert rows(db, chat)[0].status == "sent" and rows(db, chat)[0].attempts == 6


def test_revoked_token_keeps_the_report_until_expiry(db, tgw, queued):
    chat, row = queued
    tgw.on("sendRichMessage", *[fail(401, "Unauthorized") for _ in range(4)])
    at = H10
    for n in range(1, 5):
        c = run(tgw, at)
        got = rows(db, chat)[0]
        assert (got.status, got.attempts, got.error) == ("pending", n, "unauthorized")
        assert c["rpt_unauthorized"] == 1
        at += timedelta(minutes=31)  # пауза 30 минут после 401
    run(tgw, at)  # владелец заменил токен
    assert rows(db, chat)[0].status == "sent"


def test_persistent_failure_ends_at_expiry_not_by_attempts(db, tgw, queued):
    chat, row = queued
    tgw.on("sendRichMessage", *[tp.NotSent("OSError") for _ in range(10)])
    run(tgw, H10)
    assert rows(db, chat)[0].status == "pending"
    c = run(tgw, NOW + timedelta(hours=48, minutes=1))  # срок годности вышел: отмена, а не failed
    got = rows(db, chat)[0]
    assert c["rpt_expired"] == 1 and got.status == "cancelled" and got.error == "expired"


def test_run_limit_is_shared_between_digests_and_reports(db, tgw, queued):
    from notify_support import make_published

    chat, row = queued
    tick(db, row.client_id, 1002, kinds=("published",))  # сводка в один Telegram-чат, отчет в другой
    make_published(db, client_row(db, row.client_id), "Как выбрать кухню", H10 - timedelta(hours=3))
    c = run(tgw, max_per_run=1)
    assert len(tgw.sent()) == 1 and c["sent"] + c["rpt_sent"] == 1 and c["rpt_run_limit"] + c["run_limit"] >= 1


def test_bot_removed_blocks_chat_and_cancels_other_pending_reports(db, tgw, queued):
    chat, row = queued
    tgw.on("sendRichMessage", fail(403, "Forbidden: bot was kicked from the group chat"))
    c = run(tgw)
    assert c["rpt_blocked"] == 1
    assert rows(db, chat)[0].status == "cancelled" and rows(db, chat)[0].error == "bot_removed"
    assert reload(db, chat).status == "blocked"


def test_stale_sending_becomes_unknown(db, tgw, queued):
    chat, row = queued
    db.execute(text("UPDATE notify_report_message SET status = 'sending', send_started_at = :t"),
               {"t": H10 - timedelta(minutes=30)})
    db.commit()
    c = run(tgw)
    assert c["rpt_stale_to_unknown"] == 1 and rows(db, chat)[0].status == "unknown" and tgw.sent() == []


def test_429_on_digest_stops_the_run_before_the_report(db, tgw, queued):
    from notify_support import make_published

    chat, row = queued
    db.execute(text("UPDATE notify_chat SET kinds = '{published,weekly_report}'"))
    db.commit()
    make_published(db, client_row(db, row.client_id), "Как выбрать кухню", H10 - timedelta(hours=3))
    tgw.on("sendMessage", fail(429, "Too Many Requests", retry_after=60))
    run(tgw)
    assert len(tgw.sent()) == 1 and rows(db, chat)[0].status == "pending" and rows(db, chat)[0].attempts == 0


def test_digest_and_report_to_the_same_telegram_chat_go_in_different_runs(db, tgw, queued):
    from notify_support import make_published

    chat, row = queued
    db.execute(text("UPDATE notify_chat SET kinds = '{published,weekly_report}', frequency = 'daily1'"))
    db.commit()
    make_published(db, client_row(db, row.client_id), "Как выбрать кухню", H10 - timedelta(hours=3))
    run(tgw)
    assert len(tgw.sent()) == 1  # в один Telegram-чат за прогон одно сообщение (сводка), отчет ждет
    run(tgw, H10 + timedelta(minutes=5))
    assert len(tgw.sent()) == 2 and rows(db, chat)[0].status == "sent"


def test_digest_chat_without_digest_kinds_creates_no_digest_slots(db, tgw, queued):
    chat, row = queued  # у чата только weekly_report
    c = run(tgw)
    assert not any(k.startswith("slot_") for k in c) and c["rpt_sent"] == 1


def test_digest_not_sent_when_digest_kinds_were_removed(db, tgw, queued):
    from notify_support import messages

    chat, row = queued
    # в очереди сводок осталась строка, а у чата теперь только отчет: она отменяется, а не уходит
    from echo_api.models import NotifyMessage

    db.add(NotifyMessage(client_id=chat.client_id, chat_id=chat.id, slot_at=H10 - timedelta(hours=1),
                         window_from=H10 - timedelta(days=1), window_to=H10 - timedelta(hours=1), text="Сводка",
                         text_sha256="0" * 64, status="pending"))
    db.commit()
    run(tgw)
    assert [m.status for m in messages(db, chat)] == ["cancelled"]
    assert [b["rich_message"]["html"] for b in tgw.sent()] == [row.rich]


def test_old_report_rows_are_deleted_after_history_days(db, tgw, queued):
    chat, row = queued
    db.execute(text("UPDATE notify_report_message SET created_at = :t, status = 'sent'"),
               {"t": H10 - timedelta(days=1200)})
    db.commit()
    assert run(tgw)["rpt_deleted"] == 1 and rows(db) == []


# ---- вид чата и кабинет -------------------------------------------------------------------------------------------

def test_check_constraint_accepts_the_kind_and_rejects_unknown(db, full):
    chat = tick(db, full)
    with pytest.raises(Exception):
        db.execute(text("UPDATE notify_chat SET kinds = '{published,zzz}' WHERE id = :i"), {"i": chat.id})
        db.commit()
    db.rollback()


def test_delete_client_cascades_to_report_messages(db, queued):
    chat, row = queued
    db.execute(text("DELETE FROM client WHERE id = :c"), {"c": row.client_id})
    db.commit()
    assert db.scalar(select(func.count()).select_from(NotifyReportMessage)) == 0


# ---- строка sent= в echo-ctl numbers -------------------------------------------------------------------------------

def sent_code(db, cid, today=date(2026, 12, 30)):
    db.expire_all()
    return numbers_summary._report_sent(db, cid, today)


def test_numbers_sent_code_no_chat_no_bot_ok_expired(db, full, tg):
    wr.build_week(session_factory(), full, W0, False, date(2026, 12, 30))
    assert sent_code(db, full) == "no_chat"
    chat = tick(db, full)
    wr.rebuild(session_factory(), client_row(db, full).slug, W0, "проба", today=date(2026, 12, 30))
    db.execute(text("DELETE FROM notify_report_message"))
    db.commit()
    # строка поставлена, бот не настроен: no_bot
    with session_factory()() as s:
        nr.enqueue(s, full, W0, {"header": {"body": {"site": "https://x.ru"}},
                                 "summary_yandex": {"status": "ok", "body": {"sources": [
                                     {"key": "search", "status": "ok", "changes": {},
                                      "week": {"values": {"impressions": 5, "clicks": 1}}}]}}}, NOW, NOW)
        s.commit()
    assert sent_code(db, full) == "no_bot"
    from notify_support import configure_bot

    configure_bot(db, tg)
    assert sent_code(db, full) == "queued"
    run(tg)
    assert sent_code(db, full) == "ok"
    db.execute(text("UPDATE notify_report_message SET status = 'cancelled', error = 'expired'"))
    db.commit()
    assert sent_code(db, full) == "expired"
    assert chat.id


def test_deleting_chat_row_is_possible_and_clears_reports(db, queued):
    chat, row = queued
    db.execute(text("DELETE FROM notify_chat WHERE id = :i"), {"i": chat.id})
    db.commit()
    assert rows(db) == []
