"""Закрытый доступ и работа только по оплаченному проекту (Issue #1047)."""
import json
from datetime import UTC, date, datetime, timedelta

import pytest
from notify_support import make_client
from sqlalchemy import text
from test_service_package import make_pkg, publish

from echo_api import generation_input, service_package, topics_input, work_access
from echo_api.finance.models import ClientPayment
from echo_api.models import AccessGrant, DeletionRequest, now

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


def test_project_state_distinguishes_ended_paid_package_from_setup_without_granting_work(db):
    client, _ = make_client(db)
    assert work_access.project_state(db, client.id) == "setup"
    make_pkg(db, client, START)
    payment = pay(db, client)
    assert work_access.project_state(db, client.id) == "enabled"
    payment.voided_at, payment.void_reason = now(), "ошибка ввода"
    db.commit()
    assert work_access.project_state(db, client.id) == "awaiting_payment"
    service_package.end(db, client.id)
    db.commit()
    assert work_access.project_state(db, client.id) == "completed"
    assert not work_access.allows(db, client.id, "publish")
    assert not work_access.paid_access(db, client.id)
    client.status = "suspended"
    db.commit()
    assert work_access.project_state(db, client.id) == "paused"


@pytest.mark.parametrize("kind", ["trial", "free"])
def test_project_state_does_not_count_an_ended_nonpaid_package_as_promotion(db, kind):
    client, _ = make_client(db)
    package = make_pkg(db, client, START)
    package.kind, package.ends_on = kind, END
    db.commit()
    service_package.end(db, client.id)
    db.commit()
    assert work_access.project_state(db, client.id) == "setup"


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


def _run(capsys, *args):
    work_access._main(list(args))
    captured = capsys.readouterr()
    assert not captured.err
    rows = [json.loads(row) for row in captured.out.splitlines()]
    assert captured.out == "".join(json.dumps(row, sort_keys=True) + "\n" for row in rows)
    return rows


def test_operator_preview_distinguishes_launch_and_delivery_in_one_pass(db, monkeypatch, capsys, caplog):
    monkeypatch.setenv("ECHO_PAID_ACCESS", "observe")
    active, finishing, done, unpaid, future, no_plan, held, internal = [make_client(db)[0] for _ in range(8)]
    make_pkg(db, active, START)
    pay(db, active)
    for project in (finishing, done):
        november = date(2026, 11, 1)
        make_pkg(db, project, november, apm=1, term=1)
        pay(db, project, start=november, end=START - timedelta(days=1), received=november)
    publish(db, done, START)
    make_pkg(db, unpaid, START)
    pay(db, unpaid, received=DAY + timedelta(days=1))
    make_pkg(db, future, DAY + timedelta(days=1))
    held.status = "suspended"
    internal.internal = True
    no_plan.contact_email = "private@example.org"
    db.commit()

    expected = {"day": DAY.isoformat(), "enforcing": False, "projects": {
        "allowed": 3, "ended": 1, "payment_required": 1, "not_started": 1,
        "paid_package_required": 1, "service_hold": 1}, "unlinked_invites": 0}
    assert _run(capsys) == [expected]
    original = work_access._result
    calls = []

    def checked(session, cid, *args, **kwargs):
        if not calls:
            assert session.scalar(text("SHOW transaction_read_only")) == "on"
            assert session.scalar(text("SHOW transaction_isolation")) == "repeatable read"
        calls.append(cid)
        return original(session, cid, *args, **kwargs)

    monkeypatch.setattr(work_access, "_result", checked)
    caplog.set_level("INFO", logger=work_access.__name__)
    summary, page, *rows = _run(capsys, "--details")
    assert len(calls) == len(set(calls)) == 8
    assert summary == expected
    assert page == {"blocked_projects": 5, "limit": 50, "offset": 0, "next_offset": None}
    expected_rows = [
        {"project_id": str(project.id), "launch": launch, "delivery": delivery}
        for project, launch, delivery in (
            (finishing, "ended", "allowed"), (done, "ended", "ended"), (unpaid, "payment_required", "payment_required"),
            (future, "not_started", "not_started"), (no_plan, "paid_package_required", "paid_package_required"))]
    assert rows == sorted(expected_rows, key=lambda row: row["project_id"])
    assert "private" not in caplog.text and all(str(cid) not in caplog.text for cid in calls)
    assert not db.new and not db.dirty and not db.deleted


