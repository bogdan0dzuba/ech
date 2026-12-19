"""Закрытый доступ и работа только по оплаченному проекту (Issue #1047)."""
from datetime import UTC, date, datetime, timedelta

import pytest
from notify_support import make_client
from test_service_package import make_pkg, publish

from echo_api import generation_input, service_package, topics_input, work_access
from echo_api.finance.models import ClientPayment

DAY = date(2026, 12, 19)
START = date(2026, 12, 1)
END = date(2026, 12, 31)


@pytest.fixture(autouse=True)
def enforce(monkeypatch):
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    monkeypatch.setattr(service_package, "today", lambda: DAY)


def pay(db, client, start=START, end=END, received=START):
    payment = ClientPayment(client_id=client.id, amount_minor=10000, paid_on=received,
                            period_from=start, period_to=end)
    db.add(payment)
    db.commit()
    return payment


def test_isolated_periods_void_and_observation(db, monkeypatch):
    first, _ = make_client(db)
    other, _ = make_client(db)
    make_pkg(db, first, START, term=1)
    pay(db, other)
    assert not work_access.paid_access(db, first.id)
    assert not work_access.paid_access(db, other.id)
    with pytest.raises(generation_input.GenerationError, match="work_unavailable"):
        generation_input.prepare(db, first)
    with pytest.raises(topics_input.TopicsInputError, match="work_unavailable"):
        topics_input._check_client(db, first)
    pay(db, first, end=DAY - timedelta(days=2))
    pay(db, first, start=DAY)
    assert not work_access.paid_access(db, first.id)  # в середине пропущен день
    missing = DAY - timedelta(days=1)
    bridge = pay(db, first, start=missing, end=missing)
    assert work_access.paid_access(db, first.id)
    bridge.voided_at, bridge.void_reason = datetime.now(UTC), "ошибка ввода"
    db.commit()
    assert not work_access.allows(db, first.id, "publish")
    monkeypatch.setenv("ECHO_PAID_ACCESS", "observe")
    assert work_access.allows(db, first.id, "publish")
    assert not work_access.paid_access(db, first.id)


def test_prepayment_future_receipt_and_suspension(db):
    client, _ = make_client(db)
    make_pkg(db, client, START, term=3)
    pay(db, client, end=date(2027, 2, 28), received=DAY)
    assert not work_access.allows(db, client.id, "generate", on=START)
    assert work_access.allows(db, client.id, "generate", on=date(2027, 2, 28))
    client.status = "suspended"
    db.commit()
    assert not work_access.paid_access(db, client.id)


def test_delivery_after_term_only_until_balance_exhausted(db, monkeypatch):
    client, _ = make_client(db)
    make_pkg(db, client, START, apm=1, term=1)
    pay(db, client)
    later = END + timedelta(days=2)
    assert not work_access.allows(db, client.id, "probe", on=later)
    assert work_access.allows(db, client.id, "publish", on=later)
    assert work_access.project_state(db, client.id) == "enabled"
    monkeypatch.setattr(service_package, "today", lambda: later)
    assert work_access.project_state(db, client.id) == "finishing"
    publish(db, client, later)
    assert not work_access.allows(db, client.id, "publish", on=later)
    assert work_access.project_state(db, client.id) == "completed"


def test_internal_site_and_no_implicit_trial(db):
    client, _ = make_client(db)
    pkg = make_pkg(db, client, START)
    pkg.kind = "free"
    db.commit()
    assert not work_access.paid_access(db, client.id)
    client.internal = True
    db.commit()
    assert work_access.paid_access(db, client.id)
    client.site_off_at = datetime.now(UTC)
    db.commit()
    assert not work_access.paid_access(db, client.id)


def test_read_only_preview_distinguishes_coverage_from_contract(db, monkeypatch):
    monkeypatch.setenv("ECHO_PAID_ACCESS", "observe")
    client, _ = make_client(db)
    other, _ = make_client(db)
    make_pkg(db, client, START)
    make_pkg(db, other, START)
    pay(db, client)
    assert work_access.preview(db, DAY) == {
        "day": DAY.isoformat(), "enforcing": False, "projects": {"payment_required": 1, "allowed": 1},
        "unlinked_invites": 0,
    }
    assert not db.new and not db.dirty and not db.deleted


def test_prepayment_opens_invitation_only_not_work_or_extra_sites(db, monkeypatch):
    client, _ = make_client(db)
    start = DAY + timedelta(days=3)
    make_pkg(db, client, start, term=1)
    assert not work_access.invitation_access(db, client.id)
    pay(db, client, start=start + timedelta(days=1), received=DAY)
    assert not work_access.invitation_access(db, client.id)
    first = pay(db, client, start=start, end=start, received=DAY + timedelta(days=1))
    assert not work_access.invitation_access(db, client.id)
    first.paid_on = DAY
    db.commit()
    assert work_access.invitation_access(db, client.id)
    assert work_access.project_state(db, client.id) == "scheduled"
    assert not work_access.paid_access(db, client.id)
    for action in ("analyze", "strategy", "topics", "generate", "import", "publish", "probe", "edit", "serp"):
        assert not work_access.allows(db, client.id, action)
    monkeypatch.setattr(service_package, "today", lambda: start)
    assert work_access.allows(db, client.id, "generate")
    monkeypatch.setattr(service_package, "today", lambda: DAY)
    first.voided_at, first.void_reason = datetime.now(UTC), "ошибка ввода"
    db.commit()
    assert not work_access.invitation_access(db, client.id)
