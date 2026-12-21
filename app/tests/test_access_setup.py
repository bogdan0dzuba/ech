"""Проверки плана без внешних запросов."""

import unittest
from dataclasses import replace

from echo_api.access_setup import (
    Consent,
    Context,
    Operation,
    SetupError,
    Snapshot,
    execute_setup,
    plan_key,
    plan_setup,
)


class Journal:
    def __init__(self):
        self.states = {}

    def claim(self, key):
        if key in self.states:
            return "done" if self.states[key][0] == "done" else "uncertain"
        self.states[key] = ("claimed", None)
        return "acquired"

    def record(self, key, state, result=None):
        self.states[key] = (state, result)


class Port:
    def __init__(self, snapshot):
        self.snapshot = snapshot
        self.calls = []
        self.verified = True
        self.fail_install = False

    def discover(self, context, provider):
        return self.snapshot

    def create(self, context, provider, key, permit):
        self.calls.append("create")
        return "123"

    def install(self, context, provider, resource, key, permit):
        self.calls.append("install")
        if self.fail_install:
            raise TimeoutError()
        return "backup"

    def verify(self, context, provider, resource):
        return self.verified

    def rollback_install(self, context, receipt, permit):
        self.calls.append("rollback")
        return True


class SetupTests(unittest.TestCase):
    def setUp(self):
        self.context = Context("client-a", "https://example.org/", "connection-a", "1")
        self.snapshot = Snapshot(self.context, "metrika", 100, True, (), ())
        self.plan = plan_setup(self.snapshot, 101)
        self.consent = Consent(plan_key(self.plan), frozenset(("create", "install")), 200)
        self.port = Port(self.snapshot)
        self.journal = Journal()

    def test_create_install_and_repeat(self):
        self.assertEqual(execute_setup(self.plan, self.consent, self.port, self.journal, 101), "done")
        self.assertEqual(execute_setup(self.plan, self.consent, self.port, self.journal, 102), "already_done")
        self.assertEqual(self.port.calls, ["create", "install"])

    def test_unknown_stale_and_conflicts(self):
        for snapshot in (
            replace(self.snapshot, observed_at=0),
            replace(self.snapshot, complete=False),
            replace(self.snapshot, matching_ids=None),
            replace(self.snapshot, installed_ids=None),
            replace(self.snapshot, installed_ids=("321",)),
            replace(self.snapshot, matching_ids=("1", "2")),
            replace(self.snapshot, matching_ids=("1",), installed_ids=("2",)),
        ):
            with self.assertRaises(SetupError):
                plan_setup(snapshot, 400)

    def test_reuse(self):
        snapshot = replace(self.snapshot, matching_ids=("123",))
        self.assertEqual(plan_setup(snapshot, 101).operations, (Operation("install", "123"),))
        snapshot = replace(snapshot, installed_ids=("123",))
        self.assertEqual(plan_setup(snapshot, 101).operations, ())

    def test_consent_cannot_cross_project_or_expire(self):
        other = replace(self.plan, context=replace(self.context, client_id="client-b"))
        for plan, now in ((other, 101), (self.plan, 200)):
            with self.assertRaises(SetupError):
                execute_setup(plan, self.consent, self.port, self.journal, now)
        self.assertEqual(self.port.calls, [])

    def test_changed_snapshot_cannot_write(self):
        self.port.snapshot = replace(self.snapshot, context=replace(self.context, revision="2"))
        with self.assertRaises(SetupError):
            execute_setup(self.plan, self.consent, self.port, self.journal, 101)
        self.assertEqual(self.port.calls, [])

    def test_verify_failure_rolls_back_only_install(self):
        self.port.verified = False
        with self.assertRaises(SetupError):
            execute_setup(self.plan, self.consent, self.port, self.journal, 101)
        self.assertEqual(self.port.calls, ["create", "install", "rollback"])
        with self.assertRaises(SetupError):
            execute_setup(self.plan, self.consent, self.port, self.journal, 102)
        self.assertEqual(self.port.calls, ["create", "install", "rollback"])

    def test_timeout_never_retries_write(self):
        self.port.fail_install = True
        for _ in range(2):
            with self.assertRaises(SetupError):
                execute_setup(self.plan, self.consent, self.port, self.journal, 101)
        self.assertEqual(self.port.calls, ["create", "install"])


if __name__ == "__main__":
    unittest.main()


class PolicyTests(unittest.TestCase):
    def test_ga4_creation_disabled_by_default(self):
        context = Context("a", "https://example.org/", "c", "1")
        snapshot = Snapshot(context, "ga4", 100, True, (), ())
        with self.assertRaisesRegex(SetupError, "creation_disabled"):
            plan_setup(snapshot, 101)
        plan = plan_setup(snapshot, 101, allow_ga4_creation=True)
        consent = Consent(plan_key(plan), frozenset({"create", "install"}), 200)
        with self.assertRaisesRegex(SetupError, "creation_disabled"):
            execute_setup(plan, consent, Port(snapshot), Journal(), 101)

    def test_settings_bound_to_consent(self):
        context = Context("a", "https://example.org/", "c", "1", (("name", "A"),))
        snapshot = Snapshot(context, "metrika", 100, True, (), ())
        plan = plan_setup(snapshot, 101)
        other = replace(plan, context=replace(context, settings=(("name", "B"),)))
        self.assertNotEqual(plan_key(plan), plan_key(other))


def test_conflicting_installed_ids():
    import pytest

    context = Context("a", "https://example.org/", "c", "1")
    snapshot = Snapshot(context, "metrika", 100, True, ("123",), ("123", "456"))
    with pytest.raises(SetupError, match="conflicting_installation"):
        plan_setup(snapshot, 101)
