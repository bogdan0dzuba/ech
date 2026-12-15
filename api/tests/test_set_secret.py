import contextlib
import io
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from seo import set_secret as s


class SetSecretTests(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        self.path = Path(self.home.name) / ".config/echo-ai/secrets.env"

    def test_create_and_replace_preserving_other_keys(self):
        s.set_secret(self.home.name, "PSI_API_KEY", "fixture-1")
        s.set_secret(self.home.name, "WORDSTAT_API_KEY", "fixture-2")
        s.set_secret(self.home.name, "PSI_API_KEY", "fixture-3")
        self.assertEqual(self.path.read_text(), "PSI_API_KEY=fixture-3\nWORDSTAT_API_KEY=fixture-2\n")
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.path.parent.stat().st_mode), 0o700)

    def test_invalid_value_and_name_do_not_touch_file(self):
        s.set_secret(self.home.name, "PSI_API_KEY", "fixture")
        for name, value in [("LD_PRELOAD", "fixture"), ("PSI_API_KEY", "bad\nvalue")]:
            with self.assertRaises(s.SecretError):
                s.set_secret(self.home.name, name, value)
        self.assertEqual(self.path.read_text(), "PSI_API_KEY=fixture\n")

    def test_retired_telegram_names_are_dropped_on_next_write(self):
        s.set_secret(self.home.name, "PSI_API_KEY", "fixture-1")
        with self.path.open("a") as f:  # файл, записанный старой версией
            f.write("TELEGRAM_BOT_TOKEN=old-test-bot\nTELEGRAM_TEST_CHAT_ID=-1001\nTELEGRAM_ALERT_CHAT_ID=-100123\n")
        s.set_secret(self.home.name, "WORDSTAT_API_KEY", "fixture-2")
        self.assertEqual(
            self.path.read_text(), "PSI_API_KEY=fixture-1\nTELEGRAM_ALERT_CHAT_ID=-100123\nWORDSTAT_API_KEY=fixture-2\n"
        )
        with self.assertRaises(s.SecretError):  # новые записи под снятым именем не принимаются
            s.set_secret(self.home.name, "TELEGRAM_BOT_TOKEN", "fixture")

    def test_encryption_key_not_allowed_here(self):
        with self.assertRaises(s.SecretError):
            s.set_secret(self.home.name, "CONNECTION_ENCRYPTION_KEY", "fixture")
        self.assertFalse(self.path.exists())

    def test_google_app_keys_allowed_and_extra_names_refused(self):
        s.set_secret(self.home.name, "GOOGLE_CLIENT_ID", "123-abc.apps.googleusercontent.com")
        s.set_secret(self.home.name, "GOOGLE_CLIENT_SECRET", "GOCSPX-a_b-c")
        self.assertEqual(
            self.path.read_text(),
            "GOOGLE_CLIENT_ID=123-abc.apps.googleusercontent.com\nGOOGLE_CLIENT_SECRET=GOCSPX-a_b-c\n",
        )
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        before = self.path.read_text()
        for name in ["GOOGLE_REFRESH_TOKEN", "GOOGLE_CLIENT_SECRET_X", "GOOGLE_API_KEY", "google_client_id"]:
            with self.assertRaises(s.SecretError):
                s.set_secret(self.home.name, name, "fixture")
            with mock.patch.object(os, "geteuid", return_value=1000), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(s.main(["--stdin", name]), 2)  # имя не из списка: отказ до чтения ввода
        self.assertEqual(self.path.read_text(), before)
        self.assertLessEqual({"GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET"}, s.NAMES)

    def test_google_stdin_mode_saves_without_output(self):
        out = io.StringIO()
        with mock.patch.object(os, "geteuid", return_value=os.getuid()), \
                mock.patch.object(s.Path, "home", return_value=Path(self.home.name)), \
                mock.patch.object(s.sys, "stdin", io.StringIO("GOCSPX-fake-private\n")), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            self.assertEqual(s.main(["--stdin", "GOOGLE_CLIENT_SECRET"]), 0)
        self.assertEqual(self.path.read_text(), "GOOGLE_CLIENT_SECRET=GOCSPX-fake-private\n")
        self.assertNotIn("fake-private", out.getvalue())

    def test_unsafe_permissions_refused(self):
        s.set_secret(self.home.name, "PSI_API_KEY", "fixture")
        self.path.chmod(0o644)
        with self.assertRaises(s.SecretError):
            s.set_secret(self.home.name, "PSI_API_KEY", "new")
        self.assertEqual(self.path.read_text(), "PSI_API_KEY=fixture\n")

    def test_symlink_refused(self):
        s.set_secret(self.home.name, "PSI_API_KEY", "fixture")
        self.path.unlink()
        target = Path(self.home.name) / "target"
        target.write_text("unchanged")
        self.path.symlink_to(target)
        with self.assertRaises(s.SecretError):
            s.set_secret(self.home.name, "PSI_API_KEY", "new")
        self.assertEqual(target.read_text(), "unchanged")

    def test_cli_no_secret_in_output(self):
        out = io.StringIO()
        with mock.patch.object(os, "geteuid", return_value=1000), \
                mock.patch.object(s.getpass, "getpass", side_effect=["fake-private", "fake-private"]), \
                mock.patch.object(s, "set_secret", side_effect=s.SecretError("fake-private")), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            self.assertEqual(s.main(["PSI_API_KEY"]), 1)
        self.assertNotIn("fake-private", out.getvalue())

    def test_cli_rejects_value_in_args(self):
        out = io.StringIO()
        with contextlib.redirect_stderr(out):
            self.assertEqual(s.main(["PSI_API_KEY", "fake-private"]), 2)
        self.assertNotIn("fake-private", out.getvalue())

    def test_stdin_mode_saves_without_output(self):
        out = io.StringIO()
        with mock.patch.object(os, "geteuid", return_value=os.getuid()), \
                mock.patch.object(s.Path, "home", return_value=Path(self.home.name)), \
                mock.patch.object(s.sys, "stdin", io.StringIO("fake-private\n")), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            self.assertEqual(s.main(["--stdin", "PSI_API_KEY"]), 0)
        self.assertEqual(self.path.read_text(), "PSI_API_KEY=fake-private\n")
        self.assertNotIn("fake-private", out.getvalue())

    def test_stdin_mode_rejects_empty_and_multiline(self):
        for text in ["", "fake-private\nsecond\n"]:
            out = io.StringIO()
            with mock.patch.object(s.sys, "stdin", io.StringIO(text)), \
                    contextlib.redirect_stderr(out):
                self.assertEqual(s.main(["--stdin", "PSI_API_KEY"]), 1)
            self.assertNotIn("fake-private", out.getvalue())
        self.assertFalse(self.path.exists())


if __name__ == "__main__":
    unittest.main()
