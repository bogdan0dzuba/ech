"""Оповещения нам о сбоях публикации: подтверждаемая доставка (Issue #322, A-INT-01, решение 95).

Правило: оповещение доставлено, только если транспорт вернул True. False, None (вывод в stderr) и исключение это
неудача: флаг строки остается, счетчик доставок не растет, строка помнит попытку, возраст и число неудач. Площадка и
Telegram поддельные; база настоящий PostgreSQL (test_publisher).
"""
from datetime import timedelta

import pytest
from sqlalchemy import func, select
from test_publisher import (
    SECRET,
    Alerts,
    FakeChannel,
    FakeClock,
    Platform,
    Source,
    make_client,
    new_article,
    pub,
    publisher,
)

from echo_api import alerts as alerts_mod
from echo_api.database import session_factory
from echo_api.models import AuditLog, Publication, PublisherGuard
from echo_api.publishing import __main__ as pmain
from echo_api.publishing.publisher import (
    MAX_ALERT_FAILS_IN_ROW,
    MAX_ALERTS_PER_RUN,
    Publisher,
    stderr_notifier,
    telegram_notifier,
)


def failed_row(db, alerts, clock=None, slug="kak-vybrat", cid=None):
    cid = cid or make_client(db)
    aid = new_article(db, cid, slug=slug)
    clock = clock or FakeClock()
    publisher(Source(site=FakeChannel(Platform(["reject"]))), clock, alerts).run_once()
    return cid, aid, clock


@pytest.mark.parametrize("mode", ["refuse", "silent", "fail"])
def test_undelivered_alert_keeps_flag_and_counts_failures(db, mode):
    """Тест из Issue #322: транспорт вернул False (или None, или исключение) - флаг остался, доставок ноль."""
    alerts = Alerts()
    setattr(alerts, mode, True)
    cid, aid, clock = failed_row(db, alerts)
    p = pub(db, aid)
    assert p.status == "failed" and p.alert_pending and len(alerts) == 0 and p.alert_tries == 1
    publisher(Source(site=FakeChannel(Platform())), clock, alerts).run_once()
    p = pub(db, aid)
    assert p.alert_pending and len(alerts) == 0 and p.alert_tries == 2
    assert not db.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.action == "publication_alert_sent"))


def test_delivery_clears_flag_once_and_records_attempt_tries_and_age(db):
    alerts = Alerts()
    alerts.refuse = True
    clock = FakeClock()
    cid = make_client(db)
    aid = new_article(db, cid)
    plat = Platform(["timeout_after_accept"])
    publisher(Source(site=FakeChannel(plat)), clock, alerts).run_once()
    p = pub(db, aid)
    assert p.status == "unknown" and p.alert_pending and p.alert_attempt_id == p.attempt_id is not None
    assert p.alert_since == clock() and p.alert_tries == 1
    attempt = p.attempt_id
    clock.advance(minutes=7)
    alerts.refuse = False
    publisher(Source(site=FakeChannel(plat)), clock, alerts).run_once()
    publisher(Source(site=FakeChannel(plat)), clock, alerts).run_once()
    assert len(alerts) == 1 and not pub(db, aid).alert_pending  # повтор после подтверждения не шлется
    row = db.scalar(select(AuditLog).where(AuditLog.action == "publication_alert_sent"))
    assert row.detail == {"attempt_id": str(attempt), "tries": 2, "age_seconds": 7 * 60, "status": "unknown"}
    assert row.client_id == cid and row.object_id == str(pub(db, aid).id)


def test_new_event_after_confirmed_one_starts_age_and_tries_from_zero(db):
    alerts = Alerts()
    cid, aid, clock = failed_row(db, alerts)
    assert len(alerts) == 1 and not pub(db, aid).alert_pending
    c_row = pub(db, aid)
    assert c_row.alert_tries == 0  # подтвержденное с первой отправки: неудач не было


