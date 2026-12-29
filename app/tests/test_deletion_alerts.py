"""Оповещения оператору по заявкам на удаление данных (Issue #627, PR 1; docs/DATA-DELETION.md, раздел 4.3).

Telegram подменен функцией; время задается параметром. В текстах только номер заявки и сроки, без названия клиента.
"""
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select
from test_publisher import make_client

from echo_api import deletion_alerts as da
from echo_api.database import session_factory
from echo_api.models import Client, DeletionRequest, PlatformAuditLog

CREATED = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)  # понедельник
SECRET_NAME = "Секретный Клиент Иванов"


class Notes(list):
    ok = True
    boom = False

    def __call__(self, message):
        if self.boom:
            raise RuntimeError("telegram недоступен")
        if self.ok:
            self.append(message)
        return self.ok


def request(db, status="new", created=CREATED, name=SECRET_NAME):
    cid = make_client(db, slug="c-" + uuid.uuid4().hex[:8])
    db.get(Client, cid).name = name
    row = DeletionRequest(client_id=cid, client_ref=str(cid), status=status, created_at=created,
                          executed_at=created if status == "done" else None)  # done только с датой (миграция 0064)
    db.add(row)
    db.commit()
    return row


def go(notes, at, **kw):
    return da.run(session_factory(), notes, at, **kw)


def log(db, row=None):
    q = select(PlatformAuditLog.action).where(PlatformAuditLog.action.like("deletion.alert%"))
    if row is not None:
        q = q.where(PlatformAuditLog.object_id == str(row.id))
    return list(db.scalars(q.order_by(PlatformAuditLog.id)))


def test_calendar_of_a_request_filed_on_monday():
    d = da.dates(DeletionRequest(created_at=CREATED))
    assert (d["answer"].isoformat(), d["overdue_from"].isoformat()) == ("2026-12-21", "2026-12-22")
    assert (d["reminder"].isoformat(), d["decision"].isoformat()) == ("2026-12-21", "2026-12-25")
    assert (d["deadline"].isoformat(), d["near"].isoformat()) == ("2027-01-06", "2026-12-30")


@pytest.mark.parametrize("day,kind", [
    ("2026-12-07", "submitted"), ("2026-12-20", "submitted"), ("2026-12-21", "no_decision"),
    ("2026-12-22", "overdue"), ("2026-12-29", "overdue"), ("2026-12-30", "deadline_near"),
    ("2027-01-10", "deadline_near"),
])
def test_current_kind_by_day_for_new_request(day, kind):
    row = DeletionRequest(status="new", created_at=CREATED)
    assert da.current_kind(row, datetime.fromisoformat(day).date()) == kind


def test_approved_request_gets_only_the_deadline_alert_and_closed_ones_nothing():
    for day in ("2026-12-07", "2026-12-22", "2026-12-29"):
        assert da.current_kind(DeletionRequest(status="approved", created_at=CREATED),
                               datetime.fromisoformat(day).date()) is None
    assert da.current_kind(DeletionRequest(status="approved", created_at=CREATED),
                           datetime.fromisoformat("2026-12-30").date()) == "deadline_near"
    for status in ("done", "declined", "withdrawn"):
        assert da.current_kind(DeletionRequest(status=status, created_at=CREATED),
                               datetime.fromisoformat("2027-01-05").date()) is None


def test_submitted_is_sent_once_with_number_and_dates_and_no_client_name(db):
    row = request(db)
    notes = Notes()
    at = CREATED + timedelta(minutes=3)
    assert go(notes, at)["sent_submitted"] == 1
    (text,) = notes
    assert str(row.id)[:8] in text and "2026-12-21" in text  # номер и срок ответа
    assert SECRET_NAME not in text and "Иванов" not in text and "c-" not in text  # ни названия, ни slug
    assert log(db, row) == ["deletion.alert.submitted"]
    # повтор: «подана» один раз, ни через минуту, ни через неделю
    for later in (at + timedelta(minutes=5), at + timedelta(days=6)):
        counts = go(notes, later)
        assert counts["waiting"] == 1 and counts["sent_submitted"] == 0
    assert len(notes) == 1


@pytest.mark.parametrize("day,kind,needle", [
    ("2026-12-22", "overdue", "2026-12-25"),
    ("2026-12-30", "deadline_near", "2027-01-06"),
])
def test_stage_alerts_repeat_not_more_often_than_daily(db, day, kind, needle):
    row = request(db)
    notes = Notes()
    first = datetime.fromisoformat(day).replace(hour=9, tzinfo=UTC)
    assert go(notes, first)["sent_" + kind] == 1 and needle in notes[0] and str(row.id)[:8] in notes[0]
    assert go(notes, first + timedelta(hours=23, minutes=55))["waiting"] == 1 and len(notes) == 1
    assert go(notes, first + timedelta(hours=24, minutes=5))["sent_" + kind] == 1 and len(notes) == 2
    assert log(db, row) == ["deletion.alert." + kind] * 2


