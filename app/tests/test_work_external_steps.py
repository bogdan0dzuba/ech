from unittest.mock import Mock

import pytest
import test_ai_probe_runner as probes
import test_site_edit as edits
from sqlalchemy import select
from test_work_access import START, make_pkg, pay

from echo_api import ai_probe_runner, service_package
from echo_api.models import AiProbeAnswer, Client, PlatformAuditLog, now


def test_probe_checks_payment_before_model_lookup_reserve_and_network(db, monkeypatch):
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    cid, _ = probes.approved_panel(db)
    probe = probes.FakeProvider()
    model_state = Mock()
    monkeypatch.setattr(ai_probe_runner, "model_state", model_state)
    assert ai_probe_runner.plan(db, probes.DAY.replace(day=28), [probe]) == 0

    run = probes.new_run(db, cid)
    assert ai_probe_runner.execute_run(db, run, probe, notify=probes.Notes()) == "work_unavailable"
    assert run.status == "planned"
    assert not probes.spent_rows(db, run)
    model_state.assert_not_called()


@pytest.mark.parametrize("access", ["observe", "internal", "paid"])
def test_probe_preserves_observation_and_authorized_runs(db, monkeypatch, access):
    monkeypatch.setenv("ECHO_PAID_ACCESS", "observe" if access == "observe" else "enforce")
    monkeypatch.setattr(service_package, "today", lambda: START)
    cid, _ = probes.approved_panel(db)
    boss = probes.make_user(db)
    probes.set_limits(db, boss)
    client = db.get(Client, cid)
    if access == "internal":
        client.internal = True
        db.commit()
    elif access == "paid":
        make_pkg(db, client, START, term=1)
        pay(db, client)
    run = probes.new_run(db, cid)
    assert ai_probe_runner.execute_run(db, run, probes.FakeProvider(), notify=probes.Notes()) == "done"
    assert probes.spent_rows(db, run)
    assert db.scalar(select(PlatformAuditLog.id).where(PlatformAuditLog.action == "ai_probe.work_unavailable")) is None


def test_probe_rechecks_after_reserve_and_does_not_count_unsent_attempt(db, monkeypatch, caplog):
    monkeypatch.setenv("ECHO_PAID_ACCESS", "observe")
    cid, _ = probes.approved_panel(db)
    boss = probes.make_user(db)
    probes.set_limits(db, boss)
    run = probes.new_run(db, cid)
    provider = probes.FakeProvider()
    ask = Mock(side_effect=AssertionError("запрос не должен уйти"))
    monkeypatch.setattr(provider, "ask", ask)
    monkeypatch.setattr(ai_probe_runner, "_alert_share",
                        lambda *args: monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce"))
    assert ai_probe_runner.execute_run(db, run, provider, notify=probes.Notes()) == "work_unavailable"
    assert run.status == "failed"
    assert [row.outcome for row in probes.spent_rows(db, run)] == ["not_sent"]
    ask.assert_not_called()
    assert "нет допуска к работе (work_unavailable)" in caplog.text


def test_lost_payment_between_questions_keeps_first_answer_and_logs_only_the_reason(db, monkeypatch, caplog):
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    monkeypatch.setattr(service_package, "today", lambda: START)
    cid, _ = probes.approved_panel(db)
    probes.set_limits(db, probes.make_user(db))
    client = db.get(Client, cid)
    make_pkg(db, client, START, term=1)
    payment = pay(db, client)
    run = probes.new_run(db, cid)

    def answer_during_void(_question):
        payment.voided_at, payment.void_reason = now(), "Ошибка платежа"
        db.commit()
        return probes.Answer(text="Ответ на первый вопрос")

    provider = probes.FakeProvider(script=[answer_during_void])
    assert ai_probe_runner.execute_run(db, run, provider, notify=probes.Notes()) == "work_unavailable"
    assert run.status == "failed" and len(provider.calls) == 1
    event = db.scalars(select(PlatformAuditLog).where(
        PlatformAuditLog.action == "ai_probe.work_unavailable")).one()
    assert event.object_id == str(run.id) and event.actor_role == "system"
    assert event.detail == {"system": run.system}
    assert [row.outcome for row in probes.spent_rows(db, run)] == ["answered"]
    assert list(db.scalars(select(AiProbeAnswer.status).where(AiProbeAnswer.run_id == run.id))) == ["ok"]
    warnings = [r.getMessage() for r in caplog.records if r.name == "echo_api.ai_probe" and r.levelname == "WARNING"]
    assert warnings == ["ai_probe: замер fake прерван, нет допуска к работе (work_unavailable)"]


def test_edit_stops_before_proposal_read_and_before_approval(db, monkeypatch):
    fake = edits.EditSite()
    cid, pid, _ = edits.setup_client(db, fake)
    edits.enable(db, cid)

    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    before = len(fake.requests)
    assert edits.refused(edits.propose, db, fake, cid, pid) == "work_unavailable"
    assert len(fake.requests) == before

    monkeypatch.setenv("ECHO_PAID_ACCESS", "observe")
    proposal = edits.propose(db, fake, cid, pid)
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    before = len(fake.requests)
    assert edits.refused(edits.approve, db, fake, cid, proposal) == "work_unavailable"
    assert len(fake.requests) == before


def test_edit_rechecks_after_approval_in_worker(db, monkeypatch):
    class Deferred:
        def submit(self, job):
            self.job = job

    monkeypatch.setenv("ECHO_PAID_ACCESS", "observe")
    fake = edits.EditSite()
    cid, _, _, proposal = edits.ready(db, fake)
    runner = Deferred()
    edits.approve(db, fake, cid, proposal, runner=runner)
    before = len(fake.requests)
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    runner.job()
    assert len(fake.requests) == before
    status = edits.reload(db, proposal)
    assert (status.status, status.error) == ("failed", "work_unavailable")


def test_edit_stops_before_write_if_right_disappears_during_read(db, monkeypatch):
    class EditSiteWithChangedMode(edits.EditSite):
        switch_on_read = False

        def __call__(self, request):
            answer = super().__call__(request)
            if self.switch_on_read and request.method == "GET":
                monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
            return answer

    monkeypatch.setenv("ECHO_PAID_ACCESS", "observe")
    fake = EditSiteWithChangedMode()
    cid, _, _, proposal = edits.ready(db, fake)
    fake.switch_on_read = True
    edits.approve(db, fake, cid, proposal)
    status = edits.reload(db, proposal)
    assert (status.status, status.error) == ("failed", "work_unavailable")
    assert not fake.posted()


def test_edit_internal_and_rollback_remain_available(db, monkeypatch):
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    fake = edits.EditSite()
    cid, pid, _ = edits.setup_client(db, fake)
    project = db.get(Client, cid)
    project.internal = True
    db.commit()
    edits.enable(db, cid)
    proposal = edits.propose(db, fake, cid, pid)
    edits.approve(db, fake, cid, proposal)
    assert edits.reload(db, proposal).status == "verified"

    project.internal = False
    db.commit()
    edits.rollback(db, fake, cid, proposal)
    assert edits.reload(db, proposal).status == "rolled_back"