def test_unconfirmed_event_survives_next_transition_with_original_age(db):
    """unknown не оповестили, затем сверка нашла пост: возраст события остается от первого неподтвержденного."""
    alerts = Alerts()
    alerts.refuse = True
    clock = FakeClock()
    cid = make_client(db)
    aid = new_article(db, cid)
    plat = Platform(["timeout_after_accept"])
    ch = FakeChannel(plat)
    publisher(Source(site=ch), clock, alerts).run_once()
    since = pub(db, aid).alert_since
    clock.advance(minutes=11)
    publisher(Source(site=ch), clock, alerts).run_once()  # сверка: пост найден, статус published, флаг остался
    p = pub(db, aid)
    assert p.status == "published" and p.alert_pending and p.alert_since == since
    assert p.alert_tries == 2


def test_stderr_notifier_is_not_delivery(db, capsys):
    cid = make_client(db)
    aid = new_article(db, cid)
    pb = Publisher(session_factory(), Source(site=FakeChannel(Platform(["reject"]))), stderr_notifier, secret=SECRET,
                   clock=FakeClock())
    report = pb.run_once()
    err = capsys.readouterr().err
    assert report.counts["alert_sent"] == 0 and report.counts["alert_failed"] == 1
    assert pub(db, aid).alert_pending
    assert "ALERT Публикация" in err and "ALERT_UNDELIVERED" in err and "tries=1" in err


def test_default_notifier_never_confirms():
    assert stderr_notifier("x") is False


def test_run_limits_sends_and_stops_after_consecutive_failures(db):
    alerts = Alerts()
    alerts.refuse = True
    cid = make_client(db)
    for i in range(5):
        new_article(db, cid, slug="stat-%d" % i)
    clock = FakeClock()
    publisher(Source(site=FakeChannel(Platform(["reject"] * 5))), clock, alerts).run_once()
    assert db.scalar(select(func.count()).select_from(Publication).where(Publication.alert_pending.is_(True))) == 5
    assert alerts.calls == MAX_ALERT_FAILS_IN_ROW  # Telegram недоступен: дальше за запуск не пробуем
    alerts.refuse = False
    publisher(Source(site=FakeChannel(Platform())), clock, alerts).run_once()
    assert len(alerts) == 5 and not db.scalar(
        select(func.count()).select_from(Publication).where(Publication.alert_pending.is_(True)))


def test_slow_telegram_does_not_bring_the_service_to_its_limit(db):
    """Оповещение уходит за 200 секунд: на 600-й секунде службу обрывают, поэтому после 500-й новых нет."""
    now, cid = [0.0], make_client(db)
    for i in range(5):
        new_article(db, cid, slug="stat-%d" % i)
    alerts = Alerts()

    def slow(message):
        now[0] += 200
        return alerts(message)

    clock = FakeClock()
    publisher(Source(site=FakeChannel(Platform(["reject"] * 5))), clock, slow, monotonic=lambda: now[0]).run_once()
    assert len(alerts) == 3 and now[0] == 600.0  # последнее начато на 400-й
    publisher(Source(site=FakeChannel(Platform())), clock, slow, monotonic=lambda: now[0]).run_once()
    assert len(alerts) == 5


def test_run_sends_at_most_limit(db):
    alerts = Alerts()
    cid = make_client(db)
    n = MAX_ALERTS_PER_RUN + 3
    for i in range(n):
        new_article(db, cid, slug="s-%d" % i)
    alerts.refuse = True
    publisher(Source(site=FakeChannel(Platform(["reject"] * n))), FakeClock(), alerts,
              max_claims_per_client=n).run_once()
    pending = db.scalar(select(func.count()).select_from(Publication).where(Publication.alert_pending.is_(True)))
    assert pending == n
    alerts.refuse = False
    alerts.calls = 0
    publisher(Source(site=FakeChannel(Platform())), FakeClock(), alerts).run_once()
    assert len(alerts) == MAX_ALERTS_PER_RUN
    publisher(Source(site=FakeChannel(Platform())), FakeClock(), alerts).run_once()
    assert len(alerts) == n