def test_fourteenth_day_alert_names_the_decision_deadline_and_is_not_repeated_within_the_day(db):
    row = request(db)
    notes = Notes()
    first = datetime(2026, 12, 21, 9, tzinfo=UTC)
    assert go(notes, first)["sent_no_decision"] == 1
    assert "2026-12-25" in notes[0] and "14 дней" in notes[0] and str(row.id)[:8] in notes[0]
    assert go(notes, first + timedelta(hours=10))["waiting"] == 1 and len(notes) == 1
    assert go(notes, datetime(2026, 12, 22, 9, tzinfo=UTC))["sent_overdue"] == 1  # на следующий день уже просрочка


def test_only_the_most_urgent_alert_per_request_per_pass(db):
    request(db)
    notes = Notes()
    counts = go(notes, datetime(2026, 12, 30, 9, tzinfo=UTC))  # к этому дню верны и просрочка, и «осталось 5 дней»
    assert sum(v for k, v in counts.items() if k.startswith("sent_")) == 1 and counts["sent_deadline_near"] == 1


def test_failed_send_is_retried_after_an_hour_and_recorded(db):
    row = request(db)
    notes = Notes()
    notes.ok = False
    at = CREATED + timedelta(minutes=1)
    assert go(notes, at)["failed_submitted"] == 1 and notes == []
    assert go(notes, at + timedelta(minutes=59))["waiting"] == 1
    notes.ok = True
    assert go(notes, at + timedelta(hours=1, minutes=1))["sent_submitted"] == 1
    assert log(db, row) == ["deletion.alert_failed.submitted", "deletion.alert.submitted"]
    assert go(notes, at + timedelta(hours=3))["waiting"] == 1  # после успеха «подана» больше не повторяется


def test_exception_in_transport_is_a_failure_and_does_not_stop_other_requests(db):
    first, second = request(db), request(db)
    notes = Notes()
    notes.boom = True
    counts = go(notes, CREATED + timedelta(minutes=1))
    assert counts["failed_submitted"] == 2 and log(db) == ["deletion.alert_failed.submitted"] * 2
    notes.boom = False
    assert go(notes, CREATED + timedelta(hours=2))["sent_submitted"] == 2
    assert {str(first.id)[:8], str(second.id)[:8]} <= {t.split("номер ")[1][:8] for t in notes}


def test_silent_telegram_does_not_hold_the_pass(db):
    """Заявок пять, Telegram молчит: три попытки за проход, остальные в следующем (публикатор ждет этот проход)."""
    for _ in range(5):
        request(db)
    notes = Notes()
    notes.boom = True
    at = CREATED + timedelta(minutes=1)
    assert go(notes, at)["failed_submitted"] == da.MAX_FAILS_IN_ROW == 3
    assert go(notes, at + timedelta(minutes=5))["failed_submitted"] == 2
    notes.boom = False
    assert go(notes, at + timedelta(hours=2))["sent_submitted"] == 5


def test_decided_and_withdrawn_requests_are_not_alerted_and_neighbor_is(db):
    for status in ("declined", "withdrawn", "done"):
        request(db, status)
    mine = request(db)
    notes = Notes()
    counts = go(notes, CREATED + timedelta(minutes=1))
    assert counts["sent_submitted"] == 1 and len(notes) == 1 and str(mine.id)[:8] in notes[0]
    assert db.scalar(select(func.count()).select_from(PlatformAuditLog).where(
        PlatformAuditLog.action.like("deletion.alert%"))) == 1


def test_no_requests_no_alerts(db):
    assert go(Notes(), CREATED) == {} and log(db) == []


def test_alert_log_has_no_text_or_names(db):
    row = request(db)
    go(Notes(), CREATED + timedelta(minutes=1))
    entry = db.scalar(select(PlatformAuditLog).where(PlatformAuditLog.action == "deletion.alert.submitted"))
    assert entry.object_id == str(row.id) and entry.detail == {} and entry.actor_role == "system"


def test_publisher_cli_pass_survives_alert_failure_and_prints_counts(db, monkeypatch, capsys):
    from echo_api.publishing import __main__ as cli

    request(db)
    monkeypatch.setattr(da, "run", lambda factory, *a, **k: {"sent_submitted": 1})
    cli._deletion_alerts()
    assert "deletion_alerts_sent_submitted 1" in capsys.readouterr().out

    def boom(*a, **k):
        raise RuntimeError("секрет в тексте ошибки")

    monkeypatch.setattr(da, "run", boom)
    cli._deletion_alerts()  # исключение наружу не выходит
    err = capsys.readouterr().err
    assert "RuntimeError" in err and "секрет" not in err
