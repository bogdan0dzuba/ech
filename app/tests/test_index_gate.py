"""Калитка выпуска по индексации (Issue #609, B7.16, решение 147): расчет по состоянию статей в поиске
Яндекса, оповещение команде, админка. Публикатор не останавливается: паузу ставит человек (решение 35)."""
from collections import Counter
from datetime import UTC, datetime, timedelta

import pytest
from helpers import ORIGIN, sign_in
from sqlalchemy import select, text
from test_admin_ai_keys import client_user, staff_user
from test_publisher import new_article, pub

from echo_api import article_results as ar
from echo_api import index_gate as ig
from echo_api.database import session_factory
from echo_api.models import Article, ArticleResult, Client, Connection, IndexGate, PlatformAuditLog, Site

H = {"Origin": ORIGIN}
AT = datetime(2026, 12, 16, 3, 0, tzinfo=UTC)
TODAY = AT.date()


@pytest.fixture(autouse=True)
def frozen_now(monkeypatch):
    """Часы калитки стоят на AT: даты статей заданы от AT, а настройка и пересчет берут now(). Без этого после
    смены суток UTC тест «моложе 14 дней» сдвигался на день и CI main краснел."""
    monkeypatch.setattr(ig, "now", lambda: AT)


@pytest.fixture
def admin(web, gw, monkeypatch):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    return web


@pytest.fixture
def cid(admin, db):
    cid = db.scalar(select(Connection.client_id).where(Connection.provider == "yandex"))
    db.add(Site(client_id=cid, url="https://example.ru", engine="wordpress"))
    db.commit()
    return cid


def article(db, cid, n, age_days, state="in_search", checked=AT, withdrawn=False):
    """Статья, вышедшая на сайт age_days дней назад, с состоянием в поиске Яндекса (None: состояния нет)."""
    aid = new_article(db, cid, slug="st-%d" % n)
    row = pub(db, aid)
    day = TODAY - timedelta(days=age_days)
    row.status, row.url = "published", "https://example.ru/st-%d/" % n
    row.published_at = datetime(day.year, day.month, day.day, 9, 0, tzinfo=UTC)
    if withdrawn:
        db.get(Article, aid).withdrawn_at = AT
    if state is not None:
        db.add(ArticleResult(publication_id=row.id, source=ar.SOURCE_INDEX, span="index", client_id=cid,
                             subject="https:example.ru:443", status="ok", state=state, fetched_at=checked,
                             attempted_at=checked))
    db.commit()
    return row.id


def many(db, cid, total, indexed, age=20, start=0):
    for n in range(start, start + total):
        article(db, cid, n, age + (n - start) % 5, "in_search" if n - start < indexed else "not_in_search")


def enable(db, cid, **kw):
    ig.configure(db, cid, enabled=True, min_share=kw.get("min_share"), min_pages=kw.get("min_pages"), user_id=None)
    db.commit()


class Sent:
    def __init__(self, ok=True):
        self.ok, self.texts = ok, []

    def __call__(self, message):
        self.texts.append(message)
        return self.ok


def run(sent=None, at=AT):
    return ig.run(session_factory(), send=sent if sent is not None else Sent(), at=at)


def gate(db, cid):
    db.expire_all()
    return db.get(IndexGate, cid)


# ---- включена у всех с работающим Яндексом (Issue #1569, п. 2) ------------------------------------------------------

def test_nightly_run_turns_the_gate_on_and_alerts(db, cid):
    many(db, cid, 20, 0)
    sent = Sent()
    assert run(sent) == Counter(closed=1, alert_sent=1)
    assert len(sent.texts) == 1 and gate(db, cid).enabled is True and gate(db, cid).updated_by is None
    assert run(sent) == Counter(closed=1) and len(sent.texts) == 1  # завтра то же состояние: молчим


def test_gate_switched_off_by_a_person_stays_off(admin, db, cid):
    many(db, cid, 20, 0)
    assert admin.put(url(cid), json={"enabled": False}, headers=H).status_code == 200
    sent = Sent()
    assert run(sent) == Counter() and sent.texts == [] and gate(db, cid).enabled is False