def test_guard_alert_not_confirmed_keeps_flag(db):
    from sqlalchemy import update

    with session_factory()() as s, s.begin():
        s.execute(update(PublisherGuard).where(PublisherGuard.id == 1)
                  .values(alert_pending=True, hold_since=FakeClock()(), hold_reason="db_identity_changed"))
    alerts = Alerts()
    alerts.refuse = True
    publisher(Source(site=FakeChannel(Platform())), FakeClock(), alerts).run_once()
    assert db.scalar(select(PublisherGuard.alert_pending).where(PublisherGuard.id == 1)) is True
    alerts.refuse = False
    publisher(Source(site=FakeChannel(Platform())), FakeClock(), alerts).run_once()
    assert db.scalar(select(PublisherGuard.alert_pending).where(PublisherGuard.id == 1)) is False and len(alerts) == 1


# ---------- транспорт Telegram ----------

def test_telegram_notifier_true_only_when_telegram_accepted(monkeypatch):
    seen = []
    monkeypatch.setattr(alerts_mod, "send", lambda text: seen.append(text) or True)
    assert telegram_notifier("Публикация c-1/a [site]: ...") is True
    monkeypatch.setattr(alerts_mod, "send", lambda text: False)
    assert telegram_notifier("x") is False
    monkeypatch.setattr(alerts_mod, "send", lambda text: None)  # любой не True это неудача
    assert telegram_notifier("x") is False


def test_telegram_notifier_redacts_secrets(monkeypatch):
    seen = []
    monkeypatch.setattr(alerts_mod, "send", lambda text: seen.append(text) or True)
    token = "123456789:AAH" + "x" * 32
    assert telegram_notifier("Причина: Rejected: https://api.telegram.org/bot%s/sendMessage" % token) is True
    assert token not in seen[0]


def test_run_wires_telegram_notifier(monkeypatch, db):
    monkeypatch.setenv("ECHO_MARKER_SECRET", "A" * 43)
    got = {}

    class Fake:
        def __init__(self, sessions, source, notifier, **kw):
            got.update(kw, notifier=notifier)

        def run_once(self):
            from echo_api.publishing.publisher import RunReport
            return RunReport()

    monkeypatch.setattr(pmain, "Publisher", Fake)
    assert pmain.run() == 0
    assert got["notifier"] is telegram_notifier
    # проверка страницы статьи подключена: без нее публикатор не отправил бы ни одного анонса
    seen = []
    monkeypatch.setattr(pmain.live_page, "check", lambda url: seen.append(url) or "ok" if "ok" in url else "not_ready")
    assert got["page_ok"]("https://ok.ru/a") is True and got["page_ok"]("https://no.ru/a") is False


def test_status_shows_pending_alerts(db, capsys):
    alerts = Alerts()
    alerts.refuse = True
    cid, aid, clock = failed_row(db, alerts)
    assert pmain.status() == 0
    out = capsys.readouterr().out
    assert "alerts_pending 1 oldest_age_s" in out and "max_tries 1" in out
    alerts.refuse = False
    publisher(Source(site=FakeChannel(Platform())), clock, alerts).run_once()
    assert pmain.status() == 0
    assert "alerts_pending 0 oldest_age_s нет данных max_tries 0" in capsys.readouterr().out


def test_alert_text_has_no_html_or_personal_data(db):
    alerts = Alerts()
    cid, aid, clock = failed_row(db, alerts)
    assert len(alerts) == 1 and "<p>" not in alerts[0] and "\nkuhni.ru\n- Статья: kak-vybrat.\n" in alerts[0]
    assert "/admin/clients/%s" % cid in alerts[0] and "Открыть kuhni.ru в кабинете</a>" in alerts[0].rich


# ---------- замечания приемки «сломай» (PR 420, С1, С3, С4) ----------

