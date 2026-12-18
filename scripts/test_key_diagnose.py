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

    def run_with(self, text: str, ssh_answer: str | None = "git@github.com: Permission denied (publickey).", mark: str | None = None) -> str:
        f = self.tmp / "case"
        f.write_text(text)
        f.chmod(0o600)
        args = []
        if mark is not None:
            (self.tmp / "mark").write_text(mark + "\n")
            args = [str(self.tmp / "mark")]
        env = dict(os.environ)
        if ssh_answer is not None:
            s = self.stub / "ssh"
            s.write_text("#!/bin/sh\ncat >&2 <<'E'\n" + ssh_answer + "\nE\nexit 1\n")
            s.chmod(0o755)
            env["PATH"] = f"{self.stub}:{env['PATH']}"
        out = subprocess.run(["bash", str(SCRIPT), str(f), str(self.kh), REPO, *args], capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(out.returncode, 0)
        self.assertEqual(out.stderr, "")
        body = out.stdout
        for line in body.splitlines():
            self.assertTrue(line.startswith("разбор ключа: "), line)
        # ни строки закрытого ключа, ни комментария ключа, ни ответа ssh
        for secret_line in self.key.splitlines()[1:-1]:
            self.assertNotIn(secret_line, body)
        self.assertNotIn("secretcomment", body)
        # отпечаток ключа в публичный журнал не идет (docs/COORDINATION.md, раздел 4а)
        self.assertNotIn("SHA256", body)
        fp = subprocess.run(["ssh-keygen", "-l", "-E", "sha256", "-f", str(self.tmp / "k.pub")], capture_output=True, text=True).stdout.split()[1]
        self.assertNotIn(fp.split(":", 1)[1][:12], body)
        if ssh_answer:
            self.assertNotIn(ssh_answer, body)
        return body

    def test_good_key_accepted_for_this_repo(self):
        body = self.run_with(self.key, f"Hi {REPO}! You've successfully authenticated, but GitHub does not provide shell access.")
        self.assertIn("вид: закрытый OpenSSH", body)
        self.assertIn("читается: да", body)
        self.assertIn("лишние символы: нет", body)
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
        self.assertIn("лишние символы: есть в файле ключа", body)
        self.assertIn("читается: нет", body)

    def test_trailing_blanks_named_not_one_line(self):
        body = self.run_with(self.key.replace("\n", " \n"))
        self.assertIn("лишние символы: есть в файле ключа", body)
        self.assertIn("с лишними символами в первой строке", body)
        self.assertNotIn("одной строкой", body)

    def test_mark_from_workflow(self):
        self.assertIn("лишние символы: были в секрете", self.run_with(self.key, mark="1"))
        self.assertIn("лишние символы: нет", self.run_with(self.key, mark="0"))

    def test_connection_reset(self):
        self.assertIn("нет соединения", self.run_with(self.key, "kex_exchange_identification: read: Connection reset by peer"))

    def test_workflow_write_cleans_and_marks(self):
        # те же строки, что в content-deliver.yml и content-input.yml (шаг ключа)
        for wf in ("content-deliver.yml", "content-input.yml"):
            text = (HERE.parent / ".github" / "workflows" / wf).read_text()
            self.assertIn("| tr -d '\\r' | sed 's/[[:blank:]]*$//' > \"$RUNNER_TEMP/ck/key\"", text)
            self.assertIn("| cmp -s - \"$RUNNER_TEMP/ck/key\"; then echo 0; else echo 1; fi > \"$RUNNER_TEMP/ck/cleaned\")", text)
        snippet = ('(umask 077; printf "%s\\n" "$K" | tr -d "\\r" | sed "s/[[:blank:]]*$//" > "$D/key"\n'
                   ' if printf "%s\\n" "$K" | cmp -s - "$D/key"; then echo 0; else echo 1; fi > "$D/cleaned")')
        for raw, want in ((self.key.rstrip("\n"), "0"), (self.key.replace("\n", " \r\n").rstrip("\r\n"), "1")):
            d = Path(tempfile.mkdtemp(dir=self.tmp))
            subprocess.run(["bash", "-eo", "pipefail", "-c", snippet], env={**os.environ, "K": raw, "D": str(d)}, check=True)
            self.assertEqual((d / "cleaned").read_text().strip(), want)
            self.assertEqual(subprocess.run(["ssh-keygen", "-y", "-P", "", "-f", str(d / "key")], capture_output=True).returncode, 0)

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