def test_gate_is_not_created_without_working_yandex(db, cid):
    many(db, cid, 20, 0)
    db.execute(text("UPDATE connection SET status = 'needs_action' WHERE client_id = :c AND provider = 'yandex'"),
               {"c": cid})
    db.commit()
    assert run() == Counter() and gate(db, cid) is None


@pytest.mark.parametrize("column", ["test", "archived_at"])
def test_test_and_archived_projects_are_silent(db, cid, column):
    """Включенная вручную калитка и поставленное оповещение тоже: чат команды не место для тестов."""
    many(db, cid, 20, 0)
    db.execute(text("UPDATE client SET %s = %s WHERE id = :c" % (column, "true" if column == "test" else "now()")),
               {"c": cid})
    db.commit()
    sent = Sent()
    assert run(sent) == Counter() and gate(db, cid) is None
    enable(db, cid)
    assert gate(db, cid).alert_pending is True
    assert ig.view(db, cid)["silent"] is True  # экран говорит, что расчета и сообщений не будет
    assert run(sent) == Counter() and sent.texts == []


def test_hidden_project_is_silent(db, cid, monkeypatch):
    many(db, cid, 20, 0)
    monkeypatch.setattr(ig.hidden_projects, "ids", lambda _db: {cid})
    sent = Sent()
    assert run(sent) == Counter() and sent.texts == []


def test_unissued_project_is_silent(db, cid, monkeypatch):
    """Проект готовят и еще не выдали клиенту."""
    many(db, cid, 20, 0)
    monkeypatch.setattr(ig.domain_moves, "unissued_ids", lambda _db: {cid: "pending"})
    sent = Sent()
    assert run(sent) == Counter() and sent.texts == []


def test_google_alone_does_not_turn_the_gate_on(db, cid):
    many(db, cid, 20, 0)
    db.execute(text("DELETE FROM connection WHERE client_id = :c AND provider = 'google'"), {"c": cid})
    db.execute(text("UPDATE connection SET provider = 'google' WHERE client_id = :c AND provider = 'yandex'"),
               {"c": cid})
    db.commit()
    assert run() == Counter() and gate(db, cid) is None


def test_person_switches_off_during_the_run(db, cid, monkeypatch):
    """Человек выключил калитку, пока проход собирал список: его выбор остается, сбоя нет."""
    many(db, cid, 20, 0)

    def meanwhile(_db):
        with session_factory()() as other:
            ig.configure(other, cid, enabled=False, min_share=None, min_pages=None, user_id=None)
            other.commit()
        return set()

    monkeypatch.setattr(ig, "silent_ids", meanwhile)
    sent = Sent()
    assert run(sent) == Counter() and sent.texts == [] and gate(db, cid).enabled is False


def test_alert_is_a_table_with_the_site_and_own_link(db, cid, monkeypatch):
    monkeypatch.setattr(ig.alert_sites, "client_link",
                        lambda c, page="": "https://app.test/admin/clients/%s%s" % (c, page))
    many(db, cid, 20, 5)
    sent = Sent()
    run(sent)
    said = sent.texts[0]
    link = "https://app.test/admin/clients/%s/search" % cid
    assert said.startswith("Яндекс не берет новые статьи в поиск\n\nexample.ru\n")
    assert "- В поиске: 5 из 20 последних статей старше 14 дней (25%)." in said and link in said
    assert "<h4>example.ru</h4><table" in said.rich
    assert '<a href="%s">Открыть example.ru в кабинете</a>' % link in said.rich
    assert db.get(Client, cid).slug not in said and "st-1" not in said  # ни кода проекта, ни адресов статей


# ---- расчет ------------------------------------------------------------------------------------------------------

