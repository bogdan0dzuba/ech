"""Разбор отказа ключа ech-content (scripts/content-repo/key-diagnose.sh): виды ключа, ответы GitHub и то, что в публичный журнал
не уходит ни закрытый ключ, ни текст ответа ssh, ни имя репозитория из приветствия GitHub."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "content-repo" / "key-diagnose.sh"
REPO = "bogdan0dzuba/ech-content"


@unittest.skipUnless(shutil.which("ssh-keygen"), "нет ssh-keygen")
class KeyDiagnose(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "secretcomment", "-f", str(self.tmp / "k")], check=True)
        self.key = (self.tmp / "k").read_text()
        self.kh = self.tmp / "kh"
        self.kh.write_text((HERE / "content-repo" / "github-known-hosts").read_text())
        self.stub = self.tmp / "stub"
        self.stub.mkdir()

    def run_with(self, text: str, ssh_answer: str | None = "git@github.com: Permission denied (publickey).") -> str:
        f = self.tmp / "case"
        f.write_text(text)
        f.chmod(0o600)
        env = dict(os.environ)
        if ssh_answer is not None:
            s = self.stub / "ssh"
            s.write_text("#!/bin/sh\ncat >&2 <<'E'\n" + ssh_answer + "\nE\nexit 1\n")
            s.chmod(0o755)
            env["PATH"] = f"{self.stub}:{env['PATH']}"
        out = subprocess.run(["bash", str(SCRIPT), str(f), str(self.kh), REPO], capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(out.returncode, 0)
        self.assertEqual(out.stderr, "")
        body = out.stdout
        for line in body.splitlines():
            self.assertTrue(line.startswith("разбор ключа: "), line)
        # ни строки закрытого ключа, ни комментария ключа, ни ответа ssh
        for secret_line in self.key.splitlines()[1:-1]:
            self.assertNotIn(secret_line, body)
        self.assertNotIn("secretcomment", body)
        if ssh_answer:
            self.assertNotIn(ssh_answer, body)
        return body

    def test_good_key_accepted_for_this_repo(self):
        body = self.run_with(self.key, f"Hi {REPO}! You've successfully authenticated, but GitHub does not provide shell access.")
        self.assertIn("вид: закрытый OpenSSH", body)
        self.assertIn("читается: да", body)
        self.assertRegex(body, r"отпечаток открытой части: SHA256:[A-Za-z0-9+/=]+ ")
        self.assertIn("относится к этому репозиторию", body)

    def test_key_of_other_repo(self):
        body = self.run_with(self.key, "Hi bogdan0dzuba/ech! You've successfully authenticated, but GitHub does not provide shell access.")
        self.assertIn("ДРУГОМУ репозиторию", body)
        self.assertNotIn("bogdan0dzuba/ech!", body)

    def test_key_rejected(self):
        self.assertIn("ключ отвергнут", self.run_with(self.key))

    def test_host_key(self):
        self.assertIn("ключ узла github.com не совпал", self.run_with(self.key, "Host key verification failed."))

    def test_crlf_is_unreadable_and_named(self):
        body = self.run_with(self.key.replace("\n", "\r\n"))
        self.assertIn("символы CR: есть", body)
        self.assertIn("читается: нет", body)

    def test_public_part_instead_of_private(self):
        body = self.run_with((self.tmp / "k.pub").read_text())
        self.assertIn("ОТКРЫТАЯ часть вместо закрытой", body)
        self.assertIn("читается: нет", body)

    def test_one_line(self):
        self.assertIn("одной строкой", self.run_with(self.key.replace("\n", " ")))

    def test_passphrase(self):
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "pw", "-C", "x", "-f", str(self.tmp / "p")], check=True)
        self.assertIn("ключ с паролем", self.run_with((self.tmp / "p").read_text()))


if __name__ == "__main__":
    unittest.main()