def test_second_sender_does_not_duplicate_alert(db):
    """С1: пока другой запуск ведет рассылку (блокировка), этот не шлет то же сообщение; после снятия шлет один раз."""
    from sqlalchemy import text

    from echo_api.database import get_engine
    from echo_api.publishing.publisher import ALERT_LOCK

    alerts = Alerts()
    alerts.refuse = True
    cid, aid, clock = failed_row(db, alerts)
    alerts.refuse = False
    alerts.calls = 0
    with get_engine().connect() as other:
        other.execute(text("SELECT pg_advisory_lock(:a, :b)"), {"a": ALERT_LOCK[0], "b": ALERT_LOCK[1]})
        report = publisher(Source(site=FakeChannel(Platform())), clock, alerts).run_once()
        assert alerts.calls == 0 and report.counts["alert_busy"] == 1 and pub(db, aid).alert_pending
        other.execute(text("SELECT pg_advisory_unlock(:a, :b)"), {"a": ALERT_LOCK[0], "b": ALERT_LOCK[1]})
        other.rollback()
    publisher(Source(site=FakeChannel(Platform())), clock, alerts).run_once()
    assert len(alerts) == 1 and not pub(db, aid).alert_pending


def test_busy_run_also_respects_alert_lock(db):
    """Запуск, не получивший блокировку запуска (busy), шлет оповещения под той же блокировкой рассылки."""
    from sqlalchemy import text

    from echo_api.database import get_engine
    from echo_api.publishing.publisher import RUN_LOCK

    alerts = Alerts()
    alerts.refuse = True
    cid, aid, clock = failed_row(db, alerts)
    alerts.refuse = False
    with get_engine().connect() as holder:
        holder.execute(text("SELECT pg_advisory_lock(:a, :b)"), {"a": RUN_LOCK[0], "b": RUN_LOCK[1]})
        report = publisher(Source(site=FakeChannel(Platform())), clock, alerts).run_once()
        assert report.counts["busy"] == 1 and report.counts["alert_sent"] == 1 and len(alerts) == 1
        holder.execute(text("SELECT pg_advisory_unlock(:a, :b)"), {"a": RUN_LOCK[0], "b": RUN_LOCK[1]})
        holder.rollback()


def test_status_age_for_rows_without_alert_since(db, capsys):
    """С3: флаг поставил старый код (после отката релиза): возраст берется от updated_at, а не «нет данных»."""
    from sqlalchemy import update

    alerts = Alerts()
    alerts.refuse = True
    cid, aid, clock = failed_row(db, alerts)
    with session_factory()() as s, s.begin():
        s.execute(update(Publication).values(alert_since=None, updated_at=func.now() - timedelta(hours=2)))
    assert pmain.status() == 0
    line = [x for x in capsys.readouterr().out.splitlines() if x.startswith("alerts_pending")][0]
    assert line.startswith("alerts_pending 1 oldest_age_s ") and "нет данных" not in line
    assert int(line.split()[3]) >= 2 * 3600


def test_unconfirmed_event_keeps_first_attempt_id(db):
    """С4: unknown не оповестили, строка ушла в другую попытку (restore): попытка и возраст от первого события."""
    from echo_api.publishing.publisher import raise_alert

    alerts = Alerts()
    alerts.refuse = True
    clock = FakeClock()
    cid = make_client(db)
    aid = new_article(db, cid)
    publisher(Source(site=FakeChannel(Platform(["timeout_after_accept"]))), clock, alerts).run_once()
    first = pub(db, aid)
    attempt, since = first.alert_attempt_id, first.alert_since
    from sqlalchemy import update

    with session_factory()() as s, s.begin():
        s.execute(update(Publication).where(Publication.id == first.id)
                  .values(**raise_alert(uuid_new(), now=clock() + timedelta(hours=1))))
    p = pub(db, aid)
    assert p.alert_attempt_id == attempt and p.alert_since == since


def uuid_new():
    import uuid
    return uuid.uuid4()