def test_closes_below_share_alerts_team_and_does_not_pause(db, cid):
    many(db, cid, 20, 11)  # 55% < 60%
    enable(db, cid)
    g = gate(db, cid)
    assert (g.state, g.sample, g.in_search, g.alert_pending, g.alert_kind) == ("closed", 20, 11, True, "closed")
    sent = Sent()
    counts = run(sent)
    assert counts["closed"] == 1 and counts["alert_sent"] == 1
    assert len(sent.texts) == 1 and "11 из 20" in sent.texts[0]
    assert "Порог: 60%, тревога ниже" in sent.texts[0] and "Выпуск идет" in sent.texts[0]
    g = gate(db, cid)
    assert g.alert_pending is False and g.alert_sent_at is not None
    assert db.get(Client, cid).publishing_paused_at is None  # автоматической паузы нет (решение 35)
    sent2 = Sent()
    run(sent2)  # закрыта и дальше: повторного оповещения нет
    assert sent2.texts == []


def test_share_equal_to_threshold_is_open(db, cid):
    many(db, cid, 20, 12)  # ровно 60%
    enable(db, cid)
    assert gate(db, cid).state == "open" and gate(db, cid).alert_pending is False


def test_sample_is_the_newest_matured_pages_only(db, cid):
    many(db, cid, 20, 20, age=40)  # старые статьи все в поиске
    many(db, cid, 20, 0, age=15, start=100)  # новые старше 14 дней: ни одной в поиске
    for n in range(5):
        article(db, cid, 200 + n, 13, "not_in_search")  # моложе 14 дней: не в выборке
    article(db, cid, 300, 15, "in_search", withdrawn=True)  # снятая: не в выборке
    enable(db, cid)
    g = gate(db, cid)
    assert (g.state, g.sample, g.in_search) == ("closed", 20, 0)


def test_missing_or_stale_state_is_no_data_not_absence(db, cid):
    many(db, cid, 15, 15)
    for n in range(10):
        article(db, cid, 50 + n, 16, state=None)  # нет состояния
    for n in range(5):
        article(db, cid, 80 + n, 16, "not_in_search", checked=AT - timedelta(days=8))  # устаревшее
    enable(db, cid)
    g = gate(db, cid)
    # окно = 20 новейших зрелых: 15 без данных (16 дней) и 5 в поиске; вывода нет, причина «нет данных»
    assert (g.state, g.reason, g.sample, g.no_data) == ("insufficient", "no_data", 5, 15)
    assert g.alert_pending is False


def test_inactive_yandex_gives_no_verdict(db, cid):
    many(db, cid, 20, 0)
    db.execute(text("UPDATE connection SET status = 'needs_action' WHERE client_id = :c AND provider = 'yandex'"),
               {"c": cid})
    db.commit()
    enable(db, cid)
    g = gate(db, cid)
    assert (g.state, g.reason, g.closed_since) == ("insufficient", "no_yandex", None)


def test_closed_survives_lost_data_and_reopens_with_alert(db, cid):
    many(db, cid, 20, 5)
    enable(db, cid)
    run()
    since = gate(db, cid).closed_since
    db.execute(text("UPDATE article_result SET fetched_at = :t"), {"t": AT - timedelta(days=30)})
    db.commit()
    sent = Sent()
    run(sent)
    g = gate(db, cid)
    assert (g.state, g.closed_since, sent.texts) == ("insufficient", since, [])  # пропали данные не значит «открылась»
    db.execute(text("UPDATE article_result SET fetched_at = :t, state = 'in_search'"), {"t": AT})
    db.commit()
    sent = Sent()
    run(sent)
    g = gate(db, cid)
    assert (g.state, g.closed_since, g.alert_pending) == ("open", None, False)
    assert len(sent.texts) == 1 and "снова берет" in sent.texts[0] and "20 из 20" in sent.texts[0]


def test_closed_then_open_before_delivery_sends_nothing(db, cid):
    many(db, cid, 20, 5)
    enable(db, cid)
    db.execute(text("UPDATE article_result SET state = 'in_search'"))
    db.commit()
    sent = Sent()
    run(sent)
    g = gate(db, cid)
    assert (g.state, g.alert_pending, sent.texts) == ("open", False, [])


def test_failed_delivery_stays_pending_and_is_retried(db, cid):
    many(db, cid, 20, 0)
    enable(db, cid)
    counts = run(Sent(ok=False))
    assert counts["alert_failed"] == 1 and ig.failed(counts)
    g = gate(db, cid)
    assert (g.alert_pending, g.alert_tries) == (True, 1)
    sent = Sent()
    run(sent)
    assert len(sent.texts) == 1 and gate(db, cid).alert_pending is False


