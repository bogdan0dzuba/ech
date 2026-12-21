import unittest

from echo_api.access_setup import Context, SetupError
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

    def test_install_duplicate_and_rollback(self):
        original = self.store.content
        receipt = self.installer.install(self.context, "metrika", "123")
        self.assertIn("ym(123", self.store.content)
        with self.assertRaisesRegex(SetupError, "existing_tag"):
            self.installer.install(self.context, "metrika", "123")
        self.assertTrue(self.installer.rollback(self.context, receipt))
        self.assertEqual(self.store.content, original)

    def test_rollback_preserves_later_edits(self):
        receipt = self.installer.install(self.context, "ga4", "G-ABC123")
        self.store.content += "changed"
        self.assertFalse(self.installer.rollback(self.context, receipt))
        self.assertTrue(self.store.content.endswith("changed"))

    def test_invalid_and_missing_head(self):
        with self.assertRaises(SetupError):
            render_tag("ga4", 'G-ABC"')
        self.store.content = "<body></body>"
        with self.assertRaisesRegex(SetupError, "unsupported_template"):
            self.installer.install(self.context, "ga4", "G-ABC123")