@pytest.mark.parametrize("projects, invites", [(3, 5), (5, 3)])
def test_operator_preview_pages_are_independent_and_hide_all_other_invites(db, capsys, projects, invites, caplog):
    clients = [make_client(db)[0] for _ in range(projects)]
    expiry = now() + timedelta(days=1)

    def grant(n, **over):
        item = AccessGrant(**{"kind": "client_invite", "identity": f"email:test{n}@private.example",
                              "expires_at": expiry, **over})
        db.add(item)
        return item

    legacy = [grant(i, company="Компания", site_url="https://private.example", note="private-note",
                    contact_name="Контакт", contact_phone="+79990000000") for i in range(invites)]
    grant("linked", invited_client_id=clients[0].id)
    grant("used", used_at=now())
    grant("expired", expires_at=now() - timedelta(days=1))
    grant("admin", kind="admin_invite")
    grant("signup", kind="signup")
    db.commit()
    caplog.set_level("INFO", logger=work_access.__name__)
    summary = work_access.preview(db, DAY)
    assert summary == {"day": DAY.isoformat(), "enforcing": True,
                       "projects": {"paid_package_required": projects}, "unlinked_invites": invites}
    assert _run(capsys) == [summary]
    pids = sorted(str(p.id) for p in clients)
    iids = sorted(str(g.id) for g in legacy)
    for offset, next_offset in ((0, 2), (2, 4), (4, None), (6, None)):
        page = {"blocked_projects": projects, "limit": 2, "offset": offset, "next_offset": next_offset}
        rows = _run(capsys, "--details", "--limit", "2", "--offset", str(offset))
        assert rows == [summary, page, *(
            {"project_id": cid, "launch": "paid_package_required", "delivery": "paid_package_required"}
            for cid in pids[offset:offset + 2]), *({"invite_id": iid} for iid in iids[offset:offset + 2])]
    assert all(value not in caplog.text for value in [*iids, *pids, "private"])
    db.expire_all()
    assert all(g.used_at is None and g.invited_client_id is None and g.note == "private-note" for g in legacy)


@pytest.mark.parametrize("args", [("--det",), ("--limit", "1"), ("--offset", "0"), ("--details", "--limit", "0"),
                                  ("--details", "--limit", "101"), ("--details", "--offset", "-1"),
                                  ("--details", "--offset", "1000000")])
def test_operator_preview_refuses_invalid_or_implicit_details(args, capsys):
    with pytest.raises(SystemExit) as exc:
        work_access._main(args)
    assert exc.value.code == 2 and not capsys.readouterr().out


def test_operator_preview_never_prints_a_partial_result_or_query_parameters(db, monkeypatch, capsys, caplog):
    client, _ = make_client(db)

    def fail(*args, **kwargs):
        raise RuntimeError(f"unavailable {client.id} private@example.org")

    monkeypatch.setattr(work_access, "_report", fail)
    with pytest.raises(SystemExit) as exc:
        work_access._main(["--details"])
    assert str(exc.value) == "Сверка не выполнена"
    captured = capsys.readouterr()
    assert not captured.out and not captured.err
    assert str(client.id) not in caplog.text and "private@example.org" not in caplog.text


def test_operator_preview_keeps_holds_in_totals_and_recognizes_manually_ended_contracts(db, capsys):
    for status in ("suspended", "closed", "deleted"):
        stopped, _ = make_client(db)
        stopped.status = status
    offline, _ = make_client(db)
    offline.site_off_at = now()
    for status in ("new", "approved"):
        pending, _ = make_client(db)
        db.add(DeletionRequest(client_id=pending.id, client_ref=str(pending.id), status=status))
    ended, _ = make_client(db)
    resumed, _ = make_client(db)
    for project in (ended, resumed):
        make_pkg(db, project, START)
        service_package.end(db, project.id)
        db.commit()
    tariff = make_pkg(db, resumed, START)
    tariff.kind = "free"
    db.commit()

    assert work_access.project_state(db, ended.id) == "completed"
    assert work_access.project_state(db, resumed.id) == "setup"
    summary, page, *rows = _run(capsys, "--details")
    assert summary["projects"] == {"service_hold": 6, "paid_package_required": 2}
    assert page["blocked_projects"] == 2
    assert {row["project_id"]: (row["launch"], row["delivery"]) for row in rows} == {
        str(ended.id): ("ended", "ended"),
        str(resumed.id): ("paid_package_required", "paid_package_required"),
    }