def test_exception_in_send_does_not_stop_other_clients(db, cid):
    many(db, cid, 20, 0)
    enable(db, cid)

    def boom(_message):
        raise RuntimeError("сеть")

    counts = run(boom)
    assert counts["alert_failed"] == 1 and gate(db, cid).alert_pending is True


def test_paused_client_alert_says_so(db, cid):
    many(db, cid, 20, 0)
    db.execute(text("UPDATE client SET publishing_paused_at = now(), publishing_paused_reason = 'x', "
                    "publishing_paused_role = 'admin' WHERE id = :c"), {"c": cid})
    db.commit()
    enable(db, cid)
    sent = Sent()
    run(sent)
    assert "Выпуск уже на паузе" in sent.texts[0]


def test_custom_thresholds(db, cid):
    many(db, cid, 10, 4)  # 40% из 10
    enable(db, cid, min_share=50, min_pages=10)
    assert (gate(db, cid).state, gate(db, cid).sample) == ("closed", 10)
    enable(db, cid, min_share=40, min_pages=10)
    assert gate(db, cid).state == "closed"  # закрытая открывается только с запасом: 40 < 40 + 10
    enable(db, cid, min_share=30, min_pages=10)
    assert gate(db, cid).state == "open"
    ig.configure(db, cid, enabled=False, min_share=40, min_pages=10, user_id=None)
    enable(db, cid, min_share=40, min_pages=10)
    assert gate(db, cid).state == "open"  # заново включенная: обычный порог


def test_other_client_pages_are_not_counted(db, cid, gw, web):
    many(db, cid, 20, 20)
    other = client_user(gw)  # второй клиент со своими статьями не в поиске
    oid = db.scalar(select(Connection.client_id).where(Connection.provider == "yandex", Connection.client_id != cid))
    assert other is not None and oid is not None
    db.add(Site(client_id=oid, url="https://other.ru", engine="wordpress"))
    db.commit()
    many(db, oid, 20, 0, start=500)
    enable(db, cid)
    enable(db, oid)
    assert gate(db, cid).state == "open" and gate(db, oid).state == "closed"


def test_busy_lock_skips(db, cid):
    engine = session_factory().kw["bind"]
    with engine.connect() as c:
        c.execute(text("SELECT pg_advisory_lock(:k)"), {"k": ig.LOCK_KEY})
        try:
            assert run() == Counter(busy=1)
        finally:
            c.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": ig.LOCK_KEY})
            c.commit()


def test_verdict_integer_boundaries():
    assert ig.verdict(20, 13, 60, 20, was_closed=True) == "closed"  # 65% < 70%: закрытая не открывается
    assert ig.verdict(20, 14, 60, 20, was_closed=True) == "open"
    assert ig.verdict(20, 19, 95, 20, was_closed=True) == "closed" and ig.verdict(20, 20, 95, 20, True) == "open"
    assert ig.verdict(19, 0, 60, 20) == "insufficient"
    assert ig.verdict(20, 11, 60, 20) == "closed" and ig.verdict(20, 12, 60, 20) == "open"
    assert ig.verdict(30, 17, 60, 20) == "closed" and ig.verdict(30, 18, 60, 20) == "open"  # выборка больше порога
    assert ig.verdict(0, 0, 60, 0) == "insufficient"


# ---- админка -----------------------------------------------------------------------------------------------------

def url(cid):
    return "/api/admin/clients/%s/index-gate" % cid


