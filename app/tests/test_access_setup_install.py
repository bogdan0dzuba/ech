import unittest

from echo_api.access_setup import _SEAL, Context, Permit, Plan, SetupError
from echo_api.access_setup_install import TagInstaller, digest, render_tag


class Store:
    def __init__(self):
        self.content = "<html><head></head><body></body></html>"
        self.backups = {}

    def read(self, context):
        return self.content

    def backup(self, context, content, installed_hash):
        self.backups["receipt"] = (content, installed_hash)
        return "receipt"

    def compare_swap(self, context, expected_hash, content):
        if digest(self.content) != expected_hash:
            return False
        self.content = content
        return True

    def backup_read(self, context, receipt):
        return self.backups[receipt]


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.context = Context("a", "https://example.org/", "c", "1")
        self.store = Store()
        self.installer = TagInstaller(self.store)

    def permit(self, provider, resource):
        return Permit(_SEAL, Plan(self.context, provider, ()), "install", resource, 10**12)

    def rollback_permit(self, provider, receipt):
        return Permit(_SEAL, Plan(self.context, provider, ()), "rollback", receipt, 10**12)

    def test_install_duplicate_and_rollback(self):
        original = self.store.content
        receipt = self.installer.install(self.context, "metrika", "123", self.permit("metrika", "123"))
        self.assertIn("ym(123", self.store.content)
        with self.assertRaisesRegex(SetupError, "existing_tag"):
            self.installer.install(self.context, "metrika", "123", self.permit("metrika", "123"))
        self.assertTrue(self.installer.rollback(self.context, receipt, self.rollback_permit("metrika", receipt)))
        self.assertEqual(self.store.content, original)

    def test_rollback_preserves_later_edits(self):
        receipt = self.installer.install(self.context, "ga4", "G-ABC123", self.permit("ga4", "G-ABC123"))
        self.store.content += "changed"
        self.assertFalse(self.installer.rollback(self.context, receipt, self.rollback_permit("ga4", receipt)))
        self.assertTrue(self.store.content.endswith("changed"))

    def test_rollback_requires_matching_permit(self):
        receipt = self.installer.install(self.context, "metrika", "123", self.permit("metrika", "123"))
        installed = self.store.content
        for permit in (None, self.permit("metrika", receipt), self.rollback_permit("metrika", "other")):
            with self.assertRaisesRegex(SetupError, "consent_required"):
                self.installer.rollback(self.context, receipt, permit)
            self.assertEqual(self.store.content, installed)

    def test_invalid_and_missing_head(self):
        with self.assertRaises(SetupError):
            render_tag("ga4", 'G-ABC"')
        self.store.content = "<body></body>"
        with self.assertRaisesRegex(SetupError, "unsupported_template"):
            self.installer.install(self.context, "ga4", "G-ABC123", self.permit("ga4", "G-ABC123"))


def test_install_requires_matching_permit():
    import pytest

    context = Context("a", "https://example.org/", "c", "1")
    store = Store()
    installer = TagInstaller(store)
    with pytest.raises(SetupError):
        installer.install(context, "metrika", "123")
    permit = Permit(_SEAL, Plan(context, "metrika", ()), "install", "456", 10**12)
    with pytest.raises(SetupError):
        installer.install(context, "metrika", "123", permit)
    assert store.backups == {}