def test_admin_enables_sees_state_and_list_mark(admin, db, cid):
    many(db, cid, 20, 3)
    r = admin.get(url(cid))
    assert r.status_code == 200 and r.json()["enabled"] is False and r.headers["cache-control"] == "no-store"
    r = admin.put(url(cid), json={"enabled": True}, headers=H)
    body = r.json()
    assert r.status_code == 200, r.text
    assert (body["state"], body["sample"], body["in_search"], body["share"]) == ("closed", 20, 3, 15)
    assert (body["min_share"], body["min_pages"], body["custom"]) == (60, 20, {"min_share": None, "min_pages": None})
    assert body["closed_since"] and body["alert_pending"] is True and body["publishing_paused"] is False
    assert body["silent"] is False
    assert body["pause_reason"].startswith("Выпуск приостановлен: поисковик не успевает индексировать")
    item = [i for i in admin.get("/api/admin/clients").json()["items"] if i["id"] == str(cid)][0]
    assert item["index_gate_closed"] is True and item["publishing_paused"] is None
    log = db.scalar(select(PlatformAuditLog).where(PlatformAuditLog.action == "index_gate.settings"))
    assert log.object_id == str(cid) and log.detail == {"enabled": True, "min_share": None, "min_pages": None}
    # пауза ставится существующей кнопкой с готовой причиной: клиент видит ее текст
    r = admin.post("/api/admin/clients/%s/publishing/pause" % cid, json={"reason": body["pause_reason"]}, headers=H)
    assert r.status_code == 200
    assert admin.get("/api/publishing").json()["paused"]["reason"] == ig.PAUSE_REASON


def test_admin_disable_resets_state_and_pending_alert(admin, db, cid):
    many(db, cid, 20, 0)
    assert admin.put(url(cid), json={"enabled": True, "min_share": 70}, headers=H).json()["state"] == "closed"
    body = admin.put(url(cid), json={"enabled": False, "min_share": 70}, headers=H).json()
    row = gate(db, cid)
    assert (row.state, row.closed_since, row.alert_pending, row.alert_kind) == (None, None, False, None)
    assert (body["enabled"], body["state"], body["closed_since"], body["alert_pending"]) == (False, None, None, False)
    assert body["custom"]["min_share"] == 70  # пороги сохраняются
    item = [i for i in admin.get("/api/admin/clients").json()["items"] if i["id"] == str(cid)][0]
    assert item["index_gate_closed"] is False
    sent = Sent()
    run(sent)
    assert sent.texts == []


@pytest.mark.parametrize("payload", [
    {"enabled": True, "min_share": 0}, {"enabled": True, "min_share": 101}, {"enabled": True, "min_pages": 4},
    {"enabled": True, "min_pages": 101}, {"enabled": "yes"}, {"enabled": True, "min_share": 60.5},
    {"enabled": True, "min_share": "60"}, {"enabled": True, "auto_pause": True}, {}])
def test_admin_rejects_bad_settings(admin, db, cid, payload):
    r = admin.put(url(cid), json=payload, headers=H)
    assert r.status_code == 422, (payload, r.text)
    assert gate(db, cid) is None


def test_admin_unknown_client_and_section(admin, db, gw, cid):
    assert admin.get(url("00000000-0000-0000-0000-000000000000")).status_code == 404
    assert admin.get(url("nope")).status_code == 404
    staff = staff_user(gw, db, sections=("clients",))
    assert staff.put(url(cid), json={"enabled": True}, headers=H).status_code == 200
    closed = staff_user(gw, db, "4004", "anna", sections=())
    assert closed.get(url(cid)).json() == {"error": "section_closed"}


def test_pages_younger_than_14_days_are_not_judged(db, cid):
    many(db, cid, 20, 20, age=20)
    for n in range(10):
        article(db, cid, 400 + n, 13 - n % 3, "not_in_search")  # 11-13 дней: рано судить
    enable(db, cid)
    g = gate(db, cid)
    assert (g.state, g.sample, g.in_search) == ("open", 20, 20)


def test_disabled_gate_mark_is_hidden_even_with_old_close(db, cid):
    """Строка, выключенная в обход configure (старое closed_since), не дает отметки и не считается."""
    many(db, cid, 20, 0)
    enable(db, cid)
    db.execute(text("UPDATE index_gate SET enabled = false"))
    db.commit()
    assert ig.closed_ids(db, [cid]) == set() and ig.view(db, cid)["state"] is None
    assert run() == Counter()


# ---- шаг суточной службы echo-token-health -------------------------------------------------------------------------

def test_token_health_step_alerts_team_and_reports_failures(db, cid, monkeypatch):
    from echo_api import alerts, token_health

    many(db, cid, 20, 0)
    enable(db, cid)
    sent = []
    monkeypatch.setattr(alerts, "send", lambda m: sent.append(m) or True)
    assert token_health._index_gate(session_factory) is False
    assert len(sent) == 1 and "не берет" in sent[0]
    monkeypatch.setattr(ig, "run", lambda *a, **k: Counter(client_failed=1))
    assert token_health._index_gate(session_factory) is True  # сбой виден в коде возврата службы
    monkeypatch.setattr(ig, "run", lambda *a, **k: 1 / 0)
    sent.clear()
    assert token_health._index_gate(session_factory) is True
    assert sent and "калитки индексации упал (ZeroDivisionError)" in sent[0]


def test_held_client_is_not_evaluated_and_alert_waits(db, cid):
    many(db, cid, 20, 0)
    enable(db, cid)  # закрыта, оповещение поставлено
    db.execute(text("UPDATE client SET status = 'suspended' WHERE id = :c"), {"c": cid})  # остановка (#627)
    db.commit()
    sent = Sent()
    counts = run(sent)
    assert counts["held"] == 1 and sent.texts == [] and gate(db, cid).alert_pending is True
    assert ig.view(db, cid)["silent"] is True
    db.execute(text("UPDATE client SET status = 'active' WHERE id = :c"), {"c": cid})
    db.commit()
    run(sent)
    assert len(sent.texts) == 1 and gate(db, cid).alert_pending is False


def test_old_indexed_pages_do_not_hide_new_ones_without_data(db, cid):
    """Приемка PR 678, Б1: 20 старых статей в поиске и 20 более новых без данных не дают «открыта»."""
    many(db, cid, 20, 20, age=60)
    for n in range(20):
        article(db, cid, 600 + n, 15 + n % 5, state=None)
    enable(db, cid)
    g = gate(db, cid)
    assert (g.state, g.reason, g.sample, g.no_data) == ("insufficient", "no_data", 0, 20)
    assert ig.view(db, cid)["share"] is None


def test_retry_after_data_loss_reports_numbers_of_the_close(db, cid):
    """Приемка PR 678, Б2: Telegram не принял, на следующий день данных нет; повтор пишет числа закрытия."""
    many(db, cid, 20, 5)
    enable(db, cid)
    run(Sent(ok=False))
    db.execute(text("UPDATE article_result SET fetched_at = :t"), {"t": AT - timedelta(days=30)})
    db.commit()
    sent = Sent()
    run(sent, at=AT + timedelta(days=1))
    g = gate(db, cid)
    assert g.state == "insufficient" and g.sample == 0
    assert len(sent.texts) == 1 and "5 из 20" in sent.texts[0] and "0 из 0" not in sent.texts[0]
    assert g.alert_at.astimezone(UTC).strftime("Расчет: %d.%m %H:%M UTC") in sent.texts[0]  # время расчета закрытия


def test_no_flapping_alerts_at_the_threshold(db, cid):
    """Приемка PR 678, Ж1: 11 и 12 из 20 попеременно при пороге 60% не шлют оповещение каждый день."""
    many(db, cid, 20, 11)
    enable(db, cid)
    sent = Sent()
    run(sent)
    assert len(sent.texts) == 1
    for day, found in enumerate((12, 11, 12, 13), start=1):
        db.execute(text("UPDATE article_result SET state = CASE WHEN publication_id IN (SELECT publication_id FROM "
                        "article_result ORDER BY publication_id LIMIT :n) THEN 'in_search' ELSE 'not_in_search' END"),
                   {"n": found})
        db.commit()
        run(sent, at=AT + timedelta(hours=day))
        assert gate(db, cid).state == "closed"
    assert len(sent.texts) == 1
    db.execute(text("UPDATE article_result SET state = CASE WHEN publication_id IN (SELECT publication_id FROM "
                    "article_result ORDER BY publication_id LIMIT 14) THEN 'in_search' ELSE 'not_in_search' END"))
    db.commit()
    run(sent, at=AT + timedelta(hours=6))
    assert gate(db, cid).state == "open" and len(sent.texts) == 2 and "70% и выше" in sent.texts[1]
